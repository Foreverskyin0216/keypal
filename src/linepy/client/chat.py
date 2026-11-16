"""High-level Talk chat and Square wrappers."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .client import Client


class Chat:
    """
    Wrapper for Talk chat (DM/Group).

    Provides convenient methods for chat operations.
    """

    # Thrift field IDs for Chat struct
    _FIELD_TYPE = 1
    _FIELD_CHAT_MID = 2
    _FIELD_CHAT_NAME = 6

    def __init__(self, raw: dict, client: Client):
        self._raw = raw
        self._client = client

    @property
    def raw(self) -> dict:
        """Get the raw chat data."""
        return self._raw

    @property
    def mid(self) -> str:
        """Get the chat MID."""
        return self._raw.get(self._FIELD_CHAT_MID) or self._raw.get("chatMid", "")

    @property
    def name(self) -> str:
        """Get the chat name."""
        return self._raw.get(self._FIELD_CHAT_NAME) or self._raw.get("chatName", "")

    @property
    def chat_type(self) -> int:
        """Get the chat type (1=GROUP, 2=ROOM)."""
        ct = self._raw.get(self._FIELD_TYPE) or self._raw.get("type", 0)
        return ct if ct else 0

    async def send_message(
        self,
        text: str | None = None,
        content_type: int = 0,
        content_metadata: dict | None = None,
        related_message_id: str | None = None,
        e2ee: bool = False,
    ) -> dict:
        """
        Send a message to this chat.

        Args:
            text: Message text
            content_type: Content type
            content_metadata: Additional metadata
            related_message_id: ID of message to reply to
            e2ee: Use E2EE encryption

        Returns:
            Sent message object
        """
        return await self._client.base.talk.send_message(
            to=self.mid,
            text=text,
            content_type=content_type,
            content_metadata=content_metadata,
            related_message_id=related_message_id,
            e2ee=e2ee,
        )

    async def update_name(self, name: str) -> dict:
        """
        Update the chat name.

        Args:
            name: New chat name

        Returns:
            Response dict
        """
        return await self._client.base.talk.update_chat(
            chat_mid=self.mid,
            name=name,
        )

    async def invite(self, user_mids: list[str]) -> dict:
        """
        Invite users to this chat.

        Args:
            user_mids: List of user MIDs to invite

        Returns:
            Response dict
        """
        return await self._client.base.talk.invite_into_chat(
            chat_mid=self.mid,
            target_user_mids=user_mids,
        )

    async def leave(self) -> dict:
        """Leave this chat."""
        return await self._client.base.talk.delete_self_from_chat(self.mid)


class Square:
    """
    Wrapper for Square (OpenChat).

    Provides convenient methods for Square operations.
    """

    def __init__(self, raw: dict, client: Client):
        self._raw = raw
        self._client = client

    # Thrift field IDs for Square struct
    _FIELD_MID = 1
    _FIELD_NAME = 2

    @property
    def raw(self) -> dict:
        """Get the raw Square data."""
        return self._raw

    @property
    def mid(self) -> str:
        """Get the Square MID."""
        return self._raw.get(self._FIELD_MID) or self._raw.get("mid", "")

    @property
    def name(self) -> str:
        """Get the Square name."""
        return self._raw.get(self._FIELD_NAME) or self._raw.get("name", "")

    async def update_name(self, name: str) -> dict:
        """
        Update the Square name.

        Args:
            name: New Square name

        Returns:
            Response dict
        """
        return await self._client.base.square.update_square(
            square_mid=self.mid,
            name=name,
        )

    async def leave(self) -> dict:
        """Leave this Square."""
        return await self._client.base.square.leave_square(self.mid)
