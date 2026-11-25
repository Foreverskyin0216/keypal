"""Tests for the LINE /compact command."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from keypal.channels.line import compact
from keypal.services.omp_chat import OmpChatService
from keypal.services.omp_rpc import COMPACT_TIMEOUT, OmpRpcClient


class _Event:
    def __init__(self) -> None:
        self.reply = AsyncMock()


def test_is_compact_command_accepts_mention() -> None:
    assert compact.is_compact_command("@芊鈴 /compact", "芊鈴", require_mention=True)
    assert compact.is_compact_command("＠芊鈴 /compact", "芊鈴", require_mention=True)
    assert not compact.is_compact_command("/compact", "芊鈴", require_mention=True)
    assert compact.is_compact_command("/compact", "芊鈴", require_mention=False)
    assert not compact.is_compact_command("@芊鈴 /compact extra", "芊鈴", require_mention=True)


async def test_compact_chat_reports_token_savings(monkeypatch) -> None:
    class _Service:
        async def compact(self, user_id: int) -> dict:
            assert user_id > 0
            return {"tokensBefore": 1000, "tokensAfter": 200}

    monkeypatch.setattr(compact, "get_chat_service", lambda chat_id, kind=None: _Service())
    monkeypatch.setattr(compact, "get_reply_lock", lambda chat_id: asyncio.Lock())
    event = _Event()

    await compact.compact_chat("c_chat", is_square=False, event=event)  # type: ignore[arg-type]

    event.reply.assert_awaited_once_with("壓縮完成喵：1,000 → 200 tokens")


async def test_compact_chat_handles_small_session(monkeypatch) -> None:
    class _Service:
        async def compact(self, user_id: int) -> dict:
            raise RuntimeError("Nothing to compact (session too small)")

    monkeypatch.setattr(compact, "get_chat_service", lambda chat_id, kind=None: _Service())
    monkeypatch.setattr(compact, "get_reply_lock", lambda chat_id: asyncio.Lock())
    event = _Event()

    await compact.compact_chat("c_chat", is_square=True, event=event)  # type: ignore[arg-type]

    event.reply.assert_awaited_once_with(text="目前還不需要壓縮喵，context 還很小")


async def test_omp_rpc_compact_uses_long_timeout(monkeypatch) -> None:
    client = OmpRpcClient()
    send = AsyncMock(return_value=("id", {"tokensBefore": 10, "tokensAfter": 5}))
    monkeypatch.setattr(client, "_send", send)

    assert await client.compact() == {"tokensBefore": 10, "tokensAfter": 5}
    send.assert_awaited_once_with("compact", wait_timeout=COMPACT_TIMEOUT)


async def test_omp_chat_service_compact_uses_open_client(monkeypatch) -> None:
    service = OmpChatService(system_prompt="test")
    client = AsyncMock()
    client.compact = AsyncMock(return_value={"tokensBefore": 10, "tokensAfter": 5})
    service._clients[7] = client

    assert await service.compact(7) == {"tokensBefore": 10, "tokensAfter": 5}
    client.compact.assert_awaited_once()
