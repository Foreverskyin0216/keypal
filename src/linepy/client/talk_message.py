"""Talk (DM/Group) message wrapper."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .client import Client

logger = logging.getLogger(__name__)


class TalkMessage:
    """
    Wrapper for Talk (DM/Group) messages.

    Provides convenient methods for interacting with messages.
    """

    # Thrift field IDs for Message struct
    _FIELD_FROM = 1
    _FIELD_TO = 2
    _FIELD_TO_TYPE = 3  # MIDType enum: 0=USER, 1=ROOM, 2=GROUP
    _FIELD_ID = 4
    _FIELD_TEXT = 10
    _FIELD_CONTENT_TYPE = 15
    _FIELD_CONTENT_METADATA = 18
    _FIELD_CHUNKS = 20
    _FIELD_RELATED_MESSAGE_ID = 21

    def __init__(self, raw: dict, client: Client):
        self._raw = raw
        self._client = client

    @property
    def raw(self) -> dict:
        """Get the raw message data."""
        return self._raw

    @property
    def id(self) -> str:
        """Get the message ID."""
        # Try field ID first, then fall back to string key for compatibility
        return self._raw.get(self._FIELD_ID) or self._raw.get("id", "")

    @property
    def text(self) -> str:
        """Get the message text."""
        val = self._raw.get(self._FIELD_TEXT) or self._raw.get("text", "")
        return val if isinstance(val, str) else ""

    @property
    def from_mid(self) -> str:
        """Get the sender's MID."""
        return self._raw.get(self._FIELD_FROM) or self._raw.get("from", "")

    @property
    def to_mid(self) -> str:
        """Get the recipient's MID."""
        return self._raw.get(self._FIELD_TO) or self._raw.get("to", "")

    @property
    def to_type(self) -> int:
        """
        Get the recipient's type.

        Returns:
            MIDType enum: 0=USER, 1=ROOM, 2=GROUP
        """
        tt = self._raw.get(self._FIELD_TO_TYPE) or self._raw.get("toType", 0)
        if isinstance(tt, str):
            # Handle string enum values
            type_map = {"USER": 0, "ROOM": 1, "GROUP": 2}
            return type_map.get(tt, 0)
        return tt if tt is not None else 0

    @property
    def content_type(self) -> int:
        """Get the content type."""
        ct = self._raw.get(self._FIELD_CONTENT_TYPE) or self._raw.get("contentType", 0)
        if isinstance(ct, str):
            type_map = {"NONE": 0, "IMAGE": 1, "VIDEO": 2, "AUDIO": 3, "FILE": 14}
            return type_map.get(ct, 0)
        return ct if ct else 0

    @property
    def content_metadata(self) -> dict:
        """Get the content metadata."""
        return self._raw.get(self._FIELD_CONTENT_METADATA) or self._raw.get("contentMetadata", {})

    @property
    def is_my_message(self) -> bool:
        """Check if this message was sent by the current user."""
        if self._client.base.profile:
            return self.from_mid == self._client.base.profile.mid
        return False

    async def reply(
        self,
        text: str | None = None,
        content_type: int = 0,
        content_metadata: dict | None = None,
        e2ee: bool | None = None,
    ) -> dict:
        """
        Reply to this message.

        Args:
            text: Reply text
            content_type: Content type
            content_metadata: Additional metadata
            e2ee: Use E2EE encryption (None = auto-detect from original message)

        Returns:
            Sent message object
        """
        # Use toType field from message to determine reply target
        # toType: 0=USER, 1=ROOM, 2=GROUP
        to_type = self.to_type

        # Auto-detect E2EE: only use E2EE for DM replies, not for group/room
        # Group E2EE can cause decryption issues for other members
        if e2ee is None:
            if to_type in (1, 2):  # ROOM or GROUP
                # Don't use E2EE for group/room messages to ensure all members can read
                e2ee = False
            else:
                # For DMs, check if original message was E2EE encrypted
                metadata = self.content_metadata
                e2ee = "e2eeVersion" in metadata if metadata else False

        logger.debug(
            f"reply: to_type={to_type} to_mid='{self.to_mid}' from_mid='{self.from_mid}' id='{self.id}' e2ee={e2ee}"
        )

        if to_type in (1, 2):  # ROOM or GROUP
            # For group/room messages, reply to the chat
            to = self.to_mid
        else:
            # For DM messages (toType=0 or USER), reply to the sender if not our own message
            to = self.to_mid if self.is_my_message else self.from_mid

        # Fallback: if to is empty, try to determine from MID prefix
        if not to:
            to = self.to_mid or self.from_mid
            logger.warning(f"to_type={to_type}, using fallback to={to[:20] if to else 'EMPTY'}...")

        logger.debug(f"reply: Final to='{to}' e2ee={e2ee}")

        try:
            return await self._client.base.talk.send_message(
                to=to,
                text=text,
                content_type=content_type,
                content_metadata=content_metadata,
                related_message_id=self.id,
                e2ee=e2ee,
            )
        except Exception as e:
            # If E2EE encryption failed, try without E2EE
            if e2ee:
                logger.warning(f"E2EE send failed: {e}, retrying without E2EE...")
                return await self._client.base.talk.send_message(
                    to=to,
                    text=text,
                    content_type=content_type,
                    content_metadata=content_metadata,
                    related_message_id=self.id,
                    e2ee=False,
                )
            raise

    async def react(self, reaction_type: int) -> None:
        """
        React to this message.

        Args:
            reaction_type: Type of reaction
        """
        await self._client.base.talk.react(
            message_id=int(self.id),
            reaction_type=reaction_type,
        )

    async def unsend(self) -> None:
        """Unsend this message."""
        await self._client.base.talk.unsend_message(self.id)

    async def read(self) -> None:
        """Mark this message as read."""
        await self._client.base.talk.send_chat_checked(
            chat_mid=self.to_mid,
            last_message_id=self.id,
        )

    async def get_data(self, preview: bool = False) -> tuple[bytes, dict]:
        """
        Download the message attachment.

        Args:
            preview: Download preview instead of full file

        Returns:
            Tuple of (file_data, metadata)
        """
        # Check for E2EE (chunks is field 20)
        chunks = self._raw.get(self._FIELD_CHUNKS) or self._raw.get("chunks")
        if chunks:
            result = await self._client.base.obs.download_media_e2ee(self._raw)
            if result:
                data, filename = result
                return data, {"filename": filename}
            return b"", {}

        # Check for direct URL
        download_url = self.content_metadata.get("DOWNLOAD_URL")
        if download_url:
            url = self.content_metadata.get("PREVIEW_URL", download_url) if preview else download_url
            http_client = await self._client.base.request.get_http_client()
            response = await http_client.get(url)
            return response.content, {}

        # Standard OBS download
        return await self._client.base.obs.download_message_data(
            message_id=self.id,
            is_preview=preview,
            is_square=False,
        )
