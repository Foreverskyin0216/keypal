"""Tests for the daily life rhythm service."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from keypal.config import settings
from keypal.services import daily_rhythm as rhythm_mod
from keypal.services.daily_rhythm import (
    DailyRhythm,
    RhythmBlock,
    RhythmStore,
    current_time_label,
    ensure_today_rhythm,
    generate_fallback,
    is_dramatic,
    render_now,
    render_rhythm,
)

NOW = datetime(2026, 11, 15, 9, 0, tzinfo=UTC)  # 17:00 Asia/Taipei


class _FakeResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._data


class _FakeHTTP:
    def __init__(self, content: str | None = None, error: Exception | None = None) -> None:
        self.content = content
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, json: dict[str, Any], headers: dict[str, str]) -> _FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.error is not None:
            raise self.error
        return _FakeResponse({"choices": [{"message": {"content": self.content}}]})


@pytest.fixture(autouse=True)
def _rhythm_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_enabled", True)
    monkeypatch.setattr(settings, "rhythm_timezone", "Asia/Taipei")
    monkeypatch.setattr(settings, "rhythm_drama_percent", 20)
    monkeypatch.setattr(settings, "rhythm_api_key", "")
    monkeypatch.setattr(settings, "triage_api_key", "")
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    monkeypatch.setattr(settings, "rhythm_base_url", "")
    monkeypatch.setattr(settings, "triage_base_url", "https://api.deepseek.com")
    monkeypatch.setattr(settings, "rhythm_model", "")
    monkeypatch.setattr(settings, "triage_model", "deepseek-flash")
    monkeypatch.setattr(settings, "rhythm_disable_thinking", True)
    monkeypatch.setattr(settings, "rhythm_days_to_keep", 7)


def _rhythm(date_str: str) -> DailyRhythm:
    return DailyRhythm(
        date=date_str,
        weekday="Saturday",
        mood="calm",
        energy="medium",
        availability="mixed",
        blocks=(RhythmBlock("08:00", "早餐", "low"),),
        notes="ordinary",
    )


def test_fallback_is_deterministic_and_varied() -> None:
    first = generate_fallback("2026-11-15", "Saturday", dramatic=False)
    second = generate_fallback("2026-11-15", "Saturday", dramatic=False)

    assert first == second
    assert 5 <= len(first.blocks) <= 6
    assert list(first.blocks) == sorted(first.blocks, key=lambda block: block.time)
    assert first.source == "fallback"


def test_fallback_can_include_a_dramatic_event() -> None:
    result = generate_fallback("2026-11-15", "Saturday", dramatic=True)

    assert any(block.activity in rhythm_mod._DRAMATIC for block in result.blocks)
    assert "臨時" in result.notes


def test_is_dramatic_is_deterministic_and_bounded(monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_drama_percent", 0)
    assert is_dramatic("2026-11-15") is False

    monkeypatch.setattr(settings, "rhythm_drama_percent", 100)
    assert is_dramatic("2026-11-15") is True

    monkeypatch.setattr(settings, "rhythm_drama_percent", 20)
    assert is_dramatic("2026-11-15") == is_dramatic("2026-11-15")


def test_render_rhythm_has_no_dynamic_now() -> None:
    text = render_rhythm(_rhythm("2026-11-15"))

    assert text.startswith("[Today's rhythm]\n")
    assert "date: 2026-11-15" in text
    assert "08:00 早餐 (low)" in text
    assert "[Now:" not in text
    assert "do not recite it unless asked" in text


def test_render_now_uses_configured_timezone() -> None:
    assert current_time_label(NOW) == "17:00"
    assert render_now(NOW) == "[Now: 17:00]\n"


def test_store_persists_and_prunes(tmp_path) -> None:
    path = tmp_path / "rhythm.json"
    store = RhythmStore(path)
    for day in range(1, 11):
        store.put(_rhythm(f"2026-11-{day:02d}"))

    store.prune(3)

    assert store.get("2026-11-08") is not None
    assert store.get("2026-11-07") is None

    reloaded = RhythmStore(path)
    assert reloaded.get("2026-11-10") is not None
    assert reloaded.get("2026-11-07") is None


async def test_ensure_today_rhythm_uses_stored_value(tmp_path) -> None:
    store = RhythmStore(tmp_path / "rhythm.json")
    stored = _rhythm("2026-11-15")
    store.put(stored)

    result = await ensure_today_rhythm(now=NOW, store=store)

    assert result == stored


async def test_ensure_today_rhythm_falls_back_without_key(tmp_path) -> None:
    store = RhythmStore(tmp_path / "rhythm.json")

    result = await ensure_today_rhythm(now=NOW, store=store)

    assert result is not None
    assert result.source == "fallback"
    assert store.get("2026-11-15") is not None


async def test_ensure_today_rhythm_parses_ai_json(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_api_key", "test-key")
    monkeypatch.setattr(settings, "rhythm_model", "deepseek-flash")
    content = json.dumps(
        {
            "mood": "cheerful",
            "energy": "high",
            "availability": "mixed",
            "blocks": [
                {"time": "08:00", "activity": "早餐", "availability": "low"},
                {"time": "10:30", "activity": "採買", "availability": "medium"},
                {"time": "13:30", "activity": "閱讀", "availability": "high"},
                {"time": "16:00", "activity": "散步", "availability": "high"},
                {"time": "19:00", "activity": "晚餐", "availability": "medium"},
            ],
            "notes": "今天不錯。",
        }
    )
    fake = _FakeHTTP(content=content)
    store = RhythmStore(tmp_path / "rhythm.json")

    result = await ensure_today_rhythm(now=NOW, store=store, http_client=fake)  # type: ignore[arg-type]

    assert result is not None
    assert result.source == "ai"
    assert result.mood == "cheerful"
    assert len(result.blocks) == 5
    assert len(fake.calls) == 1
    payload = fake.calls[0]["json"]
    assert payload["messages"][0]["content"] == rhythm_mod.RHYTHM_SYSTEM_PROMPT
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["thinking"] == {"type": "disabled"}
    assert "date: 2026-11-15" in payload["messages"][1]["content"]


async def test_ensure_today_rhythm_invalid_json_falls_back(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_api_key", "test-key")
    fake = _FakeHTTP(content="not json")
    store = RhythmStore(tmp_path / "rhythm.json")

    result = await ensure_today_rhythm(now=NOW, store=store, http_client=fake)  # type: ignore[arg-type]

    assert result is not None
    assert result.source == "fallback"


async def test_ensure_today_rhythm_http_error_falls_back(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_api_key", "test-key")
    fake = _FakeHTTP(error=RuntimeError("network down"))
    store = RhythmStore(tmp_path / "rhythm.json")

    result = await ensure_today_rhythm(now=NOW, store=store, http_client=fake)  # type: ignore[arg-type]

    assert result is not None
    assert result.source == "fallback"


async def test_rhythm_disabled_returns_none(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "rhythm_enabled", False)
    store = RhythmStore(tmp_path / "rhythm.json")

    assert await ensure_today_rhythm(now=NOW, store=store) is None
