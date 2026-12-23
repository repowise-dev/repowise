"""Persistence + health-rescore helpers for ``repowise update``.

Holds the index-only persistence path, the config-triggered full health
re-score, and the small ORM->dict adapter. DB writes delegate to
:mod:`repowise.core.pipeline.incremental` / ``repowise.core.persistence``;
state-file updates and console reporting stay here.
"""

from __future__ import annotations

import contextlib
import math
import os
import time
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

import structlog

from repowise.cli.commands._index_outcome import refresh_read_snapshots  # noqa: F401 (re-export)
from repowise.cli.helpers import (
    console,
    err_console,
    head_commit_ts,
    load_config,
    run_async,
    save_state,
)
from repowise.core.analysis.health import health_analyzer_changed
from repowise.core.analysis.security.patterns import security_scanner_changed
from repowise.core.ingestion.git_indexer import (
    GIT_HISTORY_VERSION,
    GIT_HISTORY_VERSION_KEY,
    git_history_stale,
)
from repowise.core.pipeline import PhaseTimings, timed
from repowise.core.pipeline.incremental.graph import persisted_paths
from repowise.core.pipeline.incremental.prune import (
    PRUNE_REFUSED_AT,
    PruneHoldError,
    clear_prune_refusal,
    record_prune_refusal,
)
from repowise.core.pipeline.incremental.repair import record_repair_marker
from repowise.core.pipeline.incremental.rescore import (  # noqa: F401 (re-export)
    RescoreCoverage,
    rescore_health_from_store,
)
from repowise.core.pipeline.incremental.rescore import (
    coverage_for_rescore as _coverage_for_rescore,  # noqa: F401 (re-export)
)

from .incremental import _build_repo_graph

log = structlog.get_logger(__name__)


def backfill_docs_pointer(new_state: dict, state: dict) -> None:
    """Carry ``last_sync_commit`` onto a docs pointer that never got one.

    Falsy, not absent. A store that has never had a docs pass carries
    ``last_docs_commit`` as an explicit null, so a membership test reads it as
    "already set" and the repair never runs -- which is what left such a store
    failing every update with "No previous sync found" (#1507 fixed the same
    confusion on the write side, in ``generate``).
    """
    if not state.get("last_docs_commit") and state.get("last_sync_commit"):
        new_state["last_docs_commit"] = state["last_sync_commit"]


def _repair_module_attribution(repo_path: Path) -> int:
    """Re-derive every health row's ``module`` from the repo layout on disk.

    Runs on every ``repowise update``, before the "already up to date" return,
    and is cheap enough to justify that: one pruned directory walk looking for
    manifest filenames, then a write only for rows whose label actually moved.
    A repo already correct writes nothing, so the steady-state cost is the walk.

    It exists because ``module`` is *persisted*, and a change to how it is
    derived would otherwise only reach stored rows when something rewrote them
    — a full health re-score at best, a re-index at worst. Neither is an
    acceptable price for a directory label, and neither is necessary: the label
    is a pure function of ``(file_path, package_roots)``, and package roots are
    just the directories holding a manifest. No parse, no embedding, no model.

    Failure-isolated: an unreadable tree or a missing index returns 0 rather
    than failing the update. The next update retries and nothing else depends
    on the result.
    """
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.ingestion.traverser import FileTraverser
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import backfill_module_attribution

    async def _run() -> int:
        # Scan through the traverser so it honours the same gitignore,
        # submodule and exclude boundaries the index does.
        roots = FileTraverser(Path(repo_path)).package_root_dirs()
        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            await init_db(engine)
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo = await upsert_repository(
                    session, name=Path(repo_path).name, local_path=str(repo_path)
                )
                return await backfill_module_attribution(session, repo.id, roots)
        finally:
            # Matches the other update-time DB opens. File SQLite uses
            # NullPool so nothing is held open across the call, but leaving a
            # live engine behind on a path that runs every update is the kind
            # of thing that turns into a lock report later.
            await engine.dispose()

    try:
        changed = run_async(_run())
    except Exception as exc:
        log.debug("module_attribution_repair_failed", error=str(exc))
        return 0
    if changed:
        console.print(f"[dim]Module attribution: [bold]{changed}[/bold] file(s) corrected[/dim]")
    return changed


def accept_landed_decisions(repo_path: Path) -> int:
    """Put in force an agent's decisions whose commits reached the default branch.

    Every update, before the "already up to date" and "no changed files"
    returns: a squash merge pulled after the branch was indexed changes no
    file, and a fetch moves the default branch without moving HEAD, so either
    would otherwise skip the persist step that runs this pass. One store read
    when nothing waits; git runs only for records that do. No model.

    Failure-isolated like the attribution repair: the next update retries.
    """
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.analysis.decisions.merge_accept import (
        accept_landed_decisions as _accept,
    )
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import has_db_store

    if not has_db_store(Path(repo_path)):
        return 0

    async def _run() -> int:
        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            await init_db(engine)
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo = await upsert_repository(
                    session, name=Path(repo_path).name, local_path=str(repo_path)
                )
                return (await _accept(session, repo.id, repo_path))["accepted"]
        finally:
            await engine.dispose()

    try:
        accepted = run_async(_run())
    except Exception as exc:
        log.debug("decision_landing_check_failed", error=str(exc))
        return 0
    if accepted:
        console.print(
            f"[dim]Decisions: [bold]{accepted}[/bold] now govern; "
            "their commits landed on the default branch.[/dim]"
        )
    return accepted


def keep_decisions_current(repo_path: Path) -> None:
    """Bring the repo's shared decision copies in step after an update.

    Two copies, each only where the user asked for it: the repo's copy on
    repowise.dev when ``decisions.sync`` is on (see ``decision_sync_cmd``), and
    a committed ``.repowise/decisions.yaml`` when one exists. Sync runs first
    so a decision it brings down reaches the file in the same update. Neither
    calls a model, and neither can fail the update.
    """
    from repowise.cli.commands.decision_sync_cmd import sync_on_update

    sync_on_update(Path(repo_path))
    refresh_decisions_manifest(Path(repo_path))


def prune_orphan_vectors(repo_path: Path) -> int:
    """Prune orphaned vectors whose SQL page/decision row is gone.

    Runs under the update lock on every non-dry-run ``repowise update``,
    matching ``FullTextSearch.prune_orphans`` for the vector store.
    Failure-isolated like :func:`_repair_module_attribution`: an unreadable
    vector store never fails ``update`` (``doctor`` still reports it).
    """
    from repowise.cli.providers.vector_store import prune_orphaned_vectors

    try:
        pruned = run_async(prune_orphaned_vectors(Path(repo_path)))
    except Exception as exc:
        log.debug("orphan_vector_prune_failed", error=str(exc))
        return 0
    if pruned:
        console.print(f"[dim]Vector store: pruned [bold]{pruned}[/bold] orphaned vector(s)[/dim]")
    return pruned


