"""Handler for incoming Talk (DM / group / room) messages."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from keypal.channels.line import get_client, line_triage_prompt
from keypal.channels.line.architecture import is_architecture_command, send_architecture
from keypal.channels.line.compact import compact_chat, is_compact_command
from keypal.channels.line.handlers.common import (
    MAX_IMAGE_BYTES,
    RESET_REPLY,
    authorized,
    build_prompt,
    download_sticker,
    is_reset_command,
    mid_to_user_id,
    record_inbound_event,
    resolve_quote,
    run_agent_turn,
    send_reply,
    session_mid,
)
from keypal.channels.line.images import render_catalog
from keypal.channels.line.inbound_cache import (
    format_recent_prefix,
    last_agent_message_id,
    mark_agent_message,
)
from keypal.channels.line.mentions import resolve_talk_sender_name
from keypal.channels.line.mood import mood_chat, parse_mood_command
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


async def handle_talk_message(event: TalkMessage) -> None:
    """Handle an incoming Talk message."""
    from_mid = event.from_mid
    if not authorized(from_mid, label="user"):
        return

    client = get_client()
    sender_name = await resolve_talk_sender_name(client, from_mid) if client is not None else from_mid
    if not record_inbound_event(
        event,
        session_mid(event),
        is_square=False,
        sender_display_name=sender_name,
    ):
        logger.debug("Skipping duplicate Talk message %s", event.id)
        return

    profile = await get_or_create_talk_profile_async(event)
    chat_profile.PROFILE_STORE.record_message(profile.facts.chat_id)

    text = event.text or ""
    from keypal.channels.line.info import build_info_text, is_info_command

    if is_architecture_command(text, settings.line_bot_name, require_mention=event.to_type != 0):
        await send_architecture(event, is_square=False)
        return

    if is_compact_command(text, settings.line_bot_name, require_mention=event.to_type != 0):
        await compact_chat(session_mid(event), is_square=False, event=event)
        return

    if is_info_command(text, settings.line_bot_name, require_mention=event.to_type != 0):
        try:
            await event.reply(await build_info_text(session_mid(event), profile))
        except Exception:
            logger.exception("Failed to send /info report")
        return

    mood_argument = parse_mood_command(text, settings.line_bot_name)
    if mood_argument is not None:
        await mood_chat(session_mid(event), mood_argument, event=event, is_square=False)
        return

    if is_reset_command(text, settings.line_bot_name):
        from keypal.channels.line import reset_chat_services

        await reset_chat_services(session_mid(event), purge=True)
        try:
            await event.reply(RESET_REPLY)
        except Exception:
            logger.exception("Failed to send /reset acknowledgement")
        return

    raw = event.raw or {}
    related = raw.get(_FIELD_RELATED_MESSAGE_ID) or raw.get("relatedMessageId")
    quote_prefix, attachments = await resolve_quote(related, session_mid(event))
    if not await should_reply(
        is_my_message=event.is_my_message,
        content_type=event.content_type,
        text=event.text or "",
        chat_id=event.to_mid,
        history_chat_id=event.to_mid,
        current_message_id=event.id,
        is_dm=event.to_type == 0,
        profile=profile,
        new_message=f"[{sender_name}]: {event.text or ''}",
        system_prompt=line_triage_prompt(),
        quote_prefix=quote_prefix,
    ):
        return

    text = event.text or ""
    attachments = list(attachments)
    image_note = ""
    sticker_note = ""
    if event.content_type == 1:
        try:
            data, _meta = await event.get_data()
        except Exception:
            logger.exception("Failed to download Talk image %s", event.id)
            data = b""
        if data and len(data) <= MAX_IMAGE_BYTES:
            attachments.append((data, "image/jpeg"))
            image_note = f"[{sender_name} sent an image]"
        elif data:
            logger.warning("Talk image %s is %d bytes, exceeds %d limit", event.id, len(data), MAX_IMAGE_BYTES)
            image_note = f"[{sender_name} sent an image, too large to attach]"
        else:
            image_note = f"[{sender_name} sent an image, download failed]"

    if event.content_type == 7:
        sticker_id = str((event.content_metadata or {}).get("STKID") or "")
        data = await download_sticker(sticker_id)
        if data and len(data) <= MAX_IMAGE_BYTES:
            attachments.append((data, "image/png"))
            sticker_note = f"[{sender_name} sent a sticker]"
        else:
            sticker_note = f"[{sender_name} sent a sticker, download failed]"

    note = image_note or sticker_note
    body = f"{note} {text}".strip() if note else text
    user_id = mid_to_user_id(session_mid(event))

    logger.info("LINE talk message from %s (%s): %s", sender_name, from_mid, text[:80] or note[:80])

    rhythm = await ensure_today_rhythm()
    rhythm_text = render_rhythm(rhythm) if rhythm is not None else ""
    emotion_text = (
        emotion.render_emotion(await emotion.get_state_async(profile.facts.chat_id, rhythm=rhythm))
        if settings.emotion_enabled
        else ""
    )
    image_catalog = await asyncio.to_thread(render_catalog)

    recent_prefix = (
        ""
        if event.to_type == 0
        else format_recent_prefix(
            event.to_mid,
            exclude_message_id=event.id,
            since_message_id=last_agent_message_id(event.to_mid),
        )
    )
    full_text = build_prompt(
        rhythm_text=rhythm_text,
        image_catalog=image_catalog,
        profile_text=profile_prefix(profile),
        recent_prefix=recent_prefix,
        quote_prefix=quote_prefix,
        emotion_text=emotion_text,
        now_text=render_now(),
        body=body,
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
            logger.info("LINE talk reply for %s: %d chars", event.to_mid[:16], len(response))
            route = line_metadata(channel_ctx)
            await send_reply(
                event,
                response,
                chat_id=str(route.get("session_mid") or event.to_mid),
                route=route,
                is_square=False,
            )
        else:
            logger.info("LINE talk no final text for %s", event.to_mid[:16])
    except Exception:
        logger.exception("Failed to process LINE message from %s", from_mid)
    finally:
        if event.to_type != 0:
            mark_agent_message(event.to_mid, event.id)
