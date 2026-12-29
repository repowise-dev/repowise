"""One measured function as one row: what it costs, why, what to do, who and what
to check it with, and the one command that verifies a fix.

Pure, over facts a host already read, so the engine, the REST routes, the CLI
and the MCP tools serve the same row:

- :func:`action_row` folds a ranked row's measurement, its next step
  (:mod:`.next_step`, which reads the run's ``inside`` and ``drivers``), its
  production callers weighted by what the run measured
  (:func:`.payloads.weighted_callers`), its tests (:mod:`.function_tests`), its
  owner and last change (:func:`.payloads.owner_history_payload`), the
  benchmark that measures it and what got slower (:mod:`.compare`) into an
  :class:`ActionRow`;
- :meth:`ActionRow.as_dict` is the JSON form, with ``sources`` naming where
  each field it holds came from;
- :func:`row_text` is the compact text form, one fact per line, the step first;
- :func:`row_compact` is the MCP form: the action fields, no bookkeeping.

**One verify command** (:func:`row_verify`). A benchmark that measures the
function beats a rerun of the row's workload: it isolates the function, is
repeatable and prints numbers per operation, where a workload rerun measures
everything else that ran too. Without one, the workload's own rerun
(:func:`.next_step.verify_command`): ``perf measure`` for an entry point, the
load again for a load test, the next window for production. A unit-test run
has neither, so its rows have no verify command, except in a reply a
question naming its tests leads (:func:`run_verify`).

Silence holds as everywhere (PLAN section 2): no ``next_step`` without a
dominant callee, no owner or last change without the function's own blame row
(never the file's), no ``slower`` unless a comparison names the function.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from repowise.core.ingestion.resolution_basis import GUESS_PHRASE
from repowise.core.ingestion.symbol_identity import (
    constructed_class,
    constructs_label,
    file_of_symbol,
)

from .format_v1 import IMPORT_TIME, is_import_row, template_row_line
from .function_tests import PER_TEST_MAP, RowTests
from .next_step import DOMINANT, NextStep, Silence, explain, verify_command
from .next_step import workload_command as rerun_command
from .payloads import file_language, json_list, weighted_callers
from .verdict import ACT, Verdict

#: ``verify`` reruns the benchmarks that measure the function.
VERIFY_BENCHMARK = "benchmark"
#: ``verify`` reruns the row's workload.
VERIFY_WORKLOAD = "workload"

#: Production callers a row lists at most.
ROW_CALLERS = 3

#: A row whose tests are unknown: never mapped.
_UNMAPPED = RowTests(None, None)


def row_verify(
    benchmark: str | None,
    workload_name: str | None,
    workload_class: str | None,
    tests: Sequence[str] | None = None,
    workload_command: str | None = None,
) -> tuple[str | None, str | None]:
    """The row's one verify command and its basis (:data:`VERIFY_BENCHMARK` or
    :data:`VERIFY_WORKLOAD`); ``(None, None)`` when neither has one.

    *benchmark* is the command that reruns the benchmarks measuring the
    function (:func:`.function_tests.benchmark_command`). It wins: it times the
    function alone, where a workload rerun times everything else that ran.
    *tests* are the row's tests (:func:`.function_tests.row_tests`): a
    workload rerun runs them as its behaviour check (:func:`row_check`).
    *workload_command* is the run's stored command line, which an entry
    point's rerun runs (:func:`.next_step.workload_command`).
    """
    if benchmark:
        return benchmark, VERIFY_BENCHMARK
    command = verify_command(workload_name, workload_class, row_check(tests), workload_command)
    return (command, VERIFY_WORKLOAD) if command else (None, None)


def row_check(tests: Sequence[str] | None) -> str | None:
    """The one command that runs *tests*, for ``perf measure --check``.

    ``None`` without tests, when one of them is not a Python test (the check
    would leave it out), when a test id holds a space (the shell would split
    it in two), or when the command holds anything but letters, digits,
    spaces and ``_ . / : - [ ] = + ,``: a quote, ``$``, ``&``, ``%`` and the
    like change the command in the quoted flag or in the shell that runs it. The verify text then stays as it was, never a check that runs
    something else. Ceiling: only pytest tests get a check; other runners need
    the stored run table :func:`commands_for_tests` takes.
    """
    if not tests:
        return None
    from repowise.core.analysis.health.refactoring.commands import commands_for_tests
    from repowise.core.test_runners import PYTHON_SUFFIXES
    from repowise.core.test_runners.packages import file_of_test

    if not all(
        file_of_test(t).endswith(PYTHON_SUFFIXES) and not any(c.isspace() for c in t) for t in tests
    ):
        return None
    commands = commands_for_tests(list(tests))
    if len(commands) != 1 or not _PLAIN_COMMAND.fullmatch(commands[0]):
        return None
    return commands[0]


#: A check command every shell reads as typed, inside a double-quoted flag and when run.
_PLAIN_COMMAND = re.compile(r"[\w ./:\-\[\]=+,]+")


def row_step(
    symbol_id: str,
    inside: Sequence[Mapping[str, Any]] | None,
    drivers: Sequence[Mapping[str, Any]] | None,
    workload_name: str | None,
    workload_class: str | None,
    findings: Iterable[Mapping[str, Any]] = (),
    workload_command: str | None = None,
    run_id: str | None = None,
) -> NextStep | None:
    """The next step for one measured function from its run's ``inside`` and
    ``drivers`` (:func:`.next_step.next_step`), in its file's language."""
    found = row_explain(
        symbol_id,
        inside,
        drivers,
        workload_name,
        workload_class,
        findings,
        workload_command,
        run_id,
    )
    return found if isinstance(found, NextStep) else None


