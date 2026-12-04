"""LINE web-reading and remote-image host tools.

`web_read` fills the gap between OMP's static `read` and a full browser:
site-specific embed/oEmbed endpoints for social posts, then Jina Reader for
generic pages. `send_image_url` downloads a public image and reuses the LINE
image upload path.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import html
import ipaddress
import logging
import re
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import quote, urljoin, urlparse

import httpx

from keypal.tools.line.common import _error, _line_ctx
from keypal.tools.line.images import send_line_image_bytes

logger = logging.getLogger(__name__)

JINA_READER = "https://r.jina.ai/"
MAX_TEXT_CHARS = 7000
MAX_IMAGES = 8
MAX_IMAGE_BYTES = 5 * 1024 * 1024
# RPC host-tool result frames are capped at 1 MiB; keep base64 plus metadata
# comfortably below that so the image reaches the model intact.
MAX_VISION_IMAGE_BYTES = 700_000
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
)
_HEADERS = {"User-Agent": _USER_AGENT}
_IMAGE_HEADERS = {"User-Agent": _USER_AGENT, "Accept": "image/png,image/jpeg,image/*"}
_BLOCK_MARKERS = (
    "just a moment",
    "target url returned error 403",
    "you've been blocked",
    "access denied",
    "需要確認您的連線是安全的",
)
_PRIVATE_HOSTS = {"localhost", "localhost.localdomain", "metadata.google.internal"}


class WebReadError(RuntimeError):
    """Raised when a URL cannot be read through the supported readers."""


@dataclass(frozen=True)
class WebReadResult:
    site: str
    title: str
    content: str
    image_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class DownloadedImage:
    data: bytes
    filename: str


@contextlib.asynccontextmanager
async def _http_client(client: httpx.AsyncClient | None) -> AsyncIterator[httpx.AsyncClient]:
    if client is not None:
        yield client
        return
    async with httpx.AsyncClient(timeout=35.0, headers=_HEADERS) as active:
        yield active


def _is_private_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


async def ensure_public_url(url: str) -> None:
    """Reject non-HTTP and private/loopback targets before fetching."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise WebReadError("Only public http(s) URLs are supported.")
    host = parsed.hostname.lower().rstrip(".")
    if host in _PRIVATE_HOSTS or host.endswith(".local"):
        raise WebReadError("Private or local network URLs are not allowed.")
    if _is_private_ip(host):
        raise WebReadError("Private or local network URLs are not allowed.")

    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise WebReadError(f"Could not resolve {host}: {exc}") from exc
    for info in infos:
        address = info[4][0]
        if _is_private_ip(address):
            raise WebReadError("Private or local network URLs are not allowed.")


