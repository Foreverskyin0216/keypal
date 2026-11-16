from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING

from keypal.channels.line import (
    get_client,
    pick_chat_service,
    reset_chat_services,
)
from keypal.channels.line.images import render_catalog
from keypal.channels.line.inbound_cache import (
    InboundRecord,
    format_recent_prefix,
    lookup,
    record_inbound,
)
from keypal.channels.line.mentions import build_mention_metadata
from keypal.channels.line.profile import get_or_create_talk_profile, profile_prefix
from keypal.channels.line.reply_gate import should_reply
from keypal.channels.line.trigger import record_bot_message
from keypal.config import settings
from keypal.services import chat_profile, emotion
from keypal.services.daily_rhythm import ensure_today_rhythm, render_now, render_rhythm
from keypal.services.outbox import ScheduledItem
from keypal.services.queue import MessageQueue
from keypal.tools.context import ChannelContext, bind, line_metadata

if TYPE_CHECKING:
    from linepy.client.client import TalkMessage

logger = logging.getLogger(__name__)

_DENIED_CACHE: set[str] = set()
_WARNED_NO_WHITELIST = False

# Field 4 in the Talk message struct is the message id (matches vanilla
# `_MSG_FIELD_ID`). Reply responses come back in the same shape so we extract
# the new id from there too.
_FIELD_ID = 4
# Field 21 is relatedMessageId on the inner Message struct.
_FIELD_RELATED_MESSAGE_ID = 21
# Anthropic image-input limit. Larger images are skipped with a warning so
# we don't bomb a 20MB photo into the API.
_MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _mid_to_user_id(mid: str) -> int:
    """Convert a LINE MID string to a stable int for ChatService session routing."""
    return abs(hash(mid)) % (10**15)


def _session_mid(event: TalkMessage) -> str:
    """Pick the MID that identifies this conversation for ChatService session routing.

    DMs (to_type=0): the other user — sender's mid (effectively unique to the
    1:1 conversation since the bot itself is the other party).
    Groups / Rooms (to_type=1/2): the group mid, so every member of the chat
    shares one transcript and the bot can remember cross-member context.
    """
    if event.to_type in (1, 2):  # ROOM / GROUP
        return event.to_mid
    return event.from_mid


async def _handler(
    user_id: int,
    message: str,
    attachments: list[tuple[bytes, str]] | None = None,
    channel_ctx: ChannelContext | None = None,
) -> str:
    from keypal.channels.line import reply_lock
    from keypal.tools.server import set_active_ctx

    # Pick the cheaper text-only model unless this turn carries an image —
    # then upgrade to the vision-capable service.
    chat_id = channel_ctx.chat_id if channel_ctx else ""
    service = pick_chat_service(chat_id, attachments)

    if channel_ctx is None:
        return await service.reply(user_id, message, attachments=attachments)

    # ContextVar bind() is task-local and doesn't reach the SDK's MCP-dispatch
    # task; tools relied on it and ended up reading stale ctx (every reply went
    # to whichever Square the bot first connected from). The reply_lock + the
    # module-level set_active_ctx holder is the durable fix: serialize replies
    # globally and let tools read the live ctx off shared state.
    async with reply_lock:
        set_active_ctx(channel_ctx)
        try:
            with bind(channel_ctx):  # kept for direct-bind unit tests + adapters
                response = await service.reply(user_id, message, attachments=attachments)
        finally:
            set_active_ctx(None)
    if channel_ctx.sent_messages > 0 or channel_ctx.no_reply:
        return ""
    return response


message_queue = MessageQueue(handler=_handler)


async def run_scheduled_prompt(item: ScheduledItem) -> str:
    """Run an agent turn for a scheduled prompt in this LINE chat."""
    from keypal.channels.line.proactive import ProactiveLineEvent

    event = ProactiveLineEvent.from_metadata(item.metadata, item.user_id)
    ctx = ChannelContext(
        channel="line",
        chat_id=item.chat_id,
        user_id=item.user_id,
        reply_to_message_id=None,
        raw=event,
    )
    return await message_queue.enqueue(
        event.queue_user_id(),
        item.payload,
        channel_ctx=ctx,
    )


