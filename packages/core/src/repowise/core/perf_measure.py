"""Time a command before and after a change and say whether it moved.

The owner of ``repowise perf measure``'s rule. Two modes, one verdict:
``faster``, ``slower`` or ``noise``, or ``too_cheap`` when the command is too
quick for process timing to say anything.

Interleaved (``--base-dir``, paired): each round runs the base, the head and
an A/A control. Each pair of rounds runs a random order, then the same
order with head and base swapped, so whatever one slot does to a run (the
first run of a round paying for a cold cache) lands on head and base equally
within the pair, and a load that recurs with the rounds cannot line up with
the order. The control repeats the base in even rounds and the head in odd
ones, so each checkout runs equally often and a cache one checkout warms per
run favours neither. Each round gives two ratios, head/base and the control
over the run it repeats. The speed is the median of the head/base ratios, with
their Q1-Q3 and a 95% bootstrap interval that resamples whole rounds. The
control ratios are what the same code does to itself on this machine right
now: the A/A band is how far their median sits from 1, at least 2%. The
interval already carries the run-to-run noise; the band adds the lean an A/A
comparison shows, so more rounds narrow what a verdict needs. The
verdict is ``faster`` only when the whole interval sits below ``1 - band``,
``slower`` only when it sits above ``1 + band``, else ``noise``. Machine drift
during the session lands on every run of a round alike, so the per-round
ratios cancel it. The control repeats a checkout in its own directory, so it
cannot see what the directory itself does to a run (another filesystem,
another depth for module lookups): base and head must sit side by side
(:func:`placed_apart`), or the verdict is ``noise`` whatever the interval says.

Before and after (``--save`` then ``--against``, unpaired): the two sides run
in different sessions, so nothing pairs them. The speed is the ratio of the two
medians with a bootstrap interval that resamples each side on its own. What
the machine does between two sessions is invisible from inside either one, so
each session also times a fixed pure-Python loop before every run
(:func:`machine_probe`): the same code in both sessions, the unpaired mode's
A/A control. The band is how far the probe's median moved between the
sessions plus the larger split-half lean (each side's later half of runs
against its earlier half), never narrower than twice that split-half noise
and at least 5%. Ceiling: the probe sees CPU speed and load; a command slowed
by something it does not share (disk, network) can still drift past the
band, which ``--base-dir`` avoids. A side timed without
the probe (a baseline from an older version) falls back to twice the larger
split-half noise, at least 5%, and the result says the drift is unknown.

Too cheap: when a base run takes under twice what an empty shell takes to
start, the run is mostly process start-up and its noise, so no speed verdict
is given at all. That is checked before ``slower`` or ``faster``.

Wall time is noisy evidence. It informs an agent's next step and never gates
anything. CPU time (user + system of the whole process tree) is reported next
to it as context; the verdict is on wall time.
"""

from __future__ import annotations

import json
import math
import os
import platform
import random
import re
import statistics
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from repowise.core.command_runner import CommandRun
from repowise.core.stats import (
    RatioInterval,
    bootstrap_median_ratio,
    bootstrap_paired_median_ratio,
    percentile,
)

