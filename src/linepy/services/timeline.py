"""LINE Timeline / Note service.

Ports the Note post creation path used by linejs: issue the timeline channel
token, then POST a Note post to /mh (Talk group/room) or /sn (Square).
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING
from urllib.parse import urlencode

import httpx

from ..client.exceptions import InternalError

if TYPE_CHECKING:
    from ..client.base_client import BaseClient

logger = logging.getLogger(__name__)

TIMELINE_CHANNEL_ID = "1341209850"
MAX_NOTE_TEXT = 2000
# The channel token has no expiry in the response we consume, so refresh
# conservatively before the typical one-hour server-side lifetime. A 401
# still invalidates the cache immediately and retries once.
CHANNEL_TOKEN_TTL_SECONDS = 55 * 60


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
        self._channel_token_key: tuple[str, str, str] | None = None
        self._channel_token_issued_at: float | None = None

    def _token_key(self) -> tuple[str, str, str]:
        """Return the identity a channel token is bound to."""
        profile = self.client.profile
        return (
            self.client.auth_token or "",
            profile.mid if profile is not None else "",
            self.client.endpoint,
        )

    def _cached_channel_token(self) -> str | None:
        """Return a still-fresh token for the current identity, if any."""
        if self._channel_token is None or self._channel_token_key != self._token_key():
            return None
        if self._channel_token_issued_at is None:
            return None
        if time.monotonic() - self._channel_token_issued_at >= CHANNEL_TOKEN_TTL_SECONDS:
            return None
        return self._channel_token

    def _invalidate_channel_token(self) -> None:
        """Drop the cached channel token so the next request reissues it."""
        self._channel_token = None
        self._channel_token_key = None
        self._channel_token_issued_at = None

    async def _ensure_channel_token(self) -> str:
        cached = self._cached_channel_token()
        if cached is not None:
            return cached
        result = await self.client.channel.approve_channel_and_issue_channel_token(TIMELINE_CHANNEL_ID)
        token = result.get(5) or result.get("channelAccessToken")
        if not token:
            raise InternalError("TimelineError", "channelAccessToken missing from channel response")
        self._channel_token = str(token)
        self._channel_token_key = self._token_key()
        self._channel_token_issued_at = time.monotonic()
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

    @staticmethod
    def _validate_home(home_id: str) -> None:
        if not home_id:
            raise InternalError("TimelineError", "home_id is required")
        if home_id[0] == "u":
            raise InternalError("TimelineError", "Not support oto")
        if home_id[0] not in {"c", "r", "s"}:
            raise InternalError("TimelineError", f"unsupported note home: {home_id[:1]!r}")

    async def _send_request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: str | None,
    ) -> httpx.Response:
        if self._http is not None:
            return await self._http.request(method, url, headers=headers, content=content)
        async with httpx.AsyncClient(timeout=self.client.config.timeout / 1000) as client:
            return await client.request(method, url, headers=headers, content=content)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        body: dict | None = None,
        lhm: str = "GET",
    ) -> dict:
        headers = await self._headers()
        headers["x-lhm"] = lhm
        content = json.dumps(body) if body is not None else None
        try:
            response = await self._send_request(method, url, headers, content)
            if response.status_code == 401:
                self._invalidate_channel_token()
                headers = await self._headers()
                headers["x-lhm"] = lhm
                response = await self._send_request(method, url, headers, content)
                if response.status_code == 401:
                    raise InternalError("TimelineError", "note request unauthorized after token refresh")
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
        self._validate_home(home_id)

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
        return await self._request("POST", url, body=payload, lhm="POST")

    async def get_note_post(self, home_id: str, post_id: str) -> dict:
        """Read one Note post."""
        self._validate_home(home_id)
        if not post_id:
            raise InternalError("TimelineError", "post_id is required")
        prefix = "sn" if home_id[0] == "s" else "mh"
        params = urlencode({"homeId": home_id, "postId": post_id})
        url = f"https://{self.client.endpoint}/{prefix}/api/v57/post/get.json?{params}"
        return await self._request("GET", url, lhm="GET")

    async def list_note_posts(
        self,
        home_id: str,
        *,
        source_type: str = "TALKROOM",
    ) -> dict:
        """List Note posts for a chat."""
        self._validate_home(home_id)
        prefix = "sn" if home_id[0] == "s" else "mh"
        params = urlencode(
            {
                "homeId": home_id,
                "sourceType": source_type,
                "likeLimit": "0",
                "commentLimit": "0",
            }
        )
        url = f"https://{self.client.endpoint}/{prefix}/api/v57/post/list.json?{params}"
        return await self._request("GET", url, lhm="GET")

    async def delete_note_post(self, home_id: str, post_id: str) -> dict:
        """Delete a Note post."""
        self._validate_home(home_id)
        if not post_id:
            raise InternalError("TimelineError", "post_id is required")
        prefix = "sn" if home_id[0] == "s" else "mh"
        params = urlencode({"homeId": home_id, "postId": post_id})
        url = f"https://{self.client.endpoint}/{prefix}/api/v57/post/delete.json?{params}"
        return await self._request("POST", url, lhm="GET")

    async def react_note_post(
        self,
        home_id: str,
        post_id: str,
        like_type: str,
        *,
        source_type: str = "TIMELINE",
    ) -> dict:
        """React to a Note post with a LINE like type."""
        self._validate_home(home_id)
        if not post_id:
            raise InternalError("TimelineError", "post_id is required")
        params = urlencode({"homeId": home_id})
        url = f"https://{self.client.endpoint}/ext/note/nt/api/v57/like/create.json?{params}"
        body = {
            "sourceType": source_type,
            "likeType": like_type,
            "contentId": post_id,
        }
        return await self._request("POST", url, body=body, lhm="POST")
