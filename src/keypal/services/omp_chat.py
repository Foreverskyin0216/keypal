"""Chat service backed by the omp coding-agent harness.

The public surface matches the shared ChatBackend protocol so channel
handlers can switch harnesses without changes. Each user gets their own
long-lived ``omp --mode rpc`` process, which preserves conversation state and
keeps concurrent users isolated.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import shutil
import time
from pathlib import Path
from typing import Any

from keypal.config import settings
from keypal.services.base import DRAFT_UPDATE_INTERVAL, UsageStats
from keypal.services.omp_rpc import HostTool, OmpRpcClient, OmpRpcError
from keypal.services.safety import _check_dangerous, danger_gate
from keypal.services.status import tool_status
from keypal.tools.bashkit_tool import (
    BASHKIT_TOOL_DESCRIPTION,
    BASHKIT_TOOL_JSON_SCHEMA,
    BASHKIT_TOOL_NAME,
    run_bashkit,
)
from keypal.tools.message_tools import MESSAGE_TOOL_SPECS, SEND_FILE_TOOL
from keypal.tools.schedule_tools import SCHEDULE_TOOL_SPECS
from keypal.tools.server import KEYPAL_LINE_TOOL_SPECS

logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parents[2]  # src/keypal/services/omp_chat.py -> project root
OMP_SESSION_ROOT = Path.home() / ".keypal" / "omp_sessions"
OMP_CONFIG = PROJECT_DIR / "config" / "omp-keypal.yml"
_SESSION_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
KEEPALIVE_INTERVAL = 4.0

# Agent tool names → omp built-in tool names. Host tools are registered
# separately and enabled automatically; mcp__ names are not built-ins.
_TOOL_NAME_MAP = {
    "Read": "read",
    "Write": "write",
    "Edit": "edit",
    "Bash": "bash",
    "Grep": "grep",
    "Glob": "glob",
    "Agent": "task",
    "WebSearch": "web_search",
    "WebFetch": "read",
    "TodoWrite": "todo",
}


def _normalize_tools(tools: list[str] | None) -> list[str] | None:
    if tools is None:
        return None
    normalized: list[str] = []
    for name in tools:
        if name.startswith("mcp__"):
            continue
        mapped = _TOOL_NAME_MAP.get(name, name)
        if mapped and mapped not in normalized:
            normalized.append(mapped)
    return normalized


async def purge_session_prefix(session_prefix: str) -> None:
    """Delete all on-disk sessions for one chat/session prefix."""
    safe_prefix = _SESSION_SAFE.sub("_", session_prefix).strip("._-") or "chat"
    for path in OMP_SESSION_ROOT.glob(f"{safe_prefix}-*"):
        if path.is_dir():
            await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)


def _session_dir(prefix: str, user_id: int) -> Path:
    """Return the stable session dir, reusing the largest legacy dir if needed."""
    stable = OMP_SESSION_ROOT / f"{prefix}-{user_id}"
    if stable.exists():
        return stable
    candidates = [path for path in OMP_SESSION_ROOT.glob(f"{prefix}-*") if path.is_dir()]
    if candidates:
        return max(candidates, key=lambda path: max((f.stat().st_size for f in path.glob("*.jsonl")), default=0))
    return stable


def _encode_images(attachments: list[tuple[bytes, str]] | None) -> list[dict[str, Any]] | None:
    if not attachments:
        return None
    return [
        {
            "type": "image",
            "data": base64.b64encode(data).decode("ascii"),
            "mimeType": mime,
        }
        for data, mime in attachments
    ]


def _message_text(message: Any) -> str:
    """Extract visible text from an omp AgentMessage."""
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
    return "".join(parts)


def _parse_approval(title: str) -> tuple[str, str]:
    """Parse omp's approval title into (tool name, command/path detail)."""
    lines = title.splitlines()
    tool_name = ""
    detail = ""
    for index, line in enumerate(lines):
        if line.startswith("Allow tool: "):
            tool_name = line[len("Allow tool: ") :].strip()
        elif line.startswith("Command: "):
            detail = "\n".join([line[len("Command: ") :].strip(), *lines[index + 1 :]]).strip()
            break
        elif line.startswith("Path: "):
            detail = line[len("Path: ") :].strip()
            break
    return tool_name, detail


