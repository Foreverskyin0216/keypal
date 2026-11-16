"""Channel service for issuing LINE channel tokens."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..client.base_client import BaseClient


class ChannelService:
    """Channel-scoped token operations."""

    def __init__(self, client: BaseClient):
        self.client = client
        self.protocol_type = 4
        self.request_path = "/CH4"

    async def approve_channel_and_issue_channel_token(self, channel_id: str) -> dict:
        """Approve and issue a channel access token.

        approveChannelAndIssueChannelToken_args struct:
            1: string channelId
        """
        return await self.client.request.request(
            [[11, 1, channel_id]],
            "approveChannelAndIssueChannelToken",
            self.protocol_type,
            True,
            self.request_path,
        )
