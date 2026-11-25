"""Shared chat-backend types and constants."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any, Protocol

# Minimum interval between streaming draft updates (seconds).
DRAFT_UPDATE_INTERVAL = 0.4

# Type aliases for streaming callbacks.
DraftCallback = Callable[[str], Coroutine[Any, Any, None]]
StatusCallback = Callable[[str], Coroutine[Any, Any, None]]
FileCallback = Callable[[str], Coroutine[Any, Any, None]]  # called with file path
KeepAliveCallback = Callable[[], Coroutine[Any, Any, None]]  # periodic typing indicator


@dataclass
class UsageStats:
    """Per-user token usage tracking."""

    total_cost_usd: float = 0.0
    message_count: int = 0

    def record(self, cost: float) -> None:
        self.total_cost_usd += cost
        self.message_count += 1


class ChatBackend(Protocol):
    """Interface implemented by every agent harness.

    Channel handlers depend on this surface only, so swapping the underlying
    agent runtime does not require touching the channel layer.
    """

    async def reply(
        self,
        user_id: int,
        message: str,
        on_draft: Any = None,
        on_status: Any = None,
        on_file: Any = None,
        on_keepalive: Any = None,
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> str: ...

    def get_usage(self, user_id: int) -> UsageStats: ...

    async def compact(self, user_id: int) -> dict[str, Any]: ...

    async def reset_session(self, user_id: int) -> None: ...

    async def shutdown(self) -> None: ...
