"""Bounded emotional state with time decay.

This module tracks *state only*: valence/energy globally, and
patience/warmth per chat. How each state is expressed is deliberately left to
the channel system prompt; there are no reply-behavior rules here.
"""

from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from keypal.config import settings
from keypal.services.daily_rhythm import DailyRhythm
from keypal.services.json_store import load_json, save_json_atomic

logger = logging.getLogger(__name__)

EMOTION_PATH: Path = Path.home() / ".keypal" / "emotion.json"

EMOTION_EVENTS = (
    "compliment",
    "thanks",
    "kindness",
    "interesting",
    "rudeness",
    "boundary_push",
    "apology",
)

# (valence delta, patience delta, warmth delta)
_EVENT_DELTAS: dict[str, tuple[float, float, float]] = {
    "compliment": (0.08, 0.00, 0.05),
    "thanks": (0.06, 0.02, 0.04),
    "kindness": (0.10, 0.05, 0.08),
    "interesting": (0.08, 0.00, 0.04),
    "rudeness": (-0.12, -0.20, -0.10),
    "boundary_push": (-0.05, -0.15, -0.05),
    "apology": (0.05, 0.10, 0.02),
}

_ENERGY_BASELINE = {"low": 0.3, "medium": 0.6, "high": 0.85}
_PATIENCE_BASELINE = {"low": 0.4, "mixed": 0.6, "high": 0.8}
_VALENCE_BASELINE = {
    "calm": 0.10,
    "cheerful": 0.40,
    "tired": -0.20,
    "focused": 0.15,
    "restless": -0.05,
}


@dataclass(frozen=True)
class EmotionState:
    valence: float
    energy: float
    patience: float
    warmth: float


@dataclass
class _GlobalEmotion:
    valence: float = 0.10
    energy: float = 0.60
    updated_at: str = ""


@dataclass
class _ChatEmotion:
    patience: float = 0.60
    warmth: float = 0.50
    updated_at: str = ""


