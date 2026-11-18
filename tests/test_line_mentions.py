"""Tests for LINE mention metadata and sender integration."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from keypal.channels.line.mentions import (
    build_mention_metadata,
    invalidate_members_cache,
    invalidate_members_on_square_event,
    invalidate_members_on_talk_event,
    reset_cache_for_tests,
)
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
    client.base.square.get_square_chat_members.assert_awaited_once_with("m_chat", limit=100, continuation_token=None)


async def test_square_mention_paginates_member_list() -> None:
    client = _FakeClient()
    client.base.square.get_square_chat_members = AsyncMock(
        side_effect=[
            {1: [{1: "p_alice", 2: "s_square", 3: "Alice"}], 2: "page-2"},
            {1: [{1: "p_target", 2: "s_square", 3: "又白又菜"}], 2: ""},
        ]
    )

    _, meta = await build_mention_metadata(client, "m_chat", _square_meta(), "@又白又菜 hi")

    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [{"M": "p_target", "S": "0", "E": "5"}]
    assert client.base.square.get_square_chat_members.await_count == 2


async def test_square_mention_int_keyed_member_fields() -> None:
    client = _FakeClient()
    client.base.square.get_square_chat_members = AsyncMock(
        return_value={1: [{1: "p_alice", 2: "s_square", 3: "Alice"}]}
    )

    _, meta = await build_mention_metadata(client, "m_chat", _square_meta(), "@Alice hi")

    payload = json.loads(meta["MENTION"])
    assert payload["MENTIONEES"] == [{"M": "p_alice", "S": "0", "E": "6"}]


async def test_send_line_text_passes_mention_metadata() -> None:
    client = _FakeClient()

    await send_line_text(client, "c_group", "@Alice 該睡了", _talk_meta())

    call = client.base.talk.send_message.await_args
    assert call.kwargs["text"] == "@Alice 該睡了"
    metadata = call.kwargs["content_metadata"]
    assert "MENTION" in metadata
    assert json.loads(metadata["MENTION"])["MENTIONEES"][0]["M"] == "u_alice"


async def test_talk_membership_event_invalidates_member_cache() -> None:
    client = _FakeClient()
    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")
    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")
    assert client.base.talk.get_chat.await_count == 1

    invalidate_members_on_talk_event({3: 13})  # NOTIFIED_INVITE_INTO_GROUP

    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")
    assert client.base.talk.get_chat.await_count == 2


async def test_square_membership_event_invalidates_member_cache() -> None:
    client = _FakeClient()
    await build_mention_metadata(client, "m_chat", _square_meta(), "@Alice hi")
    await build_mention_metadata(client, "m_chat", _square_meta(), "@Alice hi")
    assert client.base.square.get_square_chat_members.await_count == 1

    invalidate_members_on_square_event({3: 3})  # NOTIFIED_INVITE_INTO_SQUARE_CHAT

    await build_mention_metadata(client, "m_chat", _square_meta(), "@Alice hi")
    assert client.base.square.get_square_chat_members.await_count == 2


async def test_non_membership_event_keeps_member_cache() -> None:
    client = _FakeClient()
    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")

    invalidate_members_on_talk_event({3: 26})  # RECEIVE_MESSAGE

    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")
    assert client.base.talk.get_chat.await_count == 1


async def test_manual_cache_invalidation() -> None:
    client = _FakeClient()
    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")

    invalidate_members_cache()

    await build_mention_metadata(client, "c_group", _talk_meta(), "@Alice hi")
    assert client.base.talk.get_chat.await_count == 2
