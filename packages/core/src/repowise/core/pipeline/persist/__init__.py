"""Shared persistence logic for pipeline results.

Extracted from ``cli/commands/init_cmd.py`` so both the CLI and the server
can persist a ``PipelineResult`` without duplicating the upsert recipe.
"""

# The steps live in the submodules; every name they define, private ones
# included, is re-exported here so imports and patches on this module keep working.
# A submodule calls a step that callers patch here through the package
# (``_persist.<name>``), never by bare name, or the patch stops reaching it.
# ruff: noqa: F401

from __future__ import annotations

import dataclasses
from typing import Any

import structlog

from ..held_files import held_by_result
from ..held_routes import routes_to_store
from ..index_persistence import IndexWrite, apply_index_persistence
from .analysis import (
    persist_analysis,
)
from .decisions import (
    apply_decision_lifecycle,
    repair_decision_store,
    store_decisions,
)
from .generation import (
    persist_generation,
    persist_kg,
)
from .git import (
    _rebuild_changes,
    git_rows_keyed_by_root,
    persist_git,
    persist_git_refresh,
    replace_git_history,
)
from .graph import (
    _betweenness_commits,
    _changed_file_edges,
    _changed_file_symbols,
    _community_meta,
    _derive_entry_point_scores,
    _edge_row,
    _prune_vanished_symbol_nodes,
    _stamp_betweenness_commit,
    apply_stored_complexity,
    graph_outdated,
    has_graph_edges,
    persist_graph_nodes,
    persist_incremental_edges,
    persist_incremental_symbols,
    persist_symbol_analysis,
    prune_absent_graph_rows,
    prune_absent_symbol_rows,
    prune_absent_synthetic_nodes,
    prune_graph_rows_without_snapshot,
    restore_stored_complexity,
    stamp_edges_parser_fingerprint,
    stored_graph_fingerprint,
    stored_graph_outdated,
    stored_symbol_complexity,
)
from .health import (
    _analyzed_commit,
    _analyzed_repo_path,
    leave_out_false_positives,
    persist_skipped_generated_placeholders,
    refresh_governance_findings,
    save_full_health_report,
    save_scores_and_findings,
    snapshot_health_from_store,
)
from .ingestion import (
    persist_build_units,
    persist_external_call_sites,
    persist_ingestion,
    persist_open_calls,
)
from .prune import (
    _PRUNE_CHUNK,
    _PRUNE_FLOOR_MIN_ROWS,
    _PRUNE_MAX_FRACTION,
    HeldPrune,
    _FileLiveness,
    _git_tracked_paths,
    _prune_stale_file_rows,
    _resolve_plans_of_deleted_files,
    path_liveness,
    prune_deleted_file_rows,
)
from .security import (
    _replace_security_findings,
    persist_incremental_security_findings,
    persist_security_findings,
    rescan_repo_security,
)
from .sweeps import (
    _SWEPT_GENERATED_PAGE_TYPES,
    _sweep_stale_generated_pages,
    _symbol_names_by_file,
    clear_template_model_names,
    sweep_absent_symbol_spotlights,
    sweep_deselected_file_keyed_pages,
    sweep_deselected_flow_pages,
    sweep_deselected_pages,
    sweep_retired_pages,
    sweep_store_hygiene,
    sweep_superseded_generated_pages,
    sweep_unyielded_module_pages,
)
from .tombstones import (
    _SPOTLIGHT_PATHS_PER_QUERY,
    _STALE_ID_CHUNK,
    TOMBSTONE_RETENTION,
    _log,
    mark_page_ids_stale,
    mark_pages_pending,
    mark_stale_pages,
    mark_tombstone_pages,
    outside_link_candidates,
    reconcile_full_index_scope,
    sweep_expired_tombstones,
    tombstone_absent_file_pages,
    tombstone_candidates,
    tombstone_file_pages_outside_scope,
    tombstone_pages_outside_generation,
)

logger = structlog.get_logger(__name__)


