"""Opt-in sandboxed bashkit tool for the LINE channel.

bashkit is a virtual Bash interpreter: in-memory filesystem, no fork/exec,
and a default-deny network. The tool is deliberately limited so a group-facing
chat can do calculations and text processing without touching the host.
"""

from __future__ import annotations

import logging
import posixpath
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
    "calculations, text processing, and small data transformations. Two "
    "host-backed builtins are available: `mermaid INPUT.mmd OUTPUT.png` renders "
    "Mermaid source to a PNG in the sandbox, and `send_image PATH [caption...]` "
    "uploads a sandbox PNG/JPEG to the current chat. Never claim it changed "
    "real files or ran real services."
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
- 適合：計算、文字處理、格式轉換、小型資料整理、畫 Mermaid 圖。
- 畫圖流程：用 heredoc 把 Mermaid 寫到 `/tmp/diagram.mmd`。
  執行 `mermaid /tmp/diagram.mmd /tmp/diagram.png`，再執行 `send_image /tmp/diagram.png`。
  圖片會直接傳到目前聊天室。
- `send_image` 只接受沙箱裡的 PNG/JPEG；`mermaid` 只渲染 Mermaid，不會執行其他真實程式。
- 不要說 bashkit 改了真實檔案、跑了真實服務或安裝了套件。
- 每次呼叫最多 4000 字元、5 秒（含 Mermaid 渲染時最多 120 秒），輸出會被截斷。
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
        from bashkit import BuiltinResult

        from keypal.tools.line.images import send_line_image_bytes
        from keypal.tools.mermaid_render import render_mermaid_png

        def _vfs_path(path: str, cwd: str) -> str:
            return path if path.startswith("/") else posixpath.join(cwd, path)

        async def _mermaid_builtin(builtin_ctx) -> BuiltinResult:
            if len(builtin_ctx.argv) != 2:
                return BuiltinResult("", "usage: mermaid INPUT.mmd OUTPUT.png\n", 1)
            source_path = _vfs_path(builtin_ctx.argv[0], builtin_ctx.cwd)
            output_path = _vfs_path(builtin_ctx.argv[1], builtin_ctx.cwd)
            try:
                source = builtin_ctx.fs.read_file(source_path).decode("utf-8")
            except Exception as exc:
                return BuiltinResult("", f"mermaid: cannot read {source_path}: {exc}\n", 1)
            try:
                data = await render_mermaid_png(source)
            except Exception as exc:
                return BuiltinResult("", f"mermaid: {exc}\n", 1)
            try:
                parent = posixpath.dirname(output_path)
                if parent and not builtin_ctx.fs.exists(parent):
                    builtin_ctx.fs.mkdir(parent, recursive=True)
                builtin_ctx.fs.write_file(output_path, data)
            except Exception as exc:
                return BuiltinResult("", f"mermaid: cannot write {output_path}: {exc}\n", 1)
            return BuiltinResult(f"wrote {output_path} ({len(data)} bytes)\n")

        async def _send_image_builtin(builtin_ctx) -> BuiltinResult:
            if not builtin_ctx.argv:
                return BuiltinResult("", "usage: send_image PATH [caption...]\n", 1)
            path = _vfs_path(builtin_ctx.argv[0], builtin_ctx.cwd)
            caption = " ".join(builtin_ctx.argv[1:])
            try:
                data = builtin_ctx.fs.read_file(path)
            except Exception as exc:
                return BuiltinResult("", f"send_image: cannot read {path}: {exc}\n", 1)
            result = await send_line_image_bytes(ctx, data, posixpath.basename(path), caption)
            text = result["content"][0]["text"]
            if result.get("is_error"):
                return BuiltinResult("", f"send_image: {text}\n", 1)
            return BuiltinResult(f"{text}\n")

        # Rendering Mermaid is the one operation allowed to outlive the normal
        # 5s script budget; it is bounded by the renderer timeout as well.
        script_timeout = max(_TIMEOUT_SECONDS, 120.0) if "mermaid" in commands else _TIMEOUT_SECONDS
        bash = Bash(
            profile=ExecutionProfile.Hardened,
            max_commands=_MAX_COMMANDS,
            max_loop_iterations=_MAX_LOOP_ITERATIONS,
            max_memory=_MAX_MEMORY_BYTES,
            timeout_seconds=script_timeout,
            python=False,
            sqlite=False,
            custom_builtins={"mermaid": _mermaid_builtin, "send_image": _send_image_builtin},
        )
        result = await bash.execute(commands)
    except Exception as exc:
        logger.exception("bashkit execution failed")
        return _error(f"bashkit failed: {exc}")

    stdout = _truncate(result.stdout or "")
    stderr = _truncate(result.stderr or "")
    output = f"exit={result.exit_code}\nstdout:\n{stdout}\nstderr:\n{stderr}"
    if result.exit_code != 0:
        return _error(output)
    return _ok(output)
