"""Tests for linepy service changes ported from linejs."""

from __future__ import annotations

import json
from base64 import b64encode
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nacl.public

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


async def test_e2ee_verify_registers_new_key_with_server_allocated_id() -> None:
    client = _FakeE2EEClient()
    client.profile = SimpleNamespace(mid="u_self")
    client.talk.get_e2ee_public_keys = AsyncMock(return_value=[{2: 99, 4: b"another-device", 5: 100}])
    client.talk.register_e2ee_public_key = AsyncMock(return_value={2: 100})
    client.get_reqseq = AsyncMock(return_value=42)
    e2ee = E2EE(client)  # type: ignore[arg-type]

    assert await e2ee.verify_and_sync_e2ee_key() is True

    call = client.talk.register_e2ee_public_key.await_args
    assert call.kwargs["key_id"] == 0
    stored = json.loads(client.storage.data["e2eeKeys:100"])
    assert stored["keyId"] == 100


async def test_e2ee_verify_uses_newest_server_key_not_older_local_match() -> None:
    client = _FakeE2EEClient()
    client.profile = SimpleNamespace(mid="u_self")
    private_key = nacl.public.PrivateKey.generate()
    client.storage.data["e2eeKeys:7"] = json.dumps(
        {
            "keyId": 7,
            "privKey": b64encode(bytes(private_key)).decode(),
            "pubKey": b64encode(bytes(private_key.public_key)).decode(),
        }
    )
    client.talk.get_e2ee_public_keys = AsyncMock(
        return_value=[
            {2: 7, 4: bytes(private_key.public_key), 5: 100},
            {2: 99, 4: b"another-device", 5: 200},
        ]
    )
    client.talk.register_e2ee_public_key = AsyncMock(return_value={2: 100})
    client.get_reqseq = AsyncMock(return_value=42)
    e2ee = E2EE(client)  # type: ignore[arg-type]

    assert await e2ee.verify_and_sync_e2ee_key() is True
    assert client.talk.register_e2ee_public_key.await_args.kwargs["key_id"] == 0


async def test_e2ee_verify_accepts_newest_matching_local_key() -> None:
    client = _FakeE2EEClient()
    client.profile = SimpleNamespace(mid="u_self")
    private_key = nacl.public.PrivateKey.generate()
    key_data = {
        "keyId": 7,
        "privKey": b64encode(bytes(private_key)).decode(),
        "pubKey": b64encode(bytes(private_key.public_key)).decode(),
    }
    client.storage.data["e2eeKeys:7"] = json.dumps(key_data)
    client.talk.get_e2ee_public_keys = AsyncMock(
        return_value=[
            {2: 6, 4: b"older-device", 5: 100},
            {2: 7, 4: bytes(private_key.public_key), 5: 200},
        ]
    )
    client.talk.register_e2ee_public_key = AsyncMock()
    e2ee = E2EE(client)  # type: ignore[arg-type]

    assert await e2ee.verify_and_sync_e2ee_key() is False
    client.talk.register_e2ee_public_key.assert_not_awaited()


async def test_decode_e2ee_key_v1_stores_every_keychain_generation() -> None:
    from Crypto.Cipher import AES

    from linepy.thrift import write_struct

    client = _FakeE2EEClient()
    client.profile = SimpleNamespace(mid="u_self")
    e2ee = E2EE(client)  # type: ignore[arg-type]

    secret = nacl.public.PrivateKey.generate()
    server = nacl.public.PrivateKey.generate()
    entries = []
    for key_id in (7, 9):
        key = nacl.public.PrivateKey.generate()
        entries.append(
            [
                [8, 2, key_id],
                [11, 4, bytes(key.public_key)],
                [11, 5, bytes(key)],
            ]
        )
    keychain = write_struct([[15, 1, [12, entries]]], 4)
    keychain += b"\x00" * ((16 - len(keychain) % 16) % 16)

    shared = e2ee.generate_shared_secret(bytes(secret), bytes(server.public_key))
    aes_key = e2ee.get_sha256_sum(shared, b"Key")
    aes_iv = e2ee.xor(e2ee.get_sha256_sum(shared, b"IV"))
    encrypted = AES.new(aes_key, AES.MODE_CBC, aes_iv).encrypt(keychain)

    result = await e2ee.decode_e2ee_key_v1(
        {
            "encryptedKeyChain": b64encode(encrypted).decode(),
            "keyId": 7,
            "publicKey": b64encode(bytes(server.public_key)).decode(),
            "e2eeVersion": "2",
        },
        bytes(secret),
    )

    assert result is not None
    assert result["keyId"] == 7
    assert "e2eeKeys:7" in client.storage.data
    assert "e2eeKeys:9" in client.storage.data


async def test_square_event_request_uses_correct_token_fields() -> None:
    client = _FakeClient()
    svc = SquareService(client)  # type: ignore[arg-type]

    await svc.fetch_square_chat_events(
        "s_chat",
        sync_token="sync",
        continuation_token="cont",
        thread_mid="thread",
        limit=50,
        direction=2,
    )

    request_data = client.request.calls[0][0][0][0][2]
    assert [11, 2, "s_chat"] in request_data
    assert [11, 3, "sync"] in request_data
    assert [11, 7, "cont"] in request_data
    assert [11, 9, "thread"] in request_data