async def _refresh_commit_health(result: Any, session: Any, repo_id: str) -> None:
    """Seed the per-commit health rows for the commits this run wrote."""
    repo_path = getattr(result, "repo_path", "")
    summary = getattr(result, "git_summary", None)
    if not repo_path or summary is None:
        return
    from ..commit_health import recent_shas, refresh_commit_health

    await refresh_commit_health(
        session,
        repo_id,
        repo_path,
        recent_shas(getattr(summary, "commit_rows", None)),
    )


async def persist_routes(result: Any, session: Any, repo_id: str) -> None:
    """Store the repo's HTTP routes (``http_routes``): the ones the run holds
    (:mod:`..held_routes`), else read from its working tree.

    After symbols and analysis: handlers bind to the stored symbols, and the
    ``code_origin`` rule reads the stored origins. A result with no
    ``repo_path`` has no tree to read and keeps the stored rows. Best-effort:
    the write is a savepoint, so a failure leaves the rest of the index whole.
    """
    repo_path = getattr(result, "repo_path", "")
    if not repo_path:
        return
    from repowise.core.workspace.repo_routes import refresh_route_table

    try:
        await refresh_route_table(
            session,
            repo_id,
            repo_path,
            held=held_by_result(result),
            read=routes_to_store(getattr(result, "graph_builder", None)),
        )
    except Exception as exc:  # a derived table never fails an index
        logger.warning("route_table_not_written", error=repr(exc))


async def persist_entries(
    session: Any, repo_id: str, graph_builder: Any, parsed_files: Any
) -> None:
    """Store where the code is started from (:mod:`repowise.core.entries`).

    After the routes: the list joins the stored ones, not those held, which the
    store may have refused. When they could not be read, the last list stays.
    Best-effort, like the route table.
    """
    from repowise.core.entries.collect import entries_of_build
    from repowise.core.entries.source import file_paths
    from repowise.core.entries.store import save_entries
    from repowise.core.persistence.crud.http_routes import (
        list_http_routes,
        stored_routes_fingerprint,
    )

    try:
        if graph_builder is None:
            return
        parsed = parsed_files or getattr(graph_builder, "_parsed_files", None)
        if not parsed and file_paths(graph_builder.graph()):
            return  # a graph with no parse in hand does not know every program
        if await stored_routes_fingerprint(session, repo_id) is None:
            return
        routes = await list_http_routes(session, repo_id)
        held = getattr(graph_builder, "held_routes", None)
        if held is not None and set(held.routes) == set(routes):
            routes = held.routes  # the list is already collected over these
        listed = entries_of_build(graph_builder, parsed_files or (), routes)
        async with session.begin_nested():
            await save_entries(session, repo_id, listed)
    except Exception as exc:  # a derived list never fails an index
        logger.warning("entry_list_not_written", error=repr(exc))


async def persist_statement_sites(result: Any, session: Any, repo_id: str) -> None:
    """Store the repo's statement sites (``statement_sites``) from its working tree.

    After symbols and analysis, like :func:`persist_routes`: each site binds
    to the stored function holding it, and the ``code_origin`` rule reads the
    stored origins. Best-effort: the write is a savepoint.
    """
    repo_path = getattr(result, "repo_path", "")
    if not repo_path:
        return
    from repowise.core.workspace.statement_sites import refresh_statement_sites

    try:
        await refresh_statement_sites(session, repo_id, repo_path, held=held_by_result(result))
    except Exception as exc:  # a derived table never fails an index
        logger.warning("statement_sites_not_written", error=repr(exc))


async def _store_fetched_issue_links(result: Any, session: Any, repo_id: str) -> None:
    """Store the issue links the host fetched for this run (``run_pipeline(issue_links=...)``)."""
    from repowise.core.persistence.crud.issue_links import store_issue_links

    for fetched in getattr(result, "issue_links", ()) or ():
        await store_issue_links(
            session,
            repo_id,
            fetched.links,
            source=fetched.source,
            covered_shas=fetched.covered,
        )