def _now(now: datetime | None = None) -> datetime:
    value = now or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _parse_time(value: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _safe_float(value: object, default: float, low: float, high: float) -> float:
    try:
        return _clamp(float(value), low, high)
    except (TypeError, ValueError):
        return default


def baseline_from_rhythm(rhythm: DailyRhythm | None) -> EmotionState:
    """Derive the day's emotional baseline from the daily rhythm."""
    if rhythm is None:
        return EmotionState(0.10, 0.60, 0.60, 0.50)
    return EmotionState(
        valence=_VALENCE_BASELINE.get(rhythm.mood, 0.10),
        energy=_ENERGY_BASELINE.get(rhythm.energy, 0.60),
        patience=_PATIENCE_BASELINE.get(rhythm.availability, 0.60),
        warmth=0.50,
    )


def _decay(value: float, baseline: float, elapsed_seconds: float, tau_seconds: float) -> float:
    if tau_seconds <= 0:
        return baseline
    return baseline + (value - baseline) * math.exp(-max(0.0, elapsed_seconds) / tau_seconds)


def _decayed(
    current: EmotionState,
    baseline: EmotionState,
    updated_at: str,
    now: datetime,
) -> EmotionState:
    updated = _parse_time(updated_at)
    elapsed = (now - updated).total_seconds() if updated is not None else 0.0
    return EmotionState(
        valence=_clamp(
            _decay(current.valence, baseline.valence, elapsed, settings.emotion_valence_tau_hours * 3600),
            -1.0,
            1.0,
        ),
        energy=_clamp(
            _decay(current.energy, baseline.energy, elapsed, settings.emotion_energy_tau_hours * 3600),
            0.0,
            1.0,
        ),
        patience=_clamp(
            _decay(current.patience, baseline.patience, elapsed, settings.emotion_patience_tau_minutes * 60),
            0.0,
            1.0,
        ),
        warmth=_clamp(
            _decay(current.warmth, baseline.warmth, elapsed, settings.emotion_warmth_tau_hours * 3600),
            0.0,
            1.0,
        ),
    )


class EmotionStore:
    """JSON-backed store for global and per-chat emotional state."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or EMOTION_PATH
        self._global = _GlobalEmotion()
        self._chats: dict[str, _ChatEmotion] = {}
        self._loaded = False
        self._lock = Lock()

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        data = load_json(self._path)
        if data is None:
            return

        raw_global = data.get("global")
        if isinstance(raw_global, dict):
            self._global = _GlobalEmotion(
                valence=_safe_float(raw_global.get("valence"), 0.10, -1.0, 1.0),
                energy=_safe_float(raw_global.get("energy"), 0.60, 0.0, 1.0),
                updated_at=str(raw_global.get("updated_at") or ""),
            )

        raw_chats = data.get("chats")
        if isinstance(raw_chats, dict):
            for chat_id, raw in raw_chats.items():
                if not isinstance(chat_id, str) or not isinstance(raw, dict):
                    continue
                self._chats[chat_id] = _ChatEmotion(
                    patience=_safe_float(raw.get("patience"), 0.60, 0.0, 1.0),
                    warmth=_safe_float(raw.get("warmth"), 0.50, 0.0, 1.0),
                    updated_at=str(raw.get("updated_at") or ""),
                )

    def _persist(self) -> None:
        snapshot = {
            "global": {
                "valence": self._global.valence,
                "energy": self._global.energy,
                "updated_at": self._global.updated_at,
            },
            "chats": {
                chat_id: {
                    "patience": state.patience,
                    "warmth": state.warmth,
                    "updated_at": state.updated_at,
                }
                for chat_id, state in self._chats.items()
            },
        }
        save_json_atomic(self._path, snapshot)

    def get(self, chat_id: str) -> tuple[_GlobalEmotion, _ChatEmotion]:
        with self._lock:
            self._load()
            return self._global, self._chats.get(chat_id, _ChatEmotion())

    def put(self, chat_id: str, global_state: _GlobalEmotion, chat_state: _ChatEmotion) -> None:
        with self._lock:
            self._load()
            self._global = global_state
            self._chats[chat_id] = chat_state
            self._persist()


_STORE = EmotionStore()


def get_state(
    chat_id: str,
    *,
    rhythm: DailyRhythm | None = None,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Return the decayed emotional state for a chat."""
    active = store or _STORE
    global_state, chat_state = active.get(chat_id)
    baseline = baseline_from_rhythm(rhythm)
    if not global_state.updated_at and not chat_state.updated_at:
        return baseline
    current = EmotionState(
        valence=global_state.valence,
        energy=global_state.energy,
        patience=chat_state.patience,
        warmth=chat_state.warmth,
    )
    return _decayed(current, baseline, global_state.updated_at or chat_state.updated_at, _now(now))


def update_state(
    chat_id: str,
    event: str,
    *,
    rhythm: DailyRhythm | None = None,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Apply one qualitative event to the state and persist it."""
    if event not in _EVENT_DELTAS:
        raise ValueError(f"unknown emotion event: {event!r}")

    active = store or _STORE
    current = get_state(chat_id, rhythm=rhythm, now=now, store=active)
    timestamp = _now(now)
    valence_delta, patience_delta, warmth_delta = _EVENT_DELTAS[event]
    updated = EmotionState(
        valence=_clamp(current.valence + valence_delta, -1.0, 1.0),
        energy=current.energy,
        patience=_clamp(current.patience + patience_delta, 0.0, 1.0),
        warmth=_clamp(current.warmth + warmth_delta, 0.0, 1.0),
    )
    iso = timestamp.isoformat()
    active.put(
        chat_id,
        _GlobalEmotion(valence=updated.valence, energy=updated.energy, updated_at=iso),
        _ChatEmotion(patience=updated.patience, warmth=updated.warmth, updated_at=iso),
    )
    return updated


def render_emotion(state: EmotionState) -> str:
    """Render a neutral state block; expression rules belong to the prompt."""
    return (
        "[Emotional state]\n"
        f"valence: {state.valence:.2f}\n"
        f"energy: {state.energy:.2f}\n"
        f"patience: {state.patience:.2f}\n"
        f"warmth: {state.warmth:.2f}\n\n"
    )


async def get_state_async(
    chat_id: str,
    *,
    rhythm: DailyRhythm | None = None,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Async wrapper for get_state; keeps file I/O off the event loop."""
    return await asyncio.to_thread(get_state, chat_id, rhythm=rhythm, now=now, store=store)


async def update_state_async(
    chat_id: str,
    event: str,
    *,
    rhythm: DailyRhythm | None = None,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Async wrapper for update_state; keeps file I/O off the event loop."""
    return await asyncio.to_thread(update_state, chat_id, event, rhythm=rhythm, now=now, store=store)


def set_state(
    chat_id: str,
    *,
    valence: float,
    energy: float,
    patience: float,
    warmth: float,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Set all four emotional dimensions directly and persist them."""
    timestamp = _now(now)
    updated = EmotionState(
        valence=_clamp(float(valence), -1.0, 1.0),
        energy=_clamp(float(energy), 0.0, 1.0),
        patience=_clamp(float(patience), 0.0, 1.0),
        warmth=_clamp(float(warmth), 0.0, 1.0),
    )
    iso = timestamp.isoformat()
    (store or _STORE).put(
        chat_id,
        _GlobalEmotion(valence=updated.valence, energy=updated.energy, updated_at=iso),
        _ChatEmotion(patience=updated.patience, warmth=updated.warmth, updated_at=iso),
    )
    return updated


async def set_state_async(
    chat_id: str,
    *,
    valence: float,
    energy: float,
    patience: float,
    warmth: float,
    now: datetime | None = None,
    store: EmotionStore | None = None,
) -> EmotionState:
    """Async wrapper for set_state; keeps file I/O off the event loop."""
    return await asyncio.to_thread(
        set_state,
        chat_id,
        valence=valence,
        energy=energy,
        patience=patience,
        warmth=warmth,
        now=now,
        store=store,
    )
