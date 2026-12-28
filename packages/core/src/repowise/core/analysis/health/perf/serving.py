"""Serving performance opportunities: the pure half, with no session.

Query parsing, the vocabulary, the plan link and every response shape live
here. The queue's sort, filter and facet rules are data: the store builds its
``ORDER BY``, ``WHERE`` and facet aggregate from the same tables that
:func:`row_sort_key`, :func:`keep` and :func:`facet_counts` read over rows
already in memory, so the two cannot disagree about what a queue holds.

Rows may be ORM rows, SQL rows or mappings; every read goes through
``rows.field``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from repowise.core.analysis.areas import choose_depth, normalize_area
from repowise.core.analysis.areas.paths import area_at
from repowise.core.analysis.execution_roles import EXECUTION_ROLES
from repowise.core.analysis.health import queue_rules
from repowise.core.analysis.health.finding_identity import finding_public_id
from repowise.core.analysis.health.fix_first.text import perf_cost
from repowise.core.analysis.health.queue.eligibility import (
    DEFAULT_QUEUE_PROOFS,
    DEFAULT_QUEUE_STATES,
    QUEUE_PROOFS,
    QUEUE_ROLES,
    perf_low_priority,
)
from repowise.core.analysis.health.queue_rules import NULL_VALUE, Facet, FilterRule, SortKeys
from repowise.core.analysis.health.rows import detail_map, field, json_field
from repowise.core.analysis.health.worth import LOW_PRIORITY_LABEL, STATIC_COSTS
from repowise.core.ingestion.symbol_identity import file_of_symbol

from .actionability import to_investigate
from .opportunities import PERFORMANCE_MODEL_VERSION
from .opportunity_rank import NON_LEADING_MARKERS, evidence_state

if TYPE_CHECKING:
    from .opportunities import PerformanceOpportunity

PerformanceContext = Literal["production", "tooling", "test", "unknown", "all"]

CANONICAL_CONTEXTS = ("production", "tooling", "test", "unknown")
"""The whole vocabulary. ``all`` is every one of them, never a subset."""

DEFAULT_CONTEXT: PerformanceContext = "production"
"""What a caller that names no context is asking about.

Measured on a 17-repository corpus: 56.5% of opportunities are outside
production code, and the markers concentrated there are the ones that fail
hand-labelling. Test fixtures, benchmark harnesses, CI scripts and mocks are
real code, but "this benchmark repeats work" is a fact about a benchmark, not
performance work someone should schedule. Defaulting to production makes the
first answer the one a reader can act on; every other context stays one
selection away and is counted in ``repository_total`` either way.
"""

_DEPRECATED_CONTEXTS = {"production_tooling": frozenset({"production", "tooling"})}
"""Accepted for one compatibility window and never emitted as canonical.

An older client asks for Production+Tooling under one name. Answering it keeps
that client working; echoing the name back would make a retired spelling look
like the current product concept.
"""

CANONICAL_VIEWS = ("detail", "summary")
CONFIDENCES = ("high", "medium", "low")
ACTIONABILITIES = ("plan_ready", "advisory", "investigate", "expected")
BOUNDARIES = ("db", "network", "filesystem", "subprocess", "lock", NULL_VALUE)
ROLES = (*EXECUTION_ROLES, "all")
"""One execution role, or ``all``. Absent means the roles the default queue holds."""

ANY = "all"
"""Asks for every state or every proof, where absence means the default queue's."""

DEFAULT_ACTIONABILITIES = DEFAULT_QUEUE_STATES
"""``expected`` rows offer nothing to change and ``investigate`` rows no strategy to apply,
so both are asked for, not queued. The summary's ``default_queue`` counts each one left out."""

PLAN_REASONS = {
    "available": "A stored performance plan addresses this exact opportunity.",
    "no_safe_plan": (
        "The analysis found the shared cause but could not prove one coherent "
        "intervention without guessing."
    ),
    "not_persisted": (
        "A supported strategy exists, but this index does not contain its matching "
        "stored plan. Reindex to refresh recommendations."
    ),
}

SUMMARY_UNAVAILABLE = {
    "status": "unavailable",
    "reason": "no_materialized_analysis",
    "detail": (
        "This index has no materialized performance analysis. Run repowise update "
        "to build it."
    ),
}

# ---------------------------------------------------------------------------
# The rules, as data
# ---------------------------------------------------------------------------

