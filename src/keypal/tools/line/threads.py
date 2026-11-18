"""LINE Square thread tool."""

from __future__ import annotations

import logging

from keypal.tools.line.common import _error, _is_square, _line_ctx, _ok

logger = logging.getLogger(__name__)


def _square_thread_mid_from_response(result: object) -> str:
    if not isinstance(result, dict):
        return ""
    return result.get(1) or result.get("threadMid") or ""


def _extract_sent_square_message_id(result: object) -> str:
    if not isinstance(result, dict):
        return ""
    sq = result.get(1) or result.get("createdSquareMessage")
    if not isinstance(sq, dict):
        return ""
    msg = sq.get(1) or sq.get("message")
    if not isinstance(msg, dict):
        return ""
    return str(msg.get(4) or msg.get("id") or "")


async def _open_thread(args: dict) -> dict:
    """Send a new root message, then open a Square thread on it."""
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = ctx.raw
    if not _is_square(event):
        return _error("open_thread is Square-only.")

    text = str(args.get("text", "")).strip()
    if not text:
        return _error("text is required and must be non-empty.")

    thread_text = str(args.get("thread_text", "")).strip() or text

    chat_mid = event.square_chat_mid
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        sent = await client.base.square.send_message(square_chat_mid=chat_mid, text=text)
    except Exception as e:
        logger.exception("open_thread root message failed for chat %s", chat_mid)
        return _error(f"open_thread root message failed: {e}")

    root_id = _extract_sent_square_message_id(sent)
    if not root_id:
        return _error("Sent the root message but could not read its message id.")

    try:
        thread_resp = await client.base.square.get_thread_mid(chat_mid=chat_mid, message_id=root_id)
    except Exception as e:
        logger.exception("get_thread_mid failed for chat %s msg %s", chat_mid, root_id)
        return _error(f"Root message {root_id} was sent, but get_thread_mid failed: {e}")

    thread_mid = _square_thread_mid_from_response(thread_resp)
    if not thread_mid:
        return _error(f"Root message {root_id} was sent, but the server did not return a thread_mid.")

    try:
        await client.base.square.send_thread_message(
            chat_mid=chat_mid,
            thread_mid=thread_mid,
            text=thread_text,
        )
    except Exception as e:
        logger.exception("open_thread first thread message failed for chat %s thread %s", chat_mid, thread_mid)
        return _error(
            f"Root message {root_id} and thread {thread_mid} were created, but the first thread message failed: {e}"
        )

    return _ok(f"Sent root message {root_id}, opened thread {thread_mid}, and posted the first thread message.")
