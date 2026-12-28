"""Linear-time guards that hold on any machine: a growth ratio, not a budget.

A wall-clock budget fails whenever a shared runner is slow. How the time grows
with the input does not depend on the machine: the same work on an input four
times larger takes about 4x as long when it is linear and about 16x when it is
quadratic. :func:`assert_linear_growth` times both sizes in alternating
rounds and holds off garbage collection so a pause lands on neither side.

It reads the thread's CPU time, not the wall clock. When more processes run
than there are cores, a 7 ms run fits in one time slice and a 30 ms run waits
for its next one, so the wall clock reads a linear 4x as about 12x. Some
clocks count CPU time in ticks of 10 to 16 ms, so the rounds are summed: the
error of a tick averages out in a sum, and the best round would only be the
luckiest one.

Work that holds a frame per input byte (one regex match over a whole page) can
step up in cost per byte once its memory outgrows a CPU cache, about 2-3x on a
CI runner. Over a 4x input that step alone reads as 8-12x, so such a test
passes ``factor=16``: linear then measures 16-50x against a bound of 64, and
quadratic about 256x.
"""

from __future__ import annotations

import gc
import time
from collections.abc import Callable
from functools import partial
from typing import TypeVar

T = TypeVar("T")


#: CPU seconds each side spends per round at least.
_MIN_CPU_SECONDS = 0.1
_ROUNDS = 5
#: Wall seconds to reach that in. A run that takes longer waits instead of working.
_MAX_WALL_SECONDS = 10.0


def _cpu_seconds(run: Callable[[], object], times: int) -> float:
    started = time.thread_time()
    for _ in range(times):
        run()
    return time.thread_time() - started


def assert_linear_growth(
    run: Callable[[T], object],
    small: T,
    large: T,
    *,
    reset: Callable[[], object] | None = None,
    factor: int = 4,
    exponent: float = 1.5,
) -> None:
    """Fail when ``run(large)`` costs ``factor ** exponent`` times ``run(small)`` or more.

    *large* should be about *factor* times *small*. *run* does its work on the
    calling thread: CPU spent on another one is not seen. The bound sits midway,
    on a log scale, between linear (*factor*) and quadratic (*factor* squared):
    8 for the default 4x.
    Work with a cache step (see the module docstring) passes a higher
    *exponent*, still well short of quadratic's 2.
    *reset* runs before every call: pass the ``cache_clear`` of a per-input memo
    so every run does the work.
    """

    def work(value: T) -> None:
        if reset is not None:
            reset()
        run(value)

    sides = (partial(work, small), partial(work, large))
    spent = [0.0, 0.0]
    enabled = gc.isenabled()
    gc.disable()
    try:
        repeats = [1, 1]
        for side, call in enumerate(sides):
            started = time.perf_counter()
            while _cpu_seconds(call, repeats[side]) < _MIN_CPU_SECONDS:
                assert time.perf_counter() - started < _MAX_WALL_SECONDS, (
                    f"the run used under {_MIN_CPU_SECONDS} s of CPU on this thread in "
                    f"{_MAX_WALL_SECONDS} s: time work that stays on the calling thread"
                )
                repeats[side] *= 2
        for _ in range(_ROUNDS):
            for side, call in enumerate(sides):
                spent[side] += _cpu_seconds(call, repeats[side])
    finally:
        if enabled:
            gc.enable()
    each = [total / (_ROUNDS * times) for total, times in zip(spent, repeats, strict=True)]
    ratio = each[1] / each[0]
    assert ratio < factor**exponent, (
        f"{factor}x input took {ratio:.2f}x as long ({each[1] * 1e3:.1f} ms vs {each[0] * 1e3:.1f} ms)"
    )
