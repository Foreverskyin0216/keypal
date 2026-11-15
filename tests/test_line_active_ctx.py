"""Regression tests for the active-context holder in keypal.tools.server.

Real incident: every LINE outgoing tool call (send_sticker, react, …) used
the FIRST chat the bot ever responded to. Cause: tools read ctx through
ContextVar.bind() set in the message handler, but the SDK's MCP-dispatch
runs in a child task whose context was frozen at SDK connect time. When the
bot's first turn happened to be in Square A, every subsequent tool call from
Square B / Square C also targeted Square A.

The fix: chat_service writes the live ChannelContext to a module-level
holder (set_active_ctx) right before client.query(), and the tools read the
holder in preference to the ContextVar. These tests pin that the holder
takes precedence and that "wrong square_chat_mid" can't leak through.
"""

from __future__ import annotations

import pytest

from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import (
    _send_sticker,
    set_active_ctx,
)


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
    return tool.handler(args)


@pytest.fixture(autouse=True)
def _clear_holder():
    """Make sure the module-level holder is empty around every test."""
    set_active_ctx(None)
    yield
    set_active_ctx(None)


async def test_active_ctx_overrides_stale_bind():
    """The holder wins: tools must use the active ctx, not a leftover bind().

    Reproduces the production bug where bind() leaked the FIRST chat's ctx
    into every later tool call. With the fix, set_active_ctx(live_ctx)
    overrides whatever bind() is around so the right Square is targeted.
    """
    live_event = _FakeSquareEvent(square_chat_mid="m_LIVE_chat")
    stale_event = _FakeSquareEvent(square_chat_mid="m_STALE_chat")

    # Simulate the broken state: an old bind() is still in scope (mimicking
    # the SDK task seeing the first-ever-bound ctx) while ChatService has
    # set the live ctx for the current reply.
    set_active_ctx(_ctx(live_event))
    with bind(_ctx(stale_event)):
        result = await _call(_send_sticker, {"package_id": 1, "sticker_id": 100})

    assert result.get("is_error") is None
    # Sticker MUST go to the live chat, not the stale one.
    live_event._client.base.square.send_message.assert_awaited_once()
    call = live_event._client.base.square.send_message.await_args
    assert call.kwargs["square_chat_mid"] == "m_LIVE_chat"
    # And the stale event's client must not have been touched.
    stale_event._client.base.square.send_message.assert_not_awaited()


async def test_holder_clears_between_replies():
    """After set_active_ctx(None), tools fall back to the bind / fail cleanly.

    Pins that ChatService.reply()'s `finally: set_active_ctx(None)` actually
    drops the ref so the next reply doesn't see the previous chat.
    """
    first_event = _FakeSquareEvent(square_chat_mid="m_first")
    set_active_ctx(_ctx(first_event))
    set_active_ctx(None)  # clean shutdown — like end of reply()

    # No bind, no holder → tool should refuse with the unbound error.
    result = await _call(_send_sticker, {"package_id": 1, "sticker_id": 100})
    assert result.get("is_error") is True
    first_event._client.base.square.send_message.assert_not_awaited()


async def test_holder_correctly_routes_consecutive_different_chats():
    """Two replies in a row to different Squares each go to the right place."""
    chat_a = _FakeSquareEvent(square_chat_mid="m_chat_A")
    chat_b = _FakeSquareEvent(square_chat_mid="m_chat_B")

    # First reply (in Square A)
    set_active_ctx(_ctx(chat_a))
    await _call(_send_sticker, {"package_id": 1, "sticker_id": 11})
    set_active_ctx(None)

    # Second reply (in Square B) — must NOT route to A
    set_active_ctx(_ctx(chat_b))
    await _call(_send_sticker, {"package_id": 2, "sticker_id": 22})
    set_active_ctx(None)

    a_call = chat_a._client.base.square.send_message.await_args
    b_call = chat_b._client.base.square.send_message.await_args
    assert a_call.kwargs["square_chat_mid"] == "m_chat_A"
    assert b_call.kwargs["square_chat_mid"] == "m_chat_B"
    assert a_call.kwargs["content_metadata"]["STKID"] == "11"
    assert b_call.kwargs["content_metadata"]["STKID"] == "22"


async def test_bind_only_still_works_when_holder_unset():
    """Backward-compat: existing tests with just bind() (no holder) keep working."""
    event = _FakeSquareEvent(square_chat_mid="m_bind_only")
    # No set_active_ctx — fall back to ContextVar bind.
    with bind(_ctx(event)):
        result = await _call(_send_sticker, {"package_id": 5, "sticker_id": 55})
    assert result.get("is_error") is None
    call = event._client.base.square.send_message.await_args
    assert call.kwargs["square_chat_mid"] == "m_bind_only"
