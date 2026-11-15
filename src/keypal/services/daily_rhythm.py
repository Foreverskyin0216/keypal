"""Daily life rhythm for the LINE bot.

One rhythm is generated per local day, stored, and injected as a stable
prompt block. The block changes once per day; the current time is appended
separately so it does not invalidate the cached prefix every turn.

Most days are ordinary. A deterministic date-based roll occasionally marks a
day as dramatic, which asks the generator for one notable but plausible
event.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import re
import weakref
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from keypal.config import settings

logger = logging.getLogger(__name__)

RHYTHM_PATH: Path = Path.home() / ".keypal" / "daily_rhythm.json"
_FILE_MODE = 0o600
_DIR_MODE = 0o700
_TIME_RE = re.compile(r"^\d{2}:\d{2}$")
_AVAILABILITY = {"low", "medium", "high"}

RHYTHM_SYSTEM_PROMPT = """\
You generate a plausible daily rhythm for a personal assistant character.
Return only a JSON object with this shape:
{
  "mood": "calm",
  "energy": "low|medium|high",
  "availability": "low|mixed|high",
  "blocks": [
    {"time": "08:00", "activity": "早餐與整理房間", "availability": "low"}
  ],
  "notes": "one short sentence"
}

Rules:
- 5 to 8 blocks, chronological, from morning through night.
- Most days are ordinary. If the user prompt says dramatic=true, include
  exactly one notable but plausible event; otherwise keep the day ordinary.
