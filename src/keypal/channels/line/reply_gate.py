"""Persona-driven reply gate for LINE messages.

DMs always pass. Group/Square messages are decided by the cheap triage model,
except that an explicit @mention or a quote/reply of the assistant itself
passes automatically. Other quotes go through triage.
"""

from __future__ import annotations

import logging

from keypal.channels.line.inbound_cache import format_triage_recent_prefix
from keypal.channels.line.profile import profile_prefix
from keypal.config import settings
from keypal.services.chat_profile import ChatProfile, policy_for_chat_type
from keypal.services.triage import TriageService

logger = logging.getLogger(__name__)

_triage = TriageService()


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

    An explicit @mention always passes. Quotes still go through triage; a
    quote of the assistant gets an extra positive bias because it is a direct
    continuation.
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

    quote_of_bot = bool(quote_prefix.strip() and _quote_from_bot(quote_prefix, settings.line_bot_name))
    if quote_prefix.strip():
        logger.info(
            "[Gate] chat=%s quote_of_bot=%s quote=%s",
            chat_id,
            quote_of_bot,
            quote_prefix.replace("\n", " ")[:120],
        )

    if content_type == 1 and not quote_prefix.strip():
        logger.info("[Gate] chat=%s reply=False reason=unquoted_image", chat_id)
        return False

    recent = format_triage_recent_prefix(
        history_chat_id,
        exclude_message_id=current_message_id,
        full_limit=settings.triage_recent_full,
        compact_limit=settings.triage_recent_compact,
    )
    decision = await _triage.decide(
        chat_id=profile.facts.chat_id or chat_id,
        profile_text=profile_prefix(profile),
        recent_text=recent,
        quote_text=quote_prefix,
        quote_of_bot=quote_of_bot,
        new_message=new_message,
        system_prompt=system_prompt,
    )
    logger.info("[Gate] chat=%s reply=%s reason=%s", chat_id, decision.reply, decision.reason)
    return decision.reply