#: Orderings the queue offers, as ``(field, descending)`` keys, each ending in
#: rank so every one is total. Applied by the store rather than to a fetched
#: page: sorting a page selected by a different key would order twenty rows
#: correctly and the repository wrongly.
SORTS: dict[str, SortKeys] = {
    "rank": (("rank_position", False),),
    "leverage": (("affected_call_sites_total", True), ("rank_position", False)),
    "observations": (("observations_total", True), ("rank_position", False)),
}
DEFAULT_SORT = "rank"
CANONICAL_SORTS = tuple(SORTS)

#: The parameters are :class:`PerformanceQuery` attributes; ``status`` is
#: always ``open``, since a resolved id is a detail read, never a queue row.
FILTERS: tuple[FilterRule, ...] = (
    FilterRule("status", "status", "eq", "always"),
    FilterRule("contexts", "execution_context", "in", "set"),
    # A cause with no I/O boundary is stored as NULL and asked for as ``none``.
    FilterRule("boundary", "boundary_kind", "eq_or_null", "set"),
    FilterRule("confidence", "evidence_confidence", "eq", "set"),
    FilterRule("actionabilities", "actionability_state", "in", "set"),
    FilterRule("proofs", "cost_proof", "in", "set"),
    FilterRule("static_costs", "static_cost", "in", "set"),
    FilterRule("roles", "execution_role", "in", "set"),
    FilterRule("file_paths", "file_path", "in", "set"),
    # One area at any depth, as ``<area>/``; the root area is no filter.
    FilterRule("area_prefix", "file_path", "prefix", "set"),
    # The default queue is the stored judgement (``queue.counts.perf_judgement``).
    FilterRule("queue_eligible", "queue_eligible", "is", "set"),
)

#: Facet name, the field it counts, and the filter parameter it is
#: cross-filtered by (``None``: no filter narrows it).
FACETS: tuple[Facet, ...] = (
    ("context", "execution_context", "contexts"),
    ("boundary", "boundary_kind", "boundary"),
    ("confidence", "evidence_confidence", "confidence"),
    ("actionability", "actionability_state", "actionabilities"),
    ("plan_state", "plan_state", None),
    ("proof", "cost_proof", "proofs"),
    ("role", "execution_role", "roles"),
)
FACET_FIELDS = tuple(column for _, column, _ in FACETS)

#: What the code alone shows about each cause's cost (``worth.STATIC_COSTS``),
#: apart from ``proof``, which a run can also settle. Counted for the
#: dashboard's scoped facets only, so the agent surface's facets do not grow.
_STATIC_COST_FACET: Facet = ("static_cost", "static_cost", "static_costs")

#: The stored default-queue verdict, grouped beside the facet fields so a
#: scope's facets can be counted inside the scope (:func:`fold_scoped_facets`).
#: Never emitted as a facet of its own.
_QUEUE_FACET: Facet = ("queue", "queue_eligible", "queue_eligible")
SCOPED_GROUP_FIELDS = (*FACET_FIELDS, "static_cost", "queue_eligible")


def sort_keys(sort: str | None) -> SortKeys:
    """The keys for *sort*; an unknown sort reads as rank."""
    return SORTS.get(sort or DEFAULT_SORT, SORTS[DEFAULT_SORT])


def keep(row: Any, params: Any) -> bool:
    """Whether *row* passes every filter *params* sets (a query or a mapping)."""
    return queue_rules.keep(FILTERS, row, params)


def row_sort_key(row: Any, sort: str | None = None) -> tuple[Any, ...]:
    """The sort key for *sort*; an unknown sort reads as rank."""
    return queue_rules.sort_key(sort_keys(sort), row)


def _facet_selection(query: PerformanceQuery) -> dict[str, Any]:
    """What a caller chose, per facet. The default queue states and proof are
    not a choice, so an unfiltered control still shows every value."""
    return {
        "contexts": query.contexts,
        "boundary": query.boundary,
        "confidence": query.confidence,
        "actionabilities": (
            None if query.actionability in (None, ANY) else frozenset({query.actionability})
        ),
        "proofs": None if query.proof in (None, ANY) else frozenset({query.proof}),
        "static_costs": query.static_costs,
        "roles": None if query.role in (None, "all") else frozenset({query.role}),
    }


def _as_counts(folded: dict[str, dict[str, int]]) -> dict[str, list[dict[str, Any]]]:
    return {
        name: [
            {"value": value, "total": total}
            for value, total in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
        ]
        for name, counts in folded.items()
    }


