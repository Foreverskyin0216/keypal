"""Channel adapters: per-channel implementation of outgoing actions.

Tool handlers (registered in keypal.tools.server) call get_adapter() to fetch
the adapter matching the active ChannelContext, then invoke send_text /
send_photo / send_document on it. The Protocol keeps tool handlers ignorant of
which channel they're dispatching to.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from keypal.tools.context import current


@runtime_checkable
class ChannelAdapter(Protocol):
    """Outgoing action interface every channel must implement.

    Methods return an opaque string identifier for the sent message when the
    underlying API exposes one ("" otherwise — LINE's reply API doesn't return
    a message id we can reuse).
    """

    async def send_text(self, text: str, reply_to: int | str | None = None) -> str: ...

    async def send_photo(self, image_path: str, caption: str = "") -> str: ...

    async def send_document(self, file_path: str, caption: str = "") -> str: ...


def get_adapter() -> ChannelAdapter:
    """Return the adapter matching the currently-bound ChannelContext."""
    ctx = current()
    if ctx.channel == "telegram":
        from keypal.tools.adapters.telegram import TelegramAdapter

        return TelegramAdapter(ctx)
    if ctx.channel == "line":
        from keypal.tools.adapters.line import LineAdapter

        return LineAdapter(ctx)
    raise ValueError(f"No adapter for channel: {ctx.channel!r}")
