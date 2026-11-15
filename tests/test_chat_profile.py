"""Tests for the auto-derived per-chat profile store."""

from __future__ import annotations

import json

from keypal.services.chat_profile import (
    ChatFacts,
    ProfileStore,
    policy_for_chat_type,
    render_profile,
)


def _facts(**overrides: object) -> ChatFacts:
    data: dict[str, object] = {
        "chat_id": "c_group",
        "channel": "line",
        "chat_type": "group",
        "bot_role": "個人助理",
        "language": "繁體中文",
        "member_count": None,
        "roster_digest": "",
    }
    data.update(overrides)
    return ChatFacts(**data)  # type: ignore[arg-type]


def test_render_profile_omits_unknown_fields_and_member_names(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")
    profile = store.get_or_create(_facts(member_count=None))

    text = render_profile(profile, policy="balanced")

    assert text == ("[Chat profile]\nchannel: line\nchat_type: group\nbot_role: 個人助理\npolicy: balanced\n\n")
    assert "members:" not in text


def test_render_profile_uses_count_only_for_any_group_size(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")
    profile = store.get_or_create(_facts(member_count=127))
    profile.summary = "固定週末爬山；最近在討論合歡山路線。"

    text = render_profile(profile, policy="balanced")

    assert "members: 127" in text
    assert "Alice" not in text
    assert "summary: 固定週末爬山；最近在討論合歡山路線。" in text


def test_render_profile_collapses_summary_whitespace(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")
    profile = store.get_or_create(_facts())
    profile.summary = "line one\nline two"

    text = render_profile(profile, policy="balanced")

    assert "summary: line one line two" in text


def test_profile_store_persists_across_instances(tmp_path) -> None:
    path = tmp_path / "profiles.json"
    first = ProfileStore(path)
    profile = first.get_or_create(_facts())
    ok, _ = first.update_summary("c_group", "这是一个长期摘要。", max_chars=300, epoch_messages=30)
    assert ok is True

    second = ProfileStore(path)
    loaded = second.get("c_group")

    assert loaded is not None
    assert loaded.summary == "这是一个长期摘要。"
    assert loaded.version == profile.version
    assert loaded.facts == profile.facts


def test_update_summary_requires_new_epoch_after_first_update(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")
    store.get_or_create(_facts())

    ok, _ = store.update_summary("c_group", "第一版摘要", max_chars=300, epoch_messages=2)
    assert ok is True

    ok, message = store.update_summary("c_group", "第二版摘要", max_chars=300, epoch_messages=2)
    assert ok is False
    assert "2 new messages" in message

    store.record_message("c_group")
    store.record_message("c_group")

    ok, _ = store.update_summary("c_group", "第二版摘要", max_chars=300, epoch_messages=2)
    assert ok is True


def test_update_summary_rejects_too_long(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")
    store.get_or_create(_facts())

    ok, message = store.update_summary("c_group", "x" * 11, max_chars=10, epoch_messages=30)

    assert ok is False
    assert "10 characters" in message


def test_update_summary_rejects_missing_profile(tmp_path) -> None:
    store = ProfileStore(tmp_path / "profiles.json")

    ok, message = store.update_summary("missing", "summary", max_chars=300, epoch_messages=30)

    assert ok is False
    assert "not found" in message


def test_set_member_stats_stores_count_and_digest_not_names(tmp_path) -> None:
    path = tmp_path / "profiles.json"
    store = ProfileStore(path)
    profile = store.get_or_create(_facts())

    changed = store.set_member_stats("c_group", 127, ["u1", "u2", "u3"])

    assert changed is True
    assert profile.facts.member_count == 127
    assert profile.facts.roster_digest
    assert "u1" not in json.dumps(profile.facts.__dict__, ensure_ascii=False)
    assert "members: 127" in render_profile(profile, policy="balanced")

    # Same roster is a no-op.
    assert store.set_member_stats("c_group", 127, ["u3", "u1", "u2"]) is False


def test_policy_for_chat_type() -> None:
    from keypal.config import settings

    assert policy_for_chat_type("dm") == settings.profile_policy_dm
    assert policy_for_chat_type("group") == settings.profile_policy_group
    assert policy_for_chat_type("room") == settings.profile_policy_group
    assert policy_for_chat_type("square") == settings.profile_policy_square
    assert policy_for_chat_type("thread") == settings.profile_policy_square
    assert policy_for_chat_type("unknown") == "balanced"


def test_corrupt_store_is_ignored(tmp_path) -> None:
    path = tmp_path / "profiles.json"
    path.write_text("{not json", encoding="utf-8")

    store = ProfileStore(path)

    assert store.get("c_group") is None
    assert store.get_or_create(_facts()).facts.chat_id == "c_group"