def fold_scoped_facets(
    groups: Iterable[Sequence[Any]], query: PerformanceQuery, *, judged: bool = True
) -> dict[str, list[dict[str, Any]]]:
    """Facets counted inside the query's scope: every filter the store applies
    (the default queue's states, proof, role and stored verdict included)
    narrows every facet but its own, so a facet's values sum to the rows the
    query returns once that facet's own filter is lifted.

    *groups* are ``(*SCOPED_GROUP_FIELDS, count)``. Used by the dashboard;
    the agent surface keeps :func:`fold_facets`.
    """
    # The aggregate is already narrowed to the query's files and area.
    selection = {
        key: value
        for key, value in query.store_filters(judged=judged).items()
        if key not in ("file_paths", "area_prefix")
    }
    folded = queue_rules.fold_facets(
        groups,
        (*FACETS, _STATIC_COST_FACET, _QUEUE_FACET),
        rules=FILTERS,
        selection=selection,
        null=NULL_VALUE,
    )
    folded.pop(_QUEUE_FACET[0], None)
    return _as_counts(folded)


#: The dashboard's three scopes, as the queries that list them: the default
#: queue, every production cause, and everything.
SCOPES: dict[str, dict[str, Any]] = {
    "now": {},
    "production": {"actionability": ANY, "proof": ANY, "role": "all"},
    "all": {"context": "all", "actionability": ANY, "proof": ANY, "role": "all"},
}


_MISSING = object()


def scope_groups(rows: Iterable[Any]) -> list[tuple[Any, ...]]:
    """``(*SCOPED_GROUP_FIELDS, count)`` over opportunity rows held in memory:
    the grouped aggregate ``performance_facet_counts(scoped=True)`` reads off
    the stored table, for :func:`scope_counts` and :func:`fold_scoped_facets`.

    Each row is read by field name and must carry every one of
    :data:`SCOPED_GROUP_FIELDS`; a missing field raises ``KeyError`` rather
    than counting as ``None``.
    """
    counts: dict[tuple[Any, ...], int] = {}
    for row in rows:
        key = tuple(field(row, name, _MISSING) for name in SCOPED_GROUP_FIELDS)
        if _MISSING in key:
            raise KeyError(SCOPED_GROUP_FIELDS[key.index(_MISSING)])
        counts[key] = counts.get(key, 0) + 1
    return [(*key, count) for key, count in counts.items()]


def scope_counts(groups: Iterable[Sequence[Any]], *, judged: bool = True) -> dict[str, int]:
    """How many causes each scope holds before the narrowing filters, from the
    same ``(*SCOPED_GROUP_FIELDS, count)`` groups the scoped facets fold, so
    within whatever file scope and language gate those groups carry."""
    rows = [dict(zip((*SCOPED_GROUP_FIELDS, "count"), group, strict=True)) for group in groups]
    counts: dict[str, int] = {}
    for name, args in SCOPES.items():
        query, _ = parse_query(**args, lift_defaults=True)
        params = {
            k: v
            for k, v in query.store_filters(judged=judged).items()
            if k not in ("file_paths", "area_prefix")
        }
        counts[name] = sum(int(row["count"]) for row in rows if keep(row, params))
    return counts


AREA_LIMIT = 24
"""Areas a response names; the rest are counted in ``more``."""


def area_facet(
    groups: Iterable[Sequence[Any]],
    *,
    base: str | None = None,
    depth: int | None = None,
    limit: int = AREA_LIMIT,
) -> dict[str, Any]:
    """The query's causes by area, with each area's actionability split.

    *groups* are ``(file_path, actionability_state, count)`` over the rows the
    query lists. Areas are directories at *depth* below *base* (chosen by
    :func:`choose_depth` when not given), ranked by plan-ready causes, then
    advisory, then size, so the area worth opening first leads.
    """
    by_file: dict[str, dict[str, int]] = {}
    for file_path, state, count in groups:
        states = by_file.setdefault(file_path, {})
        states[state] = states.get(state, 0) + int(count)
    weights = {path: sum(states.values()) for path, states in by_file.items()}
    root = normalize_area(base)
    chosen = depth if depth is not None and depth > 0 else choose_depth(weights, base=root)
    areas: dict[str, dict[str, int]] = {}
    for path, states in by_file.items():
        split = areas.setdefault(area_at(path, chosen), {})
        for state, count in states.items():
            split[state] = split.get(state, 0) + count
    # Files directly in the base sit in an area equal to it: its own files,
    # which opening again would not narrow.
    ranked = sorted(
        (
            {
                "area": area,
                "total": sum(split.values()),
                "actionability": split,
                **({"own": True} if area == root else {}),
            }
            for area, split in areas.items()
        ),
        key=lambda entry: (
            -entry["actionability"].get("plan_ready", 0),
            -entry["actionability"].get("advisory", 0),
            -entry["total"],
            entry["area"],
        ),
    )
    shown = ranked[: max(limit, 0)]
    return {
        "depth": chosen,
        "items": shown,
        "more": sum(entry["total"] for entry in ranked[len(shown) :]),
        "total": sum(weights.values()),
    }


