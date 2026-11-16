"""Typed protocols for LINE events used by handlers and tools."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class LineEvent(Protocol):
    """Common surface of TalkMessage, SquareMessage, and ProactiveLineEvent."""

    id: str
    from_mid: str
    text: str
    content_type: int
    content_metadata: dict[str, Any]
    raw: Any


@runtime_checkable
class TalkEvent(LineEvent, Protocol):
    to_mid: str
    to_type: int
    is_my_message: bool


@runtime_checkable
class SquareEvent(LineEvent, Protocol):
    square_chat_mid: str
    sender_display_name: str