def row_explain(
    symbol_id: str,
    inside: Sequence[Mapping[str, Any]] | None,
    drivers: Sequence[Mapping[str, Any]] | None,
    workload_name: str | None,
    workload_class: str | None,
    findings: Iterable[Mapping[str, Any]] = (),
    workload_command: str | None = None,
    run_id: str | None = None,
) -> NextStep | Silence | None:
    """:func:`row_step`, or why it is silent (:func:`.next_step.explain`), which
    a run's verdicts read (:func:`.verdict.run_verdicts`). *workload_command*
    is the run's stored command line, for the step's verify; *run_id* the
    run's id, which a fact of that run only (``DRIVEN_ABOVE``) needs."""
    row = {
        "symbol_id": symbol_id,
        "run_id": run_id,
        "inside": inside,
        "drivers": drivers,
        "workload_name": workload_name,
        "workload_class": workload_class,
        "workload_command": workload_command,
    }
    return explain(row, file_language(file_of_symbol(symbol_id)), findings)


def row_slower(
    symbol_id: str, comparisons: Iterable[Any], workload: str | None = None
) -> dict[str, Any] | None:
    """What got slower about *symbol_id*, from the first ``slower`` comparison
    (:class:`.compare.Comparison`) of *workload* (the row's own run's) that
    names it: its own measure that got worse (a profile's self seconds) and
    the commits in the range that changed it. ``None`` when no comparison of
    that workload names it, so a row never reads slower for another workload."""
    for c in comparisons:
        if getattr(c, "verdict", None) != "slower" or (
            workload is not None and c.workload != workload
        ):
            continue
        own = next((s for s in c.slower if s.symbol_id == symbol_id), None)
        commits = [
            {"sha": commit.sha, "pr": commit.pr}
            for commit in (c.cause.commits if c.cause is not None else ())
            if symbol_id in commit.functions
        ]
        if own is None and not commits:
            continue
        out: dict[str, Any] = {"workload": c.workload, "base_commit": c.base_commit}
        if own is not None:
            out.update(metric=own.metric, before=own.before, after=own.after, ratio=own.ratio)
            if own.unit:
                out["unit"] = own.unit
        out["changed_in"] = commits
        return out
    return None


