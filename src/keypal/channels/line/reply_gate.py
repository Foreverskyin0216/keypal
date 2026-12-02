"""Persona-driven reply gate for LINE messages.

DMs always pass. Group/Square messages are decided by the cheap triage model,
except that an explicit @mention or a quote/reply of the assistant itself
passes automatically. Quote auto-replies have a short per-chat cooldown so a
busy thread cannot turn every message into a reply; after the cooldown the
quote still goes through triage.
"""

from __future__ import annotations

import logging
import time

from keypal.channels.line.inbound_cache import format_recent_prefix
from keypal.channels.line.profile import profile_prefix
from keypal.config import settings
from keypal.services.chat_profile import ChatProfile, policy_for_chat_type
from keypal.services.triage import TriageService

logger = logging.getLogger(__name__)

_triage = TriageService()
_QUOTE_AUTO_COOLDOWN_SECONDS = 20.0
_last_quote_auto: dict[str, float] = {}


def _is_mention(text: str, bot_name: str) -> bool:
    name = bot_name.strip()
    if not name:
        return False
    return f"@{name}" in text or f"＠{name}" in text


def _quote_from_bot(quote_prefix: str, bot_name: str) -> bool:
    """True when the quoted message was sent by the assistant itself."""
    name = bot_name.strip()
    if not name:
        return False
    prefix = quote_prefix.strip()
    return f"from {name}" in prefix or f"from {name}," in prefix


async def should_reply(
    *,
    is_my_message: bool,
    content_type: int,
    text: str,
    chat_id: str,
    history_chat_id: str,
    current_message_id: str,
    is_dm: bool,
    profile: ChatProfile,
    new_message: str,
    system_prompt: str = "",
    quote_prefix: str = "",
) -> bool:
    """Return whether the main agent should handle this message.

    An explicit @mention always passes. A quote of the assistant passes
    automatically once per cooldown window; ordinary quotes and messages go
    through triage.
    """
    if is_my_message or content_type not in (0, 1, 7):
        return False
    if content_type == 0 and not text.strip():
        return False

    if is_dm:
        logger.debug("[Gate] chat=%s reply=True reason=dm", chat_id)
        return True

    policy = policy_for_chat_type(profile.facts.chat_type)
    if policy == "reserved":
        logger.info("[Gate] chat=%s reply=False reason=reserved", chat_id)
        return False
    if policy == "always":
        logger.info("[Gate] chat=%s reply=True reason=always", chat_id)
        return True

    if _is_mention(text, settings.line_bot_name):
        logger.info("[Gate] chat=%s reply=True reason=mention", chat_id)
        return True

    if content_type == 7:
        # Stickers carry no text for triage; stay silent unless mentioned.
        logger.info("[Gate] chat=%s reply=False reason=sticker", chat_id)
        return False

    if quote_prefix.strip() and _quote_from_bot(quote_prefix, settings.line_bot_name):
        now = time.monotonic()
        last = _last_quote_auto.get(chat_id, 0.0)
        if now - last >= _QUOTE_AUTO_COOLDOWN_SECONDS:
            _last_quote_auto[chat_id] = now
            logger.info("[Gate] chat=%s reply=True reason=quote_bot", chat_id)
            return True
        logger.info("[Gate] chat=%s quote_bot cooldown; using triage", chat_id)

    if content_type == 1 and not quote_prefix.strip():
        logger.info("[Gate] chat=%s reply=False reason=unquoted_image", chat_id)
        return False

    recent = format_recent_prefix(
        history_chat_id,
        exclude_message_id=current_message_id,
        limit=settings.triage_recent_messages,
    )
    decision = await _triage.decide(
        chat_id=profile.facts.chat_id or chat_id,
        profile_text=profile_prefix(profile),
        recent_text=recent,
        quote_text=quote_prefix,
        new_message=new_message,
        system_prompt=system_prompt,
    )
    logger.info("[Gate] chat=%s reply=%s reason=%s", chat_id, decision.reply, decision.reason)
    return decision.reply
