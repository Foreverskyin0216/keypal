"""Select the agent harness configured by ``HARNESS``."""

from __future__ import annotations

import logging

from keypal.config import settings
from keypal.services.base import ChatBackend

logger = logging.getLogger(__name__)


def create_chat_service(
    *,
    system_prompt: str,
    session_prefix: str = "default",
    model: str = "",
    allowed_tools: list[str] | None = None,
    enable_keypal_line_tools: bool = False,
    enable_bashkit: bool = False,
    enable_file_send: bool = False,
) -> ChatBackend:
    """Build the chat backend for the configured harness.

    ``claude`` keeps the original Claude Agent SDK path. ``omp`` runs the
    omp coding agent over its RPC mode. Both expose the same ChatBackend
    surface, so channel code does not change.
    """
    harness = settings.harness.strip().lower()

    if harness == "omp":
        from keypal.services.omp_chat import OmpChatService

        return OmpChatService(
            system_prompt=system_prompt,
            session_prefix=session_prefix,
            model=model,
            allowed_tools=allowed_tools,
            enable_keypal_line_tools=enable_keypal_line_tools,
            enable_bashkit=enable_bashkit,
            enable_file_send=enable_file_send,
        )

    if harness not in ("", "claude"):
        logger.warning("Unknown HARNESS=%r; falling back to claude", settings.harness)

    from keypal.services.chat import ChatService

    return ChatService(
        system_prompt=system_prompt,
        session_prefix=session_prefix,
        model=model,
        allowed_tools=allowed_tools,
        enable_keypal_line_tools=enable_keypal_line_tools,
        enable_bashkit=enable_bashkit,
        enable_file_send=enable_file_send,
    )
