from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from keypal.channels.line.prompt import render as _render_line_prompt
from keypal.config import settings
from keypal.services.base import ChatBackend
from keypal.services.factory import create_chat_service
from keypal.tools.bashkit_tool import BASHKIT_PROMPT_ADDON
from keypal.tools.message_tools import MCP_TOOL_NAMES as MESSAGE_MCP_TOOL_NAMES
from keypal.tools.message_tools import SEND_MESSAGE_PROMPT_ADDON
from keypal.tools.schedule_tools import MCP_TOOL_NAMES, SCHEDULE_PROMPT_ADDON

if TYPE_CHECKING:
    from linepy.client.client import Client

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Per-chat ChatService registry
# ---------------------------------------------------------------------------
# Each session (Square, Talk group/room, or DM partner) gets its own pair of
# ChatService instances (text + image), each backed by an independent
# ClaudeSDKClient subprocess. This guarantees conversation-memory isolation.
# Idle services are reaped by service_reaper(); replies use per-session locks.
# ---------------------------------------------------------------------------

_registry_text: dict[str, ChatBackend] = {}
_registry_image: dict[str, ChatBackend] = {}
_last_used: dict[str, float] = {}
_reply_locks: dict[str, asyncio.Lock] = {}

SERVICE_IDLE_SECONDS = 3600
REAP_INTERVAL_SECONDS = 300


def get_reply_lock(chat_id: str) -> asyncio.Lock:
    """Return the per-chat reply lock (created lazily)."""
    lock = _reply_locks.get(chat_id)
    if lock is None:
        lock = asyncio.Lock()
        _reply_locks[chat_id] = lock
    return lock


def _line_prompt() -> str:
    prompt = _render_line_prompt(settings.line_bot_name)
    if settings.line_enable_bashkit:
        prompt += BASHKIT_PROMPT_ADDON
    prompt += SCHEDULE_PROMPT_ADDON
    prompt += SEND_MESSAGE_PROMPT_ADDON
    return prompt


_NOTE_TOOL_NAMES = {
    "mcp__keypal_line__create_note",
    "mcp__keypal_line__list_notes",
    "mcp__keypal_line__read_note",
    "mcp__keypal_line__react_note",
    "mcp__keypal_line__delete_note",
}
_THREAD_TOOL_NAME = "mcp__keypal_line__open_thread"


def _line_allowed_tools(kind: str | None = None) -> list[str] | None:
    tools = settings.line_allowed_tool_list
    if tools is None:
        return None
    tools = [*tools, *MCP_TOOL_NAMES, *MESSAGE_MCP_TOOL_NAMES]
    if kind is not None:
        if kind not in {"group", "room", "square"}:
            tools = [tool for tool in tools if tool not in _NOTE_TOOL_NAMES]
        if kind != "square":
            tools = [tool for tool in tools if tool != _THREAD_TOOL_NAME]
    if settings.line_enable_bashkit:
        tools = [*tools, "mcp__keypal_line__bashkit"]
    return tools


def _make_text_service(chat_id: str, kind: str | None) -> ChatBackend:
    return create_chat_service(
        system_prompt=_line_prompt(),
        session_prefix=f"line-{chat_id[:12]}",
        model=settings.line_claude_model or "sonnet",
        allowed_tools=_line_allowed_tools(kind),
        enable_keypal_line_tools=True,
        enable_bashkit=settings.line_enable_bashkit,
    )


def _make_image_service(chat_id: str, kind: str | None) -> ChatBackend:
    return create_chat_service(
        system_prompt=_line_prompt(),
        session_prefix=f"line-img-{chat_id[:12]}",
        model=settings.line_image_claude_model or "sonnet",
        allowed_tools=_line_allowed_tools(kind),
        enable_keypal_line_tools=True,
        enable_bashkit=settings.line_enable_bashkit,
    )


def get_chat_service(chat_id: str, *, with_image: bool = False, kind: str | None = None) -> ChatBackend:
    """Return (or lazily create) a ChatService for *chat_id*.

    Each chat gets its own independent Claude subprocess so conversation
    memory never leaks between different Squares / groups / DMs.
    """
    _last_used[chat_id] = time.monotonic()
    if with_image:
        if chat_id not in _registry_image:
            _registry_image[chat_id] = _make_image_service(chat_id, kind)
            logger.info("Created image ChatService for chat %s", chat_id[:16])
        return _registry_image[chat_id]
    if chat_id not in _registry_text:
        _registry_text[chat_id] = _make_text_service(chat_id, kind)
        logger.info("Created text ChatService for chat %s", chat_id[:16])
    return _registry_text[chat_id]


def pick_chat_service(
    chat_id: str,
    attachments: object,
    *,
    kind: str | None = None,
) -> ChatBackend:
    """Route image-bearing turns to the vision-capable service."""
    return get_chat_service(chat_id, with_image=bool(attachments), kind=kind)


async def reset_chat_services(chat_id: str) -> None:
    """Destroy both text and image services for *chat_id* (called by /reset)."""
    for registry in (_registry_text, _registry_image):
        svc = registry.pop(chat_id, None)
        if svc is not None:
            try:
                await svc.shutdown()
            except Exception:
                logger.warning("Error shutting down ChatService for %s", chat_id[:16], exc_info=True)
    _last_used.pop(chat_id, None)
    lock = _reply_locks.get(chat_id)
    if lock is not None and not lock.locked():
        _reply_locks.pop(chat_id, None)
    logger.info("Reset chat services for %s", chat_id[:16])


async def reap_idle_services(max_idle_seconds: int = SERVICE_IDLE_SECONDS) -> int:
    """Shut down services that have been idle for a while.

    Skips chats with an in-flight reply. Returns the number of reaped chats.
    """
    cutoff = time.monotonic() - max_idle_seconds
    candidates = [
        chat_id
        for chat_id, last_used in list(_last_used.items())
        if last_used < cutoff and not get_reply_lock(chat_id).locked()
    ]
    for chat_id in candidates:
        await reset_chat_services(chat_id)
    return len(candidates)


async def service_reaper() -> None:
    """Periodically reap idle per-chat ChatService subprocesses."""
    while True:
        await asyncio.sleep(REAP_INTERVAL_SECONDS)
        try:
            await reap_idle_services()
        except Exception:
            logger.exception("LINE service reaper failed")


# Module-level handle to the linepy Client.  Published by run_line_channel()
# after a successful login.  Tools (running outside the message handler scope
# via the in-proc MCP server) read it through get_client(); using a function
# accessor keeps mypy happy and makes the singleton intent explicit.
_client: Client | None = None


def set_client(client: Client) -> None:
    """Publish the logged-in linepy Client. Called once by run_line_channel()."""
    global _client
    _client = client


def get_client() -> Client | None:
    """Return the published Client, or None if LINE channel hasn't started."""
    return _client
