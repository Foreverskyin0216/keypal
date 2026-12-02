"""Tests for LINE session routing (per-chat in groups, per-DM in 1:1) and
the /reset command path.

These exercise pure-Python helpers so we don't need to spin up the SDK or
linepy network stack.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from keypal.channels.line.handlers import messages as talk_h
from keypal.channels.line.handlers import square_messages as sq_h


@dataclass
class _TalkEventStub:
    text: str = ""
    from_mid: str = "u" + "1" * 32
    to_mid: str = "u" + "1" * 32
    to_type: int = 0
    is_my_message: bool = False


# --- Session-key resolution -------------------------------------------------


def test_dm_session_uses_sender_mid():
    ev = _TalkEventStub(from_mid="u_alice", to_mid="u_alice", to_type=0)
    assert talk_h._session_mid(ev) == "u_alice"


def test_group_session_uses_group_mid():
    """All members of a group share one transcript keyed by the group mid."""
    ev = _TalkEventStub(from_mid="u_alice", to_mid="c_groupX", to_type=2)
    assert talk_h._session_mid(ev) == "c_groupX"


def test_room_session_uses_room_mid():
    ev = _TalkEventStub(from_mid="u_alice", to_mid="r_roomY", to_type=1)
    assert talk_h._session_mid(ev) == "r_roomY"


def test_group_members_collide_on_same_session_key():
    """Alice and Bob in the same group should derive the same user_id hash."""
    a = _TalkEventStub(from_mid="u_alice", to_mid="c_groupX", to_type=2)
    b = _TalkEventStub(from_mid="u_bob", to_mid="c_groupX", to_type=2)
    assert talk_h._mid_to_user_id(talk_h._session_mid(a)) == talk_h._mid_to_user_id(talk_h._session_mid(b))


def test_dm_alice_and_dm_bob_have_distinct_sessions():
    """Two DMs from different users must NOT collide."""
    a = _TalkEventStub(from_mid="u_alice", to_mid="u_alice", to_type=0)
    b = _TalkEventStub(from_mid="u_bob", to_mid="u_bob", to_type=0)
    assert talk_h._mid_to_user_id(talk_h._session_mid(a)) != talk_h._mid_to_user_id(talk_h._session_mid(b))


# --- /reset command detection -----------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("/reset", True),
        ("  /reset  ", True),
        ("/RESET", True),
        ("/Reset", True),
        ("重置對話", True),
        ("重新開始", True),
        ("/reset please", False),
        ("hello /reset", False),
        ("reset", False),
        ("", False),
        ("hello", False),
    ],
)
def test_talk_reset_detection(text, expected):
    assert talk_h._is_reset_command(text) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("/reset", True),
        ("  /Reset  ", True),
        ("重置對話", True),
        ("hi", False),
        ("", False),
    ],
)
def test_square_reset_detection(text, expected):
    assert sq_h._is_reset_command(text) is expected


def test_reset_detection_strips_bot_mention():
    assert talk_h._is_reset_command("@芊鈴 /reset", "芊鈴")
    assert talk_h._is_reset_command("＠芊鈴 重置對話", "芊鈴")
    assert not talk_h._is_reset_command("@芊鈴 /reset extra", "芊鈴")


def test_mid_to_user_id_is_process_stable():
    """Session ids must not depend on Python's per-process hash salt."""
    assert talk_h._mid_to_user_id("c_groupX") == 772492665772417
