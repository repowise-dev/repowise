"""The incremental index writer: every DB step of an update, in order.

Each step is a small function of the run's :class:`IncrementalPersist`, listed
once in :data:`INCREMENTAL_STEPS` (inside the session) and
:data:`CLEANUP_STEPS` (after it closes), and run by
:func:`~repowise.core.pipeline.step_runner.run_steps`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from repowise.core.pipeline.held_files import held_by_build
from repowise.core.pipeline.index_persistence import (
    IndexWrite,
    apply_index_persistence,
    index_persistence,
    publish_index_persistence,
)
from repowise.core.pipeline.phase_timing import PhaseTimings, timed
from repowise.core.pipeline.step_runner import PersistRun, Step, run_steps

from ._common import LogFn, _noop_log
from .commits import persist_incremental_commits
from .external_systems import refresh_external_systems
from .health import compose_refactoring_queue, persist_partial_health
from .loaders import gone_files, gone_git_paths
from .prune import (
    PRUNE_FAILURE_STEP,
    REQUIRED_PRUNE_RETRY_STEPS,
    SYNTHETIC_PRUNE_STEP,
    PruneHoldError,
    prune_deleted_files,
)
from .routes import refresh_routes, refresh_sites

if TYPE_CHECKING:
    from .rescore import LeftOutPass

ABSENT_ROWS_STEP = "Absent graph rows"

#: The steps that write or delete ``graph_nodes`` and ``graph_edges`` rows.
GRAPH_ROW_STEPS = frozenset({
    "Config scope reconciliation",
    "Graph nodes persist",
    "Graph edges persist",
    PRUNE_FAILURE_STEP,
    SYNTHETIC_PRUNE_STEP,
    ABSENT_ROWS_STEP,
})


@dataclass(kw_only=True)
class IncrementalPersist(PersistRun):
    """Inputs of one incremental write, plus the state its steps pass along."""

    repo_path: Any
    graph_builder: Any
    git_meta_map: dict
    dead_code_report: Any = None
    # The pass was asked for and raised (``dead_code_report`` is then None).
    dead_code_failed: bool = False
    partial_health_report: Any = None
    # The same for health.
    health_failed: bool = False
    # Set when it was left out for the re-score of every file that follows.
    left_out: LeftOutPass | None = None
    changed_paths: list[str] = field(default_factory=list)
    doc_drift_report: Any | None = None
    current_graph_file_paths: set[str] | None = None
    file_diffs: list[Any] | None = None
    knowledge_graph_result: Any | None = None
    parsed_files: list[Any] | None = None
    source_map: dict[str, Any] | None = None
    git_decay_map: dict | None = None
    full_git_summary: Any | None = None
    history_window_changed: bool = False
    reconcile_full_scope: bool = False
    full_generation_page_ids: set[str] | None = None
    vector_store: Any | None = None
    deferred_page_scope: str | None = None
    deferred_page_paths: list[str] | None = None

    traversed_paths: frozenset[str] | None = None
    pruned_paths: set[str] = field(default_factory=set)

    session: Any = None
    repo_id: str = ""
    engine: Any = None
    # Filled by the tombstone steps; read after the session closes, so they
    # have to survive a step that was skipped.
    tombstoned_page_ids: list[str] = field(default_factory=list)
    # Same contract, for rows of a page that has been retired outright.
    swept_page_ids: list[str] = field(default_factory=list)
    deselected_page_ids: list[str] = field(default_factory=list)
    #: The commits this run added; ``None`` when it replaced the whole history.
    captured_shas: list[str] | None = field(default_factory=list)
    fts_cleanup_ids: set[str] = field(default_factory=set)
    vector_cleanup_ids: set[str] = field(default_factory=set)
    new_doc_pages: list[Any] = field(default_factory=list)
    health_written: bool = False
    #: The refactoring queue describes the plans from before this run:
    #: :data:`REFACTORING_QUEUE_STEP` composes it once, after the last step it reads.
    queue_owed: bool = False
    symbols_written: bool = False
    # Set when the cleanup steps opened the store for deletes alone.
    vector_store_delete_only: bool = False
    # Refusals from the deleted-file prune: the prune ran and stopped rather
    # than failing. The caller uses them to hold the sync pointer (#5410).
    prune_refusals: list[str] = field(default_factory=list)
    retry_prune: bool = False
    # A step that writes graph rows failed: the store may not hold this run's graph.
    graph_rows_skipped: bool = False

    def skip(self, step: str, exc: Exception, *, range_scoped: bool = False) -> None:
        self.graph_rows_skipped |= step in GRAPH_ROW_STEPS
        super().skip(step, exc, range_scoped=range_scoped)
        self.check_prune_retry_step(step, exc)

    def check_prune_retry_step(self, step: str, exc: Exception) -> None:
        if self.retry_prune and step in REQUIRED_PRUNE_RETRY_STEPS:
            raise PruneHoldError([*(self.failed_steps or ()), step]) from exc


# --- Steps inside the session -------------------------------------------------


async def reconcile_scope(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import (
        reconcile_full_index_scope,
    )

    current_graph_paths = set(
        getattr(
            ctx.graph_builder,
            "traversed_file_paths",
            {pf.file_info.path for pf in ctx.parsed_files or []},
        )
    )
    current_git_paths = set(ctx.git_meta_map)
    with timed(ctx.timings, "persist.scope_reconcile"):
        ctx.tombstoned_page_ids = await reconcile_full_index_scope(
            ctx.session,
            ctx.repo_id,
            current_graph_paths,
            current_git_paths,
        )
    ctx.traversed_paths = frozenset(current_graph_paths)


async def reconcile_generation_scope(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import (
        tombstone_pages_outside_generation,
    )

    ctx.tombstoned_page_ids += await tombstone_pages_outside_generation(
        ctx.session, ctx.repo_id, ctx.full_generation_page_ids
    )


async def restore_complexity(ctx: IncrementalPersist) -> None:
    # Before the symbol write stores them and the sweep ranks spotlights. The
    # diffed files are the ones partial health measured; changed_paths can be
    # wider (a traversal change persists every file).
    from repowise.core.pipeline.persist import restore_stored_complexity

    # Neither: nothing was measured, as in a run over uncommitted files.
    measured = ctx.left_out.measured if ctx.left_out else []
    if ctx.partial_health_report:
        measured = [fd.path for fd in ctx.file_diffs or []]
    await restore_stored_complexity(
        ctx.session, ctx.repo_id, ctx.parsed_files, measured, repo_path=ctx.repo_path
    )


async def sweep_retired(ctx: IncrementalPersist) -> None:
    # Delete rows of pages retired since this index was built. This path never
    # regenerates a repo-wide page, so nothing else here would ever visit one
    # to notice it should be gone, and for a user whose updates all come from
    # the post-commit hook this is the only place a retirement can land.
    from repowise.core.pipeline.persist import (
        sweep_absent_symbol_spotlights,
        sweep_deselected_flow_pages,
        sweep_deselected_pages,
        sweep_store_hygiene,
    )

    with timed(ctx.timings, "persist.sweeps"):
        # File-keyed pages among these may carry embeddings, hence both lists.
        hygiene = await sweep_store_hygiene(ctx.session, ctx.repo_id, ctx.parsed_files)
        ctx.swept_page_ids = list(hygiene)
        # Same reasoning as the retirement sweep above, for the spotlights of
        # symbols the rebuilt graph no longer has.
        ctx.swept_page_ids += await sweep_absent_symbol_spotlights(
            ctx.session, ctx.repo_id, ctx.graph_builder
        )
        # Unlike the pages above, these may carry embeddings.
        deselected = await sweep_deselected_pages(
            ctx.session,
            ctx.repo_id,
            ctx.parsed_files,
            ctx.graph_builder,
            _generation_config(ctx.repo_path),
            ctx.git_meta_map,
        )
        # A flow page the selection dropped: no update renders it again.
        deselected += await sweep_deselected_flow_pages(
            ctx.session, ctx.repo_id, ctx.graph_builder, ctx.parsed_files
        )
        ctx.swept_page_ids += deselected
        ctx.deselected_page_ids = hygiene + deselected


def _generation_config(repo_path: Any) -> Any:
    from repowise.core.generation import GenerationConfig
    from repowise.core.repo_config import load_repo_config

    return GenerationConfig.from_repo_config(load_repo_config(Path(repo_path)))


async def mark_tombstones(ctx: IncrementalPersist) -> None:
    # Tombstone pages for deleted/renamed files FIRST — a fresh page for a
    # file that no longer exists misleads every retrieval consumer until the
    # next full regeneration.
    from repowise.core.pipeline.persist import (
        mark_tombstone_pages,
        outside_link_candidates,
        tombstone_candidates,
    )
    from repowise.core.pipeline.persist.tombstones import mark_deferred_pages

    with timed(ctx.timings, "persist.tombstones"):
        gone = tombstone_candidates(ctx.file_diffs)
        dropped = await outside_link_candidates(
            ctx.session, ctx.repo_id, _outside_links(ctx) - {path for path, _ in gone}
        )
        ctx.tombstoned_page_ids += await mark_tombstone_pages(
            ctx.session, ctx.repo_id, gone + dropped
        )
        if dropped:
            # No diff names these files, so nothing else tells the pages that cover them.
            await mark_deferred_pages(
                ctx.session,
                ctx.repo_id,
                scope="changed",
                repo_path=Path(ctx.repo_path),
                paths=[path for path, _ in dropped],
                parsed_files=ctx.parsed_files,
                graph_builder=ctx.graph_builder,
            )


async def rebuild_tree(ctx: IncrementalPersist) -> None:
    # Placement depends on the whole page set, which on an incremental run
    # lives in the store rather than in the pages just generated.
    from repowise.core.pipeline.page_tree_sync import rebuild_page_tree

    with timed(ctx.timings, "persist.page_tree"):
        await rebuild_page_tree(ctx.session, ctx.repo_id)


async def defer_pages(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist.tombstones import mark_deferred_pages

    with timed(ctx.timings, "persist.stale_pages"):
        await mark_deferred_pages(
            ctx.session,
            ctx.repo_id,
            scope=ctx.deferred_page_scope,
            repo_path=Path(ctx.repo_path),
            paths=ctx.deferred_page_paths or (),
            parsed_files=ctx.parsed_files,
            graph_builder=ctx.graph_builder,
        )


async def persist_git(ctx: IncrementalPersist) -> None:
    with timed(ctx.timings, "persist.git"):
        from repowise.core.pipeline.persist import persist_git_refresh

        await persist_git_refresh(
            ctx.session,
            ctx.repo_id,
            ctx.git_meta_map,
            ctx.git_decay_map,
            ctx.full_git_summary,
            keep_commit_health=not ctx.history_window_changed,
            gone_paths=gone_git_paths(ctx.repo_path, ctx.file_diffs),
        )


async def capture_commits(ctx: IncrementalPersist) -> None:
    with timed(ctx.timings, "persist.commits"):
        if ctx.full_git_summary is not None:
            ctx.captured_shas = None
            return
        ctx.captured_shas = await persist_incremental_commits(
            ctx.session, ctx.repo_id, ctx.repo_path, timings=ctx.timings
        )


async def persist_dead_code(ctx: IncrementalPersist) -> None:
    from repowise.core.persistence.crud import replace_dead_code_findings

    # The report is repo-wide, and dead code is a cross-file property, so a
    # change-scoped write would drop every verdict the change flipped outside
    # the change set. The scope is the set of files whose confidence was
    # scored on real git metadata; the rest keep what they had.
    with timed(ctx.timings, "persist.dead_code"):
        await replace_dead_code_findings(
            ctx.session,
            ctx.repo_id,
            ctx.dead_code_report.findings,
            scope=ctx.dead_code_report.authoritative_paths,
        )


async def record_dead_code_failed(ctx: IncrementalPersist) -> None:
    from repowise.core.persistence.crud.repository import stamp_analysis_failed

    await stamp_analysis_failed(ctx.session, ctx.repo_id, "dead_code")


async def persist_doc_drift(ctx: IncrementalPersist) -> None:
    from repowise.core.persistence.crud import (
        replace_doc_drift_guarded,
    )

    with timed(ctx.timings, "persist.doc_drift"):
        await replace_doc_drift_guarded(ctx.session, ctx.repo_id, ctx.doc_drift_report)


async def persist_nodes(ctx: IncrementalPersist) -> None:
    # Re-persist graph_nodes so symbol-level PageRank / betweenness /
    # community ids stay in sync with the current graph build. Without this,
    # ``repowise update`` leaves stale per-symbol metrics from the original
    # init and the UI shows "Not indexed in graph" for every symbol on
    # existing repos. Before health, whose plan annotations read each
    # symbol's ``public_api`` from here; a failed write leaves them reading
    # the last run's flags.
    from repowise.core.pipeline.persist import persist_graph_nodes

    with timed(ctx.timings, "persist.graph_nodes"):
        # This carries the fresh global metrics. The upsert gate compares the
        # snapshot with stored rows and only writes nodes whose values changed.
        await persist_graph_nodes(ctx.session, ctx.repo_id, ctx.graph_builder, timings=ctx.timings)

    # A config-only or deletion-only update may have no partial health report.
    # In that case the health writer will not run to align stored classifications.
    if ctx.partial_health_report is None:
        from repowise.core.persistence.crud import refresh_health_classifications

        with timed(ctx.timings, "persist.health.classifications"):
            await refresh_health_classifications(
                ctx.session,
                ctx.repo_id,
                repo_root=ctx.repo_path,
            )


async def persist_health(ctx: IncrementalPersist) -> None:
    with timed(ctx.timings, "persist.health"):
        owed = await persist_partial_health(
            ctx.session,
            ctx.repo_id,
            ctx.partial_health_report,
            ctx.repo_path,
            timings=ctx.timings,
            compose_queue=False,
        )
    ctx.queue_owed |= bool(owed)
    ctx.health_written = True


async def owe_health(ctx: IncrementalPersist) -> None:
    parts = sorted(getattr(ctx.partial_health_report, "incomplete", None) or ())
    reason = f"could not finish {len(parts)} part(s), {parts[0]} first" if parts else "it failed"
    ctx.skip("Health analysis", RuntimeError(reason), range_scoped=True)


async def check_run_evidence(ctx: IncrementalPersist) -> None:
    # The health step does this against the evidence it refreshes. Without it the
    # stored evidence decides: code seen running must not read as safe to delete.
    from repowise.core.persistence.crud import refresh_ran_findings

    await refresh_ran_findings(ctx.session, ctx.repo_id)


async def persist_symbols(ctx: IncrementalPersist) -> None:
    # Refresh wiki_symbols for the changed files. Historically the incremental
    # path re-parsed but never persisted symbols, so their start/end bounds
    # fossilized at the last full index and the get_answer hydrator served
    # drifted signatures. Scoped to the changed set for cost.
    from repowise.core.pipeline.persist import persist_incremental_symbols

    with timed(ctx.timings, "persist.symbols"):
        await persist_incremental_symbols(
            ctx.session, ctx.repo_id, ctx.parsed_files, ctx.changed_paths
        )
    ctx.symbols_written = True


async def persist_security(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import persist_incremental_security_findings

    with timed(ctx.timings, "persist.security"):
        not_checked = await persist_incremental_security_findings(
            ctx.session, ctx.repo_id, ctx.parsed_files, ctx.source_map, ctx.changed_paths
        )
    if not_checked:
        ctx.log(f"[yellow]{not_checked}[/yellow]")


async def persist_edges(ctx: IncrementalPersist) -> None:
    # Bring graph_edges in line with the rebuilt graph. The full-init path was
    # historically the only writer of edges, so adjacency froze at the last
    # full index: new imports/calls stayed invisible and dropped ones lingered
    # as false paths. Phase E flow-path traversal reads adjacency straight
    # from this table, so it decayed on every update.
    from repowise.core.pipeline.persist import persist_incremental_edges

    with timed(ctx.timings, "persist.edges"):
        await persist_incremental_edges(
            ctx.session,
            ctx.repo_id,
            ctx.graph_builder,
            ctx.parsed_files,
            ctx.changed_paths,
            symbols_written=ctx.symbols_written,
        )


async def persist_units(ctx: IncrementalPersist) -> None:
    # Replaced whole, so a deleted file or a removed member leaves no row and
    # the prune has nothing to add.
    from repowise.core.pipeline.persist import persist_build_units

    with timed(ctx.timings, "persist.build_units"):
        await persist_build_units(ctx.session, ctx.repo_id, ctx.graph_builder)


async def persist_external_calls(ctx: IncrementalPersist) -> None:
    # Follows the graph build: every file on a full build, the patch scope on
    # a scoped one. A failed write clears the stamp, and the next update then
    # rebuilds the graph in full, so the step heals itself.
    from repowise.core.pipeline.persist import persist_external_call_sites

    with timed(ctx.timings, "persist.external_calls"):
        await persist_external_call_sites(ctx.session, ctx.repo_id, ctx.graph_builder)


async def persist_undecided_calls(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import persist_open_calls

    with timed(ctx.timings, "persist.open_calls"):
        await persist_open_calls(ctx.session, ctx.repo_id, ctx.graph_builder)


async def backfill_related(ctx: IncrementalPersist) -> None:
    # Refresh related-pages metadata across the whole wiki. LLM-free, so even
    # index-only updates heal pages generated before the feature shipped (or
    # drifted by new imports) in one run.
    from repowise.core.generation.related_pages import file_import_edges
    from repowise.core.persistence.crud import backfill_related_pages

    with timed(ctx.timings, "persist.related_pages"):
        changed_rel = await backfill_related_pages(
            ctx.session,
            ctx.repo_id,
            import_edges=file_import_edges(ctx.graph_builder),
            pagerank=ctx.graph_builder.pagerank(),
        )
    if changed_rel:
        ctx.log(f"Related pages refreshed on {changed_rel} pages")


async def persist_knowledge_graph(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import persist_kg

    with timed(ctx.timings, "persist.kg"):
        await persist_kg(ctx.knowledge_graph_result, ctx.session, ctx.repo_id)


async def refresh_externals(ctx: IncrementalPersist) -> None:
    # Refresh external systems (C4 L1) when a dependency manifest or a file it
    # takes versions from changed — otherwise the architecture panel serves the
    # init-time dep list forever.
    # Gated + no LLM (see refresh_external_systems).
    with timed(ctx.timings, "persist.external_systems"):
        await refresh_external_systems(
            ctx.session,
            ctx.repo_id,
            ctx.repo_path,
            ctx.file_diffs,
            full_scope=ctx.reconcile_full_scope,
            log=ctx.log,
        )


async def refresh_route_table(ctx: IncrementalPersist) -> None:
    # Handlers bind to the stored symbols and the code_origin rule reads the
    # stored origins, so this follows both. Gated inside on the diff.
    with timed(ctx.timings, "persist.routes"):
        await refresh_routes(
            ctx.session,
            ctx.repo_id,
            ctx.repo_path,
            ctx.file_diffs,
            log=ctx.log,
            held=held_by_build(ctx.graph_builder, ctx.source_map),
            graph_builder=ctx.graph_builder,
            graph=ctx.graph_code(),
        )


async def refresh_entry_list(ctx: IncrementalPersist) -> None:
    # Joins the routes just stored with the graph.
    from repowise.core.pipeline.persist import persist_entries

    with timed(ctx.timings, "persist.entries"):
        await persist_entries(ctx.session, ctx.repo_id, ctx.graph_builder, ctx.parsed_files)


async def refresh_statement_site_index(ctx: IncrementalPersist) -> None:
    # Like the route table: sites bind to the stored functions. Gated inside on the diff.
    with timed(ctx.timings, "persist.statement_sites"):
        await refresh_sites(
            ctx.session,
            ctx.repo_id,
            ctx.repo_path,
            ctx.file_diffs,
            log=ctx.log,
            held=held_by_build(ctx.graph_builder, ctx.source_map),
            graph_builder=ctx.graph_builder,
            graph=ctx.graph_code(),
        )


async def purge_retired_decisions(ctx: IncrementalPersist) -> None:
    # One-shot drain of proposals from the removed code_comment harvest
    # (#751). Runs on the index-only path too, because the post-commit hook's
    # updates never reach the full decision persist. Confirmed/dismissed rows
    # are kept.
    from repowise.core.persistence.crud import (
        purge_proposed_decisions_by_source,
    )
    from repowise.core.persistence.crud.decisions import purge_proposed_decisions_in_files

    await purge_proposed_decisions_by_source(ctx.session, ctx.repo_id, "code_comment")
    if outside := _outside_links(ctx):
        await purge_proposed_decisions_in_files(ctx.session, ctx.repo_id, outside)
    # Mined git archaeology records are kept here even on a history-window
    # change: this path never re-mines them, so purging would only lose them.
    # The docs update replaces them when it re-mines (see ``upsert_decisions``).


async def follow_adr_files(ctx: IncrementalPersist) -> None:
    # The full decision persist runs this in its lifecycle pass; the post-commit
    # hook's updates never reach that, and a deleted ADR must not stay in force.
    from repowise.core.analysis.decisions.adr_presence import apply_adr_presence

    await apply_adr_presence(ctx.session, ctx.repo_id, ctx.repo_path)


async def refresh_governance(ctx: IncrementalPersist) -> None:
    # Hotspots are ranked again on every update, and the steps above can retire
    # a decision. A docs update does this after its own decision steps.
    from repowise.core.pipeline.persist import refresh_governance_findings

    with timed(ctx.timings, "persist.governance"):
        await refresh_governance_findings(
            ctx.session, ctx.repo_id, recompose_queue=not ctx.queue_owed
        )


async def compose_queue(ctx: IncrementalPersist) -> None:
    with timed(ctx.timings, "persist.health.finalize_refactoring"):
        await compose_refactoring_queue(ctx.session, ctx.repo_id)


def _files_came_or_went(ctx: IncrementalPersist) -> bool:
    """Whether a file was added, deleted or renamed: only then can an ADR move."""
    return any(fd.status != "modified" for fd in ctx.file_diffs or [])


def _outside_links(ctx: IncrementalPersist) -> set[str]:
    """The links this run's walk left out for leading out of the repository."""
    stats = getattr(ctx.graph_builder, "traversal_stats", None)
    return set(getattr(stats, "outside_links", None) or ())


