"""Tests for the LINE /architecture command."""

from __future__ import annotations

from unittest.mock import AsyncMock

from keypal.channels.line import architecture


class _FakeTalkClient:
    def __init__(self) -> None:
        self.base = type("B", (), {})()
        self.base.obs = AsyncMock()


class _FakeSquareClient:
    def __init__(self) -> None:
        self.base = type("B", (), {})()
        self.base.square = AsyncMock()


class _FakeTalkEvent:
    def __init__(self, *, to_type: int = 2, to_mid: str = "c_group", from_mid: str = "u_alice") -> None:
        self.to_type = to_type
        self.to_mid = to_mid
        self.from_mid = from_mid
        self.is_my_message = False
        self._client = _FakeTalkClient()
        self.reply = AsyncMock()


class _FakeSquareEvent:
    def __init__(self, *, square_chat_mid: str = "m_chat") -> None:
        self.square_chat_mid = square_chat_mid
        self._client = _FakeSquareClient()
        self.reply = AsyncMock()


def test_is_architecture_command_accepts_mention() -> None:
    assert architecture.is_architecture_command("@芊鈴 /architecture", "芊鈴", require_mention=True)
    assert architecture.is_architecture_command("＠芊鈴 /architecture", "芊鈴", require_mention=True)
    assert not architecture.is_architecture_command("/architecture", "芊鈴", require_mention=True)
    assert architecture.is_architecture_command("/architecture", "芊鈴", require_mention=False)
    assert not architecture.is_architecture_command("@芊鈴 /architecture extra", "芊鈴", require_mention=True)


def test_architecture_assets_exist() -> None:
    assert architecture.ASSET_MMD.is_file()
    assert architecture.ASSET_PNG.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")


async def test_send_architecture_to_talk_group() -> None:
    event = _FakeTalkEvent(to_type=2, to_mid="c_group")
    assert await architecture.send_architecture(event, is_square=False) is True

    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["to"] == "c_group"
    assert call.kwargs["filename"] == "keypal-architecture.png"
    assert call.kwargs["data"].startswith(b"\x89PNG")
    assert call.kwargs["e2ee"] is False
    event.reply.assert_not_awaited()


async def test_send_architecture_to_talk_dm_uses_sender_mid() -> None:
    event = _FakeTalkEvent(to_type=0, to_mid="u_self", from_mid="u_alice")
    assert await architecture.send_architecture(event, is_square=False) is True

    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["to"] == "u_alice"


async def test_send_architecture_to_square() -> None:
    event = _FakeSquareEvent(square_chat_mid="m_chatX")
    assert await architecture.send_architecture(event, is_square=True) is True

    call = event._client.base.square.send_image.await_args
    assert call.kwargs["square_chat_mid"] == "m_chatX"
    assert call.kwargs["filename"] == "keypal-architecture.png"
    assert call.kwargs["data"].startswith(b"\x89PNG")
    event.reply.assert_not_awaited()


async def test_send_architecture_reports_failure() -> None:
    event = _FakeTalkEvent()
    event._client.base.obs.upload_talk_image = AsyncMock(side_effect=RuntimeError("boom"))

    assert await architecture.send_architecture(event, is_square=False) is False
    event.reply.assert_awaited_once()
    assert "失敗" in event.reply.await_args.args[0]


async def test_send_architecture_reports_missing_asset(monkeypatch, tmp_path) -> None:
    event = _FakeTalkEvent()
    monkeypatch.setattr(architecture, "ASSET_PNG", tmp_path / "missing.png")

    assert await architecture.send_architecture(event, is_square=False) is False
    event.reply.assert_awaited_once()
    assert "不存在" in event.reply.await_args.args[0]