async def _record_unindexed_submodules(result: Any, session: Any, repo_id: str) -> None:
    """Write the submodules this walk skipped onto the repository row, so every
    full index (CLI, server job, ``index_repo_full``) records or clears them."""
    stats = getattr(result, "traversal_stats", None)
    if stats is None:
        return  # a resumed run that did not walk: keep what the last walk wrote
    from repowise.core.persistence.crud import record_unindexed_submodules
    from repowise.core.persistence.models import Repository

    repo = await session.get(Repository, repo_id)
    if repo is not None:
        record_unindexed_submodules(repo, stats.unindexed_submodules)


async def persist_document_sections(
    result: Any, session: Any, repo_id: str, repo_path: Any = None
) -> list[str]:
    """Write the heading sections of the run's documents and Markdown files.

    Sets ``result.document_section_pages`` to the rows written, for the caller
    to index once its session closes, and returns the section ids that went
    away, which leave FTS and the vector store with the other swept ids.
    The run linked its pages to each other before the sections existed, so the
    related pages are read again over all of them.
    """
    from repowise.core.generation.related_pages import file_import_edges
    from repowise.core.ingestion.document_sections import sync_document_sections_sql
    from repowise.core.persistence.crud import backfill_related_pages

    root = repo_path or getattr(result, "repo_path", "")
    if not root:
        result.document_section_pages = []
        return []
    pages, obsolete = await sync_document_sections_sql(
        session,
        repo_id,
        root,
        getattr(result, "parsed_files", None),
        getattr(result, "source_map", None),
    )
    result.document_section_pages = pages
    await backfill_related_pages(
        session,
        repo_id,
        import_edges=file_import_edges(result.graph_builder),
        pagerank=result.graph_builder.pagerank(),
    )
    return obsolete


