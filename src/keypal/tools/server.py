"""In-proc MCP server exposing keypal-specific LINE tools."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from keypal.tools.bashkit_tool import (
    BASHKIT_TOOL_DESCRIPTION,
    BASHKIT_TOOL_NAME,
    BASHKIT_TOOL_PARAMS,
    run_bashkit,
)
from keypal.tools.line.common import (
    _error,
    _is_square,
    _line_ctx,
    _ok,
    active_ctx,  # noqa: F401 - re-exported for tools/context.py and tests
    set_active_ctx,  # noqa: F401 - re-exported for ChatService and tests
)
from keypal.tools.line.images import _send_whale_image
from keypal.tools.line.members import _list_chat_members
from keypal.tools.line.notes import _create_note, _delete_note, _list_notes, _react_note, _read_note
from keypal.tools.line.state import _update_chat_profile, _update_emotion
from keypal.tools.line.threads import _open_thread

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LineToolSpec:
    """Harness-neutral description of a LINE tool."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
    required: tuple[str, ...] = ()

    def json_schema(self) -> dict[str, Any]:
        """Convert the SDK shorthand parameter map into JSON Schema for omp."""
        type_map = {int: "integer", str: "string", float: "number", bool: "boolean"}
        return {
            "type": "object",
            "properties": {
                name: {"type": type_map.get(param_type, "string")} for name, param_type in self.parameters.items()
            },
            "required": list(self.required),
            "additionalProperties": False,
        }


_REACTION_NAMES = {
    1: "love (heart)",
    2: "like (thumbs up)",
    3: "haha",
    4: "wow",
    5: "sad",
    6: "angry",
}


