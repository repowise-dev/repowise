"""Every read one get_health call needs, gated on the blocks that will use it.

``load_health_data`` runs inside the caller's session and returns plain rows;
nothing after it touches the database except the analysis-freshness block.
Each reader returns its empty value when its block was not asked for, so the
projection gates the work as well as the payload.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from repowise.core.analysis.doc_drift.constants import UNAVAILABLE_NO_TABLE
from repowise.core.analysis.health.churn_complexity import churn_complexity_points
from repowise.core.analysis.health.fix_first import FixFirstQueue
from repowise.core.analysis.health.grading import TARGET_SCORE
from repowise.core.analysis.health.perf.coverage import PerfCoverage, coverage_for_metrics
from repowise.core.analysis.health.ranking import (
    deduction_by_path,
    scope_reason,
    sort_metrics_worst_first,
)
from repowise.core.analysis.health.refactoring.serving import parse_query as parse_refactoring_query
from repowise.core.analysis.health.signals import file_signals
from repowise.core.analysis.health.trends import project_scope
from repowise.core.ingestion.models import FILE_DEPENDENCY_EDGE_TYPES
from repowise.core.persistence.crud import (
    get_all_git_metadata,
    get_coverage_summary,
    get_doc_drift_findings,
    get_file_language_map,
    get_git_metadata_bulk,
    get_hotspot_file_paths,
    get_node_degree_counts_bulk,
    get_short_history_paths,
    get_test_file_paths,
    list_health_snapshots,
    load_coverage_for_repo,
    load_coverage_history,
)
from repowise.core.persistence.crud.analysis.fix_first import (
    load_fix_first,
    queue_view,
    without_sources,
)
from repowise.core.persistence.crud.analysis.performance import (
    PerformanceHeadline,
    measured_hotspot_ids,
    performance_headline,
)
from repowise.core.persistence.crud.analysis.queue_counts import unit_counts
from repowise.core.persistence.crud.analysis.refactoring import gated_plan_counts
from repowise.core.persistence.models import HealthFileMetric
from repowise.server.mcp_server._helpers import filter_rows_by_attr
from repowise.server.mcp_server.tool_health.findings import (
    FindingSets,
    gated_findings,
    load_dashboard_findings,
    load_targeted_findings,
    read_accuracy_rows,
    read_crap_rows,
    read_withheld_rows,
)
from repowise.server.mcp_server.tool_health.pillars import (
    _measured_block,
    _performance_blocks,
    _PerformanceBlocks,
    _refactoring_blocks,
    _RefactoringBlocks,
)
from repowise.server.mcp_server.tool_health.population import Population, load_population
from repowise.server.mcp_server.tool_health.request import HealthRequest
from repowise.server.mcp_server.tool_health.summary import _leads_by_file
from repowise.server.services.performance_health import PerformanceHealthService
from repowise.server.services.refactoring_health import (
    RefactoringHealthService,
    RefactoringPlanPage,
)


@dataclass
class HealthData:
    """The rows one response is built from, read inside a single session."""

    repository: Any
    reference_repository: str
    pop: Population
    test_paths: set[str]
    findings: FindingSets
    deductions: dict[str, float]
    metric_rows: list[HealthFileMetric]
    refactoring: _RefactoringBlocks
    performance: _PerformanceBlocks
    by_leverage: list[HealthFileMetric]
    leads: dict[str, dict[str, Any]]
    hotspot_paths: set[str] = field(default_factory=set)
    perf_coverage: PerfCoverage | None = None
    perf_causes: PerformanceHeadline | None = None
    accuracy_rows: list[Any] = field(default_factory=list)
    #: The queue's plans, read only when ``refactoring_plans`` is named.
    refactoring_plans: RefactoringPlanPage | None = None
    refactoring_plans_ignored: dict[str, str] = field(default_factory=dict)
    coverage_rows: list[Any] = field(default_factory=list)
    coverage_summary: dict[str, Any] = field(default_factory=dict)
    coverage_history: list[dict[str, Any]] = field(default_factory=list)
    signals_by_path: dict[str, dict[str, Any]] = field(default_factory=dict)
    drift_rows: list[Any] = field(default_factory=list)
    drift_unavailable: str | None = None
    churn_points: list[dict[str, Any]] = field(default_factory=list)
    #: ``untested_complexity`` findings ranked by CRAP, read only on that include.
    crap_rows: list[dict[str, Any]] = field(default_factory=list)
    snapshots: list[Any] = field(default_factory=list)
    fix_first: FixFirstQueue | None = None
    #: The whole queue the page was cut from: its lead and its counts.
    fix_first_full: FixFirstQueue | None = None
    #: The findings' count vocabulary, read only when ``top_findings`` is named.
    finding_counts: dict[str, Any] | None = None
    # Dashboard only: the worst-first test files, ranked apart from
    # ``metric_rows`` so a test never heads the production worklist.
    test_metric_rows: list[HealthFileMetric] = field(default_factory=list)
    #: Dashboard only: files in neither list, by the scope reason that left them out.
    worst_files_hidden: dict[str, int] = field(default_factory=dict)
    # What a language gate held back, ``{layer: {language: {count, ...}}}``.
    gated: dict[str, dict] = field(default_factory=dict)
    #: Open findings of a withheld type: never listed, but the score counted them.
    withheld_rows: list[Any] = field(default_factory=list)
    #: Files whose recorded history is too thin for the history half to count.
    short_history_paths: set[str] = field(default_factory=set)
    #: Dashboard only: ``{"total", "static_only"}`` stored import cycles in
    #: scope; None when there are none.
    import_cycles: dict[str, int] | None = None


async def load_health_data(
    session: Any, repository: Any, reference_repository: str, repo_path: Any, req: HealthRequest
) -> HealthData:
    """Run every read the requested blocks need, in one session."""
    pop = await load_population(session, repository, repo_path, req)
    test_paths = await _read_test_paths(session, repository, pop, req)
    if pop.scoped:
        findings = await load_targeted_findings(session, repository, pop, req)
    else:
        findings = await load_dashboard_findings(session, repository, pop, req, test_paths)

    # Same worst-first comparator as the crud layer, so REST and this tool
    # agree on the worst file. From ``lead_rows``, the unfiltered open set:
    # viewing one dimension must not change which files are worst.
    deductions = deduction_by_path(findings.lead_rows)
    # Rebound before every reader: ``min()`` and stable sorts break ties by
    # input order, so every block must see the same order as ``worst_files``.
    pop.all_metrics = sort_metrics_worst_first(pop.all_metrics, deductions)
    targets = set(pop.effective_targets)
    # Targeted mode keeps what was named. The dashboard's ranked lists hold the
    # files Fix first and refactoring keep in scope; tests get their own list.
    reasons = {} if pop.scoped else _scope_reasons(pop.all_metrics)
    metric_rows = (
        [m for m in pop.all_metrics if m.file_path in targets]
        if pop.scoped
        else [m for m in pop.all_metrics if reasons[m.file_path] is None]
    )
    data = HealthData(
        repository=repository,
        reference_repository=reference_repository,
        pop=pop,
        test_paths=test_paths,
        findings=findings,
        deductions=deductions,
        metric_rows=metric_rows,
        refactoring=_RefactoringBlocks(),
        performance=_PerformanceBlocks(),
        by_leverage=[],
        leads={},
        test_metric_rows=(
            [] if pop.scoped else [m for m in pop.all_metrics if reasons[m.file_path] == "test"]
        ),
        worst_files_hidden=dict(
            Counter(r for r in reasons.values() if r is not None and r != "test")
        ),
    )
    data.hotspot_paths = await _read_hotspot_paths(session, repository, pop, req)
    data.perf_coverage, data.perf_causes = await _read_perf_headline(
        session, repository, pop, req
    )
    data.accuracy_rows = await read_accuracy_rows(session, repository, pop, req)
    data.refactoring_plans, data.refactoring_plans_ignored = await _read_refactoring_plans(
        session, repository, reference_repository, pop, req
    )
    data.refactoring, data.performance = await _read_pillars(
        session, repository, reference_repository, pop, req
    )
    data.coverage_rows, data.coverage_summary, data.coverage_history = await _read_coverage(
        session, repository, pop, req
    )
    data.signals_by_path = await _read_signals(session, repository, pop, req)
    if _lists_file_rows(req):
        data.short_history_paths = await get_short_history_paths(session, repository.id)
    data.drift_rows, data.drift_unavailable = await _read_doc_drift(
        session, repository, pop, req
    )
    data.churn_points = await _read_churn_points(session, repository, pop, req)
    data.crap_rows = await read_crap_rows(session, repository, pop, req, reference_repository)
    data.snapshots = await _read_snapshots(session, repository, pop, req)
    data.withheld_rows = await read_withheld_rows(session, repository, pop, req)
    data.by_leverage, data.leads = _rank_leverage_and_leads(
        pop, metric_rows, findings, req, data.test_metric_rows, data.withheld_rows
    )
    data.fix_first, data.fix_first_full = await _read_fix_first(session, repository, pop, req)
    if "top_findings" in req.only_set and not pop.nothing_resolved:
        counts = await unit_counts(
            session,
            repository.id,
            "findings",
            file_paths=pop.target_paths,
            include_unverified=req.include_unverified,
        )
        data.finding_counts = counts.as_dict()
    data.gated = await _read_gated(session, req, data)
    data.import_cycles = await _read_import_cycles(session, repository, pop, req)
    return data


async def _read_import_cycles(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> dict[str, int] | None:
    """How many stored import cycles lie in scope, and how many are static only.

    A cycle counts when none of its files is excluded and, under the
    production scope, all of them are production files.
    """
    if pop.scoped or not req.wants("import_cycles"):
        return None
    from repowise.core.persistence.crud.graph import get_scc_members, get_static_only_scc_ids

    sccs = {
        scc_id: members
        for scc_id, members in (await get_scc_members(session, repository.id)).items()
        if not pop.excluded_paths.intersection(members)
        and (pop.scope_paths is None or pop.scope_paths.issuperset(members))
    }
    if not sccs:
        return None
    static_only = await get_static_only_scc_ids(session, repository.id, sccs)
    return {"total": len(sccs), "static_only": len(static_only)}


async def _read_gated(session: Any, req: HealthRequest, data: HealthData) -> dict[str, dict]:
    """What a language gate held back, per layer this call read."""
    refactoring = (
        data.refactoring.page.gated
        if data.refactoring.page
        # Plans only: the queue was not read, so count the plans it held back.
        else await gated_plan_counts(
            session, data.repository.id, include_unverified=req.include_unverified
        )
        if req.plans_requested
        else {}
    )
    layers = {
        "health": await gated_findings(session, data.repository, data.pop, req),
        "refactoring": refactoring,
        "performance": data.performance.page.gated if data.performance.page else {},
    }
    return {layer: counts for layer, counts in layers.items() if counts}


def history_of(data: HealthData, path: str) -> str | None:
    """A file row's ``history`` value: ``"short"`` or absent."""
    return "short" if path in data.short_history_paths else None


