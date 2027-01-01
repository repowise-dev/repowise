"""Plan recommendations read from the store: rank, validate and order every plan.

The ranking and validation rules are pure and live in
``analysis/health/refactoring/recommendations.py``; this module runs the reads
they need. Every read is batched across the complete plan set, so adding plans
never adds SQL statements.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.analysis.health.refactoring.models import RefactoringSuggestion
from repowise.core.analysis.health.refactoring.recommendations import (
    DEFAULT_TEST_LIMIT,
    KeptTargets,
    Recommendation,
    RecommendationView,
    SymbolSpan,
    ValidationEvidence,
    ValidationInputs,
    ValidationPlan,
    _expand_scopes,
    _line_ranges,
    _measured_labels,
    _siblings,
    affected_files,
    apply_view,
    build_recommendations,
    build_validation_plan,
    hub_files,
    rehydrate_suggestion,
    target_symbol_ids,
    with_step_verify,
)
from repowise.core.analysis.test_collection import narrow_scopes, read_once
from repowise.core.analysis.test_reachability import (
    cached_file_paths,
    cached_test_files,
    imported_names_by_test,
    reach_into_symbols,
    tests_matching_by_name,
    tests_reaching_by_tier,
)
from repowise.core.ingestion.package_roots import scan_package_manifests
from repowise.core.test_runners.packages import (
    TestRuns,
    js_root_runs,
    runs_for_tests,
)

from ...models import GitMetadata, GraphMetric, GraphNode, HealthFileMetric, Repository
from .._shared import _BATCH_SIZE
from ..graph import get_in_degrees
from .coverage_map import tests_covering_files
from .function_facts import tests_in_files
from .health import get_health_metrics


async def hydrate_recommendations(
    session: AsyncSession,
    repository_id: str,
    rows: Sequence[Any],
    *,
    metric_rows: Sequence[Any] | None = None,
    view: RecommendationView = "canonical",
    test_limit: int = DEFAULT_TEST_LIMIT,
    step_verify: bool = False,
    findings: Sequence[Any] | None = None,
    checkout: str | None = None,
) -> list[Recommendation]:
    """Hydrate, enrich, validate, rank, and serialize-ready all *rows*.

    Query shape is constant in plan/test count: health metrics and graph metrics
    are bulk reads, measured coverage is one ``IN`` query, and inferred walks
    use their existing bounded level queries over the complete unanswered set.

    *step_verify* also validates each step of a multi-step plan
    (:func:`with_step_verify`). Finalize asks, so it is stored once; a live
    read never rebuilds it and serves the plan-level answer. Finalize also
    passes the repository's *findings*, so a plan that leaves a function at
    the break-up bar is marked and ranked after the rest. Index-time callers
    pass the *checkout*, so each test's command runs from its package.
    """
    if not rows:
        return []
    suggestions = [rehydrate_suggestion(row) for row in rows]
    metrics = (
        list(metric_rows)
        if metric_rows is not None
        else await read_once(
            session,
            ("health_metrics", repository_id),
            lambda: get_health_metrics(session, repository_id),
        )
    )
    centrality = await read_once(
        session, ("in_degrees", repository_id), lambda: get_in_degrees(session, repository_id)
    )
    plans = await _validation_plans(
        session,
        repository_id,
        suggestions,
        test_limit=test_limit,
        in_degree=centrality,
        step_verify=step_verify,
        checkout=checkout,
    )
    recommendations = build_recommendations(
        suggestions,
        metric_by_path={metric.file_path: metric for metric in metrics},
        centrality=centrality,
        validations=dict(enumerate(plans)),
        findings=findings,
    )
    return apply_view(recommendations, view)


async def _validation_plans(
    session: AsyncSession,
    repository_id: str,
    suggestions: Sequence[RefactoringSuggestion],
    *,
    test_limit: int,
    in_degree: Mapping[str, float] | None = None,
    step_verify: bool = False,
    checkout: str | None = None,
) -> list[ValidationPlan]:
    """One validation plan per suggestion, every read batched across the set."""
    target_files = sorted(
        {path for suggestion in suggestions for path in affected_files(suggestion)}
    )
    inputs = await validation_inputs(
        session,
        repository_id,
        suggestions,
        target_files,
        in_degree=in_degree,
        checkout=checkout,
        every_symbol=True,
    )
    kept: KeptTargets = {}
    plans = [
        build_validation_plan(
            suggestion,
            inputs.measured,
            inputs.inferred,
            test_limit=test_limit,
            evidence=inputs.evidence,
            kept=kept,
        )
        for suggestion in suggestions
    ]
    if step_verify:
        plans = [
            with_step_verify(
                plan,
                suggestion,
                inputs.measured,
                inputs.inferred,
                test_limit=test_limit,
                evidence=inputs.evidence,
                kept=kept,
            )
            for plan, suggestion in zip(plans, suggestions, strict=True)
        ]
    return plans


async def validation_inputs(
    session: AsyncSession,
    repository_id: str,
    suggestions: Sequence[RefactoringSuggestion],
    target_files: Sequence[str],
    *,
    in_degree: Mapping[str, float] | None = None,
    checkout: str | None = None,
    every_symbol: bool = False,
) -> ValidationInputs:
    """Measured coverage and the tiered reachability walk for every plan's files.

    *in_degree* is the stored fan-in a caller already read; without it, read here.
    With the *checkout*, each test's package is read, for the plans to store;
    without it, JS/TS tests run from the repository root and others get no command.
    The checkout also names the workload each performance plan is timed with.
    Symbol-level reach is read for the plans on hub files, or, with
    *every_symbol*, for all of them.
    """
    measured = await tests_covering_files(session, repository_id, set(target_files))

    # A measured row only answers a target when it intersects the plan's line
    # range (if one exists).  Seed inference once with every file that remains
    # unanswered for at least one plan.
    unanswered: set[str] = set()
    for suggestion in suggestions:
        for file_path, lines in _line_ranges(suggestion).items():
            if not _measured_labels(measured.get(file_path, []), lines):
                unanswered.add(file_path)
    test_files = await cached_test_files(session, repository_id)
    if in_degree is None:
        in_degree = await get_in_degrees(session, repository_id)
    # A test that reaches the file only through a hub tests the hub; it is not
    # listed, and with nothing else the plan says no test reaches it.
    hubs = hub_files(in_degree, test_files)
    inferred = (
        await tests_reaching_by_tier(
            session, repository_id, sorted(unanswered), test_files=test_files, avoid=hubs
        )
        if unanswered
        else {}
    )
    unreached = sorted(unanswered - inferred.keys())
    if unreached:
        inferred.update(
            tests_matching_by_name(
                unreached, test_files, await cached_file_paths(session, repository_id)
            )
        )
    walked = {path: reached.all_tests or tuple(reached.tests) for path, reached in inferred.items()}
    narrowed = await narrow_scopes(session, repository_id, walked, test_files)
    inferred = {
        path: _expand_scopes(path, reached, narrowed[path]) for path, reached in inferred.items()
    }
    symbol_plans, symbol_files = suggestions, target_files
    if not every_symbol:
        symbol_plans = [item for item in suggestions if hubs.intersection(affected_files(item))]
        symbol_files = [path for path in target_files if path in hubs]
    of_tests = frozenset(test_files)
    runs = await read_once(
        session, ("test_runs", checkout, of_tests), lambda: _test_runs(checkout, test_files)
    )
    churn = await read_once(
        session,
        ("test_churn", repository_id, of_tests),
        lambda: _test_churn(session, repository_id, test_files),
    )
    evidence = await _validation_evidence(
        session,
        repository_id,
        symbol_plans,
        symbol_files,
        test_files,
        # Spans and nearest tests for every target file, hub or not, and for
        # every function there: a step of a multi-step plan narrows to its own.
        ValidationEvidence(
            hubs=hubs,
            siblings=_siblings(in_degree),
            symbols=await _symbol_spans(session, repository_id, target_files),
            function_tests=await tests_in_files(session, repository_id, target_files),
            test_runs=runs,
            timed=await _timed_targets(session, repository_id, checkout, suggestions),
            test_churn=churn,
        ),
    )
    return ValidationInputs(
        measured=measured, inferred=inferred, test_files=test_files, evidence=evidence
    )


async def _validation_evidence(
    session: AsyncSession,
    repository_id: str,
    suggestions: Sequence[RefactoringSuggestion],
    target_files: Sequence[str],
    test_files: set[str],
    base: ValidationEvidence,
) -> ValidationEvidence:
    """Symbol spans, symbol-level reach and test imports for every plan at once.

    Bounded reads over the whole plan set (the symbol walk is one ``IN`` query
    per hop), so adding plans adds no statements.
    """
    if not target_files:
        return base
    unread = [path for path in target_files if path not in base.symbols]
    spans = {**base.symbols, **await _symbol_spans(session, repository_id, unread)}
    symbol_ids = {
        symbol
        for suggestion in suggestions
        for file_path, lines in _line_ranges(suggestion).items()
        for symbol in target_symbol_ids(suggestion, file_path, lines, spans.get(file_path, ()))
    }
    return dataclasses.replace(
        base,
        symbols=spans,
        symbol_reach=await reach_into_symbols(
            session, repository_id, symbol_ids, test_files, avoid=base.hubs
        ),
        imports=await imported_names_by_test(session, repository_id, target_files, test_files),
    )


async def repository_checkout(session: AsyncSession, repository_id: str) -> str | None:
    """The repository's checkout path, in one read."""
    return await session.scalar(select(Repository.local_path).where(Repository.id == repository_id))


