"""Per-chat profile store for the staged reply gate.

A chat profile is a stable, auto-derived "room card": chat type, a short
role line, a member count (never the full roster), and an AI-maintained
summary. It is deliberately not the bot's persona; personality lives in the
channel's system prompt.

The profile is rendered into a deterministic text block. Keep the rendered
order and formatting stable so the block can be reused as a prompt prefix
without cache churn.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from contextlib import suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from keypal.config import settings

logger = logging.getLogger(__name__)

PROFILE_PATH: Path = Path.home() / ".keypal" / "chat_profiles.json"
_FILE_MODE = 0o600
_DIR_MODE = 0o700


@dataclass(frozen=True)
class ChatFacts:
    """Stable facts about one chat. Never contains the full member roster."""

    chat_id: str
    channel: str
    chat_type: str  # dm / group / room / square / thread
    title: str = ""
    bot_role: str = ""
    language: str = ""
    member_count: int | None = None
    roster_digest: str = ""


@dataclass
class ChatProfile:
    """A chat's room card plus its slowly-changing summary."""

    facts: ChatFacts
    summary: str = ""
    version: int = 1
    messages_since_summary: int = 0
    updated_at: str = ""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def policy_for_chat_type(chat_type: str) -> str:
    """Return the global default participation policy for a chat type."""
    if chat_type == "dm":
        return settings.profile_policy_dm
    if chat_type in {"group", "room"}:
        return settings.profile_policy_group
    if chat_type in {"square", "thread"}:
        return settings.profile_policy_square
    return "balanced"


def render_profile(profile: ChatProfile, policy: str | None = None) -> str:
    """Render the stable prompt block for one chat.

    Only fields that are known are emitted. Member names are never included:
    group sizes vary and a full roster would make the block unstable.
    """
    facts = profile.facts
    lines = ["[Chat profile]"]
    if facts.channel:
        lines.append(f"channel: {facts.channel}")
    if facts.chat_type:
        lines.append(f"chat_type: {facts.chat_type}")
    if facts.title:
        lines.append(f"title: {facts.title}")
    if facts.bot_role:
        lines.append(f"bot_role: {facts.bot_role}")
    if facts.member_count is not None:
        lines.append(f"members: {facts.member_count}")
    chosen_policy = policy if policy is not None else policy_for_chat_type(facts.chat_type)
    if chosen_policy:
        lines.append(f"policy: {chosen_policy}")
    if profile.summary:
        lines.append(f"summary: {' '.join(profile.summary.split())}")
    return "\n".join(lines) + "\n\n"


def _profile_to_dict(profile: ChatProfile) -> dict[str, Any]:
    return {
        "facts": asdict(profile.facts),
        "summary": profile.summary,
        "version": profile.version,
        "messages_since_summary": profile.messages_since_summary,
        "updated_at": profile.updated_at,
    }


def _profile_from_dict(chat_id: str, data: object) -> ChatProfile | None:
    if not isinstance(data, dict):
        return None
    facts_data = data.get("facts")
    if not isinstance(facts_data, dict):
        return None

    member_count = facts_data.get("member_count")
    if member_count is not None:
        try:
            member_count = int(member_count)
        except (TypeError, ValueError):
            member_count = None

    facts = ChatFacts(
        chat_id=str(facts_data.get("chat_id") or chat_id),
        channel=str(facts_data.get("channel") or "line"),
        chat_type=str(facts_data.get("chat_type") or "group"),
        title=str(facts_data.get("title") or ""),
        bot_role=str(facts_data.get("bot_role") or ""),
        language=str(facts_data.get("language") or ""),
        member_count=member_count,
        roster_digest=str(facts_data.get("roster_digest") or ""),
    )
    return ChatProfile(
        facts=facts,
        summary=str(data.get("summary") or ""),
        version=max(1, int(data.get("version") or 1)),
        messages_since_summary=max(0, int(data.get("messages_since_summary") or 0)),
        updated_at=str(data.get("updated_at") or _now()),
    )


