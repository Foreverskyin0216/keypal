"""Tests for the create_note tool."""

from __future__ import annotations

from unittest.mock import AsyncMock

from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import _create_note, _delete_note, _list_notes, _react_note, _read_note


class _FakeTimeline:
    def __init__(self):
        self.create_note_post = AsyncMock(return_value={"code": 0, "result": {"postId": "p1"}})
        self.list_note_posts = AsyncMock(return_value={"code": 0, "result": {"posts": []}})
        self.get_note_post = AsyncMock(return_value={"code": 0, "result": {"postId": "p1", "text": "hi"}})
        self.react_note_post = AsyncMock(return_value={"code": 0})
        self.delete_note_post = AsyncMock(return_value={"code": 0})


class _FakeTalkClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.timeline = _FakeTimeline()


class _FakeSquareClient:
    def __init__(self, square_mid: str = "s_square"):
        self.base = type("B", (), {})()
        self.base.square = AsyncMock()
        self.base.square.get_square_chat = AsyncMock(return_value={1: {2: square_mid}})
        self.base.timeline = _FakeTimeline()


class _FakeTalkEvent:
    def __init__(self, *, to_type=2, to_mid="c_group", from_mid="u_alice"):
        self.to_type = to_type
        self.to_mid = to_mid
        self.from_mid = from_mid
        self._client = _FakeTalkClient()


class _FakeSquareEvent:
    def __init__(self, *, square_chat_mid="m_chat"):
        self.square_chat_mid = square_chat_mid
        self.from_mid = "p_alice"
        self._client = _FakeSquareClient()


def _line(event) -> ChannelContext:
    return ChannelContext(
        channel="line",
        chat_id=getattr(event, "square_chat_mid", None) or event.to_mid,
        user_id=event.from_mid,
        raw=event,
    )


async def _call(args):
    return await _create_note(args)


async def test_create_note_group_uses_chat_mid() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _call({"text": "hello note"})

    assert result.get("is_error") is None
    event._client.base.timeline.create_note_post.assert_awaited_once_with("c_group", "hello note")


async def test_create_note_room_uses_room_mid() -> None:
    event = _FakeTalkEvent(to_type=1, to_mid="r_room")

    with bind(_line(event)):
        result = await _call({"text": "room note"})

    assert result.get("is_error") is None
    event._client.base.timeline.create_note_post.assert_awaited_once_with("r_room", "room note")


async def test_create_note_square_resolves_square_mid() -> None:
    event = _FakeSquareEvent(square_chat_mid="m_chat")

    with bind(_line(event)):
        result = await _call({"text": "square note"})

    assert result.get("is_error") is None
    event._client.base.square.get_square_chat.assert_awaited_once_with("m_chat")
    event._client.base.timeline.create_note_post.assert_awaited_once_with("s_square", "square note")


async def test_create_note_rejects_dm() -> None:
    event = _FakeTalkEvent(to_type=0, to_mid="u_self")

    with bind(_line(event)):
        result = await _call({"text": "dm note"})

    assert result.get("is_error") is True
    event._client.base.timeline.create_note_post.assert_not_awaited()


async def test_create_note_rejects_empty_text() -> None:
    event = _FakeTalkEvent()

    with bind(_line(event)):
        result = await _call({"text": "   "})

    assert result.get("is_error") is True
    event._client.base.timeline.create_note_post.assert_not_awaited()


async def test_create_note_outside_line_rejected() -> None:
    tg = ChannelContext(channel="telegram", chat_id="x", user_id="y", raw=object())

    with bind(tg):
        result = await _call({"text": "hello"})

    assert result.get("is_error") is True


async def test_list_notes_group() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _list_notes({})

    assert result.get("is_error") is None
    event._client.base.timeline.list_note_posts.assert_awaited_once_with("c_group")


async def test_read_note_group() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _read_note({"post_id": "p1"})

    assert result.get("is_error") is None
    event._client.base.timeline.get_note_post.assert_awaited_once_with("c_group", "p1")
    assert "post_id" in result["content"][0]["text"]


async def test_react_note_maps_reaction_type() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _react_note({"post_id": "p1", "reaction_type": 1})

    assert result.get("is_error") is None
    event._client.base.timeline.react_note_post.assert_awaited_once_with("c_group", "p1", "1001")


async def test_delete_note_group() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _delete_note({"post_id": "p1"})

    assert result.get("is_error") is None
    event._client.base.timeline.delete_note_post.assert_awaited_once_with("c_group", "p1")


async def test_note_operations_require_post_id() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        read_result = await _read_note({})
        react_result = await _react_note({"reaction_type": 1})
        delete_result = await _delete_note({})

    assert read_result.get("is_error") is True
    assert react_result.get("is_error") is True
    assert delete_result.get("is_error") is True


async def test_react_note_rejects_unknown_reaction() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")

    with bind(_line(event)):
        result = await _react_note({"post_id": "p1", "reaction_type": 6})

    assert result.get("is_error") is True
    event._client.base.timeline.react_note_post.assert_not_awaited()


async def test_note_operations_reject_dm() -> None:
    event = _FakeTalkEvent(to_type=0, to_mid="u_self")

    with bind(_line(event)):
        result = await _list_notes({})

    assert result.get("is_error") is True
    event._client.base.timeline.list_note_posts.assert_not_awaited()
