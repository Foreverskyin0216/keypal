"""Immediate outbound text tool for multi-message replies."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from keypal.tools.context import active_channel_ctx, line_metadata

logger = logging.getLogger(__name__)

SEND_MESSAGE_TOOL = "send_message"
NO_REPLY_TOOL = "no_reply"
SEND_FILE_TOOL = "send_file"
MAX_MESSAGE_CHARS = 4000
MCP_TOOL_NAMES = [f"mcp__keypal_message__{name}" for name in (SEND_MESSAGE_TOOL, NO_REPLY_TOOL)]

_ALLOWED_FILE_ROOTS = (
    Path.home() / "prototypes",
    Path.home() / "uploads",
    Path.home() / "schedules",
    Path(__file__).resolve().parents[2],  # project root
)

SEND_MESSAGE_DESCRIPTION = (
    "Send an immediate text message to the current chat. Use this when the user asks "
    "for multiple separate replies or when splitting a long answer into bubbles. "
    "Calling this suppresses the automatic final text, so send every message you "
    "want the user to see through this tool."
)

NO_REPLY_DESCRIPTION = (
    "Choose not to send any reply this turn. Use only when silence is appropriate, "
    "for example when the user explicitly asks you not to reply. Calling this "
    "suppresses the automatic final text. Do not combine it with send_message."
)

SEND_FILE_DESCRIPTION = (
    "Send a file from the host to the current chat. Use only when the user "
    "explicitly asks to receive a file. Do not send files automatically after "
    "editing code or changing files. Telegram only."
)

SEND_FILE_PROMPT_ADDON = """
## 檔案回傳
- 不要因為修改程式碼或檔案就自動回傳檔案。
- 只有在主人明確要求「把檔案傳給我」「回傳這個檔案」時，才呼叫 `send_file`。
- `send_file` 只能傳送專案、prototypes、uploads、schedules 底下的檔案。
"""

SEND_MESSAGE_PROMPT_ADDON = """
## 多則回覆與不回覆
- 預設用一般文字回覆，系統會自動送出一則。
- 若需要分成多則，呼叫 `send_message` 立即送出一則，可呼叫多次。
- 一旦使用 `send_message`，系統不會再自動送出最終文字；請把所有想說的話都用 `send_message` 送出。
- 若這一輪不適合回覆（例如主人明確要求不要回），呼叫 `no_reply`；系統不會送出最終文字。
- 不要同時呼叫 `no_reply` 和 `send_message`。
- 不需要多則或沉默時，直接回覆文字即可，不要多此一舉。
"""


@dataclass(frozen=True)
class MessageToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    json_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def _error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


async def send_message(args: dict[str, Any]) -> dict[str, Any]:
    ctx = active_channel_ctx()
    if ctx is None:
        return _error("send_message is only available while handling a chat message.")

    text = args.get("text")
    if not isinstance(text, str) or not text.strip():
        return _error("text must be a non-empty string")
    if len(text) > MAX_MESSAGE_CHARS:
        return _error(f"text is too long (max {MAX_MESSAGE_CHARS} characters)")

    try:
        if ctx.channel == "telegram":
            from keypal.channels.telegram import get_bot
            from keypal.channels.telegram.sender import TelegramSender

            bot = get_bot()
            if bot is None:
                raise RuntimeError("Telegram bot is not initialized")
            await TelegramSender(bot).send_text(ctx.chat_id, text, {})
        elif ctx.channel == "line":
            from keypal.channels.line.sender import LineSender

            await LineSender().send_text(ctx.chat_id, text, line_metadata(ctx))
        else:
            raise RuntimeError(f"Unsupported channel: {ctx.channel!r}")
    except Exception as exc:
        logger.exception("send_message failed for %s/%s", ctx.channel, ctx.chat_id)
        return _error(f"send_message failed: {exc}")

    ctx.sent_messages += 1
    return _ok("sent")


async def no_reply(args: dict[str, Any]) -> dict[str, Any]:
    ctx = active_channel_ctx()
    if ctx is None:
        return _error("no_reply is only available while handling a chat message.")
    ctx.no_reply = True
    return _ok("no reply")


def _allowed_file(raw_path: str) -> Path | None:
    try:
        resolved = Path(raw_path).expanduser().resolve()
    except OSError:
        return None
    for root in _ALLOWED_FILE_ROOTS:
        try:
            if resolved.is_relative_to(root.resolve()):
                return resolved
        except OSError:
            continue
    return None


async def send_file(args: dict[str, Any]) -> dict[str, Any]:
    ctx = active_channel_ctx()
    if ctx is None:
        return _error("send_file is only available while handling a chat message.")
    if ctx.channel != "telegram":
        return _error("send_file is only available on Telegram.")

    raw_path = args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return _error("path must be a non-empty string")

    path = _allowed_file(raw_path)
    if path is None:
        return _error("path must be under prototypes, uploads, schedules, or the project directory")

    try:
        is_file = await asyncio.to_thread(path.is_file)
    except OSError:
        is_file = False
    if not is_file:
        return _error(f"File not found: {raw_path}")

    try:
        from keypal.channels.telegram import get_bot
        from keypal.channels.telegram.sender import TelegramSender

        bot = get_bot()
        if bot is None:
            raise RuntimeError("Telegram bot is not initialized")
        await TelegramSender(bot).send_file(ctx.chat_id, str(path), {})
    except Exception as exc:
        logger.exception("send_file failed for %s", path)
        return _error(f"send_file failed: {exc}")

    return _ok(f"Sent {path.name}.")


SEND_MESSAGE_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "text": {
            "type": "string",
            "description": "Message text to send immediately (max 4000 characters).",
            "maxLength": MAX_MESSAGE_CHARS,
        }
    },
    "required": ["text"],
    "additionalProperties": False,
}

SEND_FILE_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": (
                "Host file path to send. Must be under prototypes, uploads, schedules, or the project directory."
            ),
        }
    },
    "required": ["path"],
    "additionalProperties": False,
}

MESSAGE_TOOL_SPECS: tuple[MessageToolSpec, ...] = (
    MessageToolSpec(
        name=SEND_MESSAGE_TOOL,
        description=SEND_MESSAGE_DESCRIPTION,
        parameters={"text": str},
        json_schema=SEND_MESSAGE_JSON_SCHEMA,
        handler=send_message,
    ),
    MessageToolSpec(
        name=NO_REPLY_TOOL,
        description=NO_REPLY_DESCRIPTION,
        parameters={},
        json_schema={"type": "object", "properties": {}, "additionalProperties": False},
        handler=no_reply,
    ),
    MessageToolSpec(
        name=SEND_FILE_TOOL,
        description=SEND_FILE_DESCRIPTION,
        parameters={"path": str},
        json_schema=SEND_FILE_JSON_SCHEMA,
        handler=send_file,
    ),
)


def build_message_mcp_server(include_file: bool = False):
    """Construct the in-proc SDK MCP server for immediate messaging tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    specs = [spec for spec in MESSAGE_TOOL_SPECS if include_file or spec.name != SEND_FILE_TOOL]
    return create_sdk_mcp_server(
        name="keypal_message",
        tools=[tool(spec.name, spec.description, spec.parameters)(spec.handler) for spec in specs],
    )
