"""Whether a unit of work belongs in a default queue, and the one reason when not.

Every default list (Fix first, the performance default queue, the refactoring
list's default scope) reads its ladder here and counts what it leaves out with
:class:`Tally`, so a reason means the same thing on every surface and adding
one is a change in one place.

Each ladder returns a :class:`Verdict`. The facts a ladder needs beyond the
row (a function's measured shape, dead code, whether a step is concrete) come
from the caller, which already holds them.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, NamedTuple, Protocol, get_args

from repowise.core.code_origin import path_origin
from repowise.core.test_paths import in_test_tree

from ...dead_code.deletion_gate import is_safe
from ...execution_roles import COLD_ROLES, EXECUTION_ROLES
from ..perf.actionability import EXPECTED_REASONS, MEASURED_HOTSPOT, NO_STRATEGY_FOR_MARKER
from ..perf.causal import code_context
from ..rows import detail_map, field, json_field
from ..worth import (
    SIZE_MARKERS,
    LowPriority,
    cost_proof,
    dispatch_shaped,
    dormant,
    execution_role,
    large_function,
    lead_reason,
    measured,
    measured_nloc,
    perf_facets,
    terminal_shaped,
)

Reason = Literal[
    "test",
    "tooling",
    "unknown",
    "generated",
    "expected",
    "no_strategy",
    "no_plan",
    "below_min_worth",
    "history_only",
    "vendored",
    "docs_example",
    "data",
    "deprecated",
    "gated_off",
    "cold_path",
    "unreachable",
    "inherent_dispatch",
    "small_function",
    "no_concrete_step",
    "low_value_kind",
    "kind_unaudited",
    "unmeasured_cost",
    "cold_role",
    "background_unproven",
    "unconfirmed_cost",
    "terminal_flow",
    "moderate_quiet",
]
"""Why a unit is out of a default queue. Each surface counts the subset its
ladders can produce (``fix_first.model.FIX_EXCLUSIONS``,
:data:`DEFAULT_QUEUE_EXCLUSIONS`)."""
REASONS: tuple[str, ...] = get_args(Reason)


@dataclass(frozen=True, slots=True)
class Verdict:
    """A unit's eligibility: ``reason`` is ``None`` when it is in the queue."""

    reason: Reason | None = None

    @property
    def eligible(self) -> bool:
        return self.reason is None


ELIGIBLE = Verdict()


def _verdict(reason: str | None) -> Verdict:
    return ELIGIBLE if reason is None else Verdict(reason)  # type: ignore[arg-type]


class Tally:
    """What a queue left out, by reason: the one place exclusions are counted.

    ``reasons`` seeds every key a surface reports, zeros included; a reason
    outside them is still counted. ``dormant`` collects the functions kept out
    as ``gated_off``, by the key the caller names them with.
    """

    __slots__ = ("dormant", "excluded")

    def __init__(self, reasons: Iterable[str] = ()) -> None:
        self.excluded: dict[str, int] = dict.fromkeys(reasons, 0)
        self.dormant: set[Any] = set()

    def add(self, verdict: Verdict, dormant_key: Any = None) -> bool:
        """Count ``verdict`` when it excludes; returns whether it did."""
        reason = verdict.reason
        if reason is None:
            return False
        self.excluded[reason] = self.excluded.get(reason, 0) + 1
        if reason == "gated_off" and dormant_key is not None:
            self.dormant.add(dormant_key)
        return True

    @property
    def total(self) -> int:
        return sum(self.excluded.values())

    def by_reason(self) -> dict[str, int]:
        """Non-zero counts, largest first, ties in the order first counted."""
        return dict(sorted(((r, n) for r, n in self.excluded.items() if n), key=lambda i: -i[1]))


# --- where the code lives ------------------------------------------------------

