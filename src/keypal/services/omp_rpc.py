"""Minimal asyncio client for omp's newline-delimited JSON RPC mode.

Only the subset Keypal needs is implemented: startup, prompt streaming,
session stats, and shutdown. The wire protocol is documented at
https://omp.sh/docs/rpc.

The official ``omp-rpc`` Python package is still alpha and not on PyPI, so
this module keeps the integration dependency-free. Its boundary is narrow
enough to swap for the official client later without touching the service
layer.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

READY_TIMEOUT = 30.0
COMMAND_TIMEOUT = 60.0
COMPACT_TIMEOUT = 900.0
SHUTDOWN_TIMEOUT = 10.0
STDERR_HISTORY = 40
# One RPC frame is newline-delimited JSON. Tool results can easily exceed the
# asyncio StreamReader default (64 KiB), which makes readline() raise
# LimitOverrunError and kills the reader mid-turn. Keep a generous cap.
STDOUT_LINE_LIMIT = 16 * 1024 * 1024


@dataclass(frozen=True)
class HostTool:
    """A tool implemented by the Python host and exposed to omp."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[Any] | Any]
    label: str | None = None
    hidden: bool = False
    load_mode: str | None = None


def _normalize_host_tool_result(result: Any) -> dict[str, Any]:
    if isinstance(result, str):
        return {"content": [{"type": "text", "text": result}]}
    if isinstance(result, dict):
        return dict(result)
    raise TypeError("Host tool handlers must return a string or a result mapping")


class OmpRpcError(RuntimeError):
    """Raised when the omp RPC process or a command fails."""

    def __init__(self, command: str, error: str, code: str | None = None) -> None:
        super().__init__(f"{command}: {error}")
        self.command = command
        self.error = error
        self.code = code