def refresh_decisions_manifest(repo_path: Path) -> str:
    """Rewrite an existing ``decisions.yaml`` from the store; never create one.

    The file is opt-in (``decision export`` writes the first one), so an
    absent file stays absent. One that holds something the store has not read
    is left alone with one line saying how to reconcile it. Returns the
    outcome of :func:`~repowise.core.persistence.decision_manifest.refresh_manifest`,
    or ``"absent"`` / ``"failed"``.
    """
    from repowise.core.analysis.decisions.manifest import manifest_path

    if not manifest_path(repo_path).is_file():
        return "absent"
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.analysis.decisions.policy_store import load_policy
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import has_db_store
    from repowise.core.persistence.decision_manifest import refresh_manifest

    async def _run() -> tuple[str, int]:
        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            await init_db(engine)
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo = await upsert_repository(
                    session, name=Path(repo_path).name, local_path=str(repo_path)
                )
                return await refresh_manifest(session, repo.id, repo_path)
        finally:
            await engine.dispose()

    try:
        policy = load_policy(repo_path).policy
        if not has_db_store(Path(repo_path)) or not (policy.enabled and policy.delivers):
            return "absent"
        outcome, count = run_async(_run())
    except Exception as exc:
        log.debug("decisions_manifest_refresh_failed", error=str(exc))
        return "failed"
    if outcome == "written":
        console.print(f"[dim]Decisions: updated .repowise/decisions.yaml ({count}).[/dim]")
    elif outcome == "held":
        console.print(
            "[dim]Decisions: .repowise/decisions.yaml has changes this index has not "
            "read; left as is. [bold]repowise decision import[/bold] reconciles it.[/dim]"
        )
    return outcome


async def _persist_partial_health(
    session: Any, repo_id: str, report: Any, repo_path: Any = None
) -> None:
    """Upsert health findings + metrics for the changed-files subset.

    Delegates to :mod:`repowise.core.pipeline.incremental` — the logic moved
    to core so workspace updates can reuse the incremental path. ``repo_path``
    is what lets it also re-score the git-derived markers on files this run did
    not walk; without it those markers keep whatever the last full index said.
    """
    from repowise.core.pipeline.incremental import persist_partial_health

    await persist_partial_health(session, repo_id, report, repo_path)


async def _persist_incremental_commits(
    session: Any, repo_id: str, repo_path: Any, *, timings: PhaseTimings | None = None
) -> None:
    """Capture + upsert ``git_commits`` rows for commits new since the last index.

    Delegates to :mod:`repowise.core.pipeline.incremental`. ``timings`` carries
    its ``persist.commits.*`` sub-rows into the run's phase table.
    """
    from repowise.core.pipeline.incremental import persist_incremental_commits

    await persist_incremental_commits(session, repo_id, repo_path, timings=timings)


def stamp_head_commit(repo_path: Any, head: str | None) -> None:
    """Advance the persisted ``repositories.head_commit`` to *head*.

    The "no changed files" and "already up to date" fast paths in
    ``update_command`` write ``state.json`` and return without touching the DB.
    But the server's ``/repos`` endpoint and the MCP ``_meta`` freshness check
    read the indexed commit from the ``repositories`` row, not from
    ``state.json`` — so skipping this write pinned the freshness signal at the
    last full index, keeping "index behind checkout" stuck after a successful
    update. Keep the DB stamp in lockstep with ``state.json``. Also self-heals
    a row left stale by a pre-fix run: any later update re-stamps it.
    """
    if not head:
        return

    # One stamper for both update paths: delegate to the core implementation
    # the workspace updater uses. It touches only head_commit/updated_at on an
    # existing row (the old upsert here clobbered url/default_branch with
    # defaults), creates the row when missing from an existing store, and
    # no-ops when no store exists at all instead of conjuring an empty DB. A
    # configured database counts as one, which the repo-local file check this
    # used to make could never see.
    from repowise.core.workspace.update import reconcile_repo_head_commit

    run_async(reconcile_repo_head_commit(Path(repo_path), head))


def heal_commit_offsets(repo_path: Any) -> None:
    """Fill ``git_commits.committed_offset_minutes`` on a quiet repo.

    The commit walk captures this offset, so any update that ingests commits
    backfills it on the way past. A repo whose HEAD hasn't moved never gets
    there — it takes the "already up to date" fast path — which would strand an
    index written before the column existed with a UTC-only punch card until
    someone re-indexed. Nobody should have to re-index for a new column, so the
    fast path calls this too.

    Cheap enough to run unconditionally: one indexed SELECT that returns nothing
    once the column is filled, and no git at all in that case. Best-effort — a
    failure here must never turn a clean no-op into an error.
    """
    from repowise.core.persistence.database import has_db_store

    root = Path(repo_path)
    if not has_db_store(root):
        return

    async def _run() -> None:
        from repowise.core.ingestion.git_indexer import GitIndexer
        from repowise.core.persistence import (
            create_engine,
            create_session_factory,
            get_session,
            init_db,
        )
        from repowise.core.persistence.crud import get_repository_by_path
        from repowise.core.persistence.database import resolve_db_url
        from repowise.core.pipeline.incremental import reconcile_commit_offsets

        engine = create_engine(resolve_db_url(root))
        try:
            # Migrates first: on the fast path this may be the run that adds the
            # column the backfill is about to fill.
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(root))
                if repo is None:
                    return
                await reconcile_commit_offsets(session, repo.id, GitIndexer(root))
        finally:
            await engine.dispose()

    with contextlib.suppress(Exception):
        run_async(_run())


def save_prune_hold(repo_path: Path, state: dict, exc: PruneHoldError) -> None:
    """Record the repair after SQL rollback, without changing either pointer."""
    record_prune_refusal(state, exc.failed_steps)
    save_state(repo_path, state)
    console.print(f"[yellow]{exc}[/yellow]")


def _rescore_stale_findings(
    repo_path: Any,
    graph_builder: Any,
    state: dict,
    *,
    head_ts: float | None,
    parsed_files: list | None,
    exclude_patterns: list[str] | None,
    force_full_rescore: bool,
    git_persisted: bool,
    timings: PhaseTimings | None,
) -> tuple[Any, Any, Any]:
    """Re-score health and rescan security repo-wide when they are stale.

    Returns the ``last_full_rescore_at``, ``health_analyzer_version`` and
    ``security_scanner_version`` stamps the new state should carry.
    """
    # Periodic idle-file health re-score (#728): git_metadata is now fresh in the
    # DB, so re-score every file's findings against the decayed inputs. Gated to
    # ~weekly since only the findings (not their cheap git inputs) lag here.
    # ``force_full_rescore`` is the config-changed caller: a config edit
    # invalidates every persisted score, and the partial health update above
    # only reached the changed files.
    last_full_rescore_at = state.get("last_full_rescore_at")
    health_analyzer_version = state.get("health_analyzer_version")
    rescored = False
    if force_full_rescore or full_rescore_due(state, head_ts):
        with timed(timings, "rescore"):
            rescored = run_decay_health_rescore(
                repo_path,
                graph_builder,
                parsed_files or [],
                exclude_patterns or [],
                timings=timings,
            )
    # The re-score reads git rows from the store: scored over rows that did not
    # land, it is not stamped, so the next update re-scores after the repair.
    if rescored and git_persisted:
        # Only the time gate reads this, and it treats a non-numeric value as
        # "never re-scored", so leave a real stamp alone rather than writing
        # None over it when git gave us no timestamp.
        if head_ts is not None:
            last_full_rescore_at = head_ts
        from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

        health_analyzer_version = HEALTH_ANALYZER_VERSION
    if force_full_rescore and not rescored:
        raise RuntimeError(
            "Configuration-triggered health re-score failed; the previous "
            "fingerprint was retained so the next update retries."
        )

    # Same drift check for the security scanner (#3072): a version bump means
    # every unchanged file's stored findings may be stale, since the normal
    # persist above only rescanned the changed files.
    security_scanner_version = state.get("security_scanner_version")
    if security_scanner_changed(state):
        from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION

        with timed(timings, "security_rescan"):
            if run_full_security_rescan(repo_path, exclude_patterns or []):
                security_scanner_version = SECURITY_SCANNER_VERSION
    return last_full_rescore_at, health_analyzer_version, security_scanner_version


