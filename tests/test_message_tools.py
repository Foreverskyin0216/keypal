"""Tests for immediate multi-message replies."""

from __future__ import annotations

import asyncio

import pytest

from keypal.tools import message_tools
from keypal.tools.context import ChannelContext
from keypal.tools.message_tools import no_reply, send_file, send_message
from keypal.tools.server import set_active_ctx


class FakeBot:
    def __init__(self) -> None:
        self.messages: list[tuple[int, str]] = []
        self.documents: list[tuple[int, str, bytes]] = []
        self.photos: list[tuple[int, str, bytes]] = []

    async def send_message(self, chat_id: int, text: str) -> None:
        self.messages.append((chat_id, text))

    async def send_document(self, chat_id: int, document) -> None:
        self.documents.append((chat_id, document.name, document.getvalue()))

    async def send_photo(self, chat_id: int, photo) -> None:
        self.photos.append((chat_id, photo.name, photo.getvalue()))


class FakeTalk:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    async def send_message(self, to: str, text: str | None = None, **_kwargs) -> None:
        self.messages.append((to, text or ""))


class FakeLineClient:
    def __init__(self) -> None:
        self.base = type("Base", (), {})()
        self.base.talk = FakeTalk()


class FakeLineGroup:
    to_type = 2
    to_mid = "c_group"
    from_mid = "u_sender"


@pytest.fixture(autouse=True)
def _clear_ctx():
    set_active_ctx(None)
    yield
    set_active_ctx(None)


async def test_send_message_telegram(monkeypatch) -> None:
    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)
    ctx = ChannelContext(channel="telegram", chat_id="123", user_id="456")
    set_active_ctx(ctx)

    result = await send_message({"text": "hello"})

    assert result.get("is_error") is not True
    assert bot.messages == [(123, "hello")]
    assert ctx.sent_messages == 1


async def test_send_message_line(monkeypatch) -> None:
    client = FakeLineClient()
    monkeypatch.setattr("keypal.channels.line.get_client", lambda: client)
    ctx = ChannelContext(
        channel="line",
        chat_id="c_group",
        user_id="u_sender",
        raw=FakeLineGroup(),
    )
    set_active_ctx(ctx)

    result = await send_message({"text": "hi"})

    assert result.get("is_error") is not True
    assert client.base.talk.messages == [("c_group", "hi")]
    assert ctx.sent_messages == 1


async def test_send_message_deduplicates_same_text(monkeypatch) -> None:
    client = FakeLineClient()
    monkeypatch.setattr("keypal.channels.line.get_client", lambda: client)
    ctx = ChannelContext(
        channel="line",
        chat_id="c_group",
        user_id="u_sender",
        raw=FakeLineGroup(),
    )
    set_active_ctx(ctx)

    await send_message({"text": "same"})
    result = await send_message({"text": "same"})

    assert result.get("is_error") is not True
    assert client.base.talk.messages == [("c_group", "same")]
    assert ctx.sent_messages == 1


async def test_send_message_requires_context() -> None:
    result = await send_message({"text": "hi"})
    assert result["is_error"] is True


async def test_no_reply_sets_flag() -> None:
    ctx = ChannelContext(channel="telegram", chat_id="1", user_id="2")
    set_active_ctx(ctx)

    result = await no_reply({})

    assert result.get("is_error") is not True
    assert ctx.no_reply is True


async def test_no_reply_requires_context() -> None:
    result = await no_reply({})
    assert result["is_error"] is True


async def test_send_message_respects_no_reply() -> None:
    ctx = ChannelContext(channel="telegram", chat_id="1", user_id="2")
    ctx.no_reply = True
    set_active_ctx(ctx)

    result = await send_message({"text": "should not send"})

    assert result.get("is_error") is not True
    assert ctx.sent_messages == 0
    assert ctx.sent_texts == []


async def test_send_message_rejects_empty() -> None:
    set_active_ctx(ChannelContext(channel="telegram", chat_id="1", user_id="2"))
    result = await send_message({"text": "   "})
    assert result["is_error"] is True


async def test_send_message_rejects_long() -> None:
    set_active_ctx(ChannelContext(channel="telegram", chat_id="1", user_id="2"))
    result = await send_message({"text": "x" * 4001})
    assert result["is_error"] is True


async def test_multiple_sends_increment(monkeypatch) -> None:
    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)
    ctx = ChannelContext(channel="telegram", chat_id="123", user_id="456")
    set_active_ctx(ctx)

    await send_message({"text": "one"})
    await send_message({"text": "two"})

    assert ctx.sent_messages == 2
    assert [text for _chat_id, text in bot.messages] == ["one", "two"]


