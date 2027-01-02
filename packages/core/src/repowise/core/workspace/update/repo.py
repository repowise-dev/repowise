"""Single-repo index refresh: the incremental path with a full-pipeline fallback."""

from __future__ import annotations

import asyncio
import functools
import json as _json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from ...gc_pause import full_gc_spaced
from ...ingestion.git_indexer import GIT_HISTORY_VERSION_KEY, git_history_stale
from ...ingestion.git_indexer._constants import _DEFAULT_COMMIT_LIMIT
from ...pipeline.incremental.prune import (
    PRUNE_HOLD_MESSAGE,
    PRUNE_REFUSED_AT,
    PruneHoldError,
    standing_hold,
)
from ...pipeline.uncommitted_reads import redone_paths, undone_reads, with_undone
from .state import commit_exists, get_head_commit, member_error, read_repo_state

if TYPE_CHECKING:
    from ...pipeline.incremental.rescore import LeftOutPass
    from ...pipeline.persist import HeldPrune

_log = logging.getLogger("repowise.workspace.update")


async def _merged_repo_excludes(
    repo_path: Path,
    extra_exclude_patterns: list[str] | None = None,
) -> list[str]:
    """config.yaml excludes, else a legacy settings copy, plus *extra_exclude_patterns*.

    The legacy copy (``settings_json`` from before the web UI wrote
    config.yaml) applies only while the file lacks the key. Local indexes read
    it straight from the repo-local ``wiki.db`` (cheaper than an engine for one
    row); a configured shared database is the source of truth instead.
    """
    from ...persistence.database import get_configured_db_url
    from ...repo_config import resolve_file_settings

    configured_url = get_configured_db_url()
    if configured_url is None:
        settings_json = _local_settings_json(repo_path)
    else:
        settings_json = await _configured_settings_json(configured_url, repo_path)

    stored = _settings_excludes(settings_json) if settings_json else {}
    saved = resolve_file_settings(repo_path, stored).get("exclude_patterns") or []
    merged = [p for p in saved if isinstance(p, str)] + list(extra_exclude_patterns or [])
    return list(dict.fromkeys(merged))


def _local_settings_json(repo_path: Path) -> str | None:
    """``settings_json`` from the repo-local ``wiki.db``, or ``None``."""
    db_path = repo_path / ".repowise" / "wiki.db"
    if not db_path.is_file():
        return None
    try:
        with closing(sqlite3.connect(str(db_path))) as conn:
            row = conn.execute("SELECT settings_json FROM repositories LIMIT 1").fetchone()
        if row and row[0]:
            return row[0]
    except Exception:
        _log.debug("Could not read repo settings from local wiki.db", exc_info=True)
    return None


async def _configured_settings_json(configured_url: str, repo_path: Path) -> str | None:
    """``settings_json`` of this repo's row in the configured database, or ``None``."""
    from ...persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from ...persistence.crud import get_repository_by_path

    settings_json: str | None = None
    try:
        engine = create_engine(configured_url)
        try:
            await init_db(engine)
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is not None and repo.settings_json:
                    settings_json = repo.settings_json
        finally:
            await engine.dispose()
    except Exception:
        _log.warning(
            "Could not read repo settings from the shared database; "
            "saved exclude patterns not applied",
            exc_info=True,
        )
    return settings_json


def _settings_excludes(settings_json: str) -> dict[str, Any]:
    """``{"exclude_patterns": ...}`` from *settings_json* when it has them, else ``{}``."""
    try:
        settings = _json.loads(settings_json)
    except Exception:
        _log.warning(
            "Could not parse settings_json; saved exclude patterns not applied", exc_info=True
        )
        return {}
    if isinstance(settings, dict) and "exclude_patterns" in settings:
        return {"exclude_patterns": settings["exclude_patterns"]}
    return {}


