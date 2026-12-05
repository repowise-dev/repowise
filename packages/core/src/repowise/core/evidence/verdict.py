"""Whether to act on a measured row, and why not when not: one pure fold per run.

Every ranked row of a run in a class that leads gets one :class:`Verdict`:

- ``act``: a rule names the next step (:func:`.next_step.next_step`); the row's
  ``next_step`` says what and why.
- ``covered``: no step of its own, and a caller in the same run that drives at
  least :data:`COVERS` of its time has a step about that call, so the agent
  acts at the caller first and measures this row again. Only an import
  qualifies so far: a module body's import time whose importer's step is the
  import rule. The step names the imports the importer runs, not this one, so
  the reason never claims the fix removes it. A caller's step about another callee leaves the helper's time where
  it is, so it covers nothing. Ceiling: a rule whose step removes a call to a
  helper (cache its result per key) would cover that helper too; none names
  one yet.
  A function that holds the run's time through one path while ranking for
  none of it (:mod:`.covering`) covers the rows it drives at least
  ``covering.COVERS`` of, when they would read ``investigate`` or ``waits``
  (:func:`covered_by`): its own call decides more than they do.
- ``waits``: most of its time is blocked (a wait the converter saw: a lock,
  a queue, an event loop, a child process) or, in a run that serves requests,
  writes the response to the connection, so faster code of its own moves
  little. A caller whose time is mostly in a repo helper that waits inherits
  it, naming the helper (``symbol``), up the measured call chain: the callee's
  qualified name names that one helper, and the caller drives at least
  :data:`COVERS` of the helper's time, so the helper's wait is the caller's.
- ``expected``: the time is the work itself: the framework's request chain,
  decoding the run's input once, a matcher's own regular expression, a
  package metadata scan once per process.
- ``investigate``: no rule names what the time is (its own code, no family
  holding half of it, a callee no rule reads, a database write per call, cgo
  time a profile cannot split), so a person or agent reads the function. Never
  a claim that nothing can be done.

A unit-test or benchmark run gets no verdict: those rows never lead. Nor
does a row whose run recorded nothing inside it (stored before ``inside``
was): the run cannot say. A
recursive pair cannot cover each other: only a row with a step covers, and a
covered row has none, so each cycle keeps one entry that acts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from repowise.core.ingestion.symbol_identity import base_symbol_id

from .covering import Covering
from .format_v1 import is_import_row, template_row_line
from .next_step import (
    DOMINANT,
    IMPORT_TIME,
    NO_INSIDE,
    NO_LEXICON,
    OWN,
    SPREAD,
    UNNAMED,
    WRAPPER,
    NextStep,
    Silence,
)

ACT = "act"
COVERED = "covered"
WAITS = "waits"
EXPECTED = "expected"
INVESTIGATE = "investigate"

#: Share of a helper's time one caller must drive to cover it.
COVERS = 0.9
#: Workload classes whose runs answer requests, where a write is the response's.
SERVES = frozenset({"load_test", "production"})
#: Step rules whose fix removes the call into the helper the caller drives.
_REMOVES_CALL = frozenset({"import"})


@dataclass(frozen=True)
class Verdict:
    """Whether to act on one row: ``kind`` and, unless it acts, the plain ``reason``.

    ``symbol`` names the other row the verdict comes from: the caller that
    covers it, or the helper whose wait it inherits."""

    kind: str
    reason: str | None = None
    symbol: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            k: v
            for k, v in (("kind", self.kind), ("reason", self.reason), ("symbol", self.symbol))
            if v
        }


@dataclass(frozen=True)
class RunRow:
    """One ranked row as the fold reads it: what :func:`.next_step.explain` said
    and the callers its run measured (``drivers``: ``symbol`` and ``share``)."""

    symbol_id: str
    found: NextStep | Silence | None
    drivers: Sequence[Mapping[str, Any]] = ()


def run_verdicts(rows: Iterable[RunRow], workload_class: str | None = None) -> dict[str, Verdict]:
    """The verdict of each row of one run that takes one, by symbol id.

    *workload_class* is the run's: a response write only reads as one in a run
    that serves requests (:data:`SERVES`)."""
    rows = [r for r in rows if _speaks(r.found)]
    serves = workload_class in SERVES
    verdicts = {r.symbol_id: _own(r.found, serves) for r in rows}
    by_id = {r.symbol_id: r for r in rows}
    for row in rows:
        caller = _covering_caller(row, by_id, verdicts)
        if caller is not None:
            verdicts[row.symbol_id] = Verdict(
                COVERED,
                f"{_fn(caller.symbol_id)} drives {_pct(_drives(row, caller.symbol_id))} of it, "
                "and its own next step is about the imports it runs: act there first, then measure "
                "this again",
                caller.symbol_id,
            )
    # Up the chain one row at a time: each pass settles at least one caller or stops.
    while _inherit_waits(rows, verdicts):
        pass
    return verdicts


def covered_by(
    verdicts: Mapping[str, Verdict], coverings: Sequence[Covering]
) -> dict[str, Verdict]:
    """*verdicts* with each row a covering function drives (``Covering.covers``)
    read ``covered`` by it, when the row would read ``investigate`` or
    ``waits``: a row with a step keeps it, and a row the run's time already
    explains (``expected``) or another row covers stays as it was. The largest
    covering function names a row first."""
    out = dict(verdicts)
    for held in coverings:
        for symbol_id, share in held.covers.items():
            if symbol_id in out and out[symbol_id].kind in _HELD_KINDS:
                out[symbol_id] = Verdict(
                    COVERED,
                    f"{_fn(held.symbol_id)} drives {_pct(share)} of it and holds "
                    f"{_pct(held.inclusive)} of the run: act there first, then measure this again",
                    held.symbol_id,
                )
    return out


#: Verdicts a covering function's row replaces: the row says no step of its own.
_HELD_KINDS = frozenset({INVESTIGATE, WAITS})


def _inherit_waits(rows: Sequence[RunRow], verdicts: dict[str, Verdict]) -> bool:
    """One pass: each row whose helper waits takes that wait. Whether any did."""
    changed = False
    for row in rows:
        helper = _waiting_helper(row, rows, verdicts)
        if helper is None:
            continue
        share = row.found.share if isinstance(row.found, Silence) else None
        # The helper's own reason stays on its row (``via``): a chain never grows the text.
        verdicts[row.symbol_id] = Verdict(
            WAITS, f"{_pct(share)} of its time is in {_fn(helper)}, which waits", helper
        )
        changed = True
    return changed


def _speaks(found: NextStep | Silence | None) -> bool:
    """Whether a row takes a verdict: its run leads and recorded what is inside it
    (a run stored before ``inside`` was recorded says nothing either way)."""
    return found is not None and not (isinstance(found, Silence) and found.reason == NO_INSIDE)


def _own(found: NextStep | Silence, serves: bool) -> Verdict:
    """A row's verdict from its own step or silence, before its callers and helpers."""
    if isinstance(found, NextStep):
        return Verdict(ACT)
    pct, callee = _pct(found.share), _name(found.callee)
    if found.reason == "response_write" and not serves:
        # ``write`` and ``end`` also name a file or archive writer: outside a
        # server run nothing says the bytes go to a connection.
        return Verdict(INVESTIGATE, f"{pct} of its time is in {callee}, a write no rule reads here")
    words = _SILENCE_WORDS.get(found.reason)
    if words is None:
        return Verdict(INVESTIGATE, f"no rule names what its time is ({pct} {callee})")
    kind, text = words
    return Verdict(kind, text.format(pct=pct, callee=callee))


