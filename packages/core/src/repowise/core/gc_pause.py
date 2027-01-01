"""Hold off cyclic garbage collection, or only its full passes, while large work runs."""

from __future__ import annotations

import gc
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_lock = threading.Lock()
_held = False
_spacing = 0  # blocks of full_gc_spaced() that are open
_unspaced = 0  # the limit to put back when the last one closes

#: Middle passes between two full ones inside :func:`full_gc_spaced`; Python's default is 10.
#: Python 3.14.0 to 3.14.4 ignores this limit, so there the block changes nothing.
_SPACED_FULL_PASSES = 1_000


@contextmanager
def cyclic_gc_paused() -> Iterator[None]:
    """No cyclic collection inside the block, for a build whose objects live until it ends.

    Each full collection its allocations trigger walks the whole heap and finds
    nothing. Reference counting still frees everything else; cycles made meanwhile
    wait for the next collection.

    The collector is the process's, so blocks in other threads count too: the one
    that turned it off turns it on again. A block that overlaps it never extends
    the pause, so a stream of them cannot keep the collector off. A collector that
    was already off stays off.
    """
    global _held
    with _lock:
        owner = not _held and gc.isenabled()
        if owner:
            gc.disable()
            _held = True
    try:
        yield
    finally:
        if owner:
            with _lock:
                _held = False
                gc.enable()


@contextmanager
def full_gc_spaced() -> Iterator[None]:
    """Full collections far rarer inside the block, the young ones as ever.

    For a run that keeps a repository's worth of objects alive: a full pass walks
    all of them and frees next to nothing, a young one frees the cycles just made.
    Not off, as such a run can last for hours. The next full pass after the block
    frees what waited, so a process that lives on keeps nothing.

    The limit is the process's: it returns when the last overlapping block closes.
    :func:`cyclic_gc_paused` moves no limit, so the two nest in any order.
    """
    global _spacing, _unspaced
    with _lock:
        if not _spacing:
            _unspaced = gc.get_threshold()[2]
            _limit_full_passes(max(_unspaced, _SPACED_FULL_PASSES))
        _spacing += 1
    try:
        yield
    finally:
        with _lock:
            _spacing -= 1
            if not _spacing:
                _limit_full_passes(_unspaced)


def _limit_full_passes(middle_passes: int) -> None:
    gc.set_threshold(*gc.get_threshold()[:2], middle_passes)


__all__ = ["cyclic_gc_paused", "full_gc_spaced"]
