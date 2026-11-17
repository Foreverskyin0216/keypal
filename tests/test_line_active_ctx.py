"""Regression tests for the active-context holder in keypal.tools.server.

Real incident: every LINE outgoing tool call (image, react, …) used
the FIRST chat the bot ever responded to. Cause: tools read ctx through
ContextVar.bind() set in the message handler, but the host-tool dispatch
runs in a child task whose context was frozen at RPC connect time. When the
bot's first turn happened to be in Square A, every subsequent tool call from
Square B / Square C also targeted Square A.

The fix: OmpChatService writes the live ChannelContext to a module-level
holder (set_active_ctx) right before client.query(), and the tools read the
holder in preference to the ContextVar. These tests pin that the holder
takes precedence and that "wrong square_chat_mid" can't leak through.
"""

from __future__ import annotations

import pytest

from keypal.config import settings
from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import _send_whale_image, set_active_ctx


class _FakeSquareClient:
    def __init__(self):
        from unittest.mock import AsyncMock

        self.base = type("B", (), {})()
        self.base.square = AsyncMock()


class _FakeSquareEvent:
    def __init__(self, *, square_chat_mid: str, from_mid: str = "p_user"):
        self.square_chat_mid = square_chat_mid
        self.from_mid = from_mid
        self._client = _FakeSquareClient()


def _ctx(event: _FakeSquareEvent) -> ChannelContext:
    return ChannelContext(
        channel="line",
        chat_id=event.square_chat_mid,
        user_id=event.from_mid,
        reply_to_message_id="msg-1",
        raw=event,
    )


def _call(tool, args):
    return tool(args)


async def _send(event: _FakeSquareEvent):
    return await _call(_send_whale_image, {"name": "test"})


@pytest.fixture(autouse=True)
def _image_dir(tmp_path, monkeypatch):
    directory = tmp_path / "whale"
    directory.mkdir()
    (directory / "test.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    monkeypatch.setattr(settings, "line_image_dir", str(directory))


@pytest.fixture(autouse=True)
def _clear_holder():
    """Make sure the module-level holder is empty around every test."""
    set_active_ctx(None)
    yield
    set_active_ctx(None)


async def test_active_ctx_overrides_stale_bind():
    live_event = _FakeSquareEvent(square_chat_mid="m_LIVE_chat")
    stale_event = _FakeSquareEvent(square_chat_mid="m_STALE_chat")

    set_active_ctx(_ctx(live_event))
    with bind(_ctx(stale_event)):
        result = await _send(live_event)

    assert result.get("is_error") is None
    live_event._client.base.square.send_image.assert_awaited_once()
    call = live_event._client.base.square.send_image.await_args
    assert call.kwargs["square_chat_mid"] == "m_LIVE_chat"
    stale_event._client.base.square.send_image.assert_not_awaited()


async def test_holder_clears_between_replies():
    first_event = _FakeSquareEvent(square_chat_mid="m_first")
    set_active_ctx(_ctx(first_event))
    set_active_ctx(None)

    result = await _send(first_event)

    assert result.get("is_error") is True
    first_event._client.base.square.send_image.assert_not_awaited()


async def test_holder_correctly_routes_consecutive_different_chats():
    chat_a = _FakeSquareEvent(square_chat_mid="m_chat_A")
    chat_b = _FakeSquareEvent(square_chat_mid="m_chat_B")

    set_active_ctx(_ctx(chat_a))
    await _send(chat_a)
    set_active_ctx(None)

    set_active_ctx(_ctx(chat_b))
    await _send(chat_b)
    set_active_ctx(None)

    a_call = chat_a._client.base.square.send_image.await_args
    b_call = chat_b._client.base.square.send_image.await_args
    assert a_call.kwargs["square_chat_mid"] == "m_chat_A"
    assert b_call.kwargs["square_chat_mid"] == "m_chat_B"


async def test_bind_only_still_works_when_holder_unset():
    event = _FakeSquareEvent(square_chat_mid="m_bind_only")
    with bind(_ctx(event)):
        result = await _send(event)
    assert result.get("is_error") is None
    call = event._client.base.square.send_image.await_args
    assert call.kwargs["square_chat_mid"] == "m_bind_only"
