"""Tests for the sandboxed bashkit LINE tool."""

from __future__ import annotations

import pytest

pytest.importorskip("bashkit")

from keypal.config import settings  # noqa: E402
from keypal.tools import bashkit_tool  # noqa: E402
from keypal.tools.bashkit_tool import run_bashkit  # noqa: E402
from keypal.tools.context import ChannelContext  # noqa: E402
from keypal.tools.server import set_active_ctx  # noqa: E402


class FakeDmEvent:
    to_type = 0
    from_mid = "u" + "1" * 32
    to_mid = "c" + "2" * 32


class FakeGroupEvent(FakeDmEvent):
    to_type = 2


class FakeSquareEvent:
    square_chat_mid = "c" + "3" * 32
    from_mid = "u" + "1" * 32


def _ctx(event) -> ChannelContext:
    chat_id = getattr(event, "square_chat_mid", None) or getattr(event, "to_mid", "chat")
    return ChannelContext(
        channel="line",
        chat_id=chat_id,
        user_id=event.from_mid,
        raw=event,
    )


@pytest.fixture(autouse=True)
def _reset_state():
    bashkit_tool._calls.clear()
    set_active_ctx(None)
    yield
    bashkit_tool._calls.clear()
    set_active_ctx(None)


async def test_bashkit_echo() -> None:
    set_active_ctx(_ctx(FakeDmEvent()))
    result = await run_bashkit({"commands": "echo hi"})
    text = result["content"][0]["text"]
    assert "hi" in text
    assert result.get("is_error") is not True


async def test_bashkit_rejects_group() -> None:
    set_active_ctx(_ctx(FakeGroupEvent()))
    result = await run_bashkit({"commands": "echo hi"})
    assert result["is_error"] is True
    assert "1:1" in result["content"][0]["text"]


async def test_bashkit_rejects_square(monkeypatch) -> None:
    monkeypatch.setattr(settings, "line_bashkit_allow_square", False)
    set_active_ctx(_ctx(FakeSquareEvent()))
    result = await run_bashkit({"commands": "echo hi"})
    assert result["is_error"] is True
    assert "1:1" in result["content"][0]["text"]


async def test_bashkit_rejects_long_commands() -> None:
    set_active_ctx(_ctx(FakeDmEvent()))
    result = await run_bashkit({"commands": "echo " + "x" * 4000})
    assert result["is_error"] is True
    assert "too long" in result["content"][0]["text"]


async def test_bashkit_rejects_without_context() -> None:
    result = await run_bashkit({"commands": "echo hi"})
    assert result["is_error"] is True


async def test_bashkit_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "line_bashkit_rate_limit", 1)
    set_active_ctx(_ctx(FakeDmEvent()))

    first = await run_bashkit({"commands": "echo hi"})
    second = await run_bashkit({"commands": "echo hi"})

    assert first.get("is_error") is not True
    assert second["is_error"] is True
    assert "rate limit" in second["content"][0]["text"]


async def test_bashkit_cannot_run_real_binaries() -> None:
    set_active_ctx(_ctx(FakeDmEvent()))
    result = await run_bashkit({"commands": "uv --version"})
    text = result["content"][0]["text"]
    assert "command not found" in text


async def test_bashkit_output_is_truncated() -> None:
    set_active_ctx(_ctx(FakeDmEvent()))
    commands = "head -c 5000 /dev/zero | tr '\\0' x"
    result = await run_bashkit({"commands": commands})
    text = result["content"][0]["text"]
    assert "truncated" in text
    assert len(text) < 5000


async def test_bashkit_square_allowed_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "line_bashkit_allow_square", True)
    set_active_ctx(_ctx(FakeSquareEvent()))

    result = await run_bashkit({"commands": "echo hi"})

    assert result.get("is_error") is not True
    assert "hi" in result["content"][0]["text"]


async def test_bashkit_group_still_rejected_when_square_enabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "line_bashkit_allow_square", True)
    set_active_ctx(_ctx(FakeGroupEvent()))

    result = await run_bashkit({"commands": "echo hi"})

    assert result["is_error"] is True
    assert "1:1" in result["content"][0]["text"]