_SILENCE_WORDS: dict[str, tuple[str, str]] = {
    "wait": (WAITS, "{pct} of its time is blocked waiting ({callee})"),
    "response_write": (
        WAITS,
        "{pct} of its time is in {callee}, which finishes and sends the response",
    ),
    "template_include": (
        INVESTIGATE,
        "{pct} of its time is the template engine ({callee}) checking template files on disk "
        "at each render",
    ),
    "spine": (
        EXPECTED,
        "{pct} of its time is the framework's request chain ({callee}), not work of its own",
    ),
    "input_decode": (
        EXPECTED,
        "{pct} of its time decodes the run's input ({callee}), which the run must read",
    ),
    "regex_work": (
        EXPECTED,
        "matching its input is its job, so the regular expression ({callee}) is the work",
    ),
    "package_metadata": (
        EXPECTED,
        "{pct} of its time scans installed package metadata ({callee}) to find plugins",
    ),
    "db_write": (
        INVESTIGATE,
        "{pct} of its time is a database write ({callee}), and no rule names a batch for it",
    ),
    "db_grouped": (
        INVESTIGATE,
        "{pct} of its time is one grouped read ({callee}) that already loads every item's rows",
    ),
    "unknown_native": (
        INVESTIGATE,
        "{pct} of its time is inside runtime.cgocall ({callee}), which this profile cannot "
        "split into work and waiting",
    ),
    OWN: (INVESTIGATE, "{pct} of its time is its own code, and no callee names the cost"),
    SPREAD: (INVESTIGATE, "no one kind of call holds half its time (largest: {pct} {callee})"),
    UNNAMED: (INVESTIGATE, "{pct} of its time is in {callee}, which no rule reads yet"),
    WRAPPER: (INVESTIGATE, "a thin wrapper around {callee}: its time is its callers' to cut"),
    IMPORT_TIME: (
        INVESTIGATE,
        "import time ({pct} {callee}): no rule proves an import here can move off this path",
    ),
    NO_LEXICON: (INVESTIGATE, "no rule reads this language's callees yet"),
}