#: Code origins that do not ship, by the reason each counts as. A build script
#: is tooling to a reader choosing what to fix. ``data`` is code a data folder
#: holds for the product to read by path, never a module anyone fixes.
ORIGIN_EXCLUSION: dict[str, Reason] = {
    "test": "test",
    "vendored": "vendored",
    "docs_example": "docs_example",
    "data": "data",
    "generated": "generated",
    "tooling": "tooling",
    "build": "tooling",
}
#: Reasons that say where the code lives, not whether the work is worth doing:
#: a unit excluded for one of these was never in scope.
SCOPE_EXCLUSIONS = frozenset(ORIGIN_EXCLUSION.values())

# Pure on the path, and the test check dominates a cold Fix first build.
_code_context = functools.lru_cache(maxsize=65536)(code_context)
_in_test_tree = functools.lru_cache(maxsize=65536)(in_test_tree)


def path_verdict(
    path: str,
    is_test: bool | None,
    context: str | None = None,
    origin: str | None = None,
    *,
    keep_tests: bool = False,
) -> Verdict:
    """Whether a file's code is in scope.

    The stored ``code_origin`` decides first: it read the file's head, so it
    knows a vendored library or a docs tutorial the path alone does not. A
    stored ``production`` overrides a test verdict that rests on the name
    alone (it saw pytest's config), never a test directory. With no stored
    origin (an index from before the column) the same classifier runs on the
    path; then the path context. Code-shape work reads :func:`code_context`,
    where a CLI ships. A performance fix passes ``production``: its stored
    execution context is judged by the performance ladder. The stored
    ``is_test`` flag also marks a test. ``keep_tests`` keeps test code in
    scope (Fix first's ``scope="all"``).
    """
    reason = _path_reason(path, is_test, context, origin)
    if reason == "test" and keep_tests:
        return ELIGIBLE
    return _verdict(reason)


def _path_reason(
    path: str, is_test: bool | None, context: str | None, origin: str | None
) -> Reason | None:
    if origin in ORIGIN_EXCLUSION:
        return ORIGIN_EXCLUSION[origin]
    if is_test:
        return "test"
    ctx = context or _code_context(path)
    # A stored origin already saw pytest's config, which the path alone cannot:
    # ``core/test_selection.py`` is production there and a test by name here.
    if origin is None:
        if ctx == "test":
            return "test"
        origin = path_origin(path)
        if reason := ORIGIN_EXCLUSION.get(origin):
            return reason
    elif ctx == "test" and _in_test_tree(path):
        return "test"
    # ``unknown`` under a directory is an example, demo or docs segment at any
    # depth. A production origin outranks it: the classifier reads
    # ``com/example/demo/`` as a package that ships. A root-level file stays eligible.
    nested_unknown = ctx == "unknown" and "/" in path
    if ctx == "tooling" or (nested_unknown and origin != "production"):
        return "tooling"
    return None


# --- code shape: refactorings and findings --------------------------------------

#: A refactoring whose credited gain is under this is not worth an item. The
#: refactoring model credits only the share of a finding a plan removes and
#: drops trivial spans itself (minimum worth), so this floor is on the file.
MIN_WORTH = 0.5
#: A function-level complexity unit needs this many code lines or this CCN.
#: Picked on the dev labels (67 complexity rows): 30 / 15 drops 13 rejected
#: small functions and 4 accepted ones; no cut that keeps every accepted row
#: drops more than 4 rejected.
SMALL_NLOC = 30
SMALL_CCN = 15
#: Kinds the baseline raters found not worth doing: a refactoring led by one
#: of these steps, or a plan-less finding led by one of these markers, is no
#: candidate (it stays in the refactoring tab). Worth over rater labels, dev
#: repos first, then all 17 baseline repos.
LOW_VALUE_KINDS: dict[str, str] = {
    "low_cohesion": "dev 0/26, all 0/46",
    "large_method": "dev 0/4, all 0/10",
    # Thinly measured: one held-out item (two labels), none on the dev repos.
    # A low-value maintainability nudge that otherwise fills a small repo's
    # whole top three; revisit when more of it is labelled.
    "primitive_obsession": "dev 0/0, all 0/2",
}
#: The same, for one detail ``kind`` of a marker whose other kinds stay. A Rust
#: unwrap or panic is a crash path, not the hidden failure the error-handling
#: item describes, and the raters found it not worth doing first. Both kinds
#: were rated together on ripgrep, fd, serde and mini-redis.
LOW_VALUE_DETAIL_KINDS: dict[tuple[str, str], str] = {
    ("error_handling", "unsafe_unwrap"): "rust all 1/19",
    ("error_handling", "panic_macro"): "rust all 1/19",
}
#: Refactoring kinds served only in the full inventory until each passes a
#: per-language audit; until then a plan they lead is never a queue item. The
#: rater worth that first kept them out, dev repos then all 17 baseline repos.
UNAUDITED_KINDS: dict[str, str] = {
    "extract_class": "dev 0/6, all 0/14",
    "move_method": "dev 0/14, all 0/34",
}


