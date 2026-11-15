"""Telegram outbound sender for scheduled messages."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

TELEGRAM_MAX_MESSAGE_LENGTH = 4096
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


def _truncate(text: str) -> str:
    if len(text) <= TELEGRAM_MAX_MESSAGE_LENGTH:
        return text
    return text[: TELEGRAM_MAX_MESSAGE_LENGTH - 20] + "\n\n...(truncated)"


class TelegramSender:
    """Delivers messages without an inbound Update."""

    def __init__(self, bot) -> None:
        self._bot = bot

    async def send_text(self, chat_id: str, text: str, metadata: dict) -> None:
        await self._bot.send_message(chat_id=int(chat_id), text=_truncate(text))

    async def send_file(self, chat_id: str, path: str, metadata: dict) -> None:
        file_path = Path(path)
        try:
            data = await asyncio.to_thread(file_path.read_bytes)
        except OSError:
            return
        if not data:
            return

        buffer = io.BytesIO(data)
        buffer.name = file_path.name
        if file_path.suffix.lower() in _IMAGE_SUFFIXES:
            await self._bot.send_photo(chat_id=int(chat_id), photo=buffer)
        else:
            await self._bot.send_document(chat_id=int(chat_id), document=buffer)