@dataclass(frozen=True)
class ActionRow:
    """One ranked production function of one run, everything a fix needs."""

    symbol_id: str
    run_id: str
    #: 1-based place among the run's production functions by self time.
    rank: int
    #: Self time (waits excluded) as a share of the run, with its interval.
    share: float | None
    share_low: float | None
    share_high: float | None
    #: Inclusive share, context only.
    inclusive: float | None
    samples: int | None
    freshness: str | None
    #: ``[start, end]``; ``None`` when the symbol is no longer indexed.
    lines: list[int] | None = None
    #: Production callers by the call graph; ``None`` when it does not know the function.
    callers_total: int | None = None
    #: How many of them only a guess joins to the function and the run did not
    #: measure either. They come last in ``callers``.
    guessed_callers: int = 0
    #: At most :data:`ROW_CALLERS`, the ones the run measured first.
    callers: list[str] = field(default_factory=list)
    caller_shares: dict[str, float] = field(default_factory=dict)
    #: For a listed caller on one path with this function (it drives 90% or
    #: more of it, and 90% or more of its own time is here), the callers
    #: driving it in turn, as shares of this function's time
    #: (``evidence.covering.pass_through_drivers``).
    driven_through: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: The listed callers that reach a Python ``__init__`` by constructing its
    #: class (``Foo(...)`` binds to the class node), not by calling it.
    constructed_by: list[str] = field(default_factory=list)
    owner: dict[str, Any] | None = None
    last_change: dict[str, Any] | None = None
    tests: list[str] | None = None
    tests_basis: str | None = None
    #: What the time is and what to do (:class:`.next_step.NextStep`), its
    #: ``verify`` left to the row's own.
    step: NextStep | None = None
    verify: str | None = None
    verify_basis: str | None = None
    on_static_findings: list[str] = field(default_factory=list)
    slower: dict[str, Any] | None = None
    #: ``import time`` for a module body's row (the time to import the file),
    #: ``None`` for a function's: its name says what it is.
    label: str | None = None
    #: A production statement row's numbers (:func:`statement_facts`): what
    #: the statements the function issues did in the run's window. ``share``
    #: is then of the window's statement time. ``None`` on a profile row.
    statements: dict[str, Any] | None = None
    #: A production route row's numbers (:func:`route_facts`): what the
    #: requests its routes served did in the run's window. ``share`` is then
    #: of the window's request time. ``None`` on any other row.
    routes: dict[str, Any] | None = None
    #: Whether to act on it and why not when not (:mod:`.verdict`), for a row
    #: of a run that leads; ``None`` on every other row.
    verdict: Verdict | None = None
    #: A production statement row whose statements an ORM relationship's own
    #: load sent (:func:`relationship_facts`): ``symbol_id`` is then the
    #: relationship's key, not a function. ``None`` on every other row.
    relationship: dict[str, Any] | None = None
    #: Most of its time ran in a closure it defines, outside its own run
    #: (:func:`row_closure`): ``share`` and the closure's ``line`` and ``name``
    #: when known. ``None`` on every other row.
    closure: dict[str, Any] | None = None
    #: A profile row's database time (:func:`.measured_fold.database_time`):
    #: what the statements the join put on this function did in the newest
    #: production statement window that names it. Beside ``share``, never in
    #: it: a CPU profile does not see the wait. ``None`` on every other row.
    database: dict[str, Any] | None = None
    #: Own waits as a share of the run, only for a function ranked by its waits.
    wait_share: float | None = None

    def as_dict(self) -> dict[str, Any]:
        """The JSON form (``MeasuredRow``). ``on_static_findings`` and
        ``slower`` only when the row has them; ``sources`` names where each
        field that holds a value came from."""
        step = self.step.as_dict() if self.step is not None else None
        if step is not None:
            step.pop("verify", None)
        out: dict[str, Any] = {
            "symbol_id": self.symbol_id,
            "file_path": file_of_symbol(self.symbol_id),
            "lines": self.lines,
            "run_id": self.run_id,
            "rank": self.rank,
            "share": self.share,
            "share_low": self.share_low,
            "share_high": self.share_high,
            "inclusive": self.inclusive,
            "samples": self.samples,
            "freshness": self.freshness,
            "callers_total": self.callers_total,
            "callers": self.callers,
            "caller_shares": self.caller_shares,
            "owner": self.owner,
            "last_change": self.last_change,
            "tests": self.tests,
            "tests_basis": self.tests_basis,
            "next_step": step,
            "verify": self.verify,
            "verify_basis": self.verify_basis,
        }
        if self.on_static_findings:
            out["on_static_findings"] = self.on_static_findings
        if self.slower is not None:
            out["slower"] = self.slower
        if self.label is not None:
            out["label"] = self.label
        if self.statements is not None:
            out["statements"] = self.statements
        if self.routes is not None:
            out["routes"] = self.routes
        if self.verdict is not None:
            out["verdict"] = self.verdict.as_dict()
        if self.relationship is not None:
            out["relationship"] = self.relationship
        if self.driven_through:
            out["driven_through"] = self.driven_through
        if self.guessed_callers:
            out["guessed_callers"] = self.guessed_callers
        if self.constructed_by:
            out["constructed_by"] = self.constructed_by
        if self.closure is not None:
            out["closure"] = self.closure
        if self.database is not None:
            out["database"] = self.database
        if self.wait_share is not None:
            out["wait_share"] = self.wait_share
        out["sources"] = self._sources()
        return out

    def _sources(self) -> dict[str, str]:
        held = {
            "share": (self._share_source(), self.share is not None),
            "wait_share": ("workload_hotness", self.wait_share is not None),
            "lines": ("symbols", self.lines is not None),
            "callers": ("call_graph", self.callers_total is not None),
            "caller_shares": ("run_drivers", bool(self.caller_shares)),
            "driven_through": ("run_drivers", bool(self.driven_through)),
            "constructed_by": ("call_graph", bool(self.constructed_by)),
            "owner": ("function_blame", self.owner is not None),
            "last_change": ("function_blame", self.last_change is not None),
            "tests": (self.tests_basis or "", self.tests is not None),
            "next_step": (
                "static_finding" if self.step and self.step.static else "run_inside",
                self.step is not None,
            ),
            "verify": (self.verify_basis or "", self.verify is not None),
            "on_static_findings": ("performance_findings", bool(self.on_static_findings)),
            "slower": ("compare", self.slower is not None),
            "verdict": ("run_inside", self.verdict is not None),
            "relationship": ("statement_sites", self.relationship is not None),
            "closure": ("run_inside", self.closure is not None),
            "database": ("statement_stats", self.database is not None),
        }
        return {key: source for key, (source, present) in held.items() if present}

    def _share_source(self) -> str:
        if self.statements is not None:
            return "statement_stats"
        return "route_latency" if self.routes is not None else "workload_hotness"


