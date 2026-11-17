"""Tests for the update_emotion tool."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from keypal.services import emotion
from keypal.tools import server
from keypal.tools.context import ChannelContext


@dataclass
class _TalkEvent:
    from_mid: str = "u_alice"
    to_mid: str = "c_group"
    to_type: int = 2


@pytest.fixture
def store(tmp_path, monkeypatch) -> emotion.EmotionStore:
    temp = emotion.EmotionStore(tmp_path / "emotion.json")
    monkeypatch.setattr(emotion, "_STORE", temp)
    yield temp
    server.set_active_ctx(None)


def _ctx() -> ChannelContext:
    return ChannelContext(channel="line", chat_id="c_group", user_id="u_alice", raw=_TalkEvent())


async def test_update_emotion_applies_event(store: emotion.EmotionStore) -> None:
    server.set_active_ctx(_ctx())

    result = await server._update_emotion({"event": "rudeness"})

    assert result.get("is_error") is None
    state = emotion.get_state("c_group", store=store)
    assert state.patience < 0.6 + 1e-9
    assert "patience=" in result["content"][0]["text"]


async def test_update_emotion_rejects_unknown_event(store: emotion.EmotionStore) -> None:
    server.set_active_ctx(_ctx())

    result = await server._update_emotion({"event": "not_an_event"})

    assert result.get("is_error") is True
    assert "event must be one of" in result["content"][0]["text"]


async def test_update_emotion_rejects_empty_event(store: emotion.EmotionStore) -> None:
    server.set_active_ctx(_ctx())

    result = await server._update_emotion({"event": "   "})

    assert result.get("is_error") is True
    assert "event must be one of" in result["content"][0]["text"]
