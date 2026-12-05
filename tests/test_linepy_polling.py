"""Tests for Talk polling batch delivery and cursor handling."""

from __future__ import annotations

import asyncio

from linepy.client.client import Client


def _message_op(revision: int, message_id: str, message: dict | None = None) -> dict:
    return {
        1: revision,
        3: 26,  # RECEIVE_MESSAGE
        20: message
        if message is not None
        else {
            1: "u_alice",
            2: "u_me",
            3: 0,  # USER
            4: message_id,
            10: f"text-{message_id}",
            15: 0,  # NONE
            18: {},
        },
    }


def _sync_response(
    operations: list[dict],
    *,
    has_more: bool = False,
    next_revision: int | None = None,
) -> dict:
    result: dict = {1: {1: operations, 2: has_more}}
    if next_revision is not None:
        result[2] = {2: next_revision}
    return result


class _FakeE2EE:
    async def decrypt_e2ee_message(self, message: dict) -> dict:
        return message


class _FakeTalk:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls: list[int] = []

    async def sync(self, **kwargs: object) -> dict:
        self.calls.append(int(kwargs.get("revision", 0)))
        if not self._responses:
            raise asyncio.CancelledError()
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeBase:
    def __init__(self, responses: list[dict]) -> None:
        self.auth_token = "token"
        self.talk = _FakeTalk(responses)
        self.e2ee = _FakeE2EE()


async def _collect_messages(client: Client) -> list[str]:
    seen: list[str] = []

    async def handler(message: object) -> None:
        seen.append(message.id)  # type: ignore[attr-defined]

    client.on("message", handler)
    await client._listen_talk()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    return seen


async def test_listen_talk_emits_every_operation_in_a_batch() -> None:
    base = _FakeBase(
        [
            _sync_response(
                [
                    _message_op(10, "m10"),
                    _message_op(11, "m11"),
                    _message_op(12, "m12"),
                ]
            )
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    assert await _collect_messages(client) == ["m10", "m11", "m12"]


async def test_listen_talk_keeps_processing_after_a_bad_operation() -> None:
    base = _FakeBase(
        [
            _sync_response(
                [
                    _message_op(10, "m10"),
                    {1: 11, 3: 26, 20: None},  # malformed message struct
                    _message_op(12, "m12"),
                ]
            )
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    assert await _collect_messages(client) == ["m10", "m12"]


async def test_listen_talk_does_not_skip_remaining_ops_on_full_sync() -> None:
    base = _FakeBase(
        [
            _sync_response(
                [_message_op(10, "m10"), _message_op(11, "m11")],
                has_more=True,
                next_revision=99,
            )
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    await _collect_messages(client)

    # The second poll must resume from the last processed operation, not the
    # full-sync cursor that is still ahead of undelivered operations.
    assert base.talk.calls == [0, 11]


async def test_listen_talk_advances_to_full_sync_cursor_after_draining() -> None:
    base = _FakeBase(
        [
            _sync_response(
                [_message_op(10, "m10"), _message_op(11, "m11")],
                has_more=False,
                next_revision=99,
            )
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    await _collect_messages(client)

    # No operations remain, so the full-sync cursor is safe to apply.
    assert base.talk.calls == [0, 99]


async def test_listen_talk_keeps_cursor_after_sync_session_expiry() -> None:
    from linepy.client.exceptions import InternalError

    base = _FakeBase(
        [
            _sync_response([_message_op(10, "m10")]),
            InternalError("SYNC_SESSION_EXPIRED", "HTTP 410 on /SYNC4"),
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    async def refresh() -> bool:
        raise AssertionError("routine SYNC4 expiry must not refresh the token")

    client._try_refresh_and_recover = refresh  # type: ignore[method-assign]
    await client._listen_talk()

    # A routine long-poll 410 is a reconnect, not a cursor reset.
    assert base.talk.calls == [0, 10, 10]


async def test_listen_talk_resets_cursor_after_auth_error() -> None:
    from linepy.client.exceptions import InternalError

    base = _FakeBase(
        [
            _sync_response([_message_op(10, "m10")]),
            InternalError("AUTHENTICATION_FAILED", "HTTP 410 on /SYNC4"),
        ]
    )
    client = Client(base)  # type: ignore[arg-type]

    async def refresh() -> bool:
        return True

    client._try_refresh_and_recover = refresh  # type: ignore[method-assign]
    await client._listen_talk()

    # First sync starts at 0 and advances to 10; after the 410 + refresh the
    # listener must restart from 0 instead of retrying the dead cursor.
    assert base.talk.calls == [0, 10, 0]
