"""Square (OpenChat) message wrapper."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .client import Client


class SquareMessage:
    """
    Wrapper for Square (OpenChat) messages.

    Provides convenient methods for interacting with Square messages.
    """

    # Thrift field IDs for SquareMessage struct
    _FIELD_MESSAGE = 1
    _FIELD_THREAD_INFO = 6  # SquareMessageThreadInfo struct

    # Thrift field IDs for Message struct (inner message)
    _MSG_FIELD_FROM = 1
    _MSG_FIELD_TO = 2
    _MSG_FIELD_ID = 4
    _MSG_FIELD_TEXT = 10
    _MSG_FIELD_CONTENT_TYPE = 15
    _MSG_FIELD_CONTENT_METADATA = 18

    # SquareMessageThreadInfo fields
    _THREAD_FIELD_MID = 1
    _THREAD_FIELD_ROOT = 2

    def __init__(
        self,
        raw: dict,
        client: Client,
        sender_display_name: str = "",
        square_chat_mid_override: str = "",
    ):
        self._raw = raw
        self._client = client
        self._sender_display_name = sender_display_name
        # For thread messages the inner Message.to is the threadMid, NOT the
        # actual Square chat mid. The chatMid is on the notification wrapper
        # (SquareEventNotificationMessage.squareChatMid). The listener passes
        # it down here so square_chat_mid stays correct in both worlds.
        self._square_chat_mid_override = square_chat_mid_override

    def _get_message(self) -> dict:
        """Get the inner Message struct."""
        # Try field ID first (1), then fall back to "message" key for compatibility
        return self._raw.get(self._FIELD_MESSAGE) or self._raw.get("message") or self._raw

    @property
    def raw(self) -> dict:
        """Get the raw message data."""
        return self._raw

    @property
    def id(self) -> str:
        """Get the message ID."""
        msg = self._get_message()
        return msg.get(self._MSG_FIELD_ID) or msg.get("id", "")

    @property
    def text(self) -> str:
        """Get the message text."""
        msg = self._get_message()
        val = msg.get(self._MSG_FIELD_TEXT) or msg.get("text", "")
        return val if isinstance(val, str) else ""

    @property
    def from_mid(self) -> str:
        """Get the sender's Square member MID."""
        msg = self._get_message()
        return msg.get(self._MSG_FIELD_FROM) or msg.get("from", "")

    @property
    def sender_display_name(self) -> str:
        """Get the sender's display name from event notification."""
        return self._sender_display_name

    @property
    def square_chat_mid(self) -> str:
        """Get the Square chat MID.

        For thread messages, inner Message.to is the threadMid; the listener
        therefore supplies the real chat mid as an override. Fall back to
        inner.to for messages constructed without an override (unit tests
        that hand-build SquareMessage from raw).
        """
        if self._square_chat_mid_override:
            return self._square_chat_mid_override
        msg = self._get_message()
        return msg.get(self._MSG_FIELD_TO) or msg.get("to", "")

    @property
    def content_type(self) -> int:
        """Get the content type."""
        msg = self._get_message()
        ct = msg.get(self._MSG_FIELD_CONTENT_TYPE) or msg.get("contentType", 0)
        if isinstance(ct, str):
            type_map = {"NONE": 0, "IMAGE": 1, "VIDEO": 2, "AUDIO": 3, "FILE": 14}
            return type_map.get(ct, 0)
        return ct if ct else 0

    @property
    def content_metadata(self) -> dict:
        """Get the content metadata."""
        msg = self._get_message()
        return msg.get(self._MSG_FIELD_CONTENT_METADATA) or msg.get("contentMetadata", {})

    @property
    def thread_mid(self) -> str:
        """Return the chatThreadMid if this message lives in a thread, else "".

        Field path: SquareMessage[6] (threadInfo struct) → field 1 (chatThreadMid).
        Both int-keyed and string-keyed thrift parses are tolerated.
        """
        info = self._raw.get(self._FIELD_THREAD_INFO) or self._raw.get("threadInfo") or {}
        if not isinstance(info, dict):
            return ""
        return info.get(self._THREAD_FIELD_MID) or info.get("chatThreadMid") or ""

    @property
    def is_thread_root(self) -> bool:
        """True if this message is the root of its thread (the anchor message)."""
        info = self._raw.get(self._FIELD_THREAD_INFO) or self._raw.get("threadInfo") or {}
        if not isinstance(info, dict):
            return False
        return bool(info.get(self._THREAD_FIELD_ROOT) or info.get("threadRoot"))

    async def is_my_message(self) -> bool:
        """Check if this message was sent by the current user.

        In Square, we need to compare against the bot's Square member MID,
        which is different from the regular LINE MID.
        """
        try:
            square_chat_mid = self.square_chat_mid

            # Check cache first
            cache = self._client._square_member_mid_cache
            if square_chat_mid in cache:
                return self.from_mid == cache[square_chat_mid]

            # Get SquareChat to find our Square member MID
            # GetSquareChatResponse fields:
            #   1: SquareChat
            #   2: SquareChatMember (our membership info)
            #   3: SquareChatStatus
            square_chat_response = await self._client.base.square.get_square_chat(square_chat_mid)
            # SquareChatMember is field 2
            # SquareChatMember.squareMemberMid is field 1
            square_chat_member = square_chat_response.get(2) or square_chat_response.get("squareChatMember", {})
            my_square_member_mid = square_chat_member.get(1) or square_chat_member.get("squareMemberMid", "")

            # Cache for future lookups
            if my_square_member_mid:
                cache[square_chat_mid] = my_square_member_mid

            return self.from_mid == my_square_member_mid
        except Exception:
            # Fallback to regular MID comparison (likely won't work for Square)
            if self._client.base.profile:
                return self.from_mid == self._client.base.profile.mid
            return False

    async def reply(
        self,
        text: str | None = None,
        content_type: int = 0,
        content_metadata: dict | None = None,
    ) -> dict:
        """
        Reply to this message.

        If this message lives in a thread (threadInfo.chatThreadMid is set),
        the reply is routed through sendSquareThreadMessage so it lands in
        the same thread, not the main chat. Otherwise it goes to the chat
        as before.
        """
        thread_mid = self.thread_mid
        if thread_mid:
            return await self._client.base.square.send_thread_message(
                chat_mid=self.square_chat_mid,
                thread_mid=thread_mid,
                text=text,
                content_type=content_type,
                content_metadata=content_metadata,
                related_message_id=self.id,
            )
        return await self._client.base.square.send_message(
            square_chat_mid=self.square_chat_mid,
            text=text,
            content_type=content_type,
            content_metadata=content_metadata,
            related_message_id=self.id,
        )

    async def react(self, reaction_type: int) -> dict:
        """React to this message.

        For thread messages we pass the thread_mid so the reaction lands on
        the thread copy of the message rather than the (often non-existent)
        main-chat counterpart.
        """
        return await self._client.base.square.react_to_message(
            square_chat_mid=self.square_chat_mid,
            message_id=self.id,
            reaction_type=reaction_type,
            thread_mid=self.thread_mid or None,
        )

    async def unsend(self) -> dict:
        """Unsend this message."""
        return await self._client.base.square.unsend_message(
            square_chat_mid=self.square_chat_mid,
            message_id=self.id,
        )

    async def delete(self) -> dict:
        """Delete this message (admin only)."""
        return await self._client.base.square.destroy_message(
            square_chat_mid=self.square_chat_mid,
            message_id=self.id,
        )

    async def read(self) -> dict:
        """Mark this message as read."""
        return await self._client.base.square.mark_as_read(
            square_chat_mid=self.square_chat_mid,
            message_id=self.id,
        )
