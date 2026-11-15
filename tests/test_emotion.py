"""Tests for bounded emotional state and decay."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import pytest

from keypal.config import settings
from keypal.services.daily_rhythm import DailyRhythm, RhythmBlock
from keypal.services.emotion import (
    EmotionState,
    EmotionStore,
    baseline_from_rhythm,
    get_state,
    render_emotion,
    update_state,
)

T0 = datetime(2026, 11, 15, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _emotion_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "emotion_enabled", True)
    monkeypatch.setattr(settings, "emotion_valence_tau_hours", 3.0)
    monkeypatch.setattr(settings, "emotion_energy_tau_hours", 6.0)
    monkeypatch.setattr(settings, "emotion_patience_tau_minutes", 45.0)
    monkeypatch.setattr(settings, "emotion_warmth_tau_hours", 24.0)


def _rhythm(
    *,
    mood: str = "calm",
    energy: str = "medium",
    availability: str = "mixed",
) -> DailyRhythm:
    return DailyRhythm(
        date="2026-11-15",
        weekday="Saturday",
        mood=mood,
        energy=energy,
        availability=availability,
        blocks=(RhythmBlock("08:00", "早餐", "low"),),
    )


def _store(tmp_path) -> EmotionStore:
    return EmotionStore(tmp_path / "emotion.json")


def test_baseline_from_rhythm() -> None:
    baseline = baseline_from_rhythm(_rhythm(mood="cheerful", energy="high", availability="low"))

    assert baseline.valence == 0.4
    assert baseline.energy == 0.85
    assert baseline.patience == 0.4
    assert baseline.warmth == 0.5


def test_initial_state_uses_rhythm_baseline(tmp_path) -> None:
    state = get_state(
        "c_group",
        rhythm=_rhythm(mood="tired", energy="low", availability="low"),
        now=T0,
        store=_store(tmp_path),
    )

    assert state == EmotionState(valence=-0.2, energy=0.3, patience=0.4, warmth=0.5)


def test_decay_moves_toward_baseline(tmp_path) -> None:
    store = _store(tmp_path)
    store.put(
        "c_group",
        global_state=type("G", (), {"valence": 1.0, "energy": 1.0, "updated_at": T0.isoformat()})(),
        chat_state=type("C", (), {"patience": 1.0, "warmth": 1.0, "updated_at": T0.isoformat()})(),
    )
    rhythm = _rhythm(mood="tired", energy="low", availability="low")

    state = get_state("c_group", rhythm=rhythm, now=T0, store=store)
    later = get_state("c_group", rhythm=rhythm, now=T0.replace(hour=3), store=store)

    assert later.valence == pytest.approx(-0.2 + 1.2 * math.exp(-1))
    assert later.energy == pytest.approx(0.3 + 0.7 * math.exp(-0.5))
    assert later.patience == pytest.approx(0.4 + 0.6 * math.exp(-4))
    assert later.warmth == pytest.approx(0.5 + 0.5 * math.exp(-0.125))
    assert state.valence > later.valence


def test_events_are_bounded_and_apply_to_the_right_dimensions(tmp_path) -> None:
    store = _store(tmp_path)
    baseline = baseline_from_rhythm(None)

    complimented = update_state("c_group", "compliment", now=T0, store=store)
    assert complimented.valence > baseline.valence
    assert complimented.warmth > baseline.warmth
    assert complimented.patience == pytest.approx(baseline.patience)

    rudely = update_state("c_group", "rudeness", now=T0, store=store)
    assert rudely.valence < complimented.valence
    assert rudely.patience < complimented.patience
    assert rudely.warmth < complimented.warmth


def test_per_chat_patience_is_isolated(tmp_path) -> None:
    store = _store(tmp_path)

    update_state("chat_a", "rudeness", now=T0, store=store)
    update_state("chat_b", "kindness", now=T0, store=store)

    a = get_state("chat_a", now=T0, store=store)
    b = get_state("chat_b", now=T0, store=store)

    assert a.patience < b.patience
    assert a.warmth < b.warmth


def test_state_persists_across_store_instances(tmp_path) -> None:
    path = tmp_path / "emotion.json"
    first = EmotionStore(path)
    update_state("c_group", "rudeness", now=T0, store=first)

    second = EmotionStore(path)
    state = get_state("c_group", now=T0, store=second)

    assert state.patience < 0.6
    assert state.valence < 0.1


def test_unknown_event_is_rejected(tmp_path) -> None:
    with pytest.raises(ValueError, match="unknown emotion event"):
        update_state("c_group", "not_an_event", now=T0, store=_store(tmp_path))


def test_render_emotion_is_neutral_state_only() -> None:
    text = render_emotion(EmotionState(0.12, 0.6, 0.7, 0.5))

    assert text == ("[Emotional state]\nvalence: 0.12\nenergy: 0.60\npatience: 0.70\nwarmth: 0.50\n\n")
    assert "if " not in text
    assert "reply" not in text
