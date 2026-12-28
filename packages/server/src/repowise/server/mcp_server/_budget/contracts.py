"""Product response budgets enforced at the final MCP result boundary.

Tools decide which evidence is cheapest to lose, but accounting, omission
storage, tier selection, and the final-size check live here. The middleware
calls :func:`enforce_response_budget` after trust metadata and float
quantisation have produced the object the MCP client will receive.
"""

from __future__ import annotations

import copy
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from repowise.server.mcp_server._budget.budgeter import (
    FIT_HEADROOM_CHARS,
    effective_char_budget,
    fit_to_budget,
    response_chars,
    shed_stem,
    truncate_to_budget,
)
from repowise.server.mcp_server._budget.collector import OmissionCollector
from repowise.server.mcp_server._budget.hooks import run_post_enforce, run_post_shed
from repowise.server.mcp_server._meta import collapse_omission, full_meta

DEFAULT_RESPONSE_CHARS = 24_000
EXPANDED_RESPONSE_CHARS = 32_000
_FINAL_HEADROOM_CHARS = 1_200

#: Floor for a long text field the guard trims in place. Below this the excerpt
#: stops being worth reading and the omission ref is the whole answer.
_MIN_KEPT_TEXT_CHARS = 800
#: Room left for the omission marker that replaces a trimmed text tail.
_MARKER_RESERVE_CHARS = 200


@dataclass(frozen=True)
class ResponseBudgetContract:
    """One tool's priority projection under the shared response budget."""

    strategy: Literal["blocks", "targets"]
    shed_order: tuple[str, ...] = ()
    expansion_argument: str | None = "include"
    protected: tuple[str, ...] = ()
    #: Counts this tool derives by walking the indexed graph, named in
    #: ``_meta.floor`` when present. An edge the index failed to resolve is
    #: uncounted rather than proven absent, so the count is a lower bound.
    #: A ``<field>_total`` name here is also read as a reduction total.
    floor_fields: tuple[str, ...] = ()
    #: ``(request token, shed-order keys)``. The token is an ``include`` value
    #: or an argument whose presence is itself the request. Keys named here
    #: shed last and trim to :func:`entitled_floor`; the ceiling still wins, so
    #: this is priority, not immunity. A floor that cannot fit drops the
    #: entitlement for that call (:func:`_entitlement_that_fits`). Declaring
    #: nothing keeps a tool's existing behaviour.
    requested_projections: tuple[tuple[str, tuple[str, ...]], ...] = ()


#: Arguments whose presence asks for the projection that answers them.
_IMPLICIT_REQUEST_ARGUMENTS = ("query", "id", "reference", "changed_files", "targets")


#: Every lane ``get_why`` answers a question about code with, across its modes:
#: the decision records and their queue, the origin story, and the rationale,
#: documentation and archaeology the ungoverned branch falls back to. Only the
#: stems matter, because :func:`_requested_shed_keys` collapses these to stems
#: and :func:`_prioritised_shed_order` re-derives the trim-before-drop order
#: from the shed order itself.
_WHY_ANSWER_PROJECTION = (
    "decisions[]",
    "candidates[]",
    "history[]",
    "related_documentation[]",
    "code_rationale[]",
    "episodes[]",
    "git_archaeology.file_commits[]",
    "git_archaeology.cross_references[]",
    "git_archaeology.git_log[]",
    "origin_story",
)


#: What a tool gets when it declares no priority of its own. An empty shed
#: order leaves the ordinary pass a no-op; the final size guard is what this
#: buys. Declining to rank your evidence has the guard rank it, and is never a
#: choice to be delivered unbounded.
_DEFAULT_CONTRACT = ResponseBudgetContract("blocks")

