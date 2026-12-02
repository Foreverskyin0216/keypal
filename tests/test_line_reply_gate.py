"""Tests for the staged LINE reply gate."""

from __future__ import annotations

import pytest

from keypal.channels.line import reply_gate
from keypal.channels.line.reply_gate import should_reply
from keypal.config import settings
from keypal.services.chat_profile import ChatFacts, ChatProfile
from keypal.services.triage import TriageDecision


class _FakeTriage:
    def __init__(self, reply: bool) -> None:
        self.reply = reply
        self.calls: list[dict] = []

    async def decide(self, **kwargs) -> TriageDecision:
        self.calls.append(kwargs)
        return TriageDecision(self.reply, "model", 1.0 if self.reply else 0.0)


@pytest.fixture(autouse=True)
def _clear_quote_cooldown():
    reply_gate._last_quote_auto.clear()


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
        "chat_id": "c_group",
        "history_chat_id": "c_group",
        "current_message_id": "m1",
        "is_dm": False,
        "profile": profile,
        "new_message": "[Alice]: hello",
        "system_prompt": "PERSONA PROMPT",
    }
    data.update(overrides)
    return data


async def test_dm_always_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)

    result = await should_reply(**_kwargs(_profile("dm"), is_dm=True))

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
    assert call["system_prompt"] == "PERSONA PROMPT"


async def test_balanced_policy_uses_triage_false(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(**_kwargs(_profile()))

    assert result is False
    assert len(fake.calls) == 1


async def test_nickname_is_not_a_keyword_shortcut(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(
        **_kwargs(
            _profile(),
            text="藍色大肥魚",
            new_message="[Alice]: 藍色大肥魚",
        )
    )

    assert result is False
    assert len(fake.calls) == 1
    assert fake.calls[0]["system_prompt"] == "PERSONA PROMPT"


async def test_non_text_and_empty_never_call_triage(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    assert await should_reply(**_kwargs(_profile(), content_type=1)) is False
    assert await should_reply(**_kwargs(_profile(), text="   ")) is False
    assert fake.calls == []


async def test_mention_always_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")
    text = f"@{settings.line_bot_name} hello"

    result = await should_reply(**_kwargs(_profile(), text=text, new_message=f"[Alice]: {text}"))

    assert result is True
    assert fake.calls == []


async def test_proactive_decisions_are_not_hard_cooldown(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    first = await should_reply(**_kwargs(_profile()))
    second = await should_reply(**_kwargs(_profile()))

    assert first is True
    assert second is True
    assert len(fake.calls) == 2


async def test_quote_goes_through_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(**_kwargs(_profile(), quote_prefix="[Replied-to message from Alice]: context\n\n"))

    assert result is False
    assert len(fake.calls) == 1
    assert fake.calls[0]["quote_text"].startswith("[Replied-to message from Alice]")


def test_triage_prompt_is_compact_and_conservative() -> None:
    """The gate should be short and default to silence."""
    from keypal.channels.line import line_triage_prompt

    triage = line_triage_prompt()

    assert "預設不要回" in triage
    assert "send_whale_image" not in triage
    assert "WebSearch" not in triage
    assert len(triage) < 500


async def test_dm_image_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)

    result = await should_reply(**_kwargs(_profile("dm"), is_dm=True, content_type=1, text=""))

    assert result is True
    assert fake.calls == []


async def test_quote_of_bot_passes_without_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")
    quote = f"[Replied-to message from {settings.line_bot_name}]: context\n\n"

    result = await should_reply(**_kwargs(_profile(), quote_prefix=quote))

    assert result is True
    assert fake.calls == []


async def test_quote_of_bot_uses_triage_during_cooldown(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")
    quote = f"[Replied-to message from {settings.line_bot_name}]: context\n\n"

    first = await should_reply(**_kwargs(_profile(), quote_prefix=quote))
    second = await should_reply(**_kwargs(_profile(), quote_prefix=quote))

    assert first is True
    assert second is False
    assert len(fake.calls) == 1
    assert fake.calls[0]["quote_text"] == quote


async def test_quoted_other_sticker_goes_through_triage(monkeypatch) -> None:
    fake = _FakeTriage(False)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(**_kwargs(_profile(), quote_prefix="[Replied-to sticker from Alice]\n\n"))

    assert result is False
    assert len(fake.calls) == 1


async def test_quoted_bot_sticker_stays_silent(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")
    quote = f"[Replied-to sticker from {settings.line_bot_name}]\n\n"

    result = await should_reply(**_kwargs(_profile(), content_type=7, text="", quote_prefix=quote))

    assert result is False
    assert fake.calls == []


async def test_primary_sticker_never_replies(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    assert await should_reply(**_kwargs(_profile(), content_type=7, text="")) is False
    assert fake.calls == []


async def test_sticker_reply_to_bot_stays_silent(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")
    quote = f"[Replied-to message from {settings.line_bot_name}]: context\n\n"

    result = await should_reply(
        **_kwargs(
            _profile(),
            content_type=7,
            text="",
            quote_prefix=quote,
        )
    )

    assert result is False
    assert fake.calls == []


async def test_sticker_reply_to_other_does_not_pass(monkeypatch) -> None:
    fake = _FakeTriage(True)
    monkeypatch.setattr(reply_gate, "_triage", fake)
    monkeypatch.setattr(settings, "profile_policy_group", "balanced")

    result = await should_reply(
        **_kwargs(
            _profile(),
            content_type=7,
            text="",
            quote_prefix="[Replied-to message from Alice]: context\n\n",
        )
    )

    assert result is False
    assert fake.calls == []