async def persist_pipeline_result(
    result: Any,
    session: Any,
    repo_id: str,
    *,
    replace_full_git_history: bool = False,
    scan_commit_health: bool = True,
    progress: Any | None = None,
) -> list[str]:
    """Persist all outputs from a :class:`PipelineResult` into the database.

    Thin composition of the four phase-scoped persisters
    (:func:`persist_ingestion`, :func:`persist_git`, :func:`persist_analysis`,
    :func:`persist_generation`) in dependency order. The same functions are
    reused by the incremental-persistence path so a resumed run can persist
    one phase at a time.

    Parameters
    ----------
    result:
        A ``PipelineResult`` from ``run_pipeline()``.
    session:
        An active SQLAlchemy ``AsyncSession`` (caller manages commit/rollback).
    repo_id:
        The repository ID to associate all records with.
    scan_commit_health:
        Scan recent commits' health at the full budget inside this transaction.
        A caller whose store outlives the run passes ``False`` and calls
        ``commit_health.refresh_commit_health_after_update(..., background=True)``
        after commit, so the scan neither holds the write lock nor the caller.
    progress:
        Told of the files the security scan failed on.

    Returns
    -------
    The page ids of stale generated pages swept by this run, plus the
    ``decision:<id>`` vector ids of decision records it deleted. Callers should
    remove them from the vector store and, after the session closes, the FTS index.

    Note
    ----
    FTS indexing is intentionally excluded here — callers must do it after
    this session closes to avoid SQLite write-lock conflicts.

    This function mutates ``sym.file_path`` on parsed-file symbols that
    lack one.  Callers should treat *result* as consumed after this call.
    """
    # Prune rows for files absent from this full result before the phase
    # persisters re-upsert. graph/analysis tables key off parsed_files;
    # git_metadata keys off the git indexer's set (a file can be git-tracked
    # but unparsed). Runs only here, never in the reusable phase persisters.
    # ``file_infos`` is the successful traversal set and survives individual
    # read/parse failures. Using parsed_files here would misclassify a locked
    # or temporarily unparsable file as excluded and erase its prior rows.
    current_graph_file_paths = {file_info.path for file_info in result.file_infos}
    generated_files = set(
        getattr(getattr(result, "traversal_stats", None), "generated_files", ()) or ()
    )
    current_health_file_paths = current_graph_file_paths | generated_files
    current_git_file_paths = {
        (gm if isinstance(gm, dict) else dataclasses.asdict(gm)).get("file_path", "")
        for gm in result.git_metadata_list
    }
    current_git_file_paths.discard("")
    # Asked before the prune below drops the rows that tell.
    root_keyed = result.git_summary is not None and await git_rows_keyed_by_root(session, repo_id)
    swept_page_ids = await reconcile_full_index_scope(
        session,
        repo_id,
        current_graph_file_paths,
        current_git_file_paths,
        current_health_paths=current_health_file_paths,
    )

    symbol_count = await persist_ingestion(result, session, repo_id, progress=progress)
    await _record_unindexed_submodules(result, session, repo_id)
    # Before the git rows: their fix flags and the change categories read them.
    await _store_fetched_issue_links(result, session, repo_id)
    if replace_full_git_history:
        from repowise.core.persistence.crud import purge_proposed_decisions_by_source

        await purge_proposed_decisions_by_source(session, repo_id, "git_archaeology")
    if replace_full_git_history or root_keyed:
        await replace_git_history(
            session,
            repo_id,
            {
                (gm if isinstance(gm, dict) else dataclasses.asdict(gm))["file_path"]: (
                    gm if isinstance(gm, dict) else dataclasses.asdict(gm)
                )
                for gm in result.git_metadata_list
            },
            result.git_summary,
            keep_commit_health=not replace_full_git_history,
        )
    else:
        await persist_git(result, session, repo_id)
    await persist_analysis(result, session, repo_id)
    await persist_routes(result, session, repo_id)
    await persist_entries(session, repo_id, result.graph_builder, result.parsed_files)
    await persist_statement_sites(result, session, repo_id)
    await persist_generation(result, session, repo_id)

    # What each recent commit did to health. Needs the working tree, so it
    # runs here rather than on the read path, and it is bounded: older commits
    # keep no row until a later update reaches them.
    if scan_commit_health:
        await _refresh_commit_health(result, session, repo_id)

    # Sweep structurally-keyed generated pages (module/layer/flow) that this
    # run did not reproduce — their ids drift between runs, so without the
    # sweep every re-index strands the previous set as duplicates. Full runs
    # only, same rule as _prune_stale_file_rows.
    swept_page_ids += await _sweep_stale_generated_pages(
        session,
        repo_id,
        result.generated_pages,
        getattr(result, "authoritative_page_types", None),
        getattr(result, "preserved_page_ids", None),
    )
    # Retired types, deselected file-keyed pages, expired tombstones. Independent
    # of what this run produced, so they run on every path rather than only here.
    swept_page_ids += await sweep_store_hygiene(
        session, repo_id, getattr(result, "parsed_files", None)
    )
    swept_page_ids += await persist_document_sections(result, session, repo_id)

    # Placement depends on the whole page set, so it is computed here rather
    # than during generation, after the sweep has retired anything stale.
    from ..page_tree_sync import rebuild_page_tree

    await rebuild_page_tree(session, repo_id)

    logger.info(
        "pipeline_result_persisted",
        repo_id=repo_id,
        pages=len(result.generated_pages) if result.generated_pages else 0,
        graph_nodes=result.graph_builder.graph().number_of_nodes(),
        symbols=symbol_count,
        git_files=len(result.git_metadata_list),
        routes_not_held=getattr(result.graph_builder, "routes_not_held", None),
    )
    await apply_index_persistence(
        session,
        repo_id,
        IndexWrite(
            "full", result.parsed_files, traversed_paths=frozenset(current_graph_file_paths)
        ),
    )
    # The purges and folds above deleted decision records; their vectors go
    # with the swept pages'. A full-text delete of these ids matches nothing.
    from repowise.core.persistence.crud import take_deleted_decision_vector_ids

    swept_page_ids += sorted(await take_deleted_decision_vector_ids(session))
    return swept_page_ids
