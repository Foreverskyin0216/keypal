"""Tests for the update_chat_profile tool."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from keypal.services import chat_profile
from keypal.services.chat_profile import ChatFacts, ProfileStore
from keypal.tools import server
from keypal.tools.context import ChannelContext


@dataclass
class _TalkEvent:
    from_mid: str = "u_alice"
    to_mid: str = "c_group"
    to_type: int = 2


def _ctx(raw: Any) -> ChannelContext:
    return ChannelContext(channel="line", chat_id="c_group", user_id="u_alice", raw=raw)


def _facts() -> ChatFacts:
    return ChatFacts(
        chat_id="c_group",
        channel="line",
        chat_type="group",
        bot_role="個人助理",
        language="繁體中文",
    )


@pytest.fixture
def store(tmp_path, monkeypatch) -> ProfileStore:
    from keypal.config import settings

    monkeypatch.setattr(settings, "profile_summary_max_chars", 300)
    monkeypatch.setattr(settings, "profile_epoch_messages", 30)
    temp = ProfileStore(tmp_path / "profiles.json")
    temp.get_or_create(_facts())
    monkeypatch.setattr(chat_profile, "PROFILE_STORE", temp)
    yield temp
    server.set_active_ctx(None)


async def test_update_chat_profile_first_update_succeeds(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent()))

    result = await server._update_chat_profile({"summary": "這是這個群組的長期摘要。"})

    assert result.get("is_error") is None
    profile = store.get("c_group")
    assert profile is not None
    assert profile.summary == "這是這個群組的長期摘要。"
    assert profile.version == 2


async def test_update_chat_profile_rejects_second_update_too_early(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent()))
    first = await server._update_chat_profile({"summary": "第一版摘要"})
    assert first.get("is_error") is None

    second = await server._update_chat_profile({"summary": "第二版摘要"})

    assert second.get("is_error") is True
    assert "new messages" in second["content"][0]["text"]


async def test_update_chat_profile_allows_update_after_epoch(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent()))
    await server._update_chat_profile({"summary": "第一版摘要"})
    for _ in range(30):
        store.record_message("c_group")

    result = await server._update_chat_profile({"summary": "第二版摘要"})

    assert result.get("is_error") is None
    assert store.get("c_group").summary == "第二版摘要"  # type: ignore[union-attr]


async def test_update_chat_profile_rejects_too_long(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent()))

    result = await server._update_chat_profile({"summary": "x" * 301})

    assert result.get("is_error") is True
    assert "300 characters" in result["content"][0]["text"]


async def test_update_chat_profile_rejects_empty(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent()))

    result = await server._update_chat_profile({"summary": "   "})

    assert result.get("is_error") is True
    assert "required" in result["content"][0]["text"]


async def test_update_chat_profile_rejects_unknown_chat(store: ProfileStore) -> None:
    server.set_active_ctx(_ctx(_TalkEvent(to_mid="c_other")))

    result = await server._update_chat_profile({"summary": "摘要"})

    assert result.get("is_error") is True
    assert "not found" in result["content"][0]["text"]