def fold_facets(
    groups: Iterable[Sequence[Any]], query: PerformanceQuery
) -> dict[str, list[dict[str, Any]]]:
    """Fold ``(*facet fields, count)`` groups into per-value counts, largest
    first, each facet cross-filtered by the query's other selections."""
    folded = queue_rules.fold_facets(
        groups, FACETS, rules=FILTERS, selection=_facet_selection(query), null=NULL_VALUE
    )
    return _as_counts(folded)


def facet_counts(rows: Iterable[Any], query: PerformanceQuery) -> dict[str, list[dict[str, Any]]]:
    """:func:`fold_facets` over opportunity rows in memory, as the store scopes them:
    every open row in the query's files."""
    scope = {"status": "open", "file_paths": query.file_paths}
    return fold_facets(
        ((*(field(row, column) for column in FACET_FIELDS), 1) for row in rows if keep(row, scope)),
        query,
    )


# ---------------------------------------------------------------------------
# Query
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PerformanceQuery:
    """One request for a page of the queue, in canonical terms.

    Built by :func:`parse_query` so both adapters normalize identically and an
    unrecognized value is reported rather than silently read as "no results".
    """

    context: PerformanceContext = DEFAULT_CONTEXT
    boundary: str | None = None
    confidence: str | None = None
    actionability: str | None = None
    proof: str | None = None
    #: One ``worth.STATIC_COSTS`` value; narrows like ``boundary``, so the
    #: default queue keeps its stored verdict.
    static_cost: str | None = None
    role: str | None = None
    view: str = "detail"
    sort: str = DEFAULT_SORT
    file_paths: tuple[str, ...] | None = None
    limit: int = 20
    offset: int = 0
    #: Keep to the stored default-queue verdict whatever else is chosen, so a
    #: state picked inside "worth doing now" stays inside it.
    queue: bool = False
    #: One area (a directory) at any depth; ``None`` is the whole repository.
    area: str | None = None

    @property
    def area_prefix(self) -> str | None:
        return f"{self.area}/" if self.area else None

    @property
    def status(self) -> str:
        return "open"

    @property
    def contexts(self) -> frozenset[str] | None:
        if self.context == "all":
            return None
        alias = _DEPRECATED_CONTEXTS.get(self.context)
        return alias if alias is not None else frozenset({self.context})

    @property
    def default_queue(self) -> bool:
        """Whether the caller named no context, state, proof or role: the
        default queue, read from each cause's stored judgement."""
        return (
            self.context == DEFAULT_CONTEXT
            and self.actionability is None
            and self.proof is None
            and self.role is None
        )

    @property
    def queue_eligible(self) -> bool | None:
        return True if self.default_queue or self.queue else None

    def store_filters(self, *, judged: bool = True) -> dict[str, Any]:
        """The store's filter arguments. On a store whose causes are not all
        judged (``judged=False``), the default queue reads its rule live:
        the default states and proof instead of the stored verdict."""
        live = (self.default_queue or self.queue) and not judged
        return {
            "contexts": self.contexts,
            "boundary": self.boundary,
            "confidence": self.confidence,
            "actionabilities": (self.actionabilities or DEFAULT_ACTIONABILITIES)
            if live
            else self.actionabilities,
            "proofs": (self.proofs or DEFAULT_QUEUE_PROOFS) if live else self.proofs,
            "static_costs": self.static_costs,
            "roles": (self.roles or QUEUE_ROLES) if live else self.roles,
            "queue_eligible": None if live else self.queue_eligible,
            "file_paths": self.file_paths,
            "area_prefix": self.area_prefix,
        }

    @property
    def actionabilities(self) -> frozenset[str] | None:
        """One explicit state; else, under another context, the default
        queue states (plan_ready, advisory). ``None`` for the default queue."""
        if self.default_queue or self.actionability == ANY:
            return None
        if self.actionability is None:
            return DEFAULT_ACTIONABILITIES
        return frozenset({self.actionability})

    @property
    def proofs(self) -> frozenset[str] | None:
        """``unproven`` when asked for; else, under another context or state,
        the proven causes, so every surface lists what the default queue
        counts. ``None`` for the default queue. The ``proof`` facet says how
        many unproven ones sit one filter away."""
        if self.default_queue or self.proof == ANY:
            return None
        if self.proof is None:
            return DEFAULT_QUEUE_PROOFS
        return frozenset({self.proof})

    @property
    def static_costs(self) -> frozenset[str] | None:
        return None if self.static_cost is None else frozenset({self.static_cost})

    @property
    def roles(self) -> frozenset[str] | None:
        """One role when asked for, every role under ``all``; else the roles
        the default queue holds, so startup, CLI, tooling and test loops sit
        one filter away and the ``role`` facet counts them. ``None`` for the
        default queue, whose stored verdict already holds the role rule."""
        if self.default_queue:
            return None
        if self.role is None:
            return QUEUE_ROLES
        return None if self.role == "all" else frozenset({self.role})


