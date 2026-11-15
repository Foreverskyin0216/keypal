"""Cheap staged triage for non-direct LINE messages.

The gate is a single OpenAI-compatible chat completion. Its prompt is laid
out for DeepSeek's automatic prefix cache:

  A. static system prompt (identical for every call)
  B. per-chat profile (stable per chat)
  C. recent messages (append-only in normal traffic)
  D. the new message

Only D changes every call, so A+B can be reused across calls. The model
returns one word: true or false. Triage is best-effort; any error fails
closed (do not invoke the main agent).
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

import httpx

from keypal.config import settings

logger = logging.getLogger(__name__)

TRIAGE_SYSTEM_PROMPT = """\
You are the reply gate for a chat assistant.
Decide whether the assistant should reply to the new message.

Consider:
- Is the message addressed to the assistant, or a follow-up to the assistant?
- Does it ask a question the assistant can answer, or make a request?
- Is it casual chatter between other people?

Ignore messages that are clearly not for the assistant.
Reply with exactly one word: true or false.
"""


@dataclass(frozen=True)
class TriageDecision:
    """Result of the triage call."""

    reply: bool
    reason: str
    score: float = 0.0


class TriageService:
    """OpenAI-compatible triage client with a per-chat budget."""

    def __init__(self, http_client: httpx.AsyncClient | None = None) -> None:
        self._http = http_client
        self._calls: dict[str, deque[float]] = defaultdict(deque)
        self._last_accept: dict[str, float] = {}

    @property
    def enabled(self) -> bool:
        return bool(settings.triage_enabled and settings.triage_api_key.strip())

    def _budget_reason(self, chat_id: str, now: float) -> str | None:
        times = self._calls[chat_id]
        cutoff = now - 60
        while times and times[0] < cutoff:
            times.popleft()

        limit = settings.triage_max_calls_per_minute
        if limit > 0 and len(times) >= limit:
            return "rate_limit"

        last = self._last_accept.get(chat_id)
        cooldown = settings.triage_cooldown_seconds
        if cooldown > 0 and last is not None and now - last < cooldown:
            return "cooldown"
        return None

    async def decide(
        self,
        *,
        chat_id: str,
        profile_text: str,
        recent_text: str,
        new_message: str,
    ) -> TriageDecision:
        """Return whether the assistant should reply to this message."""
        if not self.enabled:
            return TriageDecision(False, "disabled")

        now = time.time()
        blocked = self._budget_reason(chat_id, now)
        if blocked is not None:
            return TriageDecision(False, blocked)

        self._calls[chat_id].append(now)
        content = (
            profile_text
            + recent_text
            + "[New message]\n"
            + new_message.strip()
            + "\n\nReply with exactly one word: true or false."
        )
        payload: dict[str, Any] = {
            "model": settings.triage_model,
            "messages": [
                {"role": "system", "content": TRIAGE_SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            "max_tokens": settings.triage_max_tokens,
            "temperature": settings.triage_temperature,
            "stream": False,
        }
        if settings.triage_disable_thinking:
            payload["thinking"] = {"type": "disabled"}

        try:
            data = await self._post(payload)
        except Exception as e:
            logger.warning("[Triage] request failed: %s", e)
            return TriageDecision(False, "error")

        self._log_usage(data)
        text = self._extract_text(data)
        if text is None:
            logger.warning("[Triage] malformed response")
            return TriageDecision(False, "malformed")

        reply = text.strip().lower().startswith("true")
        if reply:
            self._last_accept[chat_id] = now
        return TriageDecision(reply, "model", 1.0 if reply else 0.0)

    async def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self._http is not None:
            response = await self._http.post(
                self._endpoint(),
                json=payload,
                headers=self._headers(),
            )
            response.raise_for_status()
            return response.json()

        async with httpx.AsyncClient(timeout=settings.triage_timeout_seconds) as client:
            response = await client.post(
                self._endpoint(),
                json=payload,
                headers=self._headers(),
            )
            response.raise_for_status()
            return response.json()

    def _endpoint(self) -> str:
        base = settings.triage_base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    @staticmethod
    def _headers() -> dict[str, str]:
        return {
            "Authorization": f"Bearer {settings.triage_api_key}",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _extract_text(data: Any) -> str | None:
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

    @staticmethod
    def _log_usage(data: Any) -> None:
        if not isinstance(data, dict):
            return
        usage = data.get("usage")
        if not isinstance(usage, dict):
            return
        logger.debug(
            "[Triage] cache hit=%s miss=%s",
            usage.get("prompt_cache_hit_tokens"),
            usage.get("prompt_cache_miss_tokens"),
        )
