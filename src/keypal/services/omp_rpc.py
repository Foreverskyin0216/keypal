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
import json
import logging
from collections import deque
from collections.abc import Sequence
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

READY_TIMEOUT = 30.0
COMMAND_TIMEOUT = 60.0
SHUTDOWN_TIMEOUT = 10.0
STDERR_HISTORY = 40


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
        self._extra_args = tuple(extra_args)

        self._proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._ready = asyncio.Event()
        self._ready_error: str | None = None
        self._request_id = 0
        self._closed = False
        self._stderr: deque[str] = deque(maxlen=STDERR_HISTORY)

    # --- lifecycle -----------------------------------------------------

    def _build_command(self) -> list[str]:
        cmd = [self._executable, "--mode", "rpc", "--no-ui"]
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

    async def stop(self) -> None:
        """Close stdin and reap the process, escalating if needed."""
        proc = self._proc
        if proc is None:
            return
        self._proc = None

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
        # Everything else is a session event for the prompt loop.
        self._events.put_nowait(frame)

    def _fail_pending(self, exc: BaseException) -> None:
        for future in self._pending.values():
            if not future.done():
                future.set_exception(exc)
        self._pending.clear()

    # --- commands ------------------------------------------------------

    async def _send(self, command: str, **fields: Any) -> tuple[str, dict[str, Any]]:
        proc = self._proc
        if proc is None or proc.stdin is None or self._closed:
            raise OmpRpcError(command, "omp RPC process is not connected")

        self._request_id += 1
        request_id = f"keypal-{self._request_id}"
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = future

        payload = {"id": request_id, "type": command, **fields}
        try:
            try:
                proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise OmpRpcError(command, "omp RPC process is not writable") from exc
            response = await asyncio.wait_for(future, timeout=COMMAND_TIMEOUT)
        finally:
            self._pending.pop(request_id, None)

        if not response.get("success"):
            raise OmpRpcError(command, str(response.get("error", "unknown error")), response.get("code"))
        return request_id, response.get("data") or {}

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

    async def new_session(self) -> dict[str, Any]:
        _, data = await self._send("new_session")
        return data

    def stderr_tail(self, limit: int = 5) -> str:
        return " | ".join(list(self._stderr)[-limit:])
