"""Tests for the react_to_message host tool."""

from __future__ import annotations

import pytest

from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import _react_to_message


class _FakeEvent:
    """Stub TalkMessage / SquareMessage with just enough surface for the tool."""

    def __init__(self):
        self.reactions: list[int] = []
        self.fail_with: Exception | None = None

    async def react(self, reaction_type: int) -> None:
        if self.fail_with is not None:
            raise self.fail_with
        self.reactions.append(reaction_type)


def _line_ctx(event: _FakeEvent) -> ChannelContext:
    return ChannelContext(
        channel="line",
        chat_id="c" + "a" * 32,
        user_id="u" + "1" * 32,
        reply_to_message_id="msg-1",
        raw=event,
    )


# Tools are plain async functions; call them directly.
def _call(args):
    return _react_to_message(args)


async def test_react_dispatches_to_event():
    event = _FakeEvent()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 3})
    assert result.get("is_error") is None
    assert event.reactions == [3]


async def test_unbound_context_returns_error():
    # No bind() — context is not set
    result = await _call({"reaction_type": 2})
    assert result.get("is_error") is True
    assert "while handling" in result["content"][0]["text"]


async def test_telegram_channel_refused():
    tg_ctx = ChannelContext(channel="telegram", chat_id="1", user_id="2", raw=object())
    with bind(tg_ctx):
        result = await _call({"reaction_type": 2})
    assert result.get("is_error") is True
    assert "LINE-only" in result["content"][0]["text"]


async def test_invalid_reaction_type_rejected():
    event = _FakeEvent()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 99})
    assert result.get("is_error") is True
    assert event.reactions == []


async def test_undo_reaction_type_rejected():
    event = _FakeEvent()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 1})
    assert result.get("is_error") is True
    assert event.reactions == []


async def test_missing_reaction_type_rejected():
    event = _FakeEvent()
    with bind(_line_ctx(event)):
        result = await _call({})
    assert result.get("is_error") is True
    assert event.reactions == []


async def test_event_without_react_method_handled():
    """Defensive: if some other event type ever lands here, fail cleanly."""

    class NoReact:
        pass

    ctx = ChannelContext(channel="line", chat_id="x", user_id="y", raw=NoReact())
    with bind(ctx):
        result = await _call({"reaction_type": 2})
    assert result.get("is_error") is True


async def test_event_react_exception_bubbled_as_error():
    event = _FakeEvent()
    event.fail_with = RuntimeError("network blew up")
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 3})
    assert result.get("is_error") is True
    assert "network blew up" in result["content"][0]["text"]


@pytest.mark.parametrize("reaction_type", [2, 3, 4, 5, 6, 7])
async def test_all_documented_reaction_types_accepted(reaction_type):
    event = _FakeEvent()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": reaction_type})
    assert result.get("is_error") is None
    assert event.reactions == [reaction_type]


# --- message_id targeting -------------------------------------------------


class _FakeTalkEventWithClient:
    """Talk event stub with a _client surface so we can route to talk.react."""

    def __init__(self):
        self.id = "11111"
        self.from_mid = "u" + "1" * 32
        self.to_mid = "u" + "2" * 32
        self.to_type = 0  # DM
        self.is_my_message = False
        self.reactions: list[int] = []  # for self.react()
        self._client = _FakeClient()
        self._client._owner = self  # for assertions

    async def react(self, reaction_type: int) -> None:
        # Self-react path; should NOT be hit when message_id targets another msg.
        self.reactions.append(reaction_type)


class _FakeSquareEventWithClient:
    def __init__(self):
        self.id = "sq-msg-1"
        self.from_mid = "u" + "1" * 32
        self.square_chat_mid = "m" + "9" * 32
        self.reactions: list[int] = []
        self._client = _FakeClient()

    async def react(self, reaction_type: int) -> None:
        self.reactions.append(reaction_type)


class _FakeClient:
    def __init__(self):
        self.base = _FakeBase()


class _FakeBase:
    def __init__(self):
        self.talk = _FakeTalkSvc()
        self.square = _FakeSquareSvc()


class _FakeTalkSvc:
    def __init__(self):
        self.calls: list[tuple[int, int]] = []

    async def react(self, *, message_id: int, reaction_type: int):
        self.calls.append((message_id, reaction_type))


class _FakeSquareSvc:
    def __init__(self):
        self.calls: list[tuple[str, str, int]] = []

    async def react_to_message(self, *, square_chat_mid, message_id, reaction_type, thread_mid=None):
        self.calls.append((square_chat_mid, message_id, reaction_type))


async def test_react_with_explicit_message_id_routes_to_talk_service():
    event = _FakeTalkEventWithClient()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 2, "message_id": "99999"})
    assert result.get("is_error") is None
    # Self-react path NOT used
    assert event.reactions == []
    # Talk service called with int message id
    assert event._client.base.talk.calls == [(99999, 2)]


async def test_react_with_message_id_matching_event_id_uses_self_react():
    event = _FakeTalkEventWithClient()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 3, "message_id": event.id})
    assert result.get("is_error") is None
    # Falls through to event.react() — same as omitting message_id
    assert event.reactions == [3]
    assert event._client.base.talk.calls == []


async def test_react_with_explicit_message_id_routes_to_square_service():
    event = _FakeSquareEventWithClient()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 4, "message_id": "sq-other-2"})
    assert result.get("is_error") is None
    assert event.reactions == []  # NOT the self-react path
    assert event._client.base.square.calls == [(event.square_chat_mid, "sq-other-2", 4)]


async def test_react_with_non_numeric_talk_message_id_rejected():
    event = _FakeTalkEventWithClient()
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 2, "message_id": "not-a-number"})
    assert result.get("is_error") is True
    assert event._client.base.talk.calls == []


async def test_multiple_react_calls_target_different_messages():
    """Pin the 'react to multiple messages' use case."""
    event = _FakeSquareEventWithClient()
    with bind(_line_ctx(event)):
        await _call({"reaction_type": 2, "message_id": "msg-A"})
        await _call({"reaction_type": 3, "message_id": "msg-B"})
        await _call({"reaction_type": 5, "message_id": "msg-C"})
    assert event._client.base.square.calls == [
        (event.square_chat_mid, "msg-A", 2),
        (event.square_chat_mid, "msg-B", 3),
        (event.square_chat_mid, "msg-C", 5),
    ]


async def test_deleted_target_is_nonfatal():
    event = _FakeSquareEventWithClient()

    async def fail(**kwargs):
        raise RuntimeError("410: すでに削除されたメッセージです。")

    event._client.base.square.react_to_message = fail  # type: ignore[method-assign]
    with bind(_line_ctx(event)):
        result = await _call({"reaction_type": 2, "message_id": "deleted-msg"})

    assert result.get("is_error") is None
    assert "deleted" in result["content"][0]["text"].lower()
