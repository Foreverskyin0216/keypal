"""Tests for the scheduler dispatcher."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from keypal.services.outbox import Outbox, ScheduledItem
from keypal.services.scheduler import Scheduler


class FakeSender:
    def __init__(self) -> None:
        self.texts: list[tuple[str, str, dict]] = []
        self.files: list[tuple[str, str, dict]] = []

    async def send_text(self, chat_id: str, text: str, metadata: dict) -> None:
        self.texts.append((chat_id, text, metadata))

    async def send_file(self, chat_id: str, path: str, metadata: dict) -> None:
        self.files.append((chat_id, path, metadata))


class FailingSender(FakeSender):
    async def send_text(self, chat_id: str, text: str, metadata: dict) -> None:
        raise RuntimeError("send failed")


def _item(
    *,
    item_id: str = "a1",
    kind: str = "message",
    payload: str = "hello",
    recurrence: str = "none",
    due: datetime | None = None,
) -> ScheduledItem:
    return ScheduledItem(
        id=item_id,
        channel="telegram",
        chat_id="chat-1",
        user_id="user-1",
        kind=kind,
        payload=payload,
        due_at=due or datetime.now(UTC) - timedelta(minutes=1),
        recurrence=recurrence,
    )


@pytest.fixture
def outbox(tmp_path):
    box = Outbox(tmp_path / "outbox.db")
    yield box
    box.close()


async def test_dispatch_message(outbox: Outbox) -> None:
    scheduler = Scheduler(outbox)
    sender = FakeSender()
    scheduler.register_sender("telegram", sender)

    item = _item()
    await outbox.add(item)
    await scheduler._dispatch(item)

    assert sender.texts == [("chat-1", "hello", {})]
    items = await outbox.list(chat_id="chat-1")
    assert items[0].status == "sent"


async def test_dispatch_prompt(outbox: Outbox) -> None:
    scheduler = Scheduler(outbox)
    sender = FakeSender()
    scheduler.register_sender("telegram", sender)

    async def runner(item: ScheduledItem) -> str:
        return f"prompt:{item.payload}"

    scheduler.register_runner("telegram", runner)
    item = _item(kind="prompt", payload="check the weather")
    await outbox.add(item)
    await scheduler._dispatch(item)

    assert sender.texts[0][1] == "prompt:check the weather"


async def test_daily_recurrence_reschedules(outbox: Outbox) -> None:
    scheduler = Scheduler(outbox)
    sender = FakeSender()
    scheduler.register_sender("telegram", sender)

    item = _item(recurrence="daily", due=datetime.now(UTC) - timedelta(days=2))
    await outbox.add(item)
    await scheduler._dispatch(item)

    items = await outbox.list(chat_id="chat-1", status="pending")
    assert len(items) == 1
    assert items[0].due_at > datetime.now(UTC)
    assert sender.texts


async def test_failure_marks_failed(outbox: Outbox) -> None:
    scheduler = Scheduler(outbox)
    scheduler.register_sender("telegram", FailingSender())

    item = _item()
    await outbox.add(item)
    await scheduler._dispatch(item)

    items = await outbox.list(chat_id="chat-1", status="failed")
    assert items[0].last_error == "send failed"


async def test_missing_sender_marks_failed(outbox: Outbox) -> None:
    scheduler = Scheduler(outbox)
    item = _item()
    await outbox.add(item)
    await scheduler._dispatch(item)

    items = await outbox.list(chat_id="chat-1", status="failed")
    assert "No sender" in (items[0].last_error or "")