@dataclass
class RepoUpdateResult:
    """Result of updating a single repo within a workspace."""

    alias: str
    updated: bool  # True if an update was performed
    skipped_reason: str | None = None  # "up_to_date", "missing_directory", etc.
    # How long the winning update had held the lock, when this repo deferred to
    # one. Carried on the result because the caller reports the deferral and
    # the age is the part that tells a slow update apart from a wedged one.
    lock_age_seconds: float | None = None
    file_count: int = 0
    symbol_count: int = 0
    error: str | None = None
    first_time_indexed: bool = False  # True if this run was a first-time index
    # Why an earlier update's repair was given up, with the re-index command.
    repair_dropped: str | None = None
    # state.json "knowledge_graph" summary block when this run refreshed the
    # KG; None means the persisted block is still current. State-file writes
    # stay with the caller, so the block rides on the result.
    kg_state: dict[str, Any] | None = None
    # Repo-relative paths this run indexed from the working tree rather than
    # from a commit. Persisted as state.json "working_tree_paths" so the next
    # run can tell which of them have since been reverted or deleted — working
    # tree state has no ``last_sync_commit`` to diff against. A commit-anchored
    # run only drops the paths it settled; None leaves the stored list alone.
    working_tree_paths: list[str] | None = None
    # The files this run redid from disk, None when it redid none. Its caller asks git
    # which are uncommitted and has them stored (``pipeline.uncommitted_reads``).
    redone_paths: set[str] | None = None
    uncommitted_reads: dict[str, bool] | None = None
    # Seconds per phase of the incremental path (``PhaseTimings.totals``):
    # ``run`` for the whole update and the CLI update's phase names below it.
    # None on every other path.
    phase_timings: dict[str, float] | None = None
    # CPU seconds beside them (``PhaseTimings.cpu_totals``).
    phase_cpu_seconds: dict[str, float] | None = None
    # False when inferring newly supported extensions failed, keeping the stamp absent.
    stamp_languages: bool = True
    # True when this run walked the whole git history and persisted every row,
    # so the caller stamps ``git_history_version``.
    git_history_refreshed: bool = False
    # Why the update could not apply, set only when the caller turned off the
    # full-index fallback: "not_indexed", "config_changed", "base_missing" or
    # "update_failed". ``skipped_reason`` is then "full_index_required", and
    # ``error`` carries the exception on "update_failed".
    full_index_reason: str | None = None
    # True when every file's health was re-scored this run over git rows that
    # reached the store, so the caller can stamp ``last_full_rescore_at`` /
    # ``health_analyzer_version``.
    health_rescored: bool = False
    # True when it should have been and was not: the caller stamps a re-score as owed.
    health_owed: bool = False
    # True when every tracked file's security findings were rescanned with this
    # build's scanner, so the caller can stamp ``security_scanner_version``.
    security_rescanned: bool = False
    # The graph rebuild's patch-or-rebuild decision, stamped as state.json
    # "graph_update"; None leaves the stored record alone.
    graph_update: dict[str, Any] | None = None
    prune_refused: bool = False
    failed_steps: list[str] = field(default_factory=list)
    # What a new refusal was judged on, recorded with the hold.
    prune_held: HeldPrune | None = None
    # The state.json "pending_repair" marker this run leaves: the range a
    # range-scoped persist step failed on, so the next update re-covers it.
    # None clears the marker.
    pending_repair: dict[str, Any] | None = None


@dataclass
class UpdateProducts:
    """The in-memory products of one incremental update, for callers that reuse them.

    The graph, parse and structure cover the whole repo, and so does
    ``health_report``: the re-scored report when health was re-scored, else
    the one read back from the store after the changed files were written
    (``rehydrate_health_report``). Any report may be ``None`` when its step
    failed.
    """

    parsed_files: list[Any]
    source_map: dict[str, Any]
    graph_builder: Any
    repo_structure: Any
    file_count: int
    dead_code_report: Any
    doc_drift_report: Any
    health_report: Any
    knowledge_graph_result: Any | None


