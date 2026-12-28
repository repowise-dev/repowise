"""A spawn process pool where no single file can stall or exhaust the parse.

Every task gets a deadline (``REPOWISE_PARSE_TIMEOUT_S``), counted from when its
worker begins it, not while that worker still starts. A thread cannot be
killed, so a task past its deadline is stopped by killing the pool's worker
processes: the late task is recorded as :class:`ParseTimeoutError`, the other
tasks that were in flight go back to the front of the queue, and a fresh pool
carries on. A worker that dies on its own (a native crash, an out-of-memory
kill) breaks the pool too. Its in-flight tasks are then retried one at a time,
so the one that crashes alone is recorded as :class:`ParseWorkerCrashError` and
the rest finish normally.

On Linux each worker's data segment is also capped
(``REPOWISE_PARSE_WORKER_MEMORY_MB``), so a runaway allocation becomes a
``MemoryError`` for that file instead of memory pressure on the host. Other
platforms have no per-process cap that covers ``mmap``; the deadline is their
only bound.
"""

from __future__ import annotations

import contextlib
import os
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import structlog

from repowise.core.cancellation import check_cancelled
from repowise.core.programs import spawn_context

logger = structlog.get_logger(__name__)

__all__ = [
    "PENDING",
    "ParseTimeoutError",
    "ParseWorkerCrashError",
    "parse_timeout_s",
    "run_with_deadline",
]

# Force ``spawn`` for the parse pool instead of the POSIX default ``fork``.
# A workspace init generates docs for one repo before ingesting the next, and
# forking after a native runtime with its own threads is live is what hung
# multi-repo inits at "Parsing files" (issue #678; it was LanceDB's then).
# ``spawn``
# starts clean workers that inherit no such runtime; it is already the default
# on Windows/macOS.
MP_SPAWN = spawn_context()

_TIMEOUT_ENV = "REPOWISE_PARSE_TIMEOUT_S"
# Normal files parse in well under a second, and the traverser caps parsed
# sources at 2 MB, so a minute is far past any legitimate parse even on a slow,
# shared CPU. It still stops a looping parser before it can grow without bound.
_DEFAULT_TIMEOUT_S = 60.0

_MEMORY_ENV = "REPOWISE_PARSE_WORKER_MEMORY_MB"
# A worker holds ~50 MB of grammars plus one file's tree; 2 GB is an order of
# magnitude above the largest parse and still bounded on a small host.
_DEFAULT_MEMORY_MB = 2048


# How long a fresh pool may take to run a no-op before it counts as unusable.
_STARTUP_TIMEOUT_S = 120

# How often a running pool wakes up to check for a first Ctrl-C.
_CANCEL_POLL_S = 0.25

# How long a run that began narrow stays so. Longer means its files are slower
# than their size says, or one hangs, and those behind it should not wait.
_NARROW_FOR_S = 3.0


class ParseTimeoutError(Exception):
    """A file's parse ran past the deadline; its worker was killed."""


class ParseWorkerCrashError(Exception):
    """A file's worker process died while parsing it, even when run alone."""


class _Pending:
    def __repr__(self) -> str:
        return "PENDING"


# Placeholder in a results list for a task that has no outcome yet.
PENDING: Any = _Pending()


def _env_number(name: str, default: float) -> float:
    """A non-negative number from *name*; unset or empty means *default*."""
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        value = -1.0
    if value < 0:
        logger.warning("invalid_parse_pool_env", name=name, value=raw)
        return default
    return value


def parse_timeout_s() -> float | None:
    """Per-file parse deadline in seconds; ``REPOWISE_PARSE_TIMEOUT_S=0`` turns it off."""
    value = _env_number(_TIMEOUT_ENV, _DEFAULT_TIMEOUT_S)
    return value or None


def _worker_memory_bytes() -> int:
    """Per-worker data-segment cap; ``REPOWISE_PARSE_WORKER_MEMORY_MB=0`` turns it off."""
    return int(_env_number(_MEMORY_ENV, _DEFAULT_MEMORY_MB) * 1024 * 1024)


def _limit_worker_memory(limit_bytes: int) -> None:
    """Pool initializer: cap this worker's data segment where the OS enforces it.

    ``RLIMIT_DATA`` rather than ``RLIMIT_AS``: since Linux 4.7 it counts the
    private writable mappings malloc and Python's arenas live in, but not the
    address space that shared libraries and guard reservations take, so a
    normal worker is nowhere near it. Never raises: a worker without the cap
    still parses.
    """
    if not limit_bytes:
        return
    try:
        import resource
    except ImportError:  # Windows has no rlimits
        return
    # Platforms without RLIMIT_DATA, or a hard limit we may not raise, leave
    # the worker uncapped.
    with contextlib.suppress(AttributeError, ValueError, OSError):
        _soft, hard = resource.getrlimit(resource.RLIMIT_DATA)
        if hard != resource.RLIM_INFINITY:
            limit_bytes = min(limit_bytes, hard)
        resource.setrlimit(resource.RLIMIT_DATA, (limit_bytes, hard))


