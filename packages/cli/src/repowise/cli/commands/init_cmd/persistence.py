"""Database / state / config persistence for ``repowise init``.

Saves a :class:`PipelineResult` to the repo-local SQLite database, manages the
resume controller + ledger, and writes ``state.json`` / ``config.yaml`` for both
index-only and full (docs) runs. The single-repo and workspace flows both route
their persistence through here.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

import structlog

from repowise.cli._repo_session import open_repo_db
from repowise.cli.helpers import (
    config_fingerprint,
    get_head_commit,
    head_commit_ts,
    load_config,
    load_state,
    run_async,
    save_config,
    save_state,
    stamp_offered_slots,
)
from repowise.cli.state_persistence import build_kg_state, save_knowledge_graph_json
from repowise.core.analysis.decisions import mining_state
from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION
from repowise.core.decision_lanes import record_decision_lanes
from repowise.core.docs_mode import docs_mode_state_fields
from repowise.core.generation.models import count_stub_fallbacks
from repowise.core.index_scope import (
    dropped_files_scope,
    file_page_scope,
    stamp_index_scope,
)
from repowise.core.ingestion.git_indexer import GIT_HISTORY_VERSION, GIT_HISTORY_VERSION_KEY
from repowise.core.pipeline.incremental.prune import PRUNE_REFUSED_AT, clear_prune_refusal
from repowise.core.pipeline.index_ahead import clear_index_ahead
from repowise.core.pipeline.index_persistence import (
    IndexWrite,
    apply_index_persistence,
    publish_index_persistence,
)
from repowise.core.pipeline.phase_timing import stamp_timings
from repowise.core.pipeline.uncommitted_reads import store_index_reads
from repowise.core.repo_config import config_dependency_fingerprints

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_T = TypeVar("_T")

logger = structlog.get_logger(__name__)


#: Seconds to wait before each retry. Two attempts total, so one entry.
_RETRY_BACKOFF_S: tuple[float, ...] = (1.0,)

#: Driver exceptions that mean "the connection went away", matched by class name
#: so this module does not import asyncpg (an optional dependency) to name them.
#: Anything not in here — IntegrityError, DataError, ProgrammingError, a bug in
#: an ``update_fn`` — is never retried: those are defects, and a retry only
#: moves the failure to a second stack trace.
_CONNECTION_LOSS_ERRORS: frozenset[str] = frozenset(
    {
        "ConnectionDoesNotExistError",
        "ConnectionFailureError",
        "AdminShutdownError",
        "CannotConnectNowError",
        "TooManyConnectionsError",
    }
)


def _is_connection_loss(exc: BaseException) -> bool:
    """Whether *exc* is the database going away rather than the work being wrong.

    SQLAlchemy wraps driver errors, so the wrapped ``orig`` is checked too — a
    bare ``OperationalError`` from a statement bug would otherwise look
    retryable. The check is deliberately name-based: the driver is optional, and
    importing it to write an ``isinstance`` would make this a hard dependency.
    """
    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if any(cls.__name__ in _CONNECTION_LOSS_ERRORS for cls in type(current).__mro__):
            return True
        # ``orig`` is SQLAlchemy's wrapper for the driver error and ``__cause__``
        # is an explicit ``raise ... from``. ``__context__`` is deliberately not
        # followed: Python sets it implicitly for any exception raised inside an
        # ``except`` block, so a bug thrown from an update_fn while handling a
        # driver error would inherit that error as its context and look like a
        # dropped connection — the transient-looking failure this exists to
        # refuse.
        for attr in ("orig", "__cause__"):
            nested = getattr(current, attr, None)
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


async def _persist_domain(
    sf: async_sessionmaker[AsyncSession],
    domain: str,
    work: Callable[[AsyncSession], Awaitable[_T]],
    timings: Any | None = None,
) -> _T:
    """Retry only this transaction, returning its output after commit and close.

    Each callback invocation owns its output; failed-attempt IDs must never be
    accumulated by its caller. A fresh session is not necessarily a new physical
    connection: SQLAlchemy's pool handles invalidated driver connections.
    """
    import asyncio

    from repowise.core.persistence import get_session
    from repowise.core.pipeline import timed

    for attempt in range(len(_RETRY_BACKOFF_S) + 1):
        try:
            # Enter the timer after work, but exit it after get_session commits.
            # ExitStack also closes the timer when the context-exit commit fails.
            with ExitStack() as commit_timer:
                async with get_session(sf) as session:
                    output = await work(session)
                    commit_timer.enter_context(timed(timings, f"persist.commit.{domain}"))
            return output
        except Exception as exc:
            if attempt == len(_RETRY_BACKOFF_S) or not _is_connection_loss(exc):
                raise
            logger.warning(
                "persist_connection_lost", domain=domain, attempt=attempt + 1, error=str(exc)
            )
            print(
                f"The database connection was lost during persist ({domain}, "
                f"{type(exc).__name__}); retrying on a fresh session."
            )
            await asyncio.sleep(_RETRY_BACKOFF_S[attempt])
    raise AssertionError("unreachable")


async def build_resume_controller(repo_path: Path, *, resume: bool) -> tuple[Any, Any]:
    """Create the repo row + a ResumeController bound to a fresh engine.

    Returns ``(controller, engine)``. The caller runs the pipeline in the same
    event loop and disposes the engine afterwards. The repository row is
    created up front so the controller checkpoints against a real
    ``Repository.id`` (not ``str(repo_path)``), and so an interrupted run
    leaves a resumable, persisted index behind.
    """
    from repowise.core.pipeline.resume import ResumeController
    from repowise.core.update_lock import holds_init_lock

    engine, sf, repo_id = await open_repo_db(repo_path)
    # An overlapping init that lost the lock must not reap the owner's live rows.
    controller = ResumeController(
        sf, repo_id, resume=resume, reap_abandoned=holds_init_lock(repo_path)
    )
    return controller, engine


# Chunk size for the preserved-page FTS backfill — keeps the IN (...) below
# under SQLite's host-parameter limit and bounds how much page content is held
# in memory at once.
_FTS_BACKFILL_CHUNK = 200


async def _index_preserved_pages(
    sf: Any, fts: Any, repository_id: str, preserved_page_ids: set[str] | None
) -> None:
    """Full-text index the pages a resumed run kept rather than regenerated.

    ``page_fts`` is a standalone FTS5 table with no triggers: a row appears
    only when something calls :meth:`FullTextSearch.index`. The incremental
    flush during generation writes SQL and nothing else, so a run killed before
    its final persist leaves pages that exist in ``wiki_pages`` and are absent
    from search. Those are exactly the pages a resume preserves, which would
    make "your pages were kept" true in the database and false in every search
    that goes looking for them.

    Reads title + content back from SQL because a preserved page was never in
    this run's memory. ``index`` is delete-then-insert, so re-indexing a page
    that already had a row is a no-op in effect. Best-effort: search being
    stale must never fail a run whose pages are already committed.
    """
    if fts is None or not preserved_page_ids:
        return

    from sqlalchemy import select

    from repowise.core.persistence import get_session
    from repowise.core.persistence.models import Page

    ids = sorted(preserved_page_ids)
    try:
        for i in range(0, len(ids), _FTS_BACKFILL_CHUNK):
            batch = ids[i : i + _FTS_BACKFILL_CHUNK]
            async with get_session(sf) as session:
                rows = (
                    await session.execute(
                        select(
                            Page.id,
                            Page.title,
                            Page.content,
                            Page.summary,
                            Page.target_path,
                            Page.digest,
                        ).where(
                            Page.repository_id == repository_id,
                            Page.id.in_(batch),
                            Page.freshness_status != "tombstone",
                        )
                    )
                ).all()
            await fts.index_many(
                [
                    (
                        page_id,
                        title or "",
                        content or "",
                        summary or "",
                        target_path or "",
                        digest or "",
                    )
                    for page_id, title, content, summary, target_path, digest in rows
                ]
            )
    except Exception as exc:  # pragma: no cover - defensive
        logger.debug("persist.preserved_fts_backfill_failed", error=str(exc))


async def _delete_page_vectors(
    engine: Any, repo_path: Path, store: Any, page_ids: set[str]
) -> None:
    """Delete retired vectors, opening an existing fast-mode store only for cleanup."""
    if not page_ids:
        return
    try:
        if store is not None:
            await store.delete_many(sorted(page_ids))
            return
        from repowise.cli.providers.vector_store import store_holds_vectors
        from repowise.core.persistence.vector_store import NumpyVectorStore
        from repowise.core.persistence.vector_store.numpy_store import vectors_dir
        from repowise.core.providers.embedding.base import MockEmbedder

        store_dir = vectors_dir(repo_path)
        if not store_holds_vectors(store_dir):
            return
        # Delete-only: the mock never writes a vector here.
        temporary = NumpyVectorStore(store_dir, embedder=MockEmbedder())
        try:
            await temporary.delete_many(sorted(page_ids))
        finally:
            await temporary.close()
    except Exception:
        await engine.dispose()
        raise


async def _load_search_cleanup_debt(
    session: Any, repo_id: str, repo_path: Path
) -> dict[str, set[str]]:
    """Seed pre-existing tombstones once, then load pending search cleanup."""
    from sqlalchemy import select

    from repowise.core.persistence.models import Page
    from repowise.core.pipeline.cleanup_debt import (
        load_cleanup_debt,
        seed_tombstone_cleanup_debt,
        tombstone_cleanup_seeded,
    )

    if not tombstone_cleanup_seeded(repo_path):
        legacy_ids = set(
            (
                await session.execute(
                    select(Page.id).where(
                        Page.repository_id == repo_id, Page.freshness_status == "tombstone"
                    )
                )
            ).scalars()
        )
        seed_tombstone_cleanup_debt(repo_path, legacy_ids)
    return load_cleanup_debt(repo_path)


async def persist_result(
    result: Any,
    repo_path: Path,
    progress: Any | None = None,
    timings: Any | None = None,
) -> None:
    """Persist a PipelineResult to the local SQLite database.

    Handles both index-only (no pages) and full (with pages + FTS) modes.

    *progress* is optional, and closing the phase is all it is used for here.
    The full-text index used to be written a page at a time, which was minutes
    of silence on a large wiki and earned a bar with a real denominator; it is
    one statement now, and nothing else persistence does is proportional to
    the page count, so the phase the CLI opens stays indeterminate.

    *timings* splits that span into its SQL and full-text halves, which the
    single ``persist`` number cannot distinguish.
    """

    from repowise.core.ingestion.document_sections import embed_section_pages, section_fts_rows
    from repowise.core.persistence import (
        FullTextSearch,
        refresh_planner_stats,
        upsert_repository,
    )
    from repowise.core.persistence.crud import (
        TECH_STACK_KEY,
        record_unindexed_submodules,
        take_deleted_decision_vector_ids,
    )
    from repowise.core.pipeline import (
        persist_analysis,
        persist_generation,
        persist_pipeline_result,
        sweep_stale_generated_pages,
        timed,
        tombstone_absent_file_pages,
    )
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt, record_cleanup_debt
    from repowise.core.pipeline.persist import (
        persist_document_sections,
        persist_entries,
        persist_routes,
        persist_statement_sites,
        persist_symbol_analysis,
        sweep_store_hygiene,
    )
    from repowise.core.pipeline.progress import substep

    repair_prune = PRUNE_REFUSED_AT in load_state(repo_path)
    # A folder with no commit has no Git index to wait for; its traversal is
    # the authoritative rewrite on its own.
    repair_head = get_head_commit(repo_path) if repair_prune else None
    if repair_head and getattr(result, "git_summary", None) is None:
        raise RuntimeError("Cannot reconcile the refused prune without a successful Git index")

    # When a ResumeController persisted the INDEX phase incrementally during
    # the run, the graph + git + symbols are already on disk — write only the
    # analysis + generation outputs here (avoids re-persisting a rehydrated
    # graph and a redundant full index write).
    index_done = bool(getattr(result, "index_persisted_incrementally", False))
    if repair_prune and index_done:
        raise RuntimeError("A refused prune needs a fresh full traversal, not a checkpoint")
    engine, sf, _repo_id = await open_repo_db(repo_path, repo_name=result.repo_name)

    persisted_repo_id: str = _repo_id
    # A held prune's repair keeps the old sync time until recovery finishes.
    prior_synced_at: Any = None
    debt_fts: set[str] = set()
    # Vector ids of decision records the analysis domain deleted; the
    # generation domain drops them with the rest of its vector deletes.
    decision_vector_ids: set[str] = set()

    async def _repository(session: AsyncSession) -> str:
        nonlocal prior_synced_at
        # Only the primitive ID crosses this transaction boundary. The factory
        # already configures the underlying sync session with expiry disabled.
        repo = await upsert_repository(
            session,
            name=result.repo_name,
            local_path=str(repo_path),
            stamp_head=not repair_prune,
        )
        if repair_prune:
            prior_synced_at = repo.updated_at
        # Persist the detected tech stack into the repository's settings
        # blob. Merge into any pre-existing settings so we don't clobber
        # unrelated state (workspace flags, etc.). Done here rather than
        # in upsert_repository so the persistence helper stays
        # signature-stable.
        if getattr(result, "tech_stack", None):
            import json as _json

            try:
                existing = _json.loads(repo.settings_json or "{}")
                if not isinstance(existing, dict):
                    existing = {}
            except Exception:
                existing = {}
            existing[TECH_STACK_KEY] = result.tech_stack
            repo.settings_json = _json.dumps(existing)
        traversal_stats = getattr(result, "traversal_stats", None)
        if traversal_stats is not None:
            record_unindexed_submodules(repo, traversal_stats.unindexed_submodules)
        return repo.id

    async def _analysis(session: AsyncSession) -> set[str]:
        # Health runs after the INDEX checkpoint and mutates the in-memory
        # symbol complexities. Reconcile them again in this required
        # transaction: it heals a best-effort checkpoint failure, and if this
        # write also fails the ledger below cannot claim ANALYSIS is complete
        # with parser-default complexity still on disk. When the ANALYSIS
        # checkpoint landed, it already wrote these rows from the same reports,
        # and nothing since has changed them: writing them again cost as long
        # as the checkpoint itself on a large repo. The ceiling: a best-effort
        # step the checkpoint logged and skipped (a drift or snapshot write)
        # waits for the next index, not this one.
        if not getattr(result, "analysis_persisted_incrementally", False):
            with timed(timings, "persist.analysis"):
                if getattr(result, "health_report", None) is not None:
                    await persist_symbol_analysis(
                        session, persisted_repo_id, getattr(result, "parsed_files", None)
                    )
                await persist_analysis(result, session, persisted_repo_id)
        # Both read every source file: minutes on a large repo.
        with substep(progress, "persist.sites"):
            with timed(timings, "persist.routes"):
                await persist_routes(result, session, persisted_repo_id)
            with timed(timings, "persist.entries"):
                await persist_entries(
                    session, persisted_repo_id, result.graph_builder, result.parsed_files
                )
            with timed(timings, "persist.statement_sites"):
                await persist_statement_sites(result, session, persisted_repo_id)
        # The decision records persist_analysis deleted are noted on this
        # session's info, which closes with it: take their vector ids here so
        # the generation domain can drop them with its own vector deletes.
        return await take_deleted_decision_vector_ids(session)

    async def _generation(session: AsyncSession) -> list[str]:
        nonlocal debt_fts
        swept_page_ids: list[str] = []
        if index_done:
            with timed(timings, "persist.generation"):
                await persist_generation(result, session, persisted_repo_id)
            # persist_generation has already upserted the current pages, so the
            # sweep only retires structurally-keyed pages this run did not
            # reproduce. Without it the incremental-index path (every normal
            # single-repo init) strands stale community-N / layer pages
            # forever. A type is swept when the run produced pages of it OR
            # declared authority over it (curated runs are authoritative for
            # module/layer pages even when every module page was skipped as
            # 1:1 with a layer); types that are neither stay protected. Pages a
            # resumed run skipped count as reproduced — they are absent from
            # ``generated_pages`` precisely because they already exist.
            swept_page_ids += await sweep_stale_generated_pages(
                session,
                persisted_repo_id,
                result.generated_pages,
                getattr(result, "authoritative_page_types", None),
                getattr(result, "preserved_page_ids", None),
            )
            swept_page_ids += await sweep_store_hygiene(
                session, persisted_repo_id, getattr(result, "parsed_files", None)
            )
            swept_page_ids += await persist_document_sections(
                result, session, persisted_repo_id, repo_path
            )
            await apply_index_persistence(
                session,
                persisted_repo_id,
                IndexWrite(
                    "full",
                    result.parsed_files,
                ),
            )
        else:
            swept_page_ids = await persist_pipeline_result(
                result, session, persisted_repo_id, scan_commit_health=False, progress=progress
            )
        # The vector side of what the branch retired goes before the SQL side
        # commits. A drop between them then leaves embeddings gone and rows
        # present, which the next run re-creates — never the reverse, where a
        # committed deletion keeps an embedding nothing will ever remove.
        store = getattr(result, "vector_store", None)
        debt = await _load_search_cleanup_debt(session, persisted_repo_id, repo_path)
        regenerated_ids = {page.page_id for page in result.generated_pages or []}
        vector_ids = (
            set(swept_page_ids)
            | (debt["vectors"] - regenerated_ids)
            # Records persist_analysis deleted in the analysis domain; the
            # pipeline-result branch returns its own with the swept ids.
            | decision_vector_ids
            | await take_deleted_decision_vector_ids(session)
        )
        record_cleanup_debt(repo_path, "vectors", vector_ids)
        await _delete_page_vectors(engine, repo_path, store, vector_ids)
        clear_cleanup_debt(repo_path, "vectors", vector_ids)
        if prior_synced_at is not None:
            # Git totals write a sync timestamp. Keep the old one until recovery
            # finishes, so a failed recovery cannot advertise a fresh sync.
            from repowise.core.persistence.models import Repository

            repo = await session.get(Repository, persisted_repo_id)
            if repo is not None:
                repo.updated_at = prior_synced_at
        clear_cleanup_debt(repo_path, "vectors", regenerated_ids)
        record_cleanup_debt(repo_path, "fts", set(swept_page_ids))
        debt_fts = set(debt["fts"]) | set(swept_page_ids)
        return swept_page_ids

    async def _tombstones(session: AsyncSession) -> list[str]:
        nonlocal debt_fts
        # An init has no diff: retire pages whose files have simply disappeared.
        # Keep ordinary sweep errors best-effort, but never swallow a connection
        # loss (which must retry the entire domain, including vector deletions).
        try:
            tombstoned = await tombstone_absent_file_pages(session, persisted_repo_id, repo_path)
        except Exception as exc:
            if _is_connection_loss(exc):
                raise
            logger.warning("tombstone_absent_sweep_failed", error=str(exc))
            return []
        store = getattr(result, "vector_store", None)
        tombstoned_ids = set(tombstoned)
        record_cleanup_debt(repo_path, "vectors", tombstoned_ids)
        await _delete_page_vectors(engine, repo_path, store, tombstoned_ids)
        clear_cleanup_debt(repo_path, "vectors", tombstoned_ids)
        record_cleanup_debt(repo_path, "fts", tombstoned_ids)
        debt_fts |= tombstoned_ids
        return tombstoned

    async def _job(session: AsyncSession) -> None:
        await _record_completed_init_job(session, persisted_repo_id, result.generated_pages)

    async def _full_text(fts: Any, swept_page_ids: list[str]) -> None:
        with timed(timings, "persist.fts"):
            # What this run retired plus whatever an earlier run (or an
            # earlier attempt of this one) could not finish deleting. Recorded
            # before the delete and cleared after it, so a crash mid-delete is
            # retried by the next init instead of leaving a tombstoned page
            # findable.
            cleanup_ids = set(swept_page_ids) | debt_fts
            if cleanup_ids:
                record_cleanup_debt(repo_path, "fts", cleanup_ids)
            section_pages = getattr(result, "document_section_pages", None) or []
            if fts is None and (
                cleanup_ids or section_pages or getattr(result, "preserved_page_ids", None)
            ):
                fts = FullTextSearch(engine, repository_id=persisted_repo_id)
                await fts.ensure_index()
            if fts is not None and cleanup_ids:
                await fts.delete_many(sorted(cleanup_ids))
                clear_cleanup_debt(repo_path, "fts", cleanup_ids)
            if fts is not None and result.generated_pages:
                await fts.index_pages(result.generated_pages)
            if fts is not None and section_pages:
                await fts.index_many(section_fts_rows(section_pages))
            await _index_preserved_pages(
                sf, fts, persisted_repo_id, getattr(result, "preserved_page_ids", None)
            )

    async def _persist() -> str:
        nonlocal persisted_repo_id, decision_vector_ids
        fts = None
        if result.generated_pages:
            fts = FullTextSearch(engine)
            await fts.ensure_index()

        persisted_repo_id = await _persist_domain(sf, "repository", _repository, timings)
        if index_done:
            decision_vector_ids = await _persist_domain(sf, "analysis", _analysis, timings)
            # The records are gone from SQL now and their vectors go only in the
            # generation domain, so a failure or kill in between must leave them
            # as debt the next run deletes. Recorded after the commit, not before:
            # a rolled-back attempt's ids name records that still exist.
            record_cleanup_debt(repo_path, "vectors", decision_vector_ids)
        swept_page_ids = await _persist_domain(sf, "generation", _generation, timings)
        tombstoned = await _persist_domain(sf, "prune", _tombstones, timings)
        swept_page_ids = [*swept_page_ids, *tombstoned]
        if not repair_prune:
            # A held prune records the job only after publication, below.
            await _persist_domain(sf, "job", _job, timings)

        # Sections written this run join the vector store once their rows are durable.
        await embed_section_pages(
            getattr(result, "vector_store", None),
            getattr(result, "document_section_pages", None) or [],
        )
        # FTS shares SQLite's file: delete/index only after the writer sessions
        # have closed, otherwise its connection would contend with their locks.
        await _full_text(fts and fts.for_repository(persisted_repo_id), swept_page_ids)

        # No background drain, per #6129: an init that has returned must leave
        # wiki.db alone, since callers archive or cache the index at once and a
        # detached drain kept writing it for minutes. What the inline budget
        # leaves, the next update scans.
        if not index_done:
            from repowise.core.pipeline.commit_health import refresh_commit_health_after_update

            with timed(timings, "persist.commit_health"):
                await refresh_commit_health_after_update(
                    sf, persisted_repo_id, str(repo_path), background=False
                )

        # Stamp the ledger only after all required SQL and full-text work lands.
        if index_done:
            from repowise.core.pipeline.resume import ResumeLedger, ResumePhase

            ledger = ResumeLedger(sf, persisted_repo_id)
            await ledger.mark_completed(ResumePhase.ANALYSIS)
            if result.generated_pages:
                await ledger.mark_completed(ResumePhase.GENERATION)

        with timed(timings, "persist.planner_stats"):
            await refresh_planner_stats(engine)
        return persisted_repo_id

    try:
        persisted_repo_id = await _persist()
    finally:
        await engine.dispose()
    # The preserved-page backfill and ledger stamp are persistence too; close
    # the progress phase only after they and engine cleanup have finished.
    if progress is not None:
        progress.on_phase_done("persist")
    await publish_index_persistence(persisted_repo_id, repo_path)
    if repair_prune:
        # Unlike an ordinary init, don't advertise a successful resync until
        # the authoritative rewrite and its fallible publication have finished.
        engine, sf, _ = await open_repo_db(repo_path, repo_name=result.repo_name, init=False)
        try:
            await _persist_domain(sf, "job", _job, timings)
        finally:
            await engine.dispose()


async def _record_completed_init_job(session: Any, repo_id: str, pages: list | None) -> None:
    """Record a completed GenerationJob so the web UI can show "last synced"."""
    from repowise.core.persistence.crud import upsert_generation_job

    now = datetime.now(UTC)
    pages = pages or []
    page_count = len(pages)
    # A page that fell back to its stub has a row, so it counts towards the
    # total, but the model never wrote it. Counting it as completed is what
    # would let a run that lost half its pages report a clean sweep to the
    # web UI, which reads this row rather than the job checkpoint.
    stub_fallbacks = count_stub_fallbacks(pages)
    job = await upsert_generation_job(
        session,
        repository_id=repo_id,
        status="completed",
        total_pages=page_count,
        config={"mode": "full_resync", "source": "cli_init"},
    )
    job.completed_pages = page_count - stub_fallbacks
    job.failed_pages = stub_fallbacks
    job.started_at = now
    job.finished_at = now


# ---------------------------------------------------------------------------
# run-mode / git-tier resume helpers
# ---------------------------------------------------------------------------


def git_tier_for_run_mode(run_mode: str) -> str:
    """Map a CLI run-mode to the git index tier it persisted.

    Fast mode indexes the ESSENTIAL tier (no per-file blame / co-change);
    standard mode indexes FULL. Recorded in state.json so ``--resume`` and
    ``repowise update`` know which tier already exists on disk.
    """
    return "essential" if run_mode == "fast" else "full"


#: The ``index_scope`` sections that describe documentation.
_DOCS_SCOPE_KEYS = ("content_provenance", "file_pages", "provider", "search")


def keep_prior_documentation(
    state: dict[str, Any], prior_state: dict[str, Any], run_mode: str, *, kept: bool = False
) -> None:
    """Restore the documentation stamps a run that wrote no pages would clear from *state*.

    Fast mode writes and removes no pages, so over an index that has them the
    pages stay and so must what state says about them. The git tier stays
    this run's: fast re-indexed git at the essential tier. *kept* is a run,
    fast or not, that left model-written pages alone.
    """
    from repowise.core.docs_mode import resolve_docs_mode

    prior_mode = resolve_docs_mode(prior_state)
    if not (kept or run_mode == "fast") or prior_mode == "none":
        return
    state.update(docs_mode_state_fields(prior_mode))
    state["total_pages"] = prior_state.get("total_pages", 0)
    for key in ("provider", "model"):
        if prior_state.get(key):
            state[key] = prior_state[key]
    if kept:
        # The pages still describe the older commit, so an update starts there.
        state["last_docs_commit"] = prior_state.get("last_docs_commit") or prior_state.get(
            "last_sync_commit"
        )
    _restore_docs_scope(state["index_scope"], prior_state, prior_mode)


def _restore_docs_scope(
    scope: dict[str, Any], prior_state: dict[str, Any], prior_mode: str
) -> None:
    """Put the prior run's documentation sections back into this run's *scope*."""
    from repowise.core.index_scope import resolve_index_scope

    prior_scope = resolve_index_scope(prior_state)
    for key in _DOCS_SCOPE_KEYS:
        scope[key] = prior_scope[key]
    if scope["content_provenance"] in ("none", "unknown"):
        # A state older than index_scope records only the docs mode.
        scope["content_provenance"] = "model" if prior_mode == "llm" else "template"
    scope["analysis"]["skipped"] = [s for s in scope["analysis"]["skipped"] if s != "generation"]


def effective_run_mode_for_resume(repo_path: Path, run_mode: str, resume: bool) -> str:
    """On ``--resume``, continue the git tier the prior run used.

    A fast (ESSENTIAL-tier) run resumed *without* re-passing ``--mode fast``
    would otherwise default to STANDARD and silently redo the expensive FULL
    git indexing the first run deliberately skipped (issue #341). We restore
    the persisted ``run_mode`` unless the user explicitly asked for fast on
    the resume invocation (in which case fast already wins).
    """
    if not resume or run_mode == "fast":
        return run_mode
    prev = load_state(repo_path).get("run_mode")
    return prev if prev in ("fast", "standard") else run_mode


# ---------------------------------------------------------------------------
# state.json + config.yaml writers
# ---------------------------------------------------------------------------


def apply_git_history_coverage_state(state: dict[str, Any], result: Any) -> None:
    """Replace achieved Git coverage, clearing stale data when unavailable.

    A run that walked git also wrote every row under the current history
    rules, so it stamps their version and the next update does not walk again.
    """
    summary = getattr(result, "git_summary", None)
    if summary is None:
        return
    state[GIT_HISTORY_VERSION_KEY] = GIT_HISTORY_VERSION
    coverage = getattr(summary, "history_coverage", None)
    if coverage is None:
        state.pop("git_history_coverage", None)
    else:
        state["git_history_coverage"] = coverage.to_dict()


def _has_persisted_health_rows(repo_path: Path) -> bool:
    """Whether ``repo_path``'s database has persisted ``HealthFileMetric`` rows."""

    async def _check() -> bool:
        from sqlalchemy import select as sa_select

        from repowise.cli.helpers import get_db_url_for_repo as _get_url
        from repowise.core.persistence import create_engine, create_session_factory, get_session
        from repowise.core.persistence.models import HealthFileMetric, Repository

        engine = create_engine(_get_url(repo_path))
        try:
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                repo_id = (
                    await session.execute(
                        sa_select(Repository.id).where(Repository.local_path == str(repo_path))
                    )
                ).scalar_one_or_none()
                if repo_id is None:
                    return False
                row = (
                    await session.execute(
                        sa_select(HealthFileMetric.id)
                        .where(HealthFileMetric.repository_id == repo_id)
                        .limit(1)
                    )
                ).first()
                return row is not None
        finally:
            await engine.dispose()

    try:
        return bool(run_async(_check()))
    except Exception:
        return False


def analysis_unavailable(
    result: Any,
    prior_state: dict[str, Any] | None = None,
    *,
    repo_path: Path | None = None,
) -> list[str]:
    """Return unavailable analysis names for ``index_scope.analysis.unavailable``.

    On a resumed run that reused the persisted analysis phase,
    ``result.health_report`` stays ``None`` intentionally because the stored
    rows are authoritative. Derive health availability from the prior scope or
    persisted health rows instead of treating ``None`` as a failure.
    """
    if getattr(result, "health_report", None) is not None:
        return []
    if getattr(result, "analysis_reused", False):
        prior_scope = (prior_state or {}).get("index_scope")
        if isinstance(prior_scope, dict):
            prior_analysis = prior_scope.get("analysis")
            if isinstance(prior_analysis, dict):
                prior_unavailable = prior_analysis.get("unavailable")
                if isinstance(prior_unavailable, list):
                    return ["health"] if "health" in prior_unavailable else []
        if repo_path is not None and _has_persisted_health_rows(repo_path):
            return []
    return ["health"]


def _stamp_full_init_scope(
    state: dict[str, Any],
    result: Any,
    provider: Any,
    *,
    resolved_commit_limit: int,
    max_file_pages: int | None,
    embedder_name_resolved: str,
    repo_path: Path,
) -> None:
    """Attach the canonical scope receipt for a successful model-backed init."""
    from repowise.core.generation.selection import count_documentable_files

    unavailable = analysis_unavailable(result, state, repo_path=repo_path)
    if getattr(result, "generation_scope", None):
        pages = result.generation_scope
    elif hasattr(result, "parsed_files"):
        pages = file_page_scope(
            configured_cap=max_file_pages,
            eligible=count_documentable_files(result.parsed_files),
            generated_pages=result.generated_pages,
        )
    else:
        pages = {"effective_cap": None, "eligible": None, "generated": None, "omitted": None}
    from repowise.cli.providers import semantic_search_command, semantic_search_status

    semantic = semantic_search_status(
        embedder_name_resolved,
        getattr(result, "embed_failed_pages", 0),
        getattr(result, "vector_store", None),
    )
    stamp_index_scope(
        state,
        {"commit_limit": resolved_commit_limit, "max_file_pages": max_file_pages},
        run_mode="standard",
        content_provenance="model",
        git_tier="full",
        git_commit_cap=resolved_commit_limit,
        dropped_files=dropped_files_scope(getattr(result, "traversal_stats", None)),
        file_pages={"configured_cap": max_file_pages, **pages},
        analysis={"unavailable": unavailable, "skipped": []},
        provider={
            "name": provider.provider_name,
            "model": provider.model_name,
            "embedder": embedder_name_resolved,
            "reused": False,
            "model_cost_possible": True,
        },
        search={
            "full_text": "available",
            "semantic": semantic,
            "next_command": (
                semantic_search_command(repo_path, embedder_name_resolved)
                if semantic == "unavailable"
                else None
            ),
        },
        upgrade={"status": "not_applicable", "retryable": False, "completed_stages": []},
    )


def save_full_state_and_config(
    *,
    indexed_commit: str | None,
    repo_path: Path,
    result: Any,
    provider: Any,
    phase_timings: dict[str, float],
    phase_cpu_seconds: dict[str, float] | None = None,
    degraded: list[str] | None = None,
    embedder_name_resolved: str,
    exclude_patterns: list[str],
    commit_limit: int | None,
    resolved_commit_limit: int,
    resolved_reasoning: str,
    max_file_pages: int | None = None,
    include_submodules: bool = False,
    save_key: bool = True,
) -> None:
    """Persist state.json + config for a completed full-mode (docs) init run."""

    async def _count_db_pages() -> int:
        from sqlalchemy import func as sa_func
        from sqlalchemy import select as sa_select

        from repowise.cli.helpers import get_db_url_for_repo as _get_url
        from repowise.core.persistence import create_engine, create_session_factory, get_session
        from repowise.core.persistence.models import Page, Repository

        _engine = create_engine(_get_url(repo_path))
        _sf = create_session_factory(_engine)
        async with get_session(_sf) as _sess:
            repo_result = await _sess.execute(
                sa_select(Repository.id).where(Repository.local_path == str(repo_path))
            )
            _repo_id = repo_result.scalar_one_or_none()
            if _repo_id is None:
                await _engine.dispose()
                return len(result.generated_pages or [])

            count_result = await _sess.execute(
                sa_select(sa_func.count()).select_from(Page).where(Page.repository_id == _repo_id)
            )
            count = count_result.scalar_one()
        await _engine.dispose()
        return count

    state = load_state(repo_path)
    clear_prune_refusal(state, repo_path)
    clear_index_ahead(state)
    state["last_sync_commit"] = indexed_commit
    state["total_pages"] = run_async(_count_db_pages())
    state["provider"] = provider.provider_name
    state["model"] = provider.model_name
    state.update(docs_mode_state_fields("llm"))
    # Full-mode docs runs always index the FULL git tier.
    state["run_mode"] = "standard"
    state["git_tier"] = "full"
    apply_git_history_coverage_state(state, result)
    # The docs model ran every decision lane, so none is left for a later run.
    record_decision_lanes(state, repo_path, ran_with_model=True)
    # Same ledger write the index-only path makes, so a model-backed init also
    # reads "ran" from the first status page (#6031).
    mining_state.record_extraction_report(
        state, getattr(result, "decision_report", None), indexed_commit
    )
    _stamp_full_init_scope(
        state,
        result,
        provider,
        resolved_commit_limit=resolved_commit_limit,
        max_file_pages=max_file_pages,
        embedder_name_resolved=embedder_name_resolved,
        repo_path=repo_path,
    )
    # Same pattern as git_tier: `repowise update` reads this back so its
    # graph rebuild keeps the init run's submodule boundary semantics.
    state["include_submodules"] = include_submodules
    total_tokens = sum(p.total_tokens for p in (result.generated_pages or []))
    state["total_tokens"] = total_tokens
    stamp_timings(state, phase_timings, phase_cpu_seconds)
    # What this run degraded on. A scripted run exits 0 either way, so without
    # this an agent records a clean index for a run that skipped, say, execution
    # flow tracing entirely.
    #
    # Cleared first, because ``state`` is the *previous* run's dict read back
    # from disk. Only setting it would let one bad run mark a repo degraded
    # forever: the re-run that fixed the problem writes no key, the stale list
    # is re-serialised verbatim, and every later ``update`` carries it on. The
    # key describes this run or it is absent.
    state.pop("degraded", None)
    if degraded:
        state["degraded"] = list(degraded)
    kg = getattr(result, "knowledge_graph_result", None)
    if kg is not None:
        state["knowledge_graph"] = build_kg_state(kg)
    # A full init/index genuinely brings the store to the current store format
    # (its pages are the concept tree), so stamp the terminal version rather
    # than clamping at the reindex gate a routine persist would stop below.
    #
    # The same run offered every registered onboarding slot its signals, so
    # record which ones. A slot absent from a fresh index was refused by its
    # gate, not missed, and the missing-slot notice must not report it.
    # Read back rather than passed in: init writes ``enable_onboarding: false``
    # to config.yaml before it reaches here, and only when it is false, so the
    # file is the run's own answer by the time this runs.
    stamp_offered_slots(state, enabled=bool(load_config(repo_path).get("enable_onboarding", True)))
    save_state(repo_path, state, full_index=True)

    if kg is not None:
        save_knowledge_graph_json(repo_path, kg)

    from repowise.cli.providers.embedders import resolve_embedding_model

    save_config(
        repo_path,
        provider.provider_name,
        provider.model_name,
        embedder_name_resolved,
        embedding_model=resolve_embedding_model(embedder_name_resolved, repo_path=repo_path),
        exclude_patterns=exclude_patterns if exclude_patterns else None,
        commit_limit=resolved_commit_limit if commit_limit is not None else None,
        reasoning=resolved_reasoning,
        save_key=save_key,
    )

    # Re-save state with the fingerprint now that config.yaml is written.
    stamp_fresh_index(state, repo_path, result)
    save_state(repo_path, state, full_index=True)


def save_kept_documentation_state(
    repo_path: Path, state: dict[str, Any], prior_state: dict[str, Any]
) -> None:
    """Save a finished init's *state* when it left the model-written pages alone.

    The index is new and the pages are not, so what they still owe stays owed, as
    after an index-only update: the files an unfinished update names, a generation
    setting, a renderer change and a wiki rebuild.
    """
    from repowise.cli.commands.update_cmd.config_changes import retain_stale_buckets
    from repowise.core.pipeline.index_ahead import carry_index_ahead
    from repowise.core.upgrade import STORE_FORMAT_VERSION_KEY, WIKI_REBUILT_VERSION_KEY

    carry_index_ahead(state, prior_state)
    before = prior_state.get("config_dependency_fingerprints")
    if isinstance(before, dict):
        state["config_dependency_fingerprints"] = retain_stale_buckets(
            before, state["config_dependency_fingerprints"], ("generation",)
        )
    # The store version too: a full index would mark a wiki rebuild it owes as done.
    for key in ("renderer_fingerprint", STORE_FORMAT_VERSION_KEY, WIKI_REBUILT_VERSION_KEY):
        if key in prior_state:
            state[key] = prior_state[key]
        else:
            state.pop(key, None)
    save_state(repo_path, state, read_every_file=True)


def stamp_fresh_index(state: dict[str, Any], repo_path: Path, result: Any) -> None:
    """Stamp what a just-finished init built, so the first update finds nothing to redo.

    Every init path calls this after its config.yaml writes, since the config
    fingerprint reads them.
    """
    from repowise.core.providers.llm.inherited_pin import PIN_REVIEWED_KEY

    state["config_fingerprint"] = config_fingerprint(repo_path)
    state["config_dependency_fingerprints"] = config_dependency_fingerprints(repo_path)
    # Every row was just written, also those an earlier update failed to store.
    state.pop("pending_repair", None)
    # This init records only a provider the repo chose, so there is no
    # inherited one for a later review to find.
    state[PIN_REVIEWED_KEY] = True
    # This index's health rows were written by the current analyzer, so start
    # tracking it here — otherwise a fresh install carries no stamp and the
    # first analyzer change after it cannot tell it needs a re-score. A pass that
    # failed wrote none: 0 makes the first update score every file. A file it could
    # not read does not count, or one that never reads costs every update a full pass.
    scored = getattr(result, "health_report", None) is not None
    state["health_analyzer_version"] = HEALTH_ANALYZER_VERSION if scored else 0
    # Same reasoning for the security scanner (#3072): this run just scanned
    # every file, so start tracking its version here too.
    state["security_scanner_version"] = SECURITY_SCANNER_VERSION
    # The pages were just rendered by this release's structural renderer.
    # Unstamped, the first update would read the index as pre-stamp and
    # re-render the whole wiki it had only just written.
    from repowise.cli.commands.update_cmd.command import _current_renderer_fingerprint

    state["renderer_fingerprint"] = _current_renderer_fingerprint(repo_path)
    state.pop("wiki_refresh", None)  # every page was just written
    store_index_reads(state, repo_path, result)
    # This run just scored every file, so the periodic re-score cadence starts
    # now. Without the stamp the gate reads "never re-scored" and the very next
    # update re-scores the whole repo that init had only just finished scoring.
    #
    # Only when there really is a report. The health phase swallows its own
    # failures and returns None, and nothing is persisted for a None report, so
    # stamping there would suppress the first update's re-score - the only thing
    # that would have repopulated the missing rows. Same rule the two
    # update-side writers follow: they stamp only on a re-score that returned
    # True. None (no git) is left unstamped too: the gate cannot fire without a
    # head_ts either, so there is nothing to suppress.
    _head_ts = head_commit_ts(repo_path) if getattr(result, "health_report", None) else None
    if _head_ts is not None:
        state["last_full_rescore_at"] = _head_ts
