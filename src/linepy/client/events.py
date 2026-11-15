"""Event system for the LINE client."""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")
# EventHandler can be async or sync (sync handlers that return None or coroutine)
EventHandler = Callable[..., Coroutine[Any, Any, None] | None]


class TypedEventEmitter:
    """
    A typed event emitter supporting async event handlers.
    """

    def __init__(self) -> None:
        self._listeners: dict[str, list[EventHandler]] = defaultdict(list)
        self._waiters: dict[str, list[asyncio.Future[Any]]] = defaultdict(list)
        # The event loop only keeps weak references to tasks. Retain every
        # handler task here so a burst of messages cannot let one be garbage
        # collected before it runs.
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def _schedule(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _run_handler(
        self,
        handler: EventHandler,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> None:
        """Run one async handler; a failure must not affect other handlers."""
        try:
            await handler(*args, **kwargs)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Event handler %r failed", handler)

    async def _run_coro(self, coro: Coroutine[Any, Any, Any]) -> None:
        """Run a coroutine returned by a sync handler, logging failures."""
        try:
            await coro
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Event handler coroutine failed")

    def on(self, event: str, *handlers: EventHandler) -> "TypedEventEmitter":
        """
        Register event handlers.

        Args:
            event: The event name
            *handlers: Handler coroutines to register

        Returns:
            Self for chaining
        """
        for handler in handlers:
            self._listeners[event].append(handler)
        return self

    def off(self, event: str, *handlers: EventHandler) -> "TypedEventEmitter":
        """
        Unregister event handlers.

        Args:
            event: The event name
            *handlers: Handler coroutines to unregister

        Returns:
            Self for chaining
        """
        for handler in handlers:
            if handler in self._listeners[event]:
                self._listeners[event].remove(handler)
        return self

    def emit(self, event: str, *args: Any, **kwargs: Any) -> "TypedEventEmitter":
        """
        Emit an event to all registered handlers.

        Args:
            event: The event name
            *args: Positional arguments to pass to handlers
            **kwargs: Keyword arguments to pass to handlers

        Returns:
            Self for chaining
        """
        # Notify waiters
        for future in self._waiters.pop(event, []):
            if not future.done():
                future.set_result(args)

        # Call handlers
        for handler in self._listeners[event]:
            if asyncio.iscoroutinefunction(handler):
                # Async handler - schedule as task if there's a running loop
                try:
                    self._schedule(self._run_handler(handler, args, kwargs))
                except RuntimeError:
                    # No running event loop - use asyncio.run() for Python 3.10+
                    asyncio.run(self._run_handler(handler, args, kwargs))
            else:
                # Sync handler - call directly. A broken listener must not
                # prevent the remaining listeners from seeing this event.
                try:
                    result = handler(*args, **kwargs)
                except Exception:
                    logger.exception("Event handler %r failed", handler)
                    continue
                # If handler returns a coroutine, schedule it
                if asyncio.iscoroutine(result):
                    try:
                        self._schedule(self._run_coro(result))
                    except RuntimeError:
                        asyncio.run(result)

        return self

    async def wait_for(self, event: str, timeout: float | None = None) -> tuple[Any, ...]:
        """
        Wait for an event to be emitted.

        Args:
            event: The event name to wait for
            timeout: Optional timeout in seconds

        Returns:
            The arguments passed to emit()

        Raises:
            asyncio.TimeoutError: If timeout is reached
        """
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiters[event].append(future)

        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError:
            self._waiters[event].remove(future)
            raise
