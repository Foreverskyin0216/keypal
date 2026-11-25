"""LINE ``/compact`` command: force compaction of the current chat session."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from keypal.channels.line import get_chat_service, get_reply_lock
from keypal.channels.line.handlers.common import mid_to_user_id

if TYPE_CHECKING:
    from linepy.client.square_message import SquareMessage
    from linepy.client.talk_message import TalkMessage

logger = logging.getLogger(__name__)


def is_compact_command(text: str, bot_name: str, *, require_mention: bool = False) -> bool:
    """Return True for ``/compact`` optionally prefixed by the bot mention."""
    name = bot_name.strip()
    mentions = (f"@{name}", f"＠{name}") if name else ()
    if require_mention and not any(token in text for token in mentions):
        return False
    normalized = text
    for token in mentions:
        normalized = normalized.replace(token, "")
    return normalized.strip().lower() == "/compact"


async def _reply(event: TalkMessage | SquareMessage, text: str, *, is_square: bool) -> None:
    if is_square:
        await event.reply(text=text)  # type: ignore[arg-type]
    else:
        await event.reply(text)  # type: ignore[arg-type]


def _format_result(result: dict[str, Any]) -> str:
    before = result.get("tokensBefore")
    after = result.get("tokensAfter")
    if isinstance(before, int) and isinstance(after, int):
        return f"壓縮完成喵：{before:,} → {after:,} tokens"
    return "壓縮完成喵"


async def compact_chat(
    chat_id: str,
    *,
    is_square: bool,
    event: TalkMessage | SquareMessage,
) -> None:
    """Compact one chat's OMP context and report the result to the chat."""
    service = get_chat_service(chat_id, kind="square" if is_square else "group")
    try:
        async with get_reply_lock(chat_id):
            result = await service.compact(mid_to_user_id(chat_id))
    except Exception as exc:
        logger.exception("LINE /compact failed for %s", chat_id[:16])
        detail = str(exc)
        text = "目前還不需要壓縮喵，context 還很小" if "Nothing to compact" in detail else f"壓縮失敗喵：{detail}"
        await _reply(event, text, is_square=is_square)
        return

    await _reply(event, _format_result(result), is_square=is_square)
    logger.info("LINE /compact completed for %s", chat_id[:16])
