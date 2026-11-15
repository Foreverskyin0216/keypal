"""Tests for the staged LINE reply gate."""

from __future__ import annotations

import pytest

from keypal.channels.line import inbound_cache, reply_gate, trigger
from keypal.channels.line.reply_gate import should_reply
from keypal.config import settings
from keypal.services.chat_profile import ChatFacts, ChatProfile
from keypal.services.triage import TriageDecision

BOT_MID = "u" + "0" * 32


class _FakeTriage:
    def __init__(self, reply: bool) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    async def decide(self, **kwargs) -> TriageDecision:
        self.calls.append(kwargs)
        return TriageDecision(self.reply, "model", 1.0 if self.reply else 0.0)


def _profile(chat_type: str = "group") -> ChatProfile:
    return ChatProfile(
        facts=ChatFacts(
            chat_id="c_group",
            channel="line",
            chat_type=chat_type,
            bot_role="個人助理",
            language="繁體中文",
        )
    )


def _kwargs(profile: ChatProfile, **overrides) -> dict:
    data = {
        "is_my_message": False,
        "content_type": 0,
        "text": "hello",
        "metadata": {},
        "related_message_id": None,
        "chat_id": "c_group",
        "history_chat_id": "c_group",
        "current_message_id": "m1",
        "is_dm": False,
        "bot_mids": [BOT_MID],
        "bot_name": "香草",
        "profile": profile,
        "new_message": "[Alice]: hello",
    }
    data.update(overrides)
    return data


@pytest.fixture(autouse=True)
def _reset_state(monkeypatch, tmp_path):
    monkeypatch.setattr(trigger, "_PERSIST_PATH", tmp_path / "line_bot_msg_ids.json")
    trigger._reset_for_tests()
    inbound_cache._reset_for_tests()
    yield
    trigger._reset_for_tests()
    inbound_cache._reset_for_tests()


async def test_dm_always_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)

    result = await should_reply(**_kwargs(_profile("dm"), is_dm=True))

    assert result is True
    assert fake.calls == []


async def test_mention_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    metadata = {"MENTION": f'{{"MENTIONEES":[{{"M":"{BOT_MID}"}}]}}'}

    result = await should_reply(**_kwargs(_profile(), metadata=metadata))

    assert result is True
    assert fake.calls == []


async def test_reply_to_bot_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    trigger.record_bot_message("c_group", "BOT-MSG")

    result = await should_reply(**_kwargs(_profile(), related_message_id="BOT-MSG"))

    assert result is True
    assert fake.calls == []


async def test_reserved_policy_skips_triage(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "reserved")

    result = await should_reply(**_kwargs(_profile()))

    assert result is False
    assert fake.calls == []


async def test_always_policy_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "always")

    result = await should_reply(**_kwargs(_profile()))

    assert result is True
    assert fake.calls == []


async def test_balanced_policy_uses_triage_true(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(**_kwargs(_profile()))

    assert result is True
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["chat_id"] == "c_group"
    assert "[Chat profile]" in call["profile_text"]
    assert call["new_message"] == "[Alice]: hello"


async def test_balanced_policy_uses_triage_false(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(**_kwargs(_profile()))

    assert result is False
    assert len(fake.calls) == 1


async def test_non_text_and_empty_never_call_triage(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    assert await should_reply(**_kwargs(_profile(), content_type=1)) is False
    assert await should_reply(**_kwargs(_profile(), text="   ")) is False
    assert fake.calls == []