class OmpRpcClient:
    """One long-lived ``omp --mode rpc`` process."""

    def __init__(
        self,
        *,
        executable: str = "omp",
        model: str = "",
        thinking: str = "",
        system_prompt: str = "",
        cwd: str | Path | None = None,
        tools: Sequence[str] | None = None,
        approval_mode: str = "yolo",
        no_session: bool = True,
        no_ui: bool = False,
        host_tools: Sequence[HostTool] = (),
        extra_args: Sequence[str] = (),
    ) -> None:
        self._executable = executable
        self._model = model
        self._thinking = thinking
        self._system_prompt = system_prompt
        self._cwd = Path(cwd) if cwd is not None else None
        self._tools = tuple(tools) if tools is not None else None
        self._approval_mode = approval_mode
        self._no_session = no_session
        self._no_ui = no_ui
        self._host_tools = tuple(host_tools)
        self._host_tools_by_name = {tool.name: tool for tool in self._host_tools}
        self._extra_args = tuple(extra_args)

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._host_tool_tasks: dict[str, asyncio.Task[None]] = {}
        self._write_lock = asyncio.Lock()
        self._ready = asyncio.Event()
        self._ready_error: str | None = None
        self._request_id = 0
        self._closed = False
        self._stderr: deque[str] = deque(maxlen=STDERR_HISTORY)

    # --- lifecycle -----------------------------------------------------

    def _build_command(self) -> list[str]:
        cmd = [self._executable, "--mode", "rpc"]
        if self._no_ui:
            cmd.append("--no-ui")
        if self._model:
            cmd += ["--model", self._model]
        if self._thinking:
            cmd += ["--thinking", self._thinking]
        if self._system_prompt:
            cmd += ["--system-prompt", self._system_prompt]
        if self._cwd is not None:
            cmd += ["--cwd", str(self._cwd)]
        if self._tools is not None:
            if self._tools:
                cmd += ["--tools", ",".join(self._tools)]
            else:
                cmd += ["--no-tools"]
        if self._approval_mode:
            cmd += ["--approval-mode", self._approval_mode]
        if self._no_session:
            cmd.append("--no-session")
        cmd += list(self._extra_args)
        return cmd

    async def start(self) -> None:
        """Spawn omp and wait for its ``ready`` frame."""
        if self._proc is not None:
            return

        cmd = self._build_command()
        logger.info("Starting omp RPC: %s --mode rpc", self._executable)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=STDOUT_LINE_LIMIT,
            )
        except FileNotFoundError as exc:
            raise OmpRpcError("startup", f"omp executable not found: {self._executable}") from exc

        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

        try:
            await asyncio.wait_for(self._ready.wait(), timeout=READY_TIMEOUT)
        except TimeoutError as exc:
            stderr = self.stderr_tail()
            await self.stop()
            detail = f"timed out waiting for ready frame: {stderr}" if stderr else "timed out waiting for ready frame"
            raise OmpRpcError("startup", detail) from exc

        if self._ready_error:
            detail = self._ready_error
            await self.stop()
            raise OmpRpcError("startup", detail)

        if self._host_tools:
            await self._send(
                "set_host_tools",
                tools=[self._host_tool_definition(tool) for tool in self._host_tools],
            )

    async def stop(self) -> None:
        """Close stdin and reap the process, escalating if needed."""
        proc = self._proc
        if proc is None:
            return
        self._proc = None

        for task in list(self._host_tool_tasks.values()):
            task.cancel()
        self._host_tool_tasks.clear()

        with contextlib.suppress(Exception):
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
                await proc.stdin.wait_closed()

        try:
            await asyncio.wait_for(proc.wait(), timeout=SHUTDOWN_TIMEOUT)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()

        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        self._reader_task = None
        self._stderr_task = None
        self._closed = True

    # --- readers -------------------------------------------------------

    async def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        stdout = self._proc.stdout
        try:
            while True:
                line = await stdout.readline()
                if not line:
                    break
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    logger.warning("omp RPC emitted non-JSON stdout: %r", line[:200])
                    continue
                if isinstance(frame, dict):
                    self._dispatch(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("omp RPC stdout reader failed", exc_info=True)
        finally:
            self._closed = True
            self._fail_pending(OmpRpcError("transport", "omp RPC process closed stdout"))
            if not self._ready.is_set():
                tail = self.stderr_tail()
                self._ready_error = (
                    f"omp exited before the ready frame: {tail}" if tail else "omp exited before the ready frame"
                )
            self._ready.set()
            self._events.put_nowait({"type": "_closed"})

    async def _read_stderr(self) -> None:
        assert self._proc is not None and self._proc.stderr is not None
        stderr = self._proc.stderr
        try:
            while True:
                line = await stderr.readline()
                if not line:
                    break
                text = line.decode(errors="replace").rstrip()
                if text:
                    self._stderr.append(text)
                    logger.debug("omp stderr: %s", text)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("omp RPC stderr reader failed", exc_info=True)

    def _dispatch(self, frame: dict[str, Any]) -> None:
        frame_type = frame.get("type")
        if frame_type == "ready":
            self._ready.set()
            return
        if frame_type == "response":
            request_id = frame.get("id")
            if isinstance(request_id, str):
                future = self._pending.pop(request_id, None)
                if future is not None and not future.done():
                    future.set_result(frame)
            return
        if frame_type == "host_tool_call":
            request_id = frame.get("id")
            task = asyncio.create_task(self._handle_host_tool_call(frame))
            if isinstance(request_id, str):
                self._host_tool_tasks[request_id] = task
                task.add_done_callback(lambda _task, rid=request_id: self._host_tool_tasks.pop(rid, None))
            return
        if frame_type == "host_tool_cancel":
            target_id = frame.get("targetId")
            task = self._host_tool_tasks.get(target_id) if isinstance(target_id, str) else None
            if task is not None:
                task.cancel()
            return
        # Everything else is a session event for the prompt loop.
        self._events.put_nowait(frame)

    def _fail_pending(self, exc: BaseException) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    # --- commands ------------------------------------------------------

    async def _send(
        self,
        command: str,
        *,
        wait_timeout: float | None = None,
        **fields: Any,
    ) -> tuple[str, dict[str, Any]]:
        proc = self._proc
        if proc is None or proc.stdin is None or self._closed:
            raise OmpRpcError(command, "omp RPC process is not connected")

        self._request_id += 1
        request_id = f"keypal-{self._request_id}"
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future

        payload = {"id": request_id, "type": command, **fields}
        try:
            async with self._write_lock:
                try:
                    proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
                    await proc.stdin.drain()
                except (BrokenPipeError, ConnectionResetError) as exc:
                    raise OmpRpcError(command, "omp RPC process is not writable") from exc
            response = await asyncio.wait_for(future, timeout=wait_timeout or COMMAND_TIMEOUT)
        finally:
            self._pending.pop(request_id, None)

        if not response.get("success"):
            raise OmpRpcError(command, str(response.get("error", "unknown error")), response.get("code"))
        return request_id, response.get("data") or {}

    async def _send_notification(self, payload: dict[str, Any]) -> None:
        """Write a notification frame that has no command response."""
        proc = self._proc
        if proc is None or proc.stdin is None or self._closed:
            return
        async with self._write_lock:
            try:
                proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError):
                return

    def _host_tool_definition(self, tool: HostTool) -> dict[str, Any]:
        definition: dict[str, Any] = {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        if tool.label:
            definition["label"] = tool.label
        if tool.hidden:
            definition["hidden"] = True
        if tool.load_mode:
            definition["loadMode"] = tool.load_mode
        return definition

    async def _handle_host_tool_call(self, frame: dict[str, Any]) -> None:
        request_id = frame.get("id")
        tool_name = frame.get("toolName")
        arguments = frame.get("arguments")
        if not isinstance(request_id, str) or not isinstance(tool_name, str):
            return

        tool = self._host_tools_by_name.get(tool_name)
        if tool is None:
            await self._send_notification(
                {
                    "type": "host_tool_result",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": f'Host tool "{tool_name}" is not registered'}],
                        "details": {},
                    },
                    "isError": True,
                }
            )
            return

        if not isinstance(arguments, dict):
            await self._send_notification(
                {
                    "type": "host_tool_result",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": "Host tool arguments must be an object"}],
                        "details": {},
                    },
                    "isError": True,
                }
            )
            return

        try:
            result = tool.handler(arguments)
            if inspect.isawaitable(result):
                result = await result
            normalized = _normalize_host_tool_result(result)
            is_error = bool(normalized.pop("is_error", False)) or bool(normalized.pop("isError", False))
            payload: dict[str, Any] = {"type": "host_tool_result", "id": request_id, "result": normalized}
            if is_error:
                payload["isError"] = True
            await self._send_notification(payload)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Host tool %s failed", tool_name, exc_info=True)
            await self._send_notification(
                {
                    "type": "host_tool_result",
                    "id": request_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "details": {},
                    },
                    "isError": True,
                }
            )

    async def send_ui_value(self, request_id: str, value: str) -> None:
        await self._send_notification({"type": "extension_ui_response", "id": request_id, "value": value})

    async def send_ui_confirmation(self, request_id: str, confirmed: bool) -> None:
        await self._send_notification({"type": "extension_ui_response", "id": request_id, "confirmed": confirmed})

    async def cancel_ui_request(self, request_id: str) -> None:
        await self._send_notification({"type": "extension_ui_response", "id": request_id, "cancelled": True})

    async def prompt(
        self,
        message: str,
        images: Sequence[dict[str, Any]] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Send a prompt and return its request id plus the acknowledgment data."""
        fields: dict[str, Any] = {"message": message}
        if images:
            fields["images"] = list(images)
        return await self._send("prompt", **fields)

    async def next_event(self) -> dict[str, Any]:
        """Return the next session event."""
        frame = await self._events.get()
        if frame.get("type") == "_closed":
            raise OmpRpcError("prompt", "omp RPC process closed while streaming")
        return frame

    async def get_session_stats(self) -> dict[str, Any]:
        _, data = await self._send("get_session_stats")
        return data

    async def compact(self) -> dict[str, Any]:
        """Force a context compaction of the currently open session."""
        _, data = await self._send("compact", wait_timeout=COMPACT_TIMEOUT)
        return data

    async def new_session(self) -> dict[str, Any]:
        _, data = await self._send("new_session")
        return data

    async def abort(self) -> dict[str, Any]:
        """Abort the active agent turn without killing the RPC process."""
        _, data = await self._send("abort")
        return data

    async def open_session(self, session_dir: str) -> dict[str, Any]:
        """Resume the newest session in a stable per-chat directory."""
        _, data = await self._send("open_session", sessionDir=session_dir)
        return data

    def stderr_tail(self, limit: int = 5) -> str:
        return " | ".join(list(self._stderr)[-limit:])
