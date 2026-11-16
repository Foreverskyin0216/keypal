"""Square chat (OpenChat channel) wrapper."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .square_message import SquareMessage

if TYPE_CHECKING:
    from .client import Client


class SquareChat:
    """
    Wrapper for Square chat (OpenChat channel).

    Provides convenient methods for Square chat operations.
    Supports individual listening for this specific chat.
    """

    # Thrift field IDs for SquareChat struct
    _FIELD_SQUARE_CHAT_MID = 1
    _FIELD_NAME = 4

    def __init__(self, raw: dict, client: Client):
        self._raw = raw
        self._client = client
        self._listeners: dict[str, list[Callable]] = {}
        self._is_polling = False

    @property
    def raw(self) -> dict:
        """Get the raw Square chat data."""
        return self._raw

    @property
    def mid(self) -> str:
        """Get the Square chat MID."""
        return self._raw.get(self._FIELD_SQUARE_CHAT_MID) or self._raw.get("squareChatMid", "")

    @property
    def name(self) -> str:
        """Get the Square chat name."""
        return self._raw.get(self._FIELD_NAME) or self._raw.get("name", "")

    def on(self, event: str, callback: Callable) -> SquareChat:
        """
        Register an event listener.

        Args:
            event: Event name ("message", "event", etc.)
            callback: Callback function

        Returns:
            Self for chaining
        """
        if event not in self._listeners:
            self._listeners[event] = []
        self._listeners[event].append(callback)
        return self

    def emit(self, event: str, *args: Any) -> None:
        """
        Emit an event.

        Args:
            event: Event name
            *args: Event arguments
        """
        for callback in self._listeners.get(event, []):
            if asyncio.iscoroutinefunction(callback):
                asyncio.create_task(callback(*args))
            else:
                callback(*args)

    async def send_message(
        self,
        text: str | None = None,
        content_type: int = 0,
        content_metadata: dict | None = None,
        related_message_id: str | None = None,
    ) -> dict:
        """
        Send a message to this Square chat.

        Args:
            text: Message text
            content_type: Content type
            content_metadata: Additional metadata
            related_message_id: ID of message to reply to

        Returns:
            Sent message object
        """
        return await self._client.base.square.send_message(
            square_chat_mid=self.mid,
            text=text,
            content_type=content_type,
            content_metadata=content_metadata,
            related_message_id=related_message_id,
        )

    async def update_name(self, name: str) -> dict:
        """
        Update the Square chat name.

        Args:
            name: New chat name

        Returns:
            Response dict
        """
        return await self._client.base.square.update_square_chat(
            square_chat_mid=self.mid,
            name=name,
        )

    async def get_members(self, limit: int = 100) -> list[dict]:
        """
        Get members of this Square chat.

        Args:
            limit: Maximum number of members

        Returns:
            List of member objects
        """
        result = await self._client.base.square.get_square_chat_members(
            square_chat_mid=self.mid,
            limit=limit,
        )
        # GetSquareChatMembersResponse: field 1 = squareChatMembers
        return result.get(1) or result.get("squareChatMembers", [])

    async def leave(self) -> dict:
        """Leave this Square chat."""
        return await self._client.base.square.leave_square_chat(self.mid)

    async def listen(
        self,
        sync_token: str | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """
        Start listening to events for this specific Square chat.

        Args:
            sync_token: Initial sync token
            on_error: Error callback
        """
        if self._is_polling:
            raise RuntimeError("Already listening")

        self._is_polling = True
        current_token = sync_token

        # Thrift field IDs for FetchSquareChatEventsResponse
        FIELD_EVENTS = 2
        FIELD_SYNC_TOKEN = 3

        # Thrift field IDs for SquareEvent
        EVENT_FIELD_TYPE = 3
        EVENT_FIELD_PAYLOAD = 4

        # SquareEventType enum values
        RECEIVE_MESSAGE = 0
        SEND_MESSAGE = 1

        # Thrift field IDs for SquareEventPayload
        PAYLOAD_RECEIVE_MESSAGE = 1
        PAYLOAD_SEND_MESSAGE = 2

        # Thrift field ID for squareMessage in ReceiveMessage/SendMessage
        MSG_FIELD_SQUARE_MESSAGE = 2

        # Catch up on initial events
        if not current_token:
            while True:
                result = await self._client.base.square.fetch_square_chat_events(
                    square_chat_mid=self.mid,
                    sync_token=current_token,
                )
                current_token = result.get(FIELD_SYNC_TOKEN)
                events = result.get(FIELD_EVENTS, [])
                if not events:
                    break

        self.emit("update:syncToken", current_token)

        # Continuous polling loop
        while self._is_polling and self._client.base.auth_token:
            try:
                result = await self._client.base.square.fetch_square_chat_events(
                    square_chat_mid=self.mid,
                    sync_token=current_token,
                )

                new_token = result.get(FIELD_SYNC_TOKEN)
                if new_token != current_token:
                    self.emit("update:syncToken", new_token)
                    current_token = new_token

                for event in result.get(FIELD_EVENTS, []):
                    self.emit("event", event)

                    # Get event type (field 3) - this is an enum value (int)
                    event_type = event.get(EVENT_FIELD_TYPE)
                    # Get payload (field 4)
                    payload = event.get(EVENT_FIELD_PAYLOAD, {})

                    if event_type == SEND_MESSAGE:
                        # sendMessage is field 2
                        send_msg = payload.get(PAYLOAD_SEND_MESSAGE, {})
                        sq_msg = send_msg.get(MSG_FIELD_SQUARE_MESSAGE)
                        if sq_msg:
                            message = SquareMessage(sq_msg, self._client)
                            self.emit("message", message)
                    elif event_type == RECEIVE_MESSAGE:
                        # receiveMessage is field 1
                        recv_msg = payload.get(PAYLOAD_RECEIVE_MESSAGE, {})
                        sq_msg = recv_msg.get(MSG_FIELD_SQUARE_MESSAGE)
                        if sq_msg:
                            message = SquareMessage(sq_msg, self._client)
                            self.emit("message", message)

                await asyncio.sleep(1)

            except Exception as e:
                if on_error:
                    on_error(e)
                await asyncio.sleep(2)

    def stop_listening(self) -> None:
        """Stop listening to events."""
        self._is_polling = False
