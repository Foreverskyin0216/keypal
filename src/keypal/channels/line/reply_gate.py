"""Persona-driven reply gate for LINE messages.

DMs always pass. Group/Square messages are decided by the cheap triage model,
except that an explicit @mention always passes. Quotes and replies are not
automatic yeses. Non-mentioned messages are proactive joins and are capped by
a per-chat cooldown.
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
_last_proactive: dict[str, float] = {}


def _is_mention(text: str, bot_name: str) -> bool:
    name = bot_name.strip()
    if not name:
        return False
    return f"@{name}" in text or f"＠{name}" in text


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

    An explicit @mention always passes. A quote/reply does not. Other
    non-direct messages go through the triage model and a proactive cooldown.
    """
    if is_my_message or content_type != 0 or not text.strip():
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

    now = time.monotonic()
    last = _last_proactive.get(chat_id)
    cooldown = settings.line_proactive_cooldown_seconds
    if cooldown > 0 and last is not None and now - last < cooldown:
        logger.info("[Gate] chat=%s reply=False reason=proactive_cooldown", chat_id)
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
    if decision.reply:
        _last_proactive[chat_id] = now
    logger.info("[Gate] chat=%s reply=%s reason=%s", chat_id, decision.reply, decision.reason)
    return decision.reply
