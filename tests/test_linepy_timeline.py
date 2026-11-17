"""Tests for the linepy Timeline/Note service."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from linepy.client.exceptions import InternalError
from linepy.services.timeline import CHANNEL_TOKEN_TTL_SECONDS, TimelineService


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

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: str | None = None,
    ) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, "headers": headers, "content": content})
        return _FakeResponse(self.data, self.status_code)


class _SequenceHTTP:
    def __init__(self, responses: list[_FakeResponse]) -> None:
        self.responses = responses
        self.calls: list[dict] = []

    async def request(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        content: str | None = None,
    ) -> _FakeResponse:
        self.calls.append({"method": method, "url": url, "headers": headers, "content": content})
        return self.responses.pop(0)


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


async def test_channel_token_is_reused_within_ttl() -> None:
    client = _client()
    fake = _FakeHTTP({"code": 0})
    service = TimelineService(client, http_client=fake)  # type: ignore[arg-type]

    await service.get_note_post("c_group", "p1")
    await service.get_note_post("c_group", "p2")

    client.channel.approve_channel_and_issue_channel_token.assert_awaited_once_with("1341209850")


async def test_channel_token_refreshes_after_ttl() -> None:
    client = _client()
    client.channel.approve_channel_and_issue_channel_token = AsyncMock(
        side_effect=[{5: "channel-token-1"}, {5: "channel-token-2"}]
    )
    fake = _FakeHTTP({"code": 0})
    service = TimelineService(client, http_client=fake)  # type: ignore[arg-type]

    await service.get_note_post("c_group", "p1")
    assert service._channel_token_issued_at is not None
    service._channel_token_issued_at -= CHANNEL_TOKEN_TTL_SECONDS + 1
    await service.get_note_post("c_group", "p2")

    assert client.channel.approve_channel_and_issue_channel_token.await_count == 2
    assert fake.calls[1]["headers"]["x-line-channeltoken"] == "channel-token-2"


async def test_channel_token_cache_is_bound_to_auth_identity() -> None:
    client = _client()
    client.channel.approve_channel_and_issue_channel_token = AsyncMock(
        side_effect=[{5: "channel-token-1"}, {5: "channel-token-2"}]
    )
    fake = _FakeHTTP({"code": 0})
    service = TimelineService(client, http_client=fake)  # type: ignore[arg-type]

    await service.get_note_post("c_group", "p1")
    client.auth_token = "new-access-token"
    await service.get_note_post("c_group", "p2")

    assert client.channel.approve_channel_and_issue_channel_token.await_count == 2
    assert fake.calls[1]["headers"]["x-line-channeltoken"] == "channel-token-2"


async def test_401_invalidates_token_and_retries_once() -> None:
    client = _client()
    client.channel.approve_channel_and_issue_channel_token = AsyncMock(
        side_effect=[{5: "channel-token-1"}, {5: "channel-token-2"}]
    )
    fake = _SequenceHTTP([_FakeResponse({"code": 0}, status_code=401), _FakeResponse({"code": 0})])
    service = TimelineService(client, http_client=fake)  # type: ignore[arg-type]

    await service.get_note_post("c_group", "p1")

    assert len(fake.calls) == 2
    assert fake.calls[0]["headers"]["x-line-channeltoken"] == "channel-token-1"
    assert fake.calls[1]["headers"]["x-line-channeltoken"] == "channel-token-2"
    assert client.channel.approve_channel_and_issue_channel_token.await_count == 2


async def test_401_after_refresh_raises_without_loop() -> None:
    client = _client()
    client.channel.approve_channel_and_issue_channel_token = AsyncMock(
        side_effect=[{5: "channel-token-1"}, {5: "channel-token-2"}]
    )
    fake = _SequenceHTTP(
        [
            _FakeResponse({"code": 0}, status_code=401),
            _FakeResponse({"code": 0}, status_code=401),
        ]
    )
    service = TimelineService(client, http_client=fake)  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="unauthorized after token refresh"):
        await service.get_note_post("c_group", "p1")

    assert len(fake.calls) == 2


async def test_create_note_post_raises_on_error_code() -> None:
    fake = _FakeHTTP({"code": 1, "message": "nope"})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    with pytest.raises(InternalError, match="nope"):
        await service.create_note_post("c_group", "hello")


# Note operations


async def test_get_note_post_uses_get_and_post_id() -> None:
    fake = _FakeHTTP({"code": 0, "result": {"postId": "p1", "text": "hello"}})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    await service.get_note_post("c_group", "p1")

    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == ("https://legy.line-apps.com/mh/api/v57/post/get.json?homeId=c_group&postId=p1")
    assert call["headers"]["x-lhm"] == "GET"
    assert call["content"] is None


async def test_list_note_posts_uses_talkroom_source() -> None:
    fake = _FakeHTTP({"code": 0, "result": {"posts": []}})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    await service.list_note_posts("s_square")

    call = fake.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == (
        "https://legy.line-apps.com/sn/api/v57/post/list.json"
        "?homeId=s_square&sourceType=TALKROOM&likeLimit=0&commentLimit=0"
    )
    assert call["headers"]["x-lhm"] == "GET"


async def test_delete_note_post_posts_with_get_lhm() -> None:
    fake = _FakeHTTP({"code": 0})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    await service.delete_note_post("c_group", "p1")

    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == ("https://legy.line-apps.com/mh/api/v57/post/delete.json?homeId=c_group&postId=p1")
    assert call["headers"]["x-lhm"] == "GET"


async def test_react_note_post_sends_like_type() -> None:
    fake = _FakeHTTP({"code": 0})
    service = TimelineService(_client(), http_client=fake)  # type: ignore[arg-type]

    await service.react_note_post("c_group", "p1", "1001")

    call = fake.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == ("https://legy.line-apps.com/ext/note/nt/api/v57/like/create.json?homeId=c_group")
    assert call["headers"]["x-lhm"] == "POST"
    body = json.loads(call["content"])
    assert body == {"sourceType": "TIMELINE", "likeType": "1001", "contentId": "p1"}
