"""Tests for the LINE trigger gate (channels/line/trigger.py).

After the Square refactor `should_trigger` takes primitive keyword args (not
an event object), so each test prepares the inputs explicitly. This keeps the
trigger module decoupled from the linepy event class hierarchy.
"""

from __future__ import annotations

import pytest

from keypal.channels.line import trigger as t

BOT_MID = "u" + "0" * 32  # 33-char user MID
SQUARE_MEMBER_MID_A = "p" + "a" * 32
SQUARE_MEMBER_MID_B = "p" + "b" * 32
USER_MID = "u" + "1" * 32
GROUP_MID = "c" + "2" * 32
SQUARE_CHAT_MID_A = "m" + "a" * 32
SQUARE_CHAT_MID_B = "m" + "b" * 32


def _talk_inputs(
    *,
    text="hi",
    is_my=False,
    content_type=0,
    metadata=None,
    related_message_id=None,
    chat_id=USER_MID,
    is_dm=True,
    bot_mids=(BOT_MID,),
    bot_name=None,
):
    return dict(
        is_my_message=is_my,
        content_type=content_type,
        text=text,
        metadata=metadata or {},
        related_message_id=related_message_id,
        chat_id=chat_id,
        is_dm=is_dm,
        bot_mids=list(bot_mids),
        bot_name=bot_name,
    )


@pytest.fixture(autouse=True)
def _reset_tracker(monkeypatch, tmp_path):
    """Redirect tracker persistence away from ~/.keypal/ for every test, and
    start each test with a clean slate (memory + disk)."""
    monkeypatch.setattr(t, "_PERSIST_PATH", tmp_path / "line_bot_msg_ids.json")
    t._reset_for_tests()
    yield
    t._reset_for_tests()


# --- Skip cases ---------------------------------------------------------


def test_skip_bot_own_message():
    assert t.should_trigger(**_talk_inputs(is_my=True)) is False


def test_skip_non_text_content():
    assert t.should_trigger(**_talk_inputs(content_type=1)) is False  # IMAGE


def test_skip_empty_text():
    assert t.should_trigger(**_talk_inputs(text="   ")) is False


# --- DM behavior --------------------------------------------------------


def test_dm_always_triggers():
    assert t.should_trigger(**_talk_inputs(is_dm=True)) is True


# --- Group: mention -----------------------------------------------------


def test_group_no_mention_no_reply_skipped():
    inputs = _talk_inputs(text="random chat", is_dm=False, chat_id=GROUP_MID)
    assert t.should_trigger(**inputs) is False


def test_group_mention_via_metadata_triggers():
    inputs = _talk_inputs(
        text="hey @someone please",
        is_dm=False,
        chat_id=GROUP_MID,
        metadata={"MENTION": f'{{"MENTIONEES":[{{"M":"{BOT_MID}"}}]}}'},
    )
    assert t.should_trigger(**inputs) is True


def test_group_mention_via_name_in_text_triggers():
    inputs = _talk_inputs(
        text="@Botty are you there",
        is_dm=False,
        chat_id=GROUP_MID,
        bot_name="Botty",
    )
    assert t.should_trigger(**inputs) is True


def test_group_metadata_mention_for_other_user_skipped():
    other = "u" + "9" * 32
    inputs = _talk_inputs(
        text="hey",
        is_dm=False,
        chat_id=GROUP_MID,
        metadata={"MENTION": f'{{"MENTIONEES":[{{"M":"{other}"}}]}}'},
    )
    assert t.should_trigger(**inputs) is False


# --- Group: reply -------------------------------------------------------


def test_group_reply_to_bot_triggers():
    bot_msg_id = "BOT-MSG-1"
    t.record_bot_message(GROUP_MID, bot_msg_id)
    inputs = _talk_inputs(
        text="thanks",
        is_dm=False,
        chat_id=GROUP_MID,
        related_message_id=bot_msg_id,
    )
    assert t.should_trigger(**inputs) is True


def test_group_reply_to_unknown_message_skipped():
    inputs = _talk_inputs(
        text="thanks",
        is_dm=False,
        chat_id=GROUP_MID,
        related_message_id="UNRELATED-ID",
    )
    assert t.should_trigger(**inputs) is False


def test_reply_tracker_isolates_chats():
    other_chat = "c" + "9" * 32
    t.record_bot_message(GROUP_MID, "MSG-A")
    inputs = _talk_inputs(
        text="thanks",
        is_dm=False,
        chat_id=other_chat,
        related_message_id="MSG-A",
    )
    assert t.should_trigger(**inputs) is False


def test_record_bot_message_ignores_empty_inputs():
    t.record_bot_message("", "msg")
    t.record_bot_message(GROUP_MID, "")
    inputs = _talk_inputs(
        text="x",
        is_dm=False,
        chat_id=GROUP_MID,
        related_message_id="",
    )
    assert t.should_trigger(**inputs) is False


