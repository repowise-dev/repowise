"""Health report writers and the governance findings refresh."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import structlog

# Patchable steps are looked up on the package at call time, so a patch on
# ``repowise.core.pipeline.persist`` reaches this module too.
from repowise.core.pipeline import persist as _persist

from .prune import path_liveness

logger = structlog.get_logger("repowise.core.pipeline.persist")


async def _analyzed_repo_path(session: Any, repo_id: str) -> Path | None:
    """The working tree the health pass scored, read from the repository row.

    The same source :func:`_analyzed_commit` takes HEAD from, so a commit stamp
    and the tree it names cannot disagree. The pipeline result is not that
    source: the resume checkpoint hands ``persist_analysis`` a view of the
    reports only, which carries no path.
    """
    from repowise.core.persistence.models import Repository

    try:
        repo = await session.get(Repository, repo_id)
        local_path = getattr(repo, "local_path", None) if repo else None
        return Path(local_path) if local_path else None
    except Exception:
        return None


async def _analyzed_commit(session: Any, repo_id: str) -> str | None:
    """Live HEAD of the repo being indexed, for stamping health rows.

    Read off disk rather than from ``Repository.head_commit``: the health pass
    just scored the working tree, and the stored column is written by a
    different step whose ordering relative to this one is not guaranteed.
    ``None`` on any failure — an unstamped row reads as "not recorded", which
    is honest, while a wrong sha would not be. Both index paths read it here;
    the pipeline result carries no sha, so the full path used to stamp ``NULL``.
    """
    from repowise.core.workspace.update import get_head_commit

    local_path = await _analyzed_repo_path(session, repo_id)
    return get_head_commit(local_path) if local_path is not None else None


async def leave_out_false_positives(session: Any, repo_id: str) -> None:
    """Score each file with a marked false positive again, without that finding.

    An analysis scores a file before its findings meet the marks people left on
    them, so every writer of an analysis runs this over the rows it wrote. Files
    without such a mark are not touched.
    """
    from sqlalchemy import select

    from repowise.core.analysis.health.governance import GOVERNANCE_BIOMARKERS
    from repowise.core.analysis.health.history_refresh import replace_markers
    from repowise.core.analysis.health.scoring import SCORE_FIELDS
    from repowise.core.persistence.crud import (
        get_detected_findings,
        get_file_language_map,
        get_health_metrics,
    )
    from repowise.core.persistence.models import HealthFinding

    marked = select(HealthFinding.file_path).where(
        HealthFinding.repository_id == repo_id, HealthFinding.status == "false_positive"
    )
    paths = sorted(set((await session.execute(marked)).scalars()))
    if not paths:
        return
    by_path: dict[str, list[Any]] = {}
    for finding in await get_detected_findings(session, repo_id, file_paths=paths):
        if finding.biomarker_type not in GOVERNANCE_BIOMARKERS:
            by_path.setdefault(finding.file_path, []).append(finding)
    languages = await get_file_language_map(session, repo_id)
    for metric in await get_health_metrics(session, repo_id, file_paths=paths):
        rows = by_path.get(metric.file_path, [])
        if not any(row.status == "false_positive" for row in rows):
            continue
        language = languages.get(metric.file_path, "")
        rescored = replace_markers(metric, rows, frozenset(), [], language)
        for name in SCORE_FIELDS:
            setattr(metric, name, getattr(rescored, name))
        for row, finding in zip(rows, rescored.findings, strict=True):
            row.health_impact = finding.health_impact
    await session.flush()


async def snapshot_health_from_store(
    session: Any, repo_id: str, *, rewrite_since: datetime | None = None
) -> bool:
    """Append a ``HealthSnapshot`` built from the repository's stored rows.

    One writer for the full index and the incremental update. A partial report
    cannot be snapshotted directly, because it holds only the changed files and
    a snapshot has to describe the whole repository; the store after the write
    holds exactly that, on both paths. *rewrite_since* is what
    ``save_health_snapshot`` says of it.

    Best-effort: a snapshot that fails to write is logged and never fails the
    run that produced the rows it describes. Returns False only for that failure.
    """
    from sqlalchemy import select

    from repowise.core.analysis.health.ranking import deduction_by_path
    from repowise.core.analysis.health.scoring import compute_kpis
    from repowise.core.analysis.health.trends import snapshot_fields
    from repowise.core.persistence.crud import get_hotspot_file_paths, save_health_snapshot
    from repowise.core.persistence.models import HealthFileMetric, HealthFinding

    try:
        async with session.begin_nested():
            metrics = list(
                (
                    await session.execute(
                        select(HealthFileMetric).where(HealthFileMetric.repository_id == repo_id)
                    )
                )
                .scalars()
                .all()
            )
            if not metrics:
                return True
            findings = list(
                (
                    await session.execute(
                        select(HealthFinding).where(
                            HealthFinding.repository_id == repo_id,
                            HealthFinding.status == "open",
                        )
                    )
                )
                .scalars()
                .all()
            )
            kpis = compute_kpis(
                metrics,
                await get_hotspot_file_paths(session, repo_id),
                deductions=deduction_by_path(findings),
            )
            fields = snapshot_fields(kpis, metrics, findings)
            if fields is not None:
                await save_health_snapshot(
                    session, repo_id, **fields, rewrite_since=rewrite_since
                )
    except Exception as exc:
        logger.warning("health_snapshot_skipped", error=str(exc))
        return False
    return True


def _metric_file_path(metric: Any) -> str | None:
    if hasattr(metric, "file_path"):
        return metric.file_path
    if isinstance(metric, dict):
        return metric.get("file_path")
    return None


def _read_skipped_head(repo_path: Any, rel_path: str) -> bytes | None:
    abs_p = (Path(repo_path) / rel_path) if repo_path is not None else None
    if abs_p is not None and abs_p.is_file():
        try:
            with abs_p.open("rb") as fh:
                return fh.read(4096)
        except OSError:
            return None
    return None


def _read_skipped_manifest_paths(repo_path: Any) -> list[str]:
    """Read paths marked as 'generated' in .repowise/skipped_files.txt."""
    from repowise.core.ingestion.skipped_files import read_skipped_files

    return [row.path for row in read_skipped_files(repo_path) if row.reason == "generated"]


def _collect_skipped_generated_paths(
    skipped_generated_files: list[str] | None,
    traversal_stats: Any,
    repo_path: Any,
) -> list[str]:
    skipped_paths: list[str] = list(skipped_generated_files or ())
    if traversal_stats is not None:
        skipped_paths.extend(getattr(traversal_stats, "generated_files", ()) or ())
    skipped_paths.extend(_read_skipped_manifest_paths(repo_path))
    return skipped_paths


def _build_skipped_generated_metrics(
    skipped_paths: list[str],
    existing_paths: set[str],
    repo_path: Any,
) -> list[Any]:
    if not skipped_paths:
        return []
    from repowise.core.analysis.health.models import HealthFileMetricData
    from repowise.core.code_origin import code_origin

    gen_metrics = []
    for rel_path in sorted(set(skipped_paths)):
        if rel_path in existing_paths:
            continue
        head = _read_skipped_head(repo_path, rel_path)
        origin = (
            code_origin(rel_path, head, repo_root=repo_path) if head is not None else "generated"
        )
        if origin == "generated":
            gen_metrics.append(
                HealthFileMetricData(
                    file_path=rel_path,
                    score=None,
                    max_ccn=None,
                    max_nesting=None,
                    nloc=0,
                    has_test_file=False,
                    is_test=False,
                    code_origin="generated",
                )
            )
    return gen_metrics


def _set_modules(metrics: list[Any], repo_path: Any) -> None:
    """Give each row the module ``backfill_module_attribution`` would, from the same roots."""
    if not metrics or repo_path is None:
        return
    from repowise.core.ingestion.package_roots import module_for
    from repowise.core.ingestion.traverser import FileTraverser

    try:
        roots = FileTraverser(Path(repo_path)).package_root_dirs()
    except Exception as exc:  # the next update gives them one
        logger.warning("generated_modules_skipped", error=str(exc))
        return
    for metric in metrics:
        metric.module = module_for(metric.file_path, roots)


def _reset_generated_metric_row(row: Any, analyzed_commit: str | None) -> None:
    row.code_origin = "generated"
    row.score = None
    row.max_ccn = None
    row.max_nesting = None
    row.nloc = 0
    row.duplication_pct = None
    row.cognitive_complexity = None
    row.has_test_file = False
    row.is_test = False
    if analyzed_commit is not None:
        row.analyzed_commit = analyzed_commit


async def persist_skipped_generated_placeholders(
    session: Any,
    repo_id: str,
    gen_metrics: list[Any] | None = None,
    analyzed_commit: str | None = None,
    *,
    repo_path: Any = None,
    traversal_stats: Any = None,
    skipped_generated_files: list[str] | None = None,
) -> list[str]:
    """Record minimal placeholder rows for skipped generated files (#6303)."""
    if gen_metrics is None:
        paths = _collect_skipped_generated_paths(
            skipped_generated_files, traversal_stats, repo_path
        )
        gen_metrics = _build_skipped_generated_metrics(paths, set(), repo_path)
    if not gen_metrics:
        return []
    from sqlalchemy import delete, select

    from repowise.core.persistence.crud.analysis.index_presence import untriaged
    from repowise.core.persistence.models import HealthFileMetric, HealthFinding

    metric_paths = [m.file_path for m in gen_metrics]
    existing = {
        row.file_path: row
        for row in (
            await session.execute(
                select(HealthFileMetric).where(
                    HealthFileMetric.repository_id == repo_id,
                    HealthFileMetric.file_path.in_(metric_paths),
                )
            )
        )
        .scalars()
        .all()
    }
    _set_modules([m for m in gen_metrics if m.file_path not in existing], repo_path)
    for m in gen_metrics:
        if m.file_path in existing:
            _reset_generated_metric_row(existing[m.file_path], analyzed_commit)
        else:
            session.add(
                HealthFileMetric(
                    repository_id=repo_id,
                    file_path=m.file_path,
                    score=None,
                    max_ccn=None,
                    max_nesting=None,
                    nloc=0,
                    has_test_file=False,
                    is_test=False,
                    code_origin="generated",
                    module=m.module,
                    analyzed_commit=analyzed_commit,
                )
            )
    await session.execute(
        delete(HealthFinding).where(
            HealthFinding.repository_id == repo_id,
            HealthFinding.file_path.in_(metric_paths),
            untriaged(HealthFinding),
        )
    )
    await session.flush()
    return metric_paths


_save_skipped_generated_placeholders = persist_skipped_generated_placeholders


async def _persist_health_subsystems(
    session: Any,
    repo_id: str,
    hr: Any,
    *,
    analyzed_commit: str | None,
    repo_path: Any,
    refresh_governance: bool,
    compose_queue: bool = True,
) -> None:
    from repowise.core.analysis.lineage import similar_by_source
    from repowise.core.evidence.hotness import refresh_symbol_hotness
    from repowise.core.persistence.crud import (
        PayoffContext,
        finalize_performance_opportunities,
        finalize_refactoring_opportunities,
        save_health_findings,
        save_refactoring_suggestions,
        write_function_facts,
    )
    from repowise.core.persistence.crud.analysis.health import save_model_reads

    findings = list(getattr(hr, "findings", None) or [])
    async with session.begin_nested():
        await save_health_findings(session, repo_id, findings)
        await save_model_reads(session, repo_id, hr)
        await leave_out_false_positives(session, repo_id)
        await save_refactoring_suggestions(
            session,
            repo_id,
            [
                s
                for s in (getattr(hr, "refactoring_suggestions", None) or [])
                if getattr(s, "refactoring_type", None) != "performance_fix"
            ],
            payoff=PayoffContext(
                fact_rows=getattr(hr, "function_facts", None),
                is_live=path_liveness(repo_path),
                commit=analyzed_commit,
            ),
        )
        fact_rows = getattr(hr, "function_facts", None)
        if fact_rows is not None:
            await write_function_facts(
                session,
                repo_id,
                fact_rows,
                roles=getattr(hr, "execution_roles", None),
                tests=getattr(hr, "function_tests", None),
                # Set by an update that left the changed files' own pass out.
                renames=getattr(hr, "renamed_paths", None),
                pruned=getattr(hr, "departed_functions", ()),
                commit=analyzed_commit,
                similar=similar_by_source(repo_path, getattr(hr, "base_commit", None)),
            )
        await refresh_symbol_hotness(
            session, repo_id, head_commit=analyzed_commit, repo_path=repo_path
        )
        await finalize_performance_opportunities(
            session,
            repo_id,
            analyzed_commit=analyzed_commit,
            plan_policy=getattr(hr, "performance_plan_policy", None),
            execution_roles=getattr(hr, "execution_roles", None),
        )
        if refresh_governance:
            await _refresh_governance_best_effort(session, repo_id)
        # Fold the plans just written into per-file opportunities. Last in the
        # savepoint because it composes over the stored rows, so it has to see
        # the reconciliation above rather than the detector output.
        if compose_queue:
            await finalize_refactoring_opportunities(
                session, repo_id, analyzed_commit=analyzed_commit
            )


def _scored_nothing(report: Any) -> bool:
    """Whether *report* comes from a broken pass: one that scored nothing is that,
    not a clean repository, and must not replace the stored rows."""
    return not getattr(report, "metrics", None) and not getattr(report, "findings", None)


async def _save_function_churn(session: Any, repo_id: str, report: Any) -> None:
    """The bar function hotspots were judged by, and the changes it comes from.

    An index run without blame has no changes: the older ones go, since its rows do
    not follow from them, and the bar stays for the next update to score against.
    """
    from repowise.core.persistence.crud import set_repo_function_churn

    await set_repo_function_churn(
        session,
        repo_id,
        getattr(report, "function_churn", None),
        getattr(report, "repo_function_mod_p80", None),
    )


async def save_scores_and_findings(
    session: Any, repo_id: str, report: Any, *, analyzed_commit: str | None, repo_path: Any
) -> bool:
    """Store a rescore of every file in an index whose decisions are already
    stored, and add a snapshot. False when a broken pass left all as it was.

    The findings replace deletes every open finding, so all that an index derives
    from them (governance findings, plans, both queues) is written again too.
    """
    from repowise.core.persistence.crud import save_health_metrics

    if _scored_nothing(report):
        return False
    await save_health_metrics(
        session, repo_id, list(report.metrics or []), analyzed_commit=analyzed_commit
    )
    # A pass that could not read git says nothing about the index's own counts.
    if getattr(report, "function_churn", None) is not None:
        await _save_function_churn(session, repo_id, report)
    await persist_skipped_generated_placeholders(
        session, repo_id, repo_path=repo_path, analyzed_commit=analyzed_commit
    )
    await _persist_health_subsystems(
        session,
        repo_id,
        report,
        analyzed_commit=analyzed_commit,
        repo_path=repo_path,
        refresh_governance=True,
    )
    await snapshot_health_from_store(session, repo_id)
    return True


async def save_full_health_report(
    session: Any,
    repo_id: str,
    health_report: Any,
    *,
    analyzed_commit: str | None,
    repo_path: Any = None,
    refresh_governance: bool = False,
    traversal_stats: Any = None,
    skipped_generated_files: list[str] | None = None,
    compose_queue: bool = True,
) -> bool:
    """Full-replace a repository's health rows and everything derived from them.

    Both callers that re-score every file land here: the analysis phase of an
    index, and the update command's periodic/config-triggered re-score. The
    metrics, the findings, the non-performance refactoring suggestions and the
    two materialized read models move together, so a re-score cannot leave the
    queues describing findings that were deleted out from under them.

    ``analyzed_commit`` stamps the metric rows and the read models with the
    commit these scores were computed against; ``None`` reads as "not
    recorded", which is honest, while a wrong sha would not be. ``repo_path``
    lets a plan whose file is gone read as deleted.

    ``refresh_governance`` rebuilds the governance findings, which the findings
    replace below deletes, before the refactoring queue is folded, so the queue
    is composed once. For a caller whose decisions are already stored (the
    update's re-score); the index stores its decisions after this writer.
    """
    from repowise.core.persistence.crud import (
        save_health_metrics,
    )

    hr = health_report
    metrics = list(getattr(hr, "metrics", None) or [])
    # Store origin for skipped generated files so origin_clause holds them out (#6303).
    skipped_paths = _collect_skipped_generated_paths(
        skipped_generated_files, traversal_stats, repo_path
    )
    existing_paths = {p for m in metrics if (p := _metric_file_path(m)) is not None}
    gen_metrics = _build_skipped_generated_metrics(skipped_paths, existing_paths, repo_path)
    if _scored_nothing(hr):
        # Every write below replaces the repository's rows wholesale, so
        # honouring an empty report would delete every metric, resolve every
        # open plan a person has triaged, and empty both queues on the strength
        # of a parse failure or an exclude pattern that matched everything.
        # Minimal placeholders are recorded without wholesale replacement (#6303).
        if gen_metrics:
            await _save_skipped_generated_placeholders(
                session, repo_id, gen_metrics, analyzed_commit, repo_path=repo_path
            )
        return False

    if gen_metrics:
        _set_modules(gen_metrics, repo_path)
        metrics.extend(gen_metrics)

    await save_health_metrics(session, repo_id, metrics, analyzed_commit=analyzed_commit)
    await _save_function_churn(session, repo_id, hr)
    await _persist_health_subsystems(
        session,
        repo_id,
        hr,
        analyzed_commit=analyzed_commit,
        repo_path=repo_path,
        refresh_governance=refresh_governance,
        compose_queue=compose_queue,
    )
    return True


async def _refresh_governance_best_effort(session: Any, repo_id: str) -> None:
    """Governance refresh inside the health savepoint; a failure keeps the health rows.

    The refresh runs in its own savepoint, so a failure rolls back only its
    half-written replace.
    """
    try:
        await _persist.refresh_governance_findings(session, repo_id, recompose_queue=False)
    except Exception as exc:
        logger.warning("governance_findings_skipped", error=str(exc))


async def _governance_rows(session: Any, repo_id: str) -> list[tuple]:
    """What the refactoring queue can read of the stored governance findings."""
    from sqlalchemy import select

    from repowise.core.analysis.health.governance import GOVERNANCE_BIOMARKERS
    from repowise.core.persistence.models import HealthFinding as Finding

    rows = await session.execute(
        select(
            Finding.public_id,
            Finding.file_path,
            Finding.severity,
            Finding.health_impact,
            Finding.line_start,
            Finding.reason,
            Finding.status,
        ).where(
            Finding.repository_id == repo_id,
            Finding.biomarker_type.in_(list(GOVERNANCE_BIOMARKERS)),
        )
    )
    return sorted(map(tuple, rows), key=repr)


async def refresh_governance_findings(
    session: Any, repo_id: str, *, recompose_queue: bool = True
) -> int:
    """Rebuild the governance findings from the stored decisions and health rows.

    Every writer that runs the governance pass comes through here: the index
    after its decisions are stored, the update after its decision steps, and
    the full health re-score, whose findings replace deletes these rows along
    with every other open finding. Returns the number of findings written.

    ``recompose_queue`` re-folds the refactoring queue when the stored rows
    moved, a last one that went included: it is composed over the stored
    findings and was built before this write. Only that queue: the performance
    finalizer reads ``performance`` findings, and every governance biomarker
    is ``organizational``. A caller that finalizes the queue next anyway
    passes ``False``.
    """
    from sqlalchemy import select

    from repowise.core.analysis.health.governance import build_governance_findings
    from repowise.core.persistence.crud import (
        finalize_refactoring_opportunities,
        get_decision_health_summary,
        get_scored_file_paths,
        replace_governance_findings,
    )
    from repowise.core.persistence.crud.decision_private import servable_rows
    from repowise.core.persistence.models import DecisionRecord

    # One savepoint: the replace deletes before it inserts, and the queue
    # reconciles as a whole, so a failure must leave neither half-written.
    async with session.begin_nested():
        decisions = list(
            (
                await session.execute(
                    select(DecisionRecord).where(
                        DecisionRecord.repository_id == repo_id, await servable_rows(session)
                    )
                )
            )
            .scalars()
            .all()
        )
        findings = build_governance_findings(
            health_summary=await get_decision_health_summary(session, repo_id),
            decisions=decisions,
            scored_paths=await get_scored_file_paths(session, repo_id),
        )
        before = await _governance_rows(session, repo_id) if recompose_queue else None
        await replace_governance_findings(session, repo_id, findings)
        if recompose_queue and before != await _governance_rows(session, repo_id):
            await finalize_refactoring_opportunities(
                session, repo_id, analyzed_commit=await _persist._analyzed_commit(session, repo_id)
            )
    if findings:
        logger.info("governance_findings_persisted", repo_id=repo_id, count=len(findings))
    return len(findings)
