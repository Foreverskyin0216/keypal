"""Tests for the persistent outbox."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from keypal.services.outbox import Outbox, ScheduledItem


def _item(item_id: str = "a1", *, chat_id: str = "chat-1", due: datetime | None = None, **kwargs) -> ScheduledItem:
    return ScheduledItem(
        id=item_id,
        channel=kwargs.pop("channel", "telegram"),
        chat_id=chat_id,
        user_id=kwargs.pop("user_id", "user-1"),
        kind=kwargs.pop("kind", "message"),
        payload=kwargs.pop("payload", "hello"),
        due_at=due or datetime.now(UTC) - timedelta(minutes=1),
        **kwargs,
    )


@pytest.fixture
def outbox(tmp_path):
    box = Outbox(tmp_path / "outbox.db")
    yield box
    box.close()


async def test_add_and_due(outbox: Outbox) -> None:
    await outbox.add(_item())
    due = await outbox.due()
    assert [item.id for item in due] == ["a1"]
    assert due[0].payload == "hello"


async def test_future_item_is_not_due(outbox: Outbox) -> None:
    await outbox.add(_item(due=datetime.now(UTC) + timedelta(hours=1)))
    assert await outbox.due() == []


async def test_cancel_is_scoped_to_chat(outbox: Outbox) -> None:
    await outbox.add(_item())
    assert await outbox.cancel("a1", chat_id="other") is False
    assert await outbox.cancel("a1", chat_id="chat-1") is True
    assert await outbox.cancel("a1", chat_id="chat-1") is False
    assert await outbox.due() == []


async def test_reschedule(outbox: Outbox) -> None:
    await outbox.add(_item())
    future = datetime.now(UTC) + timedelta(hours=2)
    await outbox.reschedule("a1", future)
    assert await outbox.due() == []
    items = await outbox.list(chat_id="chat-1")
    assert items[0].due_at == future
    assert items[0].status == "pending"


async def test_list_filters_and_pending_count(outbox: Outbox) -> None:
    await outbox.add(_item("a1", chat_id="chat-1"))
    await outbox.add(_item("a2", chat_id="chat-2"))
    await outbox.add(_item("a3", chat_id="chat-1"))

    items = await outbox.list(chat_id="chat-1")
    assert {item.id for item in items} == {"a1", "a3"}
    assert await outbox.pending_count(chat_id="chat-1") == 2
    assert await outbox.pending_count(chat_id="chat-2") == 1


async def test_mark_sent_and_failed(outbox: Outbox) -> None:
    await outbox.add(_item())
    await outbox.mark_sent("a1")
    assert await outbox.due() == []

    await outbox.add(_item("a2"))
    await outbox.mark_failed("a2", "boom")
    items = await outbox.list(chat_id="chat-1", status="failed")
    assert items[0].last_error == "boom"


async def test_metadata_round_trip(outbox: Outbox) -> None:
    await outbox.add(_item("a1", metadata={"is_square": False, "to_mid": "u1"}))
    items = await outbox.list(chat_id="chat-1")
    assert items[0].metadata == {"is_square": False, "to_mid": "u1"}