async def _incremental_repo_update(
    repo_path: Path,
    *,
    state: dict[str, Any],
    base_ref: str,
    exclude_patterns: list[str] | None = None,
    include_working_tree: bool = False,
    force_full_git: bool = False,
    products_sink: list[UpdateProducts] | None = None,
    rescore_health: bool = False,
    rescan_security: bool = False,
) -> RepoUpdateResult | None:
    """Refresh an already-indexed repo through the incremental update path.

    Mirrors the single-repo ``repowise update --index-only`` flow: diff
    ``base_ref..HEAD``, rebuild the graph (parse-cache backed), re-index git
    metadata for the changed files only, run partial health/dead-code
    analysis, and upsert the results. Deletions and renames prune stale rows
    and tombstone pages, as the single-repo path does. State-file updates stay
    with the caller.

    *products_sink* receives one :class:`UpdateProducts` when the graph was
    rebuilt; a run with no relevant changes rebuilds nothing and appends
    nothing. *rescore_health* re-scores every file's health after persisting,
    in place of the changed-files health pass that re-score would replace.
    *rescan_security* rescans every file's security findings after persisting,
    for a scanner version bump the changed-files scan cannot reach.

    The result's ``phase_timings`` carries the seconds each phase took.

    Raises on failure — the caller falls back to the full pipeline.
    """
    from ...pipeline.incremental import (
        persist_incremental_index,
        rebuild_graph_and_git,
    )
    from ...pipeline.incremental.feature import incremental_graph_enabled
    from ...pipeline.incremental.repair import record_repair_marker
    from ...pipeline.incremental.rescore import LeftOutPass
    from ...pipeline.phase_timing import PhaseTimings, timed
    from ...pipeline.phases.git import drop_transient_git_signals, transient_git_signals
    from ...repo_config import load_repo_config

    alias = repo_path.name
    timings = PhaseTimings()
    timings.start("run")
    cfg = load_repo_config(repo_path)
    merged_excludes = await _merged_repo_excludes(repo_path, exclude_patterns)
    from ...ingestion.extractor_claims import resolve_claim_changes
    from ...ingestion.language_set import resolve_newly_covered_extensions

    with timed(timings, "diff"):
        claim_changes = await resolve_claim_changes(repo_path, state)
        language_changes = await resolve_newly_covered_extensions(
            repo_path, state, exclude_patterns=merged_excludes
        )
        file_diffs, working_tree_paths = await asyncio.to_thread(
            _changed_file_diffs,
            repo_path,
            state,
            base_ref,
            include_working_tree,
            merged_excludes,
            claim_changes,
            language_changes,
        )
    if (
        not file_diffs
        and not force_full_git
        and not rescore_health
        and not rescan_security
        and PRUNE_REFUSED_AT not in state
    ):
        # Nothing the index cares about changed: report success so the caller
        # bumps ``last_sync_commit`` instead of re-diffing forever. A re-score
        # or rescan still runs: it is owed for every file, changed or not.
        return RepoUpdateResult(
            alias=alias,
            updated=True,
            working_tree_paths=working_tree_paths,
            stamp_languages=language_changes is not None,
        )

    # A moved or copied checkout's store still names the old path; adopt its
    # only row before the seed and stored-row lookups key on the new one.
    from ...persistence.crud import adopt_moved_repository_best_effort

    await adopt_moved_repository_best_effort(repo_path)

    # Decay-only rows for idle files, persisted beside the changed rows but kept
    # out of git_meta_map so partial health's repo-wide aggregates are unaffected.
    git_decay_map: dict[str, dict] = {}
    full_git_summaries: list[Any] = []
    (
        parsed_files,
        source_map,
        graph_builder,
        _structure,
        file_count,
        git_meta_map,
    ) = await rebuild_graph_and_git(
        repo_path,
        file_diffs,
        cfg,
        merged_excludes,
        git_tier=state.get("git_tier"),
        include_submodules=bool(state.get("include_submodules", False)),
        include_nested_repos=bool(state.get("include_nested_repos", False)),
        idle_decay_sink=git_decay_map,
        force_full_git=force_full_git,
        retry_prune=PRUNE_REFUSED_AT in state,
        git_summary_sink=full_git_summaries,
        log=_log.info,
        # Same switch as the CLI update: it also invalidates the seed snapshot
        # before persistence rewrites the graph rows the snapshot mirrors.
        patch_graph=incremental_graph_enabled(),
        fresh_communities=rescore_health,
        timings=timings,
    )

    (
        partial_health_report,
        dead_code_report,
        doc_drift_report,
        measured,
        changed_health,
    ) = await _partial_analysis(
        repo_path,
        base_ref,
        file_diffs,
        parsed_files,
        source_map,
        graph_builder,
        git_meta_map,
        git_decay_map=git_decay_map,
        health=not rescore_health,
        timings=timings,
    )

    left_out = (
        LeftOutPass(
            file_diffs,
            base_ref,
            transient_git_signals(git_meta_map),
            measured,
            changed_health,
        )
        if rescore_health
        else None
    )
    # Drop the transient, non-serializable ``BlameIndex`` before persistence.
    drop_transient_git_signals(list(git_meta_map.values()))

    # Refresh the knowledge graph (layers/tour/entry points) when the graph shape changed.
    from ...pipeline.incremental import refresh_knowledge_graph

    with timed(timings, "knowledge_graph"):
        kg = await refresh_knowledge_graph(
            repo_path,
            parsed_files,
            graph_builder,
            _structure,
            git_meta_map,
            dead_code_report,
            prior_fingerprint=(state.get("knowledge_graph") or {}).get("fingerprint"),
            changed_paths=[fd.path for fd in file_diffs],
            git_decay_map=git_decay_map,
            exclude_patterns=merged_excludes,
            log=_log.info,
        )

    await _leave_moved_links_stale(repo_path, graph_builder, parsed_files)

    # A full walk is stamped only when its rows reached the store.
    from ...pipeline.incremental.graph import persisted_paths

    failed_steps: list[str] = []
    write_began = datetime.now(UTC)
    await persist_incremental_index(
        repo_path,
        graph_builder,
        git_meta_map,
        dead_code_report,
        partial_health_report,
        persisted_paths(file_diffs, graph_builder),
        # The pass always runs here, so no report means it raised.
        dead_code_failed=dead_code_report is None,
        # A re-score of every file follows when it did not run here.
        health_failed=bool(file_diffs) and partial_health_report is None and not rescore_health,
        left_out=left_out,
        doc_drift_report=doc_drift_report,
        current_graph_file_paths={pf.file_info.path for pf in parsed_files},
        # Tombstones pages for deleted/renamed paths.
        file_diffs=file_diffs,
        knowledge_graph_result=kg,
        parsed_files=parsed_files,
        source_map=source_map,
        git_decay_map=git_decay_map,
        full_git_summary=full_git_summaries[0] if full_git_summaries else None,
        failed_steps=failed_steps,
        retry_prune=PRUNE_REFUSED_AT in state,
        log=_log.info,
        timings=timings,
    )

    # A failed re-score leaves the changed files' stored health as it was: the
    # result says so, and the next update re-scores.
    rescored_report = None
    if rescore_health:
        with timed(timings, "rescore"):
            rescored_report = await _rescore_repo_health(
                repo_path,
                graph_builder,
                parsed_files,
                merged_excludes,
                left_out,
                timings,
                rewrite_since=write_began,
                failed_steps=failed_steps,
            )
    security_rescanned = False
    if rescan_security:
        with timed(timings, "security_rescan"):
            security_rescanned = await _rescan_repo_security(repo_path, parsed_files, source_map)
    if products_sink is not None:
        health_report = (
            rescored_report
            if rescored_report is not None
            else await _stored_health_report(repo_path)
        )
        products_sink.append(
            UpdateProducts(
                parsed_files=parsed_files,
                source_map=source_map,
                graph_builder=graph_builder,
                repo_structure=_structure,
                file_count=file_count,
                dead_code_report=dead_code_report,
                doc_drift_report=doc_drift_report,
                health_report=health_report,
                knowledge_graph_result=kg,
            )
        )

    report = None if rescore_health or rescan_security else partial_health_report
    kg_state = _export_kg_state(repo_path, alias, kg)
    marker: dict[str, Any] = {"last_sync_commit": get_head_commit(repo_path)}
    record_repair_marker(marker, state, failed_steps)
    timings.stop("run")
    return RepoUpdateResult(
        alias=alias,
        updated=True,
        file_count=file_count,
        symbol_count=sum(pf.symbol_count for pf in parsed_files),
        kg_state=kg_state,
        phase_timings=timings.totals,
        phase_cpu_seconds=timings.cpu_totals,
        working_tree_paths=working_tree_paths,
        redone_paths=redone_paths(file_diffs, graph_builder, parsed_files, report),
        git_history_refreshed=bool(full_git_summaries) and "Git persist" not in failed_steps,
        # The re-score reads git rows from the store: scored over rows that did
        # not land, it is not stamped, so the next run re-scores with the walk.
        health_rescored=rescored_report is not None and "Git persist" not in failed_steps,
        stamp_languages=language_changes is not None,
        health_owed=(rescore_health and rescored_report is None)
        or marker.get("health_analyzer_version") == 0,
        security_rescanned=security_rescanned,
        graph_update=getattr(graph_builder, "incremental_graph_decision", None),
        pending_repair=marker.get("pending_repair"),
    )


