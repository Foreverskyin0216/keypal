"""Tests for the LINE /mood command and direct emotion setting."""

from __future__ import annotations

from keypal.channels.line import mood
from keypal.services import emotion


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
