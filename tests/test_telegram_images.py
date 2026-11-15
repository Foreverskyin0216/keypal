"""Tests for Telegram image attachment handling."""

from __future__ import annotations

import asyncio
from pathlib import Path

from keypal.channels.telegram.handlers import messages as tg_messages


async def test_image_attachment_reads_supported(tmp_path) -> None:
    path = tmp_path / "x.png"
    await asyncio.to_thread(path.write_bytes, b"png-bytes")

    result = await tg_messages._image_attachment(path, "image/png")

    assert result == (b"png-bytes", "image/png")


async def test_image_attachment_rejects_unsupported_mime(tmp_path) -> None:
    path = tmp_path / "x.pdf"
    await asyncio.to_thread(path.write_bytes, b"pdf")

    assert await tg_messages._image_attachment(path, "application/pdf") is None


async def test_image_attachment_rejects_missing(tmp_path) -> None:
    assert await tg_messages._image_attachment(tmp_path / "missing.png", "image/png") is None


async def test_image_attachment_rejects_large(tmp_path, monkeypatch) -> None:
    path = tmp_path / "x.png"
    await asyncio.to_thread(path.write_bytes, b"12345")
    monkeypatch.setattr(tg_messages, "MAX_IMAGE_BYTES", 4)

    assert await tg_messages._image_attachment(path, "image/png") is None


async def test_chat_handler_forwards_attachments(monkeypatch) -> None:
    captured = {}

    class FakeService:
        async def reply(self, user_id, message, **kwargs):
            captured.update(kwargs)
            return "ok"

    monkeypatch.setattr(tg_messages, "chat_service", FakeService())

    result = await tg_messages._chat_handler(
        1,
        "hi",
        chat_id=123,
        attachments=[(b"x", "image/png")],
    )

    assert result == "ok"
    assert captured["attachments"] == [(b"x", "image/png")]


class FakePhoto:
    file_id = "photo-id"
    file_unique_id = "unique-id"


class FakeDocument:
    file_id = "doc-id"
    file_unique_id = "unique-doc-id"
    file_name = "x.png"
    mime_type = "image/png"
    file_size = 9


class FakeFile:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def download_to_drive(self, path: str) -> None:
        await asyncio.to_thread(Path(path).write_bytes, self._data)


class FakeBot:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.actions = []

    async def get_file(self, file_id):
        return FakeFile(self._data)

    async def send_chat_action(self, chat_id, action):
        self.actions.append((chat_id, action))


class FakeMessage:
    def __init__(self, *, photo=None, document=None) -> None:
        self.photo = photo
        self.document = document
        self.caption = ""
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class FakeUser:
    id = 1


class FakeChat:
    id = 123


class FakeUpdate:
    def __init__(self, message) -> None:
        self.message = message
        self.effective_user = FakeUser()
        self.effective_chat = FakeChat()


class FakeContext:
    def __init__(self, bot) -> None:
        self.bot = bot


class FakeQueue:
    def __init__(self) -> None:
        self.message = ""
        self.kwargs = {}

    async def enqueue(self, user_id, message, **kwargs):
        self.message = message
        self.kwargs = kwargs
        return "ok"


async def test_handle_photo_attaches_image(monkeypatch, tmp_path) -> None:
    queue = FakeQueue()
    monkeypatch.setattr(tg_messages, "message_queue", queue)
    monkeypatch.setattr(tg_messages, "UPLOADS_DIR", tmp_path)

    bot = FakeBot(b"jpeg-bytes")
    update = FakeUpdate(FakeMessage(photo=[FakePhoto()]))

    await tg_messages.handle_photo(update, FakeContext(bot))

    assert queue.kwargs["attachments"] == [(b"jpeg-bytes", "image/jpeg")]
    assert "attached" in queue.message
    assert "?q=" in queue.message
    assert update.message.replies == ["ok"]


async def test_handle_document_attaches_image(monkeypatch, tmp_path) -> None:
    queue = FakeQueue()
    monkeypatch.setattr(tg_messages, "message_queue", queue)
    monkeypatch.setattr(tg_messages, "UPLOADS_DIR", tmp_path)

    bot = FakeBot(b"png-bytes")
    update = FakeUpdate(FakeMessage(document=FakeDocument()))

    await tg_messages.handle_document(update, FakeContext(bot))

    assert queue.kwargs["attachments"] == [(b"png-bytes", "image/png")]
    assert "attached" in queue.message
    assert "?q=" in queue.message
    assert update.message.replies == ["ok"]
