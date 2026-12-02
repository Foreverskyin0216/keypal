"""Shared helpers for LINE Talk and Square message handlers."""

from __future__ import annotations

import hashlib
import inspect
import logging
import time
from typing import TYPE_CHECKING, Any

import httpx

from keypal.channels.line import get_client, pick_chat_service
from keypal.channels.line.inbound_cache import InboundRecord, lookup, record_inbound
from keypal.channels.line.mentions import build_mention_metadata, resolve_talk_sender_name
from keypal.config import settings
from keypal.tools.context import ChannelContext, bind, line_metadata

if TYPE_CHECKING:
    from linepy.client.square_message import SquareMessage
    from linepy.client.talk_message import TalkMessage

logger = logging.getLogger(__name__)

MAX_IMAGE_BYTES = 5 * 1024 * 1024
_STICKER_URL = "https://stickershop.line-scdn.net/stickershop/v1/sticker/{sticker_id}/android/sticker.png"
RESET_COMMANDS = {"/reset", "重置對話", "重新開始"}
RESET_REPLY = "好，這個聊天室的對話記憶已清空，重新開始吧"

_DENIED_CACHE: set[str] = set()


def authorized(from_mid: str, *, label: str = "user") -> bool:
    """Whitelist check shared by Talk and Square."""
    allowed = settings.allowed_line_user_mids
    if not allowed:
        logger.debug("ALLOWED_LINE_USERS is empty — LINE channel is open to everyone")
        return True

    if from_mid in allowed:
        return True

    if from_mid not in _DENIED_CACHE:
        _DENIED_CACHE.add(from_mid)
        logger.warning("Unauthorized LINE %s: %s", label, from_mid)
    return False


