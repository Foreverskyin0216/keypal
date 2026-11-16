"""In-proc MCP server exposing keypal-specific tools to Claude.

Tools currently live here for the LINE channel. Each one reads the bound
`ChannelContext` to discover which chat to act on; handlers must
`with bind(ctx)` around the ChatService call for this to work, because
tool dispatch happens inside the SDK's receive_response loop running in
the same task.

The tools published from this server:

  - react_to_message: emoji reaction (LINE 1–6)
  - send_whale_image: send a local reaction image from the whale catalog
  - list_chat_members: enumerate participants in the current chat

All tools refuse if the bound channel isn't "line".
"""

from __future__ import annotations

import json as _json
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
from keypal.tools.context import ChannelContext, NoChannelContextError, current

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


# --- Active context holder ----------------------------------------------------
#
# ContextVar bind() doesn't propagate into the SDK's MCP-dispatch task: the
# SDK's task group is started during connect() and its child tasks inherit
# whatever bind was active at THAT moment, not at tool-call time. Result: every
# tool call read the same first-ever-bound context, so e.g. send_whale_image
# sent every reply to the Square that hosted the bot's very first turn.
#
# Fix: chat_service writes the live ChannelContext into _ACTIVE_CTX before
# each query() and clears it after. _ACTIVE_CTX is module-level state, visible
# from any task. A module-level lock (held by chat_service across query +
# receive_response) prevents two concurrent replies from racing the holder.
# Tools read _ACTIVE_CTX first and fall back to the ContextVar so direct unit
# tests (which use bind()) keep working.

_ACTIVE_CTX: ChannelContext | None = None


def set_active_ctx(ctx: ChannelContext | None) -> None:
    """Set the chat context that subsequent tool calls should act on.

    Called by ChatService.reply() right before client.query() and cleared in a
    finally block.
    """
    global _ACTIVE_CTX
    _ACTIVE_CTX = ctx


def active_ctx() -> ChannelContext | None:
    """Return the live context holder, or None when no turn is active."""
    return _ACTIVE_CTX


# --- Common helpers ----------------------------------------------------


def _error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "is_error": True}


def _ok(text: str) -> dict:
    return {"content": [{"type": "text", "text": text}]}


def _line_ctx() -> ChannelContext | dict:
    """Return the active LINE ChannelContext or an error dict.

    Prefer the explicit holder set by ChatService over the ContextVar bind:
    bind() is task-local and doesn't reach the SDK's tool-dispatch task. The
    bind path remains as a fallback so unit tests (which set up a bind around
    a direct tool call) continue to work without spinning up a ChatService.
    """
    ctx = _ACTIVE_CTX
    if ctx is None:
        try:
            ctx = current()
        except NoChannelContextError:
            return _error("This tool can only be called while handling a LINE message.")
    if ctx.channel != "line":
        return _error(f"LINE-only tool; current channel is {ctx.channel!r}.")
    return ctx


def _is_square(event: object) -> bool:
    """SquareMessage exposes .square_chat_mid; TalkMessage doesn't."""
    return hasattr(event, "square_chat_mid")


def _talk_recipient(event: object) -> str:
    """Resolve the `to` mid for outbound Talk sends.

    Mirrors TalkMessage.reply()'s routing: groups/rooms reply to chat,
    DMs reply to the other party (sender for inbound).
    """
    to_type = getattr(event, "to_type", 0)
    if to_type in (1, 2):  # ROOM / GROUP
        return event.to_mid
    return event.to_mid if event.is_my_message else event.from_mid