def action_row(
    measured: Any,
    *,
    lines: Sequence[int] | None = None,
    workload_name: str | None = None,
    workload_class: str | None = None,
    workload_command: str | None = None,
    next_step: NextStep | None = None,
    callers: Sequence[str] = (),
    callers_total: int | None = None,
    drivers_json: str | None = None,
    tests: RowTests = _UNMAPPED,
    history: Mapping[str, Any] | None = None,
    benchmark: str | None = None,
    compare: Iterable[Any] = (),
    static_causes: Collection[str] = (),
    statements: Mapping[str, Any] | None = None,
    routes: Mapping[str, Any] | None = None,
    verdict: Verdict | None = None,
    relationship: Mapping[str, Any] | None = None,
    driven_through: Mapping[str, Mapping[str, Any]] | None = None,
    constructors: Collection[str] = (),
    guessed: Collection[str] = (),
    inside_json: str | None = None,
    database: Mapping[str, Any] | None = None,
) -> ActionRow:
    """The row for one ranked function.

    *measured* is its ``workload_hotness`` row (``symbol_id``, ``run_id``,
    ``rank``, ``self_share`` and its interval, ``wait_share``, ``total_share``, ``samples``,
    ``freshness``); *workload_name*, *workload_class* and *workload_command*
    (the command line stored with it, or None) are its run's.
    *next_step* is :func:`row_step` over the run's ``inside`` and ``drivers``.
    *callers* are the function's production callers by the call graph, best
    first, and *drivers_json* the callers its run measured
    (:func:`.payloads.weighted_callers` orders them). *tests* is
    :func:`.function_tests.row_tests`; *history* is
    :func:`.payloads.owner_history_payload` from the function's own blame row
    (``None`` without one: no owner, never the file's). *benchmark* is the
    command rerunning the benchmarks that measure it; :func:`row_verify` picks
    the one verify command. *compare* are the workloads'
    :class:`.compare.Comparison`; only the row's own workload's can mark it
    slower (:func:`row_slower`). *static_causes* the
    open static performance causes on it. *statements* makes it a production
    statement row (:func:`statement_facts`); *measured* is then the
    function's ``evidence.measured_fold.StatementCost``. *routes* makes it
    a production route row (:func:`route_facts`); *measured* is then the
    handler's ``evidence.measured_fold.RouteCost``. *verdict* is the row's
    from :func:`.verdict.run_verdicts` over its run. *relationship*
    (:func:`relationship_facts`) makes a statement row a relationship's.
    *driven_through* is :func:`.covering.pass_through_drivers` over its run,
    kept for the listed callers only. *constructors* are the *callers* that
    reach a Python ``__init__`` only by constructing its class, *guessed* those
    only a guess joins to it (``ingestion.resolution_basis.is_guess``). *database*
    (:func:`.measured_fold.database_time`) is a profile row's database time.
    *inside_json* is what its run measured inside it, read for :func:`row_closure`.
    """
    symbol_id = measured.symbol_id
    if not callers and template_row_line(symbol_id) is not None:
        # A template is rendered by name, so no call graph edge reaches it: the
        # code the run measured rendering it is its only caller.
        callers = [
            d["symbol"]
            for d in json_list(drivers_json) or ()
            if isinstance(d, Mapping) and isinstance(d.get("symbol"), str)
        ]
    listed, shares = weighted_callers(callers, drivers_json, ROW_CALLERS)
    # A caller the run measured is no guess, whatever joined it.
    ran = weighted_callers(callers, drivers_json, len(callers))[1] if guessed else {}
    verify, basis = row_verify(
        benchmark, workload_name, workload_class, tests.tests, workload_command
    )
    history = history or {}
    closure = row_closure(json_list(inside_json))
    return ActionRow(
        symbol_id=symbol_id,
        run_id=measured.run_id,
        rank=measured.rank,
        share=measured.self_share,
        # get_context passes SymbolHotness, whose wait_share is the whole run's split.
        wait_share=None if hasattr(measured, "repo_self_share") else getattr(measured, "wait_share", None),
        share_low=measured.share_low,
        share_high=measured.share_high,
        inclusive=measured.total_share,
        samples=measured.samples,
        freshness=measured.freshness,
        lines=list(lines) if lines is not None else None,
        callers_total=callers_total,
        guessed_callers=sum(c in guessed and c not in ran for c in callers),
        callers=listed,
        caller_shares=shares,
        driven_through=_listed_through(driven_through, shares),
        constructed_by=[c for c in listed if c in constructors],
        owner=history.get("owner"),
        last_change=history.get("last_change"),
        tests=tests.tests,
        tests_basis=tests.basis,
        step=next_step,
        verify=verify,
        verify_basis=basis,
        on_static_findings=sorted(static_causes),
        slower=row_slower(symbol_id, compare, workload_name),
        label=_row_label(symbol_id, closure),
        statements=dict(statements) if statements is not None else None,
        routes=dict(routes) if routes is not None else None,
        verdict=verdict,
        relationship=dict(relationship) if relationship is not None else None,
        closure=closure,
        database=dict(database) if database is not None else None,
    )


def row_closure(inside: Sequence[Any] | None) -> dict[str, Any] | None:
    """The closures most of a row's time ran in, from its run's ``inside``: the
    items' ``closure`` shares summed (time that reached each callee from a closure
    the function defines, running while the function itself is not), when they hold
    more than :data:`.next_step.DOMINANT` of it. The closure's ``line`` and
    ``name`` when every item names the same one, ``several`` when the items
    name more than one. None otherwise: the function's own run holds most of
    its time.

    Ceiling: shares of the function's time with callees, from the three
    heaviest callees only, so closures spread over more read as less.
    """
    held = [
        item["closure"]
        for item in inside or ()
        if isinstance(item, Mapping) and isinstance(item.get("closure"), Mapping)
    ]
    share = sum(float(c.get("share") or 0.0) for c in held)
    if not held or share <= DOMINANT:
        return None
    out: dict[str, Any] = {"share": round(min(share, 1.0), 4)}
    named = {(c.get("line"), c.get("name")) for c in held}
    if any(c.get("several") for c in held) or len(named) > 1:
        out["several"] = True
    else:
        ((line, name),) = named
        out.update({k: v for k, v in (("line", line), ("name", name)) if v is not None})
    return out


