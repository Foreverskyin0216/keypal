"""Tests for linepy service changes ported from linejs."""

from __future__ import annotations

from base64 import b64encode
from unittest.mock import AsyncMock

from linepy.e2ee.e2ee import E2EE
from linepy.services.square import SquareService
from linepy.services.talk import TalkService


class _FakeRequest:
    def __init__(self, responses):
        self._responses = list(responses) if isinstance(responses, list) else None
        self._single = responses if self._responses is None else None
        self.calls: list[tuple[tuple, dict]] = []

    async def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self._responses is not None:
            return self._responses.pop(0)
        return self._single


class _FakeClient:
    def __init__(self, responses=None):
        self.request = _FakeRequest(responses if responses is not None else {})
        self.obs = AsyncMock()
        self.reqseq = 42

    async def get_reqseq(self, name: str = "talk") -> int:
        return self.reqseq


async def test_talk_react_uses_monotonic_reqseq() -> None:
    client = _FakeClient()
    svc = TalkService(client)  # type: ignore[arg-type]

    await svc.react(message_id=123, reaction_type=2)

    payload = client.request.calls[0][0][0]
    assert payload[0][2][0] == [8, 1, 42]


async def test_talk_react_accepts_explicit_reqseq() -> None:
    client = _FakeClient()
    svc = TalkService(client)  # type: ignore[arg-type]

    await svc.react(message_id=123, reaction_type=2, req_seq=7)

    payload = client.request.calls[0][0][0]
    assert payload[0][2][0] == [8, 1, 7]


async def test_get_contacts_batches_in_chunks_of_100() -> None:
    client = _FakeClient([[], [], []])
    svc = TalkService(client)  # type: ignore[arg-type]

    mids = [f"u{i}" for i in range(250)]
    await svc.get_contacts(mids)

    assert len(client.request.calls) == 3
    batches = [call[0][0][0][2][1] for call in client.request.calls]
    assert [len(batch) for batch in batches] == [100, 100, 50]
    assert batches[0][0] == "u0"
    assert batches[-1][-1] == "u249"


async def test_get_contacts_returns_empty_without_mids() -> None:
    client = _FakeClient([])
    svc = TalkService(client)  # type: ignore[arg-type]

    assert await svc.get_contacts([]) == []
    assert client.request.calls == []


async def test_square_send_image_uses_reqseq_upload() -> None:
    client = _FakeClient()
    svc = SquareService(client)  # type: ignore[arg-type]

    await svc.send_image("c_chat", b"png", "image.png")

    client.obs.upload_obj_talk.assert_awaited_once_with(
        to="c_chat",
        obj_type="image",
        data=b"png",
        oid=None,
        filename="image.png",
    )


class _FakeStorage:
    def __init__(self):
        self.data = {}

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value

    async def delete(self, key):
        self.data.pop(key, None)


class _FakeE2EEClient:
    def __init__(self):
        self.storage = _FakeStorage()
        self.talk = type("T", (), {})()
        self.talk.negotiate_e2ee_public_key = AsyncMock()
        self.profile = None

    def get_to_type(self, mid):
        return 0


async def test_e2ee_public_key_cache_is_scoped_by_mid() -> None:
    client = _FakeE2EEClient()

    async def negotiate(mid):
        return {3: 2, 2: {2: 1, 4: f"key-{mid}".encode()}}

    client.talk.negotiate_e2ee_public_key.side_effect = negotiate
    e2ee = E2EE(client)  # type: ignore[arg-type]

    assert await e2ee.get_e2ee_local_public_key("u_alice", 1) == b"key-u_alice"
    assert await e2ee.get_e2ee_local_public_key("u_bob", 1) == b"key-u_bob"

    assert client.storage.data["e2eePublicKeys:u_alice:1"] == b64encode(b"key-u_alice").decode()
    assert client.storage.data["e2eePublicKeys:u_bob:1"] == b64encode(b"key-u_bob").decode()