class OmpChatService:
    """Chat service powered by omp's RPC mode with streaming support."""

    def __init__(
        self,
        system_prompt: str,
        session_prefix: str = "default",
        allowed_tools: list[str] | None = None,
        enable_keypal_line_tools: bool = False,
        enable_bashkit: bool = False,
        enable_file_send: bool = False,
    ) -> None:
        self._system_prompt = system_prompt
        self._session_prefix = session_prefix
        self._model = settings.omp_model
        self._allowed_tools = _normalize_tools(allowed_tools)
        self._enable_keypal_line_tools = enable_keypal_line_tools
        self._enable_bashkit = enable_bashkit
        host_tools: list[HostTool] = []
        if enable_keypal_line_tools:
            host_tools.extend(
                HostTool(
                    name=spec.name,
                    description=spec.description,
                    parameters=spec.json_schema(),
                    handler=spec.handler,
                    label=spec.name,
                    load_mode="essential",
                )
                for spec in KEYPAL_LINE_TOOL_SPECS
            )
        if enable_bashkit:
            host_tools.append(
                HostTool(
                    name=BASHKIT_TOOL_NAME,
                    description=BASHKIT_TOOL_DESCRIPTION,
                    parameters=BASHKIT_TOOL_JSON_SCHEMA,
                    handler=run_bashkit,
                    label=BASHKIT_TOOL_NAME,
                    load_mode="essential",
                )
            )
        host_tools.extend(
            HostTool(
                name=spec.name,
                description=spec.description,
                parameters=spec.json_schema,
                handler=spec.handler,
                label=spec.name,
                load_mode="essential",
            )
            for spec in SCHEDULE_TOOL_SPECS
        )
        host_tools.extend(
            HostTool(
                name=spec.name,
                description=spec.description,
                parameters=spec.json_schema,
                handler=spec.handler,
                label=spec.name,
                load_mode="essential",
            )
            for spec in MESSAGE_TOOL_SPECS
            if enable_file_send or spec.name != SEND_FILE_TOOL
        )
        # Host tools are registered after startup via set_host_tools and
        # enabled automatically; --tools only accepts built-in names.
        self._host_tools = tuple(host_tools)
        self._clients: dict[int, OmpRpcClient] = {}
        self._usage: dict[int, UsageStats] = {}
        self._last_cost: dict[int, float] = {}

    # --- client lifecycle ---------------------------------------------

    async def _client_for(self, user_id: int) -> OmpRpcClient:
        client = self._clients.get(user_id)
        if client is not None:
            return client

        if self._enable_keypal_line_tools and not self._host_tools:
            logger.warning("LINE tools requested but no tool specifications were found")

        client = OmpRpcClient(
            executable=settings.omp_bin,
            model=self._model,
            thinking=settings.omp_thinking,
            system_prompt=self._system_prompt,
            cwd=PROJECT_DIR,
            tools=self._allowed_tools,
            approval_mode=settings.omp_approval_mode,
            no_session=False,
            host_tools=self._host_tools,
            extra_args=("--config", str(OMP_CONFIG)) if OMP_CONFIG.is_file() else (),
        )
        await client.start()

        safe_prefix = _SESSION_SAFE.sub("_", self._session_prefix).strip("._-") or "chat"
        session_dir = _session_dir(safe_prefix, user_id)
        session_dir.mkdir(parents=True, exist_ok=True)
        try:
            opened = await client.open_session(str(session_dir))
            logger.info(
                "OMP session for %s: resumed=%s session_id=%s",
                self._session_prefix,
                opened.get("resumed"),
                opened.get("sessionId"),
            )
        except Exception:
            logger.warning("OMP open_session failed for %s; starting fresh", self._session_prefix, exc_info=True)

        self._clients[user_id] = client
        logger.info("Started omp RPC client for user %d (%s)", user_id, self._session_prefix)
        return client

    async def _drop_client(self, user_id: int) -> None:
        client = self._clients.pop(user_id, None)
        if client is not None:
            with contextlib.suppress(Exception):
                await client.stop()

    # --- ChatBackend ---------------------------------------------------

    async def reply(
        self,
        user_id: int,
        message: str,
        on_draft: Any = None,
        on_status: Any = None,
        on_file: Any = None,
        on_keepalive: Any = None,
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> str:
        """Send a prompt to omp and stream the response through the callbacks."""
        images = _encode_images(attachments)

        try:
            client = await self._client_for(user_id)
            request_id, ack = await client.prompt(message, images=images)
        except Exception:
            logger.warning("omp prompt failed; restarting the client and retrying", exc_info=True)
            await self._drop_client(user_id)
            client = await self._client_for(user_id)
            request_id, ack = await client.prompt(message, images=images)

        accumulated = ""
        last_draft = 0.0
        tool_args: dict[str, dict[str, Any]] = {}
        aborted_for_no_reply = False

        if ack.get("agentInvoked") is False:
            # Slash commands and other locally-handled prompts do not run the
            # agent. Their output is not part of the chat transcript yet.
            return ""

        while True:
            try:
                event = await asyncio.wait_for(client.next_event(), timeout=KEEPALIVE_INTERVAL)
            except TimeoutError:
                if on_keepalive is not None:
                    with contextlib.suppress(Exception):
                        await on_keepalive()
                continue
            except OmpRpcError:
                logger.warning("omp RPC stream ended unexpectedly", exc_info=True)
                await self._drop_client(user_id)
                break

            event_type = event.get("type")

            if event_type == "message_update":
                if aborted_for_no_reply:
                    continue
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") != "assistant":
                    continue
                assistant_event = event.get("assistantMessageEvent") or {}
                if assistant_event.get("type") == "text_delta":
                    accumulated += str(assistant_event.get("delta", ""))
                    if on_draft is not None and accumulated.strip():
                        now = time.monotonic()
                        if now - last_draft >= DRAFT_UPDATE_INTERVAL:
                            last_draft = now
                            with contextlib.suppress(Exception):
                                await on_draft(accumulated)

            elif event_type == "message_end":
                if aborted_for_no_reply:
                    continue
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    final = _message_text(message)
                    if final:
                        accumulated = final

            elif event_type == "tool_execution_start":
                tool_name = str(event.get("toolName") or event.get("tool_name") or "")
                logger.info("OMP tool start: %s", tool_name)
                args = event.get("args")
                if not isinstance(args, dict):
                    args = event.get("arguments")
                call_id = str(event.get("toolCallId") or event.get("tool_call_id") or "")
                if isinstance(args, dict):
                    tool_args[call_id] = args
                if on_status is not None:
                    detail = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else ""
                    with contextlib.suppress(Exception):
                        await on_status(tool_status(tool_name, detail))
                if tool_name == "no_reply" and not aborted_for_no_reply:
                    aborted_for_no_reply = True
                    logger.info("OMP no_reply: aborting turn before the follow-up model call")
                    with contextlib.suppress(Exception):
                        await client.abort()

            elif event_type == "tool_execution_end":
                tool_name = str(event.get("toolName") or event.get("tool_name") or "")
                logger.info("OMP tool end: %s", tool_name)
                call_id = str(event.get("toolCallId") or event.get("tool_call_id") or "")
                args = tool_args.pop(call_id, {})
                if on_file is not None and tool_name in ("write", "edit"):
                    path = args.get("file_path") or args.get("path")
                    if isinstance(path, str) and path:
                        with contextlib.suppress(Exception):
                            await on_file(path)

            elif event_type == "prompt_result" and event.get("id") == request_id:
                status = event.get("status")
                if status == "error":
                    error = event.get("error") or {}
                    logger.warning("omp prompt error: %s", error)
                break

            elif event_type == "agent_end" and event.get("isTerminal") is not False:
                break

            elif event_type == "extension_ui_request":
                await self._handle_ui_request(user_id, event, client)

        await self._record_usage(user_id, client)
        if aborted_for_no_reply:
            return ""
        return accumulated.strip()

    async def _handle_ui_request(self, user_id: int, request: dict[str, Any], client: OmpRpcClient) -> None:
        method = request.get("method")
        request_id = request.get("id")
        if not isinstance(request_id, str):
            return

        # Passive UI updates need no response.
        if method in ("setWidget", "setStatus", "notify", "setTitle", "set_editor_text"):
            return

        if method == "select":
            tool_name, detail = _parse_approval(str(request.get("title") or ""))
            if tool_name == "bash" and detail:
                danger = _check_dangerous(detail)
                if danger:
                    allowed = await danger_gate.check(user_id, request_id, detail, danger)
                    await client.send_ui_value(request_id, "Approve" if allowed else "Deny")
                    return
            # Non-dangerous write/exec prompts are auto-approved; the previous
            # The legacy harness ran with bypassPermissions.
            await client.send_ui_value(request_id, "Approve")
            return

        if method == "confirm":
            await client.send_ui_confirmation(request_id, False)
            return

        # input/editor/ask and unknown requests: cancel so the turn does not hang.
        await client.cancel_ui_request(request_id)

    async def _record_usage(self, user_id: int, client: OmpRpcClient) -> None:
        try:
            stats = await client.get_session_stats()
        except Exception:
            logger.debug("Failed to read omp session stats", exc_info=True)
            return

        cost = float(stats.get("cost") or 0.0)
        previous = self._last_cost.get(user_id, 0.0)
        delta = max(cost - previous, 0.0)
        self._last_cost[user_id] = cost

        if user_id not in self._usage:
            self._usage[user_id] = UsageStats()
        self._usage[user_id].record(delta)

    def get_usage(self, user_id: int) -> UsageStats:
        return self._usage.get(user_id, UsageStats())

    async def compact(self, user_id: int) -> dict[str, Any]:
        """Force compaction of this chat's current OMP context."""
        client = await self._client_for(user_id)
        try:
            return await client.compact()
        except OmpRpcError:
            await self._drop_client(user_id)
            raise

    async def reset_session(self, user_id: int) -> None:
        """Destroy this user's omp process; the next prompt starts fresh."""
        await self._drop_client(user_id)
        self._last_cost.pop(user_id, None)

    async def purge_session(self) -> None:
        """Delete every on-disk OMP session belonging to this service.

        LINE session prefixes contain the full chat id, so this only removes
        the current chat's sessions (including legacy hash directories).
        """
        await self.shutdown()
        await purge_session_prefix(self._session_prefix)

    async def shutdown(self) -> None:
        for user_id in list(self._clients):
            await self._drop_client(user_id)