class DeadSpan(NamedTuple):
    """What one dead-code finding covers; no symbol for a whole file."""

    symbol: str | None
    start: int | None
    end: int | None
    #: The finding's own verdict. False is code that may be dead, for review.
    safe: bool


#: A dead-code finding this sure (or stored as safe to delete) makes its target
#: ``unreachable``: whether it is used comes before any work on it. It does not
#: make the target safe to delete (:func:`...dead_code.deletion_gate.is_safe`).
DEAD_CONFIDENCE = 0.8


def dead_spans(rows: Iterable[Any]) -> dict[str, list[DeadSpan]]:
    """Sure, open dead-code findings by file, the symbol ``None`` for an
    unreachable file.

    Ceiling: stored values, without the workspace's cross-repo cut. Fix first
    and plan annotations are built per repository, before the workspace pass
    that writes the cut's data. Upgrade path: pass ``serve_findings`` rows once
    those builds run with the workspace's lookup.
    """
    out: dict[str, list[DeadSpan]] = {}
    for row in rows:
        sure = float(field(row, "confidence") or 0.0) >= DEAD_CONFIDENCE or field(
            row, "safe_to_delete"
        )
        whole = field(row, "kind") == "unreachable_file"
        name = None if whole else field(row, "symbol_name")
        if (field(row, "status") or "open") == "open" and sure and (whole or name):
            span = DeadSpan(name, field(row, "start_line"), field(row, "end_line"), is_safe(row))
            out.setdefault(field(row, "file_path"), []).append(span)
    return out


def dead_target(
    spans: Mapping[str, Iterable[DeadSpan]], path: str, symbol: str | None, line: int | None
) -> DeadSpan | None:
    """The sure dead-code finding, one for review first, that covers ``symbol`` (at ``line``) in
    ``path``: the whole file, the line inside the finding's span, or, for a
    finding stored with no lines, the same name as written (``Old.run`` is
    not ``New.run``)."""
    name_here = symbol.rsplit("::", 1)[-1] if symbol else None

    def covers(span: DeadSpan) -> bool:
        if span.symbol is None:
            return True
        if span.start and span.end:
            return bool(line) and span.start <= line <= span.end
        return bool(name_here) and span.symbol == name_here

    return min(filter(covers, spans.get(path, ())), key=lambda span: span.safe, default=None)


class UnitFacts(Protocol):
    """What the code-shape ladders read about a function beyond its row."""

    def unreachable(self, path: str, symbol: str | None, line: int | None) -> bool: ...

    def shape(self, path: str, symbol: str | None) -> Mapping[str, int]: ...

    def cloned(self, path: str, shape: Mapping[str, int]) -> bool: ...

    def evidence(self, path: str, symbol: str | None) -> bool | None: ...


def small(shape: Mapping[str, int]) -> bool:
    """Under both size floors. A function whose size findings carry no line
    count is measured by its span, which bounds its code lines from above; one
    with neither is not judged small."""
    nloc = measured_nloc(shape)
    if not nloc:
        return False
    return nloc < SMALL_NLOC and shape.get("ccn", 0) < SMALL_CCN