def _left_index(ctx: IncrementalPersist) -> set[str]:
    """Files no longer indexable though on disk: documents the change detector dropped.

    Only those: any other deleted path that still exists keeps its rows, as the
    disk-and-git liveness rule intends.
    """
    traversed = set(getattr(ctx.graph_builder, "traversed_file_paths", None) or ())
    return {
        fd.path
        for fd in ctx.file_diffs or []
        if fd.status == "deleted" and getattr(fd, "unindexable", False)
    } - traversed


async def prune_deleted(ctx: IncrementalPersist) -> None:
    # After every step that upserts rows by path on purpose: the git step
    # indexes the changed *paths*, deleted ones included, so the prune has to
    # have the final say on what the store claims.
    from repowise.core.persistence.crud.analysis.function_facts import settle_gone_rows

    from ..persist import HeldPrune, _FileLiveness

    held = HeldPrune()
    gone = gone_files(ctx.file_diffs, ctx.parsed_files)
    # A report that could not read a file may have missed where a function went.
    paired = ctx.health_written and not getattr(ctx.partial_health_report, "incomplete", None)
    # A deletion not committed yet may be half of a move: its commit pairs them again.
    waiting = _FileLiveness(ctx.repo_path).named_again(gone, owed=False) if paired else gone
    await prune_deleted_files(
        ctx.session,
        ctx.repo_id,
        ctx.repo_path,
        ctx.graph_builder,
        (
            ctx.current_graph_file_paths
            if ctx.current_graph_file_paths is not None
            else {pf.file_info.path for pf in ctx.parsed_files or []}
        ),
        health_report=ctx.partial_health_report,
        pruned=ctx.pruned_paths,
        left_index=_left_index(ctx),
        outside_links=_outside_links(ctx),
        held=held,
        unpaired=waiting,
        skip=ctx.skip,
        log=ctx.log,
        degraded=ctx.degraded,
        prune_refusals=ctx.prune_refusals,
        timings=ctx.timings,
        compose_queue=False,
    )
    ctx.queue_owed |= bool(ctx.pruned_paths)
    if paired:
        # Also those an earlier run left waiting: their graph nodes went then, so the
        # prune does not see them.
        await settle_gone_rows(ctx.session, ctx.repo_id, gone, waiting)
    if ctx.prune_refusals:
        raise PruneHoldError(ctx.failed_steps or (), held=held)


