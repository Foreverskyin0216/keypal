"""Regression tests for HTTP-status handling in linepy.client.request.

Pin two behaviors:
  1. 401/403/410 trigger a token refresh + retry once (matches the existing
     MUST_REFRESH_V3_TOKEN reactive path). Real-world cause: LINE returns
     410 on SYNC4 when the polling session is invalidated (another device
     logged in, kicking ours); the listener used to silently lock up.
  2. Other 4xx/5xx raise InternalError("HTTPError", ...) so the listener
     gets a recognizable error message instead of None / AttributeError.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from linepy.client.exceptions import InternalError
from linepy.client.request import RequestClient


class _FakeStorage:
    def __init__(self, refresh_token: str | None = "rt"):
        self._data = {"refreshToken": refresh_token} if refresh_token else {}

    async def get(self, key):
        return self._data.get(key)

    async def set(self, key, value):
        self._data[key] = value


class _FakeAuth:
    def __init__(self):
        self.try_refresh_token = AsyncMock()


def _make_response(status_code: int, content: bytes = b"", text: str = ""):
    """httpx.Response stub with the fields request.py reads."""
    r = MagicMock()
    r.status_code = status_code
    r.content = content
    r.text = text
    r.headers = {}
    return r


def _make_request_client(*, refresh_token="rt", post_responses=None):
    """RequestClient wired against fake storage/auth/HTTP for unit testing."""
    client = MagicMock()
    client.endpoint = "legy.line-apps.com"
    client.device_details = MagicMock(
        device="DESKTOPWIN",
        app_version="14.0.0",
        system_name="Mac",
        system_version="14",
    )
    client.config = MagicMock(timeout=30000)
    client.auth_token = "old-at"
    client.storage = _FakeStorage(refresh_token=refresh_token)
    client.auth = _FakeAuth()
    client.emit = MagicMock()

    rc = RequestClient(client)

    # Wire the http_client to return the queued responses one at a time
    if post_responses is None:
        post_responses = []
    post_mock = AsyncMock(side_effect=post_responses)

    async def _get_http_client():
        m = MagicMock()
        m.is_closed = False
        m.post = post_mock
        return m

    rc.get_http_client = _get_http_client  # type: ignore[assignment]
    return rc, post_mock, client


# Patch write_thrift / read_thrift so we don't need real LINE protocol bytes.
@pytest.fixture(autouse=True)
def _stub_thrift(monkeypatch):
    import linepy.client.request as r

    monkeypatch.setattr(r, "write_thrift", lambda *_a, **_kw: b"x")

    class _Parsed:
        def __init__(self, data):
            self.data = data

    def _read_thrift(buf, _proto):
        # On the retry, the body will be parsed as success.
        return _Parsed({0: {"ok": True}})

    monkeypatch.setattr(r, "read_thrift", _read_thrift)


# --- 410 → refresh + retry ---------------------------------------------


async def test_410_triggers_refresh_and_retries():
    rc, post, client = _make_request_client(
        post_responses=[
            _make_response(410),  # first call: session kicked
            _make_response(200, content=b"\x00"),  # retry: success
        ]
    )
    result = await rc.request([], "talkSync", protocol_type=4, path="/S4")
    client.auth.try_refresh_token.assert_awaited_once()
    assert post.await_count == 2
    assert result == {"ok": True}


async def test_401_triggers_refresh_and_retries():
    rc, post, client = _make_request_client(post_responses=[_make_response(401), _make_response(200, content=b"\x00")])
    await rc.request([], "x", protocol_type=4, path="/S4")
    client.auth.try_refresh_token.assert_awaited_once()


async def test_403_triggers_refresh_and_retries():
    rc, post, client = _make_request_client(post_responses=[_make_response(403), _make_response(200, content=b"\x00")])
    await rc.request([], "x", protocol_type=4, path="/S4")
    client.auth.try_refresh_token.assert_awaited_once()


# --- Refresh failure → raise auth error ---------------------------------


async def test_410_no_refresh_token_raises_auth_error():
    rc, post, client = _make_request_client(
        refresh_token=None,
        post_responses=[_make_response(410)],
    )
    with pytest.raises(InternalError) as excinfo:
        await rc.request([], "x", protocol_type=4, path="/S4")
    assert "AUTHENTICATION_FAILED" in str(excinfo.value) or excinfo.value.code == "AUTHENTICATION_FAILED"
    client.auth.try_refresh_token.assert_not_awaited()


async def test_410_refresh_raises_then_we_raise_auth_error():
    rc, post, client = _make_request_client(
        post_responses=[_make_response(410)],
    )
    client.auth.try_refresh_token.side_effect = RuntimeError("server down")
    with pytest.raises(InternalError):
        await rc.request([], "x", protocol_type=4, path="/S4")


# --- 5xx → HTTPError without refresh ------------------------------------


async def test_500_raises_http_error_without_refresh():
    rc, post, client = _make_request_client(post_responses=[_make_response(500, text="server exploded")])
    with pytest.raises(InternalError) as excinfo:
        await rc.request([], "x", protocol_type=4, path="/S4")
    assert "HTTP" in str(excinfo.value)
    client.auth.try_refresh_token.assert_not_awaited()


async def test_404_raises_http_error_without_refresh():
    rc, post, client = _make_request_client(post_responses=[_make_response(404, text="not found")])
    with pytest.raises(InternalError):
        await rc.request([], "x", protocol_type=4, path="/S4")
    client.auth.try_refresh_token.assert_not_awaited()


# --- 200 path unchanged --------------------------------------------------


async def test_200_with_empty_body_returns_none():
    rc, post, client = _make_request_client(post_responses=[_make_response(200, content=b"")])
    result = await rc.request([], "x", protocol_type=4, path="/S4")
    assert result is None
    client.auth.try_refresh_token.assert_not_awaited()


# --- _is_retry guard prevents infinite recursion -------------------------


async def test_retry_410_does_not_re_refresh():
    """If the retry call ALSO gets 410, we shouldn't refresh+retry again."""
    rc, post, client = _make_request_client(
        post_responses=[
            _make_response(410),  # first call
            _make_response(410),  # retry STILL 410 — must NOT loop refresh
        ]
    )
    with pytest.raises(InternalError):
        await rc.request([], "x", protocol_type=4, path="/S4")
    # Refresh attempted once, second 410 raised AUTHENTICATION_FAILED directly
    assert client.auth.try_refresh_token.await_count == 1
    assert post.await_count == 2


async def test_sync4_410_defers_recovery_to_listener():
    rc, post, client = _make_request_client(post_responses=[_make_response(410)])
    with pytest.raises(InternalError) as excinfo:
        await rc.request([], "talkSync", protocol_type=4, path="/SYNC4")
    assert excinfo.value.code == "SYNC_SESSION_EXPIRED"
    client.auth.try_refresh_token.assert_not_awaited()
    assert post.await_count == 1