async def _leave_moved_links_stale(repo_path: Path, graph_builder: Any, parsed_files: list) -> None:
    """Mark the pages whose "Used by" this change moved: no page is rendered here."""
    from ...pipeline.incremental.moved_links import leave_moved_links_stale

    try:
        await leave_moved_links_stale(repo_path, graph_builder, parsed_files)
    except Exception:
        _log.warning("Pages of moved imports not marked for %s", repo_path, exc_info=True)


async def _rescore_repo_health(
    repo_path: Path,
    graph_builder: Any,
    parsed_files: list,
    exclude_patterns: list[str],
    left_out: LeftOutPass,
    timings: Any = None,
    *,
    rewrite_since: datetime,
    failed_steps: list[str],
) -> Any:
    """Every file's health re-scored against the just-persisted history, or ``None``.

    Best-effort, like the CLI's periodic re-score: on failure the changed
    files get their own pass and the result says health was not re-scored.
    """
    from ...pipeline.incremental.rescore import rescore_health_from_store, score_left_out

    try:
        return await rescore_health_from_store(
            repo_path,
            graph_builder,
            parsed_files,
            exclude_patterns,
            log=_log.info,
            # A deleted file's prune may have taken one already.
            snapshot=True,
            rewrite_since=rewrite_since,
            left_out=left_out,
            timings=timings,
        )
    except Exception:
        _log.warning("Health re-score failed for %s", repo_path, exc_info=True)
    await score_left_out(
        repo_path,
        left_out,
        parsed_files,
        failed_steps=failed_steps,
        rewrite_since=rewrite_since,
        log=_log.warning,
    )
    return None


async def _rescan_repo_security(repo_path: Path, parsed_files: Any, source_map: Any) -> bool:
    """Every file's security findings rescanned, or ``False`` when the rescan failed.

    Best-effort, as the CLI update's rescan is: a failure leaves the old stamp,
    so the next update retries.
    """
    from ...pipeline.persist import rescan_repo_security

    try:
        not_checked = await rescan_repo_security(repo_path, parsed_files, source_map)
        if not_checked:
            _log.warning("%s", not_checked)
    except Exception:
        _log.warning("Full security rescan failed for %s", repo_path, exc_info=True)
        return False
    return True


