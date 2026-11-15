"""Agent tools for scheduling messages and future agent turns."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from keypal.services.outbox import ScheduledItem, get_outbox

logger = logging.getLogger(__name__)

SCHEDULE_MESSAGE_TOOL = "schedule_message"
SCHEDULE_PROMPT_TOOL = "schedule_prompt"
LIST_SCHEDULES_TOOL = "list_schedules"
CANCEL_SCHEDULE_TOOL = "cancel_schedule"

MCP_TOOL_NAMES = [
    f"mcp__keypal_schedule__{name}"
    for name in (SCHEDULE_MESSAGE_TOOL, SCHEDULE_PROMPT_TOOL, LIST_SCHEDULES_TOOL, CANCEL_SCHEDULE_TOOL)
]

MAX_PENDING_PER_CHAT = 20
MAX_PAYLOAD_CHARS = 4000
MAX_HORIZON_DAYS = 365
_RECURRENCES = {"none", "daily", "weekly"}

SCHEDULE_PROMPT_ADDON = """
## 排程訊息
- `schedule_message`：在未來某個時間送出一則固定訊息。
- `schedule_prompt`：在未來某個時間讓自己重新思考並回覆（可以查資料、使用工具）。
- `when` 必須是 ISO 8601 且含時區，例如 `2026-11-16T09:00:00+08:00`。
- `recurrence` 可選 `none` / `daily` / `weekly`。
- 只能排程到當前聊天；用 `list_schedules` / `cancel_schedule` 管理。
- 建立前先確認時間與內容，不要把不確定的時間硬排。
"""


@dataclass(frozen=True)
class ScheduleToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    json_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]


def _error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _current_ctx():
    from keypal.tools.context import NoChannelContextError, current
    from keypal.tools.server import active_ctx

    ctx = active_ctx()
    if ctx is not None:
        return ctx
    try:
        return current()
    except NoChannelContextError:
        return None


def _parse_when(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("when must be an ISO 8601 timestamp with a timezone")
    due = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    due = due.astimezone(UTC)
    now = datetime.now(UTC)
    if due <= now:
        raise ValueError("when must be in the future")
    if due - now > timedelta(days=MAX_HORIZON_DAYS):
        raise ValueError(f"when is too far in the future (max {MAX_HORIZON_DAYS} days)")
    return due


def _parse_recurrence(value: Any) -> str:
    recurrence = str(value or "none").strip().lower()
    if recurrence not in _RECURRENCES:
        raise ValueError("recurrence must be one of: none, daily, weekly")
    return recurrence


def _parse_payload(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if len(value) > MAX_PAYLOAD_CHARS:
        raise ValueError(f"{field} is too long (max {MAX_PAYLOAD_CHARS} characters)")
    return value


def _metadata_for(ctx) -> dict[str, Any]:
    if ctx.channel != "line":
        return {}
    raw = ctx.raw
    is_square = getattr(raw, "square_chat_mid", None) is not None
    to_type = int(getattr(raw, "to_type", 0) or 0)
    if is_square:
        session_mid = str(raw.square_chat_mid)
        to_mid = session_mid
        thread_mid = str(getattr(raw, "thread_mid", "") or "")
    elif to_type in (1, 2):
        session_mid = str(raw.to_mid)
        to_mid = session_mid
        thread_mid = ""
    else:
        session_mid = str(raw.from_mid)
        to_mid = session_mid
        thread_mid = ""
    return {
        "is_square": is_square,
        "to_type": to_type,
        "to_mid": to_mid,
        "session_mid": session_mid,
        "thread_mid": thread_mid,
    }


async def _add_item(kind: str, payload: str, args: dict[str, Any]) -> dict[str, Any]:
    ctx = _current_ctx()
    if ctx is None:
        return _error("Scheduling is only available while handling a chat message.")

    try:
        due = _parse_when(args.get("when"))
        recurrence = _parse_recurrence(args.get("recurrence"))
    except ValueError as exc:
        return _error(str(exc))

    outbox = get_outbox()
    if await outbox.pending_count(chat_id=ctx.chat_id) >= MAX_PENDING_PER_CHAT:
        return _error(f"Too many pending schedules for this chat (max {MAX_PENDING_PER_CHAT}).")

    item = ScheduledItem(
        id=uuid.uuid4().hex[:12],
        channel=ctx.channel,
        chat_id=ctx.chat_id,
        user_id=ctx.user_id,
        kind=kind,
        payload=payload,
        due_at=due,
        recurrence=recurrence,
        metadata=_metadata_for(ctx),
    )
    await outbox.add(item)
    return _ok(
        json.dumps(
            {
                "id": item.id,
                "due_at": due.isoformat(),
                "recurrence": recurrence,
                "kind": kind,
                "chat_id": item.chat_id,
            },
            ensure_ascii=False,
        )
    )


async def schedule_message(args: dict[str, Any]) -> dict[str, Any]:
    try:
        text = _parse_payload(args.get("text"), "text")
    except ValueError as exc:
        return _error(str(exc))
    return await _add_item("message", text, args)


async def schedule_prompt(args: dict[str, Any]) -> dict[str, Any]:
    try:
        prompt = _parse_payload(args.get("prompt"), "prompt")
    except ValueError as exc:
        return _error(str(exc))
    return await _add_item("prompt", prompt, args)


async def list_schedules(args: dict[str, Any]) -> dict[str, Any]:
    ctx = _current_ctx()
    if ctx is None:
        return _error("Scheduling is only available while handling a chat message.")

    items = await get_outbox().list(chat_id=ctx.chat_id, status="pending", limit=MAX_PENDING_PER_CHAT)
    payload = [
        {
            "id": item.id,
            "kind": item.kind,
            "due_at": item.due_at.isoformat(),
            "recurrence": item.recurrence,
            "preview": item.payload[:80],
        }
        for item in items
    ]
    return _ok(json.dumps(payload, ensure_ascii=False))


async def cancel_schedule(args: dict[str, Any]) -> dict[str, Any]:
    ctx = _current_ctx()
    if ctx is None:
        return _error("Scheduling is only available while handling a chat message.")

    item_id = str(args.get("id") or "").strip()
    if not item_id:
        return _error("id is required")
    if await get_outbox().cancel(item_id, chat_id=ctx.chat_id):
        return _ok(f"Cancelled {item_id}.")
    return _error("No pending schedule with that id in this chat.")


def _json_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


_WHEN_SCHEMA = {
    "type": "string",
    "description": "ISO 8601 timestamp with timezone, e.g. 2026-11-16T09:00:00+08:00.",
}
_RECURRENCE_SCHEMA = {
    "type": "string",
    "enum": ["none", "daily", "weekly"],
    "description": "Optional repeat schedule (default: none).",
}

SCHEDULE_TOOL_SPECS: tuple[ScheduleToolSpec, ...] = (
    ScheduleToolSpec(
        name=SCHEDULE_MESSAGE_TOOL,
        description=(
            "Schedule a fixed text message to be sent to the current chat at a future time. "
            "Use this for reminders or exact wording the user approved."
        ),
        parameters={"when": str, "text": str, "recurrence": str},
        json_schema=_json_schema(
            {
                "when": _WHEN_SCHEMA,
                "text": {"type": "string", "maxLength": MAX_PAYLOAD_CHARS},
                "recurrence": _RECURRENCE_SCHEMA,
            },
            ["when", "text"],
        ),
        handler=schedule_message,
    ),
    ScheduleToolSpec(
        name=SCHEDULE_PROMPT_TOOL,
        description=(
            "Schedule an agent turn for the current chat at a future time. The prompt is "
            "re-evaluated then, so you can look up fresh information before replying."
        ),
        parameters={"when": str, "prompt": str, "recurrence": str},
        json_schema=_json_schema(
            {
                "when": _WHEN_SCHEMA,
                "prompt": {"type": "string", "maxLength": MAX_PAYLOAD_CHARS},
                "recurrence": _RECURRENCE_SCHEMA,
            },
            ["when", "prompt"],
        ),
        handler=schedule_prompt,
    ),
    ScheduleToolSpec(
        name=LIST_SCHEDULES_TOOL,
        description="List pending scheduled messages and prompts for the current chat.",
        parameters={},
        json_schema=_json_schema({}, []),
        handler=list_schedules,
    ),
    ScheduleToolSpec(
        name=CANCEL_SCHEDULE_TOOL,
        description="Cancel a pending scheduled message or prompt by id.",
        parameters={"id": str},
        json_schema=_json_schema({"id": {"type": "string"}}, ["id"]),
        handler=cancel_schedule,
    ),
)


def build_schedule_mcp_server():
    """Construct the in-proc SDK MCP server for scheduling tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    return create_sdk_mcp_server(
        name="keypal_schedule",
        tools=[tool(spec.name, spec.description, spec.parameters)(spec.handler) for spec in SCHEDULE_TOOL_SPECS],
    )