def served_position(query: PerformanceQuery, index: int, stored: int) -> int:
    """Row *index*'s 0-based place in the ranked list *query* serves.

    The stored rank counts every cause in the repository, so a filtered list
    numbered by it skips. Another order keeps *stored*: a place by leverage is
    no rank, and a lookup by id has no list.
    """
    return query.offset + index if query.sort == DEFAULT_SORT else stored


def _resolve_context(context: str | None, ignored: dict[str, str]) -> PerformanceContext:
    if not context:
        return DEFAULT_CONTEXT
    if context in CANONICAL_CONTEXTS or context == "all" or context in _DEPRECATED_CONTEXTS:
        return context  # type: ignore[return-value]
    # Named, so the caller learns the value was not understood, then treated
    # as absent like every other unrecognized filter.
    ignored["performance_context"] = (
        f"{context} (accepted: {', '.join((*CANONICAL_CONTEXTS, 'all'))})"
    )
    return DEFAULT_CONTEXT


def parse_query(
    *,
    context: str | None = None,
    boundary: str | None = None,
    confidence: str | None = None,
    actionability: str | None = None,
    proof: str | None = None,
    static_cost: str | None = None,
    role: str | None = None,
    view: str | None = None,
    sort: str | None = None,
    file_paths: tuple[str, ...] | None = None,
    limit: int = 20,
    offset: int = 0,
    queue: bool = False,
    lift_defaults: bool = False,
    area: str | None = None,
) -> tuple[PerformanceQuery, dict[str, str]]:
    """Normalize caller input, reporting anything unrecognized by name.

    An unknown filter value must not read as an empty repository, so it is
    dropped from the query and named in the returned map instead.

    ``lift_defaults`` accepts ``all`` for state and proof, the dashboard's
    scopes; the agent surface leaves it off and keeps its vocabulary.
    """
    ignored: dict[str, str] = {}

    def pick(name: str, value: str | None, allowed: tuple[str, ...]) -> str | None:
        if value is None or value == "":
            return None
        if value in allowed:
            return value
        # Name the vocabulary, so a rejected value is recoverable from the reply.
        ignored[name] = f"{value} (accepted: {', '.join(allowed)})"
        return None

    resolved_context = _resolve_context(context, ignored)
    return (
        PerformanceQuery(
            context=resolved_context,
            boundary=pick("performance_boundary", boundary, BOUNDARIES),
            confidence=pick("performance_confidence", confidence, CONFIDENCES),
            actionability=pick(
                "performance_actionability",
                actionability,
                (*ACTIONABILITIES, ANY) if lift_defaults else ACTIONABILITIES,
            ),
            proof=pick(
                "performance_proof", proof, (*QUEUE_PROOFS, ANY) if lift_defaults else QUEUE_PROOFS
            ),
            static_cost=pick("performance_static_cost", static_cost, STATIC_COSTS),
            role=pick("performance_role", role, ROLES),
            view=pick("performance_view", view, CANONICAL_VIEWS) or "detail",
            sort=pick("performance_sort", sort, CANONICAL_SORTS) or DEFAULT_SORT,
            file_paths=file_paths,
            limit=max(0, limit),
            offset=max(0, offset),
            queue=queue,
            area=normalize_area(area) or None,
        ),
        ignored,
    )


# ---------------------------------------------------------------------------
# Plan link
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PlanLink:
    """Where the plan for one opportunity lives, in both address spaces.

    ``row_id`` resolves through the repository-scoped REST route and
    ``public_id`` through the ``plan_id`` selector on the agent surface. The
    rule that decides *whether* there is a plan is :func:`plan_link`.
    """

    state: str
    row_id: str | None = None
    public_id: str | None = None

    @property
    def reason(self) -> str:
        return PLAN_REASONS[self.state]