def _row_label(symbol_id: str, closure: Mapping[str, Any] | None = None) -> str | None:
    """How a row reads after its file when its function's name would mislead:
    ``import time`` for a module body, ``template line 27`` for a template's
    line, ``setState, a closure defined in createStore (line 66)`` for a row
    whose time ran in a closure the function defines (:func:`row_closure`),
    ``closures defined in createStore`` for one whose time ran in several."""
    if is_import_row(symbol_id):
        return IMPORT_TIME
    line = template_row_line(symbol_id)
    if line is not None:
        return f"template line {line}"
    if closure is None:
        return None
    path = file_of_symbol(symbol_id)
    function = symbol_id[len(path) + 2 :] if symbol_id.startswith(path + "::") else symbol_id
    function = function.replace("::", ".")
    if closure.get("several"):
        return f"closures defined in {function}"
    name = f"{closure['name']}, " if closure.get("name") else ""
    at = f" (line {closure['line']})" if closure.get("line") else ""
    return f"{name}a closure defined in {function}{at}"


def _closure_words(row: Mapping[str, Any]) -> str | None:
    """``closure: 99% of its time runs in the closure after ...``; None on a row
    whose own function holds most of its time."""
    closure = row.get("closure")
    if not closure:
        return None
    return (
        f"closure: {_pct(closure.get('share'))} of its time runs in "
        f"{'closures' if closure.get('several') else 'the closure'} while the function "
        "that defines it is not running (after it returned, or on another thread or task)"
    )


def _listed_through(
    driven_through: Mapping[str, Mapping[str, Any]] | None, shares: Mapping[str, float]
) -> dict[str, dict[str, Any]]:
    """*driven_through* kept for the callers the run measured among those listed."""
    return {w: dict(by) for w, by in (driven_through or {}).items() if w in shares and by}


def statement_facts(cost: Any) -> dict[str, Any]:
    """A production statement row's numbers from its
    ``evidence.measured_fold.StatementCost``: ``calls``, ``total_ms``, the
    ``mean_ms`` per call across its statements, and how many distinct
    ``statements`` the function issues."""
    calls = int(cost.calls)
    return {
        "calls": calls,
        "total_ms": cost.total_ms,
        "mean_ms": cost.total_ms / calls if calls else None,
        "statements": cost.statements,
    }


def relationship_facts(
    key: str, site: Any | None, shares: Mapping[str, float] | None = None
) -> dict[str, Any]:
    """What a relationship row says about the relationship whose own load sent
    its statements, from *key* (``<file>::<Owner>::<attr>``) and its stored
    statement site (``None`` when the index no longer holds it): its ``name``
    as the code spells it (``Owner.attr``), where it is ``defined``
    (``file:line``) and ``read_from``, the functions whose code reads the
    attribute (context, not the issuer: a template or serializer may read it
    too; ``None`` when the reader could not tell), at most
    :data:`READ_FROM_LISTED` of them, ``read_from_total`` counting all.

    *shares* (symbol id to the self share a leading run measured) puts the
    readers a run measured first, largest first, so the one the measured
    work goes through is named before an admin view that merely reads the
    attribute too; the rest keep the order the index stored."""
    from .statement_join import SiteRelationship

    rel = site.relationship if site is not None else None
    read_from = rel.read_from if rel is not None else None
    if read_from is not None and shares:
        read_from = tuple(sorted(read_from, key=lambda f: -(shares.get(f) or 0.0)))
    return {
        "name": SiteRelationship(key).name,
        "defined": f"{site.file_path}:{site.line}" if site is not None else None,
        "read_from": list(read_from[:READ_FROM_LISTED]) if read_from is not None else None,
        "read_from_total": len(read_from) if read_from is not None else None,
    }


#: Functions a relationship row's JSON form lists as reading it (``read_from_total`` counts all).
READ_FROM_LISTED = 10


def route_facts(cost: Any) -> dict[str, Any]:
    """A production route row's numbers from its
    ``evidence.measured_fold.RouteCost``: ``requests``, ``total_ms``, the
    ``mean_ms`` per request, the slowest route's ``p95_ms``, ``errors`` and
    its ``routes`` (``METHOD template``, costliest first)."""
    return {
        "requests": int(cost.requests),
        "total_ms": cost.total_ms,
        "mean_ms": cost.mean_ms,
        "p95_ms": cost.p95_ms,
        "errors": cost.errors,
        "routes": list(cost.routes),
    }


# --- the compact forms, read from the JSON form so any host's rows render ------


def _pct(value: float | None) -> str:
    if value is None:
        return "?"
    if 0 < value < 0.01:
        return "<1%"
    return f"{value * 100:.0f}%"


