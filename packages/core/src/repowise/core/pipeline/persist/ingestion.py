"""Ingestion-phase persistence: files, symbols, graph, edges and build units."""

from __future__ import annotations

from typing import Any

import structlog

from repowise.core.persistence.database import refresh_planner_stats_mid_write

# Patchable steps are looked up on the package at call time, so a patch on
# ``repowise.core.pipeline.persist`` reaches this module too.
from repowise.core.pipeline import persist as _persist

from .graph import (
    _edge_row,
    prune_absent_graph_rows,
    prune_absent_symbol_rows,
    stamp_edges_parser_fingerprint,
)

logger = structlog.get_logger("repowise.core.pipeline.persist")


async def persist_build_units(session: Any, repo_id: str, graph_builder: Any) -> None:
    """Replace the stored build units with the ones *graph_builder*'s build collected.

    Skipped when it collected none (a rehydrated builder, a failed collection),
    so the stored units stay those of the last build that read them.
    """
    index = getattr(graph_builder, "build_units", None)
    if index is None:
        return
    from repowise.core.persistence.crud import replace_build_units

    await replace_build_units(session, repo_id, index)


async def persist_external_call_sites(session: Any, repo_id: str, graph_builder: Any) -> None:
    """Store the package calls *graph_builder*'s last build resolved (``external_call_sites``).

    A full build replaces the repository's rows; a scoped patch replaces its
    scope's files and drops files that left the index. Skipped when no build
    ran in this process (a rehydrated builder), so the stored rows stay. The
    write is one savepoint: on failure the old rows come back, the stamp is
    cleared so the next update rebuilds the graph in full and refills them, and
    the error is the caller's.
    """
    sites = getattr(graph_builder, "external_call_sites", None)
    if sites is None:
        return
    from repowise.core.persistence.crud import (
        replace_external_call_sites,
        stamp_external_call_sites,
    )

    try:
        async with session.begin_nested():
            await replace_external_call_sites(
                session,
                repo_id,
                sites,
                scope=graph_builder.external_call_scope,
                live_paths=graph_builder._parsed_files.keys(),
                complete=getattr(graph_builder, "external_calls_complete", True),
            )
    except Exception:
        try:
            async with session.begin_nested():
                await stamp_external_call_sites(session, repo_id, None)
        except Exception as exc:  # keep the write's error, the root cause
            logger.warning("external_call_sites_stamp_not_cleared", error=repr(exc))
        raise


async def persist_open_calls(session: Any, repo_id: str, graph_builder: Any) -> None:
    """Store the calls *graph_builder*'s graph could not decide (``open_calls``).

    Skipped when no build ran in this process: a graph read back from SQL carries no
    records, which is not the same as calls nobody read. A failed write drops the stored
    records, so they never answer for a newer graph: the calls read as not read until the
    next update that has work to do.
    """
    if getattr(graph_builder, "external_call_sites", None) is None:
        return
    from repowise.core.persistence.crud import clear_open_calls, replace_open_calls

    try:
        async with session.begin_nested():
            await replace_open_calls(session, repo_id, graph_builder.graph())
    except Exception:
        try:
            async with session.begin_nested():
                await clear_open_calls(session, repo_id)
        except Exception as exc:  # keep the write's error, the root cause
            logger.warning("open_calls_not_cleared", error=repr(exc))
        raise