def plan_link(row: Any, plan: Any | None, public_id: str | None = None) -> PlanLink:
    """The link for one opportunity row, given its stored plan row (if any)."""
    # The materialized state already distinguishes "no safe plan" from "a
    # strategy exists but this index has no plan row", and it outranks the row:
    # a plan someone decided stays stored after the analysis stops building it.
    state = field(row, "plan_state")
    if plan is None or state != "available":
        return PlanLink(state if state != "available" else "not_persisted")
    return PlanLink("available", row_id=str(field(plan, "id")), public_id=public_id)


def intervention_file(opportunity: PerformanceOpportunity) -> str:
    """The file a reader would open first: the intervention, else the evidence."""
    symbol = opportunity.intervention_symbol
    if symbol:
        return file_of_symbol(symbol)
    return opportunity.evidence[0]["file_path"] if opportunity.evidence else ""


# ---------------------------------------------------------------------------
# Shapes
# ---------------------------------------------------------------------------


EVIDENCE_STATES = ("confirmed", "measured", "counter_evidence", "ran", "not_exercised")
"""Every ``state`` :func:`evidence_mark` returns."""


def evidence_mark(facets: Mapping[str, Any], workloads: Sequence[str]) -> dict[str, Any] | None:
    """What runtime evidence says about one cause, for a person's list, or ``None``.

    ``confirmed`` (``basis`` ``query_count``, ``measured`` or
    ``measured_in_tests``) and ``measured`` (``workload`` names the workload
    that ranks its loop owner, with ``basis`` ``measured_in_tests`` when only a
    unit-test run does) say what the evidence found; the queue puts them first
    (``opportunity_rank.evidence_tier``) unless the cause was only ranked
    against its cold name, which keeps its static place.
    ``counter_evidence``: query counts stayed flat as the items grew. ``ran``:
    query counts reached it and settle nothing. ``not_exercised``: no run
    reached it, and ``workloads`` names the leading workloads that ran; the
    cause stays listed in its static place. With no leading workload and no
    evidence facet there is nothing to say. Ceiling: a function a run sampled
    too rarely to rank reads as not exercised; the run's own counts would
    tell the two apart.
    """
    state = evidence_state(facets)
    if state == "confirmed":
        return {"state": state, "basis": facets["confirmed"]}
    if state in ("counter_evidence", "ran"):
        return {"state": state, "basis": "query_count"}
    if state == "measured":
        if facets.get("measured"):
            return {"state": state, "workload": facets["measured"]}
        return {
            "state": state,
            "basis": "measured_in_tests",
            "workload": facets["measured_in_tests"],
        }
    if workloads:
        return {"state": "not_exercised", "workloads": list(workloads)}
    return None


