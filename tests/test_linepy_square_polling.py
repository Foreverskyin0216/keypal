"""Regression test for Square (`_listen_square`) polling cadence.

Real incident: the comment "No sleep needed - long polling returns immediately
when events available" was wrong for /SQ1. fetchMyEvents returns immediately
even with no events to deliver (unlike /SYNC4 which holds for ~2 min). Without
a sleep, the loop spun at ~40 req/sec and ran up 6500+ requests in 2 min before
we noticed.

Pin the fix: when the response carries no continuation_token (i.e., we just
drained all pending events), the loop must back off before re-polling.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from linepy.client.client import Client


@pytest.mark.asyncio
async def test_listen_square_sleeps_between_empty_polls(monkeypatch):
    """No continuation_token + no events → must sleep ≥0.5s before re-polling."""
    base = MagicMock()
    base.auth_token = "tok"
    base.profile = None

    fetch_calls: list[tuple] = []

    async def fake_fetch_my_events(*, sync_token, continuation_token, subscription_id):
        fetch_calls.append((sync_token, continuation_token, subscription_id))
        # Stop the loop after a few iterations so the test doesn't hang.
        if len(fetch_calls) >= 3:
            base.auth_token = None
        # Empty response: no events, no continuation. The pre-fix code would
        # have re-entered the loop with zero delay.
        return {2: [], 3: "sync-tok-1", 4: None}

    base.square = MagicMock()
    base.square.fetch_my_events = AsyncMock(side_effect=fake_fetch_my_events)

    client = Client(base)

    sleep_calls: list[float] = []
    real_sleep = asyncio.sleep

    async def tracking_sleep(seconds):
        sleep_calls.append(seconds)
        # Yield to the loop but don't actually wait.
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", tracking_sleep)

    await client._listen_square()

    # We made 3 fetches; each "no continuation_token" branch must have slept.
    assert base.square.fetch_my_events.await_count == 3
    # At least 3 sleeps of ≥1s — one after each empty poll. (There may also be
    # other small sleeps from error paths, but we shouldn't see any here since
    # no exception was raised.)
    one_second_sleeps = [s for s in sleep_calls if s >= 1]
    assert len(one_second_sleeps) >= 3, f"expected ≥3 one-second sleeps between empty polls, got {sleep_calls}"


@pytest.mark.asyncio
async def test_listen_square_does_not_sleep_while_paginating(monkeypatch):
    """When the server returns a continuation_token, drain immediately (no sleep).

    This is the inverse safety check: we don't want to slow down event delivery
    when there's still backlog to pull.
    """
    base = MagicMock()
    base.auth_token = "tok"
    base.profile = None

    responses = [
        # First call: events present + continuation token → keep paging.
        {2: [], 3: "s1", 4: "cont-1"},
        # Second call: still paging.
        {2: [], 3: "s2", 4: "cont-2"},
        # Third call: drained — no continuation token. Then we stop the loop.
        {2: [], 3: "s3", 4: None},
    ]
    idx = {"i": 0}

    async def fake_fetch_my_events(*, sync_token, continuation_token, subscription_id):
        i = idx["i"]
        idx["i"] += 1
        if i >= len(responses) - 1:
            # On the final (drained) response, also stop the loop so the test
            # doesn't keep polling forever.
            async def _stop():
                base.auth_token = None

            asyncio.get_event_loop().call_soon(lambda: setattr(base, "auth_token", None))
        return responses[i]

    base.square = MagicMock()
    base.square.fetch_my_events = AsyncMock(side_effect=fake_fetch_my_events)

    client = Client(base)

    sleep_calls: list[float] = []
    real_sleep = asyncio.sleep

    async def tracking_sleep(seconds):
        sleep_calls.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", tracking_sleep)

    await client._listen_square()

    # The two paginating calls (continuation_token set) must NOT have slept.
    # Only the final drained call should sleep — so at most 1 long sleep.
    one_second_sleeps = [s for s in sleep_calls if s >= 1]
    assert len(one_second_sleeps) <= 1, f"paginating polls should not sleep; got {sleep_calls}"
