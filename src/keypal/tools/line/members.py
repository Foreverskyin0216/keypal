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
    for member in members_raw:
        if not isinstance(member, dict):
            continue
        mid = member.get(1) or member.get("mid") or ""
        name = member.get(20) or member.get("displayName") or member.get("display_name") or ""
        if mid:
            out.append({"mid": mid, "display_name": name})
    return out


def _square_member_list(result: dict) -> list[dict[str, str]]:
    raw = result.get("squareMembers") or result.get("squareChatMembers") or result.get(1) or result.get(2) or []
    out: list[dict[str, str]] = []
    for member in raw:
        if not isinstance(member, dict):
            continue
        # SquareMember: 1=squareMemberMid, 2=squareMid, 3=displayName.
        mid = member.get("squareMemberMid") or member.get("mid") or member.get(1) or ""
        name = member.get("displayName") or member.get("display_name") or member.get(3) or ""
        if mid:
            out.append({"mid": mid, "display_name": name})
    return out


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
            result = await client.base.square.get_square_chat_members(event.square_chat_mid)
            members = _square_member_list(result)
        else:
            to_type = getattr(event, "to_type", 0)
            if to_type in (1, 2):
                chat = await client.base.talk.get_chat(event.to_mid, with_members=True)
                members = _talk_member_list(chat)
            else:
                partner = event.from_mid
                contact = await client.base.talk.get_contact(partner)
                if isinstance(contact, dict):
                    name = contact.get(20) or contact.get("displayName") or ""
                    members = [{"mid": partner, "display_name": name}]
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

    return _ok(json.dumps(members, ensure_ascii=False))
