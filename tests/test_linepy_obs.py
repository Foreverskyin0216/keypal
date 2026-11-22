"""Tests for OBS upload routing (Talk vs Square)."""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

from linepy.obs.obs import OBS


class _FakeResponse:
    status_code = 200
    headers = {"x-obs-oid": "obj-1", "x-obs-hash": "hash-1"}
    text = ""


class _FakeHTTP:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def post(self, url: str, *, content: bytes, headers: dict[str, str]) -> _FakeResponse:
        self.calls.append({"url": url, "content": content, "headers": headers})
        return _FakeResponse()


class _FakeClient:
    auth_token = "token"
    system_type = "IOS\t1.0\tiOS\t17"

    def __init__(self) -> None:
        self.http = _FakeHTTP()
        self.request = SimpleNamespace(get_http_client=self._get_http_client)

    async def _get_http_client(self) -> _FakeHTTP:
        return self.http

    async def get_reqseq(self, name: str = "talk") -> int:
        return 42


async def test_square_image_uses_g2_reqseq_path() -> None:
    client = _FakeClient()
    obs = OBS(client)  # type: ignore[arg-type]

    await obs.upload_obj_talk(to="m_square_chat", obj_type="image", data=b"png", filename="whale.png")

    call = client.http.calls[0]
    assert call["url"] == "https://obs.line-apps.com/r/g2/m/reqseq"
    params = json.loads(base64.b64decode(call["headers"]["x-obs-params"]))
    assert params["oid"] == "reqseq"
    assert params["tomid"] == "m_square_chat"
    assert params["reqseq"] == "42"


async def test_talk_image_uses_talk_reqseq_path() -> None:
    client = _FakeClient()
    obs = OBS(client)  # type: ignore[arg-type]

    await obs.upload_obj_talk(to="c_group", obj_type="image", data=b"png", filename="whale.png")

    call = client.http.calls[0]
    assert call["url"] == "https://obs.line-apps.com/r/talk/m/reqseq"
    params = json.loads(base64.b64decode(call["headers"]["x-obs-params"]))
    assert params["oid"] == "reqseq"
    assert params["tomid"] == "c_group"


def test_e2ee_media_decrypts_hkdf_aes_ctr_hmac() -> None:
    import hmac

    from Crypto.Cipher import AES
    from Crypto.Hash import SHA256
    from Crypto.Protocol.KDF import HKDF

    from linepy.obs.obs import decrypt_e2ee_media

    key_material = bytes(range(32))
    plaintext = b"secret media payload"
    derived = HKDF(key_material, 76, b"", SHA256, context=b"FileEncryption")
    enc_key = derived[:32]
    mac_key = derived[32:64]
    nonce = derived[64:76] + b"\0" * 4
    cipher = AES.new(
        enc_key,
        AES.MODE_CTR,
        nonce=nonce[:12],
        initial_value=int.from_bytes(nonce[12:], "big"),
    )
    ciphertext = cipher.encrypt(plaintext)
    signature = hmac.new(mac_key, ciphertext, "sha256").digest()

    assert decrypt_e2ee_media(ciphertext + signature, key_material) == plaintext
