"""Phase-timing recorder for the indexing pipeline.

A ``ProgressCallback`` decorator that observes ``on_phase_start`` /
``on_phase_done`` events and records the wall-clock duration of each
phase. Designed to compose with the real (Rich / Logging) callback so
the timing data is collected without touching pipeline internals.

Stages that build their own progress callback (generation, persistence)
share one :class:`PhaseTimings` table via :meth:`PhaseTimingRecorder.rebind`,
so a run reports one set of totals rather than one per progress bar.

The CLI writes the resulting ``timings`` dict into ``state.json`` so
before/after perf comparisons across runs become trivial:

.. code-block:: text

    state.json
    {
      "last_sync_commit": "...",
      "phase_timings": {
        "run": 170.54,
        "traverse": 4.21,
        "parse": 88.3,
        "graph.imports": 312.5,
        ...
      },
      "phase_cpu_seconds": {"run": 141.2, "parse": 86.9, ...}
    }

Phases nest (``persist.fts`` inside ``persist``) and some overlap, so the
entries can sum to more than ``run``. Compare each against ``run``, never
against the sum.

``phase_cpu_seconds`` is the processor time this process spent while each phase
was open (``time.process_time``). It covers every thread, so phases that run at
the same time each count the other's work, and one phase can exceed its wall
time. It leaves out child processes: ``git`` and worker pools show as wall time
with little CPU, as waiting does.
"""

from __future__ import annotations

import time
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from typing import Any


class PhaseTimings:
    """Accumulated per-phase wall-clock and CPU totals for one run.

    Repeated phases accumulate; the total is the sum of every visit. This
    matches how the user perceives the cost - "how much wall-clock time did
    this phase consume". Phases may overlap, so the totals can sum to more
    than the run's wall time.
    """

    def __init__(self) -> None:
        self._starts: dict[str, float] = {}
        self._totals: dict[str, float] = {}
        self._cpu_starts: dict[str, float] = {}
        self._cpu_totals: dict[str, float] = {}

    def start(self, phase: str) -> None:
        """Open ``phase``. Re-announcing an open phase keeps the first start.

        Callers announce a phase before the work begins and again once a real
        item total is known; resetting on the second call would drop whatever
        ran in between.
        """
        if phase not in self._starts:
            self._cpu_starts[phase] = time.process_time()
            self._starts[phase] = time.monotonic()

    def stop(self, phase: str) -> None:
        """Close ``phase``. A phase that never started is ignored."""
        started = self._starts.pop(phase, None)
        if started is not None:
            self._totals[phase] = self._totals.get(phase, 0.0) + (time.monotonic() - started)
            cpu = time.process_time() - self._cpu_starts.pop(phase)
            self._cpu_totals[phase] = self._cpu_totals.get(phase, 0.0) + cpu

    @property
    def totals(self) -> dict[str, float]:
        """Mapping of phase name -> accumulated seconds (rounded to 0.01s)."""
        return {name: round(secs, 2) for name, secs in self._totals.items()}

    @property
    def cpu_totals(self) -> dict[str, float]:
        """Phase name -> CPU seconds of all this process's threads, child processes left out."""
        return {name: round(secs, 2) for name, secs in self._cpu_totals.items()}

    def scoped(self, prefix: str) -> ScopedPhaseTimings:
        """A view that records into this table under ``prefix``.

        Keeps a stage that runs twice under the same phase names apart from
        its first visit instead of folding into it.
        """
        return ScopedPhaseTimings(self, prefix)


class ScopedPhaseTimings:
    """Start/stop forwarder that prefixes every phase name; see :meth:`PhaseTimings.scoped`."""

    def __init__(self, table: PhaseTimings, prefix: str) -> None:
        self._table = table
        self._prefix = prefix

    def start(self, phase: str) -> None:
        self._table.start(self._prefix + phase)

    def stop(self, phase: str) -> None:
        self._table.stop(self._prefix + phase)


class PhaseTimingRecorder:
    """Observes pipeline phase events and records wall-clock durations.

    Wraps another ``ProgressCallback`` (or ``None``) and transparently
    delegates every call. Each phase name is timed independently from its
    own ``on_phase_start`` to its matching ``on_phase_done``.
    """

    def __init__(self, inner: Any | None = None, timings: PhaseTimings | None = None) -> None:
        self._inner = inner
        self._timings = timings if timings is not None else PhaseTimings()

    @property
    def timings(self) -> dict[str, float]:
        """Mapping of phase name -> accumulated seconds (rounded to 0.01s)."""
        return self._timings.totals

    @property
    def table(self) -> PhaseTimings:
        """The shared totals table, for handing to a later stage."""
        return self._timings

    def rebind(self, inner: Any | None) -> PhaseTimingRecorder:
        """A recorder forwarding to ``inner`` that writes the same totals.

        Generation and persistence each own a progress bar built after the
        pipeline callback is gone; rebinding keeps their phases in one table.
        """
        return PhaseTimingRecorder(inner, self._timings)

    # ---- ProgressCallback protocol ----------------------------------

    def on_phase_start(self, phase: str, total: int | None) -> None:
        self._timings.start(phase)
        if self._inner is not None:
            self._inner.on_phase_start(phase, total)

    def on_item_done(self, phase: str) -> None:
        if self._inner is not None:
            self._inner.on_item_done(phase)

    def on_phase_done(self, phase: str) -> None:
        self._timings.stop(phase)
        if self._inner is not None:
            fn = getattr(self._inner, "on_phase_done", None)
            if callable(fn):
                fn(phase)

    def on_message(self, level: str, text: str) -> None:
        if self._inner is not None:
            self._inner.on_message(level, text)

    # Forward any other attribute the inner callback exposes (e.g.
    # ``set_cost`` on the Rich callback). Keeps the recorder a true
    # transparent wrapper without enumerating optional surface area.
    def __getattr__(self, name: str) -> Any:
        if self._inner is None:
            raise AttributeError(name)
        return getattr(self._inner, name)


def stamp_timings(
    state: MutableMapping[str, Any],
    wall: dict[str, float] | None,
    cpu: dict[str, float] | None,
    *,
    pages_rendered: int | None = None,
) -> None:
    """Record a run's timings and page count in *state*, dropping the last run's.

    With no *wall* the run timed nothing and *state* is left as it is.
    """
    if not wall:
        return
    state["phase_timings"] = wall
    for key, value in (("phase_cpu_seconds", cpu or None), ("pages_rendered", pages_rendered)):
        if value is None:
            state.pop(key, None)
        else:
            state[key] = value


@contextmanager
def timed(timings: PhaseTimings | ScopedPhaseTimings | None, name: str) -> Iterator[None]:
    """Time ``name`` into ``timings``, or do nothing when there is no table.

    For stages that have no progress callback for a recorder to observe.
    """
    if timings is None:
        yield
        return
    timings.start(name)
    try:
        yield
    finally:
        timings.stop(name)