def _stamp_git_history(
    new_state: dict, full_git_summary: Any | None, failed_steps: list[str]
) -> None:
    """Record git history coverage and version when this run walked full history."""
    if full_git_summary is None:
        return
    coverage = getattr(full_git_summary, "history_coverage", None)
    if coverage is not None:
        new_state["git_history_coverage"] = coverage.to_dict()
    else:
        new_state.pop("git_history_coverage", None)
    # Every row was rewritten under the current rules, unless they never
    # reached the store; then the next update walks again.
    if "Git persist" not in failed_steps:
        new_state[GIT_HISTORY_VERSION_KEY] = GIT_HISTORY_VERSION


_GIT_COVERAGE_KEYS = (
    "files_with_history",
    "files_measured",
    "files_indexed",
    "retained_commits",
    "global_commits",
)


def _has_git_history_coverage(coverage: Any) -> bool:
    """Whether *coverage* records a completed git pass over files or commits."""
    return isinstance(coverage, Mapping) and any(
        isinstance(v, int) and not isinstance(v, bool) and v > 0
        for v in (coverage.get(k) for k in _GIT_COVERAGE_KEYS)
    )


def _sqlite_db_missing(db_url: str) -> bool:
    """Whether *db_url* points at a file-backed SQLite database not yet on disk."""
    from sqlalchemy.engine import make_url

    parsed = make_url(db_url)
    if parsed.get_backend_name() != "sqlite":
        return False
    db_file = parsed.database
    if not db_file or db_file == ":memory:" or db_file.startswith("file:"):
        return False
    return not Path(db_file).exists()


async def _has_full_text_rows(repo_path: Any) -> bool | None:
    """Whether full-text search holds a live row for *repo_path*, or None unread."""
    from sqlalchemy import text
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.persistence.search import PageFtsState, page_fts_state

    try:
        db_url = get_db_url_for_repo(repo_path)
        if _sqlite_db_missing(db_url):
            return None
    except (OSError, SQLAlchemyError, ValueError) as exc:
        log.debug("full_text_scope_check_failed", error=str(exc))
        return None
    engine = create_engine(db_url)
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            repo_id = repo.id
        if engine.dialect.name == "sqlite" and await page_fts_state(engine) != PageFtsState.PRESENT:
            return None
        sql = (
            "SELECT 1 FROM page_fts f "
            "JOIN wiki_pages p ON p.id = f.page_id AND p.repository_id = f.repository_id "
            "WHERE p.repository_id = :repo_id AND p.freshness_status != 'tombstone' LIMIT 1"
            if engine.dialect.name == "sqlite"
            else "SELECT 1 FROM wiki_pages "
            "WHERE repository_id = :repo_id AND freshness_status != 'tombstone' LIMIT 1"
        )
        async with engine.connect() as conn:
            return (await conn.execute(text(sql), {"repo_id": repo_id})).scalar() is not None
    except (OSError, SQLAlchemyError) as exc:
        log.debug("full_text_scope_check_failed", error=str(exc))
        return None
    finally:
        await engine.dispose()


def _has_fast_signals(scope: Mapping[str, Any]) -> bool:
    """Whether *scope* already carries markers exclusive to a fast (index-only) run."""
    return (
        scope["run_mode"] == "fast"
        or scope["git_tier"] == "essential"
        or "generation" in scope["analysis"]["skipped"]
        or scope["upgrade"]["next_stage"] == "git_backfill"
    )


def _infer_legacy_run_mode(new_state: Mapping[str, Any], scope: Mapping[str, Any]) -> str:
    """Infer ``run_mode`` for a legacy state without promoting fast/index-only indexes."""
    from repowise.core.docs_mode import resolve_docs_mode

    if _has_fast_signals(scope):
        return "fast"
    if scope["content_provenance"] == "none":
        return "unknown"
    has_docs = resolve_docs_mode(new_state) in ("deterministic", "llm") or scope[
        "content_provenance"
    ] in ("template", "model", "mixed")
    return "standard" if has_docs else "unknown"


def _should_backfill_git_tier(
    scope: Mapping[str, Any], run_mode: str, coverage: Any, failed_steps: list[str]
) -> bool:
    """Whether missing ``git_tier`` can be filled as ``full`` from this run's coverage."""
    return (
        scope["git_tier"] == "unknown"
        and run_mode == "standard"
        and "Git persist" not in failed_steps
        and _has_git_history_coverage(coverage)
    )


def _backfill_legacy_scope(
    repo_path: Any,
    new_state: dict,
    scope: Mapping[str, Any],
    coverage: Any,
    failed_steps: list[str],
) -> dict[str, Any]:
    """Fill missing pre-0.51 scope fields from evidence this update holds."""
    updates: dict[str, Any] = {}
    run_mode = scope["run_mode"]
    if run_mode == "unknown":
        run_mode = _infer_legacy_run_mode(new_state, scope)
        if run_mode != "unknown":
            new_state["run_mode"] = run_mode
            updates["run_mode"] = run_mode
    if _should_backfill_git_tier(scope, run_mode, coverage, failed_steps):
        new_state["git_tier"] = "full"
        updates["git_tier"] = "full"
    if scope["search"]["full_text"] == "unknown":
        has_fts = run_async(_has_full_text_rows(repo_path))
        if has_fts is not None:
            updates["search"] = {"full_text": "available" if has_fts else "unavailable"}
    return updates


def _stamp_scope(repo_path: Any, new_state: dict, failed_steps: list[str]) -> None:
    """Stamp the index scope, counting this run's failed steps as unavailable."""
    from repowise.core.index_scope import resolve_index_scope, stamp_index_scope

    config = load_config(repo_path)
    scope = resolve_index_scope(new_state, config)
    coverage = new_state.get("git_history_coverage")
    updates = _backfill_legacy_scope(repo_path, new_state, scope, coverage, failed_steps)
    unavailable = set(scope["analysis"]["unavailable"])
    unavailable.update(str(step) for step in failed_steps)
    stamp_index_scope(
        new_state,
        config,
        git_history_coverage=coverage,
        analysis={
            "unavailable": sorted(unavailable),
            "skipped": scope["analysis"]["skipped"],
        },
        **updates,
    )


def stamp_file_page_scope(
    repo_path: Any,
    state: dict,
    parsed_files: list | None,
    graph_builder: Any,
    git_meta_map: dict | None,
) -> None:
    """Recount ``index_scope.file_pages`` from this run's parse and the stored pages.

    Eligibility applies selection's gates except the cap, as init's figure does;
    an unreadable store keeps the previous figures.
    """
    from repowise.core.index_scope import file_page_counts, resolve_index_scope, stamp_index_scope

    counted = _eligible_and_paged(repo_path, parsed_files, graph_builder, git_meta_map)
    if counted is None:
        return
    eligible, page_paths = counted
    config = load_config(repo_path)
    stamp_index_scope(
        state,
        config,
        file_pages=file_page_counts(
            configured_cap=resolve_index_scope(state, config)["file_pages"]["configured_cap"],
            eligible=len(eligible),
            generated=len(eligible & page_paths),
        ),
    )