def _short(symbol_id: str) -> str:
    """``status_cmd.py::_workspace_rows``: the file's name and the symbol."""
    path = file_of_symbol(symbol_id)
    name = symbol_id[len(path) + 2 :] if symbol_id.startswith(path + "::") else symbol_id
    return f"{posixpath.basename(path)}::{name}" if path else name


def _changed(last: Mapping[str, Any]) -> str:
    """``2026-10-03 (abcdef1, #42)``, or the sha alone when the date is not indexed."""
    ref = ", ".join(x for x in (last["sha"][:7], f"#{last['pr']}" if last.get("pr") else None) if x)
    return f"{last['date']} ({ref})" if last.get("date") else ref


def _slower_words(slower: Mapping[str, Any]) -> str:
    """``1.4x self_seconds in "api" (0.2 to 0.28 s); changed in abcdef1 (#12)``."""
    parts = []
    if slower.get("ratio") is not None:
        unit = f" {slower['unit']}" if slower.get("unit") else ""
        parts.append(
            f'{slower["ratio"]:.2f}x {slower["metric"]} in "{slower["workload"]}" '
            f"({slower['before']:.3g} to {slower['after']:.3g}{unit})"
        )
    else:
        parts.append(f'"{slower["workload"]}" got slower')
    commits = [
        c["sha"][:7] + (f" (#{c['pr']})" if c.get("pr") else "") for c in slower["changed_in"]
    ]
    if commits:
        parts.append("changed in " + ", ".join(commits))
    return "; ".join(parts)


def _tests_words(row: Mapping[str, Any]) -> str:
    tests = row.get("tests")
    ran = row.get("tests_basis") == PER_TEST_MAP
    if tests is None:
        return "tests not mapped"
    if tests:
        return f"{'test that ran it' if ran else 'nearest test by call graph'} {tests[0]}"
    return "no test ran it" if ran else "no test found by call graph"


def _profile_words(row: Mapping[str, Any]) -> list[str]:
    """Report the cost that earned the rank. Only self time has an interval and samples."""
    parts = []
    waits = row.get("wait_share")
    if waits is not None:
        parts.append(f"waits {_pct(waits)} of the run")
    elif row.get("share") is not None:
        interval = ""
        if row.get("share_low") is not None and row.get("share_high") is not None:
            interval = f" ({_pct(row['share_low'])} to {_pct(row['share_high'])})"
        # The converter charges the libraries a function calls to it (profile_convert).
        # Ceiling: a hand-written v1 document's self is taken as given; it carries no
        # flag saying how it was counted, so it reads the same.
        parts.append(f"self with libraries {_pct(row['share'])} of the run{interval}")
    return parts


def _facts(row: Mapping[str, Any]) -> str:
    """The measurement and who and what stands behind it, on one line."""
    if row.get("relationship"):
        return " · ".join([*_relationship_words(row["relationship"]), *_statement_words(row)])
    if row.get("statements"):
        parts = _statement_words(row)
    elif row.get("routes"):
        parts = _route_words(row)
    else:
        parts = _profile_words(row)
    if row.get("inclusive") is not None:
        parts.append(f"with callees {_pct(row['inclusive'])}")
    if row.get("samples") is not None and row.get("wait_share") is None:
        parts.append(_samples_words(row["samples"]))
    callers = row.get("callers_total")
    if callers is not None:
        guesses = row.get("guessed_callers")
        note = f" ({guesses} {GUESS_PHRASE})" if guesses else ""
        parts.append(f"{callers} caller{'s' if callers != 1 else ''}{note}")
    if row.get("owner"):
        parts.append(f"owner {row['owner']['name']}")
    if row.get("last_change"):
        parts.append(f"last changed {_changed(row['last_change'])}")
    parts.append(_tests_words(row))
    if row.get("on_static_findings"):
        parts.append(f"static cause {', '.join(row['on_static_findings'])}")
    return " · ".join(parts)


def _samples_words(samples: int) -> str:
    """``63 samples``; ``1 sample``."""
    return f"{samples:,} sample{'s' if samples != 1 else ''}"


def _statement_words(row: Mapping[str, Any]) -> list[str]:
    """``12% of the window's statement time``, calls, the mean per call and
    how many statements: a production statement row's measurement."""
    facts = row["statements"]
    parts = []
    if row.get("share") is not None:
        parts.append(f"{_pct(row['share'])} of the window's statement time")
    parts.append(f"{facts['calls']:,} call{'s' if facts['calls'] != 1 else ''}")
    if facts.get("mean_ms") is not None:
        parts.append(f"{facts['mean_ms']:.3g} ms mean")
    n = facts["statements"]
    parts.append(f"{n} statement{'s' if n != 1 else ''}")
    return parts


def database_words(database: Mapping[str, Any]) -> str:
    """``its statements took 67% of the "db" window's statement time (4
    statements, 1,302 calls, 142 ms mean)``: a profile row's database time."""
    calls, n = database["calls"], database["statements"]
    counts = [
        f"{n} statement{'s' if n != 1 else ''}",
        f"{calls:,} call{'s' if calls != 1 else ''}",
    ]
    if database.get("mean_ms") is not None:
        counts.append(f"{database['mean_ms']:.3g} ms mean")
    return (
        f'its statements took {_pct(database.get("share"))} of the "{database["workload_name"]}" '
        f"window's statement time ({', '.join(counts)})"
    )


