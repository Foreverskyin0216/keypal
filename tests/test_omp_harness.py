"""Tests for the omp harness: event mapping, images, and RPC startup."""

from __future__ import annotations

import asyncio
import base64
import shutil

import pytest

from keypal.services.omp_chat import OmpChatService, _encode_images, _normalize_tools, _parse_approval
from keypal.services.omp_rpc import STDOUT_LINE_LIMIT, HostTool, OmpRpcClient, OmpRpcError
from keypal.services.safety import danger_gate


class FakeOmpClient:
    def __init__(self, events: list[dict], stats: dict | None = None) -> None:
        self.events = list(events)
        self.stats = stats or {"cost": 0.0}
        self.prompts: list[str] = []
        self.images: list[dict] | None = None
        self.stopped = False
        self.aborted = False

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

    async def abort(self) -> dict:
        self.aborted = True
        return {}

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


async def test_reply_handles_camelcase_tool_events() -> None:
    client = FakeOmpClient(
        [
            {
                "type": "tool_execution_start",
                "toolCallId": "t1",
                "toolName": "write",
                "arguments": {"file_path": "/tmp/camel.txt"},
            },
            {
                "type": "tool_execution_end",
                "toolCallId": "t1",
                "toolName": "write",
                "result": {},
            },
            {"type": "agent_end", "isTerminal": True},
        ]
    )
    service = _service_with(client)
    files: list[str] = []

    async def on_file(path: str) -> None:
        files.append(path)

    await service.reply(1, "hi", on_file=on_file)

    assert files == ["/tmp/camel.txt"]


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


def test_normalize_tools_maps_agent_names_and_drops_mcp() -> None:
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
    client = OmpRpcClient(extra_args=["--no-tools"])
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


async def test_start_sets_generous_stdout_line_limit(monkeypatch) -> None:
    captured: dict = {}

    class FakeProc:
        def __init__(self) -> None:
            self.stdin = None
            self.stdout = asyncio.StreamReader(limit=STDOUT_LINE_LIMIT)
            self.stderr = asyncio.StreamReader()
            self.stdout.feed_data(b'{"type":"ready"}\n')
            self.stdout.feed_eof()
            self.stderr.feed_eof()

        async def wait(self) -> int:
            return 0

    async def fake_create_subprocess_exec(*args, **kwargs):
        captured.update(kwargs)
        return FakeProc()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    client = OmpRpcClient()
    await client.start()
    try:
        assert captured["limit"] == STDOUT_LINE_LIMIT
        assert client._ready.is_set()
    finally:
        await client.stop()


def test_line_host_tools_registered() -> None:
    service = OmpChatService(
        system_prompt="test",
        allowed_tools=["WebSearch", "mcp__keypal_line__react_to_message"],
        enable_keypal_line_tools=True,
    )
    names = {tool.name for tool in service._host_tools}
    assert {
        "react_to_message",
        "send_whale_image",
        "web_read",
        "web_read_image",
        "send_image_url",
        "create_note",
        "list_notes",
        "read_note",
        "react_note",
        "delete_note",
        "list_chat_members",
        "open_thread",
    } <= names
    assert {
        "schedule_message",
        "schedule_prompt",
        "list_schedules",
        "cancel_schedule",
    } <= names
    assert "send_message" in names
    assert "no_reply" in names
    assert service._allowed_tools is not None
    assert "web_search" in service._allowed_tools
    # Host tools are registered via set_host_tools, not --tools.
    assert "react_to_message" not in service._allowed_tools


def test_bashkit_host_tool_registered() -> None:
    service = OmpChatService(system_prompt="test", enable_bashkit=True)
    assert "bashkit" in {tool.name for tool in service._host_tools}


def test_file_send_tool_is_gated() -> None:
    off = OmpChatService(system_prompt="test")
    assert "send_file" not in {tool.name for tool in off._host_tools}

    on = OmpChatService(system_prompt="test", enable_file_send=True)
    assert "send_file" in {tool.name for tool in on._host_tools}


async def test_host_tool_call_returns_result(monkeypatch) -> None:
    async def handler(args):
        return f"echo:{args['message']}"

    tool = HostTool(name="echo_host", description="echo", parameters={"type": "object"}, handler=handler)
    client = OmpRpcClient(host_tools=[tool])
    sent = []

    async def fake_send(payload):
        sent.append(payload)

    monkeypatch.setattr(client, "_send_notification", fake_send)
    await client._handle_host_tool_call({"id": "h1", "toolName": "echo_host", "arguments": {"message": "hi"}})
    assert sent[0]["type"] == "host_tool_result"
    assert sent[0]["result"]["content"][0]["text"] == "echo:hi"
    assert "isError" not in sent[0]