def file_paths_without_page(
    repo_path: Any,
    parsed_files: list | None,
    graph_builder: Any,
    git_meta_map: dict | None,
) -> list[str]:
    """Eligible files the store holds no file page for, the ones the scope counts as omitted.

    The cascade budget only defers pages: one past it is marked stale and a
    later run re-renders it. A file that never had a page has nothing to mark,
    so without this it stayed missing for good.
    """
    counted = _eligible_and_paged(repo_path, parsed_files, graph_builder, git_meta_map)
    if counted is None:
        return []
    eligible, page_paths = counted
    return sorted(eligible - page_paths)


def _eligible_and_paged(
    repo_path: Any,
    parsed_files: list | None,
    graph_builder: Any,
    git_meta_map: dict | None,
) -> tuple[set[str], set[str]] | None:
    """``(eligible file paths, paths with a live file page)``, or ``None`` when unknown."""
    if not parsed_files or graph_builder is None:
        return None
    from repowise.core.generation import GenerationConfig
    from repowise.core.generation.api_contract_detector import detect_code_api_contracts
    from repowise.core.generation.selection.selector import eligible_file_page_paths
    from repowise.core.repo_config import load_repo_config

    try:
        pagerank = graph_builder.pagerank()
    except Exception as exc:  # a released graph cannot rank anything
        log.debug("file_page_scope_skipped", error=str(exc))
        return None
    stored = run_async(_load_page_paths_and_hotspots(repo_path))
    if stored is None:
        return None
    page_paths, hotspots = stored
    for path, meta in (git_meta_map or {}).items():
        if meta.get("is_hotspot"):
            hotspots.add(path)
        else:
            hotspots.discard(path)
    # Route files get an API-contract page, not a file page; generation flags
    # them, and a count taken before it runs would call them missing.
    detect_code_api_contracts(parsed_files)
    eligible = eligible_file_page_paths(
        parsed_files,
        pagerank,
        hotspots=hotspots,
        dedupe_near_clones=GenerationConfig.from_repo_config(
            load_repo_config(Path(repo_path))
        ).dedupe_near_clones,
    )
    return eligible, page_paths


async def _load_page_paths_and_hotspots(repo_path: Any) -> tuple[set[str], set[str]] | None:
    """Paths with a live file page, and the stored hotspot paths."""
    from sqlalchemy import select

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.persistence.models import GitMetadata, Page

    engine = create_engine(get_db_url_for_repo(repo_path))
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            if repo is None:
                return None
            pages = await session.execute(
                select(Page.target_path).where(
                    Page.repository_id == repo.id,
                    Page.page_type == "file_page",
                    Page.freshness_status != "tombstone",
                )
            )
            hotspots = await session.execute(
                select(GitMetadata.file_path).where(
                    GitMetadata.repository_id == repo.id, GitMetadata.is_hotspot.is_(True)
                )
            )
            return set(pages.scalars()), set(hotspots.scalars())
    except Exception as exc:
        log.warning("file_page_scope_read_failed", error=str(exc))
        return None
    finally:
        await engine.dispose()


def _hold_content_pointers(
    new_state: dict, state: dict, content_snapshot: dict | None, *, clean: bool
) -> None:
    """Keep the null pointers of a content-synced run that left work behind.

    No repair marker can name a range without a commit, so the old baseline and
    the null pointers are what make the next update diff these files again.
    """
    if content_snapshot is not None and not clean:
        new_state["last_sync_commit"] = state.get("last_sync_commit")
        new_state["last_docs_commit"] = state.get("last_docs_commit")


