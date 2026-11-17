"""Channel context propagation for tool dispatch.

When a message arrives on Telegram or LINE, the handler binds a ChannelContext
into a ContextVar before invoking OmpChatService. Tool implementations later read
it to discover which channel/chat they should send to. asyncio.Task copies the
context on creation, so concurrent users on different channels don't see each
other's bindings.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from telegram import Update

    from linepy.client.talk_message import TalkMessage


Channel = Literal["telegram", "line"]


@dataclass
class ChannelContext:
    """Per-message routing info that tools need to send a reply."""

    channel: Channel
    chat_id: str  # Stringified for cross-channel uniformity
    user_id: str
    reply_to_message_id: int | str | None = None
    raw: Any = None  # Original Update / TalkMessage; adapter casts as needed
    sent_messages: int = 0  # Immediate messages sent by tools during this turn
    sent_texts: list[str] = field(default_factory=list)  # Texts sent by tools this turn
    no_reply: bool = False  # The agent explicitly chose silence for this turn


_current: ContextVar[ChannelContext | None] = ContextVar("keypal_channel_ctx", default=None)


class NoChannelContextError(RuntimeError):
    """Raised when current() is called outside a bind() scope."""


def current() -> ChannelContext:
    """Return the active ChannelContext or raise if none bound."""
    ctx = _current.get()
    if ctx is None:
        raise NoChannelContextError("No channel context is bound; tool was called outside a handler scope.")
    return ctx


def active_channel_ctx() -> ChannelContext | None:
    """Return the live turn context, preferring the module-level holder.

    The holder exists because SDK tool dispatch tasks do not inherit the
    ContextVar. It is cleared at the end of each turn.
    """
    from keypal.tools.line.common import active_ctx

    ctx = active_ctx()
    if ctx is not None:
        return ctx
    try:
        return current()
    except NoChannelContextError:
        return None


def line_metadata(ctx: ChannelContext) -> dict[str, Any]:
    """Routing metadata a proactive LINE send needs."""
    if ctx.channel != "line":
        return {}
    raw = ctx.raw
    if raw is None:
        return {
            "is_square": False,
            "to_type": 0,
            "to_mid": ctx.chat_id,
            "session_mid": ctx.chat_id,
            "thread_mid": "",
        }

    is_square = getattr(raw, "square_chat_mid", None) is not None
    to_type = int(getattr(raw, "to_type", 0) or 0)
    if is_square:
        session_mid = str(raw.square_chat_mid)
        to_mid = session_mid
        thread_mid = str(getattr(raw, "thread_mid", "") or "")
    elif to_type in (1, 2):
        session_mid = str(raw.to_mid)
        to_mid = session_mid
        thread_mid = ""
    else:
        session_mid = str(raw.from_mid)
        to_mid = session_mid
        thread_mid = ""
    return {
        "is_square": is_square,
        "to_type": to_type,
        "to_mid": to_mid,
        "session_mid": session_mid,
        "thread_mid": thread_mid,
    }


@contextmanager
def bind(ctx: ChannelContext) -> Iterator[ChannelContext]:
    """Bind ctx for the duration of the block. Resets on exit."""
    token = _current.set(ctx)
    try:
        yield ctx
    finally:
        _current.reset(token)


def bind_telegram(update: Update) -> _BindCM:
    """Build a ChannelContext from a PTB Update and bind it."""
    chat = update.effective_chat
    user = update.effective_user
    msg = update.effective_message
    if chat is None or user is None:
        raise ValueError("Telegram Update missing effective_chat or effective_user")
    ctx = ChannelContext(
        channel="telegram",
        chat_id=str(chat.id),
        user_id=str(user.id),
        reply_to_message_id=msg.message_id if msg is not None else None,
        raw=update,
    )
    return bind(ctx)


def bind_line(event: TalkMessage) -> _BindCM:
    """Build a ChannelContext from a linepy TalkMessage and bind it."""
    ctx = ChannelContext(
        channel="line",
        # In LINE, to_mid is the recipient (group/room/self mid for DMs);
        # we use it as the chat identifier. user_id is the sender.
        chat_id=str(event.to_mid),
        user_id=str(event.from_mid),
        reply_to_message_id=event.id,
        raw=event,
    )
    return bind(ctx)


# Type alias to keep IDE hints happy on the contextmanager return type.
_BindCM = Any
