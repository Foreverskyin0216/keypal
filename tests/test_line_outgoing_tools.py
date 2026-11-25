"""Tests for LINE outgoing tools: local whale images and member listing."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from keypal.config import settings
from keypal.tools.context import ChannelContext, bind
from keypal.tools.line import images as line_images
from keypal.tools.server import _list_chat_members, _send_whale_image


class _FakeTalkClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.talk = AsyncMock()
        self.base.obs = AsyncMock()


class _FakeSquareClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.square = AsyncMock()
        self.base.talk = AsyncMock()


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


@pytest.fixture(autouse=True)
def image_dir(tmp_path, monkeypatch):
    directory = tmp_path / "whale"
    directory.mkdir()
    (directory / "剛吃飽.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)
    (directory / "很開心的時候.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)
    monkeypatch.setattr(settings, "line_image_dir", str(directory))
    return directory


# --- send_whale_image ------------------------------------------------------


async def test_send_whale_image_talk_group():
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    ctx = _line(event)
    with bind(ctx):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is None
    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["to"] == "c_group"
    assert call.kwargs["filename"] == "剛吃飽.png"
    assert call.kwargs["data"].startswith(b"\x89PNG")
    assert call.kwargs["e2ee"] is False
    assert ctx.sent_messages == 1


async def test_send_whale_image_talk_dm_uses_sender_mid():
    event = _FakeTalkEvent(to_type=0, from_mid="u_alice", to_mid="u_self")
    with bind(_line(event)):
        await _call(_send_whale_image, {"name": "很開心的時候"})

    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["to"] == "u_alice"


async def test_send_whale_image_square_uploads_image():
    event = _FakeSquareEvent(square_chat_mid="m_chatX")
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "剛吃飽", "caption": "look"})

    assert result.get("is_error") is None
    sq = event._client.base.square
    sq.send_image.assert_awaited_once()
    call = sq.send_image.await_args
    assert call.kwargs["square_chat_mid"] == "m_chatX"
    assert call.kwargs["filename"] == "剛吃飽.png"
    sq.send_message.assert_awaited_once()
    assert sq.send_message.await_args.kwargs["text"] == "look"


async def test_send_whale_image_retries_connection_error():
    event = _FakeSquareEvent(square_chat_mid="m_retry")
    event._client.base.square.send_image = AsyncMock(side_effect=[httpx.ConnectError("boom"), {}])
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is None
    assert event._client.base.square.send_image.await_count == 2


async def test_send_whale_image_does_not_retry_read_error():
    event = _FakeSquareEvent(square_chat_mid="m_no_retry")
    event._client.base.square.send_image = AsyncMock(side_effect=httpx.ReadError("ambiguous"))
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is True
    assert event._client.base.square.send_image.await_count == 1


async def test_send_whale_image_missing_name_rejected():
    event = _FakeTalkEvent()
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "不存在"})

    assert result.get("is_error") is True
    event._client.base.obs.upload_talk_image.assert_not_awaited()


async def test_send_whale_image_rejects_path_traversal():
    event = _FakeTalkEvent()
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "../secret"})

    assert result.get("is_error") is True
    event._client.base.obs.upload_talk_image.assert_not_awaited()


async def test_send_whale_image_respects_no_reply():
    event = _FakeTalkEvent()
    ctx = _line(event)
    ctx.no_reply = True
    with bind(ctx):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is not True
    event._client.base.obs.upload_talk_image.assert_not_awaited()
    assert ctx.sent_messages == 0


async def test_send_whale_image_rejects_empty_name():
    event = _FakeTalkEvent()
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "   "})

    assert result.get("is_error") is True


async def test_send_whale_image_rejects_oversized(monkeypatch):
    event = _FakeTalkEvent()
    monkeypatch.setattr(line_images, "_MAX_IMAGE_BYTES", 10)
    with bind(_line(event)):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is True
    event._client.base.obs.upload_talk_image.assert_not_awaited()


async def test_send_whale_image_outside_line_rejected():
    tg = ChannelContext(channel="telegram", chat_id="x", user_id="y", raw=object())
    with bind(tg):
        result = await _call(_send_whale_image, {"name": "剛吃飽"})

    assert result.get("is_error") is True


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
    assert parsed["members"] == [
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
    assert parsed["members"] == [{"mid": "u_alice", "display_name": "Alice"}]


async def test_list_members_talk_dm_returns_partner():
    event = _FakeTalkEvent(to_type=0, from_mid="u_alice", to_mid="u_self")
    event._client.base.talk.get_contact = AsyncMock(return_value={1: "u_alice", 20: "Alice"})
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})
    parsed = json.loads(result["content"][0]["text"])
    assert parsed["members"] == [{"mid": "u_alice", "display_name": "Alice"}]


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
    assert parsed["members"] == [
        {"mid": "p_a", "display_name": "PA"},
        {"mid": "p_b", "display_name": "PB"},
    ]


async def test_list_members_outside_line_rejected():
    tg = ChannelContext(channel="telegram", chat_id="x", user_id="y", raw=object())
    with bind(tg):
        result = await _call(_list_chat_members, {})
    assert result.get("is_error") is True


@pytest.mark.parametrize(
    "tool,args",
    [
        (_send_whale_image, {"name": "剛吃飽"}),
        (_list_chat_members, {}),
    ],
)
async def test_unbound_context_rejected(tool, args):
    result = await _call(tool, args)
    assert result.get("is_error") is True


async def test_list_members_talk_group_extra_shape():
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    event._client.base.talk.get_chat = AsyncMock(return_value={8: {1: {4: {"u_alice": 1, "u_bob": 2}}}})
    event._client.base.talk.get_contacts = AsyncMock(
        return_value=[{1: "u_alice", 20: "Alice"}, {1: "u_bob", 20: "Bob"}]
    )
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})

    parsed = json.loads(result["content"][0]["text"])
    assert parsed["members"] == [
        {"mid": "u_alice", "display_name": "Alice"},
        {"mid": "u_bob", "display_name": "Bob"},
    ]


async def test_list_members_talk_group_reads_contact_field_22():
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    event._client.base.talk.get_chat = AsyncMock(return_value={8: {1: {4: {"u_alice": 1}}}})
    event._client.base.talk.get_contacts = AsyncMock(return_value=[{1: "u_alice", 22: "Alice"}])
    with bind(_line(event)):
        result = await _call(_list_chat_members, {})

    parsed = json.loads(result["content"][0]["text"])
    assert parsed["members"] == [{"mid": "u_alice", "display_name": "Alice"}]