def _relationship_words(rel: Mapping[str, Any]) -> list[str]:
    """``relationship Project.versions_obj (models.py:839)``, ``read from: f, g``:
    whose own load sent a relationship row's statements, and the code reading it."""
    defined = f" ({rel['defined']})" if rel.get("defined") else ""
    parts = [f"loaded by relationship {rel['name']}{defined}"]
    read_from = rel.get("read_from")
    if read_from:
        total = rel.get("read_from_total") or len(read_from)
        more = f" and {total - ROW_CALLERS} more" if total > ROW_CALLERS else ""
        parts.append(f"read from: {', '.join(map(_short, read_from[:ROW_CALLERS]))}{more}")
    return parts


def _route_words(row: Mapping[str, Any]) -> list[str]:
    """``GET /users/{id}``, ``12% of the window's request time``, requests,
    the mean and p95 per request and errors: a production route row's
    measurement."""
    facts = row["routes"]
    parts = [", ".join(facts["routes"])]
    if row.get("share") is not None:
        parts.append(f"{_pct(row['share'])} of the window's request time")
    parts.append(f"{facts['requests']:,} request{'s' if facts['requests'] != 1 else ''}")
    if facts.get("mean_ms") is not None:
        parts.append(f"{facts['mean_ms']:.3g} ms mean")
    if facts.get("p95_ms") is not None:
        parts.append(f"{facts['p95_ms']:.3g} ms p95")
    if facts.get("errors"):
        parts.append(f"{facts['errors']:,} error{'s' if facts['errors'] != 1 else ''}")
    return parts


def row_text(row: Mapping[str, Any]) -> list[str]:
    """The compact text form of a JSON-form *row*, plain text, one fact per
    line: the step first (``next``, ``why``), then what drove it, what got
    slower, the measurement with owner and tests, and the verify command."""
    lines: list[str] = []
    step = row.get("next_step")
    if step:
        lines.append(f"next: {step['next']}")
        lines.append(f"why: {step['why']}")
    closure = _closure_words(row)
    if closure:
        lines.append(closure)
    verdict = _verdict_words(row)
    if verdict:
        lines.append(verdict)
    driven = _driven_by(row, _short)
    if driven:
        lines.append(driven)
    if row.get("slower"):
        lines.append(f"slower: {_slower_words(row['slower'])}")
    if row.get("database"):
        lines.append(f"database: {database_words(row['database'])}")
    lines.append(_facts(row))
    if row.get("verify"):
        head, *rest = str(row["verify"]).splitlines()
        lines.append(f"verify: {head}")
        lines.extend(f"        {line}" for line in rest)
    return lines


def _driven_by(row: Mapping[str, Any], name: Callable[[str], str]) -> str | None:
    """``driven by: <caller> 60%, ...``: each caller the run measured with the
    share of the function's time it drove. A caller on one path with the
    function names the callers driving it in turn (``driven_through``).
    ``None`` without one."""
    shares = row.get("caller_shares") or {}
    if not shares:
        return None
    through = row.get("driven_through") or {}

    constructs = set(row.get("constructed_by") or ())
    built = constructs_label(constructed_class(row["symbol_id"]) or "") if constructs else ""

    def words(caller: str, share: float) -> str:
        text = f"{name(caller)} {_pct(share)}"
        notes = [built] if caller in constructs else []
        held = through.get(caller) or {}
        if held.get("drivers"):
            via = held.get("via") or {}
            by = ", ".join(
                f"{name(c)} {_pct(s)}"
                + (f" through {' and '.join(map(name, via[c]))}" if via.get(c) else "")
                for c, s in held["drivers"].items()
            )
            notes.append(f"in turn driven by {by}")
        return text + (f" ({'; '.join(notes)})" if notes else "")

    return "driven by: " + ", ".join(words(c, s) for c, s in shares.items())


def _verdict_words(row: Mapping[str, Any]) -> str | None:
    """``waits: 72% of its time ...``: a row's verdict when it does not act;
    ``None`` on a row that acts (its step says what) or has no verdict."""
    verdict = row.get("verdict")
    if not verdict or verdict["kind"] == ACT:
        return None
    return f"{verdict['kind']}: {verdict['reason']}"


def row_why_drivers(row: Mapping[str, Any]) -> list[str]:
    """What ``get_context`` adds to a measured function's line, from a
    JSON-form *row*: ``why: ...`` when its next step fired, ``closure: ...``
    when most of its time ran in a closure it defines (named by ``label``), and
    ``driven by: ...`` with up to :data:`ROW_CALLERS` production callers the
    run measured, by full symbol id so each opens as a ``get_context``
    target. Empty when the row has neither: no part without data."""
    parts = []
    step = row.get("next_step")
    if step and step.get("why"):
        parts.append(f"why: {step['why']}")
    closure = _closure_words(row)
    if closure:
        parts.append(f"{closure} - {row.get('label')}" if row.get("label") else closure)
    driven = _driven_by(row, str)
    if driven:
        parts.append(driven)
    return parts


