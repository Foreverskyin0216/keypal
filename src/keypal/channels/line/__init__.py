from __future__ import annotations

import asyncio
import logging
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
# Each chat (Square or Talk group / DM) gets its own pair of ChatService
# instances (text + image), each backed by an independent ClaudeSDKClient
# subprocess.  This guarantees complete conversation-memory isolation between
# chats — no more cross-Square context bleed.
#
# For a personal bot with a handful of active chats the resource cost is
# negligible.  Idle chats can be reaped later if needed.
# ---------------------------------------------------------------------------

_registry_text: dict[str, ChatBackend] = {}
_registry_image: dict[str, ChatBackend] = {}


def _line_prompt() -> str:
    prompt = _render_line_prompt(settings.line_bot_name)
    if settings.line_enable_bashkit:
        prompt += BASHKIT_PROMPT_ADDON
    prompt += SCHEDULE_PROMPT_ADDON
    prompt += SEND_MESSAGE_PROMPT_ADDON
    return prompt


def _line_allowed_tools() -> list[str] | None:
    tools = settings.line_allowed_tool_list
    if tools is None:
        return None
    tools = [*tools, *MCP_TOOL_NAMES, *MESSAGE_MCP_TOOL_NAMES]
    if settings.line_enable_bashkit:
        tools = [*tools, "mcp__keypal_line__bashkit"]
    return tools


def _make_text_service(chat_id: str) -> ChatBackend:
    return create_chat_service(
        system_prompt=_line_prompt(),
        session_prefix=f"line-{chat_id[:12]}",
        model=settings.line_claude_model or "sonnet",
        allowed_tools=_line_allowed_tools(),
        enable_keypal_line_tools=True,
        enable_bashkit=settings.line_enable_bashkit,
    )


def _make_image_service(chat_id: str) -> ChatBackend:
    return create_chat_service(
        system_prompt=_line_prompt(),
        session_prefix=f"line-img-{chat_id[:12]}",
        model=settings.line_image_claude_model or "sonnet",
        allowed_tools=_line_allowed_tools(),
        enable_keypal_line_tools=True,
        enable_bashkit=settings.line_enable_bashkit,
    )


def get_chat_service(chat_id: str, *, with_image: bool = False) -> ChatBackend:
    """Return (or lazily create) a ChatService for *chat_id*.

    Each chat gets its own independent Claude subprocess so conversation
    memory never leaks between different Squares / groups / DMs.
    """
    if with_image:
        if chat_id not in _registry_image:
            _registry_image[chat_id] = _make_image_service(chat_id)
            logger.info("Created image ChatService for chat %s", chat_id[:16])
        return _registry_image[chat_id]
    else:
        if chat_id not in _registry_text:
            _registry_text[chat_id] = _make_text_service(chat_id)
            logger.info("Created text ChatService for chat %s", chat_id[:16])
        return _registry_text[chat_id]


def pick_chat_service(chat_id: str, attachments: object) -> ChatBackend:
    """Route image-bearing turns to the vision-capable service."""
    return get_chat_service(chat_id, with_image=bool(attachments))


async def reset_chat_services(chat_id: str) -> None:
    """Destroy both text and image services for *chat_id* (called by /reset).

    Shuts down the underlying SDK clients so the next message creates a
    fresh subprocess with no prior conversation history.
    """
    for registry in (_registry_text, _registry_image):
        svc = registry.pop(chat_id, None)
        if svc is not None:
            try:
                await svc.shutdown()
            except Exception:
                logger.warning("Error shutting down ChatService for %s", chat_id[:16], exc_info=True)
    logger.info("Reset chat services for %s", chat_id[:16])


# Serialize all LINE replies through one lock.  The keypal_line MCP server is
# shared by every Square / Talk chat, and the SDK dispatches tool calls in
# tasks that don't inherit per-message bind() — so the only safe way to keep
# `event.square_chat_mid` correct across concurrent chats is to ensure only
# one reply is in flight at a time.  For a personal bot this is fine; if/when
# concurrency matters, switch to per-user_id SDK clients with closure-bound
# tool holders.
reply_lock: asyncio.Lock = asyncio.Lock()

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
