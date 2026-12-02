"""Tests for the LINE /mood command and direct emotion setting."""

from __future__ import annotations

from datetime import UTC, datetime

from keypal.channels.line import mood
from keypal.services import emotion
from keypal.services.daily_rhythm import DailyRhythm, RhythmBlock, RhythmStore, set_today_mood


def test_parse_mood_command_with_mentions() -> None:
    assert mood.parse_mood_command("/mood", "芊鈴") == ""
    assert mood.parse_mood_command("@芊鈴 /mood 開心", "芊鈴") == "開心"
    assert mood.parse_mood_command("＠芊鈴 /心情 平靜", "芊鈴") == "平靜"
    assert mood.parse_mood_command("/mood 0.8 0.7 0.6 0.8", "芊鈴") == "0.8 0.7 0.6 0.8"


def test_parse_mood_command_ignores_other_text() -> None:
    assert mood.parse_mood_command("/moodx", "芊鈴") is None
    assert mood.parse_mood_command("心情", "芊鈴") is None
    assert mood.parse_mood_command("@芊鈴 你好", "芊鈴") is None


def test_mood_presets_are_in_range() -> None:
    for name, values in mood.MOOD_PRESETS.items():
        valence, energy, patience, warmth = values
        assert -1.0 <= valence <= 1.0, name
        assert 0.0 <= energy <= 1.0, name
        assert 0.0 <= patience <= 1.0, name
        assert 0.0 <= warmth <= 1.0, name
        assert mood.RHYTHM_MOOD_PRESETS[name] in {"calm", "cheerful", "tired", "focused", "restless"}


def test_rhythm_mood_from_numeric_values() -> None:
    assert mood._rhythm_mood_for_values(0.8, 0.8, 0.5, 0.5) == "cheerful"
    assert mood._rhythm_mood_for_values(0.0, 0.2, 0.5, 0.5) == "tired"
    assert mood._rhythm_mood_for_values(-0.5, 0.6, 0.5, 0.5) == "restless"
    assert mood._rhythm_mood_for_values(0.1, 0.8, 0.5, 0.5) == "focused"
    assert mood._rhythm_mood_for_values(0.1, 0.5, 0.5, 0.5) == "calm"


def test_set_today_mood_updates_existing_rhythm(tmp_path) -> None:
    store = RhythmStore(tmp_path / "daily_rhythm.json")
    rhythm = DailyRhythm(
        date="2026-12-02",
        weekday="Wednesday",
        mood="tired",
        energy="low",
        availability="low",
        blocks=(RhythmBlock("08:00", "早餐", "low"),),
        source="fallback",
    )
    store.put(rhythm)

    updated = set_today_mood(
        "cheerful",
        now=datetime(2026, 12, 2, 0, 0, tzinfo=UTC),
        store=store,
    )

    assert updated is not None
    assert updated.mood == "cheerful"
    assert updated.blocks == rhythm.blocks
    assert store.get("2026-12-02").mood == "cheerful"


def test_set_today_mood_rejects_unknown_mood(tmp_path) -> None:
    store = RhythmStore(tmp_path / "daily_rhythm.json")
    assert set_today_mood("unknown", store=store) is None


def test_set_state_clamps_and_persists(tmp_path) -> None:
    path = tmp_path / "emotion.json"
    store = emotion.EmotionStore(path)

    state = emotion.set_state(
        "chat",
        valence=2.0,
        energy=-1.0,
        patience=0.5,
        warmth=0.5,
        store=store,
    )

    assert state.valence == 1.0
    assert state.energy == 0.0
    assert state.patience == 0.5
    assert state.warmth == 0.5

    reloaded = emotion.EmotionStore(path)
    global_state, chat_state = reloaded.get("chat")
    assert global_state.valence == 1.0
    assert global_state.energy == 0.0
    assert chat_state.patience == 0.5
    assert chat_state.warmth == 0.5
