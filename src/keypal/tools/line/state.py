"""LINE profile and emotion tools."""

from __future__ import annotations

import asyncio
import logging

from keypal.tools.line.common import _error, _line_ctx, _ok

logger = logging.getLogger(__name__)


async def _update_chat_profile(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    summary = str(args.get("summary", "")).strip()
    if not summary:
        return _error("summary is required")

    from keypal.channels.line.profile import profile_id_from_ctx
    from keypal.services import chat_profile

    chat_id = profile_id_from_ctx(ctx)
    ok, message = await asyncio.to_thread(chat_profile.PROFILE_STORE.update_summary, chat_id, summary)
    if not ok:
        return _error(message)
    return _ok(message)


async def _update_emotion(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = str(args.get("event", "")).strip()
    from keypal.channels.line.profile import profile_id_from_ctx
    from keypal.services import emotion
    from keypal.services.daily_rhythm import ensure_today_rhythm

    if event not in emotion.EMOTION_EVENTS:
        return _error(f"event must be one of: {', '.join(emotion.EMOTION_EVENTS)}")

    rhythm = await ensure_today_rhythm()
    try:
        state = await emotion.update_state_async(profile_id_from_ctx(ctx), event, rhythm=rhythm)
    except ValueError as e:
        return _error(str(e))
    return _ok(
        "Emotional state updated: "
        f"valence={state.valence:.2f}, energy={state.energy:.2f}, "
        f"patience={state.patience:.2f}, warmth={state.warmth:.2f}"
    )
