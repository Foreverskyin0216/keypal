"""Per-chat cache of recently-seen inbound LINE messages.

Used by the trigger pipeline to resolve `relatedMessageId` on a reply: when
someone @-mentions the bot in a reply, the bot needs to know what was being
quoted (text? image? from whom?) to build a useful prompt for the agent.

The cache stores message *metadata* only — never the bytes. Image / video
bytes are downloaded on demand via `client.base.obs.download_message_data()`
when the trigger pipeline actually needs them. This keeps the cache small.

In-memory only, no persistence: replies referencing pre-restart messages
silently fall through to "I don't remember the original message" mode.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass

# Bound: 50 records per chat, ~500 bytes each → ~25KB/chat. With 1000 chats
# that's 25MB — fine.
_MAX_PER_CHAT = 50
# 1-hour TTL: replies to anything older return cache miss. Tunable.
_TTL_SECONDS = 60 * 60

# {chat_id: deque[InboundRecord]}; deque is FIFO with maxlen so capacity
# eviction is automatic. TTL eviction happens at lookup time.
_CACHE: dict[str, deque[InboundRecord]] = defaultdict(lambda: deque(maxlen=_MAX_PER_CHAT))
# Last message id that triggered a completed agent turn, per chat. The next
# prompt only needs messages after this point; the agent session already has
# the older context.
_LAST_AGENT_MESSAGE: dict[str, str] = {}


@dataclass(frozen=True)
class InboundRecord:
    """Metadata about a message we received, kept for quote-lookup."""

    message_id: str
    sender_mid: str
    content_type: int  # 0=text 1=image 2=video 3=audio 14=file
    text: str  # text body for content_type=0; empty otherwise
    content_metadata: dict
    is_square: bool  # routes downloads to "g2" vs "talk" obs paths
    received_at: float  # epoch seconds
    sender_display_name: str = ""  # Square notification carries this; helps the agent tell people apart


def record_inbound(chat_id: str, record: InboundRecord) -> bool:
    """Append a record unless its message id is already cached.

    Returns False for empty ids and duplicate deliveries, so handlers can
    ignore an event that LINE's long poll replayed.
    """
    if not chat_id or not record.message_id:
        return False
    bucket = _CACHE[chat_id]
    if any(existing.message_id == record.message_id for existing in bucket):
        return False
    bucket.append(record)
    return True


def lookup(chat_id: str, message_id: str) -> InboundRecord | None:
    """Return the cached record for (chat, message_id) if still fresh."""
    if not chat_id or not message_id:
        return None
    bucket = _CACHE.get(chat_id)
    if not bucket:
        return None
    cutoff = time.time() - _TTL_SECONDS
    for record in bucket:
        if record.message_id == message_id:
            if record.received_at < cutoff:
                return None
            return record
    return None


def clear_chat(chat_id: str) -> None:
    """Drop all cached quote context and turn markers for one chat."""
    if not chat_id:
        return
    _CACHE.pop(chat_id, None)
    _LAST_AGENT_MESSAGE.pop(chat_id, None)


def mark_agent_message(chat_id: str, message_id: str) -> None:
    """Remember the last message that completed an agent turn."""
    if chat_id and message_id:
        _LAST_AGENT_MESSAGE[chat_id] = message_id


def last_agent_message_id(chat_id: str) -> str:
    """Return the last completed agent-turn message id for a chat."""
    return _LAST_AGENT_MESSAGE.get(chat_id, "")


def recent_for_chat(chat_id: str, limit: int = 20) -> list[InboundRecord]:
    """Return up to `limit` most-recent fresh records (oldest first, newest last).

    Used to inject untriggered chat history into the agent's prompt so it has
    context on what people said before @-mentioning the bot — and so it can
    reference specific messages by id when reacting. Without this, the agent
    only sees its own triggering message and any explicit quote.
    """
    if not chat_id or limit <= 0:
        return []
    bucket = _CACHE.get(chat_id)
    if not bucket:
        return []
    cutoff = time.time() - _TTL_SECONDS
    fresh = [r for r in bucket if r.received_at >= cutoff]
    return fresh[-limit:]


_RECENT_TEXT_CAP = 200  # per-message snippet length in the prompt prefix
_TRIAGE_COMPACT_TEXT_CAP = 80
_DEFAULT_RECENT_LIMIT = 15


def _render_record(record: InboundRecord, text_cap: int) -> str | None:
    # Prefer display name when available so the agent can tell people apart;
    # fall back to mid (which is opaque but unique).
    sender = str(record.sender_display_name or "").strip() or record.sender_mid
    if record.content_type == 0:
        text = (record.text or "").strip().replace("\n", " ")
        if not text:
            return None
        if len(text) > text_cap:
            text = text[:text_cap] + "…"
        return f"- id={record.message_id} from={sender} text={text}"
    kind = {1: "image", 2: "video", 3: "audio", 7: "sticker", 14: "file"}.get(
        record.content_type, f"type{record.content_type}"
    )
    return f"- id={record.message_id} from={sender} {kind}"


def format_recent_prefix(
    chat_id: str,
    *,
    exclude_message_id: str = "",
    limit: int = _DEFAULT_RECENT_LIMIT,
    since_message_id: str = "",
) -> str:
    """Render recent chat history as a prompt prefix block.

    Output lines look like ``- id=<msg_id> from=<sender> text=<snippet>`` so
    The agent can reference any specific message by id (e.g. when calling
    react_to_message). Excludes the triggering message itself to avoid
    duplicating it with the actual prompt body. Returns "" when there's no
    useful history to show.
    """
    rows = recent_for_chat(chat_id, limit=_MAX_PER_CHAT if since_message_id else limit + 1)
    if since_message_id:
        ids = [record.message_id for record in rows]
        if since_message_id in ids:
            rows = rows[ids.index(since_message_id) + 1 :]
    lines: list[str] = []
    for r in rows:
        if exclude_message_id and r.message_id == exclude_message_id:
            continue
        rendered = _render_record(r, _RECENT_TEXT_CAP)
        if rendered is not None:
            lines.append(rendered)
    if not lines:
        return ""
    # Drop oldest if we accidentally collected limit+1 (because excluded msg
    # wasn't the triggering one).
    lines = lines[-limit:]
    body = "\n".join(lines)
    return (
        "[Recent messages in this chat — newest last. Reference by id when "
        "calling react_to_message or open_thread.]\n"
        f"{body}\n"
        "[End recent messages]\n\n"
    )


def format_triage_recent_prefix(
    chat_id: str,
    *,
    exclude_message_id: str = "",
    full_limit: int = 4,
    compact_limit: int = 8,
) -> str:
    """Render a two-tier recent block for the cheap reply gate.

    The newest ``full_limit`` messages keep the normal snippet cap; older
    messages are shortened to save triage tokens while preserving speakers
    and message ids.
    """
    total = max(0, full_limit) + max(0, compact_limit)
    if total <= 0:
        return ""
    rows = recent_for_chat(chat_id, limit=total + 1)
    if exclude_message_id:
        rows = [record for record in rows if record.message_id != exclude_message_id]
    rows = rows[-total:]
    older_count = max(0, len(rows) - max(0, full_limit))
    lines: list[str] = []
    for index, record in enumerate(rows):
        cap = _TRIAGE_COMPACT_TEXT_CAP if index < older_count else _RECENT_TEXT_CAP
        rendered = _render_record(record, cap)
        if rendered is not None:
            lines.append(rendered)
    if not lines:
        return ""
    body = "\n".join(lines)
    return (
        f"[Recent messages in this chat — newest last; older entries are shortened.]\n{body}\n[End recent messages]\n\n"
    )


def _reset_for_tests() -> None:
    """Clear all cached records. Test helper only."""
    _CACHE.clear()
    _LAST_AGENT_MESSAGE.clear()
