"""Tests for the agent scheduling tools."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from keypal.services.outbox import Outbox
from keypal.tools import schedule_tools
from keypal.tools.context import ChannelContext
from keypal.tools.server import set_active_ctx


class FakeLineGroup:
    to_type = 2
    to_mid = "c_group"
    from_mid = "u_sender"


class FakeLineSquare:
    square_chat_mid = "c_square"
    from_mid = "u_sender"


@pytest.fixture
def box(tmp_path, monkeypatch):
    outbox = Outbox(tmp_path / "outbox.db")
    monkeypatch.setattr(schedule_tools, "get_outbox", lambda: outbox)
    yield outbox
    outbox.close()


@pytest.fixture(autouse=True)
def _clear_ctx():
    set_active_ctx(None)
    yield
    set_active_ctx(None)


def _telegram_ctx() -> ChannelContext:
    return ChannelContext(channel="telegram", chat_id="123", user_id="456")


def _line_ctx(raw) -> ChannelContext:
    return ChannelContext(
        channel="line",
        chat_id=getattr(raw, "square_chat_mid", None) or raw.to_mid,
        user_id=raw.from_mid,
        raw=raw,
    )


def _future() -> str:
    return (datetime.now(UTC) + timedelta(hours=1)).isoformat()


def _json(result: dict):
    return json.loads(result["content"][0]["text"])


async def test_schedule_message_telegram(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    result = await schedule_tools.schedule_message({"when": _future(), "text": "hello", "recurrence": "none"})
    assert result.get("is_error") is not True
    payload = _json(result)
    assert payload["kind"] == "message"

    items = await box.list(chat_id="123")
    assert len(items) == 1
    assert items[0].payload == "hello"
    assert items[0].user_id == "456"


async def test_schedule_prompt_telegram(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    result = await schedule_tools.schedule_prompt(
        {"when": _future(), "prompt": "check the weather", "recurrence": "daily"}
    )
    payload = _json(result)
    assert payload["recurrence"] == "daily"

    items = await box.list(chat_id="123")
    assert items[0].kind == "prompt"
    assert items[0].payload == "check the weather"


async def test_list_and_cancel(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    created = _json(await schedule_tools.schedule_message({"when": _future(), "text": "hello"}))

    listed = _json(await schedule_tools.list_schedules({}))
    assert [item["id"] for item in listed] == [created["id"]]

    cancelled = await schedule_tools.cancel_schedule({"id": created["id"]})
    assert cancelled.get("is_error") is not True
    assert _json(await schedule_tools.list_schedules({})) == []

    again = await schedule_tools.cancel_schedule({"id": created["id"]})
    assert again["is_error"] is True


async def test_rejects_past_time(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    result = await schedule_tools.schedule_message(
        {"when": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(), "text": "hello"}
    )
    assert result["is_error"] is True


async def test_rejects_bad_recurrence(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    result = await schedule_tools.schedule_message({"when": _future(), "text": "hello", "recurrence": "hourly"})
    assert result["is_error"] is True


async def test_rejects_long_payload(box: Outbox) -> None:
    set_active_ctx(_telegram_ctx())
    result = await schedule_tools.schedule_message({"when": _future(), "text": "x" * 4001})
    assert result["is_error"] is True


async def test_rejects_without_context(box: Outbox) -> None:
    result = await schedule_tools.schedule_message({"when": _future(), "text": "hello"})
    assert result["is_error"] is True


async def test_line_group_metadata(box: Outbox) -> None:
    set_active_ctx(_line_ctx(FakeLineGroup()))
    await schedule_tools.schedule_message({"when": _future(), "text": "hello"})

    items = await box.list(chat_id="c_group")
    assert items[0].metadata == {
        "is_square": False,
        "to_type": 2,
        "to_mid": "c_group",
        "session_mid": "c_group",
        "thread_mid": "",
    }


async def test_line_square_metadata(box: Outbox) -> None:
    set_active_ctx(_line_ctx(FakeLineSquare()))
    await schedule_tools.schedule_message({"when": _future(), "text": "hello"})

    items = await box.list(chat_id="c_square")
    assert items[0].metadata["is_square"] is True
    assert items[0].metadata["session_mid"] == "c_square"


async def test_pending_limit(box: Outbox, monkeypatch) -> None:
    monkeypatch.setattr(schedule_tools, "MAX_PENDING_PER_CHAT", 1)
    set_active_ctx(_telegram_ctx())

    first = await schedule_tools.schedule_message({"when": _future(), "text": "one"})
    assert first.get("is_error") is not True

    second = await schedule_tools.schedule_message({"when": _future(), "text": "two"})
    assert second["is_error"] is True
