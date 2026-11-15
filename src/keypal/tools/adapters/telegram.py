"""Telegram channel adapter (PTB-backed)."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from telegram import Update

    from keypal.tools.context import ChannelContext


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class TelegramAdapter:
    """Outgoing actions for the Telegram channel.

    Uses Chat.send_* methods on the bound Update's effective_chat. Reply
    threading goes through reply_to_message_id (PTB's native field).
    """

    def __init__(self, ctx: ChannelContext) -> None:
        self._ctx = ctx
        update: Update = ctx.raw
        chat = update.effective_chat
        if chat is None:
            raise ValueError("TelegramAdapter requires an Update with effective_chat")
        self._chat = chat

    async def send_text(self, text: str, reply_to: int | str | None = None) -> str:
        msg = await self._chat.send_message(
            text=text,
            reply_to_message_id=int(reply_to) if reply_to is not None else None,
        )
        return str(msg.message_id)

    async def send_photo(self, image_path: str, caption: str = "") -> str:
        data = await asyncio.to_thread(_read_bytes, image_path)
        msg = await self._chat.send_photo(photo=data, caption=caption or None)
        return str(msg.message_id)

    async def send_document(self, file_path: str, caption: str = "") -> str:
        import os

        data = await asyncio.to_thread(_read_bytes, file_path)
        msg = await self._chat.send_document(
            document=data,
            filename=os.path.basename(file_path),
            caption=caption or None,
        )
        return str(msg.message_id)