class ProfileStore:
    """JSON-backed store for per-chat profiles.

    The store is intentionally synchronous: the file is tiny and the handlers
    already use sync file I/O for the inbound cache / bot message tracker.
    `record_message` only mutates memory; facts and summary changes persist.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or PROFILE_PATH
        self._profiles: dict[str, ChatProfile] = {}
        self._loaded = False
        self._lock = Lock()

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self._path.exists():
            return
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("chat profile store at %s is unreadable (%s); ignoring", self._path, e)
            return
        if not isinstance(data, dict):
            logger.warning("chat profile store has wrong shape; ignoring")
            return
        for chat_id, raw in data.items():
            if not isinstance(chat_id, str):
                continue
            profile = _profile_from_dict(chat_id, raw)
            if profile is not None:
                self._profiles[chat_id] = profile

    def _persist(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                self._path.parent.chmod(_DIR_MODE)

            snapshot = {chat_id: _profile_to_dict(profile) for chat_id, profile in self._profiles.items()}
            tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            fd = os.open(tmp_path, flags, _FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self._path)  # atomic on POSIX
            with suppress(OSError):
                os.chmod(self._path, _FILE_MODE)
        except OSError as e:
            logger.warning("Failed to persist chat profiles: %s", e)

    def get(self, chat_id: str) -> ChatProfile | None:
        with self._lock:
            self._load()
            return self._profiles.get(chat_id)

    def get_or_create(self, facts: ChatFacts) -> ChatProfile:
        """Return the chat's profile, creating or refreshing facts as needed."""
        with self._lock:
            self._load()
            existing = self._profiles.get(facts.chat_id)
            if existing is None:
                profile = ChatProfile(facts=facts, updated_at=_now())
                self._profiles[facts.chat_id] = profile
                self._persist()
                return profile

            if existing.facts != facts:
                existing.facts = facts
                existing.updated_at = _now()
                self._persist()
            return existing

    def record_message(self, chat_id: str) -> int:
        """Increment the in-memory epoch counter; returns the new count.

        The counter is intentionally not persisted on every message. A restart
        may reset it, which only delays the next summary update.
        """
        with self._lock:
            self._load()
            profile = self._profiles.get(chat_id)
            if profile is None:
                return 0
            profile.messages_since_summary += 1
            return profile.messages_since_summary

    def update_summary(
        self,
        chat_id: str,
        summary: str,
        *,
        max_chars: int | None = None,
        epoch_messages: int | None = None,
    ) -> tuple[bool, str]:
        """Validate and store a new summary, respecting the epoch cadence."""
        with self._lock:
            self._load()
            profile = self._profiles.get(chat_id)
            if profile is None:
                return False, "chat profile not found"

            clean = " ".join(summary.split())
            if not clean:
                return False, "summary is empty"

            limit = settings.profile_summary_max_chars if max_chars is None else max_chars
            if len(clean) > limit:
                return False, f"summary exceeds {limit} characters"

            minimum = settings.profile_epoch_messages if epoch_messages is None else epoch_messages
            if profile.summary and profile.messages_since_summary < minimum:
                return False, f"need at least {minimum} new messages since the last profile update"

            if clean == profile.summary:
                return False, "summary is unchanged"

            profile.summary = clean
            profile.version += 1
            profile.messages_since_summary = 0
            profile.updated_at = _now()
            self._persist()
            return True, f"profile summary updated (v{profile.version})"

    def set_member_stats(
        self,
        chat_id: str,
        member_count: int,
        member_mids: list[str],
    ) -> bool:
        """Refresh count + roster digest without storing any member names."""
        with self._lock:
            self._load()
            profile = self._profiles.get(chat_id)
            if profile is None:
                return False

            digest = hashlib.sha256("\n".join(sorted(member_mids)).encode()).hexdigest()[:16]
            if profile.facts.member_count == member_count and profile.facts.roster_digest == digest:
                return False

            profile.facts = replace(profile.facts, member_count=member_count, roster_digest=digest)
            profile.updated_at = _now()
            self._persist()
            return True


# Module-level store used by the LINE handlers and tools. Tests can
# monkeypatch this symbol with a temp-path store.
PROFILE_STORE = ProfileStore()