def _persist_index_only_update(
    repo_path: Any,
    graph_builder: Any,
    git_meta_map: dict,
    dead_code_report: Any,
    partial_health_report: Any,
    state: dict,
    head: str | None,
    start: float,
    changed_paths: list[str],
    doc_drift_report: Any | None = None,
    file_diffs: list | None = None,
    knowledge_graph_result: Any | None = None,
    parsed_files: list | None = None,
    source_map: dict | None = None,
    degraded: list[str] | None = None,
    pages_rendered: int = 0,
    template_wiki: bool = False,
    git_decay_map: dict | None = None,
    exclude_patterns: list[str] | None = None,
    head_ts: float | None = None,
    force_full_rescore: bool = False,
    full_git_summary: Any | None = None,
    reconcile_full_scope: bool = False,
    full_generation_page_ids: set[str] | None = None,
    stamp_renderer: bool = True,
    dependency_fingerprints: dict[str, str] | None = None,
    vector_store: Any | None = None,
    require_config_rebuild_success: bool = False,
    history_window_changed: bool = False,
    deferred_page_scope: str | None = None,
    deferred_page_paths: list[str] | None = None,
    stale_config_buckets: Collection[str] = (),
    retain_config_fingerprint: bool = False,
    timings: PhaseTimings | None = None,
    unchecked_repair: dict | None = None,
    content_snapshot: dict[str, str] | None = None,
    content_docs_pending: bool = False,
    dead_code_failed: bool = False,
) -> None:
    """Persist the index-only update (graph + symbols + git + dead-code + health + KG),
    save state, and print the completion line. No LLM regeneration.

    ``force_full_rescore`` runs the full health re-score regardless of the
    periodic gate. Set by the config-changed caller, which relies on this path
    rather than re-scoring separately and returning — doing that advanced
    ``last_sync_commit`` past commits it never indexed.

    ``stamp_renderer`` False keeps the stored renderer fingerprint: the full
    re-render a renderer change asked for failed, so the next run retries it.

    ``stale_config_buckets`` names dependency buckets whose work this run did
    not finish (a deferred-docs run leaves ``generation`` stale): their hashes
    are kept from the stored state so the next run sees exactly those buckets
    as changed, instead of the whole config (#5944).

    ``retain_config_fingerprint`` keeps the stored broad config fingerprint
    too: a config re-embed that failed leaves its work owed, so the next run
    must still read the config as changed and embed again. Everything else
    this run did, the sync pointer included, is saved.

    ``timings`` is the run's phase table. Its ``run`` row is closed here, at
    the state write, and the whole table lands in ``state.json`` as
    ``phase_timings`` the way ``init`` records its own run.

    DB persistence delegates to :mod:`repowise.core.pipeline.incremental`;
    state-file updates and console reporting stay here. Best-effort steps
    that fail land in ``degraded`` and surface in the completion panel.

    ``content_snapshot`` is set on an index synced by file content (no commit
    to diff from, see ``repowise.core.ingestion.content_baseline``).
    ``content_docs_pending`` says model-written pages still owe this change, as
    ``last_docs_commit`` lagging behind would in git mode.
    """
    from repowise.core.pipeline.incremental import persist_incremental_index

    degraded = degraded if degraded is not None else []
    # Failures whose input was this commit range, kept apart from ``degraded``
    # (which also collects repo-wide and non-DB failures) because only these
    # strand data the advancing sync pointer would otherwise skip forever.
    failed_steps: list[str] = []
    # The deleted-file prune can stop without failing: it refuses a change that
    # looks like a broken run rather than a commit and leaves the rows alone.
    # That is not an error and no step was skipped, so it does not belong in
    # ``degraded`` — but it does stop the sync pointer below, because the index
    # no longer agrees with the commit about to be recorded (#5410).
    prune_refusals: list[str] = []
    degraded_before_persist = len(degraded)
    run_async(
        persist_incremental_index(
            repo_path,
            graph_builder,
            git_meta_map,
            dead_code_report,
            partial_health_report,
            changed_paths,
            dead_code_failed=dead_code_failed,
            doc_drift_report=doc_drift_report,
            file_diffs=file_diffs,
            knowledge_graph_result=knowledge_graph_result,
            parsed_files=parsed_files,
            source_map=source_map,
            git_decay_map=git_decay_map,
            full_git_summary=full_git_summary,
            history_window_changed=history_window_changed,
            reconcile_full_scope=reconcile_full_scope,
            full_generation_page_ids=full_generation_page_ids,
            vector_store=vector_store,
            deferred_page_scope=deferred_page_scope,
            deferred_page_paths=deferred_page_paths,
            log=console.print,
            degraded=degraded,
            failed_steps=failed_steps,
            retry_prune=PRUNE_REFUSED_AT in state,
            prune_refusals=prune_refusals,
            timings=timings,
        )
    )
    if require_config_rebuild_success and len(degraded) > degraded_before_persist:
        raise RuntimeError(
            "Configuration rebuild did not update every dependent store; "
            "the previous fingerprint was retained so the next update retries."
        )
    from repowise.cli.helpers import config_fingerprint
    from repowise.core.repo_config import config_dependency_fingerprints

    from .command import _current_renderer_fingerprint
    from .config_changes import retain_stale_buckets

    last_full_rescore_at, health_analyzer_version, security_scanner_version = (
        _rescore_stale_findings(
            repo_path,
            graph_builder,
            state,
            head_ts=head_ts,
            parsed_files=parsed_files,
            exclude_patterns=exclude_patterns,
            force_full_rescore=force_full_rescore,
            git_persisted="Git persist" not in failed_steps,
            timings=timings,
        )
    )
    stored_dependency_fps = state.get("config_dependency_fingerprints")
    stamped_dependency_fps = retain_stale_buckets(
        stored_dependency_fps,
        (
            dependency_fingerprints
            if dependency_fingerprints is not None
            else config_dependency_fingerprints(repo_path)
        ),
        stale_config_buckets,
    )
    new_state = {
        **state,
        "last_sync_commit": head,
        "last_full_rescore_at": last_full_rescore_at,
        "health_analyzer_version": health_analyzer_version,
        "security_scanner_version": security_scanner_version,
        "config_fingerprint": (
            state.get("config_fingerprint")
            if retain_config_fingerprint
            else config_fingerprint(repo_path)
        ),
        "config_dependency_fingerprints": stamped_dependency_fps,
        # Record the renderer this run rendered with. Without this an index-only
        # update that regenerated stale file pages leaves the stored fingerprint
        # at its old value, so ``renderer_changed`` stays true and every later
        # update pays a full reparse forever even though nothing is stale. This
        # is the keyless hot path (the post-commit hook), so a lingering reparse
        # here is exactly the cost the mode exists to avoid.
        "renderer_fingerprint": (
            _current_renderer_fingerprint(repo_path)
            if stamp_renderer
            else state.get("renderer_fingerprint")
        ),
    }
    _stamp_git_history(new_state, full_git_summary, failed_steps)
    # Before save_state, and reading ``state`` (the pre-update dict) for the old
    # pointer: this is what keeps a degraded run recoverable now that the
    # pointer below advances to head regardless.
    record_repair_marker(new_state, state, failed_steps)
    # A clean run clears the marker only if it re-covered the marker's range.
    if unchecked_repair is not None and "pending_repair" not in new_state:
        new_state["pending_repair"] = unchecked_repair
    # A hold recorded by an earlier run survives anything short of a run that
    # actually cleared the stale rows; only a clean persist may drop it.
    clear_prune_refusal(new_state)
    if failed_steps:
        prior = {**new_state, "last_sync_commit": state.get("last_sync_commit")}
        record_repair_marker(new_state, prior, failed_steps)
    if prune_refusals:
        # The prune refused to apply part of this change set, so the index is
        # behind the commit it would be recorded against. Leave the pointer
        # where it is and keep the hold: the row sets stay stale until an
        # authoritative re-init reconciles them, so a later refusal must not
        # advance the pointer either (#5410).
        new_state["last_sync_commit"] = state.get("last_sync_commit")
        new_state["last_docs_commit"] = state.get("last_docs_commit")
        # Recorded after the pointers are restored, so the hold names the
        # commit the index actually covers rather than the one it refused.
        record_prune_refusal(new_state, failed_steps)
        console.print(
            "[yellow]The deleted-file prune refused part of this change and left "
            "those rows in place; the sync pointer has not advanced, so the next "
            "update re-covers this range.[/yellow]"
        )
        for refusal in prune_refusals:
            console.print(f"[yellow]{refusal}[/yellow]")
    if failed_steps:
        console.print(
            "[yellow]Some data for this commit range was not persisted; "
            "the next update will re-cover it.[/yellow]"
        )
    content_clean = not (failed_steps or prune_refusals or content_docs_pending)
    _hold_content_pointers(new_state, state, content_snapshot, clean=content_clean)
    if not (failed_steps or prune_refusals):
        # Files an extractor change added or dropped are in this persist; a run
        # that left work behind keeps the old stamp so the next one re-covers them.
        from repowise.core.ingestion.extractor_claims import stamp_extractor_claims

        stamp_extractor_claims(new_state)
    backfill_docs_pointer(new_state, state)
    if template_wiki and pages_rendered and head:
        new_state["last_docs_commit"] = head
    if knowledge_graph_result is not None:
        try:
            from repowise.cli.state_persistence import build_kg_state, save_knowledge_graph_json

            save_knowledge_graph_json(repo_path, knowledge_graph_result)
            new_state["knowledge_graph"] = build_kg_state(knowledge_graph_result)
        except Exception as exc:
            console.print(f"[yellow]Knowledge-graph export skipped: {exc}[/yellow]")
            degraded.append(f"Knowledge-graph export: {exc}")
    if timings is not None:
        timings.stop("run")
        new_state["phase_timings"] = timings.totals
    _stamp_scope(repo_path, new_state, failed_steps)
    stamp_file_page_scope(repo_path, new_state, parsed_files, graph_builder, git_meta_map)
    save_state(repo_path, new_state)
    from repowise.core.ingestion.content_baseline import advance_baseline

    advance_baseline(repo_path, head, content_snapshot, clean=content_clean)
    elapsed = time.monotonic() - start
    from repowise.core.index_scope import upgrade_command

    from .reporting import show_index_only_completion

    show_index_only_completion(
        graph_builder=graph_builder,
        dead_code_report=dead_code_report,
        changed_count=len(changed_paths),
        git_files=len(git_meta_map or {}),
        elapsed=elapsed,
        degraded=degraded,
        pages_rendered=pages_rendered,
        template_wiki=template_wiki,
        changed_paths=changed_paths,
        upgrade_command=upgrade_command(new_state.get("index_scope")),
        ladder_step=_ladder_step(repo_path),
    )


def _ladder_step(repo_path: Path) -> tuple[str, str] | None:
    """The setup ladder's next step as a ``(command, what it does)`` row; None unread."""
    from repowise.cli.commands.next_cmd import next_pointer

    pointer = next_pointer(Path(repo_path))
    if pointer is None:
        return None
    if pointer["command"] is None:  # restart the configured agent and ask it
        return pointer["title"] or "", pointer["impact"] or ""
    title = pointer["title"] or ""
    # A gloss beside a command, lower case like the serve row under it.
    return pointer["command"], title[:1].lower() + title[1:]


