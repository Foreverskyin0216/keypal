"""Handler for incoming Square (OpenChat) messages.

Square differs from Talk in two important ways:

1. Identity: each Square gives the bot a per-Square `SquareMember` MID (not
   the LINE account MID). MENTION metadata in Square uses that member MID,
   so we have to look it up per chat. linepy populates
   `client._square_member_mid_cache` as a side effect of
   `SquareMessage.is_my_message()`, so we await that first before checking
   mentions.

2. Async is_my_message: TalkMessage exposes `is_my_message` as a sync
   property; SquareMessage as an async method. The shared `should_trigger()`
   takes a primitive bool so both worlds plug in cleanly.

Talk-handler concerns we mirror here: auth whitelist, per-user MessageQueue
serialization, recording the sent message id for reply-to-bot detection.
"""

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
from keypal.channels.line.profile import get_or_create_square_profile, profile_prefix
from keypal.channels.line.reply_gate import should_reply
from keypal.channels.line.trigger import record_bot_message
from keypal.config import settings
from keypal.services import chat_profile, emotion
from keypal.services.daily_rhythm import ensure_today_rhythm, render_now, render_rhythm
from keypal.services.queue import MessageQueue
from keypal.tools.context import ChannelContext, bind, line_metadata

if TYPE_CHECKING:
    from linepy.client.client import SquareMessage

logger = logging.getLogger(__name__)

_DENIED_CACHE: set[str] = set()
_WARNED_NO_WHITELIST = False

# Inside SquareMessage._raw, the inner Message struct is at field 1
# (or string key "message"). All per-message field IDs below address the
# INNER struct, not the outer wrapper.
_FIELD_INNER_MESSAGE = 1
_FIELD_ID = 4
_FIELD_RELATED_MESSAGE_ID = 21
_MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _inner_message(raw: dict) -> dict:
    """Unwrap SquareMessage._raw to the inner Message struct.

    Mirrors SquareMessage._get_message() so we don't reach into a private.
    """
    return raw.get(_FIELD_INNER_MESSAGE) or raw.get("message") or raw


def _mid_to_user_id(mid: str) -> int:
    """Convert a chat MID to a stable int for ChatService session routing.

    Square has no DM equivalent — every Square chat is shared. We always use
    the square_chat_mid so all members of a Square share a single transcript,
    matching vanilla's per-thread model.
    """
    return abs(hash(mid)) % (10**15)


async def _handler(
    user_id: int,
    message: str,
    attachments: list[tuple[bytes, str]] | None = None,
    channel_ctx: ChannelContext | None = None,
) -> str:
    from keypal.channels.line import reply_lock
    from keypal.tools.server import set_active_ctx

    chat_id = channel_ctx.chat_id if channel_ctx else ""
    service = pick_chat_service(chat_id, attachments)

    if channel_ctx is None:
        return await service.reply(user_id, message, attachments=attachments)

    # See messages.py for the rationale. tl;dr: the SDK's MCP tool dispatch
    # runs in tasks that don't inherit our bind(), so per-Square ctx must be
    # delivered via shared state under a global lock (not ContextVar).
    async with reply_lock:
        set_active_ctx(channel_ctx)
        try:
            with bind(channel_ctx):
                return await service.reply(user_id, message, attachments=attachments)
        finally:
            set_active_ctx(None)


# Separate queue from Talk so a long Square reply can't block a DM and vice
# versa; per-user MID hash still serializes one user's messages.
message_queue = MessageQueue(handler=_handler)


def _authorized(from_mid: str) -> bool:
    """Same whitelist as Talk — ALLOWED_LINE_USERS applies to Square members too."""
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
        logger.warning("Unauthorized LINE Square member: %s", from_mid)
    return False


async def _bot_member_mids_for_square(square_chat_mid: str, event: SquareMessage) -> list[str]:
    """Resolve the bot's known SquareMember MID(s) for this chat.

    Calling event.is_my_message() has the deliberate side effect of
    populating `client._square_member_mid_cache` with our member MID for
    this chat (linepy fetches it on first encounter). After that, mention
    metadata can be matched against the cached value.
    """
    client = get_client()
    if client is None:
        return []
    # Trigger cache fill — return value is also useful for is_my_message check.
    try:
        await event.is_my_message()
    except Exception:
        logger.debug("is_my_message lookup failed for square %s", square_chat_mid)
    cache = getattr(client, "_square_member_mid_cache", {})
    member_mid = cache.get(square_chat_mid, "")
    return [member_mid] if member_mid else []


def _extract_sent_id(reply_result: object) -> str | None:
    """Pull the new message id out of a SquareMessage.reply() return value.

    Square's send-message response wraps the message in an outer struct; we
    look at both common shapes (top-level + nested 'squareMessage') so we
    don't have to be brittle about which the protocol returns.
    """
    if not isinstance(reply_result, dict):
        return None
    # Direct shape (Talk-like)
    direct = reply_result.get(_FIELD_ID) or reply_result.get("id")
    if direct:
        return direct
    # Nested: SendMessageResponse -> field 1 (squareMessage) -> field 1 (message) -> field 4 (id)
    sq = reply_result.get(1) or reply_result.get("squareMessage")
    if isinstance(sq, dict):
        msg = sq.get(1) or sq.get("message")
        if isinstance(msg, dict):
            return msg.get(_FIELD_ID) or msg.get("id")
    return None


