"""Plain-text `/info` report for LINE chats."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from keypal.config import settings
from keypal.services import emotion
from keypal.services.chat_profile import ChatProfile
from keypal.services.daily_rhythm import ensure_today_rhythm
from keypal.services.omp_chat import OMP_SESSION_ROOT
from keypal.services.outbox import get_outbox

logger = logging.getLogger(__name__)

LOG_PATH = Path.home() / "logs" / "keypal" / "line.log"
CRON_REGISTRY = Path.home() / "schedules" / "registry.json"
MAX_SCHEDULE_LINES = 12


def _tz() -> ZoneInfo:
    try:
        return ZoneInfo(settings.rhythm_timezone)
    except Exception:
        return ZoneInfo("UTC")


def _today() -> tuple[datetime, str]:
    now = datetime.now(_tz())
    return now, now.date().isoformat()


def is_info_command(text: str, bot_name: str, *, require_mention: bool = False) -> bool:
    """Return True for ``/info`` optionally prefixed by the bot mention."""
    name = bot_name.strip()
    mentions = (f"@{name}", f"＠{name}") if name else ()
    if require_mention and not any(token in text for token in mentions):
        return False
    normalized = text
    for token in mentions:
        normalized = normalized.replace(token, "")
    return normalized.strip().lower() == "/info"


def _date_of(value: Any, tz: ZoneInfo) -> str:
    if isinstance(value, int | float):
        try:
            return datetime.fromtimestamp(value / 1000, UTC).astimezone(tz).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            return parsed.astimezone(tz).date().isoformat()
        except ValueError:
            return ""
    return ""


def _collect_omp_today(today: str, tz: ZoneInfo) -> dict[str, float]:
    calls = 0
    cost = 0.0
    input_tokens = 0
    cache_read = 0
    compactions = 0

    for path in OMP_SESSION_ROOT.glob("*/*.jsonl"):
        try:
            lines = path.open(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        with lines:
            for line in lines:
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                entry_type = entry.get("type")
                if entry_type == "compaction":
                    if _date_of(entry.get("timestamp"), tz) == today:
                        compactions += 1
                    continue
                if entry_type != "message":
                    continue
                message = entry.get("message")
                if not isinstance(message, dict) or message.get("role") != "assistant":
                    continue
                if _date_of(message.get("timestamp") or entry.get("timestamp"), tz) != today:
                    continue
                usage = message.get("usage")
                if not isinstance(usage, dict):
                    continue
                calls += 1
                cost += float((usage.get("cost") or {}).get("total") or 0)
                input_tokens += int(usage.get("input") or 0)
                cache_read += int(usage.get("cacheRead") or 0)

    return {
        "calls": calls,
        "cost": cost,
        "input": input_tokens,
        "cache_read": cache_read,
        "compactions": compactions,
    }


def _collect_logs(today: str) -> dict[str, int]:
    errors = warnings = triage_true = triage_false = 0
    try:
        lines = LOG_PATH.open(encoding="utf-8", errors="ignore")
    except OSError:
        return {"errors": 0, "warnings": 0, "triage_true": 0, "triage_false": 0}
    with lines:
        for line in lines:
            if not line.startswith(today):
                continue
            if "[ERROR]" in line or "[CRITICAL]" in line:
                errors += 1
            if "[WARNING]" in line:
                warnings += 1
            if "[Gate]" not in line:
                continue
            if "reply=True reason=model" in line:
                triage_true += 1
            elif "reply=False reason=model" in line:
                triage_false += 1
    return {
        "errors": errors,
        "warnings": warnings,
        "triage_true": triage_true,
        "triage_false": triage_false,
    }


def _collect_cron() -> list[dict[str, Any]]:
    try:
        data = json.loads(CRON_REGISTRY.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, dict):
        return []
    rows: list[dict[str, Any]] = []
    for name, value in data.items():
        if isinstance(value, dict):
            rows.append({"name": str(name), **value})
    return rows


def _percent(numerator: float, denominator: float) -> float:
    return (numerator / denominator * 100.0) if denominator else 0.0


def _format_time(value: datetime, tz: ZoneInfo) -> str:
    return value.astimezone(tz).strftime("%m/%d %H:%M")


async def build_info_text(chat_id: str, profile: ChatProfile) -> str:
    """Build the plain-text report. No Markdown is emitted."""
    now, today = _today()
    tz = _tz()
    rhythm = await ensure_today_rhythm(now=now)
    state = await emotion.get_state_async(profile.facts.chat_id, rhythm=rhythm, now=now)
    omp = await asyncio.to_thread(_collect_omp_today, today, tz)
    logs = await asyncio.to_thread(_collect_logs, today)
    pending = await get_outbox().list(status="pending", limit=MAX_SCHEDULE_LINES)
    cron = await asyncio.to_thread(_collect_cron)

    lines: list[str] = [f"{settings.line_bot_name}今日資訊 {today}", "行程"]
    if rhythm is not None and rhythm.blocks:
        for block in rhythm.blocks:
            lines.append(f"・{block.time} {block.activity}（{block.availability}）")
        if rhythm.notes:
            lines.append(f"・備註 {rhythm.notes}")
    else:
        lines.append("・無")

    lines.extend(
        [
            "情緒",
            f"・心情 {rhythm.mood if rhythm else 'unknown'}",
            f"・能量 {state.energy:.2f}",
            f"・耐心 {state.patience:.2f}",
            f"・溫暖 {state.warmth:.2f}",
            f"・心情值 {state.valence:.2f}",
            "系統",
            f"・Cache Hit Rate {_percent(omp['cache_read'], omp['input'] + omp['cache_read']):.1f}%",
            f"・Error {logs['errors']}",
            f"・Warning {logs['warnings']}",
            f"・Compaction {int(omp['compactions'])}",
            f"・Triage→主Agent {_percent(logs['triage_true'], logs['triage_true'] + logs['triage_false']):.1f}% "
            f"({logs['triage_true']}/{logs['triage_true'] + logs['triage_false']})",
            f"・Cost ${omp['cost']:.4f}",
            "排程",
        ]
    )

    schedule_lines = 0
    for item in pending:
        preview = " ".join(item.payload.split())[:40]
        chat_label = "" if item.chat_id == chat_id else f"{item.chat_id[:8]} "
        lines.append(f"・{chat_label}{_format_time(item.due_at, tz)} {item.recurrence} {item.kind} {preview}")
        schedule_lines += 1
    for item in cron[: max(0, MAX_SCHEDULE_LINES - schedule_lines)]:
        lines.append(f"・cron {item.get('cron', '')} {item.get('name', '')}")
        schedule_lines += 1
    if schedule_lines == 0:
        lines.append("・無")

    return "\n".join(lines)