# --- Reaction --------------------------------------------------------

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

    # Default path: react to the triggering message via the event's own helper
    # (which knows whether it's Talk or Square).
    if not target_id or target_id == getattr(event, "id", ""):
        if not hasattr(event, "react"):
            return _error("Bound message does not support reactions.")
        try:
            await event.react(reaction_type)
        except Exception as e:
            logger.exception("react_to_message failed for chat %s", ctx.chat_id)
            return _error(f"react failed: {e}")
        return _ok(f"Reacted with {_REACTION_NAMES[reaction_type]}.")

    # Custom target: route through the underlying service so we can react to
    # any message id (typically one surfaced in the recent-history prefix).
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        if _is_square(event):
            # If the triggering message is in a thread, the messages we'd
            # naturally want to react to (recent ones in the same thread)
            # also live in the thread — pass thread_mid through.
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
            await client.base.talk.react(
                message_id=msg_id_int,
                reaction_type=reaction_type,
            )
    except Exception as e:
        logger.exception("react_to_message failed for chat %s msg %s", ctx.chat_id, target_id)
        return _error(f"react failed: {e}")

    return _ok(f"Reacted to {target_id} with {_REACTION_NAMES[reaction_type]}.")


# --- Local reaction images --------------------------------------------


_MAX_IMAGE_BYTES = 5 * 1024 * 1024