async def _react_to_message(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    reaction_type = args.get("reaction_type")
    if not isinstance(reaction_type, int) or reaction_type not in _REACTION_NAMES:
        return _error(f"reaction_type must be one of {sorted(_REACTION_NAMES)}, got {reaction_type!r}.")

    event = ctx.raw
    if event is None:
        return _error("No bound message in context.")

    target_id = (args.get("message_id") or "").strip()
    if not target_id or target_id == getattr(event, "id", ""):
        if not hasattr(event, "react"):
            return _error("Bound message does not support reactions.")
        try:
            await event.react(reaction_type)
        except Exception as e:
            logger.exception("react_to_message failed for chat %s", ctx.chat_id)
            return _error(f"react failed: {e}")
        return _ok(f"Reacted with {_REACTION_NAMES[reaction_type]}.")

    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        if _is_square(event):
            thread_mid = getattr(event, "thread_mid", "") or ""
            await client.base.square.react_to_message(
                square_chat_mid=event.square_chat_mid,
                message_id=target_id,
                reaction_type=reaction_type,
                thread_mid=thread_mid or None,
            )
        else:
            try:
                msg_id_int = int(target_id)
            except ValueError:
                return _error(f"Talk message_id must be numeric, got {target_id!r}.")
            await client.base.talk.react(message_id=msg_id_int, reaction_type=reaction_type)
    except Exception as e:
        logger.exception("react_to_message failed for chat %s msg %s", ctx.chat_id, target_id)
        return _error(f"react failed: {e}")

    return _ok(f"Reacted to {target_id} with {_REACTION_NAMES[reaction_type]}.")


KEYPAL_LINE_TOOL_SPECS: tuple[LineToolSpec, ...] = (
    LineToolSpec(
        name="react_to_message",
        description=(
            "React to a LINE message with an emoji. Default target is the message "
            "that triggered this turn; pass message_id to react to a different "
            "message — e.g. one shown in the [Recent messages] section of the "
            "prompt. Call this tool multiple times in one turn to react to "
            "several messages. Reaction types: 1=love (heart), 2=like (thumbs up), "
            "3=haha, 4=wow, 5=sad, 6=angry. LINE-only."
        ),
        parameters={"reaction_type": int, "message_id": str},
        handler=_react_to_message,
        required=("reaction_type",),
    ),
    LineToolSpec(
        name="send_whale_image",
        description=(
            "Send one image from the bot's local whale image folder. Use only when "
            "the current mood or moment clearly matches one of the names in the "
            "[Whale images] catalog. Pick the exact name; do not send an image every "
            "turn. caption is optional — LINE has no native caption for images, so "
            "a non-empty caption is sent as a follow-up text message. LINE-only."
        ),
        parameters={"name": str, "caption": str},
        handler=_send_whale_image,
        required=("name",),
    ),
    LineToolSpec(
        name="create_note",
        description=(
            "Create a Note post in the current Talk group/room or Square. Use only "
            "when the user explicitly asks to write something to the chat's Note "
            "(記事本). DMs are not supported. text is the post body, max 2000 "
            "characters. LINE-only."
        ),
        parameters={"text": str},
        handler=_create_note,
        required=("text",),
    ),
    LineToolSpec(
        name="list_notes",
        description=(
            "List Note posts in the current Talk group/room or Square. Use this "
            "first when the user asks what is in the chat's Note or when you need "
            "a post_id for read_note / react_note / delete_note. DMs are not "
            "supported. Returns the raw Note list JSON. LINE-only."
        ),
        parameters={},
        handler=_list_notes,
    ),
    LineToolSpec(
        name="read_note",
        description=(
            "Read one Note post in the current Talk group/room or Square by "
            "post_id. Use list_notes first if you do not know the id. DMs are not "
            "supported. Returns the raw Note JSON. LINE-only."
        ),
        parameters={"post_id": str},
        handler=_read_note,
        required=("post_id",),
    ),
    LineToolSpec(
        name="react_note",
        description=(
            "React to a Note post in the current Talk group/room or Square. "
            "reaction_type: 1=love, 2=like, 3=haha, 4=wow, 5=sad. DMs are not "
            "supported. LINE-only."
        ),
        parameters={"post_id": str, "reaction_type": int},
        handler=_react_note,
        required=("post_id", "reaction_type"),
    ),
    LineToolSpec(
        name="delete_note",
        description=(
            "Delete a Note post in the current Talk group/room or Square. Use only "
            "when the user explicitly asks to delete that Note. post_id is required. "
            "DMs are not supported. LINE-only."
        ),
        parameters={"post_id": str},
        handler=_delete_note,
        required=("post_id",),
    ),
    LineToolSpec(
        name="list_chat_members",
        description=(
            "List the participants in the current chat as JSON: "
            '[{"mid": ..., "display_name": ...}, ...]. '
            "Talk DM returns the single conversation partner. Talk groups/rooms "
            "and Squares return all visible members. Use to address someone by "
            "name or to check who's around before sending a follow-up. LINE-only."
        ),
        parameters={},
        handler=_list_chat_members,
    ),
    LineToolSpec(
        name="update_chat_profile",
        description=(
            "Update the durable summary of the current chat. Use only when you "
            "learned something that matters beyond this turn: the chat's purpose, "
            "recurring topics, or stable relationships. Keep it to one or two "
            "sentences. The system may reject updates until enough new messages "
            "have accumulated; do not call it every turn. LINE-only."
        ),
        parameters={"summary": str},
        handler=_update_chat_profile,
        required=("summary",),
    ),
    LineToolSpec(
        name="update_emotion",
        description=(
            "Update the bot's current emotional state after a message that clearly "
            "affects it. This only changes state; how each state is expressed is "
            "defined by the system prompt. event must be one of: compliment, thanks, "
            "kindness, interesting, rudeness, boundary_push, apology. Use sparingly."
        ),
        parameters={"event": str},
        handler=_update_emotion,
        required=("event",),
    ),
    LineToolSpec(
        name="open_thread",
        description=(
            "Open a Square thread by first sending a new message as its root/main "
            "message. text is the root message content; the bot posts it to the "
            "main chat, then opens a thread anchored to that new message. Use only "
            "when the user explicitly asks to open a thread. Square (OpenChat) "
            "only — Talk groups don't have threads."
        ),
        parameters={"text": str},
        handler=_open_thread,
        required=("text",),
    ),
)


def build_keypal_mcp_server(include_bashkit: bool = False):
    """Construct the in-proc SDK MCP server config for keypal-line tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    tools = [tool(spec.name, spec.description, spec.parameters)(spec.handler) for spec in KEYPAL_LINE_TOOL_SPECS]
    if include_bashkit:
        tools.append(tool(BASHKIT_TOOL_NAME, BASHKIT_TOOL_DESCRIPTION, BASHKIT_TOOL_PARAMS)(run_bashkit))
    return create_sdk_mcp_server(name="keypal_line", tools=tools)


REACT_TOOL_NAME = "mcp__keypal_line__react_to_message"
SEND_WHALE_IMAGE_TOOL_NAME = "mcp__keypal_line__send_whale_image"
CREATE_NOTE_TOOL_NAME = "mcp__keypal_line__create_note"
LIST_NOTES_TOOL_NAME = "mcp__keypal_line__list_notes"
READ_NOTE_TOOL_NAME = "mcp__keypal_line__read_note"
REACT_NOTE_TOOL_NAME = "mcp__keypal_line__react_note"
DELETE_NOTE_TOOL_NAME = "mcp__keypal_line__delete_note"
LIST_CHAT_MEMBERS_TOOL_NAME = "mcp__keypal_line__list_chat_members"
UPDATE_CHAT_PROFILE_TOOL_NAME = "mcp__keypal_line__update_chat_profile"
UPDATE_EMOTION_TOOL_NAME = "mcp__keypal_line__update_emotion"
OPEN_THREAD_TOOL_NAME = "mcp__keypal_line__open_thread"
