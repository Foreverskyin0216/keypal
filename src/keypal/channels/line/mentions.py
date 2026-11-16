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


def _utf16_len(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _talk_members(chat: dict) -> list[dict[str, str]]:
    raw = chat.get(7) or chat.get("members") or []
    members: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        mid = item.get(1) or item.get("mid") or ""
        name = item.get(20) or item.get("displayName") or item.get("display_name") or ""
        if mid:
            members.append({"mid": str(mid), "display_name": str(name)})
    return members


def _square_members(result: dict) -> list[dict[str, str]]:
    raw = result.get("squareMembers") or result.get(1) or result.get(2) or []
    members: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        mid = item.get("squareMemberMid") or item.get("mid") or item.get(2) or item.get(1) or ""
        name = item.get("displayName") or item.get("display_name") or item.get(3) or ""
        if mid:
            members.append({"mid": str(mid), "display_name": str(name)})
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
            result = await client.base.square.get_square_chat_members(chat_id)
            members = _square_members(result)
        else:
            to_type = int(metadata.get("to_type", 0) or 0)
            if to_type in (1, 2):
                chat = await client.base.talk.get_chat(chat_id, with_members=True)
                members = _talk_members(chat)
            else:
                mid = str(metadata.get("to_mid") or chat_id)
                contact = await client.base.talk.get_contact(mid)
                if isinstance(contact, dict):
                    name = contact.get(20) or contact.get("displayName") or ""
                    members = [{"mid": mid, "display_name": str(name)}]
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