def unit_verdict(
    facts: UnitFacts,
    path: str,
    symbol: str | None,
    *,
    complexity: bool,
    line: int | None = None,
    keep_tests: bool = False,
) -> Verdict:
    """Whether a unit on ``symbol`` is worth an item.

    A function that is test code in a production file (a Rust ``#[test]``
    or ``#[cfg(test)]`` item) is a test, as a test file's would be, unless
    ``keep_tests``. Code that may be dead is settled first, not fixed. A deprecated function is on its
    way out, and a dormant one does not run. A complexity unit on a function
    that is mostly one dispatch on one value is usually fine as it is, unless
    a duplicate also sits in it; one on a small function is not worth an item.
    A print or prompt flow branches on what to show, so splitting it buys
    little. A function under :func:`worth.large_function` in a file whose
    history is known leads only on evidence that it costs something: it
    changes often or fixes land there. Unknown history keeps it in.
    """
    shape = facts.shape(path, symbol)
    if shape.get("test_code") and not keep_tests:
        return Verdict("test")
    if facts.unreachable(path, symbol, line):
        return Verdict("unreachable")
    if shape.get("deprecated"):
        return Verdict("deprecated")
    if dormant(shape):
        return Verdict("gated_off")
    if not complexity:
        return ELIGIBLE
    if dispatch_shaped(shape) and not facts.cloned(path, shape):
        return Verdict("inherent_dispatch")
    if small(shape):
        return Verdict("small_function")
    if terminal_shaped(shape):
        return Verdict("terminal_flow")
    if (
        _measured(shape)
        and not large_function(shape)
        and facts.evidence(path, symbol) is False
    ):
        return Verdict("moderate_quiet")
    return ELIGIBLE


def _measured(shape: Mapping[str, int]) -> bool:
    """Whether any size was measured: with none, there are no grounds to call
    the function moderate."""
    return bool(shape.get("ccn") or measured_nloc(shape))


def refactor_verdict(
    gain: float,
    steps: list[Mapping[str, Any]],
    facts: UnitFacts,
    path: str,
    concrete: Callable[[Mapping[str, Any]], bool],
    *,
    keep_tests: bool = False,
) -> Verdict:
    """Whether an open refactoring opportunity in scope is a candidate.
    ``concrete(step)`` says whether its lead step names an edit to make."""
    if gain < MIN_WORTH or not steps:
        return Verdict("below_min_worth")
    lead = steps[0]
    kind = lead.get("refactoring_type")
    if kind in UNAUDITED_KINDS:
        return Verdict("kind_unaudited")
    if kind in LOW_VALUE_KINDS:
        return Verdict("low_value_kind")
    verdict = unit_verdict(
        facts,
        path,
        lead.get("target_symbol"),
        complexity=kind == "extract_method",
        line=lead.get("line_start"),
        keep_tests=keep_tests,
    )
    if verdict.eligible and not concrete(lead):
        return Verdict("no_concrete_step")
    return verdict


def finding_verdict(
    finding: Any, facts: UnitFacts, concrete: Callable[[Any], bool], *, keep_tests: bool = False
) -> Verdict:
    """Whether a finding with no plan is a candidate. ``concrete(finding)``
    says whether it has a first edit to name."""
    marker = field(finding, "biomarker_type")
    if marker in LOW_VALUE_KINDS or (
        (marker, detail_map(finding).get("kind")) in LOW_VALUE_DETAIL_KINDS
    ):
        return Verdict("low_value_kind")
    verdict = unit_verdict(
        facts,
        field(finding, "file_path"),
        field(finding, "function_name"),
        complexity=marker in SIZE_MARKERS,
        line=field(finding, "line_start"),
        keep_tests=keep_tests,
    )
    if verdict.eligible and not concrete(finding):
        return Verdict("no_concrete_step")
    return verdict


# --- performance ------------------------------------------------------------------

