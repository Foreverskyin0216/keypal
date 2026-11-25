"""Tests for bashkit Mermaid rendering and image upload builtins."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

pytest.importorskip("bashkit")

from keypal.tools import bashkit_tool, mermaid_render  # noqa: E402
from keypal.tools.bashkit_tool import run_bashkit  # noqa: E402
from keypal.tools.context import ChannelContext  # noqa: E402
from keypal.tools.server import set_active_ctx  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"diagram"


class _FakeClient:
    def __init__(self) -> None:
        self.base = type("B", (), {})()
        self.base.obs = AsyncMock()
        self.base.talk = AsyncMock()


class _FakeDmEvent:
    to_type = 0
    from_mid = "u" + "1" * 32
    to_mid = "c" + "2" * 32
    is_my_message = False

    def __init__(self) -> None:
        self._client = _FakeClient()


@pytest.fixture(autouse=True)
def _reset_state():
    bashkit_tool._calls.clear()
    set_active_ctx(None)
    yield
    bashkit_tool._calls.clear()
    set_active_ctx(None)


async def test_mermaid_builtin_renders_and_uploads(monkeypatch) -> None:
    event = _FakeDmEvent()
    ctx = ChannelContext(
        channel="line",
        chat_id=event.to_mid,
        user_id=event.from_mid,
        raw=event,
    )
    set_active_ctx(ctx)
    monkeypatch.setattr(mermaid_render, "render_mermaid_png", AsyncMock(return_value=PNG))

    result = await run_bashkit(
        {
            "commands": (
                "printf 'flowchart LR\\nA-->B\\n' > /tmp/a.mmd\n"
                "mermaid /tmp/a.mmd /tmp/a.png\n"
                "send_image /tmp/a.png '架構圖'\n"
            )
        }
    )

    text = result["content"][0]["text"]
    assert result.get("is_error") is not True
    assert "wrote /tmp/a.png" in text
    assert "Sent image a.png." in text
    call = event._client.base.obs.upload_talk_image.await_args
    assert call.kwargs["data"] == PNG
    assert call.kwargs["filename"] == "a.png"
    assert call.kwargs["to"] == event.from_mid
    event._client.base.talk.send_message.assert_awaited_once()
    assert event._client.base.talk.send_message.await_args.kwargs["text"] == "架構圖"
    assert ctx.sent_messages == 2


async def test_send_image_rejects_non_image(monkeypatch) -> None:
    event = _FakeDmEvent()
    set_active_ctx(
        ChannelContext(
            channel="line",
            chat_id=event.to_mid,
            user_id=event.from_mid,
            raw=event,
        )
    )
    monkeypatch.setattr(mermaid_render, "render_mermaid_png", AsyncMock(return_value=PNG))

    result = await run_bashkit({"commands": ("printf 'not an image' > /tmp/a.txt\nsend_image /tmp/a.txt\n")})

    assert result["is_error"] is True
    assert "PNG or JPEG" in result["content"][0]["text"]
    event._client.base.obs.upload_talk_image.assert_not_awaited()


async def test_mermaid_builtin_requires_two_arguments(monkeypatch) -> None:
    event = _FakeDmEvent()
    set_active_ctx(
        ChannelContext(
            channel="line",
            chat_id=event.to_mid,
            user_id=event.from_mid,
            raw=event,
        )
    )

    result = await run_bashkit({"commands": "mermaid /tmp/a.mmd\n"})

    assert result["is_error"] is True
    assert "usage: mermaid" in result["content"][0]["text"]
