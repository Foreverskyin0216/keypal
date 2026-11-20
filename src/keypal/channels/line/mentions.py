"""Build LINE mention metadata from plain ``@DisplayName`` tokens.

The AI writes normal text with ``@Alice``; this module resolves the display
name to the chat member MID and emits the ``MENTION`` content metadata LINE
expects. Offsets are UTF-16 code units, matching LINE's client.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 300
_MEMBERS_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
_NAME_CACHE: dict[str, tuple[float, str]] = {}

# Raw OpType values that can change a Talk chat's members or display names.
# Membership events clear the whole small cache; parsing per-chat ids from
# every payload variant is not worth the complexity.
_TALK_MEMBERSHIP_EVENTS = frozenset(
    {
        2,  # NOTIFIED_UPDATE_PROFILE
        5,  # NOTIFIED_ADD_CONTACT
        11,  # NOTIFIED_UPDATE_GROUP
        13,  # NOTIFIED_INVITE_INTO_GROUP
        15,  # NOTIFIED_LEAVE_GROUP
        17,  # NOTIFIED_ACCEPT_GROUP_INVITATION
        19,  # NOTIFIED_KICKOUT_FROM_GROUP
        22,  # NOTIFIED_INVITE_INTO_ROOM
        24,  # NOTIFIED_LEAVE_ROOM
        49,  # UPDATE_CONTACT
        60,  # NOTIFIED_JOIN_CHAT
        61,  # NOTIFIED_LEAVE_CHAT
        122,  # NOTIFIED_UPDATE_CHAT
        124,  # NOTIFIED_INVITE_INTO_CHAT
        126,  # NOTIFIED_CANCEL_CHAT_INVITATION
        128,  # NOTIFIED_DELETE_SELF_FROM_CHAT
        130,  # NOTIFIED_ACCEPT_CHAT_INVITATION
        133,  # NOTIFIED_DELETE_OTHER_FROM_CHAT
        141,  # NOTIFIED_UPDATE_PROFILE_CONTENT
    }
)

# Raw SquareEventType values that can change Square chat membership or names.
_SQUARE_MEMBERSHIP_EVENTS = frozenset(
    {
        2,  # NOTIFIED_JOIN_SQUARE_CHAT
        3,  # NOTIFIED_INVITE_INTO_SQUARE_CHAT
        4,  # NOTIFIED_LEAVE_SQUARE_CHAT
        7,  # NOTIFIED_UPDATE_SQUARE_MEMBER_PROFILE
        11,  # NOTIFIED_UPDATE_SQUARE_MEMBER
        12,  # NOTIFIED_UPDATE_SQUARE_CHAT
        14,  # NOTIFIED_UPDATE_SQUARE_CHAT_MEMBER
        16,  # NOTIFIED_CREATE_SQUARE_CHAT_MEMBER
        19,  # NOTIFIED_KICKOUT_FROM_SQUARE
        22,  # NOTIFICATION_JOINED
        26,  # NOTIFICATION_KICKED_OUT
    }
)


def _event_type(event: dict) -> object:
    if not isinstance(event, dict):
        return None
    return event.get(3) or event.get("type")


def invalidate_members_cache() -> None:
    """Clear cached member lists after a membership or profile change."""
    _MEMBERS_CACHE.clear()
    _NAME_CACHE.clear()


def invalidate_members_on_talk_event(event: dict) -> None:
    """Invalidate the member cache when a Talk membership event arrives."""
    if _event_type(event) in _TALK_MEMBERSHIP_EVENTS:
        invalidate_members_cache()


def invalidate_members_on_square_event(event: dict) -> None:
    """Invalidate the member cache when a Square membership event arrives."""
    if _event_type(event) in _SQUARE_MEMBERSHIP_EVENTS:
        invalidate_members_cache()


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _contact_name(item: dict) -> str:
    """Extract a display name from Contact (22/27) or Profile (20)."""
    return str(
        item.get(22)
        or item.get("displayName")
        or item.get("display_name")
        or item.get(27)
        or item.get("displayNameOverridden")
        or item.get(20)
        or ""
    )


async def resolve_talk_sender_name(client: Any, mid: str) -> str:
    """Resolve one Talk sender's display name with a short cache."""
    if not mid:
        return ""
    now = time.monotonic()
    cached = _NAME_CACHE.get(mid)
    if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]
    try:
        contact = await client.base.talk.get_contact(mid)
    except Exception:
        logger.debug("talk sender lookup failed for %s", mid, exc_info=True)
        return mid
    name = _contact_name(contact) if isinstance(contact, dict) else ""
    name = name or mid
    _NAME_CACHE[mid] = (now, name)
    return name


def _talk_members(chat: dict) -> list[dict[str, str]]:
    # Legacy/test shape: field 7 is a list of member dicts. Real LINE Chat
    # puts member mids under extra(8).groupExtra(1).memberMids(4) as a map.
    raw = chat.get(7) or chat.get("members") or []
    members: list[dict[str, str]] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            mid = item.get(1) or item.get("mid") or ""
            name = _contact_name(item)
            if mid:
                members.append({"mid": str(mid), "display_name": name})
    if members:
        return members

    extra = chat.get(8) or chat.get("extra") or {}
    if not isinstance(extra, dict):
        return []
    group_extra = extra.get(1) or extra.get("groupExtra") or {}
    if not isinstance(group_extra, dict):
        return []
    mids = group_extra.get(4) or group_extra.get("memberMids") or {}
    if isinstance(mids, dict):
        mids = list(mids.keys())
    if not isinstance(mids, list):
        return []
    return [{"mid": str(mid), "display_name": ""} for mid in mids if mid]