async def _stored_health_report(repo_path: Path) -> Any:
    """The whole-repo health report read back from the store, or ``None``.

    Best-effort: a failed read leaves the products without a health report.
    """
    from ...persistence import create_engine, create_session_factory, get_session
    from ...persistence.crud import get_repository_by_path
    from ...persistence.database import resolve_db_url
    from ...pipeline.resume.rehydrate import rehydrate_health_report

    try:
        engine = create_engine(resolve_db_url(repo_path))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return None
                return await rehydrate_health_report(session, repo.id)
        finally:
            await engine.dispose()
    except Exception:
        _log.warning("Stored health report unavailable for %s", repo_path, exc_info=True)
    return None


def _changed_file_diffs(
    repo_path: Path,
    state: dict[str, Any],
    base_ref: str,
    include_working_tree: bool,
    exclude_patterns: list[str] | None = None,
    claim_changes: Any = None,
    language_changes: frozenset[str] | None = None,
) -> tuple[list, list[str] | None]:
    """The ``base_ref..HEAD`` diffs, plus working-tree ones when asked.

    *claim_changes* (a :class:`~repowise.core.ingestion.extractor_claims.ClaimChanges`)
    adds the files whose document extractor moved since the last index.

    Returns ``(file_diffs, working_tree_paths)``. On the commit-anchored path the
    paths are the recorded ones this run leaves unsettled, or ``None`` when none
    were recorded.
    """
    from ...ingestion.change_detector import ChangeDetector, merge_file_diffs

    head = get_head_commit(repo_path) or "HEAD"

    detector = ChangeDetector(
        repo_path,
        exclude_patterns=exclude_patterns,
        include_submodules=bool(state.get("include_submodules", False)),
        include_nested_repos=bool(state.get("include_nested_repos", False)),
    )
    working_tree_diffs: list = []
    working_tree_paths: list[str] | None = None
    if include_working_tree:
        working_tree_diffs = detector.get_working_tree_changes()
        dirty = {fd.path for fd in working_tree_diffs}
        # Re-diff what the last run indexed from the working tree that no longer
        # diverges from HEAD, so a reverted edit or deleted untracked file drops.
        working_tree_diffs += detector.stale_working_tree_diffs(
            state.get("working_tree_paths") or [], dirty
        )
        working_tree_paths = sorted(dirty)

    file_diffs = detector.with_undone_commits(
        merge_file_diffs(detector.get_changed_files(base_ref, head), working_tree_diffs),
        base_ref,
        state.get("last_sync_commit"),
        head,
    )
    file_diffs = with_undone(file_diffs, undone_reads(state, detector))
    file_diffs = detector.with_claim_changes(file_diffs, claim_changes)
    file_diffs = detector.with_newly_covered_extensions(file_diffs, language_changes)
    if not include_working_tree and state.get("working_tree_paths"):
        working_tree_paths = detector.unsettled_working_tree_paths(
            state["working_tree_paths"], file_diffs
        )
    return file_diffs, working_tree_paths


