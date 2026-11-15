"""ChannelContext + adapter dispatch tests for Phase 1 of reply-tools.

Covers the foundation pieces that don't depend on the running bot:
  - bind_*() builds a ChannelContext from a minimal stub Update / TalkMessage
  - current() raises NoChannelContextError outside any bind() scope
  - get_adapter() returns the matching adapter class for the bound channel
  - ContextVar isolates concurrent asyncio tasks (Telegram task and LINE task
    running in parallel must not see each other's bindings)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from keypal.tools.adapters import get_adapter
from keypal.tools.adapters.line import LineAdapter
from keypal.tools.adapters.telegram import TelegramAdapter
from keypal.tools.context import (
    ChannelContext,
    NoChannelContextError,
    bind,
    bind_line,
    bind_telegram,
    current,
)

# --- Stubs --------------------------------------------------------------


def _telegram_update_stub(chat_id: int = 100, user_id: int = 7, msg_id: int = 42):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=SimpleNamespace(message_id=msg_id),
    )


@dataclass
class _LineEventStub:
    from_mid: str = "Usender"
    to_mid: str = "Uchat"
    id: str = "msg-1"
    to_type: int = 0
    is_my_message: bool = False
    _client: object = None  # adapter expects this attribute


# --- Bind helpers -------------------------------------------------------


def test_current_raises_when_unbound():
    with pytest.raises(NoChannelContextError):
        current()


def test_bind_telegram_populates_fields():
    upd = _telegram_update_stub(chat_id=12345, user_id=99, msg_id=7)
    with bind_telegram(upd):
        ctx = current()
        assert ctx.channel == "telegram"
        assert ctx.chat_id == "12345"
        assert ctx.user_id == "99"
        assert ctx.reply_to_message_id == 7
        assert ctx.raw is upd


def test_bind_line_populates_fields():
    event = _LineEventStub(from_mid="Ualice", to_mid="Ubob", id="X")
    with bind_line(event):
        ctx = current()
        assert ctx.channel == "line"
        assert ctx.user_id == "Ualice"
        assert ctx.chat_id == "Ubob"
        assert ctx.reply_to_message_id == "X"
        assert ctx.raw is event


def test_bind_resets_on_exit():
    upd = _telegram_update_stub()
    with bind_telegram(upd):
        assert current().channel == "telegram"
    with pytest.raises(NoChannelContextError):
        current()


# --- Dispatcher ---------------------------------------------------------


def test_get_adapter_telegram():
    upd = _telegram_update_stub()
    with bind_telegram(upd):
        adapter = get_adapter()
        assert isinstance(adapter, TelegramAdapter)


def test_get_adapter_line():
    event = _LineEventStub()
    with bind_line(event):
        adapter = get_adapter()
        assert isinstance(adapter, LineAdapter)


def test_get_adapter_unknown_channel_raises():
    ctx = ChannelContext(channel="bogus", chat_id="x", user_id="y")  # type: ignore[arg-type]
    with bind(ctx), pytest.raises(ValueError, match="No adapter"):
        get_adapter()


# --- Concurrency --------------------------------------------------------


async def test_concurrent_tasks_have_isolated_contexts():
    """Two tasks bound to different channels must not leak ctx into each other."""
    barrier = asyncio.Event()
    seen: dict[str, str] = {}

    async def telegram_task():
        upd = _telegram_update_stub(chat_id=1)
        with bind_telegram(upd):
            barrier.set()
            await asyncio.sleep(0.01)  # yield so the other task runs while we hold ctx
            seen["telegram"] = current().channel

    async def line_task():
        await barrier.wait()
        event = _LineEventStub()
        with bind_line(event):
            await asyncio.sleep(0.01)
            seen["line"] = current().channel

    await asyncio.gather(telegram_task(), line_task())
    assert seen == {"telegram": "telegram", "line": "line"}


async def test_outer_task_unaffected_by_inner_bind():
    """If an inner task binds its own ctx, the outer task's ctx must survive."""
    outer = _telegram_update_stub(chat_id=999)
    with bind_telegram(outer):
        # Spawn a task that binds its own ctx, then wait for it
        async def inner():
            with bind_line(_LineEventStub()):
                await asyncio.sleep(0)

        await asyncio.create_task(inner())
        # Outer ctx must still be the Telegram one
        assert current().chat_id == "999"
