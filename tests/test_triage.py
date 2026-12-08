"""Tests for the DeepSeek-compatible triage client."""

from __future__ import annotations

from typing import Any

import pytest

from keypal.config import settings
from keypal.services.triage import QUOTE_OF_BOT_SYSTEM_PROMPT, TRIAGE_SYSTEM_PROMPT, TriageService


class _FakeResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._data


class _FakeHTTP:
    def __init__(self, data: dict[str, Any] | None = None, error: Exception | None = None) -> None:
        self.data = data or {}
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def post(self, url: str, json: dict[str, Any], headers: dict[str, str]) -> _FakeResponse:
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.error is not None:
            raise self.error
        return _FakeResponse(self.data)


@pytest.fixture(autouse=True)
def _triage_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "triage_enabled", True)
    monkeypatch.setattr(settings, "triage_api_key", "test-key")
    monkeypatch.setattr(settings, "deepseek_api_key", "")
    monkeypatch.setattr(settings, "triage_base_url", "https://api.deepseek.com")
    monkeypatch.setattr(settings, "triage_model", "deepseek-flash")
    monkeypatch.setattr(settings, "triage_timeout_seconds", 10.0)
    monkeypatch.setattr(settings, "triage_max_tokens", 4)
    monkeypatch.setattr(settings, "triage_temperature", 0.0)
    monkeypatch.setattr(settings, "triage_disable_thinking", True)
    monkeypatch.setattr(settings, "triage_max_calls_per_minute", 12)
    monkeypatch.setattr(settings, "triage_cooldown_seconds", 0)
    monkeypatch.setattr(settings, "triage_recent_full", 4)
    monkeypatch.setattr(settings, "triage_recent_compact", 8)


async def test_triage_true_response_builds_cache_friendly_payload() -> None:
    fake = _FakeHTTP(
        {
            "choices": [{"message": {"content": "true"}}],
            "usage": {"prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 120},
        }
    )
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(
        chat_id="c_group",
        profile_text="[Chat profile]\nchat_type: group\npolicy: balanced\n\n",
        recent_text="[Recent messages]\n- id=m1 from=Alice text=hi\n\n",
        new_message="[Bob]: 這怎麼用？",
    )

    assert decision.reply is True
    assert len(fake.calls) == 1
    call = fake.calls[0]
    assert call["url"] == "https://api.deepseek.com/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer test-key"
    payload = call["json"]
    assert payload["model"] == "deepseek-flash"
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["max_tokens"] == 4
    assert payload["messages"][0]["content"] == TRIAGE_SYSTEM_PROMPT
    user = payload["messages"][1]["content"]
    assert "[Chat profile]" in user
    assert "[Recent messages]" in user
    assert "[New message]\n[Bob]: 這怎麼用？" in user


async def test_triage_uses_persona_system_prompt() -> None:
    fake = _FakeHTTP({"choices": [{"message": {"content": "true"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    await service.decide(
        chat_id="c_group",
        profile_text="profile",
        recent_text="recent",
        new_message="message",
        system_prompt="PERSONA PROMPT",
    )

    system = fake.calls[0]["json"]["messages"][0]["content"]
    assert system.startswith("PERSONA PROMPT")
    assert "default to false" in system
    assert "A quote/reply to the assistant is a positive" in system
    assert "Reply with exactly one word: true or false." in system


async def test_triage_quote_of_bot_adds_positive_bias() -> None:
    fake = _FakeHTTP({"choices": [{"message": {"content": "true"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    await service.decide(
        chat_id="c_group",
        profile_text="profile",
        recent_text="recent",
        quote_text="[Replied-to message from 芊鈴]: context\n\n",
        quote_of_bot=True,
        new_message="[Bob]: 所以你的意思是？",
        system_prompt="PERSONA PROMPT",
    )

    system = fake.calls[0]["json"]["messages"][0]["content"]
    assert system == QUOTE_OF_BOT_SYSTEM_PROMPT
    assert "quotes the assistant's own message" in system
    assert "Reply false only when it is clearly unrelated" in system


async def test_triage_includes_quote_text() -> None:
    fake = _FakeHTTP({"choices": [{"message": {"content": "false"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    await service.decide(
        chat_id="c_group",
        profile_text="profile",
        recent_text="recent",
        quote_text="[Replied-to message from Alice]: original context\n\n",
        new_message="[Bob]: follow-up",
    )

    user = fake.calls[0]["json"]["messages"][1]["content"]
    assert "[Replied-to message from Alice]: original context" in user
    assert user.index("[Replied-to message") < user.index("[New message]")


async def test_triage_false_response() -> None:
    fake = _FakeHTTP({"choices": [{"message": {"content": "false"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(
        chat_id="c_group",
        profile_text="profile",
        recent_text="recent",
        new_message="message",
    )

    assert decision.reply is False


async def test_triage_accepts_true_with_punctuation() -> None:
    fake = _FakeHTTP({"choices": [{"message": {"content": "True."}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is True


async def test_triage_disabled_does_not_call_http(monkeypatch) -> None:
    monkeypatch.setattr(settings, "triage_enabled", False)
    fake = _FakeHTTP({"choices": [{"message": {"content": "true"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is False
    assert decision.reason == "disabled"
    assert fake.calls == []


async def test_triage_without_api_key_is_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "triage_api_key", "")
    fake = _FakeHTTP()
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is False
    assert decision.reason == "disabled"
    assert fake.calls == []


async def test_triage_malformed_response_fails_closed() -> None:
    fake = _FakeHTTP({"choices": []})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is False
    assert decision.reason == "malformed"


async def test_triage_http_error_fails_closed() -> None:
    fake = _FakeHTTP(error=RuntimeError("network down"))
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is False
    assert decision.reason == "error"


async def test_triage_rate_limit(monkeypatch) -> None:
    monkeypatch.setattr(settings, "triage_max_calls_per_minute", 1)
    fake = _FakeHTTP({"choices": [{"message": {"content": "false"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")
    decision = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert decision.reply is False
    assert decision.reason == "rate_limit"
    assert len(fake.calls) == 1


async def test_triage_cooldown_after_positive(monkeypatch) -> None:
    monkeypatch.setattr(settings, "triage_cooldown_seconds", 60)
    fake = _FakeHTTP({"choices": [{"message": {"content": "true"}}]})
    service = TriageService(http_client=fake)  # type: ignore[arg-type]

    first = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")
    second = await service.decide(chat_id="c", profile_text="p", recent_text="r", new_message="m")

    assert first.reply is True
    assert second.reply is False
    assert second.reason == "cooldown"
    assert len(fake.calls) == 1
