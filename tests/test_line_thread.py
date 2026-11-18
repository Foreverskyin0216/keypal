"""Tests for Square thread support: SquareMessage thread_mid extraction,
SquareMessage.reply auto-routing through send_thread_message when in a
thread, and the open_thread host tool.

These exercise pure-Python paths against fakes so we don't need real
LINE traffic.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

from keypal.tools.context import ChannelContext, bind
from keypal.tools.server import _open_thread
from linepy.client.square_message import SquareMessage

# --- SquareMessage.thread_mid extraction ----------------------------------


def _make_square_message(raw: dict) -> SquareMessage:
    """Build a SquareMessage with a stub client (only used by .react / .reply)."""
    return SquareMessage(raw, client=None)  # type: ignore[arg-type]


def test_thread_mid_int_keys():
    msg = _make_square_message(
        {
            1: {1: "u_from", 2: "m_chat", 4: "msg-1"},  # inner Message
            6: {1: "thread-XYZ", 2: False},  # threadInfo: int-keyed
        }
    )
    assert msg.thread_mid == "thread-XYZ"
    assert msg.is_thread_root is False


def test_thread_mid_string_keys():
    msg = _make_square_message(
        {
            "message": {1: "u_from", 2: "m_chat", 4: "msg-1"},
            "threadInfo": {"chatThreadMid": "thread-ABC", "threadRoot": True},
        }
    )
    assert msg.thread_mid == "thread-ABC"
    assert msg.is_thread_root is True


def test_thread_mid_absent_returns_empty():
    msg = _make_square_message({1: {1: "u_from", 2: "m_chat", 4: "msg-1"}})
    assert msg.thread_mid == ""
    assert msg.is_thread_root is False


def test_thread_info_field_not_dict_handled():
    """Defensive: if thrift parser produced something odd at field 6."""
    msg = _make_square_message({1: {1: "u_from"}, 6: "not-a-dict"})
    assert msg.thread_mid == ""
    assert msg.is_thread_root is False


def test_square_chat_mid_uses_override_when_set():
    """For thread messages, inner Message.to is the threadMid; the listener
    passes the real chatMid as override so callers see the right destination.
    """
    msg = SquareMessage(
        {1: {1: "u_from", 2: "t_thread_as_to", 4: "msg-1"}, 6: {1: "t_thread"}},
        client=None,  # type: ignore[arg-type]
        square_chat_mid_override="m_real_chat",
    )
    assert msg.square_chat_mid == "m_real_chat"
    # inner Message.to is unaffected (still the threadMid)
    msg2 = SquareMessage(
        {1: {1: "u_from", 2: "t_thread", 4: "msg-1"}, 6: {1: "t_thread"}},
        client=None,  # type: ignore[arg-type]
    )
    assert msg2.square_chat_mid == "t_thread"  # falls back to inner.to


# --- SquareMessage.reply auto-routing -------------------------------------


class _FakeSquareSvc:
    def __init__(self):
        self.send_message = AsyncMock(return_value={1: {1: {4: "root-msg"}}})
        self.send_thread_message = AsyncMock(return_value={"ok": True})
        self.get_thread_mid = AsyncMock(return_value={1: "thread-NEW"})


class _FakeClient:
    def __init__(self):
        self.base = type("B", (), {})()
        self.base.square = _FakeSquareSvc()


async def test_reply_in_thread_routes_through_send_thread_message():
    raw = {
        1: {1: "u_alice", 2: "m_chat", 4: "msg-7"},
        6: {1: "thread-T1"},
    }
    client = _FakeClient()
    msg = SquareMessage(raw, client=client)  # type: ignore[arg-type]

    await msg.reply(text="hello in thread")

    client.base.square.send_thread_message.assert_awaited_once()
    call = client.base.square.send_thread_message.await_args
    assert call.kwargs["chat_mid"] == "m_chat"
    assert call.kwargs["thread_mid"] == "thread-T1"
    assert call.kwargs["text"] == "hello in thread"
    assert call.kwargs["related_message_id"] == "msg-7"
    client.base.square.send_message.assert_not_awaited()


async def test_reply_outside_thread_uses_send_message():
    raw = {1: {1: "u_alice", 2: "m_chat", 4: "msg-7"}}  # no threadInfo
    client = _FakeClient()
    msg = SquareMessage(raw, client=client)  # type: ignore[arg-type]

    await msg.reply(text="hello main chat")

    client.base.square.send_message.assert_awaited_once()
    client.base.square.send_thread_message.assert_not_awaited()


# --- open_thread host tool -------------------------------------------------


class _FakeSquareEvent:
    """SquareMessage-shaped stub for the host tool."""

    def __init__(self, *, msg_id="msg-current", chat_mid="m_chat"):
        self.id = msg_id
        self.square_chat_mid = chat_mid
        self.from_mid = "p_alice"
        self._client = _FakeClient()


def _line_ctx(event) -> ChannelContext:
    return ChannelContext(channel="line", chat_id=event.square_chat_mid, user_id=event.from_mid, raw=event)


def _call(tool, args):
    return tool(args)


async def test_open_thread_sends_root_then_opens_thread():
    event = _FakeSquareEvent(chat_mid="m_chatX")
    with bind(_line_ctx(event)):
        result = await _call(_open_thread, {"text": "let's discuss"})

    assert result.get("is_error") is None
    sq = event._client.base.square
    sq.send_message.assert_awaited_once_with(square_chat_mid="m_chatX", text="let's discuss")
    sq.get_thread_mid.assert_awaited_once_with(chat_mid="m_chatX", message_id="root-msg")
    sq.send_thread_message.assert_awaited_once_with(
        chat_mid="m_chatX",
        thread_mid="thread-NEW",
        text="let's discuss",
    )
    assert "root-msg" in result["content"][0]["text"]
    assert "thread-NEW" in result["content"][0]["text"]
    assert "first thread message" in result["content"][0]["text"]


async def test_open_thread_posts_custom_thread_text():
    event = _FakeSquareEvent(chat_mid="m_chatX")
    with bind(_line_ctx(event)):
        result = await _call(
            _open_thread,
            {"text": "topic", "thread_text": "我先進來留個言"},
        )

    assert result.get("is_error") is None
    event._client.base.square.send_thread_message.assert_awaited_once_with(
        chat_mid="m_chatX",
        thread_mid="thread-NEW",
        text="我先進來留個言",
    )


async def test_open_thread_string_keyed_thread_response():
    event = _FakeSquareEvent()
    event._client.base.square.get_thread_mid = AsyncMock(return_value={"threadMid": "thread-STR"})
    with bind(_line_ctx(event)):
        result = await _call(_open_thread, {"text": "x"})
    assert result.get("is_error") is None
    assert "thread-STR" in result["content"][0]["text"]


async def test_open_thread_rejects_empty_text():
    event = _FakeSquareEvent()
    with bind(_line_ctx(event)):
        result = await _call(_open_thread, {"text": "   "})
    assert result.get("is_error") is True
    event._client.base.square.send_message.assert_not_awaited()


async def test_open_thread_rejected_outside_square():
    """Talk channel passes ctx but event has no square_chat_mid → tool refuses."""
    talk_event = type(
        "E",
        (),
        {
            "id": "msg-1",
            "to_mid": "c_group",
            "to_type": 2,
            "from_mid": "u_alice",
            "is_my_message": False,
            "_client": _FakeClient(),
        },
    )()
    with bind(ChannelContext(channel="line", chat_id="c_group", user_id="u_alice", raw=talk_event)):
        result = await _call(_open_thread, {"text": "x"})
    assert result.get("is_error") is True
    assert "Square-only" in result["content"][0]["text"]


async def test_open_thread_handles_missing_root_id():
    event = _FakeSquareEvent()
    event._client.base.square.send_message = AsyncMock(return_value={})
    with bind(_line_ctx(event)):
        result = await _call(_open_thread, {"text": "x"})
    assert result.get("is_error") is True
    event._client.base.square.get_thread_mid.assert_not_awaited()


async def test_open_thread_handles_empty_thread_mid_response():
    event = _FakeSquareEvent()
    event._client.base.square.get_thread_mid = AsyncMock(return_value={})
    with bind(_line_ctx(event)):
        result = await _call(_open_thread, {"text": "x"})
    assert result.get("is_error") is True
    event._client.base.square.send_thread_message.assert_not_awaited()


async def test_open_thread_unbound_context_rejected():
    result = await _call(_open_thread, {"text": "x"})
    assert result.get("is_error") is True


# --- thrift-payload regression for send_thread_message --------------------


async def test_send_thread_message_omits_totype():
    """Inner Message must NOT include toType=SQUARE_THREAD (field 3).

    linejs's struct writer SETS toType, but in practice the LINE server
    rejects our request with 400 generic 'エラーが発生しました' when toType is
    on the inner Message. Routing is handled by the outer threadMid; the
    server appears to derive toType server-side. Pin the omission so we
    don't drift back.
    """
    from linepy.services.square import SquareService

    captured: dict = {}

    class _CaptureClient:
        class _Cfg:
            timeout = 30000

        def __init__(self):
            self.config = self._Cfg()

        async def get_reqseq(self, _kind):
            return 1

        class _Req:
            async def request(self, payload, *_a, **_kw):
                captured["payload"] = payload
                return {}

        request = _Req()

    svc = SquareService(_CaptureClient())  # type: ignore[arg-type]
    await svc.send_thread_message(
        chat_mid="m_chat",
        thread_mid="t_thread",
        text="hi",
    )

    # payload[0] = outer wrapper [12, 1, request_struct]
    request_struct = captured["payload"][0][2]
    # request_struct contains [reqSeq, chatMid, threadMid, threadMessage]
    # find threadMessage field 4, then its inner Message at field 1
    thread_message_field = next(item for item in request_struct if item[1] == 4)
    assert thread_message_field[0] == 12  # struct
    inner_square_message = thread_message_field[2]
    inner_message_field = next(item for item in inner_square_message if item[1] == 1)
    inner_message = inner_message_field[2]

    # toType (field 3) MUST be absent — its presence triggered the 400.
    totype_field = next((item for item in inner_message if item[1] == 3), None)
    assert totype_field is None, f"inner Message must not include toType field 3, got {totype_field!r}"
