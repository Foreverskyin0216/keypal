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
from keypal.services.llm_client import extract_content, log_usage, post_chat_completion

logger = logging.getLogger(__name__)

TRIAGE_SYSTEM_PROMPT = """\
You are the reply gate for a chat assistant.
Decide whether the assistant should reply to the new message.

Default to false. For non-mentioned group messages, be conservative: only
reply true when the message directly asks the assistant a question, clearly
invites it to join, or makes a request only the assistant should answer.
Do not join casual banter, jokes, reactions, or side conversations between
other people. A quote or reply to the assistant is a positive signal: lean
toward true when it is a follow-up, question, reaction, or continuation, even
if brief. It is still not automatic; ignore unrelated quotes.
When in doubt, false.

Use the assistant's persona and boundaries, but do not let them override the
default-silence rule. Reply with exactly one word: true or false.
"""

QUOTE_OF_BOT_SYSTEM_PROMPT = """\
You are the reply gate for a chat assistant.
The new message quotes the assistant's own message, so it is a direct
continuation. Reply true when it is a follow-up, question, reaction, or reply
to the quoted message. Reply false only when it is clearly unrelated side
chatter or not addressed to the assistant.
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
        return bool(settings.triage_enabled and settings.triage_effective_api_key.strip())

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
        system_prompt: str = "",
        quote_text: str = "",
        quote_of_bot: bool = False,
    ) -> TriageDecision:
        """Return whether the assistant should reply to this message."""
        if not self.enabled:
            return TriageDecision(False, "disabled")

        now = time.time()
        blocked = self._budget_reason(chat_id, now)
        if blocked is not None:
            return TriageDecision(False, blocked)

        self._calls[chat_id].append(now)
        if quote_of_bot:
            gate_prompt = QUOTE_OF_BOT_SYSTEM_PROMPT
        elif system_prompt.strip():
            gate_prompt = (
                system_prompt.strip()
                + "\n\n[Reply gate]\n"
                + "Use the persona and chat context above, but default to false. "
                + "Only reply true when the message directly asks the assistant something "
                + "or clearly invites it to join. Do not join casual banter, jokes, or "
                + "side conversations. A quote/reply to the assistant is a positive "
                + "signal; lean toward true for follow-ups, questions, reactions, or "
                + "continuations, but ignore unrelated quotes. "
                + "Reply with exactly one word: true or false."
            )
        else:
            gate_prompt = TRIAGE_SYSTEM_PROMPT
        content = (
            profile_text
            + recent_text
            + (quote_text.strip() + "\n" if quote_text.strip() else "")
            + "[New message]\n"
            + new_message.strip()
            + "\n\nReply with exactly one word: true or false."
        )
        payload: dict[str, Any] = {
            "model": settings.triage_model,
            "messages": [
                {"role": "system", "content": gate_prompt},
                {"role": "user", "content": content},
            ],
            "max_tokens": settings.triage_max_tokens,
            "temperature": settings.triage_temperature,
            "stream": False,
        }
        if settings.triage_disable_thinking:
            payload["thinking"] = {"type": "disabled"}

        try:
            data = await post_chat_completion(
                base_url=settings.triage_effective_base_url,
                api_key=settings.triage_effective_api_key,
                payload=payload,
                request_timeout=settings.triage_timeout_seconds,
                http_client=self._http,
            )
        except Exception as e:
            logger.warning("[Triage] request failed: %s", e)
            return TriageDecision(False, "error")

        log_usage(data, "Triage")
        text = extract_content(data)
        if text is None:
            logger.warning("[Triage] malformed response")
            return TriageDecision(False, "malformed")

        reply = text.strip().lower().startswith("true")
        if reply:
            self._last_accept[chat_id] = now
        return TriageDecision(reply, "model", 1.0 if reply else 0.0)
