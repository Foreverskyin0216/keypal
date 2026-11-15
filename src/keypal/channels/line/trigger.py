"""Decide whether an incoming LINE message should trigger a reply.

Ported (simplified) from the vanilla project's `should_trigger_response`,
extended to cover both Talk (DM/Room/Group) and Square (OpenChat) events.

Trigger rules (same shape for both worlds — only the identity inputs differ):

  - DMs (Talk to_type == 0): always trigger
  - Groups / Rooms / Squares: only when the bot is mentioned (MENTION
    metadata contains a known bot MID, or the bot name appears in the text)
    OR the message replies to one of the bot's own messages
  - Bot's own messages, non-text content, empty text: never trigger

The caller is responsible for resolving:
  - bot_mids: which MIDs identify the bot in this chat (main account MID for
    Talk, per-Square SquareMember MID for Square)
  - related_message_id: the relatedMessageId of the incoming message, already
    extracted from the right thrift layer (TalkMessage.raw IS the inner
    message struct; SquareMessage.raw is an outer wrapper that needs
    unwrapping first — letting the caller resolve this keeps trigger.py free
    of event-shape knowledge)

Reply detection uses an in-memory per-chat bounded deque keyed by chat-id
(to_mid for Talk, square_chat_mid for Square). The whole map is persisted to
~/.keypal/line_bot_msg_ids.json — many chats coexist as separate keys, which
matters because the bot can be in multiple Talk groups AND multiple Squares
at once. After a process restart, replies to bot messages we sent before the
restart are still recognized (within deque maxlen).
"""

from __future__ import annotations

import json
import logging
import os
from collections import defaultdict, deque
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

# Per-chat bounded deque of recent bot-sent message IDs.
_DEQUE_MAXLEN = 200
_BOT_MESSAGE_IDS: dict[str, deque[str]] = defaultdict(lambda: deque(maxlen=_DEQUE_MAXLEN))

# Disk-backed snapshot of the tracker. Same directory and perms as linepy's
# FileStorage so a single 0o700 ~/.keypal/ directory holds all per-account
# state. The path is module-level (not config-driven) because tests
# monkeypatch it; production never needs to override.
_PERSIST_PATH: Path = Path.home() / ".keypal" / "line_bot_msg_ids.json"
_FILE_MODE = 0o600
_DIR_MODE = 0o700


def record_bot_message(chat_id: str, message_id: str) -> None:
    """Record a message we sent so future replies to it are detected."""
    if not chat_id or not message_id:
        return
    _BOT_MESSAGE_IDS[chat_id].append(message_id)
    _persist()


def _is_reply_to_bot(related_message_id: str | None, chat_id: str) -> bool:
    if not related_message_id:
        return False
    return related_message_id in _BOT_MESSAGE_IDS.get(chat_id, ())


def _is_mentioned(metadata: dict, text: str, bot_mids: Iterable[str], bot_name: str | None) -> bool:
    mention = (metadata or {}).get("MENTION", "")
    # MENTION's value is a JSON string from LINE; substring match against
    # full 33-char MIDs is unambiguous in practice.
    if mention:
        for mid in bot_mids:
            if mid and mid in mention:
                return True
    return bool(bot_name and bot_name in (text or ""))


def should_trigger(
    *,
    is_my_message: bool,
    content_type: int,
    text: str,
    metadata: dict,
    related_message_id: str | None,
    chat_id: str,
    is_dm: bool,
    bot_mids: Iterable[str],
    bot_name: str | None = None,
) -> bool:
    """Return True if this message warrants invoking the chat service.

    Keyword-only signature — primitives instead of an event object — so the
    same logic applies cleanly to both TalkMessage and SquareMessage despite
    their different attribute layouts and the sync/async is_my_message
    discrepancy. Callers prepare the inputs (including unwrapping the inner
    message struct for SquareMessage to extract relatedMessageId) and let
    this be the single source of truth on the routing rules.

    Square threads use the same rules as the main chat: only @-mention or
    reply-to-bot fires. The bot is not a default participant in any thread
    it sees — that would be too noisy across multiple Squares.
    """
    if is_my_message:
        return False
    if content_type != 0:
        return False
    if not text or not text.strip():
        return False
    if is_dm:
        return True
    return _is_mentioned(metadata, text, bot_mids, bot_name) or _is_reply_to_bot(related_message_id, chat_id)


# --- Persistence ----------------------------------------------------------


def _load() -> None:
    """Restore the tracker from disk. Idempotent; corrupt data is ignored."""
    if not _PERSIST_PATH.exists():
        return
    try:
        with open(_PERSIST_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("bot msg tracker file at %s is unreadable (%s); ignoring", _PERSIST_PATH, e)
        return
    if not isinstance(data, dict):
        logger.warning("bot msg tracker file has wrong shape; ignoring")
        return

    _BOT_MESSAGE_IDS.clear()
    for chat_id, ids in data.items():
        if not isinstance(chat_id, str) or not isinstance(ids, list):
            continue
        cleaned = [i for i in ids if isinstance(i, str) and i]
        if cleaned:
            _BOT_MESSAGE_IDS[chat_id] = deque(cleaned, maxlen=_DEQUE_MAXLEN)


def _persist() -> None:
    """Atomic write of the full tracker dict to disk.

    Each chat is a separate top-level key, so multiple Talk groups and
    multiple Squares all coexist as siblings in the same file. The atomic
    rename protects against a crash mid-write leaving a half-written file.
    """
    try:
        _PERSIST_PATH.parent.mkdir(parents=True, exist_ok=True)
        with suppress(OSError):
            _PERSIST_PATH.parent.chmod(_DIR_MODE)

        snapshot = {chat_id: list(ids) for chat_id, ids in _BOT_MESSAGE_IDS.items() if ids}
        tmp_path = _PERSIST_PATH.with_suffix(_PERSIST_PATH.suffix + ".tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(tmp_path, flags, _FILE_MODE)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False)
        os.replace(tmp_path, _PERSIST_PATH)  # atomic on POSIX
        with suppress(OSError):
            os.chmod(_PERSIST_PATH, _FILE_MODE)
    except OSError as e:
        logger.warning("Failed to persist bot msg tracker: %s", e)


def _reset_for_tests() -> None:
    """Clear the in-memory tracker AND the on-disk snapshot. Test helper."""
    _BOT_MESSAGE_IDS.clear()
    with suppress(OSError):
        _PERSIST_PATH.unlink(missing_ok=True)


# Auto-load on import so the very first incoming message after a restart
# can already match against pre-restart bot replies.
_load()