async def _send_whale_image(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    name = str(args.get("name", "")).strip()
    caption = str(args.get("caption", "") or "")
    if not name:
        return _error("name is required; choose one from [Whale images].")

    from keypal.channels.line.images import resolve_image

    path = resolve_image(name)
    if path is None:
        return _error(f"Image not found: {name!r}. Choose a name from [Whale images].")

    try:
        data = path.read_bytes()
    except OSError as e:
        return _error(f"Failed to read {path.name}: {e}")
    if not data:
        return _error(f"{path.name} is empty.")
    if len(data) > _MAX_IMAGE_BYTES:
        return _error(f"Image is {len(data)} bytes, exceeds {_MAX_IMAGE_BYTES} limit.")

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        if _is_square(event):
            await client.base.square.send_image(
                square_chat_mid=event.square_chat_mid,
                data=data,
                filename=path.name,
            )
            if caption:
                await client.base.square.send_message(
                    square_chat_mid=event.square_chat_mid,
                    text=caption,
                )
        else:
            await client.base.obs.upload_talk_image(
                to=_talk_recipient(event),
                data=data,
                filename=path.name,
                e2ee=False,
            )
            if caption:
                await client.base.talk.send_message(
                    to=_talk_recipient(event),
                    text=caption,
                )
    except Exception as e:
        logger.exception("send_whale_image failed for chat %s", ctx.chat_id)
        return _error(f"send_whale_image failed: {e}")

    return _ok(f"Sent image {path.stem}.")


# --- List chat members --------------------------------------------------


def _talk_member_list(chat: dict) -> list[dict[str, str]]:
    """Extract members from a Talk chat dict (output of talk.get_chat).

    Talk Chat struct (Thrift): field 7 = members (list of Contact). Contact
    fields: 1=mid, 20=display_name. Strings keys are also tried for
    parser-shape parity.
    """
    members_raw = chat.get(7) or chat.get("members") or []
    out: list[dict[str, str]] = []
    for m in members_raw:
        if not isinstance(m, dict):
            continue
        mid = m.get(1) or m.get("mid") or ""
        name = m.get(20) or m.get("displayName") or m.get("display_name") or ""
        if mid:
            out.append({"mid": mid, "display_name": name})
    return out


def _square_member_list(result: dict) -> list[dict[str, str]]:
    """Extract members from a Square get_square_chat_members response.

    Field shapes vary; try both string and integer keys.
    """
    raw = result.get("squareMembers") or result.get(1) or result.get(2) or []
    out: list[dict[str, str]] = []
    for m in raw:
        if not isinstance(m, dict):
            continue
        mid = m.get("squareMemberMid") or m.get("mid") or m.get(2) or m.get(1) or ""
        name = m.get("displayName") or m.get("display_name") or m.get(3) or ""
        if mid:
            out.append({"mid": mid, "display_name": name})
    return out


async def _list_chat_members(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    members: list[dict[str, str]] = []
    try:
        if _is_square(event):
            result = await client.base.square.get_square_chat_members(
                event.square_chat_mid,
            )
            members = _square_member_list(result)
        else:
            to_type = getattr(event, "to_type", 0)
            if to_type in (1, 2):  # ROOM / GROUP
                chat = await client.base.talk.get_chat(
                    event.to_mid,
                    with_members=True,
                )
                members = _talk_member_list(chat)
            else:
                # DM: just describe the single partner via getContact
                partner = event.from_mid
                contact = await client.base.talk.get_contact(partner)
                if isinstance(contact, dict):
                    name = contact.get(20) or contact.get("displayName") or ""
                    members = [{"mid": partner, "display_name": name}]
                else:
                    members = [{"mid": partner, "display_name": ""}]
    except Exception as e:
        logger.exception("list_chat_members failed for chat %s", ctx.chat_id)
        return _error(f"list_chat_members failed: {e}")

    if members:
        from keypal.channels.line.profile import profile_id_from_ctx
        from keypal.services import chat_profile

        chat_profile.PROFILE_STORE.set_member_stats(
            profile_id_from_ctx(ctx),
            len(members),
            [member["mid"] for member in members],
        )

    return _ok(_json.dumps(members, ensure_ascii=False))


# --- Note / 記事本 ---------------------------------------------------------

_NOTE_LIKE_TYPES = {
    1: "1001",  # love
    2: "1003",  # like / good
    3: "1002",  # haha / funny
    4: "1004",  # wow / amazing
    5: "1006",  # sad
}


async def _resolve_note_target() -> tuple[dict | None, Any, str]:
    """Resolve the current chat's Note home (group/room MID or Square MID)."""
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx, None, ""

    event = ctx.raw
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle."), None, ""

    try:
        if _is_square(event):
            response = await client.base.square.get_square_chat(event.square_chat_mid)
            square_chat = response.get(1) or response.get("squareChat") or {}
            home_id = square_chat.get(2) or square_chat.get("squareMid") or ""
            if not home_id:
                return _error("Could not resolve the Square MID for this chat."), client, ""
            return None, client, str(home_id)
        to_type = getattr(event, "to_type", 0)
        if to_type not in (1, 2):  # ROOM / GROUP
            return _error("Notes are only available in Talk groups/rooms and Squares."), client, ""
        return None, client, str(getattr(event, "to_mid", "") or "")
    except Exception as e:
        logger.exception("note target resolution failed for chat %s", ctx.chat_id)
        return _error(f"note target resolution failed: {e}"), client, ""


async def _create_note(args: dict) -> dict:
    """Create a Note post in the current Talk group/room or Square."""
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None

    text = str(args.get("text", "")).strip()
    if not text:
        return _error("text is required")
    if len(text) > 2000:
        return _error("text exceeds 2000 characters")

    try:
        result = await client.base.timeline.create_note_post(home_id, text)
    except Exception as e:
        logger.exception("create_note failed for %s", home_id)
        return _error(f"create_note failed: {e}")

    post_id = ""
    if isinstance(result, dict):
        raw = result.get("result")
        if isinstance(raw, dict):
            post_id = str(raw.get("postId") or raw.get("postID") or "")
    suffix = f" (post {post_id})" if post_id else ""
    return _ok(f"Created note in {home_id}{suffix}.")


async def _list_notes(args: dict) -> dict:
    """List Note posts in the current chat."""
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    try:
        result = await client.base.timeline.list_note_posts(home_id)
    except Exception as e:
        logger.exception("list_notes failed for %s", home_id)
        return _error(f"list_notes failed: {e}")
    return _ok(_json.dumps(result, ensure_ascii=False))


async def _read_note(args: dict) -> dict:
    """Read one Note post."""
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    try:
        result = await client.base.timeline.get_note_post(home_id, post_id)
    except Exception as e:
        logger.exception("read_note failed for %s/%s", home_id, post_id)
        return _error(f"read_note failed: {e}")
    return _ok(_json.dumps(result, ensure_ascii=False))


async def _react_note(args: dict) -> dict:
    """React to a Note post."""
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None

    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    reaction_type = args.get("reaction_type")
    if not isinstance(reaction_type, int) or reaction_type not in _NOTE_LIKE_TYPES:
        return _error("reaction_type must be one of: 1=love, 2=like, 3=haha, 4=wow, 5=sad")

    try:
        await client.base.timeline.react_note_post(home_id, post_id, _NOTE_LIKE_TYPES[reaction_type])
    except Exception as e:
        logger.exception("react_note failed for %s/%s", home_id, post_id)
        return _error(f"react_note failed: {e}")
    return _ok(f"Reacted to note {post_id}.")


async def _delete_note(args: dict) -> dict:
    """Delete a Note post."""
    error, client, home_id = await _resolve_note_target()
    if error is not None:
        return error
    assert client is not None
    post_id = str(args.get("post_id", "")).strip()
    if not post_id:
        return _error("post_id is required")
    try:
        await client.base.timeline.delete_note_post(home_id, post_id)
    except Exception as e:
        logger.exception("delete_note failed for %s/%s", home_id, post_id)
        return _error(f"delete_note failed: {e}")
    return _ok(f"Deleted note {post_id}.")


# --- Chat profile ----------------------------------------------------------


async def _update_chat_profile(args: dict) -> dict:
    """Update the durable summary of the current chat."""
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    summary = str(args.get("summary", "")).strip()
    if not summary:
        return _error("summary is required")

    from keypal.channels.line.profile import profile_id_from_ctx
    from keypal.services import chat_profile

    chat_id = profile_id_from_ctx(ctx)
    ok, message = chat_profile.PROFILE_STORE.update_summary(chat_id, summary)
    if not ok:
        return _error(message)
    return _ok(message)


# --- Emotion ---------------------------------------------------------------


async def _update_emotion(args: dict) -> dict:
    """Apply a qualitative emotional event to the current chat's state."""
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = str(args.get("event", "")).strip()
    from keypal.channels.line.profile import profile_id_from_ctx
    from keypal.services import emotion
    from keypal.services.daily_rhythm import ensure_today_rhythm

    if event not in emotion.EMOTION_EVENTS:
        return _error(f"event must be one of: {', '.join(emotion.EMOTION_EVENTS)}")

    rhythm = await ensure_today_rhythm()
    try:
        state = emotion.update_state(profile_id_from_ctx(ctx), event, rhythm=rhythm)
    except ValueError as e:
        return _error(str(e))
    return _ok(
        "Emotional state updated: "
        f"valence={state.valence:.2f}, energy={state.energy:.2f}, "
        f"patience={state.patience:.2f}, warmth={state.warmth:.2f}"
    )


# --- Open thread on a message ---------------------------------------------


def _square_thread_mid_from_response(result: object) -> str:
    """Extract thread_mid from getSquareThreadMid response (int / str keys)."""
    if not isinstance(result, dict):
        return ""
    return result.get(1) or result.get("threadMid") or ""


async def _open_thread_on_message(args: dict) -> dict:
    ctx = _line_ctx()
    if isinstance(ctx, dict):
        return ctx

    event = ctx.raw
    if not _is_square(event):
        return _error("open_thread_on_message is Square-only.")

    text = args.get("text") or ""
    if not text.strip():
        return _error("text is required and must be non-empty.")

    message_id = args.get("message_id") or ""
    if not message_id:
        # When the user @-mentions the bot inside a reply ("open a thread on
        # this" while quoting), the TARGET they mean is the quoted message,
        # not the @-mention itself. Read relatedMessageId from the inner
        # Message struct (field 21). Fall back to event.id only if there's
        # no quote.
        raw = getattr(event, "raw", None) or {}
        inner = raw.get(1) or raw.get("message") or {}
        if isinstance(inner, dict):
            message_id = inner.get(21) or inner.get("relatedMessageId") or ""
        if not message_id:
            message_id = getattr(event, "id", "") or ""
        if not message_id:
            return _error("Could not resolve message_id from current context.")

    chat_mid = event.square_chat_mid
    client = getattr(event, "_client", None)
    if client is None:
        return _error("Bound message has no client handle.")

    try:
        thread_resp = await client.base.square.get_thread_mid(chat_mid=chat_mid, message_id=message_id)
    except Exception as e:
        logger.exception("get_thread_mid failed for chat %s msg %s", chat_mid, message_id)
        return _error(f"get_thread_mid failed: {e}")

    thread_mid = _square_thread_mid_from_response(thread_resp)
    if not thread_mid:
        return _error("Server did not return a thread_mid.")

    try:
        # related_message_id is the anchor message id (the message the thread
        # was opened on). The relatedMessageServiceCode + REPLY relationType
        # are added inside send_thread_message.
        sent = await client.base.square.send_thread_message(
            chat_mid=chat_mid,
            thread_mid=thread_mid,
            text=text,
            related_message_id=message_id,
        )
    except Exception as e:
        logger.exception("send_thread_message failed for thread %s", thread_mid)
        return _error(f"send_thread_message failed: {e}")

    # Record the bot's thread-opening message id so a user reply inside the
    # thread is recognized by trigger.py's reply-to-bot path. Without this,
    # in-thread replies to bot would silently no-op (no @-mention, no match).
    sent_id = _extract_sent_thread_message_id(sent)
    if sent_id:
        from keypal.channels.line.trigger import record_bot_message

        record_bot_message(chat_mid, sent_id)

    return _ok(f"Opened thread {thread_mid} on message {message_id} and posted reply.")


def _extract_sent_thread_message_id(reply_result: object) -> str:
    """Pull the new message id out of a SendSquareThreadMessageResponse.

    Response shape: createdThreadMessage(field 1) → SquareMessage → message
    (field 1) → Message → id (field 4). Tolerate both int- and string-keyed
    parses.
    """
    if not isinstance(reply_result, dict):
        return ""
    sq = reply_result.get(1) or reply_result.get("createdThreadMessage")
    if not isinstance(sq, dict):
        return ""
    msg = sq.get(1) or sq.get("message")
    if not isinstance(msg, dict):
        return ""
    return msg.get(4) or msg.get("id") or ""


# --- Tool specifications ---------------------------------------------------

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
        name="open_thread_on_message",
        description=(
            "Open (or get) a Square thread anchored to a message and post the "
            "first reply into it. Use when the user asks you to spin off a sub-"
            "discussion below a specific message — e.g. 'open a thread on this' "
            "while quoting a target. message_id is optional: when omitted the "
            "tool defaults to the QUOTED message id if the user replied to one, "
            "else to the @-mention message itself. text is the post body. "
            "Square (OpenChat) only — Talk groups don't have threads."
        ),
        parameters={"text": str, "message_id": str},
        handler=_open_thread_on_message,
        required=("text",),
    ),
)


# --- Server registration --------------------------------------------------


def build_keypal_mcp_server(include_bashkit: bool = False):
    """Construct the in-proc SDK MCP server config for keypal-line tools."""
    from claude_agent_sdk import create_sdk_mcp_server, tool

    tools = [tool(spec.name, spec.description, spec.parameters)(spec.handler) for spec in KEYPAL_LINE_TOOL_SPECS]
    if include_bashkit:
        tools.append(tool(BASHKIT_TOOL_NAME, BASHKIT_TOOL_DESCRIPTION, BASHKIT_TOOL_PARAMS)(run_bashkit))
    return create_sdk_mcp_server(name="keypal_line", tools=tools)


# Public tool names — channels add these to their allowed_tools allowlist.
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
OPEN_THREAD_TOOL_NAME = "mcp__keypal_line__open_thread_on_message"