def compact_cost(row: Mapping[str, Any]) -> str:
    """The cost beside a compact row, shared by get_answer and repowise ask."""
    waits = row.get("wait_share")
    if waits is not None:
        return f"waits {_pct(waits)}"
    share = row.get("share")
    return f"{share:.0%}" if isinstance(share, int | float) else ""


def row_compact(row: Mapping[str, Any]) -> dict[str, Any]:
    """The MCP form of a JSON-form *row*: what to do, what it costs and how to
    verify a fix; unset fields left out, no bookkeeping.

    A profile row keeps self time in ``share`` and adds ``wait_share`` when waits
    earned the rank. ``next`` is the step. ``verify`` is on the
    row only when a benchmark measures the function: a workload rerun is the
    same for every row of a run, so it sits on the run once
    (:func:`run_verify`). Why, drivers, tests, owner and last change are the
    JSON form's (REST, ``health --format json``) and ``get_context``'s on the
    function: the default MCP response does not grow to carry them.
    """
    out: dict[str, Any] = {
        "symbol_id": row["symbol_id"],
        "run_id": row["run_id"],
        "share": row.get("share"),
    }
    if row.get("wait_share") is not None:
        out["wait_share"] = row["wait_share"]
    step = row.get("next_step")
    if step:
        out["next"] = step["next"]
    verdict = _verdict_words(row)
    if verdict:
        # Only where it does not act: a row with a step says so by ``next``.
        out["verdict"] = verdict
        if row["verdict"].get("symbol"):
            out["via"] = row["verdict"]["symbol"]
    if row.get("verify") and row.get("verify_basis") == VERIFY_BENCHMARK:
        out["verify"] = row["verify"]
    if row.get("slower"):
        out["slower"] = _slower_words(row["slower"])
    if row.get("on_static_findings"):
        # Open with ``get_health(opportunity_id=...)``.
        out["on_static_findings"] = row["on_static_findings"]
    if row.get("label"):
        out["label"] = row["label"]  # a module body's or a template line's row (_row_label)
    return (
        out
        | _statements_compact(row.get("statements"))
        | _routes_compact(row.get("routes"))
        | _relationship_compact(row.get("relationship"))
    )


def _relationship_compact(rel: Mapping[str, Any] | None) -> dict[str, Any]:
    """A relationship row's ``relationship`` (``Owner.attr``), where it is
    ``defined`` and up to :data:`ROW_CALLERS` functions it is ``read_from``
    (the rest counted in ``read_from_total``); nothing on any other row."""
    if not rel:
        return {}
    out: dict[str, Any] = {"relationship": rel["name"]}
    if rel.get("defined"):
        out["defined"] = rel["defined"]
    read_from = rel.get("read_from")
    if read_from:
        out["read_from"] = read_from[:ROW_CALLERS]
        total = rel.get("read_from_total") or len(read_from)
        if total > ROW_CALLERS:
            out["read_from_total"] = total
    return out


def _statements_compact(facts: Mapping[str, Any] | None) -> dict[str, Any]:
    """A production statement row's ``calls`` and ``mean_ms`` (its ``share`` is
    of the window's statement time); nothing on a profile row."""
    if not facts:
        return {}
    out = {"calls": facts["calls"]}
    if facts.get("mean_ms") is not None:
        out["mean_ms"] = facts["mean_ms"]
    return out


def _routes_compact(facts: Mapping[str, Any] | None) -> dict[str, Any]:
    """A production route row's costliest ``route``, ``requests``, ``mean_ms``
    and ``p95_ms`` (its ``share`` is of the window's request time); nothing
    on any other row."""
    if not facts:
        return {}
    out: dict[str, Any] = {"route": facts["routes"][0], "requests": facts["requests"]}
    for key in ("mean_ms", "p95_ms"):
        if facts.get(key) is not None:
            out[key] = facts[key]
    return out


def run_verify(run: Mapping[str, Any], *, tests_lead: bool = False) -> str | None:
    """The workload rerun a run's rows verify with when no benchmark measures them.

    A unit-test run has none, except with *tests_lead* (a reply whose rows are
    that run's because the question names its tests): they then rerun under
    ``perf measure`` as an entry point's command does, and a failing test fails
    the measure. Only when the command is known (stored, or the name reads as
    one): a placeholder is no command to rerun.
    """
    name, command = run.get("workload_name"), run.get("workload_command")
    workload_class = run.get("workload_class")
    if tests_lead and workload_class == "unit_test" and name:
        if not command and rerun_command(name) != name:
            return None
        workload_class = "entry_point"
    return verify_command(name, workload_class, command=command)


__all__ = [
    "READ_FROM_LISTED",
    "ROW_CALLERS",
    "VERIFY_BENCHMARK",
    "VERIFY_WORKLOAD",
    "ActionRow",
    "action_row",
    "compact_cost",
    "database_words",
    "relationship_facts",
    "route_facts",
    "row_check",
    "row_compact",
    "row_explain",
    "row_slower",
    "row_step",
    "row_text",
    "row_verify",
    "row_why_drivers",
    "run_verify",
    "statement_facts",
]
