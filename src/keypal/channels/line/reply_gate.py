"""Persona-driven reply gate for LINE messages.

DMs always pass. Non-direct chats are decided by the cheap triage model, which
receives the channel's full system prompt (persona, boundaries, and rules) plus
the chat profile and recent context. There is no name/keyword shortcut.
"""

from __future__ import annotations

import logging

from keypal.channels.line.inbound_cache import format_recent_prefix
from keypal.channels.line.profile import profile_prefix
from keypal.config import settings
from keypal.services.chat_profile import ChatProfile, policy_for_chat_type
from keypal.services.triage import TriageService

logger = logging.getLogger(__name__)

_triage = TriageService()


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
) -> bool:
    """Return whether the main agent should handle this message.

    Non-direct messages go through the persona-aware triage model; a mention
    or nickname is not treated as an automatic yes. The persona prompt is the
    same one used by the main agent, so its boundaries and tone participate in
    the decision.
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

    recent = format_recent_prefix(
        history_chat_id,
        exclude_message_id=current_message_id,
        limit=settings.triage_recent_messages,
    )
    decision = await _triage.decide(
        chat_id=profile.facts.chat_id or chat_id,
        profile_text=profile_prefix(profile),
        recent_text=recent,
        new_message=new_message,
        system_prompt=system_prompt,
    )
    logger.info("[Gate] chat=%s reply=%s reason=%s", chat_id, decision.reply, decision.reason)
    return decision.reply
