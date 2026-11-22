"""Tests for the LINE /info report."""

from __future__ import annotations

from unittest.mock import AsyncMock

from keypal.channels.line import info
from keypal.services.chat_profile import ChatFacts, ChatProfile
from keypal.services.daily_rhythm import DailyRhythm, RhythmBlock
from keypal.services.emotion import EmotionState


def _profile() -> ChatProfile:
    return ChatProfile(
        facts=ChatFacts(
            chat_id="c_group",
            channel="line",
            chat_type="group",
            bot_role="個人助理",
            language="繁體中文",
        )
    )


def test_is_info_command_accepts_mention() -> None:
    assert info.is_info_command("@芊鈴 /info", "芊鈴", require_mention=True)
    assert info.is_info_command("＠芊鈴 /info", "芊鈴", require_mention=True)
    assert not info.is_info_command("/info", "芊鈴", require_mention=True)
    assert info.is_info_command("/info", "芊鈴", require_mention=False)
    assert not info.is_info_command("@芊鈴 /info extra", "芊鈴", require_mention=True)


async def test_build_info_text_is_plain_bullets(monkeypatch) -> None:
    rhythm = DailyRhythm(
        date="2026-11-22",
        weekday="Saturday",
        mood="focused",
        energy="low",
        availability="high",
        blocks=(RhythmBlock("08:00", "早餐", "high"),),
        notes="普通的一天",
    )
    monkeypatch.setattr(info, "ensure_today_rhythm", AsyncMock(return_value=rhythm))
    monkeypatch.setattr(
        info.emotion,
        "get_state_async",
        AsyncMock(return_value=EmotionState(0.1, 0.3, 0.8, 0.5)),
    )
    monkeypatch.setattr(
        info,
        "_collect_omp_today",
        lambda today, tz: {"calls": 10, "cost": 0.0123, "input": 100, "cache_read": 900, "compactions": 2},
    )
    monkeypatch.setattr(
        info,
        "_collect_logs",
        lambda today: {"errors": 1, "warnings": 3, "triage_true": 2, "triage_false": 8},
    )

    class _Outbox:
        def __init__(self):
            self.calls = []

        async def list(self, **kwargs):
            self.calls.append(kwargs)
            return []

    outbox = _Outbox()
    monkeypatch.setattr(info, "get_outbox", lambda: outbox)

    text = await info.build_info_text("c_group", _profile())

    assert outbox.calls[0]["chat_id"] == "c_group"

    assert "芊鈴今日資訊" in text
    assert "・08:00 早餐（high）" in text
    assert "・Cache Hit Rate 90.0%" in text
    assert "・Error 1" in text
    assert "・Warning 3" in text
    assert "・Compaction 2" in text
    assert "・Triage→主Agent 20.0% (2/10)" in text
    assert "・Cost $0.0123" in text
    assert "**" not in text
    assert "|" not in text
