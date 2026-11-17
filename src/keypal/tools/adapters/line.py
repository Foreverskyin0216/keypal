"""LINE channel adapter (linepy-backed).

Reply destination follows linepy's `TalkMessage.reply()` rule: for groups/rooms
the reply target is the chat itself; for DMs it's the original sender. We
duplicate the routing here for media uploads (which don't go through reply()).
"""

from __future__ import annotations

import asyncio
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from keypal.tools.context import ChannelContext
    from linepy.client.talk_message import TalkMessage


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _resolve_to(event: TalkMessage) -> str:
    """Mirror TalkMessage.reply()'s destination resolution for non-text uploads."""
    to_type = event.to_type
    if to_type in (1, 2):  # ROOM / GROUP
        return event.to_mid
    # DM (USER): reply to sender if it wasn't our own message
    return event.to_mid if event.is_my_message else event.from_mid


class LineAdapter:
    """Outgoing actions for the LINE channel."""

    def __init__(self, ctx: ChannelContext) -> None:
        self._ctx = ctx
        event: TalkMessage = ctx.raw
        if event is None:
            raise ValueError("LineAdapter requires ctx.raw to be a TalkMessage")
        self._event = event
        # The Client lives on the message: TalkMessage._client. We keep a
        # direct handle to it so out-of-handler tool calls can also work after
        # we wire those up — module-level keypal.channels.line.get_client() is
        # the equivalent for proactive (non-event-driven) sends.
        self._client = event._client  # noqa: SLF001 — linepy doesn't expose a public accessor

    async def send_text(self, text: str, reply_to: int | str | None = None) -> str:
        # `reply_to` is accepted for Protocol uniformity but LINE's reply uses
        # the message's own id for related_message_id; we don't currently quote
        # arbitrary other messages here. Phase 1 keeps it simple — Phase 2/3
        # can add quote support if the agent's prompts ask for it.
        from keypal.channels.line.mentions import build_mention_metadata
        from keypal.tools.context import line_metadata

        route = line_metadata(self._ctx)
        text, mention_meta = await build_mention_metadata(
            self._client,
            str(route.get("session_mid") or self._ctx.chat_id),
            route,
            text,
        )
        await self._event.reply(text=text, content_metadata=mention_meta or None)
        return ""

    async def send_photo(self, image_path: str, caption: str = "") -> str:
        data = await asyncio.to_thread(_read_bytes, image_path)
        to = _resolve_to(self._event)
        await self._client.send_image(
            to=to,
            data=data,
            filename=os.path.basename(image_path),
            e2ee=False,
        )
        if caption:
            # LINE has no image-caption field; follow up as a separate text msg.
            await self._event.reply(text=caption)
        return ""

    async def send_document(self, file_path: str, caption: str = "") -> str:
        data = await asyncio.to_thread(_read_bytes, file_path)
        to = _resolve_to(self._event)
        await self._client.base.obs.upload_talk_file(
            to=to,
            data=data,
            filename=os.path.basename(file_path),
            e2ee=False,
        )
        if caption:
            await self._event.reply(text=caption)
        return ""
