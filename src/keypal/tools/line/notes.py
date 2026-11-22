"""LINE Note (記事本) tools."""

from __future__ import annotations

import json
import logging
from typing import Any

from keypal.tools.line.common import _error, _is_square, _line_ctx, _ok

logger = logging.getLogger(__name__)

_NOTE_LIST_LIMIT = 20
_NOTE_TEXT_CAP = 400
_NOTE_READ_CAP = 6000

_NOTE_LIKE_TYPES = {
    1: "1001",  # love
    2: "1003",  # like / good
    3: "1002",  # haha / funny
    4: "1004",  # wow / amazing
    5: "1006",  # sad
}


async def _resolve_note_target() -> tuple[dict | None, Any, str]:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx, None, ""

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle."), None, ""

    try:
        if _is_square(event):
            response = await client.base.square.get_square_chat(event.square_chat_mid)
            square_chat = response.get(1) or response.get("squareChat") or {}
            home_id = square_chat.get(2) or square_chat.get("squareMid") or ""
            if not home_id:
                return _error("Could not resolve the Square MID for this chat."), client, ""
            return None, client, str(home_id)
        to_type = getattr(event, "to_type", 0)
        if to_type not in (1, 2):
            return _error("Notes are only available in Talk groups/rooms and Squares."), client, ""
        return None, client, str(getattr(event, "to_mid", "") or "")
    except Exception as e:
        logger.exception("note target resolution failed for chat %s", ctx.chat_id)
        return _error(f"note target resolution failed: {e}"), client, ""


async def _create_note(args: dict) -> dict:
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None

    text = str(args.get("text", "")).strip()
    if not text:
        return _error("text is required")
    if len(text) > 2000:
        return _error("text exceeds 2000 characters")

    try:
        result = await client.base.timeline.create_note_post(home_id, text)
    except Exception as e:
        logger.exception("create_note failed for %s", home_id)
        return _error(f"create_note failed: {e}")

    post_id = ""
    if isinstance(result, dict):
        raw = result.get("result")
        if isinstance(raw, dict):
            post_id = str(raw.get("postId") or raw.get("postID") or "")
    suffix = f" (post {post_id})" if post_id else ""
    return _ok(f"Created note in {home_id}{suffix}.")


def _compact_note_list(result: object) -> list[dict[str, str]]:
    data = result.get("result") if isinstance(result, dict) else result
    feeds = data.get("feeds") if isinstance(data, dict) else []
    notes: list[dict[str, str]] = []
    for feed in feeds if isinstance(feeds, list) else []:
        if not isinstance(feed, dict):
            continue
        post = feed.get("post") if isinstance(feed.get("post"), dict) else {}
        info = post.get("postInfo") if isinstance(post.get("postInfo"), dict) else {}
        user = post.get("userInfo") if isinstance(post.get("userInfo"), dict) else {}
        contents = post.get("contents") if isinstance(post.get("contents"), dict) else {}
        text = str(contents.get("text") or "").strip()
        notes.append(
            {
                "post_id": str(info.get("postId") or info.get("id") or ""),
                "author": str(user.get("nickname") or ""),
                "text": text[:_NOTE_TEXT_CAP],
            }
        )
        if len(notes) >= _NOTE_LIST_LIMIT:
            break
    return notes


def _compact_note(result: object) -> dict[str, str]:
    data = result.get("result") if isinstance(result, dict) else result
    if not isinstance(data, dict):
        return {"text": str(result)[:_NOTE_READ_CAP]}
    post = data.get("post") if isinstance(data.get("post"), dict) else data
    info = post.get("postInfo") if isinstance(post.get("postInfo"), dict) else post
    user = post.get("userInfo") if isinstance(post.get("userInfo"), dict) else {}
    contents = post.get("contents") if isinstance(post.get("contents"), dict) else post
    text = str(contents.get("text") or "").strip()
    return {
        "post_id": str(info.get("postId") or info.get("id") or ""),
        "author": str(user.get("nickname") or ""),
        "text": text[:_NOTE_READ_CAP],
    }


async def _list_notes(args: dict) -> dict:
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    try:
        result = await client.base.timeline.list_note_posts(home_id)
    except Exception as e:
        logger.exception("list_notes failed for %s", home_id)
        return _error(f"list_notes failed: {e}")
    notes = _compact_note_list(result)
    return _ok(json.dumps({"notes": notes, "truncated": len(notes) >= _NOTE_LIST_LIMIT}, ensure_ascii=False))


async def _read_note(args: dict) -> dict:
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    try:
        result = await client.base.timeline.get_note_post(home_id, post_id)
    except Exception as e:
        logger.exception("read_note failed for %s/%s", home_id, post_id)
        return _error(f"read_note failed: {e}")
    return _ok(json.dumps(_compact_note(result), ensure_ascii=False))


async def _react_note(args: dict) -> dict:
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None

    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    reaction_type = args.get("reaction_type")
    if not isinstance(reaction_type, int) or reaction_type not in _NOTE_LIKE_TYPES:
        return _error("reaction_type must be one of: 1=love, 2=like, 3=haha, 4=wow, 5=sad")

    try:
        await client.base.timeline.react_note_post(home_id, post_id, _NOTE_LIKE_TYPES[reaction_type])
    except Exception as e:
        logger.exception("react_note failed for %s/%s", home_id, post_id)
        return _error(f"react_note failed: {e}")
    return _ok(f"Reacted to note {post_id}.")


async def _delete_note(args: dict) -> dict:
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    try:
        await client.base.timeline.delete_note_post(home_id, post_id)
    except Exception as e:
        logger.exception("delete_note failed for %s/%s", home_id, post_id)
        return _error(f"delete_note failed: {e}")
    return _ok(f"Deleted note {post_id}.")