async def prune_absent_rows(ctx: IncrementalPersist) -> None:
    from repowise.core.ingestion import ChangeDetector
    from repowise.core.pipeline.persist import prune_graph_rows_without_snapshot

    with timed(ctx.timings, "persist.prune"):
        detector = ChangeDetector(Path(ctx.repo_path))
        uncommitted = await asyncio.to_thread(detector.uncommitted_paths)
        if uncommitted is None:  # git cannot say
            return
        await prune_graph_rows_without_snapshot(
            ctx.session, ctx.repo_id, ctx.graph_builder, ctx.parsed_files or [], uncommitted
        )


def _health_rows_moved(ctx: IncrementalPersist) -> bool:
    """Whether the stored scores changed as this run meant them to.

    A range that only deletes files has no report, and the prune still takes their
    scores out. A report that could not be written leaves the rows half settled.
    """
    return ctx.health_written or (ctx.partial_health_report is None and bool(ctx.pruned_paths))


async def snapshot_health(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.persist import snapshot_health_from_store

    with timed(ctx.timings, "persist.health.snapshot"):
        await snapshot_health_from_store(ctx.session, ctx.repo_id)


async def refresh_git_rollups(ctx: IncrementalPersist) -> None:
    # Repo-wide aggregates over rows this run rewrites, so they go after both
    # writers. Fix attribution maps each fix's old line ranges onto
    # wiki_symbols, which still held the last index's spans until the symbol step.
    from repowise.core.pipeline.fix_rollups import apply_fix_rollups

    with timed(ctx.timings, "persist.git_rollups"):
        await apply_fix_rollups(ctx.session, ctx.repo_id)


async def persist_plugin_records(ctx: IncrementalPersist) -> None:
    if not index_persistence.all():
        return
    await apply_index_persistence(
        ctx.session,
        ctx.repo_id,
        IndexWrite(
            "incremental",
            ctx.parsed_files,
            changed_paths=tuple(ctx.changed_paths),
            deleted_paths=tuple(sorted(ctx.pruned_paths)),
            traversed_paths=ctx.traversed_paths,
            degraded=tuple(ctx.degraded or []),
        ),
    )


def _has_git_input(ctx: IncrementalPersist) -> bool:
    return bool(ctx.git_meta_map or ctx.git_decay_map or ctx.full_git_summary is not None)


async def persist_document_sections(ctx: IncrementalPersist) -> None:
    from repowise.core.ingestion.document_sections import sync_document_sections_sql

    new_doc_pages, obsolete_ids = await sync_document_sections_sql(
        ctx.session,
        ctx.repo_id,
        ctx.repo_path,
        ctx.parsed_files,
        ctx.source_map,
        changed_paths=ctx.changed_paths or None,
    )
    ctx.fts_cleanup_ids.update(obsolete_ids)
    ctx.vector_cleanup_ids.update(obsolete_ids)
    ctx.new_doc_pages = new_doc_pages


#: Skipped when the build collected no units.
BUILD_UNITS_STEP = Step(
    "Build units persist",
    persist_units,
    when=lambda ctx: getattr(ctx.graph_builder, "build_units", None) is not None,
    # Written whole each time, but the plans of this range were made from the old ones.
    range_scoped=True,
)

#: The rows a raised pass left are the last
#: run's; the stamp keeps them from being served as this run's answer.
DEAD_CODE_FAILED_STEP = Step(
    "Dead-code failure record",
    record_dead_code_failed,
    when=lambda ctx: ctx.dead_code_failed,
    # A lost record would let the range move on with the last success shown.
    range_scoped=True,
)

#: A pass that raised, or was incomplete, leaves rows a fresh index has not:
#: the next update scores every file (``record_repair_marker``).
HEALTH_OWED_STEP = Step(
    "Health analysis record",
    owe_health,
    when=lambda ctx: ctx.health_failed or bool(getattr(ctx.partial_health_report, "incomplete", None)),
    guarded=False,
)

#: Skipped when no graph build ran here.
EXTERNAL_CALLS_STEP = Step(
    "External call sites persist",
    persist_external_calls,
    when=lambda ctx: getattr(ctx.graph_builder, "external_call_sites", None) is not None,
)

#: Compares every file's record, so a skipped write
#: heals itself on the next update.
OPEN_CALLS_STEP = Step("Open calls persist", persist_undecided_calls)

#: Before the page tree, which places the sections with every other page.
DOCUMENT_SECTIONS_STEP = Step("Document sections persist", persist_document_sections, guarded=False)

#: Last in either index write: plugins see its final rows, and a raise rolls it back.
#: A docs update writes its pages and decisions after it.
PLUGIN_RECORDS_STEP = Step("Plugin records", persist_plugin_records, guarded=False)

# Range-scoped steps are the ones a later run cannot heal on its own; the
# membership test is in persist_incremental_index's docstring.
#
#: Everything the index holds besides pages, decisions and the knowledge graph.
#: Shared with the docs-mode writer, which writes its pages after these.
INDEX_STEPS: tuple[Step, ...] = (
    Step(
        "Config scope reconciliation",
        reconcile_scope,
        when=lambda ctx: ctx.reconcile_full_scope,
    ),
    Step("Stored complexity restore", restore_complexity, when=lambda ctx: bool(ctx.parsed_files)),
    Step(
        "Tombstone marking",
        mark_tombstones,
        # The links also without a new commit: no diff names them.
        when=lambda ctx: bool(ctx.file_diffs or _outside_links(ctx)),
        range_scoped=True,
    ),
    Step("Git persist", persist_git, when=_has_git_input, range_scoped=True),
    Step("Commit capture", capture_commits, when=_has_git_input),
    Step(
        "Dead-code persist",
        persist_dead_code,
        when=lambda ctx: ctx.dead_code_report is not None,
        range_scoped=True,
    ),
    DEAD_CODE_FAILED_STEP,
    # Before health: the snapshot it takes records the stored drift count.
    # Not range_scoped: the pass re-derives every document each run, so a
    # skipped write heals itself on the next update.
    Step(
        "Doc-drift persist",
        persist_doc_drift,
        when=lambda ctx: ctx.doc_drift_report is not None,
    ),
    Step("Graph nodes persist", persist_nodes),
    # Before health, whose plans name tests, callers and benchmarks from these rows. The
    # symbols first: the edge step writes the stamp by which both see a new parser.
    Step("Symbol persist", persist_symbols, range_scoped=True),
    Step("Graph edges persist", persist_edges, range_scoped=True),
    BUILD_UNITS_STEP,
    Step(
        "Health persist",
        persist_health,
        when=lambda ctx: ctx.partial_health_report is not None,
        range_scoped=True,
    ),
    HEALTH_OWED_STEP,
    Step(
        "Dead-code run evidence",
        check_run_evidence,
        # With the pass left out the facts are still the last index's, and what they
        # withhold stays withheld: the health write that follows checks its own.
        when=lambda ctx: (
            ctx.dead_code_report is not None and not ctx.health_written and ctx.left_out is None
        ),
    ),
    Step("Security persist", persist_security, range_scoped=True),
    EXTERNAL_CALLS_STEP,
    OPEN_CALLS_STEP,
    Step(
        "External systems refresh",
        refresh_externals,
        when=lambda ctx: bool(ctx.file_diffs),
        range_scoped=True,
    ),
    # Reports its own failures, one sub-step at a time.
    Step("Deleted-file prune", prune_deleted, guarded=False),
    # After that prune, which stops the update when too many files are missing.
    Step(
        ABSENT_ROWS_STEP,
        prune_absent_rows,
        when=lambda ctx: getattr(ctx.graph_builder, "rebuilt_without_snapshot", False) is True
        and not ctx.graph_rows_skipped,
    ),
    # After the prune, or the trend would count files that are gone.
    Step("Health snapshot", snapshot_health, when=_health_rows_moved),
    # After the prune, so a handler never binds to a deleted file's symbol.
    Step("Route table refresh", refresh_route_table),
    Step("Entry list", refresh_entry_list),
    Step("Statement site refresh", refresh_statement_site_index),
    Step("Git rollups", refresh_git_rollups, when=_has_git_input),
)

#: Last of what the queue reads: plans, findings, decisions. Range-scoped as the health
#: step is: a failure leaves the old queue, and the next update owes this range again.
REFACTORING_QUEUE_STEP = Step(
    "Refactoring queue", compose_queue, when=lambda ctx: ctx.queue_owed, range_scoped=True
)

#: What an update that writes no page still owes the stored ones.
PAGE_UPKEEP_STEPS: tuple[Step, ...] = (
    Step(
        "Generation scope reconciliation",
        reconcile_generation_scope,
        when=lambda ctx: ctx.full_generation_page_ids is not None,
    ),
    Step("Retired page sweep", sweep_retired, when=lambda ctx: ctx.deferred_page_scope is None),
    DOCUMENT_SECTIONS_STEP,
    Step(
        "Knowledge-graph persist",
        persist_knowledge_graph,
        when=lambda ctx: ctx.knowledge_graph_result is not None,
    ),
    # After the sections, which are related pages too, and the layers, which place new files.
    Step("Related-pages backfill", backfill_related),
    Step("Page tree rebuild", rebuild_tree),
    Step("Decision purge", purge_retired_decisions),
    # Range-scoped: a failure leaves repair debt, so the range and its deletion are re-covered.
    Step("ADR file check", follow_adr_files, when=_files_came_or_went, range_scoped=True),
    Step("Governance findings", refresh_governance),
    REFACTORING_QUEUE_STEP,
    Step(
        "Deferred page staleness",
        defer_pages,
        when=lambda ctx: ctx.deferred_page_scope is not None,
        guarded=False,
    ),
)

INCREMENTAL_STEPS: tuple[Step, ...] = (*INDEX_STEPS, *PAGE_UPKEEP_STEPS, PLUGIN_RECORDS_STEP)


# --- Steps after the session closes -------------------------------------------
#
# On SQLite the full-text index shares the database file, so writing to it
# while the session holds a write lock raises "database is locked".
#
# A tombstone can never be an answer — hydration drops it — but retrieval
# fetches a fixed number of rows before that check runs, so every tombstone
# left in the index costs a real candidate its slot.
#
# A swept page's FTS row is worse than a tombstone: search hydrates title and
# snippet from the FTS copy itself, so an orphan answers in full while the
# page it names 404s.


async def delete_fts_rows(ctx: IncrementalPersist) -> None:
    from repowise.core.persistence.search import FullTextSearch
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt

    fts = FullTextSearch(ctx.engine, repository_id=ctx.repo_id)
    with timed(ctx.timings, "persist.fts"):
        await fts.ensure_index()
        await fts.delete_many(sorted(ctx.fts_cleanup_ids))
    clear_cleanup_debt(Path(ctx.repo_path), "fts", ctx.fts_cleanup_ids)


async def open_vector_store(ctx: IncrementalPersist) -> None:
    from repowise.core.persistence.vector_store import NumpyVectorStore
    from repowise.core.providers.embedding.base import MockEmbedder

    # Delete-only access never embeds or checks dimensions.
    ctx.vector_store = NumpyVectorStore(_vectors_dir(ctx), embedder=MockEmbedder())
    ctx.vector_store_delete_only = True


async def clear_vector_debt_without_store(ctx: IncrementalPersist) -> None:
    # No store means there are no vector rows left to clean.
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt

    clear_cleanup_debt(Path(ctx.repo_path), "vectors", ctx.vector_cleanup_ids)


async def delete_vector_rows(ctx: IncrementalPersist) -> None:
    from repowise.core.pipeline.cleanup_debt import clear_cleanup_debt

    with timed(ctx.timings, "persist.vectors"):
        await ctx.vector_store.delete_many(sorted(ctx.vector_cleanup_ids))
    clear_cleanup_debt(Path(ctx.repo_path), "vectors", ctx.vector_cleanup_ids)


def _vectors_dir(ctx: IncrementalPersist) -> Path:
    from repowise.core.persistence.vector_store.numpy_store import vectors_dir

    return vectors_dir(ctx.repo_path)


def _vector_store_present(ctx: IncrementalPersist) -> bool:
    """A store on disk. A LanceDB one from before 0.63 has nothing to delete."""
    return _vectors_dir(ctx).exists()


def _needs_vector_store(ctx: IncrementalPersist) -> bool:
    return bool(ctx.vector_cleanup_ids) and ctx.vector_store is None


async def index_doc_sections_fts(ctx: IncrementalPersist) -> None:
    from repowise.core.ingestion.document_sections import section_fts_rows
    from repowise.core.persistence.search import FullTextSearch

    fts = FullTextSearch(ctx.engine, repository_id=ctx.repo_id)
    with timed(ctx.timings, "persist.fts"):
        await fts.ensure_index()
        await fts.index_many(section_fts_rows(ctx.new_doc_pages))


def _embeds(ctx: IncrementalPersist) -> bool:
    # Never into the delete-only store: its mock embedder writes noise vectors.
    return ctx.vector_store is not None and not ctx.vector_store_delete_only


async def embed_doc_sections_vector(ctx: IncrementalPersist) -> None:
    from repowise.core.ingestion.document_sections import embed_section_pages
    from repowise.core.persistence.vector_store import DEBT_FILENAME, owe_pages
    from repowise.core.persistence.vector_store.numpy_store import holds_real_vectors

    if not _embeds(ctx):
        if holds_real_vectors(_vectors_dir(ctx)):
            owed = _vectors_dir(ctx).parent / DEBT_FILENAME
            owe_pages(owed, [page.id for page in ctx.new_doc_pages])
        return
    with timed(ctx.timings, "persist.vectors"):
        await embed_section_pages(ctx.vector_store, ctx.new_doc_pages)


def _record_debt(kind: str) -> Callable[[IncrementalPersist], None]:
    """Keep the ids a failed cleanup could not remove, for the next run to retry."""

    def record(ctx: IncrementalPersist) -> None:
        from repowise.core.pipeline.cleanup_debt import record_cleanup_debt

        ids = ctx.fts_cleanup_ids if kind == "fts" else ctx.vector_cleanup_ids
        record_cleanup_debt(Path(ctx.repo_path), kind, ids)

    return record


CLEANUP_STEPS: tuple[Step, ...] = (
    # Range-scoped for the tombstone half: mark_tombstone_pages re-marks and
    # re-returns pages that are already tombstones, so a widened re-run
    # regenerates these ids and retries the delete. The swept half is not
    # repairable this way, because the sweeps deleted those rows and a later
    # run finds nothing to sweep. Tagging still recovers strictly more than
    # not tagging.
    Step(
        "Tombstone full-text removal",
        delete_fts_rows,
        when=lambda ctx: bool(ctx.fts_cleanup_ids),
        range_scoped=True,
        on_error=_record_debt("fts"),
        reraise=lambda ctx: ctx.retry_prune,
    ),
    Step(
        "Document sections full-text index",
        index_doc_sections_fts,
        when=lambda ctx: bool(ctx.new_doc_pages),
    ),
    Step(
        "Tombstone vector-store open",
        open_vector_store,
        when=lambda ctx: _needs_vector_store(ctx) and _vector_store_present(ctx),
        range_scoped=True,
        on_error=_record_debt("vectors"),
        reraise=lambda ctx: ctx.retry_prune,
    ),
    Step(
        "Tombstone vector debt clear",
        clear_vector_debt_without_store,
        when=lambda ctx: _needs_vector_store(ctx) and not _vector_store_present(ctx),
        guarded=False,
    ),
    Step(
        "Tombstone vector removal",
        delete_vector_rows,
        when=lambda ctx: bool(ctx.vector_cleanup_ids) and ctx.vector_store is not None,
        on_error=_record_debt("vectors"),
        reraise=lambda ctx: ctx.retry_prune,
    ),
    Step(
        "Document sections vector embedding",
        embed_doc_sections_vector,
        # A run over every file that embeds nothing leaves them to the next one that does.
        when=lambda ctx: bool(ctx.new_doc_pages) and (_embeds(ctx) or ctx.reconcile_full_scope),
    ),
)


async def persist_incremental_index(
    repo_path: Any,
    graph_builder: Any,
    git_meta_map: dict,
    dead_code_report: Any,
    partial_health_report: Any,
    changed_paths: list[str],
    *,
    dead_code_failed: bool = False,
    health_failed: bool = False,
    left_out: LeftOutPass | None = None,
    doc_drift_report: Any | None = None,
    current_graph_file_paths: set[str] | None = None,
    file_diffs: list[Any] | None = None,
    knowledge_graph_result: Any | None = None,
    parsed_files: list[Any] | None = None,
    source_map: dict[str, Any] | None = None,
    git_decay_map: dict | None = None,
    full_git_summary: Any | None = None,
    history_window_changed: bool = False,
    reconcile_full_scope: bool = False,
    full_generation_page_ids: set[str] | None = None,
    vector_store: Any | None = None,
    deferred_page_scope: str | None = None,
    deferred_page_paths: list[str] | None = None,
    log: LogFn | None = None,
    degraded: list[str] | None = None,
    failed_steps: list[str] | None = None,
    retry_prune: bool = False,
    prune_refusals: list[str] | None = None,
    timings: PhaseTimings | None = None,
) -> None:
    """Persist an incremental index refresh (graph + symbols + git + dead-code + health).

    Upsert-only: unchanged files keep their existing rows, unlike
    ``persist_pipeline_result``'s delete-then-insert. State-file updates stay
    with the caller — this writes the DB only.

    ``degraded`` (when supplied) collects a one-line entry for every
    best-effort step that failed, so the caller can render an honest
    completion report instead of silently claiming success.

    ``failed_steps`` (when supplied) collects the names of the failed steps
    whose input was *this commit range* rather than the whole repo. Those are
    the only failures a later run cannot heal on its own: their data is scoped
    to a range the sync pointer is about to move past, so the caller records
    them as a repair marker and re-covers the range next update.

    The test for membership is "would widening the next run's diff base repair
    this, and would nothing else". Steps that re-derive the whole repo every
    run are deliberately absent (graph nodes, the sweeps, the page tree,
    related pages, the knowledge graph, the deleted-file prune, the git
    rollups): they heal
    themselves on the next update, and marking them would let a permanently
    broken one pin the repair window open. So is the commit capture, which
    looks range-scoped and is not: it bounds its walk by the newest
    ``committed_at`` already in the table, so a run it skipped is re-walked by
    the next one whatever the diff base says.

    ``timings`` records the whole write as ``persist`` and each step as a
    ``persist.*`` row. A step that did not run records nothing, so an absent
    row means skipped rather than free.
    """
    ctx = IncrementalPersist(
        repo_path=repo_path,
        graph_builder=graph_builder,
        git_meta_map=git_meta_map,
        dead_code_report=dead_code_report,
        dead_code_failed=dead_code_failed,
        health_failed=health_failed,
        left_out=left_out,
        partial_health_report=partial_health_report,
        changed_paths=changed_paths,
        doc_drift_report=doc_drift_report,
        current_graph_file_paths=current_graph_file_paths,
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
        log=log or _noop_log,
        degraded=[] if degraded is None else degraded,
        retry_prune=retry_prune,
        prune_refusals=[] if prune_refusals is None else prune_refusals,
        failed_steps=failed_steps,
        timings=timings,
    )
    from repowise.core.ingestion.resolution_containment import failure_summary

    if note := failure_summary(getattr(graph_builder, "resolve_failures", [])):
        ctx.degraded.append(note)
    await write_index(ctx)


async def save_graph_snapshot(ctx: IncrementalPersist) -> None:
    """Save the graph the store now holds, for the next update to diff and seed from.

    After the transaction commits and its engine is disposed. A failed save
    only costs the next update a full reconcile. Skipped when a snapshot would
    hide that the store holds another graph: a step that writes graph rows
    failed, or the graph was short and the files outside the change set kept
    their rows.
    """
    from repowise.core.pipeline.persist.graph import _graph_is_complete

    from .feature import incremental_graph_enabled
    from .graph_seed import discard_set_aside_seed, save_seed_edge_cache

    if (
        not incremental_graph_enabled()
        or ctx.graph_builder is None
        or ctx.graph_rows_skipped
        or not _graph_is_complete(ctx.graph_builder, ctx.parsed_files or [])
    ):
        discard_set_aside_seed(ctx.repo_path)
        return
    with timed(ctx.timings, "persist.graph_seed_cache"):
        await save_seed_edge_cache(
            ctx.repo_path,
            ctx.graph_builder,
            health_report=ctx.partial_health_report if ctx.health_written else None,
            # With the pass left out, the re-score that follows says what it judged by.
            health_kept=ctx.partial_health_report is None
            and not ctx.health_failed
            and ctx.left_out is None,
        )


def retry_update_head(ctx: IncrementalPersist) -> str | None:
    """Capture the held retry's target before publication can take time."""
    if not ctx.retry_prune:
        return None
    from repowise.core.workspace.update.state import get_head_commit

    # A folder with no commit (content-synced) has no head to stamp. Raising
    # here would leave its hold with no way to clear.
    return get_head_commit(Path(ctx.repo_path))


async def open_update_repository(ctx: IncrementalPersist, session: Any, name: str) -> Any:
    from repowise.core.persistence import upsert_repository
    from repowise.core.persistence.crud import adopt_moved_repository

    path = str(ctx.repo_path)
    if not ctx.retry_prune:
        return await upsert_repository(session, name=name, local_path=path, stamp_head=True)
    # Upsert would stamp live HEAD if it had to create a missing row. A held
    # retry has to continue using the existing repository, not create a new one.
    repo = await adopt_moved_repository(session, path)
    if repo is None:
        raise PruneHoldError(["Repository row missing"])
    return repo


async def stamp_retried_update(session: Any, repo_id: str, head: str) -> None:
    from datetime import UTC, datetime

    from repowise.core.persistence.models import Repository

    repo = await session.get(Repository, repo_id)
    if repo is None:
        raise PruneHoldError(["Repository row missing"])
    repo.head_commit = head
    repo.updated_at = datetime.now(UTC)


async def start_background_work(ctx: IncrementalPersist, sf: Any) -> None:
    """Score the new commits and write their summaries, once this update stored them.

    After the transaction, so the scan never holds the write lock, and on every
    update, not only those with git changes: a backlog an earlier budget left
    drains here, and an empty window costs one query.
    """
    from repowise.core.changes.summary import background_spend_line, start_after_update
    from repowise.core.pipeline.commit_health import refresh_commit_health_after_update

    with timed(ctx.timings, "persist.commit_health"):
        await refresh_commit_health_after_update(
            sf,
            ctx.repo_id,
            str(ctx.repo_path),
            background=True,
            captured=ctx.captured_shas,
        )
    # Written by a detached process once this run releases its locks; nothing
    # when no model is configured.
    calls = await start_after_update(sf, ctx.repo_id, ctx.repo_path)
    if calls:
        ctx.log(background_spend_line(ctx.repo_path, calls))


async def write_index(
    ctx: IncrementalPersist,
    steps: tuple[Step, ...] = INCREMENTAL_STEPS,
    *,
    background_work: bool = True,
) -> None:
    """Open the store, run *steps* in one transaction, then the cleanup tail.

    A docs update passes ``background_work=False`` and starts it after its
    pages, whose writes the scan would compete with.
    """
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        refresh_planner_stats,
    )
    from repowise.core.persistence.crud import (
        record_unindexed_submodules,
        take_deleted_decision_vector_ids,
    )
    from repowise.core.persistence.database import resolve_db_url

    retry_head = retry_update_head(ctx)

    timings = ctx.timings
    ctx.engine = create_engine(resolve_db_url(ctx.repo_path))
    if timings is not None:
        timings.start("persist")
    persisted = False
    try:
        with timed(timings, "persist.open"):
            await init_db(ctx.engine)
            sf = create_session_factory(ctx.engine)

        async with get_session(sf) as session:
            with timed(timings, "persist.open"):
                repo = await open_update_repository(ctx, session, ctx.repo_path.name)
                traversal_stats = getattr(ctx.graph_builder, "traversal_stats", None)
                if traversal_stats is not None:
                    record_unindexed_submodules(repo, traversal_stats.unindexed_submodules)
            prior_synced_at = repo.updated_at if ctx.retry_prune else None
            ctx.session, ctx.repo_id = session, repo.id
            await run_steps(ctx, steps)
            deleted_decisions = await take_deleted_decision_vector_ids(session)
            if prior_synced_at is not None:
                repo.updated_at = prior_synced_at  # Git totals write their own timestamp.
            # The transaction commits as the block exits.
            if timings is not None:
                timings.start("persist.commit")
        if timings is not None:
            timings.stop("persist.commit")

        if background_work:
            await start_background_work(ctx, sf)

        from repowise.core.pipeline.cleanup_debt import load_cleanup_debt

        cleanup_debt = load_cleanup_debt(Path(ctx.repo_path))
        # Added to the replaced document sections the section step already named.
        ctx.fts_cleanup_ids |= (
            set(ctx.tombstoned_page_ids) | set(ctx.swept_page_ids) | cleanup_debt["fts"]
        )
        # Decision records the scope purge deleted leave the store with them.
        ctx.vector_cleanup_ids |= (
            set(ctx.tombstoned_page_ids)
            | set(ctx.deselected_page_ids)
            | cleanup_debt["vectors"]
            | deleted_decisions
        )
        await run_steps(ctx, CLEANUP_STEPS)
        with timed(timings, "persist.planner_stats"):
            await refresh_planner_stats(ctx.engine)
        persisted = True

        # Ceiling: retired non-file pages' *vector* embeddings survive this path.
        # There is no store here to delete them from, and building one would
        # pull a store load onto the post-commit hook, which ``deterministic.py``
        # avoids on purpose; with the default mock embedder this path never
        # wrote a page embedding in the first place. The vector store hydrates
        # a hit from its own metadata, so a residual embedding can still surface
        # in semantic search until the next docs-mode update (which does delete
        # it) or a reindex.
    finally:
        await ctx.engine.dispose()
        if timings is not None:
            timings.stop("persist")

    if persisted:
        await save_graph_snapshot(ctx)
    else:
        from .graph_seed import discard_set_aside_seed

        discard_set_aside_seed(ctx.repo_path)

    await publish_index_persistence(ctx.repo_id, Path(ctx.repo_path))
    if retry_head is not None:
        # Reuse the session factory after disposal; no connection is held across publication.
        try:
            async with get_session(sf) as session:
                await stamp_retried_update(session, ctx.repo_id, retry_head)
        finally:
            await ctx.engine.dispose()
