"""Tests for keypal.channels.line.inbound_cache."""

from __future__ import annotations

import time

import pytest

from keypal.channels.line import inbound_cache as ic

CHAT_A = "c" + "a" * 32
CHAT_B = "c" + "b" * 32


def _record(msg_id: str, **overrides) -> ic.InboundRecord:
    defaults = dict(
        message_id=msg_id,
        sender_mid="u" + "0" * 32,
        content_type=0,
        text="hi",
        content_metadata={},
        is_square=False,
        received_at=time.time(),
    )
    defaults.update(overrides)
    return ic.InboundRecord(**defaults)


@pytest.fixture(autouse=True)
def _reset():
    ic._reset_for_tests()
    yield
    ic._reset_for_tests()


def test_round_trip():
    ic.record_inbound(CHAT_A, _record("M-1"))
    found = ic.lookup(CHAT_A, "M-1")
    assert found is not None
    assert found.message_id == "M-1"
    assert found.text == "hi"


def test_lookup_miss_returns_none():
    assert ic.lookup(CHAT_A, "missing") is None
    ic.record_inbound(CHAT_A, _record("M-1"))
    assert ic.lookup(CHAT_A, "M-2") is None


def test_duplicate_message_id_is_ignored():
    assert ic.record_inbound(CHAT_A, _record("M-1", text="first")) is True
    assert ic.record_inbound(CHAT_A, _record("M-1", text="replayed")) is False
    assert ic.lookup(CHAT_A, "M-1").text == "first"


def test_numeric_display_name_is_rendered_as_text():
    ic.record_inbound(CHAT_A, _record("M-1", sender_display_name=123))
    assert "from=123" in ic.format_recent_prefix(CHAT_A)


def test_chat_isolation():
    ic.record_inbound(CHAT_A, _record("M-A"))
    ic.record_inbound(CHAT_B, _record("M-B"))
    assert ic.lookup(CHAT_A, "M-B") is None
    assert ic.lookup(CHAT_B, "M-A") is None
    assert ic.lookup(CHAT_A, "M-A").message_id == "M-A"
    assert ic.lookup(CHAT_B, "M-B").message_id == "M-B"


def test_capacity_eviction_drops_oldest():
    cap = ic._MAX_PER_CHAT
    for i in range(cap + 5):
        ic.record_inbound(CHAT_A, _record(f"M-{i}"))
    # Oldest 5 should be evicted, the rest retained
    assert ic.lookup(CHAT_A, "M-0") is None
    assert ic.lookup(CHAT_A, "M-4") is None
    assert ic.lookup(CHAT_A, "M-5") is not None
    assert ic.lookup(CHAT_A, f"M-{cap + 4}") is not None


def test_ttl_eviction_returns_none_for_stale():
    """A record older than TTL returns None even though it's still in the deque."""
    stale = _record("OLD", received_at=time.time() - ic._TTL_SECONDS - 10)
    fresh = _record("NEW", received_at=time.time())
    ic.record_inbound(CHAT_A, stale)
    ic.record_inbound(CHAT_A, fresh)
    assert ic.lookup(CHAT_A, "OLD") is None
    assert ic.lookup(CHAT_A, "NEW") is not None


def test_record_ignores_empty_inputs():
    ic.record_inbound("", _record("M"))
    ic.record_inbound(CHAT_A, _record(""))
    assert ic.lookup(CHAT_A, "M") is None


def test_image_record_carries_metadata():
    """Image messages store content_metadata so callers can find OBS routing."""
    img = _record(
        "IMG-1",
        content_type=1,
        text="",
        content_metadata={"OID": "obs-id", "FILE_SIZE": "12345"},
    )
    ic.record_inbound(CHAT_A, img)
    found = ic.lookup(CHAT_A, "IMG-1")
    assert found.content_type == 1
    assert found.content_metadata["OID"] == "obs-id"


# --- recent_for_chat / format_recent_prefix ---------------------------------


def test_recent_for_chat_returns_in_order():
    for i in range(5):
        ic.record_inbound(CHAT_A, _record(f"M-{i}"))
    rows = ic.recent_for_chat(CHAT_A, limit=3)
    assert [r.message_id for r in rows] == ["M-2", "M-3", "M-4"]


