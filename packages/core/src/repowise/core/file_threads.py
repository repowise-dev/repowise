"""Reading many small files: threads only while the disk makes a thread wait.

With the files in the system's cache such a read is nearly all Python, which
threads only make dearer (saleor's 4,650 files: twice the CPU, no time saved).
From a cold disk or a network mount most of it is waiting, and threads save that.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import TypeVar

T = TypeVar("T")
R = TypeVar("R")

#: Files between two looks at the clock.
_BATCH = 64
#: The wait, once longer than the work itself, that brings in threads.
_WAIT_S = 0.25
_THREADS = 8


def map_files(
    read: Callable[[T], R], files: Sequence[T], on_done: Callable[[int], None] | None = None
) -> list[R]:
    """``read`` of each of *files*, in their order. *on_done* hears how many were just done."""
    found: list[R] = []
    waited = worked = 0.0
    while len(found) < len(files) and (waited < _WAIT_S or waited < worked):
        began, cpu = time.perf_counter(), time.thread_time()
        batch = [read(file) for file in files[len(found) : len(found) + _BATCH]]
        used = time.thread_time() - cpu
        worked += used
        waited += time.perf_counter() - began - used
        found.extend(batch)
        if on_done is not None:
            on_done(len(batch))
    if len(found) < len(files):
        with ThreadPoolExecutor(max_workers=_THREADS) as pool:
            try:
                for result in pool.map(read, files[len(found) :]):
                    found.append(result)
                    if on_done is not None:
                        on_done(1)
            except BaseException:  # a failed read, or a cancelled run: leave the rest unread
                pool.shutdown(wait=False, cancel_futures=True)
                raise
    return found
