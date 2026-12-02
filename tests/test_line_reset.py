"""Tests for the real LINE /reset purge path."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import keypal.channels.line as line_module
from keypal.channels.line import inbound_cache
from keypal.services import chat_profile, omp_chat
from keypal.services.omp_chat import OmpChatService


class _FakeService:
    def __init__(self) -> None:
        self.purge_session = AsyncMock()
        self.shutdown = AsyncMock()


async def test_reset_chat_services_purges_session_and_caches(monkeypatch) -> None:
    service = _FakeService()
    clear_chat = MagicMock()
    clear_summary = MagicMock()
    monkeypatch.setattr(line_module, "_registry", {"c_chat": service})
    monkeypatch.setattr(line_module, "_last_used", {"c_chat": 1.0})
    monkeypatch.setattr(inbound_cache, "clear_chat", clear_chat)
    monkeypatch.setattr(chat_profile.PROFILE_STORE, "clear_summary", clear_summary)

    await line_module.reset_chat_services("c_chat", purge=True)

    service.purge_session.assert_awaited_once()
    service.shutdown.assert_not_awaited()
    clear_chat.assert_called_once_with("c_chat")
    clear_summary.assert_called_once_with("c_chat")
    assert "c_chat" not in line_module._registry


async def test_reset_chat_services_purges_when_service_was_reaped(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(line_module, "_registry", {})
    monkeypatch.setattr(omp_chat, "OMP_SESSION_ROOT", tmp_path)
    (tmp_path / "line-c_chat-1").mkdir()
    clear_chat = MagicMock()
    monkeypatch.setattr(inbound_cache, "clear_chat", clear_chat)
    monkeypatch.setattr(chat_profile.PROFILE_STORE, "clear_summary", MagicMock())

    await line_module.reset_chat_services("c_chat", purge=True)

    assert not (tmp_path / "line-c_chat-1").exists()
    clear_chat.assert_called_once_with("c_chat")


async def test_reset_chat_services_default_only_shuts_down(monkeypatch) -> None:
    service = _FakeService()
    clear_chat = MagicMock()
    monkeypatch.setattr(line_module, "_registry", {"c_chat": service})
    monkeypatch.setattr(line_module, "_last_used", {"c_chat": 1.0})
    monkeypatch.setattr(inbound_cache, "clear_chat", clear_chat)

    await line_module.reset_chat_services("c_chat")

    service.shutdown.assert_awaited_once()
    service.purge_session.assert_not_awaited()
    clear_chat.assert_not_called()


async def test_purge_session_deletes_only_the_chat_directory(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(omp_chat, "OMP_SESSION_ROOT", tmp_path)
    for name in ["line-c_chat-1", "line-c_chat-2", "line-other_chat-1"]:
        (tmp_path / name).mkdir()
    service = OmpChatService(system_prompt="test", session_prefix="line-c_chat")

    await service.purge_session()

    assert not (tmp_path / "line-c_chat-1").exists()
    assert not (tmp_path / "line-c_chat-2").exists()
    assert (tmp_path / "line-other_chat-1").exists()


def test_clear_summary_keeps_facts(monkeypatch, tmp_path) -> None:
    store = chat_profile.ProfileStore(tmp_path / "profiles.json")
    facts = chat_profile.ChatFacts(chat_id="c_chat", channel="line", chat_type="group")
    profile = store.get_or_create(facts)
    profile.summary = "old context"
    profile.messages_since_summary = 12

    store.clear_summary("c_chat")

    updated = store.get("c_chat")
    assert updated is not None
    assert updated.summary == ""
    assert updated.messages_since_summary == 0
    assert updated.facts == facts