# In a worker: when each task began, by index. Shared with the parent.
_began: Any = None


def _init_worker(limit_bytes: int, began: Any) -> None:
    global _began
    _began = began
    _limit_worker_memory(limit_bytes)


def _timed(fn: Callable[[Any], Any], idx: int, item: Any) -> Any:
    """Run ``fn(item)`` in a worker, noting when it began.

    The worker has started and imported *fn*'s module by now, so neither counts
    against the file. ``time.monotonic`` is one clock for every process.
    """
    _began[idx] = time.monotonic()
    return fn(item)


def _new_pool(workers: int, began: Any) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=MP_SPAWN,
        initializer=_init_worker,
        initargs=(_worker_memory_bytes(), began),
    )


def _kill_pool(pool: ProcessPoolExecutor) -> None:
    """Stop *pool* now, including a worker stuck in a task.

    A worker killed while it sends its result leaves the pool's manager thread
    reading the rest of it, and Python joins that thread at exit. The read ends
    once no process holds the write end of the pipe, and this one does too.
    """
    results = getattr(pool, "_result_queue", None)  # ``shutdown`` drops it
    # ``kill_workers`` is 3.14+; before that the process map is the only handle.
    procs = list((getattr(pool, "_processes", None) or {}).values())
    for proc in procs:
        with contextlib.suppress(Exception):
            proc.kill()
    pool.shutdown(wait=False, cancel_futures=True)
    for proc in procs:
        with contextlib.suppress(Exception):
            proc.join(timeout=5)
    with contextlib.suppress(Exception):
        results._writer.close()


