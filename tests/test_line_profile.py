"""Tests for LINE profile adapters (no network, no store writes)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from keypal.channels.line.profile import (
    facts_from_square,
    facts_from_talk,
    profile_id_from_ctx,
    profile_prefix,
    square_profile_id,
    talk_profile_id,
)
from keypal.services.chat_profile import ChatFacts, ChatProfile


@dataclass
class _TalkEvent:
    from_mid: str
    to_mid: str
    to_type: int


@dataclass
class _SquareEvent:
    square_chat_mid: str


@dataclass
class _Ctx:
    chat_id: str
    raw: Any = None
    channel: str = "line"
    user_id: str = "u_user"


def test_talk_dm_profile_key_uses_sender() -> None:
    event = _TalkEvent(from_mid="u_alice", to_mid="u_bot", to_type=0)

    assert talk_profile_id(event) == "u_alice"
    assert facts_from_talk(event).chat_id == "u_alice"
    assert facts_from_talk(event).chat_type == "dm"


def test_talk_group_and_room_profile_key_uses_chat_mid() -> None:
    group = _TalkEvent(from_mid="u_alice", to_mid="c_group", to_type=2)
    room = _TalkEvent(from_mid="u_alice", to_mid="r_room", to_type=1)

    assert talk_profile_id(group) == "c_group"
    assert facts_from_talk(group).chat_type == "group"
    assert talk_profile_id(room) == "r_room"
    assert facts_from_talk(room).chat_type == "room"


def test_square_profile_key_and_type() -> None:
    event = _SquareEvent(square_chat_mid="m_square")

    assert square_profile_id(event) == "m_square"
    assert facts_from_square(event).chat_id == "m_square"
    assert facts_from_square(event).chat_type == "square"


def test_profile_id_from_ctx_prefers_square_chat_mid() -> None:
    ctx = _Ctx(chat_id="fallback", raw=_SquareEvent(square_chat_mid="m_square"))

    assert profile_id_from_ctx(ctx) == "m_square"  # type: ignore[arg-type]


def test_profile_id_from_ctx_uses_sender_for_talk_dm() -> None:
    ctx = _Ctx(chat_id="u_bot", raw=_TalkEvent(from_mid="u_alice", to_mid="u_bot", to_type=0))

    assert profile_id_from_ctx(ctx) == "u_alice"  # type: ignore[arg-type]


def test_profile_id_from_ctx_uses_chat_mid_for_talk_group() -> None:
    ctx = _Ctx(chat_id="c_group", raw=_TalkEvent(from_mid="u_alice", to_mid="c_group", to_type=2))

    assert profile_id_from_ctx(ctx) == "c_group"  # type: ignore[arg-type]


def test_profile_prefix_renders_stable_block() -> None:
    profile = ChatProfile(
        facts=ChatFacts(
            chat_id="c_group",
            channel="line",
            chat_type="group",
            bot_role="個人助理",
            language="繁體中文",
            member_count=127,
        ),
        summary="固定週末爬山。",
    )

    text = profile_prefix(profile)

    from keypal.config import settings

    assert text.startswith("[Chat profile]\n")
    assert "members: 127" in text
    assert f"policy: {settings.profile_policy_group}" in text
    assert "summary: 固定週末爬山。" in text