def test_tracker_eviction_drops_old_ids():
    for i in range(201):
        t.record_bot_message(GROUP_MID, f"MSG-{i}")
    inputs1 = _talk_inputs(
        text="reply",
        is_dm=False,
        chat_id=GROUP_MID,
        related_message_id="MSG-0",
    )
    assert t.should_trigger(**inputs1) is False
    inputs2 = _talk_inputs(
        text="reply",
        is_dm=False,
        chat_id=GROUP_MID,
        related_message_id="MSG-200",
    )
    assert t.should_trigger(**inputs2) is True


# --- Square: per-square SquareMember mid identity -----------------------


def test_square_mention_uses_per_chat_member_mid():
    """SquareMember A's MID must match in Square A; Square B's must not match A's."""
    # Mention metadata in Square A names the bot's SquareMember-A MID
    metadata_a = {"MENTION": f'{{"MENTIONEES":[{{"M":"{SQUARE_MEMBER_MID_A}"}}]}}'}

    inputs_a = dict(
        is_my_message=False,
        content_type=0,
        text="hey",
        metadata=metadata_a,
        related_message_id=None,
        chat_id=SQUARE_CHAT_MID_A,
        is_dm=False,
        bot_mids=[SQUARE_MEMBER_MID_A],
        bot_name=None,
    )
    assert t.should_trigger(**inputs_a) is True

    # Same metadata, but caller resolves bot_mids for square B → no match
    inputs_b = inputs_a | {
        "chat_id": SQUARE_CHAT_MID_B,
        "bot_mids": [SQUARE_MEMBER_MID_B],
    }
    assert t.should_trigger(**inputs_b) is False


def test_square_reply_keyed_by_square_chat_mid():
    """Reply tracker uses square_chat_mid as key, isolating different Squares."""
    t.record_bot_message(SQUARE_CHAT_MID_A, "BOT-IN-A")
    inputs_a = dict(
        is_my_message=False,
        content_type=0,
        text="thanks",
        metadata={},
        related_message_id="BOT-IN-A",
        chat_id=SQUARE_CHAT_MID_A,
        is_dm=False,
        bot_mids=[SQUARE_MEMBER_MID_A],
        bot_name=None,
    )
    assert t.should_trigger(**inputs_a) is True

    # Replying with the same id from a different square: no match
    inputs_b = inputs_a | {"chat_id": SQUARE_CHAT_MID_B}
    assert t.should_trigger(**inputs_b) is False


def test_square_no_bot_mid_known_yet_skipped():
    """First message in a Square before linepy populates the cache: bot_mids=[]
    means MENTION can never match. Reply-track also empty → no trigger."""
    metadata = {"MENTION": f'{{"M":"{SQUARE_MEMBER_MID_A}"}}'}
    inputs = dict(
        is_my_message=False,
        content_type=0,
        text="anyone here?",
        metadata=metadata,
        related_message_id=None,
        chat_id=SQUARE_CHAT_MID_A,
        is_dm=False,
        bot_mids=[],
        bot_name=None,
    )
    assert t.should_trigger(**inputs) is False


def test_multiple_bot_mids_any_match_wins():
    """Caller may pass multiple known MIDs (e.g., main account + per-square);
    a hit on any one triggers."""
    metadata = {"MENTION": f'{{"M":"{SQUARE_MEMBER_MID_A}"}}'}
    inputs = dict(
        is_my_message=False,
        content_type=0,
        text="x",
        metadata=metadata,
        related_message_id=None,
        chat_id=GROUP_MID,
        is_dm=False,
        bot_mids=[BOT_MID, SQUARE_MEMBER_MID_A],
        bot_name=None,
    )
    assert t.should_trigger(**inputs) is True


# --- Square handler integration: relatedMessageId must come from inner ----


def test_square_handler_unwraps_outer_to_find_related_message_id():
    """Regression: SquareMessage.raw is an OUTER wrapper; relatedMessageId
    lives at field 21 of the INNER message (raw[1]). Earlier code passed
    event.raw straight to trigger and looked at outer.field21 (always None),
    so reply-to-bot in Square chats silently never triggered. Verify the
    handler's _inner_message helper unwraps correctly.
    """
    from keypal.channels.line.handlers.square_messages import _inner_message

    # Real LINE shape: outer wrapper where field 1 / "message" holds the
    # inner Message struct that itself contains relatedMessageId at field 21.
    outer_with_int_keys = {1: {21: "BOT-MSG-ID", 4: "MSG-1"}}
    outer_with_str_keys = {"message": {"relatedMessageId": "BOT-MSG-ID"}}

    inner_int = _inner_message(outer_with_int_keys)
    assert inner_int.get(21) == "BOT-MSG-ID"

    inner_str = _inner_message(outer_with_str_keys)
    assert inner_str.get("relatedMessageId") == "BOT-MSG-ID"

    # Already-unwrapped (defensive: should still work)
    inner_direct = _inner_message({21: "BOT-MSG-ID"})
    assert inner_direct.get(21) == "BOT-MSG-ID"


# --- Persistence: multi-chat round-trip across restarts -------------------


