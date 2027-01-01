"""Full-replace health re-score of every file, reading git metadata from the store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import structlog

from ._common import LogFn, _noop_log

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class RescoreCoverage:
    """Coverage for a health re-score, and whether it replaces what is stored."""

    coverage_map: dict[str, dict] = field(default_factory=dict)
    files: list[Any] = field(default_factory=list)
    source_format: str | None = None
    # True for a reingestion, including an empty one that must clear stored rows.
    authoritative: bool = False
    # How the reingested report mapped (``CoverageProvenance``); None when reused.
    provenance: Any = None


@dataclass(frozen=True)
class LeftOutPass:
    """The changed files' own health pass, which an update leaves out when it re-scores
    every file: what the re-score needs of the change, and the pass, should that fail."""

    file_diffs: Sequence[Any]
    base_ref: str | None
    #: This update's blame of the changed files (``transient_git_signals``).
    blame: Mapping[str, dict[str, Any]]
    #: The changed files whose complexity this update measured (``run_partial_analysis``).
    measured: Collection[str]
    analyze: Callable[[], Any]

    @property
    def added(self) -> bool:
        """Whether the index now has a file it did not have."""
        return any(fd.status in ("added", "renamed") for fd in self.file_diffs)


async def coverage_for_rescore(
    session: Any,
    repo_id: str,
    repo_path: Path,
    parsed_files: list[Any],
    *,
    added: bool = False,
    log: LogFn | None = None,
) -> RescoreCoverage:
    """Coverage to feed a health re-score, preserved across updates.

    Re-discover and re-resolve the reports when one was written after the
    last ingest (``CoverageConfig.reingest``; ``coverage.reingest_on_update``
    forces it on or off), else reload the rows already persisted.
    """
    from repowise.core.analysis.health.coverage import CoverageConfig
    from repowise.core.persistence.crud import load_coverage_map
    from repowise.core.pipeline.incremental.loaders import coverage_reports_to_reread
    from repowise.core.repo_config import load_repo_config

    cfg = CoverageConfig.from_repo_config(load_repo_config(repo_path))

    # ``None`` keeps the stored rows (e.g. from `coverage add`).
    reports = await coverage_reports_to_reread(
        session, repo_id, Path(repo_path), cfg, added=added
    )
    if reports is not None:
        # Reingestion is authoritative. Falling back to old rows when a report
        # disappeared (or now maps to nothing) makes this config refresh differ
        # from a clean index and then incorrectly stamps stale data current.
        return _reingested_coverage(repo_path, reports, parsed_files, cfg, log or _noop_log)

    coverage_map = await load_coverage_map(session, repo_id)
    source_format = next((e["source_format"] for e in coverage_map.values()), None)
    return RescoreCoverage(coverage_map, source_format=source_format)


def _reingested_coverage(
    repo_path: Path, reports: Any, parsed_files: list[Any], cfg: Any, log: LogFn
) -> RescoreCoverage:
    """The re-read reports resolved onto this run's files. When nothing maps, no file and
    what the reports did name, which says why and when to read them again."""
    from repowise.core.analysis.health.coverage import build_coverage_map

    if not reports:
        return RescoreCoverage(authoritative=True)
    resolved, _errors = build_coverage_map(
        repo_path,
        list(reports),
        {pf.file_info.path for pf in parsed_files},
        coverage_format=cfg.format,
        strip_prefix=cfg.strip_prefix,
        path_prefix=cfg.path_prefix,
        report_prefixes=reports,
        ignore=cfg.ignore,
    )
    log(f"Re-read coverage from {len(reports)} report(s): {len(resolved.files)} file(s) stored")
    if stale := resolved.alignment.warning():
        log(f"[yellow]{stale}[/yellow]")
    return RescoreCoverage(
        resolved.coverage_map,
        resolved.files,
        resolved.source_format,
        authoritative=True,
        provenance=resolved.provenance,
    )


async def rescore_health_from_store(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    exclude_patterns: list[str],
    *,
    log: LogFn | None = None,
    timings: Any = None,
    snapshot: bool = False,
    rewrite_since: datetime | None = None,
    left_out: LeftOutPass | None = None,
) -> Any:
    """Re-score every file's health against the stored git metadata; return the report.

    Used when a config change or the periodic decay cadence needs *every* file
    re-scored, not just the changed ones. The metadata is already persisted, so
    the analyzer reads it from the store (accurate churn, ownership and
    co-change) instead of a changed-only map. Excluded rows are dropped from
    both the store and the analyzer input; metrics and findings are
    full-replaced so rows for newly excluded files disappear.

    The caller supplies an already-built *graph_builder* / *parsed_files* so the
    graph is rebuilt at most once per update. Stages record ``rescore.*`` rows
    in *timings* (a ``PhaseTimings``), apart from the update's own
    ``analysis.health.*`` pass.

    ``snapshot`` appends a health snapshot of the re-scored store. A caller whose
    update may have taken one already, with the changed-files health write, passes
    the moment before that write as ``rewrite_since``: that snapshot mixes new
    scores with old ones, and gets the re-scored values.
    ``left_out`` is the pass over the changed files this one stands for: without its
    blame and diff, what is stored of those files would be replayed.
    """
    import pathspec

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import get_repo_function_churn, get_repo_function_mod_p80
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.pipeline.index_persistence import (
        IndexWrite,
        apply_index_persistence,
        publish_index_persistence,
    )
    from repowise.core.pipeline.phase_timing import timed

    from .graph_seed import save_health_usage

    log = log or _noop_log
    blame = left_out.blame if left_out is not None else {}
    stage_timings = timings.scoped("rescore.") if timings is not None else None
    exclude_spec = (
        pathspec.PathSpec.from_lines("gitwildmatch", exclude_patterns) if exclude_patterns else None
    )
    engine = create_engine(resolve_db_url(Path(repo_path)))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            with timed(stage_timings, "inputs"):
                git_meta_map, excluded_paths = await _load_git_meta(
                    session, repo.id, repo_path, parsed_files, exclude_spec, blame
                )
                stored_blame_findings = await _stored_blame_findings(session, repo.id)
                stored_function_churn, _ = await get_repo_function_churn(session, repo.id)
                stored_bar = await get_repo_function_mod_p80(session, repo.id)
                _drop_outdated(blame, stored_blame_findings, stored_function_churn or {})
                coverage = await coverage_for_rescore(
                    session,
                    repo.id,
                    repo_path,
                    parsed_files,
                    added=left_out is not None and left_out.added,
                    log=log,
                )
            report = _analyze(
                repo_path,
                graph_builder,
                parsed_files,
                git_meta_map,
                stored_blame_findings,
                stored_function_churn,
                stored_bar,
                coverage,
                stage_timings,
            )
            if stored_function_churn is None:
                # The changed files' blame alone is not the repository's counts.
                report.function_churn = None
            if left_out is not None:
                report.follow_change(left_out.file_diffs, left_out.base_ref)
            log(
                f"Health re-score: [cyan]{len(parsed_files)} files[/cyan], "
                f"[yellow]{len(report.findings)} findings[/yellow]"
            )
            await _save_rescore(
                session,
                repo,
                repo_path,
                graph_builder,
                parsed_files,
                report,
                coverage,
                stage_timings,
            )
            # The analysis stamped each symbol's complexity; store it as init does.
            from repowise.core.pipeline.persist import persist_symbol_analysis

            await persist_symbol_analysis(session, repo.id, parsed_files)
            # An empty report writes nothing (``save_full_health_report``).
            if snapshot and (report.metrics or report.findings):
                from repowise.core.pipeline.persist import snapshot_health_from_store

                await snapshot_health_from_store(
                    session, repo.id, rewrite_since=rewrite_since
                )
            repo_id = repo.id
            await apply_index_persistence(
                session,
                repo_id,
                IndexWrite("incremental", parsed_files, deleted_paths=tuple(excluded_paths)),
            )
    finally:
        await engine.dispose()
    await publish_index_persistence(repo_id, Path(repo_path))
    if left_out is not None:
        # Judged by the graph this update just saved; another caller's may not be the stored one.
        save_health_usage(repo_path, report)
    return report


async def score_left_out(
    repo_path: Any,
    left_out: LeftOutPass,
    parsed_files: list,
    *,
    failed_steps: list[str] | None = None,
    degraded: list[str] | None = None,
    rewrite_since: datetime | None = None,
    log: LogFn | None = None,
) -> None:
    """Run and store the pass *left_out* for a re-score that failed.

    The stored rows are then those of an update without a re-score. When this fails too,
    or could not read all, *failed_steps* and *degraded* name it as that update would.
    ``rewrite_since`` is :func:`rescore_health_from_store`'s.
    """
    log = log or _noop_log
    if not left_out.file_diffs:
        await _check_run_evidence(repo_path, log)
        return
    try:
        # In a thread of its own: the command line's pass runs an event loop for its reads.
        report = await asyncio.to_thread(left_out.analyze)
        if report is not None:
            await _store_left_out(repo_path, left_out, report, parsed_files, rewrite_since)
        scored = report is not None and not report.incomplete
    except Exception as exc:
        log(f"[yellow]Health of the changed files not stored: {exc}[/yellow]")
        report, scored = None, False
    if report is None:
        await _check_run_evidence(repo_path, log)
    if not scored:
        if failed_steps is not None:
            failed_steps.append("Health analysis")
        if degraded is not None:
            degraded.append("Health analysis: the changed files were not all scored")


async def _store_left_out(
    repo_path: Any,
    left_out: LeftOutPass,
    report: Any,
    parsed_files: list,
    rewrite_since: datetime | None,
) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud.analysis.function_facts import settle_gone_rows
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.pipeline.index_persistence import (
        IndexWrite,
        apply_index_persistence,
        publish_index_persistence,
    )
    from repowise.core.pipeline.persist import (
        _FileLiveness,
        persist_symbol_analysis,
        refresh_governance_findings,
        snapshot_health_from_store,
    )

    from .graph_seed import save_health_usage
    from .health import compose_refactoring_queue, persist_partial_health
    from .loaders import gone_files

    changed = {fd.path for fd in left_out.file_diffs}
    unmeasured = changed.difference(left_out.measured)
    engine = create_engine(resolve_db_url(Path(repo_path)))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name=repo_path.name, local_path=str(repo_path))
            repo_id = repo.id
            await persist_symbol_analysis(
                session, repo_id, [pf for pf in parsed_files if pf.file_info.path in unmeasured]
            )
            owed = await persist_partial_health(
                session, repo_id, report, repo_path, compose_queue=False
            )
            if not report.incomplete:
                # The prune kept them for the write above to read. One not committed waits on.
                gone = gone_files(left_out.file_diffs, parsed_files)
                waiting = _FileLiveness(repo_path).named_again(gone, owed=False)
                await settle_gone_rows(session, repo_id, gone, waiting)
            await snapshot_health_from_store(session, repo_id, rewrite_since=rewrite_since)
            # Both read the health rows, and ran before these were there.
            await refresh_governance_findings(session, repo_id, recompose_queue=not owed)
            if owed:
                await compose_refactoring_queue(session, repo_id)
            await apply_index_persistence(
                session,
                repo_id,
                IndexWrite("incremental", parsed_files, changed_paths=tuple(sorted(changed))),
            )
    finally:
        await engine.dispose()
    await publish_index_persistence(repo_id, Path(repo_path))
    save_health_usage(repo_path, report)


async def _check_run_evidence(repo_path: Any, log: LogFn) -> None:
    """Code seen running must not read as safe to delete. The health writers see to that;
    neither ran, so the stored facts decide."""
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path, refresh_ran_findings
    from repowise.core.persistence.database import resolve_db_url

    engine = create_engine(resolve_db_url(Path(repo_path)))
    try:
        async with get_session(create_session_factory(engine)) as session:
            if repo := await get_repository_by_path(session, str(repo_path)):
                await refresh_ran_findings(session, repo.id)
    except Exception as exc:
        log(f"[yellow]Run evidence not checked: {exc}[/yellow]")
    finally:
        await engine.dispose()


def _drop_outdated(blame: Mapping[str, Any], *stored: dict[str, Any]) -> None:
    """Take the files this update blamed out of what the index had *stored* of them.

    Also where the new blame is not one health scores: a file that is now too large, or
    has too few commits, has no blame findings and no counts in a fresh index.
    """
    for path in blame:
        for by_path in stored:
            by_path.pop(path, None)


async def _load_git_meta(
    session: Any,
    repo_id: str,
    repo_path: Any,
    parsed_files: list,
    exclude_spec: Any,
    blame: Mapping[str, dict[str, Any]] | None = None,
) -> tuple[dict, list[str]]:
    """Stored git metadata for the analyzer, and the excluded paths deleted from the store."""
    from sqlalchemy import select

    from repowise.core.analysis.health.history_refresh import git_meta_rows_to_map
    from repowise.core.persistence.crud import recompute_git_percentiles
    from repowise.core.persistence.crud._shared import _batch_delete_in
    from repowise.core.persistence.models import GitMetadata
    from repowise.core.pipeline.resume.rehydrate import (
        attach_commit_set_blame,
        attach_stored_commit_shas,
    )
    from repowise.core.workspace.update.state import read_repo_state

    of_repo = GitMetadata.repository_id == repo_id
    excluded_paths: list[str] = []
    if exclude_spec is not None:
        stored = await session.scalars(select(GitMetadata.file_path).where(of_repo))
        excluded_paths = [path for path in stored if exclude_spec.match_file(path)]
    if excluded_paths:
        await _batch_delete_in(
            session,
            GitMetadata,
            GitMetadata.file_path,
            excluded_paths,
            prefilter=(of_repo,),
        )
        # The files left were ranked among the deleted ones, which hid hotspots.
        await recompute_git_percentiles(session, repo_id)
    git_rows = await session.scalars(select(GitMetadata).where(of_repo))

    # Every stored column, so a gate added with a new column reaches the
    # detectors here as it does on a full index.
    git_meta_map = git_meta_rows_to_map(git_rows)
    for path, signals in (blame or {}).items():
        if path in git_meta_map:
            git_meta_map[path].update(signals)
    # No blame index of the other files, so Split File reads the stored commit sets,
    # and blames once the candidates stored before the sets existed.
    await attach_stored_commit_shas(session, repo_id, git_meta_map)
    attach_commit_set_blame(
        repo_path,
        git_meta_map,
        parsed_files,
        git_tier=read_repo_state(Path(repo_path)).get("git_tier"),
    )
    return git_meta_map, excluded_paths


async def _stored_blame_findings(session: Any, repo_id: str) -> dict[str, list[Any]]:
    """Stored blame-marker findings by file, so the analyzer can reuse them."""
    from sqlalchemy import select

    from repowise.core.analysis.health.history_refresh import BLAME_MARKERS
    from repowise.core.persistence.models import HealthFinding

    by_file: dict[str, list[Any]] = {}
    for finding in (
        await session.execute(
            select(HealthFinding).where(
                HealthFinding.repository_id == repo_id,
                HealthFinding.biomarker_type.in_(BLAME_MARKERS),
            )
        )
    ).scalars():
        by_file.setdefault(finding.file_path, []).append(finding)
    return by_file


def _analyze(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    git_meta_map: dict,
    stored_blame_findings: dict[str, list[Any]],
    stored_function_churn: dict[str, list[Any]] | None,
    stored_bar: int | None,
    coverage: RescoreCoverage,
    stage_timings: Any,
) -> Any:
    """The whole-repo health report over the stored history."""
    from repowise.core.analysis.communities import file_community_labels
    from repowise.core.analysis.health import HealthAnalyzer
    from repowise.core.analysis.health.config import HealthConfig

    analyzer = HealthAnalyzer(
        graph_builder.graph(),
        git_meta_map=git_meta_map,
        parsed_files=parsed_files,
        community_label_map=file_community_labels(graph_builder),
        coverage_map=coverage.coverage_map,
        duplication_cache_dir=Path(repo_path) / ".repowise",
        repo_root=repo_path,
        stored_blame_findings=stored_blame_findings,
        stored_function_churn=stored_function_churn,
    )
    analyzer_config = HealthConfig.analyzer_config(
        repo_path, [pf.file_info.path for pf in parsed_files]
    )
    return analyzer.analyze(
        analyzer_config,
        timings=stage_timings,
        # With every file's counts the pass takes the bar from them.
        repo_function_mod_p80=stored_bar if stored_function_churn is None else None,
    )


async def _save_rescore(
    session: Any,
    repo: Any,
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    report: Any,
    coverage: RescoreCoverage,
    stage_timings: Any,
) -> None:
    """Write the report with the full-index writer, then what it derives from."""
    from repowise.core.code_origin import origins_of
    from repowise.core.persistence.crud import replace_git_function_blame_for_files
    from repowise.core.pipeline.persist import (
        persist_entries,
        persist_graph_nodes,
        save_full_health_report,
    )
    from repowise.core.pipeline.phase_timing import timed
    from repowise.core.workspace.update import get_head_commit

    from .recent_counts import recount_recent_commits

    # Graph nodes first: the plan annotations the writer below stores
    # read each symbol's ``public_api`` from them.
    with timed(stage_timings, "persist.graph_nodes"):
        await persist_graph_nodes(session, repo.id, graph_builder)

    # Same writer the index's analysis phase uses, so a re-score leaves the
    # derived queues agreeing with the findings it just replaced. HEAD comes
    # off disk: this pass scored the working tree, and the stored column is
    # written by a step whose ordering is not guaranteed. It replaces every
    # open finding, the governance ones too, and rebuilds those before folding
    # the refactoring queue once.
    origins_before = await _stored_origins(session, repo.id)
    with timed(stage_timings, "persist.health"):
        await save_full_health_report(
            session,
            repo.id,
            report,
            analyzed_commit=get_head_commit(Path(repo_path)),
            repo_path=repo_path,
            refresh_governance=True,
        )
    origins = await _stored_origins(session, repo.id)
    # Judged as an earlier read would have, a file it had no row for by its path.
    judged = origins_of(origins, origins_before)
    moved = {path: origin for path, origin in origins.items() if judged[path] != origin}
    if moved:
        await _reread_by_origin(session, repo.id, repo_path, graph_builder, moved)
        await persist_entries(session, repo.id, graph_builder, parsed_files)
    # Rows for the files blamed above, so the next re-score reads them.
    await replace_git_function_blame_for_files(
        session, repo.id, report.function_blame_rows, file_paths=report.function_blame_files
    )
    with timed(stage_timings, "persist.recent_counts"):
        await recount_recent_commits(session, repo.id, repo_path)
    if coverage.authoritative:
        await _save_reingested_coverage(session, repo, repo_path, coverage)


async def _stored_origins(session: Any, repo_id: str) -> dict[str, str]:
    """The stored ``code_origin`` of each scored file."""
    from sqlalchemy import select

    from repowise.core.persistence.models import HealthFileMetric

    rows = await session.execute(
        select(HealthFileMetric.file_path, HealthFileMetric.code_origin).where(
            HealthFileMetric.repository_id == repo_id
        )
    )
    return {path: origin for path, origin in rows if origin}


async def _reread_by_origin(
    session: Any, repo_id: str, repo_path: Any, graph_builder: Any, moved: dict[str, str]
) -> None:
    """Read the routes and the statement sites again, unless this run already read
    them by the origins that *moved*.

    Both leave out files by their stored origin, and this run may have read them
    before the re-score wrote the new ones. A read that fails is undone alone and
    leaves its stamp cleared, so the next update reads.
    """
    from repowise.core.persistence.crud.http_routes import stamp_routes_fingerprint
    from repowise.core.persistence.crud.statement_sites import stamp_sites_fingerprint
    from repowise.core.workspace.repo_routes import refresh_route_table
    from repowise.core.workspace.statement_sites import refresh_statement_sites

    for table, clear, refresh in (
        ("http_routes", stamp_routes_fingerprint, refresh_route_table),
        ("statement_sites", stamp_sites_fingerprint, refresh_statement_sites),
    ):
        read_by = graph_builder.origins_read_by.get(table)
        if read_by is not None and all(read_by.get(p) == origin for p, origin in moved.items()):
            continue
        await clear(session, repo_id, None)
        try:
            async with session.begin_nested():
                await refresh(session, repo_id, repo_path, changed_paths=())
        except Exception as exc:
            logger.warning("stored_table_not_refreshed", table=table, error=repr(exc))


async def _save_reingested_coverage(
    session: Any, repo: Any, repo_path: Any, coverage: RescoreCoverage
) -> None:
    """Store the re-read coverage, stamped with the commit it measured."""
    from repowise.core.analysis.health.coverage import live_head_commit, measurement_commit
    from repowise.core.persistence.crud import save_coverage_files

    # A report older than the last commit measures the tree as of its own
    # date, so the stamp moves back to that commit (issue #3901).
    live_head = live_head_commit(repo_path, repo)
    await save_coverage_files(
        session,
        repo.id,
        coverage.files,
        source_format=coverage.source_format or "lcov",
        ingested_commit_sha=measurement_commit(
            repo_path,
            getattr(coverage.provenance, "measured_at", None),
            live_head,
        ),
        provenance=coverage.provenance,
    )
