"""Tests for LINE mention metadata and sender integration."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from keypal.channels.line.mentions import build_mention_metadata, reset_cache_for_tests
from keypal.channels.line.sender import send_line_text


class _FakeTalk:
    def __init__(self) -> None:
        self.get_chat = AsyncMock(
            return_value={
                7: [
                    {1: "u_alice", 20: "Alice"},
                    {1: "u_bob", 20: "Bob"},
                    {1: "u_ming", 20: "小明"},
                ]
            }
        )
        self.get_contact = AsyncMock(return_value={20: "Alice"})
        self.send_message = AsyncMock(return_value={})

    @property
    def sent(self) -> list[dict]:
        return [call.kwargs for call in self.send_message.await_args_list]


class _FakeSquare:
    def __init__(self) -> None:
        self.get_square_chat_members = AsyncMock(
            return_value={
                "squareMembers": [
                    {"squareMemberMid": "p_alice", "displayName": "Alice"},
                ]
            }
        )
        self.send_message = AsyncMock(return_value={})
        self.send_thread_message = AsyncMock(return_value={})


class _FakeClient:
    def __init__(self) -> None:
        self.base = type("B", (), {})()
        self.base.talk = _FakeTalk()
        self.base.square = _FakeSquare()


def _talk_meta() -> dict:
    return {"is_square": False, "to_type": 2, "to_mid": "c_group", "session_mid": "c_group"}


def _square_meta() -> dict:
    return {"is_square": True, "to_type": 0, "to_mid": "m_chat", "session_mid": "m_chat"}


@pytest.fixture(autouse=True)
def _clear_mention_cache():
    reset_cache_for_tests()
    yield
    reset_cache_for_tests()


async def test_no_at_sign_skips_member_lookup() -> None:
    client = _FakeClient()

    text, meta = await build_mention_metadata(client, "c_group", _talk_meta(), "hello")

    assert text == "hello"
    assert meta == {}
    client.base.talk.get_chat.assert_not_awaited()


async def test_builds_talk_mention_offsets() -> None:
    client = _FakeClient()

    text, meta = await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice 該睡了")

    assert text == "@Alice 該睡了"
    assert "MENTION" in meta
    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [{"M": "u_alice", "S": "0", "E": "6"}]


async def test_builds_multiple_mentions() -> None:
    client = _FakeClient()

    _, meta = await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice @Bob 晚安")

    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [
        {"M": "u_alice", "S": "0", "E": "6"},
        {"M": "u_bob", "S": "7", "E": "11"},
    ]


async def test_cjk_mention_uses_utf16_offsets() -> None:
    client = _FakeClient()

    _, meta = await build_mention_metadata(client, "c_group", _talk_meta(), "@小明 該睡了")

    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [{"M": "u_ming", "S": "0", "E": "3"}]


async def test_unknown_name_is_not_mentioned() -> None:
    client = _FakeClient()

    _, meta = await build_mention_metadata(client, "c_group", _talk_meta(), "@Nobody hi")

    assert meta == {}


async def test_square_mention_uses_square_member_mid() -> None:
    client = _FakeClient()

    _, meta = await build_mention_metadata(client, "m_chat", _square_meta(), "@Alice hi")

    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [{"M": "p_alice", "S": "0", "E": "6"}]
    client.base.square.get_square_chat_members.assert_awaited_once_with("m_chat")


async def test_send_line_text_passes_mention_metadata() -> None:
    client = _FakeClient()

    await send_line_text(client, "c_group", "@Alice 該睡了", _talk_meta())

    call = client.base.talk.send_message.await_args
    assert call.kwargs["text"] == "@Alice 該睡了"
    metadata = call.kwargs["content_metadata"]
    assert "MENTION" in metadata
    assert json.loads(metadata["MENTION"])["MENTIONEES"][0]["M"] == "u_alice"
