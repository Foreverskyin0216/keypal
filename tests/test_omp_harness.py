"""Tests for the omp harness: event mapping, images, and RPC startup."""

from __future__ import annotations

import asyncio
import base64
import shutil

import pytest

from keypal.services.omp_chat import OmpChatService, _encode_images, _normalize_tools
from keypal.services.omp_rpc import OmpRpcClient, OmpRpcError


class FakeOmpClient:
    def __init__(self, events: list[dict], stats: dict | None = None) -> None:
        self.events = list(events)
        self.stats = stats or {"cost": 0.0}
        self.prompts: list[str] = []
        self.images: list[dict] | None = None
        self.stopped = False

    async def prompt(self, message: str, images=None) -> tuple[str, dict]:
        self.prompts.append(message)
        self.images = images
        return "req-1", {"agentInvoked": True}

    async def next_event(self) -> dict:
        if not self.events:
            await asyncio.sleep(3600)
        return self.events.pop(0)

    async def get_session_stats(self) -> dict:
        return self.stats

    async def stop(self) -> None:
        self.stopped = True


def _service_with(client: FakeOmpClient) -> OmpChatService:
    service = OmpChatService(system_prompt="test")
    service._clients[1] = client  # type: ignore[assignment]
    return service


async def test_reply_streams_text_and_tool_callbacks() -> None:
    events = [
        {
            "type": "message_end",
            "message": {"role": "user", "content": [{"type": "text", "text": "hi"}]},
        },
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "Hello"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": " world"}},
        {
            "type": "tool_execution_start",
            "tool_call_id": "t1",
            "tool_name": "write",
            "args": {"file_path": "/tmp/a.txt"},
        },
        {"type": "tool_execution_end", "tool_call_id": "t1", "tool_name": "write", "result": {}},
        {
            "type": "message_end",
            "message": {"role": "assistant", "content": [{"type": "text", "text": "Hello world"}]},
        },
        {"type": "agent_end", "isTerminal": True},
    ]
    client = FakeOmpClient(events, stats={"cost": 0.25})
    service = _service_with(client)

    drafts: list[str] = []
    statuses: list[str] = []
    files: list[str] = []

    async def on_draft(text: str) -> None:
        drafts.append(text)

    async def on_status(text: str) -> None:
        statuses.append(text)

    async def on_file(path: str) -> None:
        files.append(path)

    result = await service.reply(1, "hi", on_draft=on_draft, on_status=on_status, on_file=on_file)

    assert result == "Hello world"
    assert drafts[0] == "Hello"
    assert any("~ writing" in s and "a.txt" in s for s in statuses)
    assert files == ["/tmp/a.txt"]
    assert service.get_usage(1).total_cost_usd == 0.25


async def test_reply_passes_images() -> None:
    client = FakeOmpClient([{"type": "agent_end", "isTerminal": True}])
    service = _service_with(client)

    await service.reply(1, "look", attachments=[(b"abc", "image/png")])

    assert client.images is not None
    assert client.images[0]["mimeType"] == "image/png"
    assert client.images[0]["data"] == base64.b64encode(b"abc").decode("ascii")


async def test_reset_session_stops_client() -> None:
    client = FakeOmpClient([])
    service = _service_with(client)

    await service.reset_session(1)

    assert client.stopped is True
    assert 1 not in service._clients


def test_normalize_tools_maps_claude_names_and_drops_mcp() -> None:
    assert _normalize_tools(None) is None
    assert _normalize_tools(["Read", "WebFetch", "mcp__keypal_line__react_to_message", "Bash"]) == [
        "read",
        "bash",
    ]


def test_encode_images_returns_none_without_attachments() -> None:
    assert _encode_images(None) is None
    assert _encode_images([]) is None


@pytest.mark.skipif(shutil.which("omp") is None, reason="omp is not installed")
async def test_omp_rpc_handshake() -> None:
    client = OmpRpcClient(extra_args=["--no-session", "--no-tools"])
    await client.start()
    try:
        assert client._ready.is_set()
    finally:
        await client.stop()


async def test_start_reports_exit_before_ready(tmp_path) -> None:
    fake = tmp_path / "fake-omp"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)

    client = OmpRpcClient(executable=str(fake))
    with pytest.raises(OmpRpcError, match="before the ready frame"):
        await client.start()