DEFAULT_RUNS = 10
#: Two runs per half is the least a noise probe can split.
MIN_RUNS = 4
BEFORE_AFTER_FLOOR = 0.05
INTERLEAVED_FLOOR = 0.02
NOISE_MULTIPLIER = 2.0
CONFIDENCE = 0.95
#: A paired result whose interval reaches past the band grows to this many
#: times ``--runs`` rounds, then is decided once more (:func:`straddles`).
EXTEND_FACTOR = 2
#: Wall seconds the extra rounds may take. A pair starts only when a pair at
#: the rounds' median pace still fits; a slow command stops short of
#: :data:`EXTEND_FACTOR` and the result says how many rounds ran. Ceiling: one
#: run that hangs can still take up to ``--timeout``.
EXTEND_BUDGET_S = 300.0
#: The interval's confidence on that second look. The first look already
#: spends the usual 5%, so the second is held to 97.5% to keep what it adds
#: small: about 1 false verdict in 200 sessions of unchanged code, simulated.
EXTENDED_CONFIDENCE = 0.975
#: Iterations of :func:`machine_probe`'s loop: about 20 ms on a recent laptop.
PROBE_LOOPS = 400_000
#: An unpaired band this wide cannot call a modest change: the output points
#: to ``--base-dir``, and ``--save`` warns when its own runs already spread this far.
WIDE_UNPAIRED_BAND = 0.10
#: A base run under this many times an empty shell's start-up is too cheap to time.
TOO_CHEAP_MULTIPLE = 2.0
#: Runs of :data:`NOOP_COMMAND` whose median is the start-up cost.
SPAWN_PROBE_RUNS = 5
#: A command every shell runs and that does nothing: ``cmd /c`` and ``sh -c`` alike.
NOOP_COMMAND = "exit 0"
#: CPU seconds per wall second from which runs count as parallel.
PARALLEL_CPU_SHARE = 1.5
#: Machine facts that must match for two sessions' run times to be compared.
HARDWARE_KEYS = ("os", "arch", "cpu_model", "logical_cpus")

#: ``.repowise/perf/<name>.json``; the format version is bumped on a breaking
#: change so an old baseline is refused rather than misread.
BASELINE_DIR = "perf"
#: 2: run times end when the process is reaped; version 1 runs on POSIX ended at
#: the next poll of a sleep-poll wait (up to 50 ms late), so they are not
#: comparable with today's.
BASELINE_VERSION = 2
_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")
#: What the verdict compares, in the words a plan's ``verify.measure`` uses.
METRIC = "median wall time"

Verdict = Literal["faster", "slower", "noise", "too_cheap"]
Mode = Literal["before_after", "interleaved"]
#: The three runs of an interleaved round: base, the A/A control, head.
RoundSide = Literal["base", "control", "head"]
ROUND_SIDES: tuple[RoundSide, ...] = ("base", "control", "head")

#: Runs the command once in a directory. ``run_command`` bound to a command
#: string and a timeout in production; a fake in tests.
Runner = Callable[[Path], CommandRun]


class CommandFailedError(Exception):
    """A run exited non-zero or timed out: there is no timing to report."""

    def __init__(self, side: str, index: int, run: CommandRun) -> None:
        how = "timed out" if run.timed_out else f"exited {run.exit_code}"
        which = f"warmup run {-index}" if index < 0 else f"run {index}"
        super().__init__(f"{side} {which} {how}")
        self.side = side
        self.index = index
        self.run = run


class BaselineError(Exception):
    """A baseline name is invalid, or its file is missing or unreadable."""


def _checked(run: CommandRun, side: str, index: int) -> CommandRun:
    if not run.ok:
        raise CommandFailedError(side, index, run)
    return run


def collect(
    runner: Runner, cwd: Path, *, runs: int, warmup: int, side: str = "head"
) -> list[CommandRun]:
    """*warmup* discarded runs, then *runs* timed ones, in *cwd*."""
    for i in range(warmup):
        _checked(runner(cwd), side, -(i + 1))
    return [_checked(runner(cwd), side, i + 1) for i in range(runs)]


def round_orders(rounds: int, rng: random.Random) -> list[tuple[RoundSide, ...]]:
    """The run order of each of *rounds* rounds: per pair, a random order, then
    the same order with head and base swapped.

    Within a pair head and base each take both of their slots once, so whatever
    a slot does to a run cancels (a fixed rotation does not: it puts head two
    slots after base once and one slot before it twice; reversing the order
    does not either: it leaves the middle slot to the same run). Drawing the
    order keeps a load that recurs with the rounds from lining up with it.
    """
    swap: dict[RoundSide, RoundSide] = {"base": "head", "head": "base", "control": "control"}
    orders: list[tuple[RoundSide, ...]] = []
    while len(orders) < rounds:
        first = tuple(rng.sample(ROUND_SIDES, len(ROUND_SIDES)))
        orders += [first, tuple(swap[side] for side in first)]
    return orders[:rounds]


def control_repeats(index: int) -> Literal["base", "head"]:
    """The side round *index*'s A/A control runs again: base in even rounds, head in odd."""
    return "base" if index % 2 == 0 else "head"