def serialize(
    row: Any,
    link: PlanLink,
    *,
    summary: bool = False,
    decisions: bool = False,
    workloads: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Rebuild the canonical opportunity payload from row plus details.

    Columns carry what a query filters or orders on and ``details_json``
    carries the rest, so no fact is stored twice and nothing here computes
    a value the writer already decided.

    ``decisions`` adds the fix, gain and effort to a ``summary`` row, for a
    list a person acts on from (the dashboard queue). The agent surface keeps
    its summary shape, so its responses do not grow.

    ``rank_position`` is the stored rank; a list serves
    :func:`served_position` in its place.

    ``workloads`` (the leading workloads the stored causes were judged
    against, ``None`` for a caller that shows no evidence) adds ``runtime_evidence``,
    the :func:`evidence_mark`, when it has something to say.
    """
    details = detail_map(row)
    payload = {
        "opportunity_id": field(row, "opportunity_id"),
        "performance_model_version": field(row, "performance_model_version"),
        "biomarker_type": field(row, "biomarker_type"),
        "biomarker_types": details.get("biomarker_types", []),
        "boundary_kind": field(row, "boundary_kind"),
        "execution_context": field(row, "execution_context"),
        "terminal_sink": field(row, "terminal_sink"),
        "intervention_symbol": field(row, "intervention_symbol"),
        "intervention_kind": details.get("intervention_kind"),
        "file_path": field(row, "file_path"),
        "affected_call_sites_total": field(row, "affected_call_sites_total"),
        "affected_files_total": field(row, "affected_files_total"),
        "observations_total": field(row, "observations_total"),
        "confidence": field(row, "evidence_confidence"),
        "actionability_state": field(row, "actionability_state"),
        "rank_score": field(row, "rank_score"),
        "rank_position": field(row, "rank_position"),
        "why_ranked": details.get("why_ranked", []),
        # An older store has no per-group answer; its marker gives the old one.
        "may_lead": details.get(
            "may_lead", field(row, "biomarker_type") not in NON_LEADING_MARKERS
        ),
        "plan_id": link.row_id,
        "plan_reference": link.public_id,
        "plan_status": link.state,
        "plan_reason": link.reason,
        # Why it can wait; the stored rank already orders by loop size.
        "lower_priority": LOW_PRIORITY_LABEL.get(perf_low_priority(row) or ""),
    }
    if to_investigate(payload["biomarker_type"], payload["actionability_state"], details):
        # Only on such a row, so every other row reads as before.
        payload["investigate"] = True
    if workloads is not None and (
        mark := evidence_mark(details.get("facets") or {}, workloads)
    ):
        # Not ``evidence``: that key is the raw observations a list may add.
        payload["runtime_evidence"] = mark
    if summary:
        return {**payload, **_decision_fields(row, details)} if decisions else payload
    return {**payload, **_decision_fields(row, details), **_detail_fields(row, details)}


def _decision_fields(row: Any, details: dict[str, Any]) -> dict[str, Any]:
    """What a row needs to be acted on from a list: the fix, its gain and its
    effort. Always on the detail view; on a summary row only when asked."""
    fix_strategy = field(row, "fix_strategy")
    plan = details.get("plan") or {}
    return {
        "gain_text": ALREADY_BATCHED
        if details.get("actionability_reason") == "loop_already_chunked"
        else gain_text(row, details.get("facets") or {}),
        "fix": None
        if fix_strategy is None
        else {
            "strategy": fix_strategy,
            "safety": field(row, "fix_safety"),
            "rationale": details.get("fix_rationale") or "",
            **({"api": details["fix_api"]} if details.get("fix_api") else {}),
        },
        **(
            {
                "plan_economics": {
                    key: plan.get(key) for key in ("effort_bucket", "benefit", "cost", "risk")
                }
            }
            if plan
            else {}
        ),
    }


def _detail_fields(row: Any, details: dict[str, Any]) -> dict[str, Any]:
    """What the ``detail`` view adds to the summary payload."""
    return {
        "terminal_sinks": details.get("terminal_sinks", []),
        "shared_path_suffix": details.get("shared_path_suffix", []),
        "resource_fingerprints": details.get("resource_fingerprints", []),
        "reliable_entry_reachability": details.get("reliable_entry_reachability"),
        "provenance": details.get("provenance"),
        "facets": details.get("facets", {}),
        "actionability_reason": details.get("actionability_reason"),
        "prerequisites": details.get("prerequisites", []),
        "rank_factors": details.get("rank_factors", {}),
        "siblings": details.get("siblings", []),
        **plan_brief(details.get("plan")),
    }


#: The gain of a loop that already walks its rows in batches.
ALREADY_BATCHED = "none: the loop already makes one call per batch"


def gain_text(row: Any, facets: dict[str, Any]) -> str:
    """What fixing this cause buys, in the words the Fix-first item uses."""
    _problem, gain = perf_cost(
        "",
        field(row, "biomarker_type"),
        field(row, "boundary_kind"),
        facets.get("amplification"),
        facets.get("loop_magnitude"),
    )
    return gain


def plan_brief(plan: dict[str, Any] | None) -> dict[str, Any]:
    """The stored plan's validation and steps, or nothing on an older store.
    Its economics ride on every view (``_decision_fields``)."""
    if not plan:
        return {}
    validation = plan.get("validation") or {}
    keys = ("basis", "via", "total", "tests", "reasons", "commands", "prerequisite")
    return {
        "validation": {key: validation.get(key) for key in keys},
        "plan_steps": plan.get("steps", []),
    }


def summary_payload(row: Any | None) -> dict[str, Any]:
    """The canonical rollup for one stored summary row, or its absence.

    A missing row means this index has never materialized the analysis, which
    is a different answer from an empty one and must not read as a clean
    repository.
    """
    if row is None:
        return dict(SUMMARY_UNAVAILABLE)
    payload = json_field(row, "summary_json", {})
    if not isinstance(payload, dict):
        payload = {}
    materialized = field(row, "performance_model_version")
    stale = materialized != PERFORMANCE_MODEL_VERSION
    return {
        "status": "stale_model" if stale else "current",
        "performance_model_version": PERFORMANCE_MODEL_VERSION,
        "materialized_model_version": materialized,
        "analyzed_commit": field(row, "analyzed_commit"),
        "total": field(row, "opportunities_total"),
        "actionability": payload.get("actionability", {}),
        "context": payload.get("context", {}),
        "boundary": payload.get("boundary", {}),
        "proof": payload.get("proof", {}),
        "with_plan_total": payload.get("with_plan_total", 0),
        **({"default_queue": payload["default_queue"]} if "default_queue" in payload else {}),
        **(
            {"refresh_required": True, "detail": "Run repowise update to rescore."}
            if stale
            else {}
        ),
    }


def rescope_summary(
    base: dict[str, Any], groups: Iterable[Sequence[Any]], contexts: frozenset[str]
) -> dict[str, Any]:
    """Recount one stored rollup over *contexts*, from the facet aggregate.

    The same grouped counts the filter control is drawn from, summed a second
    way. Deriving the scoped headline here keeps one materialized row as the
    only stored rollup: a per-context rollup would be four more rows to write,
    version and keep honest for a number two sums recover exactly.
    """
    actionability: dict[str, int] = {}
    context: dict[str, int] = {}
    boundary: dict[str, int] = {}
    proof: dict[str, int] = {}
    total = 0
    with_plan = 0
    for group in groups:
        execution_context, boundary_kind, _confidence, state, plan_state, cost, _role, count = group
        if execution_context not in contexts:
            continue
        total += count
        actionability[state] = actionability.get(state, 0) + count
        context[execution_context] = context.get(execution_context, 0) + count
        key = boundary_kind or NULL_VALUE
        boundary[key] = boundary.get(key, 0) + count
        proof[cost] = proof.get(cost, 0) + count
        if plan_state == "available":
            with_plan += count
    return {
        **base,
        "total": total,
        "actionability": actionability,
        "context": context,
        "boundary": boundary,
        "proof": proof,
        "with_plan_total": with_plan,
    }


def unresolved_detail(state: dict[str, Any]) -> str:
    """Why an opportunity id did not resolve, from its ``model_state``."""
    if state["state"] == "stale_model":
        return (
            "That id was minted by performance model "
            f"{state['requested_model_version']}; this index is on model "
            f"{state['performance_model_version']}. Membership differs between "
            "models, so the id is not translated. Run repowise update to rescore."
        )
    if state["state"] == "unrecognized":
        return "That is not a performance opportunity id."
    return "No open or resolved opportunity in this repository carries that id."


def evidence_payload(row: Any) -> dict[str, Any]:
    """One public evidence entry, addressed by the finding's public id.

    The stored id when there is one, the same kernel recomputed when a store
    predates the column, and never the storage row id.
    """
    details = detail_map(row)
    return {
        "finding_id": field(row, "public_id") or finding_public_id(row),
        "file_path": field(row, "file_path"),
        "biomarker_type": field(row, "biomarker_type") or "",
        "function_name": field(row, "function_name"),
        "line_start": field(row, "line_start"),
        "line_end": field(row, "line_end"),
        "reason": field(row, "reason"),
        "path": list(details.get("path", ())),
        "provenance": details.get("resolution_basis", "direct"),
    }


__all__ = [
    "ACTIONABILITIES",
    "AREA_LIMIT",
    "BOUNDARIES",
    "CANONICAL_CONTEXTS",
    "CANONICAL_SORTS",
    "CANONICAL_VIEWS",
    "CONFIDENCES",
    "DEFAULT_ACTIONABILITIES",
    "DEFAULT_CONTEXT",
    "DEFAULT_SORT",
    "EVIDENCE_STATES",
    "FACETS",
    "FACET_FIELDS",
    "FILTERS",
    "PLAN_REASONS",
    "ROLES",
    "SCOPES",
    "SORTS",
    "SUMMARY_UNAVAILABLE",
    "PerformanceContext",
    "PerformanceQuery",
    "PlanLink",
    "area_facet",
    "evidence_mark",
    "evidence_payload",
    "facet_counts",
    "fold_facets",
    "fold_scoped_facets",
    "gain_text",
    "intervention_file",
    "keep",
    "parse_query",
    "plan_brief",
    "plan_link",
    "rescope_summary",
    "row_sort_key",
    "scope_counts",
    "scope_groups",
    "serialize",
    "served_position",
    "sort_keys",
    "summary_payload",
    "unresolved_detail",
]
