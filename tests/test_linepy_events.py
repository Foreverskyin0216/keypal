"""Tests for linepy's event emitter delivery guarantees."""

from __future__ import annotations

import asyncio
import gc

from linepy.client.events import TypedEventEmitter


async def test_async_handler_tasks_are_retained_until_done() -> None:
    emitter = TypedEventEmitter()
    gate = asyncio.Event()
    seen: list[int] = []

    async def handler(value: int) -> None:
        await gate.wait()
        seen.append(value)

    emitter.on("x", handler)
    emitter.emit("x", 1)

    # The event loop only holds weak task references; the emitter must keep
    # the task alive across a collection.
    gc.collect()
    assert len(emitter._background_tasks) == 1

    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert seen == [1]
    assert not emitter._background_tasks


async def test_failing_async_handler_does_not_stop_others() -> None:
    emitter = TypedEventEmitter()
    seen: list[int] = []

    async def bad(value: int) -> None:
        raise RuntimeError("boom")

    async def good(value: int) -> None:
        seen.append(value)

    emitter.on("x", bad, good)
    emitter.emit("x", 7)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert seen == [7]


async def test_failing_sync_handler_does_not_stop_others() -> None:
    emitter = TypedEventEmitter()
    seen: list[int] = []

    def bad(value: int) -> None:
        raise RuntimeError("boom")

    def good(value: int) -> None:
        seen.append(value)

    emitter.on("x", bad, good)
    emitter.emit("x", 9)

    assert seen == [9]


async def test_sync_handler_returning_coroutine_is_run() -> None:
    emitter = TypedEventEmitter()
    seen: list[int] = []

    def handler(value: int):
        async def inner() -> None:
            seen.append(value)

        return inner()

    emitter.on("x", handler)
    emitter.emit("x", 11)
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert seen == [11]
