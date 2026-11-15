"""Dispatches due outbox items to channels and agent turns."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from keypal.services.outbox import Outbox, ScheduledItem
from keypal.services.sender import MessageSender

logger = logging.getLogger(__name__)

POLL_INTERVAL = 1.0

PromptRunner = Callable[[ScheduledItem], Awaitable[str]]


class Scheduler:
    """Long-lived task that drains the outbox."""

    def __init__(self, outbox: Outbox) -> None:
        self._outbox = outbox
        self._senders: dict[str, MessageSender] = {}
        self._runners: dict[str, PromptRunner] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def register_sender(self, channel: str, sender: MessageSender) -> None:
        self._senders[channel] = sender

    def register_runner(self, channel: str, runner: PromptRunner) -> None:
        self._runners[channel] = runner

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="keypal-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _run(self) -> None:
        logger.info("Scheduler started")
        while not self._stop.is_set():
            try:
                items = await self._outbox.due()
                for item in items:
                    await self._dispatch(item)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Scheduler loop failed")
            await asyncio.sleep(POLL_INTERVAL)
        logger.info("Scheduler stopped")

    async def _dispatch(self, item: ScheduledItem) -> None:
        try:
            if item.kind == "message":
                text = item.payload
            elif item.kind == "prompt":
                runner = self._runners.get(item.channel)
                if runner is None:
                    raise RuntimeError(f"No prompt runner registered for {item.channel!r}")
                text = await runner(item)
            else:
                raise ValueError(f"Unknown scheduled item kind: {item.kind!r}")

            if text:
                sender = self._senders.get(item.channel)
                if sender is None:
                    raise RuntimeError(f"No sender registered for {item.channel!r}")
                await sender.send_text(item.chat_id, text, item.metadata)

            next_due = _next_due(item)
            if next_due is not None:
                await self._outbox.reschedule(item.id, next_due)
                logger.info("Rescheduled %s for %s", item.id, next_due.isoformat())
            else:
                await self._outbox.mark_sent(item.id)
                logger.info("Sent scheduled %s (%s)", item.id, item.kind)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Scheduled item %s failed", item.id)
            await self._outbox.mark_failed(item.id, str(exc))


def _next_due(item: ScheduledItem) -> datetime | None:
    if item.recurrence == "daily":
        delta = timedelta(days=1)
    elif item.recurrence == "weekly":
        delta = timedelta(weeks=1)
    else:
        return None

    now = datetime.now(UTC)
    next_due = item.due_at.astimezone(UTC) + delta
    while next_due <= now:
        next_due += delta
    return next_due