class PageCheckpointer:
    """Best-effort per-page persistence during update-time generation.

    The final persist runs only after ALL pages are generated, so a crash
    midway used to re-bill every already-generated page on the next run:
    nothing durable recorded them. This sink upserts each page's DB row as
    it lands; on the rerun the generator's prompt-hash skip sees the
    persisted content and never re-calls the LLM for it.

    Purely a checkpoint: the final persist re-upserts every page anyway
    (idempotent), so any failure here flips the sink off, records one
    degraded entry, and the run continues exactly as before. Writes are
    serialized through a queue consumed by a single task, one short
    transaction per page, on a dedicated engine — generation itself only
    writes the vector store, so wiki.db is uncontended during this window.
    """

    def __init__(self, repo_path: Any, repo_name: str) -> None:
        self.repo_path = repo_path
        self.repo_name = repo_name
        self.failure: str | None = None
        self.persisted = 0
        self._queue: Any | None = None
        self._task: Any | None = None
        self._engine: Any | None = None
        self._session_factory: Any | None = None

    async def start(self) -> None:
        import asyncio

        try:
            from repowise.cli.helpers import get_db_url_for_repo
            from repowise.core.persistence import create_engine, create_session_factory

            self._engine = create_engine(get_db_url_for_repo(self.repo_path))
            self._session_factory = create_session_factory(self._engine)
            self._queue = asyncio.Queue()
            self._task = asyncio.create_task(self._drain())
        except Exception as exc:
            self.failure = str(exc)

    def on_page_ready(self, page: Any) -> None:
        """Sync callback handed to ``generate_all`` — enqueue, never block."""
        if self._queue is not None and self.failure is None:
            self._queue.put_nowait(page)

    async def commit_page(self, page: Any) -> None:
        """Commit the page before bounded rendering admits more work."""
        self.on_page_ready(page)
        if self._queue is not None:
            await self._queue.join()
        if self.failure is not None:
            raise RuntimeError(f"Page checkpoint failed: {self.failure}")

    async def mark_stale(self, page_ids: set[str]) -> None:
        """Mark the planned backlog before the first bounded page is committed."""
        from repowise.core.persistence import get_session, upsert_repository
        from repowise.core.pipeline.persist.tombstones import mark_page_ids_stale

        if self.failure is not None:
            raise RuntimeError(f"Page checkpoint failed: {self.failure}")
        async with get_session(self._session_factory) as session:
            repo = await upsert_repository(
                session, name=self.repo_name, local_path=str(self.repo_path)
            )
            await mark_page_ids_stale(session, repo.id, page_ids)

    async def load_prior_pages(self, page_ids: set[str]) -> dict:
        """Read the selected reuse bodies through this sink's native session."""
        from repowise.core.persistence import get_repository_by_path, get_session
        from repowise.core.persistence.crud import load_prior_pages

        async with get_session(self._session_factory) as session:
            repo = await get_repository_by_path(session, str(self.repo_path))
            return (
                {}
                if repo is None
                else await load_prior_pages(
                    session,
                    repo.id,
                    page_ids=sorted(page_ids),
                )
            )

    async def _drain(self) -> None:
        from repowise.core.persistence import (
            get_session,
            upsert_page_from_generated,
            upsert_repository,
        )

        queue = self._queue
        assert queue is not None  # start() creates the queue before scheduling this task.
        repo_id: str | None = None
        while True:
            page = await queue.get()
            if page is None:
                queue.task_done()
                return
            if self.failure is not None:
                queue.task_done()
                continue  # keep consuming so close() never hangs
            try:
                async with get_session(self._session_factory) as session:
                    if repo_id is None:
                        repo = await upsert_repository(
                            session, name=self.repo_name, local_path=str(self.repo_path)
                        )
                        repo_id = repo.id
                    await upsert_page_from_generated(session, page, repo_id)
                self.persisted += 1
            except Exception as exc:
                self.failure = str(exc)
                log.warning("page_checkpoint_disabled", error=str(exc))
            finally:
                queue.task_done()

    async def close(self) -> None:
        if self._queue is not None and self._task is not None:
            self._queue.put_nowait(None)
            await self._task
        if self._engine is not None:
            await self._engine.dispose()


def _persist_full_update(
    *,
    repo_path: Any,
    repo_name: str,
    generated_pages: list,
    file_diffs: list,
    git_meta_map: dict,
    new_decision_markers: list,
    decision_vector_store: Any | None,
    provider: Any,
    partial_health_report: Any,
    dead_code_report: Any,
    graph_builder: Any,
    knowledge_graph_result: Any | None,
    degraded: list[str],
    dead_code_failed: bool = False,
    doc_drift_report: Any | None = None,
    decay_paths: list[str] | None = None,
    parsed_files: list | None = None,
    source_map: dict | None = None,
    git_decay_map: dict | None = None,
    full_git_summary: Any | None = None,
    reconcile_full_scope: bool = False,
    reconcile_full_generation: bool = False,
    require_config_rebuild_success: bool = False,
    require_decision_persist_success: bool = False,
    history_window_changed: bool = False,
    failed_steps: list[str] | None = None,
    retry_prune: bool = False,
    prune_refusals: list[str] | None = None,
    timings: PhaseTimings | None = None,
) -> int:
    """Persist a full (LLM-regenerating) update in one transaction.

    Mirrors :func:`repowise.core.pipeline.incremental.persist_incremental_index`:
    one engine, one session, so a crash rolls the whole batch back instead of
    leaving pages committed but health/git/graph rows from the previous
    commit (the old shape here was eight separate auto-committing sessions).
    Page upserts fail loudly — pages are the point of docs mode; every other
    step degrades into ``degraded`` with a logged warning. FTS indexing stays
    outside the transaction: it is rebuildable and non-transactional anyway.

    Returns the repository's total page count after the write, so the caller
    can stamp ``state["total_pages"]`` with the real DB total (regeneration
    upserts existing pages, so accumulating ``len(generated_pages)`` inflates
    the count forever).

    ``failed_steps`` (when supplied) collects the range-scoped failed steps,
    as :func:`~repowise.core.pipeline.incremental.persist_incremental_index` does.
    """
    return run_async(
        _persist_full_update_async(
            repo_path=repo_path,
            repo_name=repo_name,
            generated_pages=generated_pages,
            file_diffs=file_diffs,
            git_meta_map=git_meta_map,
            new_decision_markers=new_decision_markers,
            decision_vector_store=decision_vector_store,
            provider=provider,
            partial_health_report=partial_health_report,
            dead_code_report=dead_code_report,
            dead_code_failed=dead_code_failed,
            graph_builder=graph_builder,
            knowledge_graph_result=knowledge_graph_result,
            degraded=degraded,
            doc_drift_report=doc_drift_report,
            decay_paths=decay_paths,
            parsed_files=parsed_files,
            source_map=source_map,
            git_decay_map=git_decay_map,
            full_git_summary=full_git_summary,
            reconcile_full_scope=reconcile_full_scope,
            reconcile_full_generation=reconcile_full_generation,
            require_config_rebuild_success=require_config_rebuild_success,
            require_decision_persist_success=require_decision_persist_success,
            history_window_changed=history_window_changed,
            failed_steps=failed_steps,
            retry_prune=retry_prune,
            prune_refusals=prune_refusals if prune_refusals is not None else [],
            timings=timings,
        )
    )


