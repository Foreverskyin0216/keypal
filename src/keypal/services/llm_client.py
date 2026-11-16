"""Minimal OpenAI-compatible chat-completion client helpers."""

from __future__ import annotations

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def chat_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def chat_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


async def post_chat_completion(
    *,
    base_url: str,
    api_key: str,
    payload: dict[str, Any],
    request_timeout: float,
    http_client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    url = chat_endpoint(base_url)
    headers = chat_headers(api_key)
    if http_client is not None:
        response = await http_client.post(url, json=payload, headers=headers)
    else:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            response = await client.post(url, json=payload, headers=headers)
    response.raise_for_status()
    return response.json()


def extract_content(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    return content if isinstance(content, str) else None


def log_usage(data: Any, label: str) -> None:
    if not isinstance(data, dict):
        return
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return
    logger.debug(
        "[%s] cache hit=%s miss=%s",
        label,
        usage.get("prompt_cache_hit_tokens"),
        usage.get("prompt_cache_miss_tokens"),
    )