def _lists_file_rows(req: HealthRequest) -> bool:
    return any(
        req.wants(k) for k in ("metrics", "worst_files", "test_worst_files", "high_leverage_files")
    )


def _scope_reasons(metrics: list[HealthFileMetric]) -> dict[str, str | None]:
    """Each file's scope exclusion (``test``, ``tooling``, ``generated``...), ``None``
    in scope: Fix first's rule on Fix first's inputs, the row's flag and origin.

    Ceiling: recomputed per process (about 0.3 s cold on 5k files, 1.2 s on 18k; 0.02 s
    warm). Upgrade path: persist the verdict per file when the health pass finalizes.
    """
    return {m.file_path: scope_reason(m) for m in metrics}


async def _read_test_paths(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> set[str]:
    """Test material, from the flag ingestion already decided per file.

    Gated on ``needs_test_paths`` and run after the ``module:`` expansion.
    Targeted mode reads only the named paths; dashboard mode partitions a
    finding list whose paths are not yet known, so it reads repo-wide.
    """
    if not req.needs_test_paths:
        return set()
    return await get_test_file_paths(
        session, repository.id, pop.effective_targets if pop.scoped else None
    )


async def _read_hotspot_paths(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> set[str]:
    """Hotspot paths for the hotspot-health KPI and the what-if block's hotspot gains."""
    what_if = "what_if" in req.include_set and req.wants("what_if")
    if not what_if and (pop.scoped or not req.wants("kpis")):
        return set()
    return await get_hotspot_file_paths(session, repository.id)


async def _read_perf_headline(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> tuple[PerfCoverage | None, PerformanceHeadline | None]:
    """Dashboard perf headline: coverage (how much of the analyzed code the
    perf pass ran on) + the open causes, as every surface counts them. Both
    feed ``kpis`` alone, so a projection that drops kpis skips both reads."""
    if pop.scoped or not req.wants("kpis"):
        return None, None
    lang_by_path = await get_file_language_map(session, repository.id)
    coverage = coverage_for_metrics(pop.all_metrics, lang_by_path)
    causes = await performance_headline(
        session,
        repository.id,
        covered_nloc=coverage.covered_nloc,
        include_unverified=req.include_unverified,
        # Measured hotspots only when they lead with a next step (``crud.agent_hidden``).
        include_measured_hotspots=False,
    )
    return coverage, causes


async def _read_refactoring_plans(
    session: Any, repository: Any, reference_repository: str, pop: Population, req: HealthRequest
) -> tuple[RefactoringPlanPage | None, dict[str, str]]:
    """The queue's plans, scoped, filtered and ordered as the queue is.

    ``refactoring_scope`` resolves as on the opportunity queue: ``fix_first``
    for the repository, ``all`` once targets are named.
    """
    if not req.plans_requested or pop.nothing_resolved:
        return None, {}
    query, ignored = parse_refactoring_query(
        view=req.refactoring_view,
        lead_type=req.refactoring_type,
        confidence=req.refactoring_confidence,
        effort=req.refactoring_effort,
        scope=req.refactoring_scope,
        file_paths=pop.target_paths,
        limit=req.plans_cap,
        offset=req.cursor,
    )
    service = RefactoringHealthService(session, repository.id, reference_repository)
    return await service.plan_page(query), ignored


async def _read_pillars(
    session: Any, repository: Any, reference_repository: str, pop: Population, req: HealthRequest
) -> tuple[_RefactoringBlocks, _PerformanceBlocks]:
    """The materialized causal read model. Filtering, ordering, paging, plan
    linkage, and facets are the shared service's; this tool caps the
    collection, pages it, and serializes what comes back."""
    performance_service = PerformanceHealthService(
        session,
        repository.id,
        reference_repository,
        include_unverified=req.include_unverified,
        # Measured hotspots only when they lead with a next step (``crud.agent_hidden``).
        include_measured_hotspots=False,
    )
    refactoring_service = RefactoringHealthService(
        session, repository.id, reference_repository, include_unverified=req.include_unverified
    )
    refactoring = await _refactoring_blocks(
        refactoring_service,
        wants=req.wants,
        included="refactoring" in req.include_set and req.wants_refactoring_opportunities,
        file_paths=pop.target_paths,
        scoped=pop.scoped,
        limit=req.limit,
        cursor=req.cursor,
        view=req.refactoring_view,
        lead_type=req.refactoring_type,
        confidence=req.refactoring_confidence,
        effort=req.refactoring_effort,
        scope=req.refactoring_scope,
    )
    performance = await _performance_blocks(
        performance_service,
        wants=req.wants,
        included="performance" in req.include_set and req.wants_performance_opportunities,
        file_paths=pop.target_paths,
        limit=req.limit,
        cursor=req.cursor,
        view=req.performance_view,
        context=req.performance_context,
        boundary=req.performance_boundary,
        confidence=req.performance_confidence,
        actionability=req.performance_actionability,
        sort=req.performance_sort,
    )
    # Repository-wide, so a targeted call leaves it out.
    if "performance" in req.include_set and req.wants("performance_measured") and not pop.scoped:
        performance = replace(
            performance, measured=await _measured_block(session, repository.id, req)
        )
    return refactoring, performance


async def _read_coverage(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> tuple[list[Any], dict[str, Any], list[dict[str, Any]]]:
    if "coverage" not in req.include_set or pop.nothing_resolved:
        return [], {}, []
    rows = pop.in_scope_rows(
        # ``effective_targets``: a raw ``module:foo`` is not a file path.
        # Only targeted mode serializes ``covered_lines``, so the dashboard
        # declines that column at the read.
        await load_coverage_for_repo(
            session,
            repository.id,
            file_paths=list(pop.effective_targets) if pop.scoped else None,
            include_covered_lines=pop.scoped,
        ),
        "file_path",
    )
    # A stored repo-wide aggregate cannot describe a narrowed population, so
    # it is omitted there; the rows stay. Freshness is against the indexed
    # commit, the tree every other figure in the response describes.
    summary = (
        {}
        if pop.reported_scope == "production"
        else await get_coverage_summary(
            session, repository.id, reference_commit=getattr(repository, "head_commit", None)
        )
    )
    # Repo-wide and dashboard only, as on REST: a targeted read never draws it.
    stored = summary.get("file_count") and not pop.scoped
    history = await load_coverage_history(session, repository.id) if stored else []
    return rows, summary, history


async def _read_signals(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> dict[str, dict[str, Any]]:
    """Per-file process/people/topology signals for targeted files.

    The same join the file-detail drawer and REST breakdown use."""
    if "signals" not in req.include_set or not pop.effective_targets:
        return {}
    # Batched: ``module:`` targets expand to every file in the module.
    git_meta_by_path = await get_git_metadata_bulk(
        session, repository.id, list(pop.effective_targets)
    )
    degrees_by_path = await get_node_degree_counts_bulk(
        session,
        repository.id,
        list(pop.effective_targets),
        edge_types=sorted(FILE_DEPENDENCY_EDGE_TYPES),
        exclude_spec=pop.exclude_spec,
    )
    return {
        path: asdict(file_signals(git_meta_by_path.get(path), degrees_by_path.get(path)))
        for path in pop.effective_targets
    }


async def _read_doc_drift(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> tuple[list[Any], str | None]:
    """Documentation this repository's own tree no longer satisfies.

    Findings are filed against the document, so ``targets`` narrows by
    document path, matched exactly."""
    if "doc_drift" not in req.include_set:
        return [], None
    drift_rows: list[Any] = []
    drift_unavailable: str | None = None
    try:
        # The savepoint matters: on an index older than the drift table this
        # raises, and on Postgres a failed statement poisons the transaction.
        async with session.begin_nested():
            rows = await get_doc_drift_findings(session, repository.id)
        # Exclude config only, not ``in_scope_rows``: the production scope
        # keeps files with a health metric, and no document has one.
        drift_rows = filter_rows_by_attr(rows, "file_path", pop.exclude_spec)
    except (SQLAlchemyError, OSError, LookupError):
        # Unavailable, not empty: an empty list would read as clean.
        drift_unavailable = UNAVAILABLE_NO_TABLE
    if pop.scoped:
        drift_rows = [r for r in drift_rows if r.file_path in pop.effective_targets]
    return drift_rows, drift_unavailable


async def _read_churn_points(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> list[dict[str, Any]]:
    """Churn x complexity quadrant for the whole repo (dashboard mode). One
    git-metadata query joined against the already-loaded metrics."""
    if "churn_complexity" not in req.include_set or pop.scoped:
        return []
    git_meta_by_path = await get_all_git_metadata(session, repository.id)
    return [asdict(p) for p in churn_complexity_points(pop.all_metrics, git_meta_by_path)]


async def _read_snapshots(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> list[Any]:
    """The snapshot window for the repo-level trend block and/or the
    per-file trajectory attached in targeted mode."""
    if "trend" not in req.include_set and not (pop.scoped and req.wants("trends")):
        return []
    # Same scope as the KPIs, so both describe the same files. Deliberate
    # ceiling: 20 runs with their per-file maps; the trend block draws up to 10
    # days from them, fewer when several runs share a day. Picking days from
    # every row's scalars first (as the area trend does) lifts it.
    return project_scope(
        await list_health_snapshots(session, repository.id, limit=20), pop.reported_scope
    )


def _rank_leverage_and_leads(
    pop: Population,
    metric_rows: list[HealthFileMetric],
    findings: FindingSets,
    req: HealthRequest,
    test_metric_rows: list[HealthFileMetric],
    withheld_rows: list[Any],
) -> tuple[list[HealthFileMetric], dict[str, dict[str, Any]]]:
    """Dominant-cause lead per file, and the leverage ranking it is printed beside.

    Targeted mode reduces the whole (small) scoped set. Dashboard mode reduces
    only the rows of files it prints: identical output at a fraction of the cost.
    """
    if pop.scoped:
        return [], _leads_by_file(findings.lead_rows, withheld_rows)
    # Ranked by NLOC-weighted deficit, not raw score: a big mid-band file
    # moves the average more than a tiny at-risk one.
    by_leverage = sorted(
        (m for m in metric_rows if m.score < TARGET_SCORE),
        key=lambda m: max(TARGET_SCORE - m.score, 0.0) * max(m.nloc, 1),
        reverse=True,
    )
    printed = {m.file_path for m in metric_rows[: req.limit]}
    printed |= {m.file_path for m in test_metric_rows[: req.limit]}
    printed |= {m.file_path for m in by_leverage[: req.limit]}
    return by_leverage, _leads_by_file(
        [r for r in findings.lead_rows if r.file_path in printed],
        [r for r in withheld_rows if r.file_path in printed],
    )


async def _read_fix_first(
    session: Any, repository: Any, pop: Population, req: HealthRequest
) -> tuple[FixFirstQueue | None, FixFirstQueue | None]:
    """The dashboard's one lead: the Fix-first queue core builds from stored rows,
    as the page this call emits and the whole queue.

    Always the production population, whatever ``scope`` says: a test file is
    never the first thing to fix. The full queue is cached per store write, so
    the page and the whole queue cost one build.
    """
    if pop.scoped or not req.wants("fix_first"):
        return None, None
    full = await load_fix_first(session, repository.id, limit=None)
    # A measured item with a next step and verify command is work an agent can
    # do, so it stays (``crud.agent_hidden``), as on the perf page, the
    # headline counts and get_overview's Do next. The generated agent files (a
    # push, waiting on the agent-push decision) still leave every one out.
    full = without_sources(
        full, await measured_hotspot_ids(session, repository.id, without_step=True)
    )
    page = queue_view(
        full, limit=req.fix_first_cap, offset=req.fix_first_cursor, part=req.fix_first_part
    )
    return page, full