async def _test_runs(checkout: str | None, test_files: set[str]) -> TestRuns:
    """Where each test runs, from one scan of the checkout's package roots."""
    root = Path(checkout) if checkout else None
    if root is None or not root.is_dir():
        return js_root_runs(test_files)
    # The health pass already scanned this commit's package roots; this reuses it.
    manifests = await asyncio.to_thread(scan_package_manifests, root)
    return await asyncio.to_thread(runs_for_tests, root, manifests, test_files)


async def _timed_targets(
    session: AsyncSession,
    repository_id: str,
    checkout: str | None,
    suggestions: Sequence[RefactoringSuggestion],
) -> dict[str, dict[str, Any]]:
    """The workload ``perf measure`` times for each performance plan's file:
    the entry point or benchmark ``evidence setup`` names for its unit."""
    paths = sorted(
        {s.file_path for s in suggestions if s.refactoring_type == "performance_fix" and s.file_path}
    )
    root = Path(checkout) if checkout else None
    if not paths or root is None or not root.is_dir():
        return {}
    from repowise.core.evidence.runtime_setup import load_runtime_inputs
    from repowise.core.evidence.setup import detect_go_mains, timed_targets
    from repowise.core.test_runners.stacks import detect_repo_stacks

    from ..build_units import load_build_units

    units = await load_build_units(session, repository_id)
    runtime = await load_runtime_inputs(session, repository_id)
    # Both plan finalizers of an update ask, over one tree: the session keeps
    # the first detection and Go main walk. Ceiling: a session held across a
    # working-tree edit keeps what it read; sessions here last one update or one request.
    manifests = frozenset(u.manifest for u in units.units.values())
    key = ("detected_stacks", str(root), manifests)
    stacks = session.info.get(key)
    if stacks is None:
        stacks = session.info[key] = await asyncio.to_thread(detect_repo_stacks, root, units)
    mains_key = ("go_mains", str(root), manifests)
    mains = session.info.get(mains_key)
    if mains is None:
        mains = session.info[mains_key] = await asyncio.to_thread(detect_go_mains, root, stacks)
    return await asyncio.to_thread(
        timed_targets, root, paths, units=units, runtime=runtime, stacks=stacks, go_mains=mains
    )