DEFAULT_QUEUE_CONTEXTS = frozenset({"production"})
DEFAULT_QUEUE_STATES = frozenset({"plan_ready", "advisory"})
DEFAULT_QUEUE_PROOFS = frozenset({"proven"})
"""What the performance queue holds when a caller names no filter: production
work with a strategy whose loop size is known.

Test, tooling and unclassified code, ``expected`` repetition, causes with no
supported strategy or no rule naming the fix (``investigate``) and causes
whose loop nobody measured (``worth.cost_proof``) are true and stay one
filter away, but none of them is work to schedule. Each is counted by
:func:`perf_queue_counts` so leaving it out is never silent.
"""


def measured_investigate(item: Any) -> bool:
    """Whether *item* is a measured hotspot stored ``investigate``: a leading
    run proved its cost but no rule names the fix (``perf.actionability.to_investigate``).

    The default queue (the ``now`` scope) leaves it out as it leaves out any
    cause with no strategy to apply (``no_strategy``, "need investigation"),
    while Fix first lists it, labelled ``investigate``, judged as the
    ``plan_ready`` cause it was before its state moved (``investigate=True``
    on the verdicts below). Reads an opportunity, an ORM row or a plain row.
    """
    return (
        field(item, "actionability_state") == "investigate"
        and field(item, "biomarker_type") == MEASURED_HOTSPOT
    )

DEFAULT_QUEUE_EXCLUSIONS = (
    "test",
    "tooling",
    "unknown",
    *EXPECTED_REASONS,
    "expected",
    "no_strategy",
    "unmeasured_cost",
    "cold_role",
    "background_unproven",
)
"""Every reason the performance default queue leaves a cause out, in the order
it is checked."""

QUEUE_ROLES = frozenset(EXECUTION_ROLES) - COLD_ROLES
"""Execution roles the performance queue holds; a scheduled job also needs
proven growth. ``unknown`` is no evidence either way, so it stays."""


def observation(item: Any) -> bool:
    """Whether a cause's marker has no fix strategy at all, so it is an
    observation: kept in the performance inventory, never a unit of any queue.

    Unlike a cause waiting on a proof (``no_strategy``), no fact about the code
    would give it a strategy, so counting it as queue work left out says
    something false. Reads an opportunity, an ORM row or a plain row.
    """
    if field(item, "actionability_state") != "investigate":
        return False
    prerequisites = json_field(item, "prerequisites", None)
    if prerequisites is None:
        prerequisites = detail_map(item).get("prerequisites") or ()
    return NO_STRATEGY_FOR_MARKER in prerequisites


def perf_strategy_verdict(
    item: Any, contexts: frozenset[str] = DEFAULT_QUEUE_CONTEXTS, *, investigate: bool = False
) -> Verdict:
    """Whether a cause is work to schedule, by context and state.

    Reads an opportunity, an ORM row or a plain row. *contexts* widens it for a
    caller that asked for more (Fix first's ``scope="all"`` keeps test code);
    the state rule never moves. *investigate* admits a
    :func:`measured_investigate` cause: Fix first's list, not the default queue.
    """
    context = field(item, "execution_context")
    if context not in contexts:
        return _verdict(context)
    state = field(item, "actionability_state")
    if state in DEFAULT_QUEUE_STATES or (investigate and measured_investigate(item)):
        return ELIGIBLE
    if state != "expected":
        return Verdict("no_strategy")
    reason = field(item, "actionability_reason") or detail_map(item).get("actionability_reason")
    return _verdict(reason if reason in EXPECTED_REASONS else "expected")


def _role_reason(item: Any) -> Reason | None:
    """Why the role running *item*'s loop keeps it out, or ``None``.

    A loop only startup, a CLI, tooling or tests run is paid once per process,
    unless a leading workload measured it: the role is a guess, the run is not.
    A scheduled job's loop matters only once it is shown to grow with the data,
    or a production window counted its per-item statements.
    """
    role = execution_role(item)
    if role in COLD_ROLES:
        return None if measured(perf_facets(item)) else "cold_role"
    if (
        role == "scheduled_job"
        and perf_facets(item).get("loop_magnitude") != "grows_with_data"
        and not _window_confirmed(item)
    ):
        return "background_unproven"
    return None