def _covering_caller(
    row: RunRow, by_id: Mapping[str, RunRow], verdicts: Mapping[str, Verdict]
) -> RunRow | None:
    """The caller that covers *row* (module docstring), else ``None``."""
    if not is_import_row(row.symbol_id) or verdicts[row.symbol_id].kind == ACT:
        return None
    for driver in row.drivers:
        caller = by_id.get(str(driver.get("symbol") or ""))
        if (
            caller is not None
            and caller.symbol_id != row.symbol_id
            and float(driver.get("share") or 0.0) >= COVERS
            and _removes_call(caller.found)
        ):
            return caller
    return None


def _removes_call(found: NextStep | Silence | None) -> bool:
    return isinstance(found, NextStep) and found.rule in _REMOVES_CALL


def _waiting_helper(
    row: RunRow, rows: Sequence[RunRow], verdicts: Mapping[str, Verdict]
) -> str | None:
    """The repo helper whose wait *row* inherits: its dominant callee is that
    helper (:data:`.next_step.DOMINANT` of its time), the helper's run measured
    *row* among its drivers, and the helper waits. ``None`` otherwise."""
    found = row.found
    if verdicts[row.symbol_id].kind != INVESTIGATE or not _in_repo_helper(found):
        return None
    named = [h for h in rows if h.symbol_id != row.symbol_id and _names(found.callee, h.symbol_id)]
    if len(named) != 1:
        return None  # none, or two helpers the callee name cannot tell apart
    (helper,) = named
    drives = _drives(helper, row.symbol_id) or 0.0
    # The helper's time must be this caller's, or its wait may be another caller's.
    if verdicts[helper.symbol_id].kind == WAITS and drives >= COVERS:
        return helper.symbol_id
    return None


def _names(callee: str, symbol: str) -> bool:
    """Whether the frame name *callee* is the function *symbol*, by its qualified
    name: ``app.Writer.flush_all`` names ``src/app.py::Writer::flush_all``."""
    qual = base_symbol_id(symbol).split("::", 1)[-1].replace("::", ".")
    return callee == qual or callee.endswith("." + qual)


def _in_repo_helper(found: NextStep | Silence | None) -> bool:
    """Whether :data:`.next_step.DOMINANT` of a row's time is one repo callee no rule reads."""
    return (
        isinstance(found, Silence)
        and found.reason == UNNAMED
        and found.kind == "repo"
        and (found.share or 0.0) >= DOMINANT
    )


def _drives(row: RunRow, caller: str) -> float | None:
    return next((d.get("share") for d in row.drivers if d.get("symbol") == caller), None)


def _name(callee: str) -> str:
    """A frame name without its Go module path: ``gorm.io/gorm.(*DB).Save`` -> ``gorm.(*DB).Save``."""
    return callee.split(" (inline)")[0].rsplit("/", 1)[-1]


def _fn(symbol: str) -> str:
    """A symbol id as people write it: ``state.py::read_index_synced_at``; a module
    body's row reads as its file's import."""
    if is_import_row(symbol):
        return f"the import of {symbol.split('::', 1)[0].rsplit('/', 1)[-1]}"
    if (line := template_row_line(symbol)) is not None:
        return f"{symbol.split('::', 1)[0].rsplit('/', 1)[-1]}:{line}"
    return symbol.rsplit("/", 1)[-1].split("::", 1)[-1].replace("::", ".")


def _pct(share: float | None) -> str:
    return "?" if share is None else f"{round(share * 100)}%"


__all__ = [
    "ACT",
    "COVERED",
    "COVERS",
    "EXPECTED",
    "INVESTIGATE",
    "SERVES",
    "WAITS",
    "RunRow",
    "Verdict",
    "covered_by",
    "run_verdicts",
]
