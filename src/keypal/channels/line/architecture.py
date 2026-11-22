"""LINE ``/architecture`` command: send the rendered Mermaid architecture PNG."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from linepy.client.square_message import SquareMessage
    from linepy.client.talk_message import TalkMessage

logger = logging.getLogger(__name__)

ASSET_DIR = Path(__file__).resolve().parents[4] / "assets" / "architecture"
ASSET_PNG = ASSET_DIR / "keypal-architecture.png"
ASSET_MMD = ASSET_DIR / "keypal-architecture.mmd"
_FILENAME = "keypal-architecture.png"


def is_architecture_command(text: str, bot_name: str, *, require_mention: bool = False) -> bool:
    """Return True for ``/architecture`` optionally prefixed by the bot mention."""
    name = bot_name.strip()
    mentions = (f"@{name}", f"＠{name}") if name else ()
    if require_mention and not any(token in text for token in mentions):
        return False
    normalized = text
    for token in mentions:
        normalized = normalized.replace(token, "")
    return normalized.strip().lower() == "/architecture"


def _read_asset() -> bytes:
    try:
        return ASSET_PNG.read_bytes()
    except OSError:
        logger.exception("Failed to read architecture asset %s", ASSET_PNG)
        return b""


def _talk_target(event: TalkMessage) -> str:
    """Mirror linepy's TalkMessage.reply() destination for image uploads."""
    if event.to_type in (1, 2):  # ROOM / GROUP
        return event.to_mid
    return event.to_mid if event.is_my_message else event.from_mid


async def _reply_text(event: TalkMessage | SquareMessage, text: str, *, is_square: bool) -> None:
    if is_square:
        await event.reply(text=text)  # type: ignore[arg-type]
    else:
        await event.reply(text)  # type: ignore[arg-type]


async def send_architecture(event: TalkMessage | SquareMessage, *, is_square: bool) -> bool:
    """Upload the architecture PNG to the chat; return False after reporting a failure."""
    data = await asyncio.to_thread(_read_asset)
    if not data:
        await _reply_text(event, "架構圖檔案不存在，請聯絡管理員。", is_square=is_square)
        return False

    client = getattr(event, "_client", None)
    if client is None:
        from keypal.channels.line import get_client

        client = get_client()
    if client is None:
        await _reply_text(event, "LINE 尚未連線，請稍後再試。", is_square=is_square)
        return False

    try:
        for attempt in range(2):
            try:
                if is_square:
                    await client.base.square.send_image(
                        square_chat_mid=event.square_chat_mid,
                        data=data,
                        filename=_FILENAME,
                    )
                else:
                    await client.base.obs.upload_talk_image(
                        to=_talk_target(event),
                        data=data,
                        filename=_FILENAME,
                        e2ee=False,
                    )
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Retry only failures that happen before the request is sent.
                # ReadError/ReadTimeout may mean LINE already created the image
                # message, so retrying would duplicate it.
                if attempt == 0:
                    logger.warning("Architecture image connection error; retrying: %s", exc)
                    await asyncio.sleep(0.5)
                    continue
                raise
    except Exception:
        logger.exception("Failed to send architecture image")
        await _reply_text(event, "架構圖傳送失敗，請稍後再試。", is_square=is_square)
        return False

    logger.info("Sent architecture image to %s", event.square_chat_mid if is_square else event.to_mid)
    return True