def _simulate_restart() -> None:
    """Drop in-memory state and re-load from disk, as if the process restarted."""
    t._BOT_MESSAGE_IDS.clear()
    t._load()


def test_persist_round_trip_across_many_chats():
    """A realistic mix: one DM, two Talk groups, two Squares — all in the
    same file as separate keys, all restored on load."""
    talk_dm = "u" + "1" * 32
    talk_group_a = "c" + "a" * 32
    talk_group_b = "c" + "b" * 32
    square_chat_a = "m" + "a" * 32
    square_chat_b = "m" + "b" * 32

    t.record_bot_message(talk_dm, "DM-1")
    t.record_bot_message(talk_dm, "DM-2")
    t.record_bot_message(talk_group_a, "GA-1")
    t.record_bot_message(talk_group_b, "GB-1")
    t.record_bot_message(talk_group_b, "GB-2")
    t.record_bot_message(square_chat_a, "SA-1")
    t.record_bot_message(square_chat_b, "SB-1")
    t.record_bot_message(square_chat_b, "SB-2")
    t.record_bot_message(square_chat_b, "SB-3")

    assert t._PERSIST_PATH.exists()

    _simulate_restart()

    assert list(t._BOT_MESSAGE_IDS[talk_dm]) == ["DM-1", "DM-2"]
    assert list(t._BOT_MESSAGE_IDS[talk_group_a]) == ["GA-1"]
    assert list(t._BOT_MESSAGE_IDS[talk_group_b]) == ["GB-1", "GB-2"]
    assert list(t._BOT_MESSAGE_IDS[square_chat_a]) == ["SA-1"]
    assert list(t._BOT_MESSAGE_IDS[square_chat_b]) == ["SB-1", "SB-2", "SB-3"]


def test_persist_chat_isolation_across_restart():
    """After restart, replying to chat-A's bot msg from chat-B must still miss."""
    chat_a = "c" + "a" * 32
    chat_b = "c" + "b" * 32
    t.record_bot_message(chat_a, "BOT-IN-A")

    _simulate_restart()

    inputs_b = dict(
        is_my_message=False,
        content_type=0,
        text="thanks",
        metadata={},
        related_message_id="BOT-IN-A",
        chat_id=chat_b,
        is_dm=False,
        bot_mids=["doesnt-matter"],
        bot_name=None,
    )
    assert t.should_trigger(**inputs_b) is False

    # And replying within chat-A still triggers
    inputs_a = inputs_b | {"chat_id": chat_a}
    assert t.should_trigger(**inputs_a) is True


def test_persist_deque_maxlen_enforced_on_load():
    chat = "c" + "x" * 32
    # Write more than maxlen entries; persist file holds them all
    for i in range(t._DEQUE_MAXLEN + 50):
        t.record_bot_message(chat, f"M-{i}")

    _simulate_restart()

    # The deque after load is bounded; oldest 50 evicted
    restored = list(t._BOT_MESSAGE_IDS[chat])
    assert len(restored) == t._DEQUE_MAXLEN
    assert restored[0] == "M-50"
    assert restored[-1] == f"M-{t._DEQUE_MAXLEN + 49}"


def test_persist_corrupt_file_ignored():
    t._PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    t._PERSIST_PATH.write_text("not valid json {{{")
    # Should not raise; tracker simply stays empty
    _simulate_restart()
    assert dict(t._BOT_MESSAGE_IDS) == {}


def test_persist_wrong_shape_ignored():
    """If someone hand-edits the file to a list (wrong top-level), ignore."""
    t._PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    t._PERSIST_PATH.write_text('["not", "a", "dict"]')
    _simulate_restart()
    assert dict(t._BOT_MESSAGE_IDS) == {}


def test_persist_skips_garbage_entries_within_dict():
    """Mixed valid/garbage entries — keep the valid ones, drop the rest."""
    t._PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    import json as _json

    payload = {
        "good-chat": ["A", "B"],
        "bad-chat-1": "not-a-list",
        "bad-chat-2": [1, 2, 3],  # numbers are dropped
        "bad-chat-3": ["", "", "valid"],  # empty strings dropped
    }
    t._PERSIST_PATH.write_text(_json.dumps(payload))
    _simulate_restart()
    assert list(t._BOT_MESSAGE_IDS["good-chat"]) == ["A", "B"]
    assert "bad-chat-1" not in t._BOT_MESSAGE_IDS
    assert "bad-chat-2" not in t._BOT_MESSAGE_IDS
    assert list(t._BOT_MESSAGE_IDS["bad-chat-3"]) == ["valid"]


def test_persist_file_perms_0600():
    chat = "c" + "y" * 32
    t.record_bot_message(chat, "M")
    import stat as _stat

    mode = _stat.S_IMODE(t._PERSIST_PATH.stat().st_mode)
    assert mode == 0o600


def test_persist_missing_file_no_op():
    """Fresh install: file does not exist, _load() must be a no-op."""
    assert not t._PERSIST_PATH.exists()
    _simulate_restart()
    assert dict(t._BOT_MESSAGE_IDS) == {}
