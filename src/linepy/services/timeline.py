"""LINE Timeline / Note service.

Ports the Note post creation path used by linejs: issue the timeline channel
token, then POST a Note post to /mh (Talk group/room) or /sn (Square).
"""

from __future__ import annotations

import json
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import httpx

from ..client.exceptions import InternalError

if TYPE_CHECKING:
    from ..client.base_client import BaseClient

logger = logging.getLogger(__name__)

TIMELINE_CHANNEL_ID = "1341209850"
MAX_NOTE_TEXT = 2000


class TimelineService:
    """Timeline / Note REST helpers."""

    def __init__(
        self,
        client: BaseClient,
        http_client: httpx.AsyncClient | None = None,
    ):
        self.client = client
        self._http = http_client
        self._channel_token: str | None = None

    async def _ensure_channel_token(self) -> str:
        if self._channel_token:
            return self._channel_token
        result = await self.client.channel.approve_channel_and_issue_channel_token(TIMELINE_CHANNEL_ID)
        token = result.get(5) or result.get("channelAccessToken")
        if not token:
            raise InternalError("TimelineError", "channelAccessToken missing from channel response")
        self._channel_token = str(token)
        return self._channel_token

    async def _headers(self) -> dict[str, str]:
        token = await self._ensure_channel_token()
        profile = self.client.profile
        if profile is None:
            raise InternalError("TimelineError", "profile is not loaded")
        headers = {
            "x-line-bdbtemplateversion": "v1",
            "x-lsr": "JP",
            "user-agent": self.client.request.user_agent,
            "x-line-channeltoken": token,
            "accept-encoding": "gzip",
            "x-line-global-config": "discover.enable=true; follow.enable=true; reboot.phase=scenario",
            "x-line-mid": profile.mid,
            "content-type": "application/json; charset=UTF-8",
            "x-line-application": self.client.request.system_type,
            "x-lal": "ja_JP",
            "x-lpv": "1",
            "x-lhm": "POST",
        }
        if self.client.auth_token:
            headers["x-line-access"] = self.client.auth_token
        return headers

    async def create_note_post(
        self,
        home_id: str,
        text: str,
        *,
        source_type: str = "TIMELINE",
        read_permission_type: str = "ALL",
        read_permission_gids: list[str] | None = None,
    ) -> dict:
        """Create a Note post in a Talk group/room or Square.

        `home_id` is the group/room chat MID (c.../r...) or the Square MID
        (s...). User homes (u...) are rejected, matching linejs.
        """
        if not home_id:
            raise InternalError("TimelineError", "home_id is required")
        if home_id[0] == "u":
            raise InternalError("TimelineError", "Not support oto")
        if home_id[0] not in {"c", "r", "s"}:
            raise InternalError("TimelineError", f"unsupported note home: {home_id[:1]!r}")

        clean_text = text.strip()
        if not clean_text:
            raise InternalError("TimelineError", "note text is required")
        if len(clean_text) > MAX_NOTE_TEXT:
            raise InternalError("TimelineError", f"note text exceeds {MAX_NOTE_TEXT} characters")

        payload = {
            "postInfo": {
                "readPermission": {
                    "type": read_permission_type,
                    "gids": read_permission_gids or [],
                },
            },
            "contents": {
                "contentsStyle": {
                    "textStyle": {
                        "textSizeMode": "NORMAL",
                        "backgroundColor": "#FFFFFF",
                        "textAnimation": "NONE",
                    },
                    "mediaStyle": {"displayType": "GRID_1_A"},
                },
                "stickers": [],
                "locations": [],
                "media": [],
                "text": clean_text,
            },
        }

        prefix = "sn" if home_id[0] == "s" else "mh"
        params = urlencode({"homeId": home_id, "sourceType": source_type})
        url = f"https://{self.client.endpoint}/{prefix}/api/v57/post/create.json?{params}"
        headers = await self._headers()

        try:
            if self._http is not None:
                response = await self._http.post(url, headers=headers, content=json.dumps(payload))
            else:
                async with httpx.AsyncClient(timeout=self.client.config.timeout / 1000) as client:
                    response = await client.post(url, headers=headers, content=json.dumps(payload))
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPError as e:
            raise InternalError("TimelineError", f"note request failed: {e}") from e
        except ValueError as e:
            raise InternalError("TimelineError", f"note response was not JSON: {e}") from e

        if not isinstance(data, dict):
            raise InternalError("TimelineError", "note response had an unexpected shape")
        code = data.get("code")
        if code not in (0, None):
            raise InternalError("TimelineError", str(data.get("message") or f"note request failed (code={code})"))
        return data
