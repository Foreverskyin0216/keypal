"""Tests for the linepy Timeline/Note service."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from linepy.client.exceptions import InternalError
from linepy.services.timeline import TimelineService


class _FakeResponse:
    def __init__(self, data: dict, status_code: int = 200) -> None:
        self._data = data
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._data


class _FakeHTTP:
    def __init__(self, data: dict, status_code: int = 200) -> None:
        self.data = data
        self.status_code = status_code
        self.calls: list[dict] = []

    async def post(self, url: str, headers: dict[str, str], content: str) -> _FakeResponse:
        self.calls.append({"url": url, "headers": headers, "content": content})
        return _FakeResponse(self.data, self.status_code)


def _client() -> SimpleNamespace:
    channel = SimpleNamespace(
        approve_channel_and_issue_channel_token=AsyncMock(return_value={5: "channel-token"}),
    )
    return SimpleNamespace(
        endpoint="legy.line-apps.com",
        profile=SimpleNamespace(mid="u_me"),
        auth_token="access-token",
        config=SimpleNamespace(timeout=30_000),
        request=SimpleNamespace(user_agent="Line/1.0", system_type="IOS\t1.0\tiOS\t17"),
        channel=channel,
    )


async def test_create_note_post_for_group() -> None:
    fake = _FakeHTTP({"code": 0, "result": {"postId": "p1"}})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    result = await service.create_note_post("c_group", "hello note")

    assert result["code"] == 0
    call = fake.calls[0]
    assert call["url"] == ("https://legy.line-apps.com/mh/api/v57/post/create.json?homeId=c_group&sourceType=TIMELINE")
    assert call["headers"]["x-line-channeltoken"] == "channel-token"
    assert call["headers"]["x-line-mid"] == "u_me"
    assert call["headers"]["x-line-access"] == "access-token"
    assert call["headers"]["x-lhm"] == "POST"
    body = json.loads(call["content"])
    assert body["contents"]["text"] == "hello note"
    assert body["postInfo"]["readPermission"]["type"] == "ALL"


async def test_create_note_post_for_square_uses_sn() -> None:
    fake = _FakeHTTP({"code": 0, "result": {"postId": "p2"}})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    await service.create_note_post("s_square", "square note")

    assert fake.calls[0]["url"] == (
        "https://legy.line-apps.com/sn/api/v57/post/create.json?homeId=s_square&sourceType=TIMELINE"
    )


async def test_create_note_post_rejects_user_home() -> None:
    service = TimelineService(_client())  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="Not support oto"):
        await service.create_note_post("u_user", "hello")


async def test_create_note_post_rejects_empty_text() -> None:
    service = TimelineService(_client())  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="text is required"):
        await service.create_note_post("c_group", "   ")


async def test_create_note_post_rejects_missing_channel_token() -> None:
    client = _client()
    client.channel.approve_channel_and_issue_channel_token = AsyncMock(return_value={})
    service = TimelineService(client)  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="channelAccessToken missing"):
        await service.create_note_post("c_group", "hello")


async def test_create_note_post_raises_on_error_code() -> None:
    fake = _FakeHTTP({"code": 1, "message": "nope"})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="nope"):
        await service.create_note_post("c_group", "hello")