def collect_rounds(
    runner: Runner,
    base_cwd: Path,
    head_cwd: Path,
    *,
    rounds: int,
    warmup: int,
    rng: random.Random | None = None,
    first: int = 0,
) -> dict[RoundSide, list[CommandRun]]:
    """*rounds* rounds in :func:`round_orders`, after *warmup* untimed runs per side.

    The control runs in the checkout :func:`control_repeats` names. Run *i* of
    each side is round *first + i*. Ceiling: a checkout that keeps getting much faster
    run after run (a cache still filling, each run about 10% quicker than the
    last) can lean the median after the one warm-up; ``--warmup`` covers it.
    """
    for i in range(warmup):
        _checked(runner(base_cwd), "base", -(i + 1))
        _checked(runner(head_cwd), "head", -(i + 1))
    runs: dict[RoundSide, list[CommandRun]] = {side: [] for side in ROUND_SIDES}
    for r, order in enumerate(round_orders(rounds, rng or random.Random()), start=first):
        for side in order:
            which = control_repeats(r) if side == "control" else side
            cwd = head_cwd if which == "head" else base_cwd
            runs[side].append(_checked(runner(cwd), side, r + 1))
    return runs


def extend_rounds(
    runner: Runner,
    base_cwd: Path,
    head_cwd: Path,
    runs: dict[RoundSide, list[CommandRun]],
    *,
    rounds: int,
    rng: random.Random,
    budget_s: float = EXTEND_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> dict[RoundSide, list[CommandRun]]:
    """*runs* with pairs of rounds added until it holds *rounds* rounds, or the
    next pair would not fit in *budget_s* seconds at the median pace of the
    rounds so far. Pairs keep each order next to its head-and-base swap
    (:func:`round_orders`). Ceiling: an odd count of rounds before the first
    pair leaves its last order without its swap."""
    pair_s = 2 * sum(statistics.median(r.seconds for r in runs[side]) for side in ROUND_SIDES)
    started = clock()
    while len(runs["base"]) + 2 <= rounds and clock() - started + pair_s <= budget_s:
        more = collect_rounds(
            runner, base_cwd, head_cwd, rounds=2, warmup=0, rng=rng, first=len(runs["base"])
        )
        for side in ROUND_SIDES:
            runs[side] = runs[side] + more[side]
    return runs


def straddles(result: Comparison) -> bool:
    """A paired ``noise`` that looks like a change: the estimate sits past the
    band but the interval does not clear it. More rounds may decide it. A noise
    whose estimate sits inside the band is a clean noise and is left alone, and
    so is one held by placement, which no number of rounds changes."""
    if not result.paired or result.verdict != "noise" or result.apart:
        return False
    estimate, band = result.interval.estimate, result.threshold
    return estimate > 1.0 + band or estimate < 1.0 - band


def machine_probe(loops: int = PROBE_LOOPS) -> float:
    """Wall seconds for a fixed pure-Python loop in this process: how fast this
    machine runs the same code right now. Timed before each unpaired run, it
    is the A/A control two sessions share (:func:`compare`)."""
    start = time.perf_counter()
    total = 0
    for i in range(loops):
        total += i * i
    return time.perf_counter() - start


def spawn_cost(runner: Runner, cwd: Path, *, runs: int = SPAWN_PROBE_RUNS) -> float | None:
    """The median wall time of *runner*, bound to :data:`NOOP_COMMAND`, in *cwd*.

    What starting a shell costs on this machine with nothing to do: the floor
    under every run time. ``None`` when the no-op does not run cleanly.
    """
    probes = [runner(cwd) for _ in range(runs)]
    if not all(p.ok and p.seconds > 0 for p in probes):
        return None
    return statistics.median(p.seconds for p in probes)


def too_cheap(base_median: float, spawn_s: float | None) -> bool:
    """Whether a base run is too short for its time to mean anything.

    Under :data:`TOO_CHEAP_MULTIPLE` times the start-up cost, most of a run is
    process start-up and its noise, so a ratio reads about 1 whatever the
    change did, or swings either way. An unknown start-up cost never refuses.
    """
    return spawn_s is not None and base_median < TOO_CHEAP_MULTIPLE * spawn_s


def timings(runs: Sequence[CommandRun]) -> tuple[list[float], list[float] | None]:
    """Wall seconds per run, and CPU seconds per run when every run has them."""
    cpu = [r.cpu_seconds for r in runs]
    known = [c for c in cpu if c is not None]
    return [r.seconds for r in runs], (known if known and len(known) == len(cpu) else None)


def split_noise(samples: Sequence[float]) -> float:
    """How far the later half's median sits from the earlier half's, as a fraction.

    A base-versus-base comparison from runs already taken: the same command
    on the same code, so any difference is the machine. With an odd count the
    middle run is left out of both halves.
    """
    half = len(samples) // 2
    if half == 0:
        return 0.0
    early = statistics.median(samples[:half])
    late = statistics.median(samples[len(samples) - half :])
    return abs(late / early - 1.0)


def threshold(mode: Mode, noises: Sequence[float]) -> float:
    floor = INTERLEAVED_FLOOR if mode == "interleaved" else BEFORE_AFTER_FLOOR
    return max(floor, NOISE_MULTIPLIER * max(noises, default=0.0))


def unpaired_band(drift: float, noises: Sequence[float]) -> float:
    """The band an unpaired interval must clear: how far the machine probe moved
    between the two sessions (*drift*, head probe median over base) plus the
    larger split-half lean, and never narrower than :func:`threshold`'s twice
    the split-half noise (at least :data:`BEFORE_AFTER_FLOOR`).

    The drift and the lean add: drift moves every run of one session, a lean
    moves part of one side. The probe sees CPU speed and load only, so a steady
    probe never narrows the band below the rule without it: a command slowed
    by something the probe does not share keeps that protection. On simulated
    sessions unchanged code read faster or slower in 0 of 200 wherever the
    probe sees the drift, and never more often than without the probe.
    """
    lean = max(noises, default=0.0)
    return max(threshold("before_after", noises), abs(drift - 1.0) + lean)


def quartiles(values: Sequence[float]) -> tuple[float, float]:
    """Q1 and Q3 of *values* (nearest rank, so both are observed values)."""
    q1 = percentile(values, 0.25, method="nearest_rank")
    q3 = percentile(values, 0.75, method="nearest_rank")
    if q1 is None or q3 is None:
        raise ValueError("quartiles of no values")
    return q1, q3


def aa_band(control_ratios: Sequence[float]) -> float:
    """The A/A band: how far the control ratios' median sits from 1.

    The control runs base or head again, so a median away from 1 is a lean
    this machine gives the same code right now (slot order, a warming cache).
    The paired interval already carries the run-to-run spread, so the band
    takes only the lean: measured against the per-round spread instead, it
    would count the noise twice and no number of rounds could clear it.
    At least :data:`INTERLEAVED_FLOOR`.
    """
    return max(INTERLEAVED_FLOOR, abs(statistics.median(control_ratios) - 1.0))


def placed_apart(base_cwd: Path, head_cwd: Path) -> str | None:
    """Why base and head do not run side by side, or ``None`` when they do.

    Side by side: two directories at the same depth that differ in one path
    component (``/work/base`` and ``/work/head``, or ``/w/a/pkg`` and
    ``/w/b/pkg``), on one filesystem. The A/A control repeats a checkout in its
    own directory, so a cost that comes from where a checkout sits (another
    filesystem or image layer, a deeper path that module lookups walk) is
    invisible to it: an identical, unpatched copy in ``/work`` against an
    install in an image layer under ``/usr/lib`` ran about 2% apart (interval
    0.959 to 0.981) while the control read 1.000, and once read slower (1.023,
    past the 2% band); side by side the same copies read noise. Ceiling: siblings on one filesystem are taken as equal;
    a sibling copy that differs by how it was written (one in an image layer,
    one copied at run time) is not detected.
    """
    base_parts = Path(os.path.normcase(base_cwd)).parts
    head_parts = Path(os.path.normcase(head_cwd)).parts
    if len(base_parts) != len(head_parts) or (
        sum(a != b for a, b in zip(base_parts, head_parts, strict=True)) != 1
    ):
        return f"the base runs in {base_cwd}, not beside the head in {head_cwd}"
    # The drive too: Windows reports no device before Python 3.12.
    if base_cwd.drive.lower() != head_cwd.drive.lower() or _device(base_cwd) != _device(head_cwd):
        return f"the base in {base_cwd} sits on another filesystem than the head in {head_cwd}"
    return None


def _device(path: Path) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        # A directory that cannot be read fails its runs anyway; no reason here.
        return None


def verdict(interval: RatioInterval, limit: float) -> Verdict:
    """``faster`` or ``slower`` only when the whole interval clears ``1 -/+ limit``."""
    if interval.high < 1.0 - limit:
        return "faster"
    if interval.low > 1.0 + limit:
        return "slower"
    return "noise"


@dataclass(frozen=True)
class Side:
    """One side's timed runs and where they ran."""

    samples: list[float]
    commit: str | None = None
    dirty: bool | None = None
    cwd: str | None = None
    #: CPU seconds per run, aligned with *samples*; ``None`` when unknown.
    cpu_samples: list[float] | None = None
    #: :func:`machine_probe` seconds timed before each run (unpaired only).
    probe_samples: list[float] | None = None

    @property
    def median(self) -> float:
        return statistics.median(self.samples)

    @property
    def cpu_median(self) -> float | None:
        return statistics.median(self.cpu_samples) if self.cpu_samples else None

    @property
    def probe_median(self) -> float | None:
        return statistics.median(self.probe_samples) if self.probe_samples else None

    def to_json(self) -> dict[str, Any]:
        return {
            "runs": len(self.samples),
            "median_s": self.median,
            "samples_s": list(self.samples),
            "noise": split_noise(self.samples),
            "cpu_median_s": self.cpu_median,
            "commit": self.commit,
            "dirty": self.dirty,
            "cwd": self.cwd,
        }


@dataclass(frozen=True)
class Comparison:
    mode: Mode
    base: Side
    head: Side
    interval: RatioInterval
    #: The band the interval must clear: the A/A band paired; unpaired, the
    #: machine drift plus the split-half lean, or twice the split-half noise.
    threshold: float
    verdict: Verdict
    #: The A/A control's runs; set only for paired (interleaved) runs.
    control: Side | None = None
    #: Q1 and Q3 of the per-round head/base ratios (paired only).
    spread: tuple[float, float] | None = None
    #: Q1 and Q3 of the per-round control ratios, each over the run it repeats (paired only).
    control_spread: tuple[float, float] | None = None
    #: The median of those control ratios (paired only): the A/A band's source.
    control_median: float | None = None
    #: The median start-up cost of an empty shell in this session, in seconds.
    spawn_s: float | None = None
    #: Rounds asked for (``--runs``); fewer than were run when a straddling
    #: result was extended (paired only).
    planned_rounds: int | None = None
    #: Why base and head do not sit side by side (:func:`placed_apart`), which
    #: holds the verdict at ``noise`` (paired only).
    apart: str | None = None

    @property
    def paired(self) -> bool:
        return self.control is not None

    @property
    def machine_drift(self) -> float | None:
        """Unpaired: head's probe median over base's; ``None`` when either has none."""
        base, head = self.base.probe_median, self.head.probe_median
        if self.paired or base is None or head is None:
            return None
        return head / base

    @property
    def threshold_rule(self) -> str:
        if self.paired:
            return "aa_band"
        return "split_noise" if self.machine_drift is None else "machine_drift"

    def drift_json(self) -> dict[str, float] | None:
        drift = self.machine_drift
        if drift is None or self.base.probe_median is None or self.head.probe_median is None:
            return None
        return {
            "base_probe_s": self.base.probe_median,
            "head_probe_s": self.head.probe_median,
            "ratio": drift,
        }

    def cpu_per_wall(self) -> float | None:
        """CPU seconds per wall second on the side that uses more: above 1 is parallel."""
        shares = [
            side.cpu_median / side.median
            for side in (self.base, self.head)
            if side.cpu_median is not None
        ]
        return max(shares) if shares else None

    def cpu_json(self) -> dict[str, Any] | None:
        base_cpu, head_cpu = self.base.cpu_median, self.head.cpu_median
        if base_cpu is None or head_cpu is None:
            return None
        share = self.cpu_per_wall()
        return {
            "base_median_s": base_cpu,
            "head_median_s": head_cpu,
            "ratio": head_cpu / base_cpu if base_cpu > 0 else None,
            "cpu_per_wall": share,
            "parallel": share is not None and share >= PARALLEL_CPU_SHARE,
        }

    def to_json(self) -> dict[str, Any]:
        q1, q3 = self.spread or (None, None)
        # Unpaired only, so a paired document keeps exactly its keys.
        unpaired = {} if self.paired else {"machine_drift": self.drift_json()}
        return {
            "mode": self.mode,
            "verdict": self.verdict,
            "paired": self.paired,
            "base": self.base.to_json(),
            "control": self.control.to_json() if self.control else None,
            "head": self.head.to_json(),
            "ratio": {
                "estimate": self.interval.estimate,
                "low": self.interval.low,
                "high": self.interval.high,
                "q1": q1,
                "q3": q3,
                "confidence": self.interval.confidence,
                "method": self.interval.method,
            },
            "control_ratio": (
                {
                    "median": self.control_median,
                    "q1": self.control_spread[0],
                    "q3": self.control_spread[1],
                }
                if self.control_spread
                else None
            ),
            "rounds": (
                {
                    "used": len(self.base.samples),
                    "planned": self.planned_rounds,
                    "extended": self.planned_rounds is not None
                    and len(self.base.samples) > self.planned_rounds,
                }
                if self.paired
                else None
            ),
            "threshold": self.threshold,
            "threshold_rule": self.threshold_rule,
            **unpaired,
            # Only when it holds the verdict, so a side-by-side document keeps its keys.
            **({"placed_apart": self.apart} if self.apart else {}),
            "too_cheap": self.verdict == "too_cheap",
            "spawn_s": self.spawn_s,
            "cpu": self.cpu_json(),
        }


def _decide(
    interval: RatioInterval,
    limit: float,
    base: Side,
    spawn_s: float | None,
    apart: str | None = None,
) -> Verdict:
    # Too cheap first: a run that is mostly start-up reads about 1 either way.
    if too_cheap(base.median, spawn_s):
        return "too_cheap"
    # Placed apart, a change and where the checkouts sit cannot be told apart.
    return "noise" if apart else verdict(interval, limit)


def compare(base: Side, head: Side, *, spawn_s: float | None = None) -> Comparison:
    """Unpaired: runs from two sessions, a saved base and the head now.

    With probe samples on both sides the band is :func:`unpaired_band`; without
    (a side timed before the probe existed) it is twice the larger split-half
    noise, which cannot see the machine change between the sessions.
    """
    interval = bootstrap_median_ratio(head.samples, base.samples, confidence=CONFIDENCE)
    noises = (split_noise(base.samples), split_noise(head.samples))
    if base.probe_median is not None and head.probe_median is not None:
        limit = unpaired_band(head.probe_median / base.probe_median, noises)
    else:
        limit = threshold("before_after", noises)
    return Comparison(
        "before_after",
        base,
        head,
        interval,
        limit,
        _decide(interval, limit, base, spawn_s),
        spawn_s=spawn_s,
    )


def compare_paired(
    base: Side,
    control: Side,
    head: Side,
    *,
    spawn_s: float | None = None,
    planned_rounds: int | None = None,
    apart: str | None = None,
) -> Comparison:
    """Paired: run *i* of each side is round *i* of :func:`collect_rounds`.

    Rounds past *planned_rounds* mean the result was extended
    (:func:`extend_rounds`): the interval is then held to
    :data:`EXTENDED_CONFIDENCE`. *apart* (:func:`placed_apart`) holds the
    verdict at ``noise``.
    """
    extended = planned_rounds is not None and len(base.samples) > planned_rounds
    confidence = EXTENDED_CONFIDENCE if extended else CONFIDENCE
    interval = bootstrap_paired_median_ratio(head.samples, base.samples, confidence=confidence)
    ratios = [h / b for h, b in zip(head.samples, base.samples, strict=True)]
    control_ratios = [
        c / (b if control_repeats(r) == "base" else h)
        for r, (c, b, h) in enumerate(zip(control.samples, base.samples, head.samples, strict=True))
    ]
    limit = aa_band(control_ratios)
    return Comparison(
        "interleaved",
        base,
        head,
        interval,
        limit,
        _decide(interval, limit, base, spawn_s, apart),
        control=control,
        spread=quartiles(ratios),
        control_spread=quartiles(control_ratios),
        control_median=statistics.median(control_ratios),
        spawn_s=spawn_s,
        planned_rounds=planned_rounds,
        apart=apart,
    )


def machine_scope() -> dict[str, str]:
    """What machine run times were taken on, for comparing two sessions."""
    return {
        "os": platform.system(),
        "os_release": platform.release(),
        "arch": platform.machine(),
        "logical_cpus": str(os.cpu_count() or ""),
        "cpu_model": _cpu_model(),
        "python": platform.python_version(),
        "host": platform.node(),
    }


def machine_mismatch(saved: Mapping[str, str], current: Mapping[str, str]) -> list[str]:
    """The :data:`HARDWARE_KEYS` both machines record and that differ."""
    return [
        key
        for key in HARDWARE_KEYS
        if saved.get(key) and current.get(key) and saved[key] != current[key]
    ]


def _cpu_model() -> str:
    try:
        if sys.platform == "win32":
            import winreg

            key = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                return str(winreg.QueryValueEx(handle, "ProcessorNameString")[0]).strip()
        if sys.platform == "darwin":
            out = subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True, text=True, timeout=5, check=False,
            )  # fmt: skip
            return out.stdout.strip() or platform.processor()
        for line in Path("/proc/cpuinfo").read_text(encoding="utf-8").splitlines():
            if line.lower().startswith(("model name", "hardware")):
                return line.split(":", 1)[1].strip()
    except (OSError, subprocess.SubprocessError, IndexError, UnicodeDecodeError):
        # The model is context for the reader; the generic name stands in.
        return platform.processor()
    return platform.processor()