async def _get_follow(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    max_redirects: int = 4,
) -> httpx.Response:
    current = url
    for _ in range(max_redirects + 1):
        await ensure_public_url(current)
        response = await client.get(current, headers=headers, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                return response
            current = urljoin(current, location)
            continue
        return response
    raise WebReadError("Too many redirects.")


def _site_kind(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host in {"x.com", "www.x.com", "twitter.com", "www.twitter.com", "mobile.twitter.com"}:
        return "x"
    if host in {"instagram.com", "www.instagram.com"}:
        return "instagram"
    if host in {"facebook.com", "www.facebook.com", "m.facebook.com", "mbasic.facebook.com"}:
        return "facebook"
    if host in {"threads.com", "www.threads.com", "threads.net", "www.threads.net"}:
        return "threads"
    if host == "dcard.tw" or host.endswith(".dcard.tw"):
        return "dcard"
    return "generic"


def _extract_markdown_images(text: str) -> tuple[str, ...]:
    found = re.findall(r"!\[[^\]]*\]\((https?://[^)\s]+)", text)
    return tuple(dict.fromkeys(found))


def _jina_body(text: str) -> tuple[str, str]:
    """Split Jina's envelope into (title, markdown body)."""
    title = ""
    body = text
    for line in text.splitlines()[:6]:
        if line.startswith("Title:"):
            title = line[len("Title:") :].strip()
        if line.startswith("Markdown Content:"):
            body = text.split("Markdown Content:", 1)[1].lstrip()
            break
    return title, body


def _looks_blocked(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _BLOCK_MARKERS)


def _strip_html(value: str) -> str:
    value = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", value)
    value = re.sub(r"(?s)<[^>]+>", " ", value)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def _extract_html_images(value: str) -> tuple[str, ...]:
    found = re.findall(r"""(?is)<img[^>]+src=["']([^"']+)["']""", value)
    found += re.findall(r"""(?is)<meta[^>]+property=["']og:image["'][^>]+content=["']([^"']+)["']""", value)
    return tuple(dict.fromkeys(found))


async def _read_jina(client: httpx.AsyncClient, url: str) -> WebReadResult:
    await ensure_public_url(url)
    response = await client.get(JINA_READER + url, headers=_HEADERS, follow_redirects=True)
    if response.status_code >= 400:
        raise WebReadError(f"Jina Reader returned HTTP {response.status_code}.")
    text = response.text.strip()
    if not text:
        raise WebReadError("Jina Reader returned an empty page.")
    if _looks_blocked(text):
        raise WebReadError("The target page is blocked by a login or bot challenge.")
    title, body = _jina_body(text)
    images = _extract_markdown_images(body)
    return WebReadResult("generic", title, body[:MAX_TEXT_CHARS], images[:MAX_IMAGES])


async def _read_direct(client: httpx.AsyncClient, url: str) -> WebReadResult:
    response = await _get_follow(client, url, headers=_HEADERS)
    if response.status_code >= 400:
        raise WebReadError(f"Direct fetch returned HTTP {response.status_code}.")
    content_type = response.headers.get("content-type", "")
    text = response.text
    if "html" not in content_type.lower() and "text" not in content_type.lower():
        return WebReadResult("generic", "", text[:MAX_TEXT_CHARS])
    if _looks_blocked(text):
        raise WebReadError("The target page is blocked by a login or bot challenge.")
    title_match = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
    title = _strip_html(title_match.group(1)) if title_match else ""
    images = tuple(urljoin(url, item) for item in _extract_html_images(text))
    return WebReadResult("generic", title, _strip_html(text)[:MAX_TEXT_CHARS], images[:MAX_IMAGES])


async def _read_x(client: httpx.AsyncClient, url: str) -> WebReadResult | None:
    if not re.search(r"/status/\d+", url):
        return None
    oembed_url = "https://publish.twitter.com/oembed?url=" + quote(url, safe="")
    response = await _get_follow(client, oembed_url, headers=_HEADERS)
    if response.status_code >= 400:
        raise WebReadError(f"X oEmbed returned HTTP {response.status_code}.")
    data = response.json()
    title = str(data.get("author_name") or "X post")
    content = _strip_html(str(data.get("html") or ""))
    return WebReadResult("x", title, content[:MAX_TEXT_CHARS])


async def _read_instagram(client: httpx.AsyncClient, url: str) -> WebReadResult | None:
    match = re.search(r"/(?:p|reel|tv)/([^/?#]+)", url)
    if not match:
        return None
    shortcode = match.group(1)
    embed_url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"
    result = await _read_jina(client, embed_url)
    media_url = f"https://www.instagram.com/p/{shortcode}/media/?size=l"
    images = (media_url, *result.image_urls)
    return WebReadResult("instagram", result.title or "Instagram post", result.content, images[:MAX_IMAGES])


async def _read_facebook(client: httpx.AsyncClient, url: str) -> WebReadResult | None:
    if not re.search(r"/(?:posts|videos)/|story\.php", url):
        return None
    embed_url = "https://www.facebook.com/plugins/post.php?href=" + quote(url, safe="") + "&show_text=true"
    result = await _read_jina(client, embed_url)
    return WebReadResult("facebook", result.title or "Facebook post", result.content, result.image_urls)


async def _read_threads(client: httpx.AsyncClient, url: str) -> WebReadResult | None:
    """Threads pages expose signed CDN image URLs through Jina Reader."""
    result = await _read_jina(client, url)
    content = result.content
    # Jina prepends the Threads navigation shell. The post author's avatar is
    # the first stable marker; start reading after it.
    profile = re.search(
        r"\[!\[Image[^\]]*profile picture[^\]]*\]\([^)]+\)\]\([^)]+\)",
        content,
        flags=re.IGNORECASE,
    )
    if profile is None:
        profile = re.search(r"!\[Image[^\]]*profile picture[^\]]*\]\([^)]+\)", content, flags=re.IGNORECASE)
    if profile:
        content = content[profile.end() :].lstrip()
    for marker in ("Log in or sign up for Threads", "Say more with Threads"):
        if marker in content:
            content = content.split(marker, 1)[0].rstrip()
    post_images = tuple(image for image in result.image_urls if "/v/t51.82787-15/" in image)
    return WebReadResult("threads", result.title or "Threads post", content, post_images[:MAX_IMAGES])


def _format_result(result: WebReadResult) -> str:
    lines = [f"[web_read] site={result.site}"]
    if result.title:
        lines.append(f"title: {result.title}")
    if result.image_urls:
        lines.append("images:")
        lines.extend(f"- {url}" for url in result.image_urls)
    else:
        lines.append("images: none")
    lines.extend(["content:", result.content or "(no text)"])
    return "\n".join(lines)


def _preferred_image(result: WebReadResult) -> str:
    """Pick the most likely post image, not a profile icon."""
    for url in result.image_urls:
        lowered = url.lower()
        if any(marker in lowered for marker in ("scontent", "cdninstagram", "pbs.twimg", "external-")):
            return url
    return result.image_urls[0] if result.image_urls else ""


def _vision_block(image: DownloadedImage) -> dict:
    mime = "image/png" if image.data.startswith(b"\x89PNG") else "image/jpeg"
    return {
        "type": "image",
        "data": base64.b64encode(image.data).decode("ascii"),
        "mimeType": mime,
    }


async def read_web(url: str, *, http_client: httpx.AsyncClient | None = None) -> WebReadResult:
    """Read one URL using site-specific embeds, then Jina, then direct HTTP."""
    url = url.strip()
    await ensure_public_url(url)
    kind = _site_kind(url)

    async with _http_client(http_client) as client:
        if kind == "x":
            result = await _read_x(client, url)
            if result is not None:
                return result
        if kind == "instagram":
            result = await _read_instagram(client, url)
            if result is not None:
                return result
        if kind == "facebook":
            result = await _read_facebook(client, url)
            if result is not None:
                return result
        if kind == "threads":
            result = await _read_threads(client, url)
            if result is not None:
                return result

        try:
            return await _read_jina(client, url)
        except WebReadError as jina_error:
            if kind == "dcard":
                raise WebReadError(
                    "Dcard is protected by Cloudflare; the built-in readers cannot pass it."
                ) from jina_error
            try:
                return await _read_direct(client, url)
            except WebReadError:
                raise jina_error from None


async def _download_image(
    url: str,
    *,
    http_client: httpx.AsyncClient | None = None,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> DownloadedImage:
    async with _http_client(http_client) as client:
        current = url
        for _ in range(5):
            await ensure_public_url(current)
            async with client.stream("GET", current, headers=_IMAGE_HEADERS, follow_redirects=False) as response:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise WebReadError("Image redirect had no location.")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise WebReadError(f"Image download returned HTTP {response.status_code}.")
                content_type = response.headers.get("content-type", "").split(";")[0].strip().lower()
                if content_type not in {"image/jpeg", "image/png", "image/jpg"}:
                    raise WebReadError(f"Unsupported image content type: {content_type or 'unknown'}.")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise WebReadError(f"Image exceeds the {max_bytes // 1000}KB limit.")
                    chunks.append(chunk)
                data = b"".join(chunks)
                if not data:
                    raise WebReadError("Image response was empty.")
                if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")):
                    raise WebReadError("Downloaded file is not a PNG or JPEG image.")
                suffix = ".png" if data.startswith(b"\x89PNG") else ".jpg"
                filename = (urlparse(current).path.rsplit("/", 1)[-1] or "image")[:80]
                if not filename.lower().endswith((".png", ".jpg", ".jpeg")):
                    filename = f"image{suffix}"
                return DownloadedImage(data=data, filename=filename)
        raise WebReadError("Too many image redirects.")


async def _web_read(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx
    url = str(args.get("url", "")).strip()
    if not url:
        return _error("url is required.")
    try:
        result = await read_web(url)
    except WebReadError as exc:
        return _error(str(exc))
    except Exception as exc:
        logger.exception("web_read failed for %s", url[:120])
        return _error(f"web_read failed: {exc}")

    text = _format_result(result)
    content: list[dict] = []
    image_url = _preferred_image(result)
    attached = False
    if image_url:
        try:
            image = await _download_image(image_url, max_bytes=MAX_VISION_IMAGE_BYTES)
        except Exception:
            logger.info("web_read could not attach image %s", image_url[:120], exc_info=True)
        else:
            content.append(_vision_block(image))
            attached = True
    if attached and len(result.image_urls) > 1:
        text += "\n[First image attached for vision; use web_read_image for additional images.]"
    elif image_url and not attached:
        text += "\n[The image URL was found but could not be attached for vision.]"
    content.insert(0, {"type": "text", "text": text})
    return {"content": content}


async def _web_read_image(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx
    url = str(args.get("url", "")).strip()
    if not url:
        return _error("url is required.")
    try:
        image = await _download_image(url, max_bytes=MAX_VISION_IMAGE_BYTES)
    except WebReadError as exc:
        return _error(str(exc))
    except Exception as exc:
        logger.exception("web_read_image failed for %s", url[:120])
        return _error(f"web_read_image failed: {exc}")

    return {
        "content": [
            {"type": "text", "text": f"Image from {url} ({len(image.data)} bytes)."},
            _vision_block(image),
        ]
    }


async def _send_image_url(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx
    url = str(args.get("url", "")).strip()
    caption = str(args.get("caption", "") or "")
    if not url:
        return _error("url is required.")
    try:
        image = await _download_image(url)
    except WebReadError as exc:
        return _error(str(exc))
    except Exception as exc:
        logger.exception("send_image_url failed for %s", url[:120])
        return _error(f"send_image_url failed: {exc}")
    return await send_line_image_bytes(ctx, image.data, image.filename, caption)