- No violence, illegal activity, medical emergencies, or real personal data.
- Activities should fit a personal assistant's everyday life, not a fantasy epic.
- notes must be one short sentence.
"""

_MORNING = (
    "早餐與整理房間",
    "晨跑與沖澡",
    "泡茶與澆花",
    "簡單打掃",
    "烤麵包與煮咖啡",
)
_MIDDAY = (
    "採買與備料",
    "閱讀與做筆記",
    "處理家務",
    "寫點東西",
    "整理櫃子",
    "去市場走走",
)
_AFTERNOON = (
    "散步與喝咖啡",
    "拜訪朋友",
    "處理雜事",
    "在公園坐一下",
    "整理照片",
    "睡個午覺",
)
_EVENING = (
    "晚餐與散步",
    "看書與放鬆",
    "聽音樂",
    "追劇",
    "早點休息",
    "整理明天的東西",
)
_DRAMATIC = (
    "臨時被朋友拉去幫忙搬家",
    "家裡水管突然漏水，等師傅來修",
    "在路邊撿到一隻小貓，帶去獸醫",
    "突然停電，點蠟燭度過一個晚上",
    "臨時被叫去參加一場聚會",
    "遇到很久沒見的朋友，聊到忘了時間",
    "臨時幫忙照顧鄰居的小孩",
    "發現冰箱壞了，臨時去買冰塊",
)
_MOODS = ("calm", "cheerful", "tired", "focused", "restless")


@dataclass(frozen=True)
class RhythmBlock:
    time: str
    activity: str
    availability: str


@dataclass(frozen=True)
class DailyRhythm:
    date: str
    weekday: str
    mood: str
    energy: str
    availability: str
    blocks: tuple[RhythmBlock, ...]
    notes: str = ""
    source: str = "fallback"


def _local_now(now: datetime | None = None) -> datetime:
    try:
        tz = ZoneInfo(settings.rhythm_timezone)
    except Exception:
        tz = UTC
    base = now or datetime.now(UTC)
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return base.astimezone(tz)


def current_time_label(now: datetime | None = None) -> str:
    return _local_now(now).strftime("%H:%M")


def is_dramatic(date_str: str) -> bool:
    """Deterministic per-day drama roll; 0 disables, 100 always enables."""
    percent = max(0, min(100, settings.rhythm_drama_percent))
    digest = hashlib.sha256(date_str.encode()).digest()
    return digest[0] % 100 < percent


def generate_fallback(date_str: str, weekday: str, *, dramatic: bool) -> DailyRhythm:
    """Build a varied local timeline when the AI endpoint is unavailable."""
    rng = random.Random(f"{date_str}:{weekday}")
    slots = (
        ("08:00", _MORNING),
        ("10:30", _MIDDAY),
        ("13:30", _MIDDAY),
        ("16:00", _AFTERNOON),
        ("19:00", _EVENING),
        ("21:00", _EVENING),
    )
    count = rng.randint(5, len(slots))
    blocks = [
        RhythmBlock(
            time=slot_time,
            activity=rng.choice(pool),
            availability=rng.choice(("low", "medium", "high")),
        )
        for slot_time, pool in slots[:count]
    ]
    if dramatic and len(blocks) > 1:
        index = rng.randrange(1, len(blocks))
        blocks[index] = RhythmBlock(
            time=blocks[index].time,
            activity=rng.choice(_DRAMATIC),
            availability="low",
        )
    return DailyRhythm(
        date=date_str,
        weekday=weekday,
        mood=rng.choice(_MOODS),
        energy=rng.choice(("low", "medium", "high")),
        availability=rng.choice(("low", "mixed", "high")),
        blocks=tuple(blocks),
        notes="今天行程比較臨時。" if dramatic else "今天節奏和平常差不多。",
        source="fallback",
    )


def _parse_ai_rhythm(text: str, date_str: str, weekday: str) -> DailyRhythm | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines)

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    raw_blocks = data.get("blocks")
    if not isinstance(raw_blocks, list) or not 4 <= len(raw_blocks) <= 8:
        return None

    blocks: list[RhythmBlock] = []
    for raw in raw_blocks:
        if not isinstance(raw, dict):
            return None
        time_value = raw.get("time")
        activity = raw.get("activity")
        availability = raw.get("availability")
        if not isinstance(time_value, str) or not _TIME_RE.match(time_value):
            return None
        if not isinstance(activity, str) or not activity.strip():
            return None
        if availability not in _AVAILABILITY:
            return None
        blocks.append(
            RhythmBlock(
                time=time_value,
                activity=activity.strip()[:80],
                availability=str(availability),
            )
        )

    blocks.sort(key=lambda block: block.time)
    mood = str(data.get("mood") or "calm").strip()[:40]
    energy = str(data.get("energy") or "medium").strip().lower()
    if energy not in _AVAILABILITY:
        energy = "medium"
    availability = str(data.get("availability") or "mixed").strip().lower()
    if availability not in {"low", "mixed", "high"}:
        availability = "mixed"
    notes = str(data.get("notes") or "").strip()[:160]

    return DailyRhythm(
        date=date_str,
        weekday=weekday,
        mood=mood,
        energy=energy,
        availability=availability,
        blocks=tuple(blocks),
        notes=notes,
        source="ai",
    )


def _rhythm_to_dict(rhythm: DailyRhythm) -> dict[str, Any]:
    return asdict(rhythm)


def _rhythm_from_dict(data: object) -> DailyRhythm | None:
    if not isinstance(data, dict):
        return None
    raw_blocks = data.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        return None
    blocks: list[RhythmBlock] = []
    for raw in raw_blocks:
        if not isinstance(raw, dict):
            return None
        time_value = str(raw.get("time") or "")
        activity = str(raw.get("activity") or "")
        availability = str(raw.get("availability") or "medium")
        if not _TIME_RE.match(time_value) or not activity:
            return None
        if availability not in _AVAILABILITY:
            availability = "medium"
        blocks.append(RhythmBlock(time_value, activity, availability))
    return DailyRhythm(
        date=str(data.get("date") or ""),
        weekday=str(data.get("weekday") or ""),
        mood=str(data.get("mood") or "calm"),
        energy=str(data.get("energy") or "medium"),
        availability=str(data.get("availability") or "mixed"),
        blocks=tuple(blocks),
        notes=str(data.get("notes") or ""),
        source=str(data.get("source") or "fallback"),
    )


class RhythmStore:
    """JSON-backed store for daily rhythms."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or RHYTHM_PATH
        self._rhythms: dict[str, DailyRhythm] = {}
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
            logger.warning("daily rhythm store at %s is unreadable (%s); ignoring", self._path, e)
            return
        if not isinstance(data, dict):
            logger.warning("daily rhythm store has wrong shape; ignoring")
            return
        for date_str, raw in data.items():
            if not isinstance(date_str, str):
                continue
            rhythm = _rhythm_from_dict(raw)
            if rhythm is not None:
                self._rhythms[date_str] = rhythm

    def _persist(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with suppress(OSError):
                self._path.parent.chmod(_DIR_MODE)
            snapshot = {date_str: _rhythm_to_dict(rhythm) for date_str, rhythm in self._rhythms.items()}
            tmp_path = self._path.with_suffix(self._path.suffix + ".tmp")
            flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
            fd = os.open(tmp_path, flags, _FILE_MODE)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self._path)
            with suppress(OSError):
                os.chmod(self._path, _FILE_MODE)
        except OSError as e:
            logger.warning("Failed to persist daily rhythms: %s", e)

    def get(self, date_str: str) -> DailyRhythm | None:
        with self._lock:
            self._load()
            return self._rhythms.get(date_str)

    def put(self, rhythm: DailyRhythm) -> None:
        with self._lock:
            self._load()
            self._rhythms[rhythm.date] = rhythm
            self._persist()

    def prune(self, keep: int) -> None:
        if keep <= 0:
            return
        with self._lock:
            self._load()
            dates = sorted(self._rhythms)
            for date_str in dates[:-keep]:
                self._rhythms.pop(date_str, None)
            self._persist()


