"""Time budget: no dialect costs what an ungated scan of every file costs.

Every dialect runs over every file of its extensions, so one that skips its
gate, or gates on a token every file holds while scanning with an
identifier-led regex, makes extraction grow with each dialect added. Measured
on an 8,141-file corpus, the five heaviest dialects before their gates cost
650 to 1,200 microseconds per file; gated, every dialect costs well under the
budget below.

Wall time is machine-dependent, so the budget is relative: each dialect is
timed against one identifier-led regex pass over the same text in the same
process (the shape of an ungated dialect), and may cost at most 60% of it.
The text is this repository's own source, given each dialect's extension, so
a Java or Go dialect is timed on code-shaped text too.

Line tracing is off while timing. Coverage's C tracer slows Python lines and
leaves a compiled regex alone, so it charges the dialect and not the
reference: the costliest gated dialect (``sql-strings``, which reads every
string literal) measures 0.50 to 0.54 of the reference traced and 0.32 to 0.37
untraced, on two Linux cores, idle or with one busy process beside it. Every
other gated dialect stays under 0.25 there.

With their gates removed the dialects spread from almost nothing to above 4. The
budget catches the heavy ones (the lightest it catches measure 0.6 to 0.8), so
raising it lets dropped gates through. A dialect that is cheap without its
gate passes either way.

A shared runner can still stall one side for a whole measurement, so each
side is warmed up first, garbage collection is held off while timing, and a
dialect fails only when it is over budget in every one of a few independent
measurements.
"""

from __future__ import annotations

import gc
import re
import sys
import time
from pathlib import Path

import pytest

from repowise.core.workspace.extractors import data, grpc, http, socket, topic
from repowise.core.workspace.extractors.base import ScanContext
from repowise.core.workspace.extractors.dialect import run_dialect

_ROOT = Path(__file__).resolve().parents[3] / "packages"
_SAMPLES = (("core/src/repowise/core", "*.py", ".py"), ("ui/src", "*.tsx", ".tsx"))
_PER_SAMPLE = 40
_ROUNDS = 5
#: Independent measurements; a dialect fails only when every one is over budget.
_ATTEMPTS = 3
#: A dialect may cost at most this share of the reference scan.
_BUDGET = 0.6

# An ungated dialect's shape: tried at every identifier of every file.
_REFERENCE_RE = re.compile(r"(\w+)\s*\.\s*(\w+)\s*\(")

#: Contract file formats are read whole by a parser: every such file is one.
_FORMATS = frozenset({".proto", ".sql", ".prisma"})

SOURCE_DIALECTS = tuple(
    d
    for d in (
        *http.PROVIDER_DIALECTS,
        *http.CONSUMER_DIALECTS,
        *topic.DIALECTS,
        *socket.DIALECTS,
        *grpc.DIALECTS,
        *data.PROVIDER_DIALECTS,
        *data.CONSUMER_DIALECTS,
    )
    if not d.extensions <= _FORMATS
)


def _texts() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for folder, pattern, kind in _SAMPLES:
        paths = sorted((_ROOT / folder).rglob(pattern))[:_PER_SAMPLE]
        out[kind] = [p.read_text(encoding="utf-8", errors="replace") for p in paths]
    return out


def _timed(run) -> float:
    start = time.perf_counter()
    run()
    return time.perf_counter() - start


def _best_rounds(run, reference) -> tuple[float, float]:
    """The best round of *run* and of *reference*, warmed up and interleaved.

    Interleaved, so a stall on a busy worker hits both sides of one round.
    Collection is held off so a pause lands on neither side, and so is a trace
    function, which slows only Python lines. The warm-up stays traced, so
    coverage still sees every line a dialect runs.
    """
    run()
    reference()
    spent = ref = float("inf")
    enabled = gc.isenabled()
    tracer = sys.gettrace()
    gc.disable()
    sys.settrace(None)
    try:
        for _ in range(_ROUNDS):
            ref = min(ref, _timed(reference))
            spent = min(spent, _timed(run))
    finally:
        sys.settrace(tracer)
        if enabled:
            gc.enable()
    return spent, ref


@pytest.fixture(scope="module")
def texts() -> dict[str, list[str]]:
    found = _texts()
    if not all(found.values()):
        pytest.skip("the repository's own sources are not in this checkout")
    return found


def _kinds(dialect) -> list[tuple[str, str]]:
    """``(text kind, suffix)`` pairs to time *dialect* on: Python text for a
    Python extension, C-shaped text for every other one it reads."""
    exts = sorted(dialect.extensions)
    py = [e for e in exts if e in (".py", ".pyi")]
    other = [e for e in exts if e not in (".py", ".pyi")]
    return [(".py", e) for e in py[:1]] + [(".tsx", e) for e in other[:1]]


@pytest.mark.parametrize("dialect", SOURCE_DIALECTS, ids=lambda d: f"{type(d).__name__}:{d.name}")
def test_a_dialect_costs_less_than_an_ungated_scan(dialect, texts) -> None:
    for kind, suffix in _kinds(dialect):
        files = texts[kind]

        def reference(files=files) -> None:
            for text in files:
                for _ in _REFERENCE_RE.finditer(text):
                    pass

        def run(files=files, suffix=suffix) -> None:
            # A fresh context per round: the per-file gate memo must not carry over.
            for i, text in enumerate(files):
                run_dialect(dialect, ScanContext("svc", f"src/f{i}{suffix}", suffix, text))

        for _ in range(_ATTEMPTS):
            spent, ref = _best_rounds(run, reference)
            if spent <= _BUDGET * ref:
                break
        assert spent <= _BUDGET * ref, (
            f"{dialect.name} took {spent * 1e3:.1f} ms on {suffix} where an ungated scan of the "
            f"same {len(files)} files took {ref * 1e3:.1f} ms: check its `requires` gate"
        )
