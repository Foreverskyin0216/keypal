"""Shared context holder and helpers for LINE tools."""

from __future__ import annotations

import logging

from keypal.tools.context import ChannelContext, NoChannelContextError, current

logger = logging.getLogger(__name__)

_ACTIVE_CTX: ChannelContext | None = None


def set_active_ctx(ctx: ChannelContext | None) -> None:
    """Set the live chat context for SDK tool-dispatch tasks."""
    global _ACTIVE_CTX
    _ACTIVE_CTX = ctx


def active_ctx() -> ChannelContext | None:
    """Return the live context holder, or None when no turn is active."""
    return _ACTIVE_CTX


def _error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _line_ctx() -> ChannelContext | dict:
    """Return the active LINE context, or an error payload."""
    ctx = _ACTIVE_CTX
    if ctx is None:
        try:
            ctx = current()
        except NoChannelContextError:
            return _error("This tool can only be called while handling a LINE message.")
    if ctx.channel != "line":
        return _error(f"LINE-only tool; current channel is {ctx.channel!r}.")
    return ctx


def _is_square(event: object) -> bool:
    """True only when the event carries a real Square chat MID."""
    return bool(getattr(event, "square_chat_mid", None))


def _talk_recipient(event: object) -> str:
    """Resolve the `to` mid for outbound Talk sends."""
    to_type = getattr(event, "to_type", 0)
    if to_type in (1, 2):
        return event.to_mid
    return event.to_mid if event.is_my_message else event.from_mid
