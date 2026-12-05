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
from keypal.tools.message_tools import SEND_MESSAGE_PROMPT_ADDON
from keypal.tools.schedule_tools import SCHEDULE_PROMPT_ADDON

if TYPE_CHECKING:
    from linepy.client.client import Client

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Per-chat OmpChatService registry
# ---------------------------------------------------------------------------
# Every chat identity (DM partner, group, room, or Square chat) gets exactly
# one OmpChatService and one persistent OMP session directory. Text and image
# turns share the same session so a chat keeps one continuous memory.
# Idle services are reaped by service_reaper(); replies use per-session locks.
# ---------------------------------------------------------------------------

_registry: dict[str, ChatBackend] = {}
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


def line_system_prompt() -> str:
    prompt = _render_line_prompt(settings.line_bot_name)
    if settings.line_enable_bashkit:
        prompt += BASHKIT_PROMPT_ADDON
    prompt += SCHEDULE_PROMPT_ADDON
    prompt += SEND_MESSAGE_PROMPT_ADDON
    return prompt


def line_triage_prompt() -> str:
    """Return the compact, conservative policy used only by the reply gate."""
    return (
        "你是 LINE 群組的回覆判斷器。預設不要回。\n"
        "只有當訊息直接問你、明確邀請你、或只有你能回答時才回。\n"
        "「鯨魚」「小鯨魚」「肥魚」「大肥魚」「笨魚」「藍色大肥魚」等稱呼是在叫你，傾向回。\n"
        "不要接閒聊、玩笑、附和、側聊、或別人之間的對話。\n"
        "即使訊息 quote/reply 你，若只是附和、玩笑、或沒有要你回答，也不要回。\n"
        "沒有 mention 或 quote 時，寧可少回。\n"
    )


def _line_allowed_tools() -> list[str] | None:
    """Return the built-in tool allowlist shared by all LINE chats.

    Keypal host tools are registered separately and enabled automatically;
    per-chat host-tool filtering is not applied here.
    """
    return settings.line_allowed_tool_list


def _make_service(chat_id: str) -> ChatBackend:
    return create_chat_service(
        system_prompt=line_system_prompt(),
        session_prefix=f"line-{chat_id}",
        allowed_tools=_line_allowed_tools(),
        enable_keypal_line_tools=True,
        enable_bashkit=settings.line_enable_bashkit,
    )


def get_chat_service(chat_id: str, *, kind: str | None = None) -> ChatBackend:
    """Return (or lazily create) the one OmpChatService for *chat_id*.

    The full chat MID is part of the session prefix, so DMs, groups, rooms,
    and Square chats can never share an OMP session by accident.
    """
    _last_used[chat_id] = time.monotonic()
    if chat_id not in _registry:
        _registry[chat_id] = _make_service(chat_id)
        logger.info("Created OmpChatService for chat %s", chat_id[:16])
    return _registry[chat_id]


def pick_chat_service(
    chat_id: str,
    attachments: object,
    *,
    kind: str | None = None,
) -> ChatBackend:
    """Return the single per-chat service; images use the same session."""
    return get_chat_service(chat_id, kind=kind)


async def reset_chat_services(chat_id: str, *, purge: bool = False) -> None:
    """Destroy the service for *chat_id*.

    ``purge=True`` is the real ``/reset``: it also deletes the chat's OMP
    session directories and clears in-process quote/recent-message context.
    The idle reaper uses the default and only shuts the subprocess down.
    """
    svc = _registry.pop(chat_id, None)
    if svc is not None:
        try:
            if purge and hasattr(svc, "purge_session"):
                await svc.purge_session()
            else:
                await svc.shutdown()
        except Exception:
            logger.warning("Error shutting down OmpChatService for %s", chat_id[:16], exc_info=True)
    if purge:
        from keypal.channels.line.inbound_cache import clear_chat
        from keypal.services.chat_profile import PROFILE_STORE
        from keypal.services.omp_chat import purge_session_prefix

        if svc is None:
            # The service may have been reaped while idle; purge its on-disk
            # sessions directly so /reset still cannot resume old context.
            await purge_session_prefix(f"line-{chat_id}")
        clear_chat(chat_id)
        PROFILE_STORE.clear_summary(chat_id)
    _last_used.pop(chat_id, None)
    lock = _reply_locks.get(chat_id)
    if lock is not None and not lock.locked():
        _reply_locks.pop(chat_id, None)
    logger.info("Reset chat service for %s (purge=%s)", chat_id[:16], purge)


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
    """Periodically reap idle per-chat OmpChatService subprocesses."""
    while True:
        await asyncio.sleep(REAP_INTERVAL_SECONDS)
        try:
            await reap_idle_services()
        except Exception:
            logger.exception("LINE service reaper failed")


# Module-level handle to the linepy Client.  Published by run_line_channel()
# after a successful login.  Tools (running outside the message handler scope
# via host tools) read it through get_client(); using a function
# accessor keeps mypy happy and makes the singleton intent explicit.
_client: Client | None = None


def set_client(client: Client) -> None:
    """Publish the logged-in linepy Client. Called once by run_line_channel()."""
    global _client
    _client = client


def get_client() -> Client | None:
    """Return the published Client, or None if LINE channel hasn't started."""
    return _client
