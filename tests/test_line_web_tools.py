"""Tests for the LINE web_read and send_image_url host tools."""

from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest

from keypal.tools.context import ChannelContext, bind
from keypal.tools.line import web

JPEG = b"\xff\xd8\xff\xe0" + b"test-image"


def _mock_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_private_urls_are_rejected() -> None:
    with pytest.raises(web.WebReadError):
        await web.ensure_public_url("http://127.0.0.1/secret")
    with pytest.raises(web.WebReadError):
        await web.ensure_public_url("http://localhost/secret")
    with pytest.raises(web.WebReadError):
        await web.ensure_public_url("file:///etc/passwd")


async def test_x_status_uses_oembed(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        assert "publish.twitter.com/oembed" in str(request.url)
        return httpx.Response(
            200,
            json={
                "author_name": "OpenAI",
                "html": "<blockquote><p>Hello from X</p>— OpenAI</blockquote>",
            },
        )

    async with _mock_client(handler) as client:
        result = await web.read_web("https://x.com/OpenAI/status/123", http_client=client)

    assert result.site == "x"
    assert "Hello from X" in result.content


async def test_instagram_post_uses_embed_and_media_url(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        assert "r.jina.ai/https://www.instagram.com/p/ABC123/embed/captioned/" in str(request.url)
        return httpx.Response(
            200,
            text=("Title: Instagram\n\nMarkdown Content:\n![Image](https://cdn.example.com/post.jpg)\nCaption text"),
        )

    async with _mock_client(handler) as client:
        result = await web.read_web("https://www.instagram.com/p/ABC123/", http_client=client)

    assert result.site == "instagram"
    assert "Caption text" in result.content
    assert "https://www.instagram.com/p/ABC123/media/?size=l" in result.image_urls
    assert "https://cdn.example.com/post.jpg" in result.image_urls


async def test_facebook_post_uses_plugin_embed(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        assert "facebook.com/plugins/post.php" in str(request.url)
        return httpx.Response(
            200,
            text=("Title: Facebook\n\nMarkdown Content:\n![Image](https://scontent.example.com/post.jpg)\nPost text"),
        )

    async with _mock_client(handler) as client:
        result = await web.read_web(
            "https://www.facebook.com/openai/posts/123/",
            http_client=client,
        )

    assert result.site == "facebook"
    assert "Post text" in result.content
    assert "https://scontent.example.com/post.jpg" in result.image_urls


async def test_threads_post_uses_jina_signed_images(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        assert "r.jina.ai/https://www.threads.com/@openai/post/ABC123/" in str(request.url)
        return httpx.Response(
            200,
            text=(
                "Title: Threads post\n\nMarkdown Content:\n"
                "![avatar](https://scontent.example.com/v/t51.82787-19/avatar.jpg)\n"
                "![post](https://scontent.example.com/v/t51.82787-15/post.jpg)\n"
                "Post text\nLog in or sign up for Threads\nfooter"
            ),
        )

    async with _mock_client(handler) as client:
        result = await web.read_web(
            "https://www.threads.com/@openai/post/ABC123/",
            http_client=client,
        )

    assert result.site == "threads"
    assert "Post text" in result.content
    assert "footer" not in result.content
    assert result.image_urls == ("https://scontent.example.com/v/t51.82787-15/post.jpg",)


async def test_dcard_block_is_reported(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="Title: Just a moment...\n\nJust a moment...")

    async with _mock_client(handler) as client:
        with pytest.raises(web.WebReadError, match="Dcard"):
            await web.read_web("https://www.dcard.tw/f/tech", http_client=client)


async def test_generic_page_falls_back_to_direct_html(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        if "r.jina.ai" in str(request.url):
            return httpx.Response(403)
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text='<html><title>Example</title><img src="/image.png">Body text</html>',
        )

    async with _mock_client(handler) as client:
        result = await web.read_web("https://example.com/page", http_client=client)

    assert result.title == "Example"
    assert "Body text" in result.content
    assert "https://example.com/image.png" in result.image_urls


async def test_download_image_accepts_jpeg(monkeypatch) -> None:
    monkeypatch.setattr(web, "ensure_public_url", AsyncMock())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "image/jpeg"}, content=JPEG)

    async with _mock_client(handler) as client:
        image = await web._download_image("https://example.com/photo.jpg", http_client=client)

    assert image.data == JPEG
    assert image.filename == "photo.jpg"


async def test_web_read_attaches_first_image(monkeypatch) -> None:
    ctx = ChannelContext(channel="line", chat_id="m" + "1" * 32, user_id="u" + "2" * 32, raw=object())
    result = web.WebReadResult(
        site="threads",
        title="Threads post",
        content="Post text",
        image_urls=("https://scontent.example.com/post.jpg",),
    )
    monkeypatch.setattr(web, "read_web", AsyncMock(return_value=result))
    monkeypatch.setattr(
        web,
        "_download_image",
        AsyncMock(return_value=web.DownloadedImage(data=JPEG, filename="post.jpg")),
    )

    with bind(ctx):
        payload = await web._web_read({"url": "https://www.threads.com/@x/post/1"})

    assert payload.get("is_error") is None
    assert payload["content"][0]["type"] == "text"
    assert payload["content"][1]["type"] == "image"
    assert payload["content"][1]["mimeType"] == "image/jpeg"


async def test_web_read_image_returns_image_block(monkeypatch) -> None:
    ctx = ChannelContext(channel="line", chat_id="m" + "1" * 32, user_id="u" + "2" * 32, raw=object())
    monkeypatch.setattr(
        web,
        "_download_image",
        AsyncMock(return_value=web.DownloadedImage(data=JPEG, filename="photo.jpg")),
    )

    with bind(ctx):
        result = await web._web_read_image({"url": "https://example.com/photo.jpg"})

    assert result.get("is_error") is None
    blocks = result["content"]
    assert blocks[0]["type"] == "text"
    assert blocks[1]["type"] == "image"
    assert blocks[1]["mimeType"] == "image/jpeg"
    assert blocks[1]["data"]


async def test_send_image_url_uses_line_upload(monkeypatch) -> None:
    class FakeSquare:
        send_image = AsyncMock(return_value={})
        send_message = AsyncMock(return_value={})

    class FakeClient:
        def __init__(self) -> None:
            self.base = type("Base", (), {"square": FakeSquare()})()

    class FakeEvent:
        def __init__(self) -> None:
            self.square_chat_mid = "m" + "1" * 32
            self.from_mid = "u" + "2" * 32
            self._client = FakeClient()

    event = FakeEvent()
    ctx = ChannelContext(channel="line", chat_id=event.square_chat_mid, user_id=event.from_mid, raw=event)
    monkeypatch.setattr(
        web,
        "_download_image",
        AsyncMock(return_value=web.DownloadedImage(data=JPEG, filename="photo.jpg")),
    )

    with bind(ctx):
        result = await web._send_image_url({"url": "https://example.com/photo.jpg", "caption": "hi"})

    assert result.get("is_error") is None
    event._client.base.square.send_image.assert_awaited_once()
    event._client.base.square.send_message.assert_awaited_once()
