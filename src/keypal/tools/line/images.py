"""LINE local reaction-image tool."""

from __future__ import annotations

import asyncio
import logging

import httpx

from keypal.tools.line.common import _error, _is_square, _line_ctx, _ok, _talk_recipient

logger = logging.getLogger(__name__)

_MAX_IMAGE_BYTES = 5 * 1024 * 1024


async def _send_whale_image(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    name = str(args.get("name", "")).strip()
    caption = str(args.get("caption", "") or "")
    if not name:
        return _error("name is required; choose one from [Whale images].")

    from keypal.channels.line.images import resolve_image

    path = await asyncio.to_thread(resolve_image, name)
    if path is None:
        return _error(f"Image not found: {name!r}. Choose a name from [Whale images].")

    try:
        data = await asyncio.to_thread(path.read_bytes)
    except OSError as e:
        return _error(f"Failed to read {path.name}: {e}")
    if not data:
        return _error(f"{path.name} is empty.")
    if len(data) > _MAX_IMAGE_BYTES:
        return _error(f"Image is {len(data)} bytes, exceeds {_MAX_IMAGE_BYTES} limit.")

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        for attempt in range(2):
            try:
                if _is_square(event):
                    await client.base.square.send_image(
                        square_chat_mid=event.square_chat_mid,
                        data=data,
                        filename=path.name,
                    )
                else:
                    await client.base.obs.upload_talk_image(
                        to=_talk_recipient(event),
                        data=data,
                        filename=path.name,
                        e2ee=False,
                    )
                break
            except (httpx.ConnectError, httpx.ConnectTimeout) as e:
                # Only retry failures that happen before the request is sent.
                # ReadError/ReadTimeout may mean the server already created the
                # message, so retrying would duplicate it.
                if attempt == 0:
                    logger.warning("send_whale_image connection error; retrying: %s", e)
                    await asyncio.sleep(0.5)
                    continue
                raise

        # The image itself is a complete reply. Mark the turn as sent so the
        # handler does not append an automatic text message after it.
        ctx.sent_messages += 1

        if caption and caption.strip() not in ctx.sent_texts:
            if _is_square(event):
                await client.base.square.send_message(
                    square_chat_mid=event.square_chat_mid,
                    text=caption,
                )
            else:
                await client.base.talk.send_message(
                    to=_talk_recipient(event),
                    text=caption,
                )
            ctx.sent_texts.append(caption.strip())
            ctx.sent_messages += 1
    except Exception as e:
        logger.exception("send_whale_image failed for chat %s", ctx.chat_id)
        return _error(f"send_whale_image failed: {e}")

    return _ok(f"Sent image {path.stem}.")
