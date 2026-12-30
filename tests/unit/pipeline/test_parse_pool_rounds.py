"""``run_with_deadline``'s scheduling, driven in-process with a fake executor.

The fake resolves futures from timer threads, so deadlines, requeues and
crash isolation run in this process where coverage and timing can see them.
``test_parse_pool_deadline.py`` covers the same behaviour with real workers.
"""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool

import pytest

from repowise.core.pipeline import parse_pool
from repowise.core.pipeline.parse_pool import (
    PENDING,
    ParseTimeoutError,
    ParseWorkerCrashError,
    run_with_deadline,
)


def _upper(item: str) -> str:
    return item.upper()


class _FakePool:
    """An executor whose tasks behave by item name.

    ``hang`` never finishes, nor does ``never begins``, whose worker is still
    starting; ``crash`` breaks the pool, failing every
    unfinished future with ``BrokenProcessPool``; ``victim`` never finishes in
    the first pool built and finishes normally in later ones; ``slow``
    finishes after a short delay; ``crash unseen`` is a ``crash`` that in the
    first pool only the next ``submit`` notices; ``last`` is a ``victim``
    that in later pools finishes at once and leaves them broken; anything else finishes right away.
    """

    def __init__(self, generation: int, began) -> None:
        self.generation = generation
        self.began = began
        self.pending: list[Future] = []
        self.widest = 0
        self.killed = False
        self.broken = False

    def submit(self, task, fn=None, idx=None, item=None):
        if self.broken:
            raise BrokenProcessPool("worker died")
        fut: Future = Future()
        if task is os.getpid:
            fut.set_result(0)
            return fut
        if item != "never begins":
            self.began[idx] = time.monotonic()
        self.pending.append(fut)
        self.widest = max(self.widest, sum(not f.done() for f in self.pending))
        if item in ("hang", "never begins") or (item in ("victim", "last") and self.generation == 0):
            return fut
        if item == "crash unseen" and self.generation == 0:
            self.broken = True
            return fut
        if item == "last":
            self.broken = True
            fut.set_result(fn(item))
            return fut
        if item in ("crash", "crash unseen"):
            for other in self.pending:
                if not other.done():
                    other.set_exception(BrokenProcessPool("worker died"))
            return fut
        delay = 0.3 if item == "slow" else 0.01
        threading.Timer(delay, self._finish, (fut, fn, item)).start()
        return fut

    @staticmethod
    def _finish(fut: Future, fn, item) -> None:
        if not fut.done():
            fut.set_result(fn(item))

    def shutdown(self, wait: bool = True, cancel_futures: bool = False) -> None:
        self.killed = not wait


@pytest.fixture
def pools(monkeypatch) -> list[tuple[int, _FakePool]]:
    built: list[tuple[int, _FakePool]] = []

    def new_pool(workers: int, began) -> _FakePool:
        pool = _FakePool(len(built), began)
        built.append((workers, pool))
        return pool

    monkeypatch.setattr(parse_pool, "_new_pool", new_pool)
    return built


def _run(items: list[str], workers: int, timeout: float | None) -> list:
    results = [PENDING] * len(items)
    run_with_deadline(_upper, items, workers, results, timeout=timeout)
    return results


def test_timeout_requeues_the_other_in_flight_task(pools) -> None:
    # ``victim`` is still running in the first pool when ``hang`` expires, so
    # it is requeued, not blamed, and finishes in the replacement pool.
    results = _run(["hang", "slow", "victim", "b"], workers=2, timeout=0.5)

    assert isinstance(results[0], ParseTimeoutError)
    assert str(results[0]) == "parse timed out after 0.5s"
    assert results[1:] == ["SLOW", "VICTIM", "B"]
    assert len(pools) == 2
    assert pools[0][1].killed, "the pool holding the stuck task is killed, not awaited"


def test_a_worker_that_never_starts_costs_its_file_the_startup_time(monkeypatch, pools) -> None:
    monkeypatch.setattr(parse_pool, "_STARTUP_TIMEOUT_S", 0.8)
    results = _run(["never begins", "hang", "c"], workers=2, timeout=0.2)

    assert isinstance(results[0], ParseTimeoutError)
    assert str(results[0]).startswith("parse worker did not start in")
    assert str(results[1]) == "parse timed out after 0.2s"
    assert results[2] == "C"


def test_crash_is_blamed_only_after_a_one_at_a_time_retry(pools) -> None:
    results = _run(["slow", "crash", "c"], workers=2, timeout=5.0)

    assert results[0] == "SLOW", "the task that was in flight beside the crash is retried"
    assert isinstance(results[1], ParseWorkerCrashError)
    assert results[2] == "C"
    # The shared pool breaks; a one-worker pool runs the two suspects in turn
    # until ``crash`` breaks it alone; a fresh shared pool finishes the rest.
    assert [workers for workers, _pool in pools] == [2, 1, 2]


def test_a_crash_first_noticed_while_handing_out_work_is_isolated(pools) -> None:
    results = _run(["crash unseen", "b", "c"], workers=2, timeout=5.0)

    assert isinstance(results[0], ParseWorkerCrashError)
    assert results[1:] == ["B", "C"]
    assert [workers for workers, _pool in pools] == [2, 1, 2]
    assert pools[0][1].killed


