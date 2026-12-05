"""High-level LINE client with event handling."""

import asyncio
import logging

from .base_client import BaseClient, Profile
from .chat import Chat, Square
from .events import TypedEventEmitter
from .login_helpers import login_with_password, login_with_qr, login_with_token
from .square_chat import SquareChat
from .square_message import SquareMessage
from .talk_message import TalkMessage

logger = logging.getLogger(__name__)

__all__ = [
    "Chat",
    "Client",
    "Square",
    "SquareChat",
    "SquareMessage",
    "TalkMessage",
    "login_with_password",
    "login_with_qr",
    "login_with_token",
]


class Client(TypedEventEmitter):
    """
    High-level LINE client with event handling.

    This provides a user-friendly API for LINE messaging.
    """

    def __init__(self, base: BaseClient):
        """
        Initialize the client.

        Args:
            base: Low-level BaseClient instance
        """
        super().__init__()
        self.base = base
        # Cache for Square member MIDs (square_chat_mid -> my_square_member_mid)
        self._square_member_mid_cache: dict[str, str] = {}
        # Listener task tracking for health monitoring
        self._talk_listener_task: asyncio.Task | None = None
        self._square_listener_task: asyncio.Task | None = None
        self._watchdog_task: asyncio.Task | None = None
        self._listener_enabled = {"talk": False, "square": False}
        self._listener_restart_count = {"talk": 0, "square": 0}
        self._max_restarts = 10  # Max restarts before giving up

    @property
    def profile(self) -> Profile | None:
        """Get the current user's profile."""
        return self.base.profile

    async def get_profile(self) -> dict:
        """
        Get the current user's profile.

        Returns:
            Profile dict
        """
        return await self.base.talk.get_profile()

    async def get_contact(self, mid: str) -> dict:
        """
        Get contact information.

        Args:
            mid: User MID

        Returns:
            Contact dict
        """
        return await self.base.talk.get_contact(mid)

    async def get_chat(self, chat_mid: str) -> Chat:
        """
        Get a chat by MID.

        Args:
            chat_mid: Chat MID

        Returns:
            Chat object
        """
        result = await self.base.talk.get_chat(chat_mid)
        return Chat(result, self)

    async def get_all_chats(self) -> list[Chat]:
        """
        Get all chats the user is part of.

        Returns:
            List of Chat objects
        """
        result = await self.base.talk.get_all_chat_mids()
        # Field 1 = memberChatMids (try numeric first, then string)
        member_mids = result.get(1) or result.get("memberChatMids", [])

        if not member_mids:
            return []

        chats_result = await self.base.talk.get_chats(list(member_mids))
        # Field 1 = chats (try numeric first, then string)
        chats = chats_result.get(1) or chats_result.get("chats", [])
        return [Chat(c, self) for c in chats]

    async def get_joined_squares(self, limit: int = 100) -> list[Square]:
        """
        Get joined Squares.

        Args:
            limit: Maximum number of Squares

        Returns:
            List of Square objects
        """
        result = await self.base.square.get_joined_squares(limit=limit)
        # Field 1 = squares (try numeric first, then string)
        squares = result.get(1) or result.get("squares", [])
        return [Square(s, self) for s in squares]

    async def get_square(self, square_mid: str) -> Square:
        """
        Get a Square by MID.

        Args:
            square_mid: Square MID

        Returns:
            Square object
        """
        result = await self.base.square.get_square(square_mid)
        # GetSquareResponse: field 1 = square
        square_data = result.get(1) or result.get("square", {})
        return Square(square_data, self)

    async def get_square_chat(self, square_chat_mid: str) -> SquareChat:
        """
        Get a Square chat by MID.

        Args:
            square_chat_mid: Square chat MID

        Returns:
            SquareChat object
        """
        result = await self.base.square.get_square_chat(square_chat_mid)
        # GetSquareChatResponse: field 1 = squareChat
        square_chat_data = result.get(1) or result.get("squareChat", {})
        return SquareChat(square_chat_data, self)

    @staticmethod
    def _extract_square_event_message(event: dict) -> tuple[dict | None, str]:
        """Extract a SquareMessage payload and sender name from a chat event."""
        event_type = event.get(3)
        if event_type is None:
            event_type = event.get("type")
        payload = event.get(4) or event.get("payload") or {}
        if event_type in (0, 1):  # RECEIVE_MESSAGE / SEND_MESSAGE
            wrapper = payload.get(1 if event_type == 0 else 2) or {}
            raw = wrapper.get(2) or wrapper.get("squareMessage")
            sender = wrapper.get(3) or wrapper.get("senderDisplayName") or ""
            return raw, sender
        if event_type == 29:  # NOTIFICATION_MESSAGE
            wrapper = payload.get(30) or payload.get("notificationMessage") or {}
            raw = wrapper.get(3) or wrapper.get(2) or wrapper.get("squareMessage")
            sender = wrapper.get(4) or wrapper.get(3) or wrapper.get("senderDisplayName") or ""
            return raw, sender
        if event_type == 54:  # NOTIFICATION_THREAD_MESSAGE
            wrapper = payload.get(52) or payload.get("notificationThreadMessage") or {}
            raw = wrapper.get(3) or wrapper.get("squareMessage")
            sender = wrapper.get(4) or wrapper.get("senderDisplayName") or ""
            return raw, sender
        return None, ""

    async def fetch_message(
        self,
        chat_id: str,
        message_id: str,
        *,
        is_square: bool = False,
    ) -> TalkMessage | SquareMessage | None:
        """Fetch one message by id from the recent-message APIs.

        The listener only sees messages while connected; this fallback lets
        quote resolution recover a message that arrived before a restart or
        fell out of the in-memory cache. It scans the most recent 100 messages
        in the chat because LINE exposes no fetch-by-id RPC.
        """
        if not chat_id or not message_id:
            return None

        message: TalkMessage | SquareMessage | None

        if is_square:
            # Start from the newest page, then walk backward with the sync
            # token. Square quotes often point at messages older than the
            # latest 100 events.
            result = None
            for _page in range(10):
                try:
                    if result is None:
                        result = await self.base.square.fetch_square_chat_events(chat_id, limit=100, direction=1)
                    else:
                        token = result.get(3) or result.get("syncToken")
                        if not token:
                            break
                        result = await self.base.square.fetch_square_chat_events(
                            chat_id,
                            sync_token=token,
                            limit=100,
                            direction=2,
                        )
                except Exception:
                    logger.exception("Square message fetch failed for chat %s", chat_id[:16])
                    return None
                events = (result or {}).get(2) or (result or {}).get("events") or []
                for event in events:
                    if not isinstance(event, dict):
                        continue
                    raw, sender = self._extract_square_event_message(event)
                    if not raw:
                        continue
                    message = SquareMessage(raw, self, sender, square_chat_mid_override=chat_id)
                    if str(message.id) == str(message_id):
                        return message
            return None

        try:
            raw_messages = await self.base.talk.get_recent_messages(chat_id, limit=100)
        except Exception:
            logger.exception("Talk message fetch failed for chat %s", chat_id[:16])
            return None

        for raw in raw_messages or []:
            if not isinstance(raw, dict):
                continue
            message = TalkMessage(raw, self)
            if str(message.id) != str(message_id):
                continue
            metadata = message.content_metadata or {}
            if isinstance(metadata, dict) and metadata.get("e2eeVersion"):
                try:
                    raw = await self.base.e2ee.decrypt_e2ee_message(raw)
                except Exception:
                    logger.warning("Failed to decrypt fetched message %s", message_id)
                    return None
            return TalkMessage(raw, self)
        return None

    async def send_message(
        self,
        to: str,
        text: str | None = None,
        content_type: int = 0,
        content_metadata: dict | None = None,
        related_message_id: str | None = None,
        e2ee: bool = False,
    ) -> TalkMessage:
        """
        Send a message.

        Args:
            to: Recipient MID
            text: Message text
            content_type: Content type
            content_metadata: Additional metadata
            related_message_id: ID of message to reply to
            e2ee: Use E2EE encryption

        Returns:
            TalkMessage object
        """
        result = await self.base.talk.send_message(
            to=to,
            text=text,
            content_type=content_type,
            content_metadata=content_metadata,
            related_message_id=related_message_id,
            e2ee=e2ee,
        )
        return TalkMessage(result, self)

    async def send_image(
        self,
        to: str,
        data: bytes,
        filename: str | None = None,
        e2ee: bool = False,
    ) -> dict:
        """
        Send an image.

        Args:
            to: Recipient MID
            data: Image data
            filename: Optional filename
            e2ee: Use E2EE encryption

        Returns:
            Sent message object
        """
        return await self.base.obs.upload_talk_image(to, data, filename, e2ee)

    async def send_video(
        self,
        to: str,
        data: bytes,
        filename: str | None = None,
        e2ee: bool = False,
    ) -> dict:
        """
        Send a video.

        Args:
            to: Recipient MID
            data: Video data
            filename: Optional filename
            e2ee: Use E2EE encryption

        Returns:
            Sent message object
        """
        return await self.base.obs.upload_talk_video(to, data, filename, e2ee)

    async def send_audio(
        self,
        to: str,
        data: bytes,
        filename: str | None = None,
        e2ee: bool = False,
    ) -> dict:
        """
        Send an audio file.

        Args:
            to: Recipient MID
            data: Audio data
            filename: Optional filename
            e2ee: Use E2EE encryption

        Returns:
            Sent message object
        """
        return await self.base.obs.upload_talk_audio(to, data, filename, e2ee)

    async def send_file(
        self,
        to: str,
        data: bytes,
        filename: str,
        e2ee: bool = False,
    ) -> dict:
        """
        Send a file.

        Args:
            to: Recipient MID
            data: File data
            filename: Filename (required)
            e2ee: Use E2EE encryption

        Returns:
            Sent message object
        """
        return await self.base.obs.upload_talk_file(to, data, filename, e2ee)

    def listen(
        self,
        talk: bool = True,
        square: bool = True,
    ) -> None:
        """
        Start listening for events.

        Args:
            talk: Listen to Talk events (DM/Group)
            square: Listen to Square events (OpenChat)
        """
        self._listener_enabled["talk"] = talk
        self._listener_enabled["square"] = square

        if talk:
            self._talk_listener_task = asyncio.create_task(self._listen_talk(), name="talk_listener")
            self._talk_listener_task.add_done_callback(self._report_listener_failure)
        if square:
            self._square_listener_task = asyncio.create_task(self._listen_square(), name="square_listener")
            self._square_listener_task.add_done_callback(self._report_listener_failure)

        # Start watchdog to monitor listener health
        self._watchdog_task = asyncio.create_task(self._listener_watchdog(), name="listener_watchdog")

    def _report_listener_failure(self, task: asyncio.Task) -> None:
        """Log a listener task's unexpected exception; the watchdog restarts it."""
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("[Listener] Task failed: %s", exc, exc_info=exc)

    async def _listener_watchdog(self) -> None:
        """Monitor listener tasks and restart them if they die unexpectedly."""
        while self.base.auth_token:
            await asyncio.sleep(5)  # Check every 5 seconds

            # Check Talk listener
            if self._listener_enabled["talk"]:
                if self._talk_listener_task is None or self._talk_listener_task.done():
                    if self._listener_restart_count["talk"] < self._max_restarts:
                        self._listener_restart_count["talk"] += 1
                        logger.warning(
                            f"[Talk] Listener died, restarting "
                            f"(attempt {self._listener_restart_count['talk']}/{self._max_restarts})"
                        )
                        self._talk_listener_task = asyncio.create_task(self._listen_talk(), name="talk_listener")
                    elif self._listener_restart_count["talk"] == self._max_restarts:
                        self._listener_restart_count["talk"] += 1  # Only log once
                        logger.error(f"[Talk] Listener exceeded max restarts ({self._max_restarts}), giving up")

            # Check Square listener
            if self._listener_enabled["square"]:
                if self._square_listener_task is None or self._square_listener_task.done():
                    if self._listener_restart_count["square"] < self._max_restarts:
                        self._listener_restart_count["square"] += 1
                        logger.warning(
                            f"[Square] Listener died, restarting "
                            f"(attempt {self._listener_restart_count['square']}/{self._max_restarts})"
                        )
                        self._square_listener_task = asyncio.create_task(self._listen_square(), name="square_listener")
                    elif self._listener_restart_count["square"] == self._max_restarts:
                        self._listener_restart_count["square"] += 1  # Only log once
                        logger.error(f"[Square] Listener exceeded max restarts ({self._max_restarts}), giving up")

    @staticmethod
    def _is_sync_session_expired(e: Exception) -> bool:
        """True for the routine 410 that ends a Talk long-poll session."""
        from .exceptions import InternalError

        return isinstance(e, InternalError) and e.code == "SYNC_SESSION_EXPIRED"

    @staticmethod
    def _is_auth_error(e: Exception) -> bool:
        """Check if an exception is an authentication/token error."""
        from .exceptions import InternalError, TalkException

        error_str = str(e).upper()
        auth_keywords = [
            "MUST_REFRESH_V3_TOKEN",
            "NOT_AUTHORIZED",
            "AUTHENTICATION_FAILED",
            "INVALID_TOKEN",
            "TOKEN_EXPIRED",
            "EXPIRED",
            "UNAUTHORIZED",
        ]
        if any(kw in error_str for kw in auth_keywords):
            return True
        if isinstance(e, (InternalError, TalkException)):
            data = getattr(e, "data", {}) or {}
            code = data.get("code", "")
            if isinstance(code, str) and any(kw in code.upper() for kw in auth_keywords):
                return True
        return False

    async def _try_refresh_and_recover(self) -> bool:
        """Attempt to refresh the token. Returns True if successful."""
        try:
            refresh_token = await self.base.storage.get("refreshToken")
            if refresh_token:
                await self.base.auth.try_refresh_token()
                logger.info("Token refreshed successfully during error recovery")
                return True
        except Exception as re:
            logger.warning(f"Token refresh during recovery failed: {re}")
        return False

    async def _listen_talk(self) -> None:
        """Listen to Talk events."""
        logger.info("[Talk] Event listener started")
        revision = 0
        global_rev = 0
        individual_rev = 0
        sync_expired_count = 0

        # Thrift field IDs for SyncResponse
        FIELD_OPERATION_RESPONSE = 1
        FIELD_FULL_SYNC_RESPONSE = 2

        # Thrift field IDs for OperationResponse
        OP_RESPONSE_FIELD_OPERATIONS = 1
        OP_RESPONSE_FIELD_HAS_MORE_OPS = 2
        OP_RESPONSE_FIELD_GLOBAL_EVENTS = 3
        OP_RESPONSE_FIELD_INDIVIDUAL_EVENTS = 4

        # Thrift field IDs for TGlobalEvents / TIndividualEvents
        EVENTS_FIELD_LAST_REVISION = 2

        # Thrift field IDs for FullSyncResponse
        FULL_SYNC_FIELD_NEXT_REVISION = 2

        # Thrift field IDs for Operation
        OP_FIELD_REVISION = 1
        OP_FIELD_TYPE = 3
        OP_FIELD_MESSAGE = 20

        # OpType enum values
        SEND_MESSAGE = 25
        RECEIVE_MESSAGE = 26

        while self.base.auth_token:
            try:
                result = await self.base.talk.sync(
                    limit=100,
                    revision=revision,
                    global_rev=global_rev,
                    individual_rev=individual_rev,
                )
                sync_expired_count = 0

                # Check for full sync response (field 2). Do not advance the
                # cursor yet: if the batch was truncated (hasMoreOps), moving
                # to nextRevision would skip the remaining messages.
                full_sync = result.get(FIELD_FULL_SYNC_RESPONSE, {})

                # Get operation response (field 1)
                op_response = result.get(FIELD_OPERATION_RESPONSE, {})
                operations = op_response.get(OP_RESPONSE_FIELD_OPERATIONS, [])
                has_more_ops = bool(op_response.get(OP_RESPONSE_FIELD_HAS_MORE_OPS, False))

                # Process every operation in this batch. A single malformed
                # event must not skip the messages that follow it.
                for op in operations:
                    try:
                        self.emit("event", op)

                        # Update revision from operation (field 1)
                        op_revision = op.get(OP_FIELD_REVISION)
                        if op_revision and op_revision > revision:
                            revision = op_revision

                        # Get operation type (field 3) - this is an enum value (int)
                        op_type = op.get(OP_FIELD_TYPE)
                        if op_type in (SEND_MESSAGE, RECEIVE_MESSAGE):
                            # Get message (field 20)
                            message = op.get(OP_FIELD_MESSAGE, {})

                            # Check for E2EE using contentMetadata.e2eeVersion (like linejs)
                            # Field 18 = contentMetadata
                            content_metadata = message.get(18) or message.get("contentMetadata", {})
                            e2ee_version = content_metadata.get("e2eeVersion") if content_metadata else None

                            # Decrypt if e2eeVersion is set (linejs just checks e2eeVersion)
                            if e2ee_version:
                                try:
                                    message = await self.base.e2ee.decrypt_e2ee_message(message)
                                except Exception as e:
                                    # Log E2EE decryption error but still emit the message
                                    logger.warning(f"[Talk] E2EE decrypt failed: {e}")

                            self.emit("message", TalkMessage(message, self))
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception(
                            "[Talk] Failed to process operation at revision %s",
                            op.get(OP_FIELD_REVISION),
                        )

                # Update globalRev from globalEvents (field 3)
                global_events = op_response.get(OP_RESPONSE_FIELD_GLOBAL_EVENTS, {})
                if global_events and isinstance(global_events, dict):
                    new_global_rev = global_events.get(EVENTS_FIELD_LAST_REVISION)
                    if new_global_rev:
                        global_rev = new_global_rev

                # Update individualRev from individualEvents (field 4)
                individual_events = op_response.get(OP_RESPONSE_FIELD_INDIVIDUAL_EVENTS, {})
                if individual_events and isinstance(individual_events, dict):
                    new_individual_rev = individual_events.get(EVENTS_FIELD_LAST_REVISION)
                    if new_individual_rev:
                        individual_rev = new_individual_rev

                # Safe to jump to the full-sync cursor only after every
                # pending operation in this batch has been processed.
                if full_sync and not has_more_ops:
                    next_rev = full_sync.get(FULL_SYNC_FIELD_NEXT_REVISION)
                    if next_rev:
                        revision = max(revision, next_rev)

                # A long poll normally blocks until an event, but some servers
                # return an empty operation list immediately. Sleep briefly so
                # an empty response cannot busy-loop the listener. If the
                # server says more operations are pending, retry quickly.
                if not operations:
                    await asyncio.sleep(0.1 if has_more_ops else 1.0)

            except asyncio.CancelledError:
                logger.info("[Talk] Listener cancelled")
                break
            except Exception as e:
                self.emit("error", e)
                if self._is_sync_session_expired(e):
                    # LINE ends an idle /SYNC4 long poll with 410. This is a
                    # transport reconnect, not a cursor reset: keeping the
                    # last revisions lets the next poll replay messages that
                    # arrived while the long poll was down. Resetting to zero
                    # forces a full sync that can omit those operations.
                    sync_expired_count += 1
                    if sync_expired_count <= 3:
                        logger.info(
                            "[Talk] Polling session ended; reconnecting (%d/3)",
                            sync_expired_count,
                        )
                        await asyncio.sleep(1)
                        continue
                    logger.warning(
                        "[Talk] Polling session ended repeatedly (%d); refreshing token",
                        sync_expired_count,
                    )
                    if await self._try_refresh_and_recover():
                        sync_expired_count = 0
                        revision = 0
                        global_rev = 0
                        individual_rev = 0
                        continue
                    logger.error("[Talk] Token refresh failed after repeated SYNC4 reconnect")
                    break
                if self._is_auth_error(e):
                    logger.warning(f"[Talk] Auth error detected: {e}")
                    if await self._try_refresh_and_recover():
                        # A 410 means the server dropped our SYNC4 session.
                        # Reusing the old revision keeps returning 410, so
                        # force a fresh full sync after refreshing the token.
                        revision = 0
                        global_rev = 0
                        individual_rev = 0
                        continue
                    else:
                        logger.error("[Talk] Token refresh failed, stopping listener")
                        break
                await asyncio.sleep(1)

    async def _listen_square(self) -> None:
        """Listen to Square events."""
        sync_token: str | None = None
        continuation_token: str | None = None
        subscription_id: int | None = None
        consecutive_errors = 0
        max_consecutive_errors = 10  # Increased from 5 to allow more recovery attempts
        base_backoff = 1.0  # Base delay in seconds
        max_backoff = 60.0  # Maximum delay in seconds

        # Thrift field IDs for FetchMyEventsResponse
        FIELD_SUBSCRIPTION = 1
        FIELD_EVENTS = 2
        FIELD_SYNC_TOKEN = 3
        FIELD_CONTINUATION_TOKEN = 4

        # Thrift field IDs for SquareEvent
        EVENT_FIELD_TYPE = 3
        EVENT_FIELD_PAYLOAD = 4

        # SquareEventType enum values
        NOTIFICATION_MESSAGE = 29  # main-chat message
        NOTIFICATION_THREAD_MESSAGE = 54  # message inside a thread

        # Thrift field IDs in SquareEventPayload
        PAYLOAD_NOTIFICATION_MESSAGE = 30
        PAYLOAD_NOTIFICATION_THREAD_MESSAGE = 52  # SquareEventNotificationThreadMessage

        # Thrift field IDs inside SquareEventNotificationThreadMessage
        THREAD_NOTIF_FIELD_CHAT_MID = 2
        THREAD_NOTIF_FIELD_SQUARE_MESSAGE = 3
        THREAD_NOTIF_FIELD_SENDER_DISPLAY_NAME = 4

        # Thrift field IDs for SquareEventNotificationMessage
        # Note: linejs uses fid 3 for squareMessage and fid 4 for senderDisplayName
        # winbotscript/line-protocol uses fid 2 and 3 respectively
        # We try both to support different protocol versions
        NOTIFICATION_FIELD_SQUARE_MESSAGE_V1 = 2  # winbotscript
        NOTIFICATION_FIELD_SQUARE_MESSAGE_V2 = 3  # linejs
        NOTIFICATION_FIELD_SENDER_DISPLAY_NAME_V1 = 3  # winbotscript
        NOTIFICATION_FIELD_SENDER_DISPLAY_NAME_V2 = 4  # linejs

        logger.info("[Square] Event listener started")

        while self.base.auth_token:
            try:
                result = await self.base.square.fetch_my_events(
                    sync_token=sync_token,
                    continuation_token=continuation_token,
                    subscription_id=subscription_id,
                )

                # Reset error counter on success
                consecutive_errors = 0

                # Extract syncToken (field 3) and continuationToken (field 4)
                new_sync_token = result.get(FIELD_SYNC_TOKEN)
                new_continuation_token = result.get(FIELD_CONTINUATION_TOKEN)

                # Extract subscription.subscriptionId (field 1, then subscriptionId)
                subscription = result.get(FIELD_SUBSCRIPTION, {})
                if isinstance(subscription, dict):
                    # subscriptionId is field 1 in SubscriptionState
                    subscription_id = subscription.get(1)

                # Process events (field 2)
                events = result.get(FIELD_EVENTS, [])

                def _handle_square_event(event: dict) -> None:
                    self.emit("square:event", event)

                    # Get event type (field 3) - this is an enum value (int)
                    event_type = event.get(EVENT_FIELD_TYPE)
                    # Get payload (field 4)
                    payload = event.get(EVENT_FIELD_PAYLOAD, {})

                    if event_type == NOTIFICATION_MESSAGE:
                        # Get notificationMessage (field 30)
                        notification_msg = payload.get(PAYLOAD_NOTIFICATION_MESSAGE, {})
                        # Get squareMessage - try both field IDs for protocol compatibility
                        sq_msg = notification_msg.get(NOTIFICATION_FIELD_SQUARE_MESSAGE_V1) or notification_msg.get(
                            NOTIFICATION_FIELD_SQUARE_MESSAGE_V2
                        )
                        # Get senderDisplayName - try both field IDs for protocol compatibility
                        sender_display_name = notification_msg.get(
                            NOTIFICATION_FIELD_SENDER_DISPLAY_NAME_V1, ""
                        ) or notification_msg.get(NOTIFICATION_FIELD_SENDER_DISPLAY_NAME_V2, "")
                        # squareChatMid lives at notification field 1 (per
                        # SquareEventNotificationMessage schema). For thread
                        # messages this is the only place the real chatMid
                        # is — inner Message.to holds the threadMid.
                        notif_chat_mid = notification_msg.get(1) or notification_msg.get("squareChatMid") or ""
                        if sq_msg:
                            self.emit(
                                "square:message",
                                SquareMessage(
                                    sq_msg,
                                    self,
                                    sender_display_name,
                                    square_chat_mid_override=notif_chat_mid,
                                ),
                            )
                    elif event_type == NOTIFICATION_THREAD_MESSAGE:
                        # Thread messages arrive on a separate event type with
                        # a separate payload struct. Without this branch we
                        # silently drop every in-thread message.
                        thread_notif = payload.get(PAYLOAD_NOTIFICATION_THREAD_MESSAGE, {})
                        sq_msg = thread_notif.get(THREAD_NOTIF_FIELD_SQUARE_MESSAGE) or thread_notif.get(
                            "squareMessage"
                        )
                        chat_mid = thread_notif.get(THREAD_NOTIF_FIELD_CHAT_MID) or thread_notif.get("chatMid") or ""
                        sender_display_name = (
                            thread_notif.get(THREAD_NOTIF_FIELD_SENDER_DISPLAY_NAME)
                            or thread_notif.get("senderDisplayName")
                            or ""
                        )
                        if sq_msg:
                            self.emit(
                                "square:message",
                                SquareMessage(
                                    sq_msg,
                                    self,
                                    sender_display_name,
                                    square_chat_mid_override=chat_mid,
                                ),
                            )

                for event in events:
                    try:
                        _handle_square_event(event)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        logger.exception("[Square] Failed to process event")

                # Handle pagination: if there's a continuation token, keep fetching
                # until all pending events are retrieved before going to long polling
                if new_continuation_token:
                    # More events to fetch - drain immediately, no sleep
                    continuation_token = new_continuation_token
                    if new_sync_token:
                        sync_token = new_sync_token
                else:
                    # No more pending events. Unlike Talk's /SYNC4 which holds the
                    # connection open for ~2 min, /SQ1 fetchMyEvents returns
                    # immediately even with nothing to deliver — without a sleep
                    # this loop spins at ~40 req/sec (observed). linejs's polling
                    # path uses sleep(1000) between empty polls; mirror that.
                    continuation_token = None
                    if new_sync_token:
                        sync_token = new_sync_token
                    await asyncio.sleep(1)

            except asyncio.CancelledError:
                logger.info("[Square] Listener cancelled")
                break
            except Exception as e:
                consecutive_errors += 1
                self.emit("square:error", e)

                error_msg = str(e)
                error_type = type(e).__name__

                # Check for auth errors first - try refresh before giving up
                if self._is_auth_error(e):
                    logger.warning(f"[Square] Auth error detected: {error_msg[:100]}")
                    if await self._try_refresh_and_recover():
                        consecutive_errors = 0  # Reset on successful refresh
                        continue
                    else:
                        logger.error("[Square] Token refresh failed, stopping listener")
                        break

                # Classify error type for better handling
                is_transient = any(
                    keyword in error_msg.lower() for keyword in ["timeout", "connection", "network", "reset", "refused"]
                ) or error_type in ["TimeoutError", "ConnectionError", "HTTPError"]

                if is_transient:
                    # Exponential backoff for transient errors
                    backoff_delay = min(base_backoff * (2 ** (consecutive_errors - 1)), max_backoff)
                    logger.warning(
                        f"[Square] Transient error ({error_type}): {error_msg[:100]}. "
                        f"Retry {consecutive_errors}/{max_consecutive_errors} in {backoff_delay:.1f}s"
                    )
                    await asyncio.sleep(backoff_delay)
                else:
                    # API errors - check if we should stop
                    if consecutive_errors >= max_consecutive_errors:
                        logger.error(
                            f"[Square] Stopping listener after {consecutive_errors} consecutive errors. "
                            f"Last error: {error_msg}"
                        )
                        logger.error(
                            "[Square] This may indicate the account has no Squares or "
                            "the device type doesn't support Square API."
                        )
                        break

                    logger.warning(
                        f"[Square] API error ({error_type}): {error_msg[:100]}. "
                        f"Retry {consecutive_errors}/{max_consecutive_errors}"
                    )
                    await asyncio.sleep(2)  # Fixed delay for API errors

    async def close(self) -> None:
        """Close the client and release resources."""
        # Cancel listener tasks
        for task in [
            self._talk_listener_task,
            self._square_listener_task,
            self._watchdog_task,
        ]:
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        await self.base.close()
