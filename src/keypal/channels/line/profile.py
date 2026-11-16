"""LINE adapters for the per-chat profile store.

The profile is derived from the event, never written by the user. Talk DMs
key on the conversation partner; groups/rooms key on the chat MID; Squares
key on the square chat MID.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from keypal.config import settings
from keypal.services import chat_profile
from keypal.services.chat_profile import ChatFacts, ChatProfile, policy_for_chat_type, render_profile

if TYPE_CHECKING:
    from keypal.tools.context import ChannelContext


def _to_type(event: Any) -> int:
    try:
        return int(getattr(event, "to_type", 0) or 0)
    except (TypeError, ValueError):
        return 0


def talk_profile_id(event: Any) -> str:
    """Return the stable profile key for a Talk event."""
    if _to_type(event) in (1, 2):  # ROOM / GROUP
        return str(getattr(event, "to_mid", "") or "")
    return str(getattr(event, "from_mid", "") or "")


def square_profile_id(event: Any) -> str:
    return str(getattr(event, "square_chat_mid", "") or "")


def facts_from_talk(event: Any) -> ChatFacts:
    to_type = _to_type(event)
    chat_type = "dm" if to_type == 0 else ("room" if to_type == 1 else "group")
    return ChatFacts(
        chat_id=talk_profile_id(event),
        channel="line",
        chat_type=chat_type,
        title="",
        bot_role=settings.profile_bot_role,
        language=settings.profile_language,
        member_count=None,
        roster_digest="",
    )


def facts_from_square(event: Any) -> ChatFacts:
    return ChatFacts(
        chat_id=square_profile_id(event),
        channel="line",
        chat_type="square",
        title="",
        bot_role=settings.profile_bot_role,
        language=settings.profile_language,
        member_count=None,
        roster_digest="",
    )


def get_or_create_talk_profile(event: Any) -> ChatProfile:
    return chat_profile.PROFILE_STORE.get_or_create(facts_from_talk(event))


def get_or_create_square_profile(event: Any) -> ChatProfile:
    return chat_profile.PROFILE_STORE.get_or_create(facts_from_square(event))


async def get_or_create_talk_profile_async(event: Any) -> ChatProfile:
    """Create/refresh a Talk profile without blocking the event loop."""
    facts = facts_from_talk(event)
    return await asyncio.to_thread(chat_profile.PROFILE_STORE.get_or_create, facts)


async def get_or_create_square_profile_async(event: Any) -> ChatProfile:
    """Create/refresh a Square profile without blocking the event loop."""
    facts = facts_from_square(event)
    return await asyncio.to_thread(chat_profile.PROFILE_STORE.get_or_create, facts)


def profile_prefix(profile: ChatProfile) -> str:
    """Render the stable profile block for the main agent's prompt."""
    return render_profile(profile, policy_for_chat_type(profile.facts.chat_type))


def profile_id_from_ctx(ctx: ChannelContext) -> str:
    """Resolve the profile key for a tool call from the bound context."""
    raw = getattr(ctx, "raw", None)
    if raw is None:
        return ctx.chat_id

    square_chat_mid = getattr(raw, "square_chat_mid", "")
    if square_chat_mid:
        return str(square_chat_mid)

    to_type = _to_type(raw)
    if to_type in (1, 2):
        return str(getattr(raw, "to_mid", "") or ctx.chat_id)
    return str(getattr(raw, "from_mid", "") or ctx.chat_id)
