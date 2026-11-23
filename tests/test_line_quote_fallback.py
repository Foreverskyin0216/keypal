"""Quote resolution: cache first, LINE recent-message API on miss."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

from keypal.channels.line import inbound_cache
from keypal.channels.line.handlers import common
from linepy.client.client import Client
from linepy.services.talk import TalkService


class _FakeQuotedMessage:
    sender_display_name = "Alice"
    from_mid = "u_alice"
    content_type = 0
    text = "the original message"
    id = "msg-1"


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, bool]] = []

    async def fetch_message(self, chat_id: str, message_id: str, *, is_square: bool = False):
        self.calls.append((chat_id, message_id, is_square))
        return _FakeQuotedMessage()


class _FakeRequest:
    def __init__(self) -> None:
        self.calls: list[tuple[tuple, dict]] = []

    async def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return []


class _FakeTalkClient:
    def __init__(self) -> None:
        self.request = _FakeRequest()


class _FakeTalkAPI:
    async def get_recent_messages(self, chat_id: str, limit: int = 100):
        return [{1: "u_alice", 4: "msg-1", 10: "hello from API", 15: 0}]


class _FakeSquareAPI:
    async def fetch_square_chat_events(
        self,
        chat_id: str,
        limit: int = 100,
        direction: int = 1,
        sync_token: str | None = None,
        **kwargs,
    ):
        inner = {1: "u_alice", 2: chat_id, 4: "msg-1", 10: "hello from square", 15: 0}
        raw = {1: inner}
        event = {3: 0, 4: {1: {2: raw, 3: "Alice"}}}
        return {2: [event]}


def _bare_client(talk=None, square=None) -> Client:
    client = Client.__new__(Client)
    client.base = SimpleNamespace(talk=talk, square=square)
    return client


async def test_resolve_quote_fetches_on_cache_miss(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    client = _FakeClient()
    monkeypatch.setattr(common, "get_client", lambda: client)

    prefix, attachments = await common.resolve_quote("msg-1", "c_chat")

    assert prefix == "[Replied-to message from Alice]: the original message\n\n"
    assert attachments == []
    assert client.calls == [("c_chat", "msg-1", False)]


async def test_resolve_quote_prefers_cache(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    inbound_cache.record_inbound(
        "c_chat",
        inbound_cache.InboundRecord(
            message_id="msg-1",
            sender_mid="u_alice",
            content_type=0,
            text="cached message",
            content_metadata={},
            is_square=False,
            received_at=float("inf"),
            sender_display_name="Alice",
        ),
    )
    client = _FakeClient()
    monkeypatch.setattr(common, "get_client", lambda: client)

    prefix, _attachments = await common.resolve_quote("msg-1", "c_chat")

    assert prefix == "[Replied-to message from Alice]: cached message\n\n"
    assert client.calls == []


async def test_talk_get_recent_messages_uses_message_box_id() -> None:
    client = _FakeTalkClient()
    service = TalkService(client)  # type: ignore[arg-type]

    await service.get_recent_messages("c_chat", limit=100)

    payload, kwargs = client.request.calls[0]
    assert payload[0] == [[11, 2, "c_chat"], [8, 3, 100]]
    assert payload[1] == "getRecentMessagesV2"
    assert kwargs == {}


async def test_fetch_message_parses_talk_recent_response() -> None:
    client = _bare_client(talk=_FakeTalkAPI())

    message = await client.fetch_message("c_chat", "msg-1")

    assert message is not None
    assert message.id == "msg-1"
    assert message.text == "hello from API"
    assert message.from_mid == "u_alice"


async def test_fetch_message_parses_square_event_response() -> None:
    client = _bare_client(square=_FakeSquareAPI())

    message = await client.fetch_message("s_chat", "msg-1", is_square=True)

    assert message is not None
    assert message.id == "msg-1"
    assert message.text == "hello from square"
    assert message.sender_display_name == "Alice"


class _IntSenderMessage(_FakeQuotedMessage):
    sender_display_name = 123
    from_mid = "u_alice"


class _IntSenderClient:
    async def fetch_message(self, chat_id: str, message_id: str, *, is_square: bool = False):
        return _IntSenderMessage()


class _FakeBotMessage(_FakeQuotedMessage):
    sender_display_name = ""
    from_mid = "p_bot_member"
    text = "bot reply"
    is_my_message = True


class _FakeBotClient:
    async def fetch_message(self, chat_id: str, message_id: str, *, is_square: bool = False):
        return _FakeBotMessage()


async def test_resolve_quote_labels_quoted_bot_message(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    monkeypatch.setattr(common, "get_client", lambda: _FakeBotClient())

    prefix, attachments = await common.resolve_quote("msg-1", "c_chat")

    assert prefix == f"[Replied-to message from {common.settings.line_bot_name}]: bot reply\n\n"
    assert attachments == []


class _FakeSquareBotMessage(_FakeBotMessage):
    async def is_my_message(self) -> bool:
        return True


class _FakeSquareBotClient:
    async def fetch_message(self, chat_id: str, message_id: str, *, is_square: bool = False):
        return _FakeSquareBotMessage()


async def test_resolve_quote_labels_quoted_square_bot_message(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    monkeypatch.setattr(common, "get_client", lambda: _FakeSquareBotClient())

    prefix, attachments = await common.resolve_quote("msg-1", "s_chat", is_square=True)

    assert prefix == f"[Replied-to message from {common.settings.line_bot_name}]: bot reply\n\n"
    assert attachments == []


async def test_resolve_quote_handles_non_string_sender(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    monkeypatch.setattr(common, "get_client", lambda: _IntSenderClient())

    prefix, attachments = await common.resolve_quote("msg-1", "c_chat")

    assert prefix == "[Replied-to message from 123]: the original message\n\n"
    assert attachments == []


class _FakeImageMessage:
    sender_display_name = "Alice"
    from_mid = "u_alice"
    content_type = 1
    text = ""
    id = "img-1"

    async def get_data(self, preview: bool = False):
        return b"\x89PNG\r\n\x1a\nimage", {"filename": "image.png"}


class _FakeImageClient:
    def __init__(self) -> None:
        self.calls = []

    async def fetch_message(self, chat_id: str, message_id: str, *, is_square: bool = False):
        self.calls.append((chat_id, message_id, is_square))
        return _FakeImageMessage()


async def test_resolve_quote_uses_e2ee_image_download(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    inbound_cache.record_inbound(
        "c_chat",
        inbound_cache.InboundRecord(
            message_id="img-1",
            sender_mid="u_alice",
            content_type=1,
            text="",
            content_metadata={},
            is_square=False,
            received_at=float("inf"),
            sender_display_name="Alice",
        ),
    )
    client = _FakeImageClient()
    monkeypatch.setattr(common, "get_client", lambda: client)

    prefix, attachments = await common.resolve_quote("img-1", "c_chat")

    assert prefix == "[Replied-to image from Alice]\n\n"
    assert attachments == [(b"\x89PNG\r\n\x1a\nimage", "image/jpeg")]
    assert client.calls == [("c_chat", "img-1", False)]


class _PagedSquareAPI:
    def __init__(self):
        self.calls = []

    async def fetch_square_chat_events(self, chat_id, limit=100, direction=1, sync_token=None, **kwargs):
        self.calls.append((direction, sync_token))
        inner = {1: "u_alice", 2: chat_id, 4: "msg-1" if direction == 2 else "msg-2", 10: "hello", 15: 0}
        event = {3: 0, 4: {1: {2: {1: inner}, 3: "Alice"}}}
        return {2: [event], 3: "next-token"}


async def test_fetch_message_pages_back_for_square_quotes() -> None:
    client = _bare_client(square=_PagedSquareAPI())
    message = await client.fetch_message("s_chat", "msg-1", is_square=True)
    assert message is not None
    assert message.id == "msg-1"
    assert client.base.square.calls[0][0] == 1
    assert client.base.square.calls[1][0] == 2


class _FakeCachedBotClient:
    def __init__(self) -> None:
        self.base = SimpleNamespace(profile=SimpleNamespace(mid="u_bot"))


async def test_resolve_quote_labels_cached_bot_message(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    inbound_cache.record_inbound(
        "c_chat",
        inbound_cache.InboundRecord(
            message_id="bot-1",
            sender_mid="u_bot",
            content_type=0,
            text="bot reply",
            content_metadata={},
            is_square=False,
            received_at=float("inf"),
        ),
    )
    monkeypatch.setattr(common, "get_client", lambda: _FakeCachedBotClient())

    prefix, attachments = await common.resolve_quote("bot-1", "c_chat")

    assert prefix == f"[Replied-to message from {common.settings.line_bot_name}]: bot reply\n\n"
    assert attachments == []


async def test_resolve_quote_attaches_sticker_image(monkeypatch) -> None:
    inbound_cache._CACHE.clear()
    inbound_cache.record_inbound(
        "c_chat",
        inbound_cache.InboundRecord(
            message_id="stk-1",
            sender_mid="u_alice",
            content_type=7,
            text="",
            content_metadata={"STKID": "11721233", "STKPKGID": "1289247"},
            is_square=False,
            received_at=float("inf"),
            sender_display_name="Alice",
        ),
    )
    monkeypatch.setattr(common, "download_sticker", AsyncMock(return_value=b"\x89PNGsticker"))

    prefix, attachments = await common.resolve_quote("stk-1", "c_chat")

    assert prefix == "[Replied-to sticker from Alice]\n\n"
    assert attachments == [(b"\x89PNGsticker", "image/png")]
