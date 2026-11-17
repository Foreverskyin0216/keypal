"""Build the OMP-backed chat service used by every channel."""

from __future__ import annotations

from keypal.services.base import ChatBackend
from keypal.services.omp_chat import OmpChatService


def create_chat_service(
    *,
    system_prompt: str,
    session_prefix: str = "default",
    allowed_tools: list[str] | None = None,
    enable_keypal_line_tools: bool = False,
    enable_bashkit: bool = False,
    enable_file_send: bool = False,
) -> ChatBackend:
    """Build the chat backend.

    Keypal runs on OMP only. Channel code depends on the shared ChatBackend
    surface, so adding another runtime later still stays behind this factory.
    """
    return OmpChatService(
        system_prompt=system_prompt,
        session_prefix=session_prefix,
        allowed_tools=allowed_tools,
        enable_keypal_line_tools=enable_keypal_line_tools,
        enable_bashkit=enable_bashkit,
        enable_file_send=enable_file_send,
    )