QueueProof = Literal["proven", "unproven", "background_unproven"]
QUEUE_PROOFS: tuple[str, ...] = get_args(QueueProof)
"""The stored ``cost_proof`` column: :data:`worth.COST_PROOFS` plus a scheduled
job whose loop is not shown to grow. Only ``proven`` is in the default queue, so
the column and :func:`perf_queue_verdict` agree on what it holds."""


def queue_proof(item: Any) -> QueueProof:
    """The proof the queue filters on, checked in the verdict's order: an
    unmeasured loop first, then a background job without proven growth."""
    proof = cost_proof(item)
    if proof == "proven" and _role_reason(item) == "background_unproven":
        return "background_unproven"
    return proof


def perf_queue_verdict(
    item: Any, contexts: frozenset[str] = DEFAULT_QUEUE_CONTEXTS, *, investigate: bool = False
) -> Verdict:
    """Whether the performance default queue holds *item*.

    One reason per cause, context first and role last, so the counts of every
    reason and the queue add up to the whole.
    """
    verdict = perf_strategy_verdict(item, contexts, investigate=investigate)
    if verdict.eligible and cost_proof(item) not in DEFAULT_QUEUE_PROOFS:
        return Verdict("unmeasured_cost")
    return verdict if not verdict.eligible else _verdict(_role_reason(item))


def _window_confirmed(item: Any) -> bool:
    """Whether a production statement row confirmed the cause with its N+1
    step: only such a cause carries a statement row
    (``perf.opportunities._statement_led``)."""
    row = field(item, "measured_row") or detail_map(item).get("measured_row") or {}
    return row.get("statements") is not None


def _unconfirmed(item: Any) -> bool:
    """Whether nothing but a name or a guess says a queued cause costs anything.

    Its cost must be one that may lead (:func:`worth.lead_reason`); a loop's
    growth must come from a loop outside a registry and a cold path
    (``opportunity_rank.growth_source``, absent on rows stored before it); and
    with no known role, an entry point or a leading workload's run must reach
    it (a unit-test run reaches everything it imports). Only a ``plan_ready``
    cause qualifies, and never one whose role or name is cold: a run that
    merely ranks it keeps such a cause in the queue (:func:`_role_reason`,
    ``actionability.expected_reason``), it does not make it the work to lead
    with. A leading workload that measured its loop owner above the lead bar
    (``confirmed`` ``measured``) does: the role and the name were guesses
    that the run's cost answers. A unit-test run never does.
    """
    # Deliberate ceiling: advisory causes in the default queue labelled 0 TRUE
    # of 14 on our index, dify-api and polar-server (2026-10-19). Admit
    # advisory once a blind held-out sample of it clears 90%. Admitted ahead of
    # that bar by founder decision a32439c7: a database loop a production
    # statement row confirmed with its N+1 step (3 of 3 right on a labelled
    # prod window).
    if (
        field(item, "actionability_state") != "plan_ready"
        and not _window_confirmed(item)
        and not measured_investigate(item)
    ):
        return True
    facets = perf_facets(item)
    if lead_reason(field(item, "biomarker_type"), facets) is not None:
        return True
    if facets.get("loop_magnitude") == "grows_with_data" and facets.get("growth_source") != "loop":
        return True
    cold = execution_role(item) in COLD_ROLES or facets.get("measured_overrides")
    if cold and facets.get("confirmed") != "measured":
        return True
    reached = facets.get("exposure") == "entry_reachable" or bool(facets.get("measured"))
    return execution_role(item) == "unknown" and not reached


