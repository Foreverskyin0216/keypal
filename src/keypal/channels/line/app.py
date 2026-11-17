from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from pathlib import Path

from keypal.channels.line import service_reaper, set_client
from keypal.channels.line.handlers.messages import handle_talk_message
from keypal.channels.line.handlers.square_messages import handle_square_message
from keypal.channels.line.mentions import (
    invalidate_members_on_square_event,
    invalidate_members_on_talk_event,
)
from keypal.config import settings

logger = logging.getLogger(__name__)

STORAGE_PATH = Path.home() / ".keypal" / "line_storage.json"

_INITIAL_RETRY_DELAY = 60
_MAX_RETRY_DELAY = 600


async def run_line_channel() -> None:
    """Start the LINE channel: login and listen for Talk messages indefinitely."""
    from linepy.client.exceptions import InternalError
    from linepy.client.login_helpers import login_with_password

    def _on_pincode(pincode: str) -> None:
        logger.warning(
            "LINE login pincode: %s — open LINE on another device and enter this code.",
            pincode,
        )

    retry_delay = _INITIAL_RETRY_DELAY

    if settings.line_reset_storage_on_start:
        with suppress(OSError):
            STORAGE_PATH.unlink(missing_ok=True)
        logger.warning("LINE_RESET_STORAGE_ON_START: cleared %s", STORAGE_PATH)

    while True:
        logger.info("Connecting to LINE...")
        try:
            client = await login_with_password(
                email=settings.line_email,
                password=settings.line_password,
                pincode=settings.line_pincode or None,
                storage_path=str(STORAGE_PATH),
                on_pincode=_on_pincode,
                fallback_to_qr=False,
            )
        except asyncio.CancelledError:
            logger.info("LINE channel shutting down during login.")
            raise
        except InternalError as e:
            if e.code == "LOGIN_ERROR" and STORAGE_PATH.exists():
                logger.warning("LINE LOGIN_ERROR: clearing stale session file and retrying in %ds.", retry_delay)
                STORAGE_PATH.unlink()
            else:
                logger.error("LINE login failed (%s): %s. Retrying in %ds.", e.code, e, retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, _MAX_RETRY_DELAY)
            continue
        except Exception as e:
            logger.error("LINE login error: %s. Retrying in %ds.", e, retry_delay)
            await asyncio.sleep(retry_delay)
            retry_delay = min(retry_delay * 2, _MAX_RETRY_DELAY)
            continue

        retry_delay = _INITIAL_RETRY_DELAY  # Reset on successful login
        set_client(client)
        logger.info("LINE login successful.")

        async def on_message(event: object) -> None:
            await handle_talk_message(event)  # type: ignore[arg-type]

        async def on_square_message(event: object) -> None:
            await handle_square_message(event)  # type: ignore[arg-type]

        client.on("message", on_message)
        client.on("event", invalidate_members_on_talk_event)
        if settings.enable_line_square:
            client.on("square:message", on_square_message)
            client.on("square:event", invalidate_members_on_square_event)

        client.listen(talk=True, square=settings.enable_line_square)
        logger.info(
            "LINE channel is listening (talk=True, square=%s).",
            settings.enable_line_square,
        )

        stop_event = asyncio.Event()
        reaper_task = asyncio.create_task(service_reaper(), name="line-service-reaper")
        try:
            await stop_event.wait()
            return
        except asyncio.CancelledError:
            logger.info("LINE channel shutting down.")
            raise
        finally:
            reaper_task.cancel()
