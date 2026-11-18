"""Opt-in sandboxed bashkit tool for the LINE channel.

bashkit is a virtual Bash interpreter: in-memory filesystem, no fork/exec,
and a default-deny network. The tool is deliberately limited so a group-facing
chat can do calculations and text processing without touching the host.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict, deque
from typing import Any

from keypal.config import settings

logger = logging.getLogger(__name__)

BASHKIT_TOOL_NAME = "bashkit"
BASHKIT_TOOL_DESCRIPTION = (
    "Run a short bash script in an isolated virtual sandbox. The sandbox has "
    "an in-memory filesystem, no host file access, no network, and no real "
    "program execution (uv/node/make/systemctl are unavailable). Use it for "
    "calculations, text processing, and small data transformations only. "
    "Never claim it changed real files or ran real services."
)
# Host tool decorators use a simple name→type map.
BASHKIT_TOOL_PARAMS = {"commands": str}
# omp host tools take full JSON Schema.
BASHKIT_TOOL_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "commands": {
            "type": "string",
            "description": "Bash commands to run in the sandbox (max 4000 characters).",
        }
    },
    "required": ["commands"],
    "additionalProperties": False,
}

BASHKIT_PROMPT_ADDON = """
## bashkit（沙箱工具）
- 你有一個 `bashkit` 工具，可以在隔離的虛擬 shell 裡跑短腳本。
- 它看不到主人的電腦、不能上網、不能執行真實程式（uv、node、make、systemctl 等都不行）。
- 適合：計算、文字處理、格式轉換、小型資料整理。
- 不要說 bashkit 改了真實檔案、跑了真實服務或安裝了套件。
- 每次呼叫最多 4000 字元、5 秒，輸出會被截斷。
"""

_MAX_COMMANDS_CHARS = 4000
_MAX_OUTPUT_CHARS = 4000
_TIMEOUT_SECONDS = 5
_MAX_COMMANDS = 200
_MAX_LOOP_ITERATIONS = 1000
_MAX_MEMORY_BYTES = 32 * 1024 * 1024
_RATE_WINDOW_SECONDS = 60.0

_calls: dict[str, deque[float]] = defaultdict(deque)


def _error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _ok(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}]}


def _truncate(text: str) -> str:
    if len(text) <= _MAX_OUTPUT_CHARS:
        return text
    return text[:_MAX_OUTPUT_CHARS] + "\n...(truncated)"


def _rate_limited(user_id: str) -> bool:
    now = time.monotonic()
    queue = _calls[user_id]
    while queue and now - queue[0] > _RATE_WINDOW_SECONDS:
        queue.popleft()
    if len(queue) >= settings.line_bashkit_rate_limit:
        return True
    queue.append(now)
    return False


def _is_group_or_square(event: object) -> bool:
    if hasattr(event, "square_chat_mid"):
        return True
    return getattr(event, "to_type", 0) in (1, 2)


async def run_bashkit(args: dict[str, Any]) -> dict[str, Any]:
    """Run a script in the bashkit sandbox and return a tool result."""
    from keypal.tools.server import _line_ctx

    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    if settings.line_bashkit_dms_only and _is_group_or_square(ctx.raw):
        is_square = hasattr(ctx.raw, "square_chat_mid")
        if not (settings.line_bashkit_allow_square and is_square):
            return _error("bashkit is only available in 1:1 chats or enabled Square chats.")

    if _rate_limited(ctx.user_id):
        return _error(f"bashkit rate limit reached ({settings.line_bashkit_rate_limit}/minute).")

    commands = args.get("commands")
    if not isinstance(commands, str) or not commands.strip():
        return _error("commands must be a non-empty string.")
    if len(commands) > _MAX_COMMANDS_CHARS:
        return _error(f"commands is too long ({len(commands)} > {_MAX_COMMANDS_CHARS} characters).")

    try:
        from bashkit import Bash, ExecutionProfile
    except ImportError:
        return _error("bashkit is not installed. Run: uv sync --extra line")

    try:
        bash = Bash(
            profile=ExecutionProfile.Hardened,
            max_commands=_MAX_COMMANDS,
            max_loop_iterations=_MAX_LOOP_ITERATIONS,
            max_memory=_MAX_MEMORY_BYTES,
            timeout_seconds=_TIMEOUT_SECONDS,
            python=False,
            sqlite=False,
        )
        result = await asyncio.to_thread(bash.execute_sync, commands)
    except Exception as exc:
        logger.exception("bashkit execution failed")
        return _error(f"bashkit failed: {exc}")

    stdout = _truncate(result.stdout or "")
    stderr = _truncate(result.stderr or "")
    return _ok(f"exit={result.exit_code}\nstdout:\n{stdout}\nstderr:\n{stderr}")
