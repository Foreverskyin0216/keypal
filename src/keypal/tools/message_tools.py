"""Immediate outbound text tool for multi-message replies."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from keypal.tools.context import active_channel_ctx, line_metadata

logger = logging.getLogger(__name__)

SEND_MESSAGE_TOOL = "send_message"
MAX_MESSAGE_CHARS = 4000
MCP_TOOL_NAMES = [f"mcp__keypal_message__{SEND_MESSAGE_TOOL}"]

SEND_MESSAGE_DESCRIPTION = (
    "Send an immediate text message to the current chat. Use this when the user asks "
    "for multiple separate replies or when splitting a long answer into bubbles. "
    "Calling this suppresses the automatic final text, so send every message you "
    "want the user to see through this tool."
)

SEND_MESSAGE_PROMPT_ADDON = """
## 多則回覆
- 預設用一般文字回覆，系統會自動送出一則。
- 若需要分成多則，呼叫 `send_message` 立即送出一則，可呼叫多次。
- 一旦使用 `send_message`，系統不會再自動送出最終文字；請把所有想說的話都用 `send_message` 送出。
- 不需要多則時，直接回覆文字即可，不要多此一舉。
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

MESSAGE_TOOL_SPECS: tuple[MessageToolSpec, ...] = (
    MessageToolSpec(
        name=SEND_MESSAGE_TOOL,
        description=SEND_MESSAGE_DESCRIPTION,
        parameters={"text": str},
        json_schema=SEND_MESSAGE_JSON_SCHEMA,
        handler=send_message,
    ),
)


def build_message_mcp_server():
    """Construct the in-proc SDK MCP server for immediate messaging tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    return create_sdk_mcp_server(
        name="keypal_message",
        tools=[tool(spec.name, spec.description, spec.parameters)(spec.handler) for spec in MESSAGE_TOOL_SPECS],
    )
