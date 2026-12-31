"""Hold off cyclic garbage collection while one large build runs."""

from __future__ import annotations

import gc
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_lock = threading.Lock()
_held = False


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


__all__ = ["cyclic_gc_paused"]