async def test_host_tool_error_flag_is_promoted(monkeypatch) -> None:
    async def handler(args):
        return {"content": [{"type": "text", "text": "nope"}], "is_error": True}

    tool = HostTool(name="fail_host", description="fail", parameters={"type": "object"}, handler=handler)
    client = OmpRpcClient(host_tools=[tool])
    sent = []

    async def fake_send(payload):
        sent.append(payload)

    monkeypatch.setattr(client, "_send_notification", fake_send)
    await client._handle_host_tool_call({"id": "h1", "toolName": "fail_host", "arguments": {}})
    assert sent[0]["isError"] is True
    assert "is_error" not in sent[0]["result"]


def test_parse_approval() -> None:
    assert _parse_approval("Allow tool: bash\nCommand: rm -rf /tmp/x") == ("bash", "rm -rf /tmp/x")
    assert _parse_approval("Allow tool: write\nPath: /tmp/a.txt") == ("write", "/tmp/a.txt")


class FakeUiClient:
    def __init__(self) -> None:
        self.values = []
        self.confirmations = []
        self.cancelled = []

    async def send_ui_value(self, request_id, value):
        self.values.append((request_id, value))

    async def send_ui_confirmation(self, request_id, confirmed):
        self.confirmations.append((request_id, confirmed))

    async def cancel_ui_request(self, request_id):
        self.cancelled.append(request_id)


async def test_approval_bridge_denies_dangerous_bash(monkeypatch) -> None:
    service = OmpChatService(system_prompt="test")
    client = FakeUiClient()
    calls = []

    async def fake_check(user_id, approval_id, command, label):
        calls.append((user_id, approval_id, command, label))
        return False

    monkeypatch.setattr(danger_gate, "check", fake_check)
    await service._handle_ui_request(
        1,
        {
            "type": "extension_ui_request",
            "id": "u1",
            "method": "select",
            "title": "Allow tool: bash\nCommand: rm -rf /tmp/x",
            "options": ["Approve", "Deny"],
        },
        client,
    )
    assert calls[0][2] == "rm -rf /tmp/x"
    assert client.values == [("u1", "Deny")]


async def test_approval_bridge_approves_safe_bash(monkeypatch) -> None:
    service = OmpChatService(system_prompt="test")
    client = FakeUiClient()

    async def fake_check(user_id, approval_id, command, label):
        raise AssertionError("safe command must not reach the gate")

    monkeypatch.setattr(danger_gate, "check", fake_check)
    await service._handle_ui_request(
        1,
        {
            "type": "extension_ui_request",
            "id": "u1",
            "method": "select",
            "title": "Allow tool: bash\nCommand: echo hi",
            "options": ["Approve", "Deny"],
        },
        client,
    )
    assert client.values == [("u1", "Approve")]


async def test_approval_bridge_ignores_passive_ui() -> None:
    service = OmpChatService(system_prompt="test")
    client = FakeUiClient()

    await service._handle_ui_request(
        1,
        {"type": "extension_ui_request", "id": "u1", "method": "setWidget"},
        client,
    )
    assert not client.values
    assert not client.confirmations
    assert not client.cancelled


async def test_omp_sessions_are_isolated_per_chat(monkeypatch, tmp_path) -> None:
    from keypal.services import omp_chat

    dirs: list[str] = []

    class FakeClient:
        def __init__(self, **kwargs) -> None:
            pass

        async def start(self) -> None:
            pass

        async def open_session(self, session_dir: str) -> dict:
            dirs.append(session_dir)
            return {"resumed": False, "sessionId": "test"}

    monkeypatch.setattr(omp_chat, "OmpRpcClient", FakeClient)
    monkeypatch.setattr(omp_chat, "OMP_SESSION_ROOT", tmp_path)

    group = OmpChatService(system_prompt="test", session_prefix="line-c_group")
    square = OmpChatService(system_prompt="test", session_prefix="line-m_square")
    await group._client_for(1)
    await square._client_for(1)

    assert dirs[0] != dirs[1]
    assert "c_group" in dirs[0]
    assert "m_square" in dirs[1]


def test_build_command_keeps_session_when_persistence_enabled() -> None:
    client = OmpRpcClient(no_session=False)
    assert "--no-session" not in client._build_command()


def test_build_command_uses_always_ask_and_no_session() -> None:
    client = OmpRpcClient(approval_mode="always-ask")
    cmd = client._build_command()
    assert "--approval-mode" in cmd
    assert "always-ask" in cmd
    assert "--no-session" in cmd
    assert "--no-ui" not in cmd


async def test_no_reply_aborts_before_follow_up_model_call() -> None:
    client = FakeOmpClient(
        [
            {"type": "tool_execution_start", "tool_call_id": "t1", "tool_name": "no_reply", "args": {}},
            {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "discard me"}},
            {"type": "agent_end", "isTerminal": True},
        ]
    )
    service = _service_with(client)

    result = await service.reply(1, "hi")

    assert result == ""
    assert client.aborted is True
