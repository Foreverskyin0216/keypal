"""Regression tests for linepy auth refresh.

Two behaviors pinned here:

1. **str|int field key fallback** — vanilla reads each refresh-response
   field as `get("name") or get(N)`. Keypal previously read int field ids
   only; if a response came string-keyed, expire silently never updated and
   the (now-removed) MAX_TOKEN_AGE proactive loop spammed refresh every 5
   min, eventually revoking the chain.
2. **Rotated refresh-token persistence** — linejs persists the new
   refreshToken returned by tokenrefresh (50d87f4); reusing a stale token
   fails the next refresh.
"""

from __future__ import annotations

import pytest

from linepy.client.exceptions import InternalError
from linepy.services.auth import AuthService


class _FakeStorage:
    def __init__(self, initial: dict | None = None):
        self._data = dict(initial or {})

    async def get(self, key):
        return self._data.get(key)

    async def set(self, key, value):
        self._data[key] = value


class _FakeRequester:
    """Stands in for client.request (RequestClient); only `.request()` is used."""

    def __init__(self, response: dict):
        self._response = response

    async def request(self, *args, **kwargs):
        return self._response


class _FakeClient:
    """Bare-minimum stand-in covering only what AuthService.try_refresh_token uses."""

    def __init__(self, refresh_response: dict):
        self.storage = _FakeStorage({"refreshToken": "old-rt"})
        self.auth_token = "old-at"
        self.request = _FakeRequester(refresh_response)
        self._emitted: list[tuple[str, str]] = []
        self._logged: list[tuple[str, dict]] = []

    def emit(self, evt, payload):
        self._emitted.append((evt, payload))

    def log(self, evt, payload):
        self._logged.append((evt, payload))


async def test_refresh_handles_string_keyed_response():
    """When LINE returns string keys, access-token/expire should update."""
    client = _FakeClient(
        {
            "accessToken": "new-at",
            "refreshToken": "new-rt",
            "tokenIssueTimeEpochSec": 1000,
            "durationUntilRefreshInSec": 3600,
        }
    )
    svc = AuthService(client)  # type: ignore[arg-type]

    ok = await svc.try_refresh_token()
    assert ok is True
    assert client.auth_token == "new-at"
    assert await client.storage.get("expire") == 4600


async def test_refresh_handles_int_keyed_response():
    """Int-keyed shape: 2=duration, 4=issueTime, 5=refreshToken."""
    client = _FakeClient({1: "new-at", 2: 3600, 4: 1000, 5: "new-rt"})
    svc = AuthService(client)  # type: ignore[arg-type]

    ok = await svc.try_refresh_token()
    assert ok is True
    assert client.auth_token == "new-at"
    assert await client.storage.get("expire") == 4600
    assert await client.storage.get("refreshToken") == "new-rt"


async def test_refresh_response_without_access_token_raises():
    client = _FakeClient({"unrelated": "stuff"})
    svc = AuthService(client)  # type: ignore[arg-type]

    with pytest.raises(InternalError):
        await svc.try_refresh_token()


async def test_refresh_persists_rotated_refresh_token_string_keyed():
    """A string-keyed rotated refreshToken must replace the stored one."""
    client = _FakeClient(
        {
            "accessToken": "new-at",
            "refreshToken": "rotated-rt",
            "tokenIssueTimeEpochSec": 1000,
            "durationUntilRefreshInSec": 3600,
        }
    )
    svc = AuthService(client)  # type: ignore[arg-type]

    await svc.try_refresh_token()
    assert await client.storage.get("refreshToken") == "rotated-rt"


async def test_refresh_persists_rotated_refresh_token_int_keyed():
    client = _FakeClient({1: "new-at", 2: 3600, 4: 1000, 5: "rotated-rt"})
    svc = AuthService(client)  # type: ignore[arg-type]

    await svc.try_refresh_token()
    assert await client.storage.get("refreshToken") == "rotated-rt"


async def test_refresh_keeps_token_when_response_has_none():
    client = _FakeClient({"accessToken": "new-at", "tokenIssueTimeEpochSec": 1000, "durationUntilRefreshInSec": 3600})
    svc = AuthService(client)  # type: ignore[arg-type]

    await svc.try_refresh_token()
    assert await client.storage.get("refreshToken") == "old-rt"


async def test_refresh_accepts_numeric_refresh_token():
    """LINE can store refreshToken as an int; it must still refresh."""
    client = _FakeClient({"accessToken": "new-at", "refreshToken": "new-rt"})
    client.storage._data["refreshToken"] = 384362
    svc = AuthService(client)  # type: ignore[arg-type]

    ok = await svc.try_refresh_token()

    assert ok is True
    assert client.auth_token == "new-at"