@dataclass(frozen=True)
class Baseline:
    """A saved base side: the command, its runs, and the commit they ran at."""

    name: str
    command: str
    warmup: int
    measured_at: str
    side: Side
    #: The machine the runs were taken on (:func:`machine_scope`).
    environment: dict[str, str] = field(default_factory=dict)
    #: The empty-shell start-up cost measured in the same session.
    spawn_s: float | None = None
    #: The behaviour check that passed on this side before it was timed.
    check: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "version": BASELINE_VERSION,
            "name": self.name,
            "command": self.command,
            "warmup": self.warmup,
            "measured_at": self.measured_at,
            "environment": dict(self.environment),
            "spawn_s": self.spawn_s,
            "check": self.check,
            **asdict(self.side),
        }


def baseline_path(repowise_dir: Path, name: str) -> Path:
    """Where baseline *name* lives. The name is a file name, never a path."""
    if not _NAME_RE.fullmatch(name):
        raise BaselineError(
            f"baseline name {name!r} must be 1-64 letters, digits, '.', '_' or '-', "
            "starting with a letter or digit"
        )
    return repowise_dir / BASELINE_DIR / f"{name}.json"


def baseline_name(label: str | None) -> str:
    """A valid baseline name for a change to *label* (a function's name): ``before-<label>``."""
    slug = _NAME_UNSAFE.sub("-", label or "").strip("-.")
    return f"before-{slug}"[:64].rstrip("-.") if slug else "before"