def mid_to_user_id(mid: str) -> int:
    """Convert a chat MID to a process-stable int for session routing.

    Python's built-in ``hash()`` is salted per process, so the old version
    created a new OMP session directory after every restart. A digest keeps
    one session per chat across restarts.
    """
    digest = hashlib.blake2b(mid.encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") % (10**15)


def session_mid(event: TalkMessage) -> str:
    """Pick the Talk conversation key: group/room MID or DM partner MID."""
    if event.to_type in (1, 2):  # ROOM / GROUP
        return event.to_mid
    return event.from_mid


def is_reset_command(text: str, bot_name: str | None = None) -> bool:
    """Return True for /reset or Chinese equivalents, with an optional mention."""
    name = (bot_name if bot_name is not None else settings.line_bot_name).strip()
    mentions = (f"@{name}", f"＠{name}") if name else ()
    normalized = text
    for token in mentions:
        normalized = normalized.replace(token, "")
    return normalized.strip().lower() in RESET_COMMANDS


def record_inbound_event(
    event: TalkMessage | SquareMessage,
    chat_id: str,
    *,
    is_square: bool,
    sender_display_name: str = "",
) -> bool:
    sender = str(sender_display_name or getattr(event, "sender_display_name", "") or "")
    return record_inbound(
        chat_id,
        InboundRecord(
            message_id=event.id,
            sender_mid=event.from_mid,
            content_type=event.content_type,
            text=event.text or "",
            content_metadata=event.content_metadata or {},
            is_square=is_square,
            received_at=time.time(),
            sender_display_name=sender,
        ),
    )


async def download_sticker(sticker_id: str) -> bytes:
    """Download a LINE sticker PNG by sticker id; return empty on failure."""
    if not sticker_id:
        return b""
    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            response = await http.get(_STICKER_URL.format(sticker_id=sticker_id))
            response.raise_for_status()
            return response.content
    except Exception:
        logger.debug("Failed to download sticker %s", sticker_id, exc_info=True)
        return b""


async def _quoted_from_bot(message: object) -> bool:
    """Return True when a fetched quoted message belongs to the bot."""
    try:
        value = getattr(message, "is_my_message", False)
        if inspect.isawaitable(value):
            value = await value
        return bool(value)
    except Exception:
        logger.debug("Failed to identify quoted bot message", exc_info=True)
        return False


async def resolve_quote(
    related_message_id: str | None,
    chat_id: str,
    *,
    is_square: bool = False,
) -> tuple[str, list[tuple[bytes, str]]]:
    """Translate a quoted message id into prompt prefix + image attachments.

    Prefer the in-memory cache (free); on a miss, ask the LINE API for the
    chat's recent messages and scan for the id. LINE has no fetch-by-id RPC,
    so this is the only way to recover quotes after a restart or eviction.
    """
    if not related_message_id:
        return "", []

    message = None
    is_from_bot = False
    quoted = lookup(chat_id, related_message_id)
    if quoted is not None:
        sender = str(quoted.sender_display_name or "").strip() or quoted.sender_mid
        content_type = quoted.content_type
        text = quoted.text
        metadata = quoted.content_metadata or {}
        message_id = quoted.message_id
        is_square = quoted.is_square
        client = get_client()
        if client is not None:
            if is_square:
                my_mid = getattr(client, "_square_member_mid_cache", {}).get(chat_id, "")
            else:
                base = getattr(client, "base", None)
                profile = getattr(base, "profile", None)
                my_mid = getattr(profile, "mid", "") if profile is not None else ""
            is_from_bot = bool(my_mid and quoted.sender_mid == my_mid)
    else:
        client = get_client()
        if client is None:
            return "", []
        message = await client.fetch_message(chat_id, related_message_id, is_square=is_square)
        if message is None:
            return "", []
        sender = str(getattr(message, "sender_display_name", "") or "").strip() or str(message.from_mid)
        content_type = message.content_type
        text = message.text
        metadata = getattr(message, "content_metadata", {}) or {}
        message_id = message.id

    if message is not None and await _quoted_from_bot(message):
        is_from_bot = True

    if is_from_bot:
        # Square quotes often carry the bot's member MID instead of its display
        # name. Normalize it so the reply gate can recognize "quote of bot".
        sender = settings.line_bot_name

    if not is_square and message is not None and sender == str(message.from_mid):
        client = get_client()
        if client is not None:
            sender = await resolve_talk_sender_name(client, str(message.from_mid)) or sender

    if content_type == 0:
        snippet = (text or "").strip()
        if not snippet:
            return "", []
        snippet = snippet if len(snippet) <= 500 else snippet[:500] + "…"
        return f"[Replied-to message from {sender}]: {snippet}\n\n", []

    if content_type == 1:
        client = get_client()
        if client is None:
            return "", []
        if message is None:
            message = await client.fetch_message(chat_id, message_id, is_square=is_square)
        if message is not None and not is_square and hasattr(message, "get_data"):
            try:
                data, _meta = await message.get_data()
            except Exception:
                logger.exception("Failed to download quoted E2EE image %s", message_id)
                data = b""
        else:
            try:
                data, _meta = await client.base.obs.download_message_data(
                    message_id=message_id,
                    is_preview=False,
                    is_square=is_square,
                )
            except Exception:
                logger.exception("Failed to download quoted image %s", message_id)
                return "", []
        if not data:
            return f"[Replied-to image from {sender}, download failed]\n\n", []
        if len(data) > MAX_IMAGE_BYTES:
            logger.warning(
                "Quoted image %s is %d bytes, exceeds %d limit; skipping attach",
                message_id,
                len(data),
                MAX_IMAGE_BYTES,
            )
            return f"[Replied-to image from {sender}, too large to attach]\n\n", []
        return f"[Replied-to image from {sender}]\n\n", [(data, "image/jpeg")]

    if content_type == 7:
        sticker_id = str(metadata.get("STKID") or metadata.get("stickerId") or "")
        data = await download_sticker(sticker_id)
        if data and len(data) <= MAX_IMAGE_BYTES:
            return f"[Replied-to sticker from {sender}]\n\n", [(data, "image/png")]
        return f"[Replied-to sticker from {sender}]\n\n", []

    type_name = {2: "video", 3: "audio", 14: "file"}.get(content_type, "media")
    return f"[Replied-to {type_name} from {sender}]\n\n", []


async def run_agent_turn(
    user_id: int,
    message: str,
    attachments: list[tuple[bytes, str]] | None = None,
    channel_ctx: ChannelContext | None = None,
) -> str:
    """Run one agent turn under the LINE reply lock and active-context holder."""
    from keypal.channels.line import get_reply_lock
    from keypal.tools.server import set_active_ctx

    chat_id = channel_ctx.chat_id if channel_ctx else ""
    kind: str | None = None
    if channel_ctx is not None:
        route = line_metadata(channel_ctx)
        chat_id = str(route.get("session_mid") or chat_id)
        if route.get("is_square"):
            kind = "square"
        else:
            kind = {0: "dm", 1: "room", 2: "group"}.get(int(route.get("to_type", 0) or 0), "group")
    service = pick_chat_service(chat_id, attachments, kind=kind)

    if channel_ctx is None:
        return await service.reply(user_id, message, attachments=attachments)

    async with get_reply_lock(chat_id):
        set_active_ctx(channel_ctx)
        try:
            with bind(channel_ctx):
                response = await service.reply(user_id, message, attachments=attachments)
        finally:
            set_active_ctx(None)
    if channel_ctx.sent_messages > 0 or channel_ctx.no_reply:
        return ""
    if response.strip() in channel_ctx.sent_texts:
        return ""
    return response


def build_prompt(
    *,
    rhythm_text: str,
    image_catalog: str,
    profile_text: str,
    recent_prefix: str,
    quote_prefix: str,
    emotion_text: str,
    now_text: str,
    body: str,
) -> str:
    """Assemble the stable-to-dynamic prompt blocks in cache-friendly order."""
    return rhythm_text + image_catalog + profile_text + recent_prefix + quote_prefix + emotion_text + now_text + body


async def send_reply(
    event: Any,
    text: str,
    *,
    chat_id: str,
    route: dict[str, Any],
    is_square: bool,
) -> dict:
    """Send a final reply with mention metadata."""
    client = getattr(event, "_client", None)
    mention_meta: dict[str, str] = {}
    if client is not None:
        text, mention_meta = await build_mention_metadata(client, chat_id, route, text)

    if is_square:
        sent = await event.reply(text=text, content_metadata=mention_meta or None)
    else:
        sent = await event.reply(text, content_metadata=mention_meta or None)

    return sent
