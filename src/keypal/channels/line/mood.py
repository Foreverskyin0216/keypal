"""LINE ``/mood`` command: inspect or set the assistant's emotional state."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

from keypal.config import settings
from keypal.services import emotion
from keypal.services.daily_rhythm import ensure_today_rhythm, set_today_mood_async

if TYPE_CHECKING:
    from linepy.client.square_message import SquareMessage
    from linepy.client.talk_message import TalkMessage

logger = logging.getLogger(__name__)

MOOD_COMMANDS = {"/mood", "/心情"}

# (valence, energy, patience, warmth)
MOOD_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "開心": (0.80, 0.80, 0.75, 0.80),
    "happy": (0.80, 0.80, 0.75, 0.80),
    "快樂": (0.80, 0.80, 0.75, 0.80),
    "興奮": (0.90, 0.95, 0.60, 0.75),
    "excited": (0.90, 0.95, 0.60, 0.75),
    "平靜": (0.15, 0.50, 0.75, 0.55),
    "calm": (0.15, 0.50, 0.75, 0.55),
    "冷靜": (0.15, 0.50, 0.75, 0.55),
    "難過": (-0.70, 0.25, 0.45, 0.40),
    "sad": (-0.70, 0.25, 0.45, 0.40),
    "傷心": (-0.70, 0.25, 0.45, 0.40),
    "累": (-0.20, 0.15, 0.35, 0.50),
    "tired": (-0.20, 0.15, 0.35, 0.50),
    "疲倦": (-0.20, 0.15, 0.35, 0.50),
    "生氣": (-0.75, 0.65, 0.20, 0.20),
    "angry": (-0.75, 0.65, 0.20, 0.20),
    "憤怒": (-0.75, 0.65, 0.20, 0.20),
    "撒嬌": (0.65, 0.55, 0.80, 0.95),
    "clingy": (0.65, 0.55, 0.80, 0.95),
    "專心": (0.25, 0.75, 0.70, 0.45),
    "focused": (0.25, 0.75, 0.70, 0.45),
    "認真": (0.25, 0.75, 0.70, 0.45),
}

RHYTHM_MOOD_PRESETS: dict[str, str] = {
    "開心": "cheerful",
    "happy": "cheerful",
    "快樂": "cheerful",
    "興奮": "cheerful",
    "excited": "cheerful",
    "平靜": "calm",
    "calm": "calm",
    "冷靜": "calm",
    "難過": "tired",
    "sad": "tired",
    "傷心": "tired",
    "累": "tired",
    "tired": "tired",
    "疲倦": "tired",
    "生氣": "restless",
    "angry": "restless",
    "憤怒": "restless",
    "撒嬌": "cheerful",
    "clingy": "cheerful",
    "專心": "focused",
    "focused": "focused",
    "認真": "focused",
}

_HELP = (
    "用法：/mood 開心、/mood 平靜、/mood 難過、/mood 興奮、"
    "/mood 累、/mood 生氣、/mood 撒嬌、/mood 專心\n"
    "也可以 /mood 0.8 0.7 0.6 0.8（心情值/能量/耐心/溫暖）\n"
    "設定會同步更新今日節奏心情。"
)


def parse_mood_command(text: str, bot_name: str) -> str | None:
    """Return the argument after /mood or /心情, or None for other text.

    A bot mention may appear before the command, matching the other LINE
    commands. The returned value is "" when the command has no argument.
    """
    name = bot_name.strip()
    mentions = (f"@{name}", f"＠{name}") if name else ()
    normalized = text
    for token in mentions:
        normalized = normalized.replace(token, "")

    parts = normalized.strip().split(maxsplit=1)
    if not parts or parts[0].lower() not in MOOD_COMMANDS:
        return None
    return parts[1].strip() if len(parts) > 1 else ""


def _parse_numbers(argument: str) -> tuple[float, float, float, float] | None:
    parts = re.split(r"[\s,]+", argument.strip())
    if len(parts) != 4:
        return None
    try:
        values = tuple(float(part) for part in parts)
    except ValueError:
        return None
    valence, energy, patience, warmth = values
    if not -1.0 <= valence <= 1.0:
        return None
    if not all(0.0 <= value <= 1.0 for value in (energy, patience, warmth)):
        return None
    return valence, energy, patience, warmth


def _state_lines(state: emotion.EmotionState) -> list[str]:
    return [
        f"・心情值 {state.valence:.2f}",
        f"・能量 {state.energy:.2f}",
        f"・耐心 {state.patience:.2f}",
        f"・溫暖 {state.warmth:.2f}",
    ]


def _rhythm_mood_for_values(valence: float, energy: float, patience: float, warmth: float) -> str:
    """Pick a daily-rhythm mood that matches explicit emotion values."""
    if energy <= 0.30:
        return "tired"
    if valence >= 0.35:
        return "cheerful"
    if valence <= -0.35:
        return "restless"
    if energy >= 0.70:
        return "focused"
    return "calm"


async def _set_rhythm_mood(mood: str) -> str | None:
    rhythm = await ensure_today_rhythm()
    if rhythm is None:
        return None
    updated = await set_today_mood_async(mood)
    return updated.mood if updated is not None else None


async def _reply(event: TalkMessage | SquareMessage, text: str, *, is_square: bool) -> None:
    if is_square:
        await event.reply(text=text)  # type: ignore[arg-type]
    else:
        await event.reply(text)  # type: ignore[arg-type]


async def mood_chat(
    chat_id: str,
    argument: str,
    *,
    event: TalkMessage | SquareMessage,
    is_square: bool,
) -> None:
    """Show or update the emotional state for one chat."""
    if not settings.emotion_enabled:
        await _reply(event, "情緒系統目前是關閉的喵", is_square=is_square)
        return

    argument = argument.strip()
    key = argument.lower()
    if not argument or key in {"list", "help", "?", "指令"}:
        state = await emotion.get_state_async(chat_id)
        rhythm = await ensure_today_rhythm()
        lines = ["現在的心情喵：", *_state_lines(state)]
        if rhythm is not None:
            lines.append(f"・今日節奏心情 {rhythm.mood}")
        if key in {"list", "help", "?", "指令"}:
            lines.extend(["", _HELP])
        await _reply(event, "\n".join(lines), is_square=is_square)
        return

    values = MOOD_PRESETS.get(key)
    if values is not None:
        state = await emotion.set_state_async(
            chat_id,
            valence=values[0],
            energy=values[1],
            patience=values[2],
            warmth=values[3],
        )
        rhythm_mood = RHYTHM_MOOD_PRESETS.get(key) or _rhythm_mood_for_values(*values)
        updated_mood = await _set_rhythm_mood(rhythm_mood)
        logger.info("LINE /mood set to %s for %s", argument, chat_id[:16])
        lines = ["心情調整完成喵♡", *_state_lines(state)]
        if updated_mood is not None:
            lines.append(f"・今日節奏心情 {updated_mood}")
        await _reply(event, "\n".join(lines), is_square=is_square)
        return

    numeric = _parse_numbers(argument)
    if numeric is not None:
        state = await emotion.set_state_async(
            chat_id,
            valence=numeric[0],
            energy=numeric[1],
            patience=numeric[2],
            warmth=numeric[3],
        )
        rhythm_mood = _rhythm_mood_for_values(*numeric)
        updated_mood = await _set_rhythm_mood(rhythm_mood)
        logger.info("LINE /mood set to numeric values for %s", chat_id[:16])
        lines = ["心情調整完成喵♡", *_state_lines(state)]
        if updated_mood is not None:
            lines.append(f"・今日節奏心情 {updated_mood}")
        await _reply(event, "\n".join(lines), is_square=is_square)
        return

    await _reply(event, "\n".join(["看不懂這個心情喵～", _HELP]), is_square=is_square)
