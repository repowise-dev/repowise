"""One background run per key in this process, and a wait after a failed one.

For work a request starts but does not wait for (a model call): readers asking
for the same thing share one task, and polling a failure does not pay per poll.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from typing import Any, Generic, TypeVar

import structlog

logger = structlog.get_logger(__name__)

T = TypeVar("T")
Key = tuple[str, ...]

RETRY_SECONDS = 600.0


class SingleFlight(Generic[T]):
    """Tasks and failures by key; *event* names a failed task in the log."""

    def __init__(self, event: str) -> None:
        self._event = event
        self.tasks: dict[Key, asyncio.Task[T | None]] = {}
        #: When the run for a key last failed.
        self.failures: dict[Key, float] = {}

    def start(
        self, key: Key, run: Callable[[], Coroutine[Any, Any, T | None]]
    ) -> asyncio.Task[T | None]:
        """The task under way for *key*, else a new one of *run*."""
        task = self.tasks.get(key)
        if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
            task = asyncio.create_task(run())
            self.tasks[key] = task
            task.add_done_callback(lambda t: self._finished(key, t))
        return task

    def _finished(self, key: Key, task: asyncio.Task[T | None]) -> None:
        if self.tasks.get(key) is task:
            self.tasks.pop(key, None)
        self.result(task)  # an error is logged whether or not a reader waited for it

    async def waited(self, task: asyncio.Task[T | None], wait: float | None) -> bool:
        """Whether *task* finished within *wait* seconds (``None``: however long it takes)."""
        if wait is None or wait > 0:
            await asyncio.wait({task}, timeout=wait)
        return task.done()

    def result(self, task: asyncio.Task[T | None]) -> T | None:
        """What a finished task returned; a failed one is logged and has nothing."""
        if task.cancelled():
            return None
        if exc := task.exception():
            logger.warning(self._event, error=f"{type(exc).__name__}: {exc}")
            return None
        return task.result()

    def cooling(self, key: Key) -> bool:
        """Whether the run for *key* failed within :data:`RETRY_SECONDS`."""
        return time.monotonic() - self.failures.get(key, -RETRY_SECONDS) < RETRY_SECONDS

    def failed(self, key: Key) -> None:
        """Remember a failed run, forgetting ones past their wait so the map stays small."""
        now = time.monotonic()
        for k in [k for k, t in self.failures.items() if now - t >= RETRY_SECONDS]:
            del self.failures[k]
        self.failures[key] = now