_CONTRACTS: dict[str, ResponseBudgetContract] = {
    "get_context": ResponseBudgetContract(
        "targets",
        protected=("targets",),
        floor_fields=("callers_total",),
    ),
    "get_risk": ResponseBudgetContract(
        "blocks",
        (
            "global_hotspots",
            "pr_blast_radius",
            "directive.test_recommendations[]",
            "directive.tests_to_run[]",
            "directive.tests_to_update[]",
            "directive.may_break[]",
            "directive.next_calls[]",
            "targets[]",
        ),
        protected=("directive", "targets"),
        floor_fields=(
            "dependents_count",
            "dependents_total",
            "impact_surface_total",
            "co_change_partners_total",
        ),
        requested_projections=(
            (
                # The cards are the changed files, so they outlive the blast
                # block, which stays first to go even when asked for.
                "changed_files",
                (
                    "directive.test_recommendations[]",
                    "directive.tests_to_run[]",
                    "directive.tests_to_update[]",
                    "directive.may_break[]",
                    "directive.next_calls[]",
                    "targets[]",
                ),
            ),
            # targets is required, so it is always asked for. Without this the
            # deferred PR blocks jump ahead of it and the rows the caller
            # named become the first thing trimmed.
            ("targets", ("targets[]",)),
        ),
    ),
    "get_change_risk": ResponseBudgetContract(
        "blocks",
        (
            # Cheapest loss first. Diff-shape context and history go before the
            # delta and the tests, so what to do survives what the diff weighs.
            "exclude_patterns",
            "independent_changes",
            "diff_shape",
            "fix_history.overlap.files[]",
            "fix_history.overlap",
            "fix_history.files[]",
            "fix_history.files",
            "fix_history",
            "branch_overlap",
            "cross_repo",
            "in_repo_breaks",
            "measured.functions[]",
            "measured",
            # Each row keeps its totals.
            "health_delta.changed_symbols[].callers",
            "patch_coverage.files[]",
            "patch_coverage",
            "impacted_tests",
            "health_delta.skipped",
            "health_delta.files[]",
            "health_delta.top_findings[]",
            # A requested checklist sheds its rows' detail lists, then their
            # details, before the block itself: every row keeps its verdict.
            "evidence.items[].details[]",
            "evidence.items[].details",
            "evidence",
        ),
        protected=(
            "directive",
            "health_delta",
            "classification",
            "risk_percentile",
        ),
        # Present only when asked for, and then it is the answer.
        requested_projections=(
            ("evidence", ("evidence", "evidence.items[].details[]", "evidence.items[].details")),
        ),
    ),
    "get_answer": ResponseBudgetContract(
        "blocks",
        (
            # First: pointers to definitions are worth less than the evidence.
            "anchors",
            "episodes",
            "flow_path",
            "retrieval[]",
            "retrieval",
            "code_rationale",
            "quotes[]",
            "quotes",
            "symbol_bodies[]",
            "symbol_bodies",
            "best_guesses[]",
            "best_guesses",
            "candidates[]",
            "candidates",
            "fallback_targets[]",
            "fallback_targets",
            # Last: a bare path is the fewest bytes per file worth opening.
            "candidate_files[]",
            "candidate_files",
        ),
        expansion_argument="include",
        # ``measured`` and ``errors`` are at most three rows or groups the
        # protected ``answer`` names; the ``identifiers_*`` pair is bounded where
        # it is built.
        protected=(
            "answer",
            "confidence",
            "citations",
            "next_action_hint",
            "degraded",
            "measured",
            "errors",
            "identifiers_elsewhere",
            "identifiers_not_found",
        ),
        requested_projections=(
            (
                "evidence",
                (
                    "retrieval[]",
                    "retrieval",
                    "symbol_bodies[]",
                    "symbol_bodies",
                    "quotes[]",
                    "quotes",
                    "code_rationale",
                ),
            ),
        ),
    ),
    # Whole-block drops served 0 of 50 pages, 0 of 12 episodes and 0 of 58
    # mined rationale comments across the two modes. Trimming runs to
    # exhaustion before anything is dropped.
    #
    # origin_story and git_archaeology are path mode's; related_documentation is
    # search mode's; code_rationale is set by both.
    "get_why": ResponseBudgetContract(
        "blocks",
        (
            # Titles the decisions lane already carries.
            "origin_story.linked_decisions",
            # Every tail trimmed before any lane is dropped, cheapest loss
            # first. Episodes last here; the path fitter sheds them first for a
            # different reason, documented on _fit_path_response.
            # Candidates before accepted decisions: a candidate is a review
            # request, so losing one to the budget costs the reader nothing
            # they were meant to act on now.
            "history[]",
            "candidates[]",
            "decisions[]",
            "git_archaeology.file_commits[]",
            "git_archaeology.cross_references[]",
            "git_archaeology.git_log[]",
            "related_documentation[]",
            "code_rationale[]",
            "episodes[]",
            # Whole-block drops, only once trimming has run out.
            "git_archaeology.file_commits",
            "git_archaeology.cross_references",
            "git_archaeology.git_log",
            "related_documentation",
            "code_rationale",
            "history",
            "candidates",
            "origin_story",
        ),
        requested_projections=(
            # A query is a question or a path, and targets with no query is
            # path mode too — a single target is path mode outright. All three
            # get the same entitlement, because the same call answered through
            # a different argument is the same answer. Naming a lane the mode
            # did not emit costs the other modes nothing: deferring an absent
            # key sheds nothing.
            ("query", _WHY_ANSWER_PROJECTION),
            ("targets", _WHY_ANSWER_PROJECTION),
            ("id", ("decisions[]",)),
            ("reference", ("decisions[]",)),
        ),
        expansion_argument=None,
        protected=(
            "mode",
            "query",
            "path",
            "paths",
            "target_context",
            "alignment",
            "answer_basis",
            # Once a session: shedding it would spend the offer unseen.
            "seed",
        ),
    ),
    "get_overview": ResponseBudgetContract(
        "blocks",
        (
            "cross_repo_topology",
            "tool_surface.opt_in",
            "tool_surface.tools[]",
            "tool_surface.recipes[]",
            "guided_tour_hint",
            "guided_tour",
            "reading_order_hint",
            "reading_order",
            "community_summary",
            "knowledge_map",
            "key_decisions",
            "outline_hint",
            # Trim the sections before dropping the block: shed as one unit it
            # served 0 of 40 while 73% of the budget went unspent.
            "outline.sections[]",
            "outline",
            # Built at three rows a horizon. The quarter trims first, since the
            # week is the nearer ask, and the totals stay until the whole block
            # goes.
            "next_actions.quarter.actions[]",
            "next_actions.week.actions[]",
            "next_actions_reason",
            "next_actions",
            "tool_surface",
            "repos[]",
            "key_modules[]",
            "content_md",
        ),
        protected=("title", "architecture", "entry_points"),
        requested_projections=(
            ("outline", ("outline.sections[]", "outline", "outline_hint")),
            ("tour", ("guided_tour", "guided_tour_hint", "reading_order", "reading_order_hint")),
            ("decisions", ("key_decisions",)),
            ("graph", ("community_summary",)),
            ("ownership", ("knowledge_map",)),
            ("content", ("content_md",)),
            (
                "tools",
                (
                    "tool_surface.opt_in",
                    "tool_surface.tools[]",
                    "tool_surface.recipes[]",
                    "tool_surface",
                ),
            ),
            ("actions", ("next_actions.quarter.actions[]",)),
        ),
    ),
    "get_health": ResponseBudgetContract(
        "blocks",
        (
            "suggestion_legend",
            "coverage.files[]",
            "trend.recent[]",
            "trend.alerts[]",
            "churn_complexity[]",
            "untested_complexity[]",
            "doc_drift.findings[]",
            "performance_measured.in_tests[]",
            "performance_measured.benchmarks[]",
            "test_findings[]",
            "top_findings[]",
            "findings[]",
            "worst_files[]",
            "modules[]",
            "trends[]",
            "metrics[]",
            "refactoring_plans[]",
            "refactoring_opportunities[]",
            "refactoring_summary",
            "performance_opportunities[]",
            "performance_summary",
            # A run's covering function goes before any measured row it sits beside.
            "performance_measured.runs[].covering",
            "performance_measured.routes[]",
            "performance_measured.statements[]",
            "performance_measured.rows[]",
            "high_leverage_files[]",
            "secondary_rankings",
            # A named page holds up to 25 items; its tail goes last of all.
            "fix_first.items[]",
        ),
        protected=(
            "mode",
            # The one lead: shedding the block would leave the dashboard with
            # nothing to do. Bounded by construction (five compact items, or
            # one named page), and only its page's tail is ever trimmed.
            "fix_first",
            "fix_id",
            "opportunity_id",
            "model_state",
            "targets",
            "unresolved",
            "known_modules",
            "kpis",
            "distribution",
            "gap_analysis",
        ),
        # The drift block exists only when it was asked for, so its place in the
        # shed order above would otherwise guarantee that the one caller who
        # wants it is the one who loses it first. Declared for this key alone;
        # every other block keeps the behaviour it has. Only the inner list is
        # named, as ``coverage.files[]`` is: the block itself is not a shed-order
        # key, and naming one the order lacks is an entry that does nothing.
        #
        # Declaring anything here makes ``_requested_shed_keys`` run on every
        # call, which folds ``targets`` into the asked-for set through
        # ``_IMPLICIT_REQUEST_ARGUMENTS``. Inert while no token below is named
        # ``targets`` --- but adding one would silently entitle every targeted
        # call, which is not what a projection declaration looks like it does.
        requested_projections=(("doc_drift", ("doc_drift.findings[]",)),),
    ),
    # The tool caps source at 600 *lines*, and 600 lines of dense code measured
    # 79k chars — far past the ceiling that line cap was sized against. Callee
    # bodies are context for the root symbol, so they go first. ``source`` is
    # protected so the guard trims it to what fits rather than dropping it: a
    # symbol read with no body is a wasted call even with a recoverable ref.
    # ``content`` is an omission restore's body, protected for the same reason.
    "get_symbol": ResponseBudgetContract(
        "blocks",
        ("callee_bodies.callees[]", "candidates[]"),
        expansion_argument=None,
        protected=(
            "source",
            "content",
            "symbol_id",
            "file",
            "name",
            "qualified_name",
            "signature",
            "kind",
            "start_line",
            "end_line",
            "verified",
            "continuation",
            "continuation_reference",
            "members",
            "error",
        ),
    ),
    # Same order the tool used, enforced where the size is rechecked after the
    # trust envelope: its own pass reserved 400 chars for a collector and the
    # metadata that followed added roughly 2.6k.
    "search_codebase": ResponseBudgetContract(
        "blocks",
        ("candidates[]", "candidates", "results[]"),
        expansion_argument=None,
        protected=("results", "mode", "exact_match"),
    ),
    "get_dead_code": ResponseBudgetContract(
        "blocks",
        # Same order the tool used for its own pass, then the ranked tiers
        # themselves, least-confident first.
        (
            "impact",
            "by_directory",
            "by_owner",
            "tiers.low.findings[]",
            "tiers.medium.findings[]",
            "tiers.high.findings[]",
        ),
        expansion_argument=None,
        protected=("summary", "tiers", "workspace", "error", "finding", "resolved"),
    ),
    # One ranked list. ``total_entry_points`` is derived before shedding, so
    # the count stays exact.
    "get_execution_flows": ResponseBudgetContract(
        "blocks",
        ("flows[]",),
        expansion_argument=None,
        protected=("total_entry_points",),
    ),
    "get_dependency_path": ResponseBudgetContract(
        "blocks",
        (
            "visual_context.shared_neighbors",
            "visual_context.bridge_suggestions",
            "visual_context.nearest_common_ancestors",
            "visual_context",
        ),
        expansion_argument=None,
        protected=("distance", "explanation"),
    ),
    # These three cap their one list at 25 rows by construction and measured
    # under 1.4k. They publish integer ``*_truncated`` counts of their own,
    # which a shed order would overwrite with a bool, so they declare none and
    # ride the size guard.
    "get_architecture": ResponseBudgetContract(
        "blocks",
        ("role_breakdown",),
        expansion_argument=None,
        protected=(
            "summary",
            "architecture_type",
            "score",
            "score_coverage",
            "core_members",
            "evidence",
            "error",
        ),
    ),
    "get_conformance": ResponseBudgetContract(
        "blocks",
        expansion_argument=None,
        protected=(
            "summary",
            "violation_count",
            "cycle_count",
            "total_cycles",
            "total_capped",
            "cycles_determined",
            "error",
        ),
    ),
    "get_blast_radius": ResponseBudgetContract(
        "blocks",
        ("impact_score_semantics",),
        expansion_argument=None,
        protected=(
            "summary",
            "targets",
            "total_impacted",
            "unresolved_targets",
            "undetermined_targets",
        ),
    ),
    "list_repos": ResponseBudgetContract(
        "blocks",
        ("repos[]",),
        expansion_argument=None,
        protected=("workspace", "workspace_root", "default_repo"),
    ),
    # No shed order: the enabled path returns generated code whose shape we
    # have not measured, and ranking blocks we have not seen would be a guess.
    # It rides the final size guard until someone measures it.
    "generate_refactoring_code": ResponseBudgetContract(
        "blocks",
        expansion_argument=None,
        protected=("suggestion_id", "resolved", "error"),
    ),
    # Same shape as generate_refactoring_code: a small fixed write response
    # whose fields are all load-bearing. No shed order — nothing to rank.
    "set_finding_status": ResponseBudgetContract(
        "blocks",
        expansion_argument=None,
        protected=(
            "id",
            "public_id",
            "status",
            "status_reason",
            "status_changed_at",
            "note",
        ),
    ),
}