class _Run:
    """State of one :func:`run_with_deadline` call across pool rebuilds."""

    def __init__(
        self,
        fn: Callable[[Any], Any],
        items: list[Any],
        results: list[Any],
        timeout: float | None,
        on_done: Callable[[int, Any], None] | None,
        first_workers: int | None = None,
    ) -> None:
        self.fn = fn
        self.items = items
        self.results = results
        self.timeout = timeout
        self.on_done = on_done
        self.queue: deque[int] = deque(i for i, r in enumerate(results) if r is PENDING)
        # Tasks that were in flight when a worker died, retried one at a time.
        self.suspects: deque[int] = deque()
        self.first_workers = first_workers
        # When the first pool was up: starting it is not time spent on the files.
        self.began: float | None = None
        # When each task began in the current pool, written by its worker; 0 before that.
        self.task_began: Any = ()

    def width(self, workers: int) -> int:
        """How many tasks may run now: *first_workers* at first, then *workers*."""
        if self.first_workers is None:
            return workers
        if self.began is not None and time.monotonic() - self.began >= _NARROW_FOR_S:
            return workers
        return min(self.first_workers, workers)

    def finish(self, idx: int, result: Any) -> None:
        self.results[idx] = result
        if self.on_done is not None:
            self.on_done(idx, result)

    def wait_budget(self, in_flight: dict[Future, tuple[int, float]]) -> float:
        if self.timeout is None:
            return _CANCEL_POLL_S
        first = min(self.deadline(*task) for task in in_flight.values())
        return min(_CANCEL_POLL_S, max(0.05, first - time.monotonic()))

    def deadline(self, idx: int, handed_out: float) -> float:
        """When task *idx* is late. Until it begins, its worker has the start-up time."""
        if began := self.task_began[idx]:
            return began + self.timeout
        return handed_out + _STARTUP_TIMEOUT_S

    def expire(self, in_flight: dict[Future, tuple[int, float]]) -> bool:
        """Record every task past its deadline; True when any was."""
        if self.timeout is None:
            return False
        now = time.monotonic()
        late = [f for f, task in in_flight.items() if now >= self.deadline(*task)]
        for fut in late:
            idx, handed_out = in_flight.pop(fut)
            message = f"parse timed out after {self.timeout:g}s"
            if not self.task_began[idx]:
                message = f"parse worker did not start in {now - handed_out:.0f}s"
            self.finish(idx, ParseTimeoutError(message))
        return bool(late)

    def collect(self, done: set[Future], in_flight: dict[Future, tuple[int, float]]) -> bool:
        """Record finished tasks; True when the pool broke under one of them."""
        broken = False
        for fut in done:
            exc = fut.exception()
            if isinstance(exc, BrokenProcessPool):
                broken = True
                continue
            idx, _started = in_flight.pop(fut)
            self.finish(idx, exc if exc is not None else fut.result())
        return broken

    def requeue(self, in_flight: dict[Future, tuple[int, float]], *, suspect: bool) -> None:
        """Send unfinished in-flight tasks back to the front of their queue."""
        target = self.suspects if suspect else self.queue
        target.extendleft(sorted((i for i, _s in in_flight.values()), reverse=True))
        in_flight.clear()

    def dispatch(
        self,
        pool: ProcessPoolExecutor,
        queue: deque[int],
        in_flight: dict[Future, tuple[int, float]],
        limit: int,
    ) -> bool:
        """Hand out tasks up to *limit*; False when the pool turns out to be broken."""
        # In flight never exceeds the workers it may have, so no task waits behind another.
        while queue and len(in_flight) < limit:
            idx = queue.popleft()
            try:
                future = pool.submit(_timed, self.fn, idx, self.items[idx])
            except Exception as exc:
                queue.appendleft(idx)  # never ran, so it is no suspect
                if isinstance(exc, BrokenProcessPool):
                    return False
                raise
            in_flight[future] = (idx, time.monotonic())
        return True

    def start(self, pool: ProcessPoolExecutor) -> None:
        """Run a no-op in *pool*; raise when it cannot, so the caller falls back.

        A pool that cannot start (spawn or import failure) is the
        environment's fault, not a file's.
        """
        pool.submit(os.getpid).result(timeout=_STARTUP_TIMEOUT_S)
        if self.began is None:
            self.began = time.monotonic()

    def blame_suspects(self) -> None:
        """Record every suspect as crashed, before the caller falls back.

        They were in flight when a worker died, so they never go to an
        in-process fallback, where a native crash would take the whole run down.
        """
        while self.suspects:
            self.finish(self.suspects.popleft(), ParseWorkerCrashError("parse worker crashed"))

    def round(self, workers: int) -> None:
        """Run tasks in one pool until the queue drains or the pool must go."""
        solo = bool(self.suspects)
        queue = self.suspects if solo else self.queue
        size = 1 if solo else workers
        self.task_began = MP_SPAWN.RawArray("d", len(self.items))
        # The pool starts a worker only for a task that finds none idle, so it holds
        # as many as were ever in flight, and widening needs no second pool.
        pool = _new_pool(size, self.task_began)
        in_flight: dict[Future, tuple[int, float]] = {}
        clean = False
        waiting = len(queue)
        try:
            self.start(pool)
            while queue or in_flight:
                limit = 1 if solo else self.width(workers)
                broken = not self.dispatch(pool, queue, in_flight, limit)
                if broken and len(queue) == waiting:
                    # It took no task at all, and the next one may not either.
                    raise BrokenProcessPool("the pool broke before its first task")
                budget = 0 if broken else self.wait_budget(in_flight)
                done, _ = wait(in_flight, budget, FIRST_COMPLETED)
                # A first Ctrl-C drops the queue; the ``finally`` kills the running workers.
                check_cancelled()
                if self.collect(done, in_flight) or broken:
                    self.on_broken(in_flight, solo)
                    return
                if self.expire(in_flight):
                    self.requeue(in_flight, suspect=solo)
                    return
            clean = True
        finally:
            if clean:
                pool.shutdown(wait=True)
            else:
                _kill_pool(pool)

    def on_broken(self, in_flight: dict[Future, tuple[int, float]], solo: bool) -> None:
        if solo and in_flight:
            # Alone in its pool, so this task is the one that killed it.
            (idx, _started) = next(iter(in_flight.values()))
            in_flight.clear()
            self.finish(idx, ParseWorkerCrashError("parse worker crashed"))
        else:
            self.requeue(in_flight, suspect=True)


def run_with_deadline(
    fn: Callable[[Any], Any],
    items: list[Any],
    workers: int,
    results: list[Any],
    *,
    timeout: float | None,
    on_done: Callable[[int, Any], None] | None = None,
    first_workers: int | None = None,
) -> None:
    """Run ``fn(item)`` for each :data:`PENDING` slot of *results* in a spawn pool.

    *first_workers* is for work so small that starting *workers* interpreters
    costs more than it: the run begins with that many, and if files still wait
    after :data:`_NARROW_FOR_S` it goes on with up to *workers*.

    Fills *results* in place, aligned with *items*: the return value, the
    exception the task raised, or a :class:`ParseTimeoutError` /
    :class:`ParseWorkerCrashError` instance. ``on_done(index, result)`` runs in
    the calling thread as each task resolves. A pool that cannot start, or
    breaks before it takes a task, raises, with every slot it did not resolve
    left :data:`PENDING` for the caller's fallback; slots that timed out or
    crashed are resolved, so a fallback never runs those files again.
    """
    run = _Run(fn, items, results, timeout, on_done, first_workers)
    while run.queue or run.suspects:
        try:
            run.round(workers)
        except Exception:
            run.blame_suspects()
            raise
