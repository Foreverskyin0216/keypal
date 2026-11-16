"""Handler for incoming Talk (DM / group / room) messages."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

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
    session_mid,
)
from keypal.channels.line.images import render_catalog
from keypal.channels.line.inbound_cache import format_recent_prefix
from keypal.channels.line.profile import get_or_create_talk_profile_async, profile_prefix
from keypal.channels.line.reply_gate import should_reply
from keypal.config import settings
from keypal.services import chat_profile, emotion
from keypal.services.daily_rhythm import ensure_today_rhythm, render_now, render_rhythm
from keypal.services.outbox import ScheduledItem
from keypal.services.queue import MessageQueue
from keypal.tools.context import ChannelContext, line_metadata

if TYPE_CHECKING:
    from linepy.client.talk_message import TalkMessage

logger = logging.getLogger(__name__)

# Backward-compatible aliases for tests / callers.
_mid_to_user_id = mid_to_user_id
_session_mid = session_mid
_is_reset_command = is_reset_command

_FIELD_RELATED_MESSAGE_ID = 21

message_queue = MessageQueue(handler=run_agent_turn)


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


def _bot_identity() -> tuple[str, str | None]:
    """Read the logged-in bot's MID and display name."""
    from keypal.channels.line import get_client

    client = get_client()
    if client is None or client.base.profile is None:
        return "", None
    profile = client.base.profile
    return profile.mid, getattr(profile, "display_name", None)


async def handle_talk_message(event: TalkMessage) -> None:
    """Handle an incoming Talk message."""
    from_mid = event.from_mid
    if not authorized(from_mid, label="user"):
        return

    record_inbound_event(event, event.to_mid, is_square=False)

    profile = await get_or_create_talk_profile_async(event)
    chat_profile.PROFILE_STORE.record_message(profile.facts.chat_id)

    text = event.text or ""
    if is_reset_command(text):
        from keypal.channels.line import reset_chat_services

        await reset_chat_services(session_mid(event))
        try:
            await event.reply(RESET_REPLY)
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
    user_id = mid_to_user_id(session_mid(event))

    logger.info("LINE talk message from %s: %s", from_mid, text[:80])

    rhythm = await ensure_today_rhythm()
    rhythm_text = render_rhythm(rhythm) if rhythm is not None else ""
    emotion_text = (
        emotion.render_emotion(await emotion.get_state_async(profile.facts.chat_id, rhythm=rhythm))
        if settings.emotion_enabled
        else ""
    )
    image_catalog = await asyncio.to_thread(render_catalog)

    quote_prefix, attachments = await resolve_quote(related, event.to_mid)
    recent_prefix = "" if event.to_type == 0 else format_recent_prefix(event.to_mid, exclude_message_id=event.id)
    full_text = build_prompt(
        rhythm_text=rhythm_text,
        image_catalog=image_catalog,
        profile_text=profile_prefix(profile),
        recent_prefix=recent_prefix,
        quote_prefix=quote_prefix,
        emotion_text=emotion_text,
        now_text=render_now(),
        body=text,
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
            route = line_metadata(channel_ctx)
            await send_reply(
                event,
                response,
                chat_id=str(route.get("session_mid") or event.to_mid),
                route=route,
                record_chat_id=event.to_mid,
                is_square=False,
            )
    except Exception:
        logger.exception("Failed to process LINE message from %s", from_mid)