def test_a_worker_that_dies_between_tasks_costs_no_file(pools) -> None:
    results = _run(["last", "crash", "c"], workers=2, timeout=5.0)

    assert results[0] == "LAST"
    assert isinstance(results[1], ParseWorkerCrashError)
    assert results[2] == "C"
    # The pool ``last`` left broken blames nobody; ``crash`` gets one of its own.
    assert [workers for workers, _pool in pools] == [2, 1, 1, 2]


def test_a_pool_that_takes_no_task_is_left_to_the_fallback(monkeypatch, pools) -> None:
    real_new_pool = parse_pool._new_pool

    class _DiesAfterTheProbe(_FakePool):
        def submit(self, *args):
            fut = super().submit(*args)
            self.broken = True
            return fut

    def new_pool(workers: int, began):
        pool = real_new_pool(workers, began)
        return pool if len(pools) == 1 else _DiesAfterTheProbe(pool.generation, began)

    monkeypatch.setattr(parse_pool, "_new_pool", new_pool)
    results = [PENDING] * 3
    with pytest.raises(BrokenProcessPool):
        run_with_deadline(_upper, ["crash unseen", "b", "c"], 2, results, timeout=5.0)
    assert isinstance(results[0], ParseWorkerCrashError)
    assert results[1:] == [PENDING, PENDING]


def _run_from_one_worker(items: list[str], timeout: float | None) -> list:
    results = [PENDING] * len(items)
    run_with_deadline(_upper, items, 8, results, timeout=timeout, first_workers=1)
    return results


def test_small_work_stays_with_the_workers_it_began_with(pools) -> None:
    assert _run_from_one_worker(["a", "b", "c"], None) == ["A", "B", "C"]
    assert [pool.widest for _workers, pool in pools] == [1]


def test_files_behind_a_hanging_one_do_not_wait_for_its_deadline(monkeypatch, pools) -> None:
    monkeypatch.setattr(parse_pool, "_NARROW_FOR_S", 0.1)
    finished: list[tuple[int, float]] = []
    started = time.monotonic()
    results: list = [PENDING] * 4
    run_with_deadline(
        _upper,
        ["hang", "a", "b", "c"],
        8,
        results,
        timeout=2.0,
        on_done=lambda i, _r: finished.append((i, time.monotonic() - started)),
        first_workers=1,
    )
    assert isinstance(results[0], ParseTimeoutError)
    assert results[1:] == ["A", "B", "C"]
    assert max(at for i, at in finished if i) < 1.0
    assert len(pools) == 1, "widening keeps the running workers"
    assert pools[0][1].widest > 1


def test_no_deadline_waits_for_a_slow_task(pools) -> None:
    results = _run(["slow", "a"], workers=1, timeout=None)
    assert results == ["SLOW", "A"]
    assert len(pools) == 1


def test_zero_timeout_env_means_no_deadline(monkeypatch, pools) -> None:
    monkeypatch.setenv("REPOWISE_PARSE_TIMEOUT_S", "0")
    results = _run(["slow"], workers=1, timeout=parse_pool.parse_timeout_s())
    assert results == ["SLOW"]


@pytest.mark.parametrize("refused", ["the pool", "a task"])
def test_no_new_process_after_a_crash_never_sends_suspects_to_the_fallback(
    monkeypatch, pools, refused: str
) -> None:
    real_new_pool = parse_pool._new_pool

    class _TakesNoTask(_FakePool):
        def submit(self, *args):
            if args[0] is not os.getpid:
                raise OSError("no process left")
            return super().submit(*args)

    def new_pool(workers: int, began):
        if not pools:
            return real_new_pool(workers, began)
        if refused == "the pool":
            raise OSError("no process left")
        return _TakesNoTask(1, began)

    monkeypatch.setattr(parse_pool, "_new_pool", new_pool)
    results = [PENDING] * 3
    with pytest.raises(OSError, match="no process left"):
        run_with_deadline(_upper, ["crash", "b", "c"], 1, results, timeout=5.0)
    assert isinstance(results[0], ParseWorkerCrashError)
    assert results[1:] == [PENDING, PENDING]


def test_a_failed_probe_after_a_crash_never_sends_suspects_to_the_fallback(
    monkeypatch, pools
) -> None:
    real_new_pool = parse_pool._new_pool

    class _NoStart(_FakePool):
        def submit(self, *args):
            if args[0] is os.getpid:
                raise OSError("cannot spawn")
            return super().submit(*args)

    def new_pool(workers: int, began):
        pool = real_new_pool(workers, began)
        return pool if len(pools) == 1 else _NoStart(pool.generation, began)

    monkeypatch.setattr(parse_pool, "_new_pool", new_pool)
    results = [PENDING] * 3
    with pytest.raises(OSError, match="cannot spawn"):
        run_with_deadline(_upper, ["slow", "crash", "c"], 2, results, timeout=5.0)

    # Both suspects are resolved as crashes; only the never-started file is
    # left for the in-process fallback.
    assert isinstance(results[0], ParseWorkerCrashError)
    assert isinstance(results[1], ParseWorkerCrashError)
    assert results[2] is PENDING