def _authorized(from_mid: str) -> bool:
    """Mirror Telegram's auth_check: empty whitelist = allow all (with one-time warning)."""
    global _WARNED_NO_WHITELIST
    allowed = settings.allowed_line_user_mids
    if not allowed:
        if not _WARNED_NO_WHITELIST:
            _WARNED_NO_WHITELIST = True
            logger.warning("ALLOWED_LINE_USERS is empty — LINE channel is open to everyone!")
        return True

    if from_mid in allowed:
        return True

    if from_mid not in _DENIED_CACHE:
        _DENIED_CACHE.add(from_mid)
        logger.warning("Unauthorized LINE user: %s", from_mid)
    return False


def _bot_identity() -> tuple[str, str | None]:
    """Read the logged-in bot's MID and display name. Empty strings if unavailable."""
    client = get_client()
    if client is None or client.base.profile is None:
        return "", None
    profile = client.base.profile
    return profile.mid, getattr(profile, "display_name", None)


def _extract_sent_id(reply_result: object) -> str | None:
    """Pull the new message id out of a TalkMessage.reply() return value."""
    if not isinstance(reply_result, dict):
        return None
    return reply_result.get(_FIELD_ID) or reply_result.get("id")


def _record_for_quote_lookup(event: TalkMessage) -> None:
    """Cache every inbound message's metadata so future replies can look it up."""
    record_inbound(
        event.to_mid,
        InboundRecord(
            message_id=event.id,
            sender_mid=event.from_mid,
            content_type=event.content_type,
            text=event.text or "",
            content_metadata=event.content_metadata or {},
            is_square=False,
            received_at=time.time(),
        ),
    )


async def _resolve_quote(
    related_message_id: str | None,
    chat_id: str,
) -> tuple[str, list[tuple[bytes, str]]]:
    """Translate a quoted message id into prompt-prefix text + image attachments.

    Returns (quote_prefix, attachments). Either may be empty.
    Cache miss / unsupported types degrade gracefully to empty results.
    """
    if not related_message_id:
        return "", []
    quoted = lookup(chat_id, related_message_id)
    if quoted is None:
        return "", []

    if quoted.content_type == 0:  # text
        snippet = quoted.text.strip()
        if not snippet:
            return "", []
        # Cap the prefix so a long quoted message doesn't crowd out the new one.
        snippet = snippet if len(snippet) <= 500 else snippet[:500] + "…"
        return f"[Replied-to message from {quoted.sender_mid}]: {snippet}\n\n", []

    if quoted.content_type == 1:  # IMAGE
        client = get_client()
        if client is None:
            return "", []
        try:
            data, _meta = await client.base.obs.download_message_data(
                message_id=quoted.message_id,
                is_preview=False,
                is_square=quoted.is_square,
            )
        except Exception:
            logger.exception("Failed to download quoted image %s", quoted.message_id)
            return "", []
        if len(data) > _MAX_IMAGE_BYTES:
            logger.warning(
                "Quoted image %s is %d bytes, exceeds %d limit; skipping attach",
                quoted.message_id,
                len(data),
                _MAX_IMAGE_BYTES,
            )
            return f"[Replied-to image from {quoted.sender_mid}, too large to attach]\n\n", []
        # LINE images are typically JPEG; adjust if metadata says otherwise.
        mime = "image/jpeg"
        return (
            f"[Replied-to image from {quoted.sender_mid}]\n\n",
            [(data, mime)],
        )

    # Other media types: tell Claude what was quoted but don't attach bytes.
    type_name = {2: "video", 3: "audio", 14: "file"}.get(quoted.content_type, "media")
    return f"[Replied-to {type_name} from {quoted.sender_mid}]\n\n", []


