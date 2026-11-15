"""Chat service backed by the omp coding-agent harness.

The public surface matches ``keypal.services.chat.ChatService`` so channel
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
import time
from pathlib import Path
from typing import Any

from keypal.config import settings
from keypal.services.base import DRAFT_UPDATE_INTERVAL, UsageStats
from keypal.services.omp_rpc import OmpRpcClient, OmpRpcError
from keypal.services.status import tool_status

logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parents[2]  # src/keypal/services/omp_chat.py -> project root
KEEPALIVE_INTERVAL = 4.0

# Claude tool names → omp built-in tool names. Names that do not map (for
# example keypal's in-proc MCP tools) are dropped until the tools layer is
# ported.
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


class OmpChatService:
    """Chat service powered by omp's RPC mode with streaming support."""

    def __init__(
        self,
        system_prompt: str,
        session_prefix: str = "default",
        model: str = "",
        allowed_tools: list[str] | None = None,
        enable_keypal_line_tools: bool = False,
    ) -> None:
        self._system_prompt = system_prompt
        self._session_prefix = session_prefix
        # The channel's `model` argument carries Claude model names. omp uses
        # its own configured/default model unless OMP_MODEL is set.
        self._model = settings.omp_model
        self._allowed_tools = _normalize_tools(allowed_tools)
        self._enable_keypal_line_tools = enable_keypal_line_tools
        self._clients: dict[int, OmpRpcClient] = {}
        self._usage: dict[int, UsageStats] = {}
        self._last_cost: dict[int, float] = {}
        self._warned_line_tools = False

    # --- client lifecycle ---------------------------------------------

    async def _client_for(self, user_id: int) -> OmpRpcClient:
        client = self._clients.get(user_id)
        if client is not None:
            return client

        if self._enable_keypal_line_tools and not self._warned_line_tools:
            self._warned_line_tools = True
            logger.warning(
                "keypal_line MCP tools are not ported to the omp harness yet; "
                "LINE turns will run without reactions/stickers/image tools."
            )

        client = OmpRpcClient(
            executable=settings.omp_bin,
            model=self._model,
            thinking=settings.omp_thinking,
            system_prompt=self._system_prompt,
            cwd=PROJECT_DIR,
            tools=self._allowed_tools,
            approval_mode=settings.omp_approval_mode,
        )
        await client.start()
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

        if ack.get("agentInvoked") is False:
            # Slash commands and other locally-handled prompts do not run the
            # agent. Their output is not part of the chat transcript yet.
            return "..."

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
                message = event.get("message")
                if isinstance(message, dict) and message.get("role") == "assistant":
                    final = _message_text(message)
                    if final:
                        accumulated = final

            elif event_type == "tool_execution_start":
                tool_name = str(event.get("tool_name", ""))
                args = event.get("args")
                if isinstance(args, dict):
                    tool_args[str(event.get("tool_call_id", ""))] = args
                if on_status is not None:
                    detail = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else ""
                    with contextlib.suppress(Exception):
                        await on_status(tool_status(tool_name, detail))

            elif event_type == "tool_execution_end":
                tool_name = str(event.get("tool_name", ""))
                args = tool_args.pop(str(event.get("tool_call_id", "")), {})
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
                # --no-ui keeps extensions headless; log anything that leaks
                # through instead of deadlocking the stream.
                logger.debug("Ignoring omp UI request: %s", event.get("method"))

        await self._record_usage(user_id, client)
        return accumulated.strip() or "..."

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

    async def reset_session(self, user_id: int) -> None:
        """Destroy this user's omp process; the next prompt starts fresh."""
        await self._drop_client(user_id)
        self._last_cost.pop(user_id, None)

    async def shutdown(self) -> None:
        for user_id in list(self._clients):
            await self._drop_client(user_id)
