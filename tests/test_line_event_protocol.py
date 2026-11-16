"""Tests for typed LINE event detection."""

from __future__ import annotations

from keypal.channels.line.events import LineEvent, TalkEvent
from keypal.channels.line.proactive import ProactiveLineEvent
from keypal.tools.server import _is_square


def _proactive(*, is_square: bool) -> ProactiveLineEvent:
    return ProactiveLineEvent(
        None,
        chat_mid="m_chat" if is_square else "c_group",
        user_mid="u_user",
        is_square=is_square,
        to_type=0 if is_square else 2,
        to_mid="m_chat" if is_square else "c_group",
    )


def test_proactive_talk_is_not_square() -> None:
    event = _proactive(is_square=False)
    assert _is_square(event) is False


def test_proactive_square_is_square() -> None:
    event = _proactive(is_square=True)
    assert _is_square(event) is True


def test_proactive_event_matches_line_protocols() -> None:
    event = _proactive(is_square=False)
    assert isinstance(event, LineEvent)
    assert isinstance(event, TalkEvent)