async def _persist_full_update_async(
    *,
    repo_path: Any,
    repo_name: str,
    generated_pages: list,
    file_diffs: list,
    git_meta_map: dict,
    new_decision_markers: list,
    decision_vector_store: Any | None,
    provider: Any,
    partial_health_report: Any,
    dead_code_report: Any,
    graph_builder: Any,
    knowledge_graph_result: Any | None,
    degraded: list[str],
    dead_code_failed: bool = False,
    doc_drift_report: Any | None = None,
    decay_paths: list[str] | None = None,
    parsed_files: list | None = None,
    source_map: dict | None = None,
    git_decay_map: dict | None = None,
    full_git_summary: Any | None = None,
    reconcile_full_scope: bool = False,
    reconcile_full_generation: bool = False,
    require_config_rebuild_success: bool = False,
    require_decision_persist_success: bool = False,
    history_window_changed: bool = False,
    failed_steps: list[str] | None = None,
    retry_prune: bool = False,
    prune_refusals: list[str] | None = None,
    timings: PhaseTimings | None = None,
) -> int:
    from .full_persist import FullUpdatePersist, write_full_update

    ctx = FullUpdatePersist(
        repo_path=repo_path,
        repo_name=repo_name,
        generated_pages=generated_pages,
        file_diffs=file_diffs,
        git_meta_map=git_meta_map,
        new_decision_markers=new_decision_markers,
        decision_vector_store=decision_vector_store,
        provider=provider,
        partial_health_report=partial_health_report,
        dead_code_report=dead_code_report,
        dead_code_failed=dead_code_failed,
        graph_builder=graph_builder,
        knowledge_graph_result=knowledge_graph_result,
        doc_drift_report=doc_drift_report,
        decay_paths=decay_paths,
        parsed_files=parsed_files,
        source_map=source_map,
        git_decay_map=git_decay_map,
        full_git_summary=full_git_summary,
        reconcile_full_scope=reconcile_full_scope,
        reconcile_full_generation=reconcile_full_generation,
        full_generation_page_ids=(
            {page.page_id for page in generated_pages} if reconcile_full_generation else None
        ),
        require_config_rebuild_success=require_config_rebuild_success,
        require_decision_persist_success=require_decision_persist_success,
        history_window_changed=history_window_changed,
        # A config scope change re-covers every parsed file, not just the diff.
        changed_paths=(
            [parsed.file_info.path for parsed in parsed_files or []]
            if reconcile_full_scope
            else persisted_paths(file_diffs, graph_builder)
        ),
        log=console.print,
        degraded=degraded,
        failed_steps=failed_steps,
        retry_prune=retry_prune,
        prune_refusals=prune_refusals if prune_refusals is not None else [],
        timings=timings,
    )
    return await write_full_update(ctx)


async def _rescore_health_from_db(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    exclude_patterns: list[str],
    *,
    timings: PhaseTimings | None = None,
) -> None:
    """Full-replace health re-score reading git metadata from the DB.

    Shared by the config-changed rebuild path and the periodic decay re-score
    (#728); the work lives in core so the workspace update can run it too.
    Stages record ``rescore.*`` rows in *timings*.
    """
    await rescore_health_from_store(
        repo_path,
        graph_builder,
        parsed_files,
        exclude_patterns,
        log=console.print,
        timings=timings,
    )


def _run_full_health_rescore(
    repo_path: Any,
    exclude_patterns: list[str],
    state: dict,
    head: str | None,
    curr_fingerprint: str,
    *,
    dependency_fingerprints: dict[str, str] | None = None,
    timings: PhaseTimings | None = None,
) -> None:
    """Rebuild graph and re-run full health analysis when config changed.

    Rebuilds the graph (config edits can change parsing/excludes), then delegates
    to :func:`_rescore_health_from_db` for the full-replace re-score. On success
    advances ``last_sync_commit`` + ``config_fingerprint`` so the config change
    is not re-detected; on failure leaves the fingerprint so the next update
    retries.
    """
    import time

    start = time.monotonic()

    # Share the rebuild path with the incremental update so both produce the
    # same graph (same parser, same framework-aware synthetic edges).
    with timed(timings, "rebuild"):
        # Sources too: the framework-edge pass reads them, and a file it cannot
        # read makes test selection keep every test under its conftests.
        parsed_files, _source_map, graph_builder, _repo_structure, _file_count = _build_repo_graph(
            repo_path,
            exclude_patterns,
            collect_sources=True,
            include_submodules=bool(state.get("include_submodules", False)),
            include_nested_repos=bool(state.get("include_nested_repos", False)),
        )

    # Fan-out metric precompute (mirrors _rebuild_graph_and_git) — the
    # rescore persists graph nodes too, which reads every metric. Best-effort:
    # metrics fall back to lazy computation.
    with contextlib.suppress(Exception):
        run_async(graph_builder.compute_metrics_parallel())

    # The re-score rewrites the graph node rows from this graph, which has no
    # co-change edges, and saves no snapshot: the stored metric memo no longer
    # stands for those rows, so the next update computes and writes them.
    from repowise.core.pipeline.incremental.graph_seed import discard_snapshot_metrics

    discard_snapshot_metrics(repo_path)

    try:
        with timed(timings, "rescore"):
            run_async(
                _rescore_health_from_db(
                    repo_path, graph_builder, parsed_files, exclude_patterns, timings=timings
                )
            )
    except Exception as exc:
        # Return without advancing the fingerprint so the next update retries.
        console.print(f"[yellow]Health re-score failed: {exc}[/yellow]")
        raise

    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION

    # Same full-replace re-score the periodic gate runs, so it restarts the same
    # cadence. Left unstamped when git is unreadable: the gate cannot fire
    # without a head_ts either.
    new_state = {
        **state,
        "last_sync_commit": head,
        "config_fingerprint": curr_fingerprint,
        # These rows were just rewritten by this analyzer.
        "health_analyzer_version": HEALTH_ANALYZER_VERSION,
    }
    if dependency_fingerprints is not None:
        new_state["config_dependency_fingerprints"] = dependency_fingerprints
    rescored_at = head_commit_ts(repo_path)
    if rescored_at is not None:
        new_state["last_full_rescore_at"] = rescored_at
    if timings is not None:
        timings.stop("run")
        new_state["phase_timings"] = timings.totals
    from repowise.core.index_scope import stamp_index_scope

    stamp_index_scope(
        new_state, load_config(repo_path), analysis={"unavailable": [], "skipped": []}
    )
    save_state(repo_path, new_state)
    elapsed = time.monotonic() - start
    console.print(f"[green]Config-triggered health re-score complete[/green] in {elapsed:.1f}s")


# Periodic idle-file health re-score cadence (#728). The cheap git-metadata
# decay refresh runs every update, but the health *findings* for idle files only
# recover when the analyzer re-scores them. Those biomarkers have a ~125-180d
# half-life, so weekly is ample. The interval is anchored to the repo's
# HEAD commit timestamp (not wall clock), like the git history windows, so it
# stays deterministic on historical checkouts; override for tests.
_FULL_RESCORE_INTERVAL_DAYS = 7.0

# The malformed-value warning is global, not per-repo. `_full_rescore_interval_days`
# is consulted once per repo in a workspace fan-out, `repowise watch` and post-commit
# hook updates, so a naive warn-in-except would spam the terminal once per repo. Hoist
# the once-per-invocation guarantee into a module-level guard (#1371).
_FULL_RESCORE_WARNING_SENT = False


