"""Synthetic LINE event for proactive (scheduled) agent turns.

Tools that only need the chat identity (sticker, image, members) work through
the same fields a real TalkMessage/SquareMessage exposes. Message-anchored
operations (react to the triggering message, open a thread on it) need an
explicit message_id because there is no inbound message.
"""

from __future__ import annotations

from typing import Any


class ProactiveLineEvent:
    def __init__(
        self,
        client,
        *,
        chat_mid: str,
        user_mid: str,
        is_square: bool,
        to_type: int,
        to_mid: str,
        thread_mid: str = "",
    ) -> None:
        self._client = client
        self.square_chat_mid = chat_mid if is_square else None
        self.to_mid = to_mid
        self.from_mid = user_mid
        self.to_type = to_type
        self.thread_mid = thread_mid
        self.id = ""
        self.raw: dict[str, Any] = {}
        self.content_metadata: dict[str, Any] = {}
        self.content_type = 0
        self.text = ""
        self.is_my_message = False

    @classmethod
    def from_metadata(cls, metadata: dict[str, Any], user_mid: str) -> ProactiveLineEvent:
        from keypal.channels.line import get_client

        client = get_client()
        if client is None:
            raise RuntimeError("LINE client is not connected")
        return cls(
            client,
            chat_mid=str(metadata.get("session_mid") or metadata.get("to_mid") or ""),
            user_mid=user_mid,
            is_square=bool(metadata.get("is_square")),
            to_type=int(metadata.get("to_type", 0) or 0),
            to_mid=str(metadata.get("to_mid") or ""),
            thread_mid=str(metadata.get("thread_mid") or ""),
        )

    def queue_user_id(self) -> int:
        session_mid = self.square_chat_mid or (self.to_mid if self.to_type in (1, 2) else self.from_mid)
        return abs(hash(session_mid)) % (10**15)

    async def reply(self, text: str | None = None, **_kwargs: Any) -> dict:
        from keypal.channels.line.sender import send_line_text

        if not text:
            return {}
        await send_line_text(
            self._client,
            self.square_chat_mid or self.to_mid,
            text,
            {
                "is_square": self.square_chat_mid is not None,
                "thread_mid": self.thread_mid,
                "to_mid": self.to_mid,
            },
        )
        return {}