async def resolve_talk_member_names(client: Any, members: list[dict[str, str]]) -> list[dict[str, str]]:
    """Fill Talk member display names via getContacts when only mids exist."""
    if not members or all(member.get("display_name") for member in members):
        return members
    mids = [member["mid"] for member in members if member.get("mid")]
    try:
        contacts = await client.base.talk.get_contacts(mids)
    except Exception:
        logger.warning("talk contact lookup failed for %d members", len(mids), exc_info=True)
        return members
    names: dict[str, str] = {}
    for contact in contacts:
        if not isinstance(contact, dict):
            continue
        mid = contact.get(1) or contact.get("mid") or ""
        name = _contact_name(contact)
        if mid:
            names[str(mid)] = name
    return [
        {"mid": member["mid"], "display_name": names.get(member["mid"], member.get("display_name", ""))}
        for member in members
    ]


def _square_members(result: dict) -> list[dict[str, str]]:
    raw = result.get("squareMembers") or result.get("squareChatMembers") or result.get(1) or result.get(2) or []
    members: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        # SquareMember: 1=squareMemberMid, 2=squareMid, 3=displayName.
        # Do not use field 2 here — it is the Square mid, not the member mid.
        mid = item.get("squareMemberMid") or item.get("mid") or item.get(1) or ""
        name = item.get("displayName") or item.get("display_name") or item.get(3) or ""
        if mid:
            members.append({"mid": str(mid), "display_name": str(name)})
    return members


_SQUARE_MEMBER_PAGE_LIMIT = 100
_SQUARE_MEMBER_MAX_PAGES = 20


async def _fetch_square_members(client: Any, chat_id: str) -> list[dict[str, str]]:
    """Fetch every Square chat member, following continuation tokens."""
    members: list[dict[str, str]] = []
    token: str | None = None
    seen_tokens: set[str] = set()
    for _ in range(_SQUARE_MEMBER_MAX_PAGES):
        result = await client.base.square.get_square_chat_members(
            chat_id,
            limit=_SQUARE_MEMBER_PAGE_LIMIT,
            continuation_token=token,
        )
        members.extend(_square_members(result))
        token = result.get(2) or result.get("continuationToken") or ""
        if not token or token in seen_tokens:
            break
        seen_tokens.add(token)
    return members


async def fetch_members(client: Any, chat_id: str, metadata: dict[str, Any]) -> list[dict[str, str]]:
    """Fetch chat members with a short cache; failures return an empty list."""
    key = f"{chat_id}:{bool(metadata.get('is_square'))}"
    cached = _MEMBERS_CACHE.get(key)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CACHE_TTL_SECONDS:
        return cached[1]

    members: list[dict[str, str]] = []
    try:
        if metadata.get("is_square"):
            members = await _fetch_square_members(client, chat_id)
        else:
            to_type = int(metadata.get("to_type", 0) or 0)
            if to_type in (1, 2):
                chat = await client.base.talk.get_chat(chat_id, with_members=True)
                members = await resolve_talk_member_names(client, _talk_members(chat))
            else:
                mid = str(metadata.get("to_mid") or chat_id)
                contact = await client.base.talk.get_contact(mid)
                if isinstance(contact, dict):
                    members = [{"mid": mid, "display_name": _contact_name(contact)}]
    except Exception:
        logger.warning("mention member lookup failed for %s", chat_id, exc_info=True)
        return []

    _MEMBERS_CACHE[key] = (now, members)
    return members


async def build_mention_metadata(
    client: Any,
    chat_id: str,
    metadata: dict[str, Any],
    text: str,
) -> tuple[str, dict[str, str]]:
    """Return the text plus ``MENTION`` content metadata, if any."""
    if "@" not in text:
        return text, {}

    members = await fetch_members(client, chat_id, metadata)
    if not members:
        return text, {}

    mentionees: list[dict[str, str]] = []
    matched_names: set[str] = set()
    for member in sorted(members, key=lambda item: len(item["display_name"]), reverse=True):
        name = member["display_name"].strip()
        if not name or name in matched_names:
            continue
        token = f"@{name}"
        start_index = text.find(token)
        if start_index < 0:
            continue
        after = start_index + len(token)
        # Avoid matching "@Alice" inside "@Alice2"; allow CJK text without a space.
        if after < len(text) and text[after].isascii() and (text[after].isalnum() or text[after] == "_"):
            continue
        mentionees.append(
            {
                "M": member["mid"],
                "S": str(_utf16_len(text[:start_index])),
                "E": str(_utf16_len(text[:after])),
            }
        )
        matched_names.add(name)

    if not mentionees:
        return text, {}
    payload = json.dumps({"MENTIONEES": mentionees}, ensure_ascii=False, separators=(",", ":"))
    return text, {"MENTION": payload}


def reset_cache_for_tests() -> None:
    _MEMBERS_CACHE.clear()