def test_recent_for_chat_skips_stale():
    stale = _record("OLD", received_at=time.time() - ic._TTL_SECONDS - 1)
    fresh = _record("NEW", received_at=time.time())
    ic.record_inbound(CHAT_A, stale)
    ic.record_inbound(CHAT_A, fresh)
    rows = ic.recent_for_chat(CHAT_A, limit=10)
    assert [r.message_id for r in rows] == ["NEW"]


def test_format_recent_prefix_excludes_triggering_message():
    ic.record_inbound(CHAT_A, _record("M-1", text="first"))
    ic.record_inbound(CHAT_A, _record("M-2", text="second"))
    ic.record_inbound(CHAT_A, _record("M-3", text="third (the @-mention)"))
    text = ic.format_recent_prefix(CHAT_A, exclude_message_id="M-3")
    assert "M-1" in text and "first" in text
    assert "M-2" in text and "second" in text
    assert "M-3" not in text and "third" not in text
    assert "Recent messages" in text  # header present


def test_format_recent_prefix_empty_when_no_history():
    assert ic.format_recent_prefix(CHAT_A) == ""


def test_format_recent_prefix_describes_non_text_kinds():
    ic.record_inbound(CHAT_A, _record("IMG", content_type=1, text=""))
    ic.record_inbound(CHAT_A, _record("STK", content_type=7, text=""))
    ic.record_inbound(CHAT_A, _record("FIL", content_type=14, text=""))
    text = ic.format_recent_prefix(CHAT_A, exclude_message_id="other")
    assert "image" in text
    assert "sticker" in text
    assert "file" in text


def test_format_recent_prefix_truncates_long_text():
    long = "x" * (ic._RECENT_TEXT_CAP + 100)
    ic.record_inbound(CHAT_A, _record("L", text=long))
    text = ic.format_recent_prefix(CHAT_A)
    # The truncated form ends with the ellipsis we add
    assert "…" in text
    # And the full long string isn't preserved
    assert long not in text


def test_triage_prefix_keeps_last_four_full_and_shortens_older_eight():
    for i in range(1, 13):
        ic.record_inbound(CHAT_A, _record(f"M-{i}", text="x" * 150))

    text = ic.format_triage_recent_prefix(CHAT_A, full_limit=4, compact_limit=8)
    body = text.split("]\n", 1)[1].split("\n[End", 1)[0]
    lines = body.splitlines()

    assert len(lines) == 12
    assert all(len(line.split("text=", 1)[1]) == 81 for line in lines[:8])
    assert all(len(line.split("text=", 1)[1]) == 150 for line in lines[8:])


def test_format_recent_prefix_respects_limit():
    for i in range(20):
        ic.record_inbound(CHAT_A, _record(f"M-{i}", text=f"msg{i}"))
    text = ic.format_recent_prefix(CHAT_A, limit=3)
    # Exactly 3 lines (newest 3)
    body_lines = [line for line in text.splitlines() if line.startswith("- id=")]
    assert len(body_lines) == 3
    assert "M-19" in text and "M-18" in text and "M-17" in text
    assert "M-16" not in text


def test_format_recent_prefix_since_last_agent_message():
    for i in range(4):
        ic.record_inbound(CHAT_A, _record(f"M-{i}", text=f"msg{i}"))
    ic.mark_agent_message(CHAT_A, "M-1")
    text = ic.format_recent_prefix(
        CHAT_A,
        exclude_message_id="M-3",
        since_message_id=ic.last_agent_message_id(CHAT_A),
    )
    assert "M-2" in text
    assert "M-1" not in text
    assert "M-0" not in text


def test_format_recent_prefix_since_current_returns_empty():
    ic.record_inbound(CHAT_A, _record("M-1", text="only"))
    ic.mark_agent_message(CHAT_A, "M-1")
    assert (
        ic.format_recent_prefix(
            CHAT_A,
            since_message_id=ic.last_agent_message_id(CHAT_A),
        )
        == ""
    )
