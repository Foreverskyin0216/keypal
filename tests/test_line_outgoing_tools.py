"""Tests for the new LINE outgoing tools: send_sticker, send_image_url,
list_chat_members.

Each tool reads the bound ChannelContext and dispatches via the linepy
Client on the bound event. Tests use stub events + a fake client mirroring
just the surface the tools touch.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import (
    _list_chat_members,
    _send_image_url,
    _send_sticker,
)

# --- Fakes -----------------------------------------------------------------


class _FakeTalkClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.talk = AsyncMock()
        self.base.obs = AsyncMock()


class _FakeSquareClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.square = AsyncMock()
        self.base.talk = AsyncMock()  # not used but kept for parity


class _FakeTalkEvent:
    def __init__(self, *, to_type=0, to_mid="u_to", from_mid="u_from"):
        self.to_type = to_type
        self.to_mid = to_mid
        self.from_mid = from_mid
        self.is_my_message = False
        self._client = _FakeTalkClient()


class _FakeSquareEvent:
    def __init__(self, *, square_chat_mid="m_chat", from_mid="p_from"):
        self.square_chat_mid = square_chat_mid
        self.from_mid = from_mid
        self._client = _FakeSquareClient()


def _line(event) -> ChannelContext:
    return ChannelContext(
        channel="line",
        chat_id=getattr(event, "square_chat_mid", None) or event.to_mid,
        user_id=event.from_mid,
        raw=event,
    )


def _call(tool, args):
    return tool(args)


# --- send_sticker ----------------------------------------------------------


async def test_send_sticker_talk_group():
    """Group: recipient is the group mid; goes through talk.send_message."""
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    with bind(_line(event)):
        result = await _call(_send_sticker, {"package_id": 1, "sticker_id": 100})
    assert result.get("is_error") is None
    event._client.base.talk.send_message.assert_awaited_once()
    call = event._client.base.talk.send_message.await_args
    assert call.kwargs["to"] == "c_group"
    assert call.kwargs["content_type"] == 7
    assert call.kwargs["content_metadata"]["STKID"] == "100"
    assert call.kwargs["content_metadata"]["STKPKGID"] == "1"


async def test_send_sticker_talk_dm_uses_sender_mid():
    event = _FakeTalkEvent(to_type=0, from_mid="u_alice", to_mid="u_self")
    with bind(_line(event)):
        await _call(_send_sticker, {"package_id": 2, "sticker_id": 200})
    call = event._client.base.talk.send_message.await_args
    # is_my_message=False so the routing returns from_mid
    assert call.kwargs["to"] == "u_alice"


async def test_send_sticker_square_uses_square_chat_mid():
    event = _FakeSquareEvent(square_chat_mid="m_chatX")
    with bind(_line(event)):
        await _call(_send_sticker, {"package_id": 3, "sticker_id": 300})
    call = event._client.base.square.send_message.await_args
    assert call.kwargs["square_chat_mid"] == "m_chatX"
    assert call.kwargs["content_type"] == 7
    assert call.kwargs["content_metadata"]["STKID"] == "300"


async def test_send_sticker_in_thread_routes_into_thread():
    """Sticker sent while bound to a thread message must land IN the thread,
    not leak into the main Square. Pre-fix the bot called send_message which
    posts to the chat top-level."""
    event = _FakeSquareEvent(square_chat_mid="m_chatX")
    event.thread_mid = "t_thread_42"  # mark as in-thread
    with bind(_line(event)):
        await _call(_send_sticker, {"package_id": 4, "sticker_id": 400})
    sq = event._client.base.square
    sq.send_thread_message.assert_awaited_once()
    sq.send_message.assert_not_awaited()
    call = sq.send_thread_message.await_args
    assert call.kwargs["chat_mid"] == "m_chatX"
    assert call.kwargs["thread_mid"] == "t_thread_42"
    assert call.kwargs["content_type"] == 7
    assert call.kwargs["content_metadata"]["STKID"] == "400"


async def test_send_sticker_invalid_args_rejected():
    event = _FakeTalkEvent()
    with bind(_line(event)):
        result = await _call(_send_sticker, {"package_id": "not-int", "sticker_id": 1})
    assert result.get("is_error") is True
    event._client.base.talk.send_message.assert_not_awaited()


async def test_send_sticker_outside_line_rejected():
    tg = ChannelContext(channel="telegram", chat_id="x", user_id="y", raw=object())
    with bind(tg):
        result = await _call(_send_sticker, {"package_id": 1, "sticker_id": 1})
    assert result.get("is_error") is True


# --- send_image_url --------------------------------------------------------


async def test_send_image_url_happy_path(monkeypatch):
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    fake_response = type(
        "R",
        (),
        {
            "headers": {"content-type": "image/png"},
            "content": b"\x89PNG" + b"\x00" * 100,
            "raise_for_status": lambda self: None,
        },
    )()

    class _FakeAsyncClient:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _url):
            return fake_response

    import httpx as _httpx

    monkeypatch.setattr(_httpx, "AsyncClient", _FakeAsyncClient)

    with bind(_line(event)):
        result = await _call(_send_image_url, {"url": "https://x.test/y.png", "caption": ""})

    assert result.get("is_error") is None
    event._client.base.obs.upload_talk_image.assert_awaited_once()
    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["to"] == "c_group"
    assert call.kwargs["filename"].endswith(".png")
    assert call.kwargs["e2ee"] is False
    # No caption → no follow-up text
    event._client.base.talk.send_message.assert_not_awaited()


async def test_send_image_url_with_caption_sends_followup(monkeypatch):
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    fake = type(
        "R",
        (),
        {
            "headers": {"content-type": "image/jpeg"},
            "content": b"\xff\xd8\xff" + b"\x00" * 50,
            "raise_for_status": lambda self: None,
        },
    )()

    class _FakeAsyncClient:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _url):
            return fake

    import httpx as _httpx

    monkeypatch.setattr(_httpx, "AsyncClient", _FakeAsyncClient)

    with bind(_line(event)):
        await _call(
            _send_image_url,
            {"url": "https://x.test/y.jpg", "caption": "look at this"},
        )

    event._client.base.talk.send_message.assert_awaited_once()
    call = event._client.base.talk.send_message.await_args
    assert call.kwargs["text"] == "look at this"


async def test_send_image_url_rejects_non_http():
    event = _FakeTalkEvent()
    with bind(_line(event)):
        result = await _call(_send_image_url, {"url": "ftp://x/y.png", "caption": ""})
    assert result.get("is_error") is True
    event._client.base.obs.upload_talk_image.assert_not_awaited()


async def test_send_image_url_rejects_non_image_mime(monkeypatch):
    event = _FakeTalkEvent()
    fake = type(
        "R",
        (),
        {
            "headers": {"content-type": "text/html"},
            "content": b"<html/>",
            "raise_for_status": lambda self: None,
        },
    )()

    class _FakeAsyncClient:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _url):
            return fake

    import httpx as _httpx

    monkeypatch.setattr(_httpx, "AsyncClient", _FakeAsyncClient)
    with bind(_line(event)):
        result = await _call(_send_image_url, {"url": "https://x.test/page", "caption": ""})
    assert result.get("is_error") is True


async def test_send_image_url_rejects_oversized(monkeypatch):
    event = _FakeTalkEvent()
    fake = type(
        "R",
        (),
        {
            "headers": {"content-type": "image/png"},
            "content": b"\x00" * (5 * 1024 * 1024 + 1),
            "raise_for_status": lambda self: None,
        },
    )()

    class _FakeAsyncClient:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _url):
            return fake

    import httpx as _httpx

    monkeypatch.setattr(_httpx, "AsyncClient", _FakeAsyncClient)
    with bind(_line(event)):
        result = await _call(_send_image_url, {"url": "https://x.test/big.png", "caption": ""})
    assert result.get("is_error") is True


async def test_send_image_url_square_uploads_image(monkeypatch):
    event = _FakeSquareEvent(square_chat_mid="m_chatX")
    fake = type(
        "R",
        (),
        {
            "headers": {"content-type": "image/png"},
            "content": b"\x89PNG" + b"\x00" * 50,
            "raise_for_status": lambda self: None,
        },
    )()

    class _FakeAsyncClient:
        def __init__(self, *_a, **_kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, _url):
            return fake

    import httpx as _httpx

    monkeypatch.setattr(_httpx, "AsyncClient", _FakeAsyncClient)

    with bind(_line(event)):
        result = await _call(_send_image_url, {"url": "https://x.test/y.png", "caption": "look"})

    assert result.get("is_error") is None
    sq = event._client.base.square
    sq.send_image.assert_awaited_once()
    call = sq.send_image.await_args
    assert call.kwargs["square_chat_mid"] == "m_chatX"
    assert call.kwargs["filename"].endswith(".png")
    sq.send_message.assert_awaited_once()
    assert sq.send_message.await_args.kwargs["text"] == "look"


# --- list_chat_members ----------------------------------------------------


async def test_list_members_talk_group_extracts_int_keys():
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    event._client.base.talk.get_chat = AsyncMock(
        return_value={
            7: [
                {1: "u_alice", 20: "Alice"},
                {1: "u_bob", 20: "Bob"},
            ]
        }
    )
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})
    assert result.get("is_error") is None
    parsed = json.loads(result["content"][0]["text"])
    assert parsed == [
        {"mid": "u_alice", "display_name": "Alice"},
        {"mid": "u_bob", "display_name": "Bob"},
    ]


async def test_list_members_talk_group_extracts_string_keys():
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    event._client.base.talk.get_chat = AsyncMock(
        return_value={
            "members": [
                {"mid": "u_alice", "displayName": "Alice"},
            ]
        }
    )
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})
    parsed = json.loads(result["content"][0]["text"])
    assert parsed == [{"mid": "u_alice", "display_name": "Alice"}]


async def test_list_members_talk_dm_returns_partner():
    event = _FakeTalkEvent(to_type=0, from_mid="u_alice", to_mid="u_self")
    event._client.base.talk.get_contact = AsyncMock(return_value={1: "u_alice", 20: "Alice"})
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})
    parsed = json.loads(result["content"][0]["text"])
    assert parsed == [{"mid": "u_alice", "display_name": "Alice"}]


async def test_list_members_square_extracts():
    event = _FakeSquareEvent()
    event._client.base.square.get_square_chat_members = AsyncMock(
        return_value={
            "squareMembers": [
                {"squareMemberMid": "p_a", "displayName": "PA"},
                {"squareMemberMid": "p_b", "displayName": "PB"},
            ]
        }
    )
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})
    parsed = json.loads(result["content"][0]["text"])
    assert parsed == [
        {"mid": "p_a", "display_name": "PA"},
        {"mid": "p_b", "display_name": "PB"},
    ]


async def test_list_members_outside_line_rejected():
    tg = ChannelContext(channel="telegram", chat_id="x", user_id="y", raw=object())
    with bind(tg):
        result = await _call(_list_chat_members, {})
    assert result.get("is_error") is True


@pytest.mark.parametrize(
    "tool",
    [_send_sticker, _send_image_url, _list_chat_members],
)
async def test_unbound_context_rejected(tool):
    if tool is _send_sticker:
        args = {"package_id": 1, "sticker_id": 1}
    elif tool is _send_image_url:
        args = {"url": "https://x/y.png", "caption": ""}
    else:
        args = {}
    result = await _call(tool, args)
    assert result.get("is_error") is True
