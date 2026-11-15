"""Channel-agnostic outbound message delivery."""

from __future__ import annotations

from typing import Any, Protocol


class MessageSender(Protocol):
    """Delivers a message to a chat outside the inbound request lifecycle."""

    async def send_text(self, chat_id: str, text: str, metadata: dict[str, Any]) -> None: ...

    async def send_file(self, chat_id: str, path: str, metadata: dict[str, Any]) -> None: ...
