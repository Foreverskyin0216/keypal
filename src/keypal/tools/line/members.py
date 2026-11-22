"""LINE member listing tool."""

from __future__ import annotations

import asyncio
import json
import logging

from keypal.tools.line.common import _error, _is_square, _line_ctx, _ok

logger = logging.getLogger(__name__)


def _talk_member_list(chat: dict) -> list[dict[str, str]]:
    members_raw = chat.get(7) or chat.get("members") or []
    out: list[dict[str, str]] = []
    if isinstance(members_raw, list):
        for member in members_raw:
            if not isinstance(member, dict):
                continue
            mid = member.get(1) or member.get("mid") or ""
            name = (
                member.get(22)
                or member.get("displayName")
                or member.get("display_name")
                or member.get(27)
                or member.get("displayNameOverridden")
                or member.get(20)
                or ""
            )
            if mid:
                out.append({"mid": mid, "display_name": str(name)})
    if out:
        return out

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


_DEFAULT_MEMBER_LIMIT = 100
_MAX_MEMBER_LIMIT = 200


def _int_arg(args: dict, name: str, default: int, *, low: int, high: int) -> int:
    try:
        value = int(args.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


async def _list_chat_members(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    members: list[dict[str, str]] = []
    try:
        if _is_square(event):
            from keypal.channels.line.mentions import fetch_members

            members = await fetch_members(client, event.square_chat_mid, {"is_square": True})
        else:
            to_type = getattr(event, "to_type", 0)
            if to_type in (1, 2):
                from keypal.channels.line.mentions import resolve_talk_member_names

                chat = await client.base.talk.get_chat(event.to_mid, with_members=True)
                members = await resolve_talk_member_names(client, _talk_member_list(chat))
            else:
                partner = event.from_mid
                contact = await client.base.talk.get_contact(partner)
                if isinstance(contact, dict):
                    name = (
                        contact.get(22)
                        or contact.get("displayName")
                        or contact.get("display_name")
                        or contact.get(27)
                        or contact.get("displayNameOverridden")
                        or contact.get(20)
                        or ""
                    )
                    members = [{"mid": partner, "display_name": str(name)}]
                else:
                    members = [{"mid": partner, "display_name": ""}]
    except Exception as e:
        logger.exception("list_chat_members failed for chat %s", ctx.chat_id)
        return _error(f"list_chat_members failed: {e}")

    if members:
        from keypal.channels.line.profile import profile_id_from_ctx
        from keypal.services import chat_profile

        await asyncio.to_thread(
            chat_profile.PROFILE_STORE.set_member_stats,
            profile_id_from_ctx(ctx),
            len(members),
            [member["mid"] for member in members],
        )

    limit = _int_arg(args, "limit", _DEFAULT_MEMBER_LIMIT, low=1, high=_MAX_MEMBER_LIMIT)
    offset = _int_arg(args, "offset", 0, low=0, high=max(0, len(members)))
    page = members[offset : offset + limit]
    payload = {
        "total": len(members),
        "offset": offset,
        "limit": limit,
        "members": page,
        "truncated": offset + len(page) < len(members),
    }
    return _ok(json.dumps(payload, ensure_ascii=False))