async def _partial_analysis(
    repo_path: Path,
    base_ref: str,
    file_diffs: list,
    parsed_files: list,
    source_map: dict,
    graph_builder: Any,
    git_meta_map: dict,
    *,
    git_decay_map: dict[str, dict] | None = None,
    health: bool = True,
    timings: Any = None,
) -> tuple[Any, Any, Any, set[str], Callable[[], Any]]:
    """Partial health, dead-code and doc-drift reports over the changed files.

    Returns ``(partial_health_report, dead_code_report, doc_drift_report, measured,
    changed_health)``; ``health=False`` skips the health pass and returns ``None`` for
    it. ``measured`` are then the changed files whose complexity was measured, and
    ``changed_health`` runs the pass later over the same inputs.
    """
    from ...pipeline.incremental import (
        DocDriftUpdate,
        load_stored_coverage_map,
        load_stored_file_signals,
        load_stored_function_mod_p80,
        load_stored_git_meta,
        load_stored_model_reads,
        load_stored_performance_callers,
        load_unanswered_doc_names,
        run_doc_drift_partial,
        run_partial_analysis,
    )
    from ...pipeline.phase_timing import timed

    # Stored per-file git fields: ``git_meta_map`` covers only the changed files,
    # and an empty dict reads as "no commits in 90 days" to the dead-code analyzer.
    with timed(timings, "analysis.stored_reads"):
        stored_git_meta = await load_stored_git_meta(repo_path, log=_log.info)
        # Repo-wide p80, so the Function Hotspot gate scores against the full repo.
        stored_function_mod_p80 = await load_stored_function_mod_p80(repo_path, log=_log.info)
        stored_file_signals = await load_stored_file_signals(repo_path, log=_log.info)
        stored_model_reads = await load_stored_model_reads(repo_path, log=_log.info)
        performance_changed_paths = {diff.path for diff in file_diffs}
        performance_changed_paths.update(
            diff.old_path for diff in file_diffs if getattr(diff, "old_path", None)
        )
        stored_performance_callers = await load_stored_performance_callers(
            repo_path, performance_changed_paths, log=_log.info
        )
        # Without a coverage_map the changed files would lose their stored coverage.
        stored_coverage_map, coverage_moved = await load_stored_coverage_map(
            repo_path,
            indexed={pf.file_info.path for pf in parsed_files},
            added=any(diff.status in ("added", "renamed") for diff in file_diffs),
            log=_log.info,
        )
        unanswered_names = await load_unanswered_doc_names(repo_path, log=_log.info)

    analyze = functools.partial(
        run_partial_analysis,
        repo_path,
        graph_builder,
        parsed_files=parsed_files,
        file_diffs=file_diffs,
        source_map=source_map,
        stored_git_meta=stored_git_meta,
        git_decay_map=git_decay_map,
        stored_performance_callers=stored_performance_callers,
        repo_function_mod_p80=stored_function_mod_p80,
        stored_file_signals=stored_file_signals,
        stored_model_reads=stored_model_reads,
        coverage_map=stored_coverage_map,
        coverage_moved=coverage_moved,
        log=_log.info,
        timings=timings,
        base_ref=base_ref,
    )
    measured: set[str] = set()
    partial_health_report, dead_code_report = analyze(
        git_meta_map=git_meta_map, health=health, measured=measured
    )
    doc_drift_report = run_doc_drift_partial(
        graph_builder,
        source_map,
        repo_path=repo_path,
        log=_log.info,
        timings=timings,
        update=DocDriftUpdate.from_file_diffs(base_ref, file_diffs, unanswered_names),
    )
    # The caller strips the blame from the rows before it stores them.
    rows = {} if health else {path: dict(row) for path, row in git_meta_map.items()}
    return (
        partial_health_report,
        dead_code_report,
        doc_drift_report,
        measured,
        lambda: analyze(git_meta_map=rows, dead_code=False)[0],
    )


def _export_kg_state(repo_path: Path, alias: str, kg: Any) -> dict[str, Any] | None:
    """Write ``knowledge-graph.json`` and return its state.json block, or ``None``."""
    if kg is None:
        return None
    from ...analysis.knowledge_graph import build_kg_state, save_knowledge_graph_json

    try:
        save_knowledge_graph_json(repo_path, kg)
        return build_kg_state(kg)
    except Exception:
        _log.warning("knowledge-graph.json export failed for %s", alias, exc_info=True)
    return None


async def _has_persisted_repo_index(repo_path: Path) -> bool:
    """Return whether this repo has persisted index data.

    Local SQLite indexes are identified by their repo-local wiki.db.
    When a shared database is configured, the repository row is the source
    of truth instead; a repo-local wiki.db is not expected to exist.
    """
    from ...persistence.database import get_configured_db_url

    if get_configured_db_url() is None:
        return (repo_path / ".repowise" / "wiki.db").is_file()

    from ...persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from ...persistence.crud import get_repository_by_path

    engine = create_engine(get_configured_db_url())
    try:
        await init_db(engine)
        sf = create_session_factory(engine)
        async with get_session(sf) as session:
            return await get_repository_by_path(session, str(repo_path)) is not None
    finally:
        await engine.dispose()