def verify_measure(target: Mapping[str, Any], label: str | None) -> dict[str, Any]:
    """A fix plan's ``verify.measure``: how to time *target* (a
    :func:`~repowise.core.evidence.runtime_setup.timed_target`) before and after
    a change to *label*.

    ``tolerance`` is the before-and-after floor: the verdict calls a change
    only beyond it, or beyond twice the noise the runs show when that is wider.
    """
    name = baseline_name(label)
    command = target["command"]
    return {
        "command": command,
        "before": f"repowise perf measure --save {name} -- {command}",
        "after": f"repowise perf measure --against {name} -- {command}",
        "metric": METRIC,
        "baseline": name,
        "tolerance": BEFORE_AFTER_FLOOR,
        "workload": target["workload"],
        "workload_class": target["class"],
        **({"cwd": target["cwd"]} if target.get("cwd") else {}),
    }


def save_baseline(repowise_dir: Path, baseline: Baseline) -> Path:
    path = baseline_path(repowise_dir, baseline.name)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(baseline.to_json(), indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _optional_floats(value: Any, length: int) -> list[float] | None:
    """A stored per-run list, or ``None`` when absent or not one value per run."""
    if not value:
        return None
    floats = [float(v) for v in value]
    return floats if len(floats) == length else None


def _probe_samples(value: Any, length: int) -> list[float] | None:
    """Stored probe times; ``None`` (no drift band) unless each is a positive
    time. Probes are context for the band: a damaged list never refuses the
    baseline's run times."""
    if not isinstance(value, list) or len(value) != length:
        return None
    if not all(isinstance(v, int | float) and not isinstance(v, bool) for v in value):
        return None
    probes = [float(v) for v in value]
    return probes if all(math.isfinite(v) and v > 0 for v in probes) else None


def load_baseline(repowise_dir: Path, name: str) -> Baseline:
    path = baseline_path(repowise_dir, name)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise BaselineError(
            f"no baseline named {name!r}; save one first with "
            f"`repowise perf measure --save {name} -- <command>`"
        ) from None
    except (OSError, ValueError) as exc:
        raise BaselineError(f"baseline {name!r} could not be read: {exc}") from None
    try:
        if raw.get("version") != BASELINE_VERSION:
            raise BaselineError(
                f"baseline {name!r} has format version {raw.get('version')!r}; save it again"
            )
        samples = [float(v) for v in raw["samples"]]
        if len(samples) < MIN_RUNS or not all(math.isfinite(v) and v > 0 for v in samples):
            raise BaselineError(f"baseline {name!r} holds no usable run times; save it again")
        spawn = raw.get("spawn_s")
        side = Side(
            samples,
            raw.get("commit"),
            raw.get("dirty"),
            raw.get("cwd"),
            _optional_floats(raw.get("cpu_samples"), len(samples)),
            _probe_samples(raw.get("probe_samples"), len(samples)),
        )
        return Baseline(
            name=name,
            command=str(raw["command"]),
            warmup=int(raw.get("warmup", 0)),
            measured_at=str(raw.get("measured_at", "")),
            side=side,
            environment={str(k): str(v) for k, v in (raw.get("environment") or {}).items()},
            spawn_s=float(spawn) if spawn is not None else None,
            check=str(raw["check"]) if raw.get("check") else None,
        )
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise BaselineError(f"baseline {name!r} is malformed ({exc}); save it again") from None


__all__ = [
    "BEFORE_AFTER_FLOOR",
    "DEFAULT_RUNS",
    "INTERLEAVED_FLOOR",
    "METRIC",
    "MIN_RUNS",
    "NOOP_COMMAND",
    "PARALLEL_CPU_SHARE",
    "PROBE_LOOPS",
    "ROUND_SIDES",
    "TOO_CHEAP_MULTIPLE",
    "WIDE_UNPAIRED_BAND",
    "Baseline",
    "BaselineError",
    "CommandFailedError",
    "Comparison",
    "Side",
    "aa_band",
    "baseline_name",
    "baseline_path",
    "collect",
    "collect_rounds",
    "compare",
    "compare_paired",
    "control_repeats",
    "load_baseline",
    "machine_mismatch",
    "machine_probe",
    "machine_scope",
    "placed_apart",
    "quartiles",
    "round_orders",
    "save_baseline",
    "spawn_cost",
    "split_noise",
    "threshold",
    "timings",
    "too_cheap",
    "unpaired_band",
    "verdict",
    "verify_measure",
]