def response_budget_shed_order(tool: str) -> tuple[str, ...]:
    """Return a tool's shared shed order for compatibility projections."""
    contract = _CONTRACTS.get(tool)
    return contract.shed_order if contract is not None else ()


def _call_uses_expansion(
    contract: ResponseBudgetContract,
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> bool:
    if contract.expansion_argument is None:
        return False
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return bool(kwargs.get(contract.expansion_argument))
    return bool(bound.arguments.get(contract.expansion_argument))


def _include_tokens(value: Any) -> set[str]:
    """Normalise an ``include`` argument to a set of tokens.

    This layer sits outside the failure shield, so anything the caller can
    send has to come back as a set rather than an exception.
    """
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {str(token) for token in value}
    return set()


def _requested_shed_keys(
    contract: ResponseBudgetContract,
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> frozenset[str]:
    """Shed-order stems this particular call asked for."""
    if not contract.requested_projections:
        return frozenset()
    try:
        bound = dict(signature.bind_partial(*args, **kwargs).arguments)
    except TypeError:
        bound = dict(kwargs)

    asked = _include_tokens(bound.get("include"))
    asked.update(name for name in _IMPLICIT_REQUEST_ARGUMENTS if bound.get(name))

    keys: set[str] = set()
    for token, paths in contract.requested_projections:
        if token in asked:
            keys.update(shed_stem(path) for path in paths)
    return frozenset(keys)


def _prioritised_shed_order(order: tuple[str, ...], requested: frozenset[str]) -> tuple[str, ...]:
    """Move what the caller asked for to the back of the shed order.

    Within that tail every trimmable key runs before any whole-block drop, so
    two requested blocks cannot end with one trimmed to its floor and the
    other dropped entirely. Relative order is otherwise preserved.
    """
    if not requested:
        return order
    deferred = tuple(key for key in order if shed_stem(key) in requested)
    if not deferred:
        return order
    kept = tuple(key for key in order if shed_stem(key) not in requested)
    trimmable = tuple(key for key in deferred if key.endswith("[]"))
    whole = tuple(key for key in deferred if not key.endswith("[]"))
    return kept + trimmable + whole


def _values_at(response: dict[str, Any], stem: str) -> list[Any]:
    """The non-empty values *stem* names: ``"a.b"`` one, ``"a.rows[].f"`` one per row."""
    path, _, field = stem.partition("[].")
    node: Any = response
    for part in path.split("."):
        node = node.get(part) if isinstance(node, dict) else None
    found = (
        [row.get(field) for row in node if isinstance(row, dict)]
        if field and isinstance(node, list)
        else []
        if field
        else [node]
    )
    return [value for value in found if value]


def _trial_fit(
    result: dict[str, Any],
    contract: ResponseBudgetContract,
    requested: frozenset[str],
    limit: int,
    tool: str,
    repo_root: str | Path | None,
) -> dict[str, Any] | None:
    """The block pass on a copy of *result*, with *requested* entitled.

    ``None`` when *result* holds a value that cannot be copied.
    """
    try:
        trial = copy.deepcopy(result)
    except (TypeError, copy.Error, RecursionError):
        return None
    fit_to_budget(
        trial,
        _prioritised_shed_order(contract.shed_order, requested),
        # Never attached, so nothing the trial drops reaches the store.
        OmissionCollector(tool, repo_root=repo_root),
        char_budget=limit,
        headroom=0,
        record_counts=True,
        entitled=requested,
    )
    return trial


def _entitlement_that_fits(
    result: dict[str, Any],
    contract: ResponseBudgetContract,
    requested: frozenset[str],
    limit: int,
    tool: str,
    repo_root: str | Path | None,
    size: int,
) -> frozenset[str]:
    """*requested*, or nothing when its floors cannot fit and asking costs rows.

    A requested collection sheds last, so it is reached only once everything
    unrequested is gone. When even its floor does not fit, it is dropped whole
    and the response keeps neither it nor what was shed to make room. If the
    unrequested pass then serves at least as much of everything requested,
    and more of something, the call is budgeted that way: the block trims to
    what fits in its normal place. Trials on copies decide, so a call whose requested
    collections all survive is budgeted exactly as before.
    """
    floors = [stem for stem in requested if f"{stem}[]" in contract.shed_order]
    if not floors or size <= limit:
        return requested
    asked = _trial_fit(result, contract, requested, limit, tool, repo_root)
    if asked is None or all(
        len(_values_at(asked, stem)) >= len(_values_at(result, stem)) for stem in floors
    ):
        return requested
    plain = _trial_fit(result, contract, frozenset(), limit, tool, repo_root)
    if plain is None:
        return requested

    def served(response: dict[str, Any], stem: str) -> int:
        return sum(
            len(value) if isinstance(value, (list, dict)) else 1
            for value in _values_at(response, stem)
        )

    gains = [served(plain, stem) - served(asked, stem) for stem in requested]
    if min(gains) >= 0 and max(gains) > 0:
        return frozenset()
    return requested


def _stamp_accounting(result: dict[str, Any], *, limit: int, tier: str) -> None:
    meta = result.setdefault("_meta", {})
    budget = meta.setdefault("response_budget", {})
    budget.update({"limit_chars": limit, "tier": tier, "serialized_chars": 0})
    for _ in range(3):
        measured = response_chars(result)
        if budget["serialized_chars"] == measured:
            break
        budget["serialized_chars"] = measured


def _stamp_completeness(result: dict[str, Any], contract: ResponseBudgetContract) -> None:
    """Roll the per-collection reduction counts up into one ``_meta`` block.

    Every reducing pass already leaves ``<field>_total`` beside
    ``<field>_emitted`` and a ``<field>_reduced_reason``, and reading them
    takes a caller a walk of the whole response. The sum spans every counted
    collection, so it says how much of what this call was going to return
    survived, not what share of the repository the caller now holds: a tool's
    own result limit applies before any of these counters exist.
    """
    shown = 0
    total = 0
    counted = False
    dropped_by_reason: dict[str, int] = {}
    floors: set[str] = set()
    wanted = set(contract.floor_fields)

    def record(field_total: int, emitted: int, reason: Any) -> None:
        nonlocal shown, total, counted
        counted = True
        total += field_total
        shown += emitted
        if isinstance(reason, str):
            dropped_by_reason[reason] = dropped_by_reason.get(reason, 0) + max(
                0, field_total - emitted
            )

    def visit(node: dict[str, Any]) -> None:
        for key, value in node.items():
            if key in wanted and isinstance(value, int) and not isinstance(value, bool):
                floors.add(key)
            if isinstance(value, dict):
                visit(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        visit(item)
            elif key.endswith("_total") and isinstance(value, int):
                stem = key[: -len("_total")]
                emitted = node.get(f"{stem}_emitted")
                if isinstance(emitted, int):
                    record(value, emitted, node.get(f"{stem}_reduced_reason"))

    visit({key: value for key, value in result.items() if key != "_meta"})

    meta = result.setdefault("_meta", {})
    # A block dropped whole is recorded here instead of as sibling counts.
    for row in meta.get("reductions") or []:
        if isinstance(row, dict) and isinstance(row.get("total"), int):
            record(row["total"], int(row.get("emitted") or 0), row.get("reason"))

    completeness: dict[str, Any] = {"capped": shown < total or bool(result.get("truncated"))}
    # "0 of 0" is a collection that had nothing to reduce, and reads as
    # nothing served.
    if counted and total:
        completeness["shown"] = shown
        completeness["total"] = total
    if completeness["capped"] and dropped_by_reason:
        # Whichever pass dropped the most rows is the one worth acting on.
        completeness["reason"] = max(dropped_by_reason.items(), key=lambda row: row[1])[0]
    meta["completeness"] = completeness
    if floors:
        meta["floor"] = sorted(floors)


def _slim_accounting(result: dict[str, Any], *, limit: int, tier: str, trimmed: bool) -> None:
    """Keep the accounting blocks only where they carry news.

    ``completeness`` stays when something was capped and ``response_budget``
    when enforcement shed something or failed; otherwise both restate that the
    whole answer arrived, on every call.
    """
    meta = result["_meta"]
    if not meta.get("completeness", {}).get("capped"):
        meta.pop("completeness", None)
    if trimmed or "enforcement_error" in meta.get("response_budget", {}):
        _stamp_accounting(result, limit=limit, tier=tier)
    else:
        meta.pop("response_budget", None)


async def resolve_response_budget_repo_root(
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> str | Path | None:
    """Resolve the selected repository so omission refs round-trip by alias."""
    try:
        bound = signature.bind_partial(*args, **kwargs)
        repo = bound.arguments.get("repo")
        if repo == "all":
            from repowise.server.mcp_server import _state

            return getattr(_state, "_workspace_root", None) or _state.served_path()
        from repowise.server.mcp_server import _checkout
        from repowise.server.mcp_server._helpers import _resolve_repo_context

        # Its own call slot: this lookup must not stamp served_checkout or the
        # default-repo note on a response the tool may answer about another repo.
        token = _checkout.open_call()
        try:
            return (await _resolve_repo_context(repo)).path
        finally:
            _checkout.close_call(token)
    except Exception:
        from repowise.server.mcp_server import _state

        return _state.served_path()


def _emergency_fit(
    result: dict[str, Any],
    contract: ResponseBudgetContract,
    collector: OmissionCollector,
    limit: int,
    requested: frozenset[str] = frozenset(),
) -> None:
    """Bound an unexpectedly huge protected core without a false fit claim."""
    protected = {*contract.protected, "_meta"}
    removable = [
        key
        for key in result
        if key not in protected
        and key not in {"truncated", "omission_marker"}
        and not key.endswith(("_total", "_emitted", "_reduced_reason"))
    ]

    # Biggest first, but never a requested block while an unrequested one is
    # still there to drop.
    def order(item: str) -> tuple[bool, int]:
        return (item in requested, -response_chars(result[item]))

    for key in sorted(removable, key=order):
        if response_chars(result) <= limit:
            return
        value = result.pop(key)
        collector.add(f"{key} removed by final budget guard", value)
        if isinstance(value, list):
            # An earlier pass may already have trimmed this list, so its total
            # describes the population, not what is left to drop here.
            total = max(len(value), int(result.get(f"{key}_total") or 0))
            result[f"{key}_total"] = total
            result[f"{key}_emitted"] = 0
            result[f"{key}_omitted"] = total
            result[f"{key}_reduced_reason"] = "response_budget"
        result["truncated"] = True

    while response_chars(result) > limit:
        before = response_chars(result)
        candidates: list[tuple[int, dict[str, Any], str, str, Any]] = []

        def visit(
            value: Any,
            path: str,
            found: list[tuple[int, dict[str, Any], str, str, Any]],
        ) -> None:
            if not isinstance(value, dict):
                return
            for key, child in value.items():
                child_path = f"{path}.{key}" if path else key
                if child_path.startswith("_meta") or key.endswith(
                    ("_total", "_emitted", "_reduced_reason")
                ):
                    continue
                if isinstance(child, str) and len(child) > 800:
                    found.append((len(child), value, key, child_path, child))
                elif isinstance(child, list) and child:
                    found.append((response_chars(child), value, key, child_path, child))
                elif isinstance(child, dict):
                    visit(child, child_path, found)

        visit(result, "", candidates)
        if not candidates:
            dictionaries = [
                (response_chars(result[key]), key, result[key])
                for key in contract.protected
                if isinstance(result.get(key), dict) and result[key]
            ]
            if not dictionaries:
                return
            _, key, value = max(dictionaries, key=lambda item: item[0])
            marker = collector.add_inline(
                f"{key} replaced by final budget guard",
                json.dumps(value, separators=(",", ":"), default=str),
            )
            result[key] = {
                "omission_ref": marker,
                "reduced_reason": "response_budget",
            }
            result["truncated"] = True
            if response_chars(result) >= before:
                return
            continue
        _, container, key, path, value = max(candidates, key=lambda item: item[0])
        if isinstance(value, list):
            dropped = value[len(value) // 2 :] if len(value) > 1 else value[:]
            kept = value[: len(value) // 2] if len(value) > 1 else []
            collector.add(f"{path} reduced by final budget guard", dropped)
            container[key] = kept
            container[f"{key}_total"] = max(len(value), int(container.get(f"{key}_total") or 0))
            container[f"{key}_emitted"] = len(kept)
            container[f"{key}_reduced_reason"] = "response_budget"
        else:
            # Keep as much as the budget actually allows rather than a fixed
            # floor: cutting a 33k body to 800 characters costs the caller the
            # whole read to save bytes the budget never asked for.
            keep = max(_MIN_KEPT_TEXT_CHARS, limit - (before - len(value)) - _MARKER_RESERVE_CHARS)
            cut = value.rfind("\n", 0, keep)
            if cut >= _MIN_KEPT_TEXT_CHARS:
                keep = cut + 1
            # The ref holds only the cut tail, so restoring it makes progress
            # instead of serving the kept head again.
            marker = collector.add_inline(path, value[keep:])
            suffix = f"\n{marker}" if marker else "\n[reduced to fit]"
            container[key] = value[:keep].rstrip("\n") + suffix
        result["truncated"] = True
        if response_chars(result) >= before:
            return


def _call_arguments(
    signature: inspect.Signature, args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any] | None:
    """The call's arguments with defaults applied; ``None`` when the signature
    is not the tool's own (a bridged call budgets with an empty one)."""
    if not signature.parameters:
        return None
    try:
        bound = signature.bind_partial(*args, **kwargs)
    except TypeError:
        return None
    bound.apply_defaults()
    return dict(bound.arguments)


def _lead_with_dropped_targets(
    tool: str,
    result: dict[str, Any],
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    limit: int,
) -> None:
    """Put any target the budget dropped first, with the call that fetches it.

    The recovery is the same call narrowed to the dropped targets. It repeats
    their names, so it rides along only while the response stays under *limit*.
    """
    dropped = result.get("dropped_targets")
    if not dropped:
        return
    try:
        bound = dict(signature.bind_partial(*args, **kwargs).arguments)
    except TypeError:
        bound = dict(kwargs)
    params = signature.parameters
    arguments = {
        name: value
        for name, value in bound.items()
        if value is not None and (name not in params or value != params[name].default)
    }
    arguments["targets"] = list(dropped)
    lead: dict[str, Any] = {"dropped_targets": dropped}
    recovery = {"tool": tool, "arguments": arguments}
    if response_chars(result) + response_chars({"recovery": recovery}) <= limit:
        lead["recovery"] = recovery
    rest = {key: value for key, value in result.items() if key not in lead}
    result.clear()
    result.update(lead)
    result.update(rest)


def enforce_response_budget(
    tool: str,
    result: Any,
    *,
    signature: inspect.Signature,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    repo_root: str | Path | None = None,
) -> Any:
    """Apply *tool*'s contract to its final, metadata-complete result.

    A tool with no declared contract is budgeted under :data:`_DEFAULT_CONTRACT`
    rather than returned untouched: an undeclared priority is a missing shed
    order, never a claim that the response is small.
    """
    if not isinstance(result, dict):
        return result
    contract = _CONTRACTS.get(tool, _DEFAULT_CONTRACT)

    if repo_root is None:
        from repowise.server.mcp_server import _state

        repo_root = _state.served_path()

    expanded = _call_uses_expansion(contract, signature, args, kwargs)
    declared = EXPANDED_RESPONSE_CHARS if expanded else DEFAULT_RESPONSE_CHARS
    limit = effective_char_budget(declared)
    tier = "expanded" if expanded else "default"
    if result.get("truncated"):
        result.setdefault("_meta", {}).setdefault("state", {})["truncated"] = True
    # A block an earlier pass kept means that pass trimmed; the lean envelope
    # keeps it so the outer pass does not hide the inner one's shedding.
    trimmed = "response_budget" in (result.get("_meta") or {})
    _stamp_accounting(result, limit=limit, tier=tier)
    entry_chars = result["_meta"]["response_budget"]["serialized_chars"]

    collector = OmissionCollector(tool, repo_root=repo_root)
    headroom = min(_FINAL_HEADROOM_CHARS, max(100, limit // 4))
    working_limit = max(1, limit - headroom)
    requested = _requested_shed_keys(contract, signature, args, kwargs)
    if contract.strategy == "targets":
        truncate_to_budget(
            result,
            char_budget=working_limit,
            collector=collector,
            record_counts=True,
        )
        _lead_with_dropped_targets(
            tool, result, signature, args, kwargs, limit - FIT_HEADROOM_CHARS
        )
    else:
        entitled = _entitlement_that_fits(
            result, contract, requested, working_limit, tool, repo_root, entry_chars
        )
        fit_to_budget(
            result,
            _prioritised_shed_order(contract.shed_order, entitled),
            collector,
            char_budget=working_limit,
            headroom=0,
            record_counts=True,
            entitled=entitled,
        )
        run_post_shed(tool, result, collector)
        collector.attach(result)

    if response_chars(result) > limit:
        emergency = OmissionCollector(tool, repo_root=repo_root)
        _emergency_fit(result, contract, emergency, working_limit, requested)
        emergency.attach(result)
        trimmed = True

    call = _call_arguments(signature, args, kwargs)
    run_post_enforce(tool, result, call)
    if call is not None:
        # An MCP call, not a bridged CLI one, whose commands print the marker.
        # Before the accounting below, so the stamped size is the delivered one.
        collapse_omission(result)

    if result.get("truncated"):
        result.setdefault("_meta", {}).setdefault("state", {})["truncated"] = True
    _stamp_completeness(result, contract)
    _stamp_accounting(result, limit=limit, tier=tier)
    if response_chars(result) > limit:
        result.setdefault("_meta", {}).setdefault("response_budget", {})["enforcement_error"] = (
            "protected response fields exceed the declared budget"
        )
        _stamp_accounting(result, limit=limit, tier=tier)
    if not full_meta(tool):
        trimmed = (
            trimmed
            or not collector.empty
            or result["_meta"]["response_budget"]["serialized_chars"] < entry_chars
        )
        _slim_accounting(result, limit=limit, tier=tier, trimmed=trimmed)
    return result


def budgeted_tool_names() -> frozenset[str]:
    """Names covered by the shared product response contract."""
    return frozenset(_CONTRACTS)
