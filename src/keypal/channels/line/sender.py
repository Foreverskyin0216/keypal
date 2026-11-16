"""LINE outbound sender for scheduled messages."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

LINE_MAX_TEXT_LENGTH = 5000
_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}


def _truncate(text: str) -> str:
    if len(text) <= LINE_MAX_TEXT_LENGTH:
        return text
    return text[: LINE_MAX_TEXT_LENGTH - 20] + "\n...(truncated)"


async def send_line_text(client, chat_id: str, text: str, metadata: dict[str, Any]) -> None:
    from keypal.channels.line.mentions import build_mention_metadata

    text = _truncate(text)
    text, content_metadata = await build_mention_metadata(client, chat_id, metadata, text)
    if metadata.get("is_square"):
        thread_mid = str(metadata.get("thread_mid") or "")
        if thread_mid:
            await client.base.square.send_thread_message(
                chat_mid=chat_id,
                thread_mid=thread_mid,
                text=text,
                content_metadata=content_metadata or None,
            )
        else:
            await client.base.square.send_message(
                square_chat_mid=chat_id,
                text=text,
                content_metadata=content_metadata or None,
            )
        return

    to = str(metadata.get("to_mid") or chat_id)
    await client.base.talk.send_message(
        to=to,
        text=text,
        content_metadata=content_metadata or None,
    )


class LineSender:
    """Delivers messages without an inbound LINE event."""

    async def send_text(self, chat_id: str, text: str, metadata: dict[str, Any]) -> None:
        from keypal.channels.line import get_client

        client = get_client()
        if client is None:
            raise RuntimeError("LINE client is not connected")
        await send_line_text(client, chat_id, text, metadata)

    async def send_file(self, chat_id: str, path: str, metadata: dict[str, Any]) -> None:
        from keypal.channels.line import get_client

        client = get_client()
        if client is None:
            raise RuntimeError("LINE client is not connected")
        if metadata.get("is_square"):
            raise RuntimeError("File sends in Square chats are not supported")

        file_path = Path(path)
        try:
            data = await asyncio.to_thread(file_path.read_bytes)
        except OSError:
            return
        if not data:
            return

        to = str(metadata.get("to_mid") or chat_id)
        if file_path.suffix.lower() in _IMAGE_SUFFIXES:
            await client.base.obs.upload_talk_image(
                to=to,
                data=data,
                filename=file_path.name,
                e2ee=False,
            )
        else:
            await client.base.obs.upload_talk_file(
                to=to,
                data=data,
                filename=file_path.name,
                e2ee=False,
            )