def perf_confident_verdict(
    item: Any, contexts: frozenset[str] = DEFAULT_QUEUE_CONTEXTS, *, investigate: bool = False
) -> Verdict:
    """Whether *item* is a cause sure enough to be told to do: the only
    performance work Fix first, Do next and the queue's lead name.

    A default-queue cause (:func:`perf_queue_verdict`) that :func:`_unconfirmed`
    clears; the rest stay listed in the performance queue.
    """
    verdict = perf_queue_verdict(item, contexts, investigate=investigate)
    if verdict.eligible and _unconfirmed(item):
        return Verdict("unconfirmed_cost")
    return verdict


def perf_queue_counts(items: Iterable[Any]) -> dict[str, Any]:
    """The performance default queue's size and what it leaves out, by reason.
    An :func:`observation` is no unit of the queue, so it is not counted."""
    tally = Tally(DEFAULT_QUEUE_EXCLUSIONS)
    queued = 0
    for item in items:
        if observation(item):
            continue
        if not tally.add(perf_queue_verdict(item)):
            queued += 1
    return {"total": queued, "excluded": tally.excluded}


def perf_low_priority(row: Any) -> LowPriority | None:
    """Why a performance cause can wait: it runs outside production code, or
    :func:`worth.lead_reason` holds it back."""
    context = field(row, "execution_context")
    if context != "production":
        return "unknown_context" if context in (None, "unknown") else "not_production"
    return lead_reason(field(row, "biomarker_type"), perf_facets(row))


def _has_plan(row: Any) -> bool:
    return field(row, "plan_state") == "available" and bool(field(row, "fix_strategy"))


def perf_fix_verdict(
    rows: list[Any], contexts: frozenset[str], unreachable: Callable[[], bool]
) -> tuple[Verdict, list[Any]]:
    """Whether the causes one intervention groups make a Fix first item, and
    the rows worth one.

    Only a confident cause (:func:`perf_confident_verdict`) is work here, a
    :func:`measured_investigate` one too (labelled ``investigate``). An item
    needs a stored plan to quote. ``unreachable()`` says whether dead code
    covers the intervention.
    """
    # A row with no plan is judged on strategy alone: its facets are not loaded,
    # and it is no item either way, so it counts as ``no_plan``.
    verdicts = [
        perf_confident_verdict(r, contexts, investigate=True)
        if _has_plan(r)
        else perf_strategy_verdict(r, contexts, investigate=True)
        for r in rows
    ]
    ready = [r for r, v in zip(rows, verdicts, strict=True) if v.eligible and _has_plan(r)]
    if not ready:
        if any(v.eligible for v in verdicts):
            return Verdict("no_plan"), []
        # Dormant only when every row is: one live row speaks for the group.
        live = [v for v in verdicts if v.reason != "gated_off"]
        return (live[0] if live else Verdict("gated_off")), []
    if unreachable():
        return Verdict("unreachable"), []
    return ELIGIBLE, ready


__all__ = [
    "DEAD_CONFIDENCE",
    "DEFAULT_QUEUE_CONTEXTS",
    "DEFAULT_QUEUE_EXCLUSIONS",
    "DEFAULT_QUEUE_PROOFS",
    "DEFAULT_QUEUE_STATES",
    "ELIGIBLE",
    "LOW_VALUE_DETAIL_KINDS",
    "LOW_VALUE_KINDS",
    "MIN_WORTH",
    "ORIGIN_EXCLUSION",
    "QUEUE_PROOFS",
    "QUEUE_ROLES",
    "REASONS",
    "SCOPE_EXCLUSIONS",
    "SMALL_CCN",
    "SMALL_NLOC",
    "UNAUDITED_KINDS",
    "DeadSpan",
    "QueueProof",
    "Reason",
    "Tally",
    "UnitFacts",
    "Verdict",
    "dead_spans",
    "dead_target",
    "finding_verdict",
    "measured_investigate",
    "observation",
    "path_verdict",
    "perf_confident_verdict",
    "perf_fix_verdict",
    "perf_low_priority",
    "perf_queue_counts",
    "perf_queue_verdict",
    "perf_strategy_verdict",
    "queue_proof",
    "refactor_verdict",
    "small",
    "unit_verdict",
]