async def update_single_repo_index(
    repo_path: Path,
    *,
    commit_depth: int = _DEFAULT_COMMIT_LIMIT,
    exclude_patterns: list[str] | None = None,
    include_working_tree: bool = False,
    progress: Any | None = None,
    products_sink: list[UpdateProducts] | None = None,
    full_index_fallback: bool = True,
    rescore_health: bool = False,
    rescan_security: bool = False,
) -> RepoUpdateResult:
    """Refresh the index for a single repo.

    Already-indexed repos (a persisted ``last_sync_commit`` whose commit
    still resolves, plus an existing ``wiki.db``) go through the incremental
    update path — changed-files diff, partial analysis, upsert persistence.
    Never-indexed repos, config changes (``config.yaml`` / health-rules
    fingerprint drift, which invalidates every persisted score), and any
    incremental failure run the full ingestion pipeline instead (index-only —
    no wiki pages).

    Options for callers that run their own full index:

    - *products_sink* receives the incremental run's :class:`UpdateProducts`
      (graph, parse, structure, dead-code, doc-drift, health, knowledge graph).
    - ``full_index_fallback=False`` returns ``skipped_reason="full_index_required"``
      with ``full_index_reason`` set instead of running the full pipeline.
    - ``rescore_health=True`` re-scores every file's health, not only the
      changed ones, after the incremental write. The products' health report
      covers the whole repo either way, so a caller needs it only to refresh
      every file's scores, not to get a whole-repo report.
    - ``rescan_security=True`` rescans every file's security findings, not
      only the changed ones: the rescan a ``SECURITY_SCANNER_VERSION`` bump owes.
    """
    from ...repo_config import health_scores_outdated, load_repo_config

    alias = repo_path.name
    state = read_repo_state(repo_path)
    if standing_hold(repo_path, state):
        # Rebuilding would end at the same refusal and be thrown away.
        return RepoUpdateResult(
            alias=alias,
            updated=False,
            error=PRUNE_HOLD_MESSAGE,
            prune_refused=True,
        )
    base_ref = state.get("last_sync_commit")
    merged_excludes = await _merged_repo_excludes(repo_path, exclude_patterns)
    repo_config = load_repo_config(repo_path)
    from repowise.core.ingestion.git_indexer._constants import clamp_commit_limit
    from repowise.core.settings.model import flag

    repo_commit_depth = clamp_commit_limit(repo_config.get("commit_limit", commit_depth))
    repo_follow_renames = flag(repo_config.get("follow_renames"), False)

    drift = _drift_requirements(*_config_changes(repo_path, state, repo_config))
    rescore_health = rescore_health or health_scores_outdated(repo_path, state)
    has_persisted_index = await _has_persisted_repo_index(repo_path)
    if drift.requires_full_reindex and has_persisted_index:
        _log.info(
            "workspace_update: %s config fingerprint drifted — full re-index "
            "so health scores reflect the new config",
            alias,
        )

    reason = _full_index_reason(repo_path, drift, base_ref, has_persisted_index)
    update_error: str | None = None
    if reason is None:
        # Re-cover a range an earlier update failed to persist, as the
        # single-repo update does.
        from ...pipeline.incremental.repair import (
            dropped_repair_line,
            resolve_repair_base,
            unchecked_repair_marker,
        )

        base_ref, give_up = resolve_repair_base(repo_path, state, str(base_ref), None)
        if give_up is not None:
            _log.warning("workspace_update: %s dropping a pending repair: %s", alias, give_up)
            state.pop("pending_repair", None)
        # A marker git could not check was not re-covered: keep it for the next update.
        unrepaired = unchecked_repair_marker(state, base_ref, give_up)
        incremental_result, update_error = await _try_incremental_update(
            repo_path,
            state,
            str(base_ref),
            exclude_patterns,
            include_working_tree,
            products_sink=products_sink,
            rescore_health=rescore_health,
            rescan_security=rescan_security,
        )
        if incremental_result is not None:
            if unrepaired is not None and incremental_result.pending_repair is None:
                incremental_result.pending_repair = unrepaired
            if give_up is not None and incremental_result.updated:
                incremental_result.repair_dropped = dropped_repair_line(give_up, repo_path)
            return incremental_result
        reason = "update_failed"

    # A recorded refusal is never a reason to silently switch to a full index.
    if PRUNE_REFUSED_AT in state:
        return RepoUpdateResult(alias=alias, updated=False, error=PRUNE_HOLD_MESSAGE, prune_refused=True)
    if not full_index_fallback:
        _log.info("workspace_update: %s needs a full index (%s)", alias, reason)
        return RepoUpdateResult(
            alias=alias,
            updated=False,
            skipped_reason="full_index_required",
            full_index_reason=reason,
            error=update_error,
        )

    return await _full_index_update(
        repo_path,
        state,
        merged_excludes,
        repo_commit_depth,
        repo_follow_renames,
        drift,
        progress,
    )


def _full_index_reason(
    repo_path: Path, drift: _ConfigDrift, base_ref: Any, has_persisted_index: bool
) -> str | None:
    """Why only a full index can refresh this repo, or ``None`` when an update can."""
    if drift.requires_full_reindex:
        return "config_changed"
    if not base_ref or not has_persisted_index:
        return "not_indexed"
    if not commit_exists(repo_path, str(base_ref)):
        return "base_missing"
    return None


class _ConfigDrift(NamedTuple):
    """What a config change demands of this update."""

    requires_full_reindex: bool
    require_git_success: bool
    require_health_success: bool


def _config_changes(
    repo_path: Path, state: dict[str, Any], repo_config: dict[str, Any]
) -> tuple[bool, set[str] | None]:
    """Return ``(config_changed, changed_dependencies)`` against the stored fingerprints.

    A missing stored fingerprint (legacy state) is not drift: the single-repo
    path only stamps it, so legacy repos do not pay a surprise full re-index.
    """
    from ...repo_config import (
        changed_config_dependencies,
        config_dependency_fingerprints,
        config_fingerprint,
    )

    stored_fp = state.get("config_fingerprint")
    config_changed = stored_fp is not None and stored_fp != config_fingerprint(repo_path)
    current_dependency_fps = config_dependency_fingerprints(repo_path, config=repo_config)
    changed_dependencies = (
        changed_config_dependencies(
            state.get("config_dependency_fingerprints"), current_dependency_fps
        )
        if config_changed
        else set()
    )
    return config_changed, changed_dependencies