_RESET_COMMANDS = {"/reset", "重置對話", "重新開始"}
_RESET_REPLY = "好，前面的都忘了 :) 重新開始吧"


def _is_reset_command(text: str) -> bool:
    return text.strip().lower() in _RESET_COMMANDS


async def handle_talk_message(event: TalkMessage) -> None:
    """Handle an incoming Talk (DM or group) message."""
    from_mid = event.from_mid
    if not _authorized(from_mid):
        return

    # Always record metadata so a future reply to this message can be resolved,
    # even if we don't trigger on this one.
    _record_for_quote_lookup(event)

    profile = get_or_create_talk_profile(event)
    chat_profile.PROFILE_STORE.record_message(profile.facts.chat_id)

    text = event.text or ""
    if _is_reset_command(text):
        # Per-chat session in groups: this resets the shared transcript that
        # every member in the chat has been talking to. Any whitelisted user
        # can issue it — symmetric with the shared-context model.
        # Destroy both text and image ChatService instances for this chat
        # so the next message spawns a fresh Claude subprocess with no
        # prior conversation history.
        chat_mid = _session_mid(event)
        await reset_chat_services(chat_mid)
        try:
            await event.reply(_RESET_REPLY)
        except Exception:
            logger.exception("Failed to send /reset acknowledgement")
        return

    bot_mid, bot_name = _bot_identity()
    raw = event.raw or {}
    related = raw.get(_FIELD_RELATED_MESSAGE_ID) or raw.get("relatedMessageId")
    if not await should_reply(
        is_my_message=event.is_my_message,
        content_type=event.content_type,
        text=event.text or "",
        metadata=event.content_metadata or {},
        related_message_id=related,
        chat_id=event.to_mid,
        history_chat_id=event.to_mid,
        current_message_id=event.id,
        is_dm=event.to_type == 0,
        bot_mids=[bot_mid] if bot_mid else [],
        bot_name=bot_name,
        profile=profile,
        new_message=f"[{from_mid}]: {event.text or ''}",
    ):
        return

    text = event.text
    user_id = _mid_to_user_id(_session_mid(event))

    logger.info("LINE talk message from %s: %s", from_mid, text[:80])

    rhythm = await ensure_today_rhythm()
    rhythm_text = render_rhythm(rhythm) if rhythm is not None else ""
    emotion_text = (
        emotion.render_emotion(emotion.get_state(profile.facts.chat_id, rhythm=rhythm))
        if settings.emotion_enabled
        else ""
    )
    image_catalog = render_catalog()

    quote_prefix, attachments = await _resolve_quote(related, event.to_mid)
    # Inject recent untriggered messages so Claude has context on what was
    # said before this @-mention, and so it can react to specific messages
    # by id. Skipped for DMs (every message already triggers, no gap).
    recent_prefix = "" if event.to_type == 0 else format_recent_prefix(event.to_mid, exclude_message_id=event.id)
    full_text = (
        rhythm_text
        + image_catalog
        + profile_prefix(profile)
        + recent_prefix
        + quote_prefix
        + emotion_text
        + render_now()
        + text
    )

    channel_ctx = ChannelContext(
        channel="line",
        chat_id=str(event.to_mid),
        user_id=str(event.from_mid),
        reply_to_message_id=event.id,
        raw=event,
    )

    try:
        response = await message_queue.enqueue(
            user_id,
            full_text,
            attachments=attachments or None,
            channel_ctx=channel_ctx,
        )
        if response:
            client = getattr(event, "_client", None)
            mention_meta: dict[str, str] = {}
            if client is not None:
                route = line_metadata(channel_ctx)
                response, mention_meta = await build_mention_metadata(
                    client,
                    str(route.get("session_mid") or event.to_mid),
                    route,
                    response,
                )
            sent = await event.reply(response, content_metadata=mention_meta or None)
            sent_id = _extract_sent_id(sent)
            if sent_id:
                record_bot_message(event.to_mid, sent_id)
    except Exception:
        logger.exception("Failed to process LINE message from %s", from_mid)