def _full_rescore_interval_days() -> float:
    global _FULL_RESCORE_WARNING_SENT
    raw = os.environ.get("REPOWISE_FULL_RESCORE_INTERVAL_DAYS", "").strip()
    if raw:
        try:
            days = float(raw)
            if math.isnan(days) or days == math.inf:
                raise ValueError(raw)
            return max(0.0, days)
        except ValueError:
            if not _FULL_RESCORE_WARNING_SENT:
                _FULL_RESCORE_WARNING_SENT = True
                err_console.print(
                    "[yellow]Warning:[/yellow] "
                    f"REPOWISE_FULL_RESCORE_INTERVAL_DAYS must be a number "
                    f"(got '{raw}'); using {_FULL_RESCORE_INTERVAL_DAYS:.0f}-day default"
                )
    return _FULL_RESCORE_INTERVAL_DAYS


def parser_changed(repo_path: Path) -> bool:
    """Whether the stored graph edges were written by a different parser.

    Compares the fingerprint ``persist_incremental_edges`` stamped on the repo
    row with the running ``graph_fingerprint()``. An unstamped row **is** a
    change: ``init`` stamps a fresh store, so an unstamped one was written
    before the stamp or re-indexed over older edges, and the re-parse this
    triggers is the widen that reconciles and stamps it. Reading absence as
    current let a parser-only release report "already up to date" on a quiet
    checkout. A store that cannot be read, has no repository row, or has no
    edges to reconcile, is not.

    Also true when a test file was never checked for reaching code outside its
    imports (an index built before that check): selection would run everything until
    the re-parse stamps it, so a quiet repo must not take the shortcut.
    """
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.analysis.test_reachability import unscanned_test_files
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.pipeline.persist import has_graph_edges

    async def _stored() -> bool:
        engine = create_engine(get_db_url_for_repo(repo_path))
        try:
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo = await get_repository_by_path(session, str(repo_path))
                if repo is None:
                    return False
                stored = repo.graph_edges_parser_fingerprint
                if stored is None:
                    # Unstamped with no edges is a store nothing ever indexed
                    # into: there is nothing a re-parse could reconcile.
                    if await has_graph_edges(session, repo.id):
                        return True
                elif stored != graph_fingerprint():
                    return True
                return bool(await unscanned_test_files(session, repo.id))
        finally:
            await engine.dispose()

    try:
        return run_async(_stored())
    except Exception as exc:
        log.debug("parser_change_check_failed", error=str(exc))
        return False


def renderer_changed(
    stored_fp: str | None, current_fp: str, docs_mode: str, *, index_only: bool
) -> bool:
    """Whether the structural pages were rendered by a different renderer.

    A missing stamp counts as a change; an empty current fingerprint (computing
    it failed) disables the gate. A wiki with no docs has nothing to re-render,
    and a model wiki waits for a full update, the run that can re-render it.
    """
    return (
        bool(current_fp)
        and stored_fp != current_fp
        and docs_mode != "none"
        and not (index_only and docs_mode == "llm")
    )


def rescan_security_if_changed(repo_path: Any, state: dict, exclude_patterns: list[str]) -> bool:
    """Full security rescan when the scanner changed, stamping ``state`` on success.

    Returns True only when it rescanned and stamped, so the caller knows
    ``state`` needs saving. A failed rescan leaves the stamp for a retry.
    """
    if not security_scanner_changed(state):
        return False
    if not run_full_security_rescan(repo_path, exclude_patterns):
        return False
    from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION

    state["security_scanner_version"] = SECURITY_SCANNER_VERSION
    return True


def full_rescore_due(state: dict, head_ts: float | None) -> bool:
    """Whether a full health re-score is due this update.

    Three independent triggers:

    * the analyzer changed since these rows were written — re-score now, so a
      correction lands on the next update rather than waiting out the timer;
    * this update re-reads the whole git history over rows a stamped walk
      wrote (rules changed, or a linked bug issue came or went): every file's
      git rows move, prior-defect counts among them, and a finding scored over
      the old rows would outlive them;
    * the periodic idle-file cadence (#728).

    The version check is deliberately ahead of the ``head_ts`` guard: an
    analyzer change invalidates the rows whether or not git is readable.

    Absent ``head_ts`` (git unavailable) → the time gate cannot fire. Absent
    time stamp (never re-scored, or legacy state) → due, to establish the
    recovered baseline.
    """
    if health_analyzer_changed(state):
        return True
    if GIT_HISTORY_VERSION_KEY in state and git_history_stale(state):
        return True
    if head_ts is None:
        return False
    last = state.get("last_full_rescore_at")
    if not isinstance(last, int | float):
        return True
    return (head_ts - float(last)) >= _full_rescore_interval_days() * 86400.0


def run_decay_health_rescore(
    repo_path: Any,
    graph_builder: Any,
    parsed_files: list,
    exclude_patterns: list[str],
    *,
    timings: PhaseTimings | None = None,
) -> bool:
    """Periodic full health re-score off the already-built graph (#728).

    Reuses the update's ``graph_builder`` / ``parsed_files`` (no second rebuild)
    and reads the just-refreshed git_metadata from the DB, so idle files' health
    findings recover in lockstep with their decayed inputs. Best-effort: returns
    True on success so the caller can stamp ``last_full_rescore_at``; a failure
    is logged and leaves the stamp so the next update retries.
    """
    try:
        run_async(
            _rescore_health_from_db(
                repo_path, graph_builder, parsed_files, exclude_patterns, timings=timings
            )
        )
        return True
    except Exception as exc:
        console.print(f"[yellow]Idle-file health re-score skipped: {exc}[/yellow]")
        return False


def run_full_security_rescan(repo_path: Any, exclude_patterns: list[str]) -> bool:
    """Rescan every tracked working-tree file against the current scanner (#3072).

    Unlike the health decay rescore, there is no stored structural fact to
    replay from the DB: a security finding comes from the raw source text, so
    this does its own full parse (``collect_sources=True``) rather than reusing
    the update's changed-files-only ``parsed_files``. Best-effort: returns True
    on success so the caller can stamp ``security_scanner_version``; a failure
    is logged and leaves the stamp so the next update retries.
    """
    try:
        run_async(_security_rescan_from_full_parse(repo_path, exclude_patterns))
        return True
    except Exception as exc:
        console.print(f"[yellow]Full security rescan skipped: {exc}[/yellow]")
        return False


async def _security_rescan_from_full_parse(repo_path: Any, exclude_patterns: list[str]) -> None:
    """Full-replace security rescan over every tracked working-tree file.

    Symbol-name findings (``SYMBOL_NAME_KINDS``) need the parsed symbols, so
    this does its own full repo parse with ``collect_sources=True`` rather
    than the changed-files-only ``parsed_files`` the rest of ``update`` works
    from, the same way ``init`` has the full source available for its first
    scan. ``replace_findings`` only ever deletes/replaces working-tree rows
    (``commit_sha`` empty); history rows from ``scan --history`` are untouched.
    """
    from repowise.core.pipeline.persist import rescan_repo_security

    parsed_files, source_map, _graph_builder, _repo_structure, _file_count = _build_repo_graph(
        repo_path, exclude_patterns, collect_sources=True
    )
    await rescan_repo_security(repo_path, parsed_files, source_map)