def _drift_requirements(
    config_changed: bool, changed_dependencies: set[str] | None
) -> _ConfigDrift:
    """Which persisted stores a config change invalidates.

    Workspace indexing has no generation layer, so formatting, distill/MCP and
    generation-only edits are state updates, not a full re-index.
    """
    requires_full_reindex = config_changed and (
        changed_dependencies is None
        or bool((changed_dependencies or set()) - {"state_only", "generation"})
    )
    require_git_success = requires_full_reindex and (
        changed_dependencies is None
        or bool({"traversal", "git_history", "other"} & (changed_dependencies or set()))
    )
    require_health_success = requires_full_reindex and (
        changed_dependencies is None
        or bool({"traversal", "git_history", "health", "other"} & (changed_dependencies or set()))
    )
    return _ConfigDrift(requires_full_reindex, require_git_success, require_health_success)


async def _try_incremental_update(
    repo_path: Path,
    state: dict[str, Any],
    base_ref: str,
    exclude_patterns: list[str] | None,
    include_working_tree: bool,
    *,
    products_sink: list[UpdateProducts] | None = None,
    rescore_health: bool = False,
    rescan_security: bool = False,
) -> tuple[RepoUpdateResult | None, str | None]:
    """The incremental update's result, or ``None`` and the error to fall back on."""
    from ...ingestion.document_extractors import DocumentExtractionError
    from ...pipeline.incremental import request_folder_rewalk

    await request_folder_rewalk(repo_path, state)
    try:
        with full_gc_spaced():
            result = await _incremental_repo_update(
                repo_path,
                state=state,
                base_ref=base_ref,
                exclude_patterns=exclude_patterns,
                include_working_tree=include_working_tree,
                force_full_git=git_history_stale(state),
                products_sink=products_sink,
                # A history re-walk moves every file's git rows; re-score them all,
                # as ``rescore_due.full_rescore_due`` does.
                rescore_health=rescore_health
                or (GIT_HISTORY_VERSION_KEY in state and git_history_stale(state)),
                rescan_security=rescan_security,
            )
    except PruneHoldError as exc:
        return RepoUpdateResult(
            alias=repo_path.name, updated=False, error=str(exc),
            prune_refused=True, failed_steps=list(exc.failed_steps), prune_held=exc.held,
        ), None
    except DocumentExtractionError:
        raise
    except Exception as exc:
        _log.warning("Incremental update failed for %s", repo_path, exc_info=True)
        return None, f"{type(exc).__name__}: {exc}"
    return result, None


async def _full_index_update(
    repo_path: Path,
    state: dict[str, Any],
    merged_excludes: list[str],
    commit_depth: int,
    follow_renames: bool,
    drift: _ConfigDrift,
    progress: Any | None,
) -> RepoUpdateResult:
    """Run the full index-only pipeline; a failure becomes an error result."""
    alias = repo_path.name
    try:
        from ...pipeline.full_index import index_repo_full

        result = await index_repo_full(
            repo_path,
            commit_depth=commit_depth,
            exclude_patterns=merged_excludes,
            include_submodules=bool(state.get("include_submodules", False)),
            include_nested_repos=bool(state.get("include_nested_repos", False)),
            follow_renames=follow_renames,
            require_git_success=drift.require_git_success,
            require_health_success=drift.require_health_success,
            progress=progress,
        )

        # index_repo_full already exported knowledge-graph.json; build the
        # state.json summary block so the workspace pass stamps it too.
        kg_state: dict[str, Any] | None = None
        kg = getattr(result, "knowledge_graph_result", None)
        if kg is not None:
            from ...analysis.knowledge_graph import build_kg_state

            kg_state = build_kg_state(kg)

        return RepoUpdateResult(
            alias=alias,
            updated=True,
            file_count=result.file_count,
            symbol_count=result.symbol_count,
            kg_state=kg_state,
            redone_paths={parsed.file_info.path for parsed in getattr(result, "parsed_files", ())},
            git_history_refreshed=getattr(result, "git_summary", None) is not None,
            # The full pipeline scores every file with this build's analyzer.
            health_rescored=getattr(result, "health_report", None) is not None,
            # Not for a file it could not read: one that never reads would be owed each time.
            health_owed=getattr(result, "health_report", None) is None,
            # The full pipeline scans every file with this build's scanner.
            security_rescanned=True,
        )
    except Exception as exc:
        return RepoUpdateResult(
            alias=alias,
            updated=False,
            error=member_error(exc),
        )