async def _test_churn(
    session: AsyncSession, repository_id: str, test_files: set[str]
) -> dict[str, int]:
    """90-day commit churn per test file, used to break equal-reach ties."""
    if not test_files:
        return {}
    churn: dict[str, int] = {}
    paths = sorted(test_files)
    for start in range(0, len(paths), _BATCH_SIZE):
        rows = await session.execute(
            select(GitMetadata.file_path, GitMetadata.commit_count_90d)
            .where(GitMetadata.repository_id == repository_id)
            .where(GitMetadata.file_path.in_(paths[start : start + _BATCH_SIZE]))
        )
        for file_path, count in rows:
            if count:
                churn[file_path] = int(count)
    return churn


async def _symbol_spans(
    session: AsyncSession, repository_id: str, files: Sequence[str]
) -> dict[str, list[SymbolSpan]]:
    """Each file's symbol ids with their line spans, in bounded statements."""
    if not files:
        return {}
    spans: dict[str, list[SymbolSpan]] = {}
    # The finalize ranks every plan at once, so *files* can be the whole
    # repository. The statement is issued in fixed-size pieces to stay under the
    # bound-parameter cap; a file appears in one piece, so its order is kept.
    paths = sorted(set(files))
    for start in range(0, len(paths), _BATCH_SIZE):
        rows = await session.execute(
            select(GraphNode.file_path, GraphNode.node_id, GraphNode.start_line, GraphNode.end_line)
            .where(GraphNode.repository_id == repository_id)
            .where(GraphNode.node_type == "symbol")
            .where(GraphNode.file_path.in_(paths[start : start + _BATCH_SIZE]))
        )
        for file_path, node_id, start_line, end_line in rows:
            spans.setdefault(file_path, []).append(
                (node_id, int(start_line or 0), int(end_line or 0))
            )
    return spans


async def plan_rank_inputs(
    session: AsyncSession, repository_id: str, file_path: str
) -> tuple[dict[str, Any], dict[str, float]]:
    """The two rank inputs for one file, as seeks rather than repo reads.

    ``build_recommendations`` wants a metric per path and an in-degree per
    node. Serving one plan used to load every metric row and every graph
    metric in the repository to supply them for a single file.
    """
    metric = (
        await session.execute(
            select(HealthFileMetric).where(
                HealthFileMetric.repository_id == repository_id,
                HealthFileMetric.file_path == file_path,
            )
        )
    ).scalar_one_or_none()
    rows = (
        await session.execute(
            select(GraphMetric.node_id, GraphMetric.in_degree).where(
                GraphMetric.repository_id == repository_id,
                or_(
                    GraphMetric.node_id == file_path,
                    # The separator matters: a bare ``f"{file_path}%"`` also
                    # matches a sibling whose name extends this one, so
                    # ``Component.ts`` would absorb ``Component.tsx``.
                    GraphMetric.node_id.like(f"{file_path}::%"),
                ),
            )
        )
    ).all()
    return (
        {metric.file_path: metric} if metric is not None else {},
        {node_id: float(in_degree or 0.0) for node_id, in_degree in rows},
    )


__all__ = ["hydrate_recommendations", "plan_rank_inputs", "validation_inputs"]