def _endpoint() -> str:
    base = settings.rhythm_effective_base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {settings.rhythm_effective_api_key}",
        "Content-Type": "application/json",
    }


async def _post(payload: dict[str, Any], http_client: httpx.AsyncClient | None) -> dict[str, Any]:
    if http_client is not None:
        response = await http_client.post(_endpoint(), json=payload, headers=_headers())
        response.raise_for_status()
        return response.json()

    async with httpx.AsyncClient(timeout=settings.rhythm_timeout_seconds) as client:
        response = await client.post(_endpoint(), json=payload, headers=_headers())
        response.raise_for_status()
        return response.json()


def _extract_content(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


async def _generate_ai(
    *,
    date_str: str,
    weekday: str,
    yesterday: str,
    dramatic: bool,
    http_client: httpx.AsyncClient | None,
) -> DailyRhythm | None:
    if not settings.rhythm_effective_api_key.strip():
        return None

    user_prompt = (
        f"date: {date_str}\nweekday: {weekday}\ndramatic: {'true' if dramatic else 'false'}\nyesterday: {yesterday}\n"
    )
    payload: dict[str, Any] = {
        "model": settings.rhythm_effective_model,
        "messages": [
            {"role": "system", "content": RHYTHM_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": settings.rhythm_max_tokens,
        "temperature": settings.rhythm_temperature,
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    if settings.rhythm_disable_thinking:
        payload["thinking"] = {"type": "disabled"}

    try:
        data = await _post(payload, http_client)
    except Exception as e:
        logger.warning("[Rhythm] generation failed: %s", e)
        return None

    usage = data.get("usage") if isinstance(data, dict) else None
    if isinstance(usage, dict):
        logger.debug(
            "[Rhythm] cache hit=%s miss=%s",
            usage.get("prompt_cache_hit_tokens"),
            usage.get("prompt_cache_miss_tokens"),
        )

    content = _extract_content(data)
    if content is None:
        return None
    return _parse_ai_rhythm(content, date_str, weekday)


def _yesterday_hint(store: RhythmStore, date_str: str) -> str:
    try:
        previous = (date.fromisoformat(date_str) - timedelta(days=1)).isoformat()
    except ValueError:
        return "none"
    rhythm = store.get(previous)
    if rhythm is None:
        return "none"
    blocks = "; ".join(f"{block.time} {block.activity}" for block in rhythm.blocks[:4])
    return f"{rhythm.mood}; {blocks}"


_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _loop_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOCKS[loop] = lock
    return lock


_STORE = RhythmStore()


async def ensure_today_rhythm(
    *,
    now: datetime | None = None,
    store: RhythmStore | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> DailyRhythm | None:
    """Return today's rhythm, generating and storing it once if needed."""
    if not settings.rhythm_enabled:
        return None

    local = _local_now(now)
    date_str = local.date().isoformat()
    weekday = local.strftime("%A")
    active_store = store or _STORE

    existing = active_store.get(date_str)
    if existing is not None:
        return existing

    async with _loop_lock():
        existing = active_store.get(date_str)
        if existing is not None:
            return existing

        dramatic = is_dramatic(date_str)
        yesterday = _yesterday_hint(active_store, date_str)
        rhythm = await _generate_ai(
            date_str=date_str,
            weekday=weekday,
            yesterday=yesterday,
            dramatic=dramatic,
            http_client=http_client,
        )
        if rhythm is None:
            rhythm = generate_fallback(date_str, weekday, dramatic=dramatic)
        active_store.put(rhythm)
        active_store.prune(settings.rhythm_days_to_keep)
        return rhythm


def render_rhythm(rhythm: DailyRhythm) -> str:
    lines = [
        "[Today's rhythm]",
        f"date: {rhythm.date}",
        f"weekday: {rhythm.weekday}",
        f"mood: {rhythm.mood}",
        f"energy: {rhythm.energy}",
    ]
    for block in rhythm.blocks:
        lines.append(f"{block.time} {block.activity} ({block.availability})")
    if rhythm.notes:
        lines.append(f"notes: {rhythm.notes}")
    lines.append("(Let this shape your tone and availability; do not recite it unless asked.)")
    return "\n".join(lines) + "\n\n"


def render_now(now: datetime | None = None) -> str:
    return f"[Now: {current_time_label(now)}]\n"