def _record_for_quote_lookup(event: SquareMessage) -> None:
    record_inbound(
        event.square_chat_mid,
        InboundRecord(
            message_id=event.id,
            sender_mid=event.from_mid,
            content_type=event.content_type,
            text=event.text or "",
            content_metadata=event.content_metadata or {},
            is_square=True,
            received_at=time.time(),
            sender_display_name=getattr(event, "sender_display_name", "") or "",
        ),
    )


async def _resolve_quote(
    related_message_id: str | None,
    chat_id: str,
) -> tuple[str, list[tuple[bytes, str]]]:
    """Same shape as the Talk handler's helper; uses is_square=True path."""
    if not related_message_id:
        return "", []
    quoted = lookup(chat_id, related_message_id)
    if quoted is None:
        return "", []

    sender = (quoted.sender_display_name or "").strip() or quoted.sender_mid

    if quoted.content_type == 0:
        snippet = quoted.text.strip()
        if not snippet:
            return "", []
        snippet = snippet if len(snippet) <= 500 else snippet[:500] + "…"
        return f"[Replied-to message from {sender}]: {snippet}\n\n", []

    if quoted.content_type == 1:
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
            return f"[Replied-to image from {sender}, too large to attach]\n\n", []
        return (
            f"[Replied-to image from {sender}]\n\n",
            [(data, "image/jpeg")],
        )

    type_name = {2: "video", 3: "audio", 14: "file"}.get(quoted.content_type, "media")
    return f"[Replied-to {type_name} from {sender}]\n\n", []


_RESET_COMMANDS = {"/reset", "重置對話", "重新開始"}
_RESET_REPLY = "好，前面的都忘了 :) 重新開始吧"


def _is_reset_command(text: str) -> bool:
    return text.strip().lower() in _RESET_COMMANDS


async def handle_square_message(event: SquareMessage) -> None:
    """Handle an incoming Square (OpenChat) message."""
    from_mid = event.from_mid
    if not _authorized(from_mid):
        return

    _record_for_quote_lookup(event)

    profile = get_or_create_square_profile(event)
    chat_profile.PROFILE_STORE.record_message(profile.facts.chat_id)

    square_chat_mid = event.square_chat_mid

    text = event.text or ""
    if _is_reset_command(text):
        # Don't reset on the bot's own outgoing /reset (defensive — bot
        # shouldn't normally send this string but persona could echo).
        try:
            is_my = await event.is_my_message()
        except Exception:
            is_my = False
        if not is_my:
            # Destroy both text and image ChatService instances for this chat
            # so the next message spawns a fresh Claude subprocess with no
            # prior conversation history.
            await reset_chat_services(square_chat_mid)
            try:
                await event.reply(text=_RESET_REPLY)
            except Exception:
                logger.exception("Failed to send /reset acknowledgement")
        return

    bot_mids = await _bot_member_mids_for_square(square_chat_mid, event)

    # Square has no DM concept — every message is in a public chat. We rely
    # purely on mention/reply detection.
    is_my = False
    try:
        is_my = await event.is_my_message()
    except Exception:
        logger.debug("is_my_message lookup failed pre-trigger; assuming False")

    inner = _inner_message(event.raw or {})
    related = inner.get(_FIELD_RELATED_MESSAGE_ID) or inner.get("relatedMessageId")
    sender_name = (event.sender_display_name or "").strip() or from_mid

    if not await should_reply(
        is_my_message=is_my,
        content_type=event.content_type,
        text=event.text or "",
        metadata=event.content_metadata or {},
        related_message_id=related,
        chat_id=square_chat_mid,
        history_chat_id=square_chat_mid,
        current_message_id=event.id,
        is_dm=False,
        bot_mids=bot_mids,
        bot_name=settings.line_bot_name,
        profile=profile,
        new_message=f"[{sender_name}]: {event.text or ''}",
    ):
        return

    text = event.text
    # Per-chat session: every member in this Square shares one transcript.
    user_id = _mid_to_user_id(square_chat_mid)

    logger.info("LINE square message from %s in %s: %s", from_mid, square_chat_mid, text[:80])

    rhythm = await ensure_today_rhythm()
    rhythm_text = render_rhythm(rhythm) if rhythm is not None else ""
    emotion_text = (
        emotion.render_emotion(emotion.get_state(profile.facts.chat_id, rhythm=rhythm))
        if settings.emotion_enabled
        else ""
    )
    image_catalog = render_catalog()

    quote_prefix, attachments = await _resolve_quote(related, square_chat_mid)
    # Inject recent untriggered messages so Claude can see what was said in
    # the Square before this @-mention, and react to specific messages by id.
    recent_prefix = format_recent_prefix(square_chat_mid, exclude_message_id=event.id)
    # Prepend the sender's display name so Claude knows who's talking — MID
    # alone is opaque. Falls back to mid if no display name is available.
    full_text = (
        rhythm_text
        + image_catalog
        + profile_prefix(profile)
        + recent_prefix
        + quote_prefix
        + emotion_text
        + render_now()
        + f"[{sender_name}]: {text}"
    )

    channel_ctx = ChannelContext(
        channel="line",
        chat_id=str(square_chat_mid),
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
                    str(route.get("session_mid") or square_chat_mid),
                    route,
                    response,
                )
            sent = await event.reply(text=response, content_metadata=mention_meta or None)
            sent_id = _extract_sent_id(sent)
            if sent_id:
                record_bot_message(square_chat_mid, sent_id)
    except Exception:
        logger.exception("Failed to process LINE square message from %s", from_mid)