async def test_telegram_handler_suppresses_final_text(monkeypatch) -> None:
    from keypal.channels.telegram.handlers import messages as tg_messages

    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)

    class FakeService:
        async def reply(self, user_id, message, **_kwargs):
            await send_message({"text": "first"})
            return "second"

    monkeypatch.setattr(tg_messages, "chat_service", FakeService())

    result = await tg_messages._chat_handler(1, "hi", chat_id=123)

    assert result == ""
    assert bot.messages == [(123, "first")]


async def test_telegram_handler_suppresses_on_no_reply(monkeypatch) -> None:
    from keypal.channels.telegram.handlers import messages as tg_messages

    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)

    class FakeService:
        async def reply(self, user_id, message, **_kwargs):
            await no_reply({})
            return "should not be sent"

    monkeypatch.setattr(tg_messages, "chat_service", FakeService())

    result = await tg_messages._chat_handler(1, "hi", chat_id=123)

    assert result == ""
    assert bot.messages == []


async def test_telegram_handler_is_silent_on_empty_response(monkeypatch) -> None:
    from keypal.channels.telegram.handlers import messages as tg_messages

    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)

    class FakeService:
        async def reply(self, user_id, message, **_kwargs):
            return ""

    monkeypatch.setattr(tg_messages, "chat_service", FakeService())

    result = await tg_messages._chat_handler(1, "hi", chat_id=123)

    assert result == ""
    assert bot.messages == []


async def test_line_handler_suppresses_final_text(monkeypatch) -> None:
    from keypal.channels.line.handlers import common as line_common

    client = FakeLineClient()
    monkeypatch.setattr("keypal.channels.line.get_client", lambda: client)

    class FakeService:
        async def reply(self, user_id, message, attachments=None):
            await send_message({"text": "first"})
            return "second"

    monkeypatch.setattr(
        line_common,
        "pick_chat_service",
        lambda chat_id, attachments, kind=None: FakeService(),
    )
    ctx = ChannelContext(
        channel="line",
        chat_id="c_group",
        user_id="u_sender",
        raw=FakeLineGroup(),
    )

    result = await line_common.run_agent_turn(1, "hi", channel_ctx=ctx)

    assert result == ""
    assert client.base.talk.messages == [("c_group", "first")]


async def test_line_handler_suppresses_on_no_reply(monkeypatch) -> None:
    from keypal.channels.line.handlers import common as line_common

    client = FakeLineClient()
    monkeypatch.setattr("keypal.channels.line.get_client", lambda: client)

    class FakeService:
        async def reply(self, user_id, message, attachments=None):
            await no_reply({})
            return "should not be sent"

    monkeypatch.setattr(
        line_common,
        "pick_chat_service",
        lambda chat_id, attachments, kind=None: FakeService(),
    )
    ctx = ChannelContext(
        channel="line",
        chat_id="c_group",
        user_id="u_sender",
        raw=FakeLineGroup(),
    )

    result = await line_common.run_agent_turn(1, "hi", channel_ctx=ctx)

    assert result == ""
    assert client.base.talk.messages == []


async def test_send_file_telegram(monkeypatch, tmp_path) -> None:
    file = tmp_path / "note.txt"
    await asyncio.to_thread(file.write_text, "hello")
    monkeypatch.setattr(message_tools, "_ALLOWED_FILE_ROOTS", (tmp_path,))
    bot = FakeBot()
    monkeypatch.setattr("keypal.channels.telegram.get_bot", lambda: bot)
    ctx = ChannelContext(channel="telegram", chat_id="123", user_id="456")
    set_active_ctx(ctx)

    result = await send_file({"path": str(file)})

    assert result.get("is_error") is not True
    assert bot.documents == [(123, "note.txt", b"hello")]
    assert ctx.sent_messages == 0


async def test_send_file_rejects_outside_roots(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(message_tools, "_ALLOWED_FILE_ROOTS", (tmp_path,))
    ctx = ChannelContext(channel="telegram", chat_id="123", user_id="456")
    set_active_ctx(ctx)

    result = await send_file({"path": "/etc/passwd"})

    assert result["is_error"] is True


async def test_send_file_rejects_line() -> None:
    ctx = ChannelContext(
        channel="line",
        chat_id="c_group",
        user_id="u_sender",
        raw=FakeLineGroup(),
    )
    set_active_ctx(ctx)

    result = await send_file({"path": "/tmp/note.txt"})

    assert result["is_error"] is True


async def test_send_file_rejects_missing(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(message_tools, "_ALLOWED_FILE_ROOTS", (tmp_path,))
    ctx = ChannelContext(channel="telegram", chat_id="123", user_id="456")
    set_active_ctx(ctx)

    result = await send_file({"path": str(tmp_path / "missing.txt")})

    assert result["is_error"] is True
