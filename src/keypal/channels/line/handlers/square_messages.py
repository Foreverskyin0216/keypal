"""Handler for incoming Square (OpenChat) messages."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from keypal.channels.line import get_client
from keypal.channels.line.handlers.common import (
    RESET_REPLY,
    authorized,
    build_prompt,
    is_reset_command,
    mid_to_user_id,
    record_inbound_event,
    resolve_quote,
    run_agent_turn,
    send_reply,
)
from keypal.channels.line.images import render_catalog
from keypal.channels.line.inbound_cache import format_recent_prefix
from keypal.channels.line.profile import get_or_create_square_profile_async, profile_prefix
from keypal.channels.line.reply_gate import should_reply
from keypal.config import settings
from keypal.services import chat_profile, emotion
from keypal.services.daily_rhythm import ensure_today_rhythm, render_now, render_rhythm
from keypal.services.queue import MessageQueue
from keypal.tools.context import ChannelContext, line_metadata

if TYPE_CHECKING:
    from linepy.client.square_message import SquareMessage

logger = logging.getLogger(__name__)

_is_reset_command = is_reset_command

_FIELD_INNER_MESSAGE = 1
_FIELD_RELATED_MESSAGE_ID = 21

message_queue = MessageQueue(handler=run_agent_turn)


def _inner_message(raw: dict) -> dict:
    return raw.get(_FIELD_INNER_MESSAGE) or raw.get("message") or raw


async def _bot_member_mids_for_square(square_chat_mid: str, event: SquareMessage) -> list[str]:
    """Resolve the bot's SquareMember MID for this chat."""
    client = get_client()
    if client is None:
        return []
    try:
        await event.is_my_message()
    except Exception:
        logger.debug("is_my_message lookup failed for square %s", square_chat_mid)
    cache = getattr(client, "_square_member_mid_cache", {})
    member_mid = cache.get(square_chat_mid, "")
    return [member_mid] if member_mid else []


async def handle_square_message(event: SquareMessage) -> None:
    from_mid = event.from_mid
    if not authorized(from_mid, label="Square member"):
        return

    square_chat_mid = event.square_chat_mid
    record_inbound_event(event, square_chat_mid, is_square=True)

    profile = await get_or_create_square_profile_async(event)
    chat_profile.PROFILE_STORE.record_message(profile.facts.chat_id)

    text = event.text or ""
    if is_reset_command(text):
        try:
            is_my = await event.is_my_message()
        except Exception:
            is_my = False
        if not is_my:
            from keypal.channels.line import reset_chat_services

            await reset_chat_services(square_chat_mid)
            try:
                await event.reply(text=RESET_REPLY)
            except Exception:
                logger.exception("Failed to send /reset acknowledgement")
        return

    bot_mids = await _bot_member_mids_for_square(square_chat_mid, event)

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
    user_id = mid_to_user_id(square_chat_mid)

    logger.info("LINE square message from %s in %s: %s", from_mid, square_chat_mid, text[:80])

    rhythm = await ensure_today_rhythm()
    rhythm_text = render_rhythm(rhythm) if rhythm is not None else ""
    emotion_text = (
        emotion.render_emotion(await emotion.get_state_async(profile.facts.chat_id, rhythm=rhythm))
        if settings.emotion_enabled
        else ""
    )
    image_catalog = await asyncio.to_thread(render_catalog)

    quote_prefix, attachments = await resolve_quote(related, square_chat_mid)
    recent_prefix = format_recent_prefix(square_chat_mid, exclude_message_id=event.id)
    full_text = build_prompt(
        rhythm_text=rhythm_text,
        image_catalog=image_catalog,
        profile_text=profile_prefix(profile),
        recent_prefix=recent_prefix,
        quote_prefix=quote_prefix,
        emotion_text=emotion_text,
        now_text=render_now(),
        body=f"[{sender_name}]: {text}",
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
            route = line_metadata(channel_ctx)
            await send_reply(
                event,
                response,
                chat_id=str(route.get("session_mid") or square_chat_mid),
                route=route,
                record_chat_id=square_chat_mid,
                is_square=True,
            )
    except Exception:
        logger.exception("Failed to process LINE square message from %s", from_mid)