async def persist_ingestion(
    result: Any,
    session: Any,
    repo_id: str,
    *,
    timings: Any | None = None,
    progress: Any | None = None,
) -> int:
    """Persist ingestion-phase outputs: graph nodes/edges, build units,
    external systems, symbols, and the per-file security scan.

    Every write here is an idempotent UPSERT keyed by ``(repo_id, …)``, so
    this is safe to call incrementally (per phase) and to re-run on resume.
    Graph nodes and edges are then pruned to the fresh graph, which is always
    the complete graph here (the incremental update path does not call this).

    ``timings`` is an optional :class:`PhaseTimings` table; when given, the
    security scan is timed into it as ``persist.security_scan`` so a caller that
    times the whole write can see how much of it was the scan. ``progress`` is
    told of the files that scan failed on.

    Returns the number of symbols written (for the summary log). Mutates
    ``sym.file_path`` on symbols that lack one — callers should treat the
    parsed-file symbols as consumed after this call.
    """
    from repowise.core.persistence import (
        batch_upsert_graph_edges,
        batch_upsert_symbols,
        bulk_upsert_external_systems,
        link_graph_nodes_to_external_systems,
    )
    from repowise.core.pipeline.phase_timing import timed
    from repowise.core.pipeline.progress import emit_warning

    # ---- Graph nodes ---------------------------------------------------------
    # Prefer the full candidate-score map (all scored entry points), falling
    # back to deriving from the builder when no report rode along on the
    # result. Passing ``None`` lets persist_graph_nodes derive them itself.
    report = result.execution_flow_report
    ep_scores: dict[str, float] | None
    if report is not None and getattr(report, "entry_point_scores", None):
        ep_scores = dict(report.entry_point_scores)
    elif report is not None and getattr(report, "flows", None):
        ep_scores = {
            f.entry_point_id: f.entry_point_score
            for f in report.flows
            if hasattr(f, "entry_point_id") and hasattr(f, "entry_point_score")
        }
    else:
        ep_scores = None
    await _persist.persist_graph_nodes(session, repo_id, result.graph_builder, ep_scores)

    # ---- Graph edges ---------------------------------------------------------
    graph = result.graph_builder.graph()
    edges = [_edge_row(u, v, data) for u, v, data in graph.edges(data=True)]
    if edges:
        await batch_upsert_graph_edges(session, repo_id, edges)
    # The upserts above never delete, so drop this repo's rows the fresh graph no
    # longer has (a removed import, a re-resolved ``external:`` target, a renamed
    # symbol). Same session, so it lands in the same transaction as the upsert.
    await prune_absent_graph_rows(session, repo_id, set(graph.nodes), edges)
    # The health rows written later in this transaction walk these edges.
    await refresh_planner_stats_mid_write(session, "graph_edges")
    # The store now holds exactly this build's graph, whatever it held before, so
    # it is parser-current and can be stamped.
    from repowise.core.ingestion.graph_fingerprint import graph_fingerprint

    await stamp_edges_parser_fingerprint(session, repo_id, graph_fingerprint())

    await persist_build_units(session, repo_id, result.graph_builder)
    try:
        await _persist.persist_external_call_sites(session, repo_id, result.graph_builder)
    except Exception as exc:  # a derived table never fails an index
        logger.warning("external_call_sites_not_written", error=repr(exc))
    try:
        await _persist.persist_open_calls(session, repo_id, result.graph_builder)
    except Exception as exc:
        logger.warning("open_calls_not_written", error=repr(exc))

    # ---- External systems (C4 L1) -------------------------------------------
    # Persist before symbols so the FK linkage step below sees the IDs.
    external_systems = getattr(result, "external_systems", None) or []
    if external_systems:
        id_map = await bulk_upsert_external_systems(session, repo_id, external_systems)
        from repowise.core.persistence.crud import build_external_system_link_map

        name_to_id = build_external_system_link_map(external_systems, id_map)
        await link_graph_nodes_to_external_systems(session, repo_id, name_to_id)

    # ---- Symbols -------------------------------------------------------------
    # NOTE: This mutates sym.file_path on the caller's PipelineResult objects.
    # The guard prevents double-set on retries, but callers should treat the
    # result as consumed after this call.
    all_symbols = []
    parsed_paths: set[str] = set()
    for pf in result.parsed_files:
        path = pf.file_info.path
        if path and not getattr(pf, "grammar_missing", False):
            parsed_paths.add(path)
        for sym in pf.symbols:
            if not getattr(sym, "file_path", None):
                sym.file_path = path
            all_symbols.append(sym)
    if all_symbols:
        await batch_upsert_symbols(session, repo_id, all_symbols)
    if parsed_paths:
        from repowise.core.ingestion.symbol_identity import id_holders
        from repowise.core.persistence.crud.external_systems import _symbol_id

        fresh_symbol_ids = {_symbol_id(sym) for sym in id_holders(all_symbols)}
        await prune_absent_symbol_rows(session, repo_id, fresh_symbol_ids, parsed_paths)

    # ---- Security scan -------------------------------------------------------
    # Best-effort — never breaks the rest of the phase.
    try:
        with timed(timings, "persist.security_scan"):
            not_checked = await _persist.persist_security_findings(result, session, repo_id)
        if not_checked:
            emit_warning(progress, not_checked)
    except Exception as _sec_err:
        logger.warning("security_scan_skipped", error=str(_sec_err))

    return len(all_symbols)
