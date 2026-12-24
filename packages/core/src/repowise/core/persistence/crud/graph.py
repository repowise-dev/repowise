"""CRUD operations for the graph domain (repowise persistence layer).

Split out of the former monolithic ``crud.py``; ``crud/__init__.py`` re-exports
every public name, so existing imports are unaffected.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from typing import Any, NamedTuple

from sqlalchemy import and_, case, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.ids import ASSET_NODE_TYPE
from repowise.core.ingestion.symbol_identity import constructed_class, file_of_symbol

from ..models import (
    GraphEdge,
    GraphMetric,
    GraphNode,
    GraphNodeMembership,
    _new_uuid,
)
from . import _graph_edge_sync as _edge_sync
from ._shared import _BATCH_SIZE, UpsertGate, _batch_upsert_keyed, _column_values

# ---------------------------------------------------------------------------
# Graph CRUD (batch)
# ---------------------------------------------------------------------------

_METRIC_FIELDS = ("pagerank", "betweenness", "community_id", "in_degree", "out_degree")

# Absolute tolerance for the centrality columns' skip test. The observed
# process-to-process spread on an unchanged repo is ~1e-17 (bench probe
# `probe_graph_determinism.py --cmp`), so this sits five orders above the
# noise it exists to absorb and six below the smallest difference any reader
# of these columns can act on — the rankings they feed are read as an order,
# and no two distinct files sit 1e-12 apart in it. A backend that stored these
# at lower precision than the payload computes them would push every row past
# the tolerance and write it, which is today's behaviour, not a wrong one.
_CENTRALITY_ATOL = 1e-12
_CENTRALITY_COLUMNS = frozenset({"pagerank", "betweenness"})


def _update_graph_node(existing: GraphNode, node_data: dict) -> None:
    for key, val in node_data.items():
        if key not in ("id", "repository_id", "created_at") and hasattr(existing, key):
            setattr(existing, key, val)


# Every column ``_update_graph_node`` can write from a node payload. A payload
# field missing here turns the gate off for that node rather than skipping it
# (see UpsertGate), so adding a field to persist_graph_nodes without adding it
# here costs a write, never a lost one. The direction that is NOT self-healing
# is the reverse: an update_fn that writes something the payload does not carry
# (a timestamp, a counter) would be skipped along with the row, so keep these
# three update_fns strictly payload-driven.
_NODE_FIELDS = (
    "node_type",
    "language",
    "symbol_count",
    "has_error",
    "is_test",
    "is_entry_point",
    "is_reachability_root",
    "always_run_reason",
    "public_api",
    "pagerank",
    "betweenness",
    "betweenness_commit",
    "community_id",
    "community_meta_json",
    "kind",
    "name",
    "qualified_name",
    "file_path",
    "start_line",
    "end_line",
    "visibility",
    "signature",
    "parent_symbol_id",
)


def _node_gate_values(node_data: dict) -> dict:
    return {k: v for k, v in node_data.items() if k != "node_id"}


def _update_graph_edge(existing: GraphEdge, edge_data: dict) -> None:
    imported = edge_data.get("imported_names_json")
    if imported is not None:
        existing.imported_names_json = imported
    # Assigned unconditionally, including None: an edge that stops being
    # cohesion (a real import statement appears between two package siblings)
    # must lose the stamp, or cycle detection keeps skipping it forever.
    existing.hint_source = edge_data.get("hint_source")
    call_lines = edge_data.get("call_lines_json")
    if call_lines is not None:
        existing.call_lines_json = call_lines
    type_only = edge_data.get("type_only")
    if type_only is not None:
        existing.type_only = bool(type_only)
    deferred = edge_data.get("deferred")
    if deferred is not None:
        existing.deferred = bool(deferred)
    guarded = edge_data.get("guarded")
    if guarded is not None:
        existing.guarded = bool(guarded)
    module_form = edge_data.get("module_form")
    if module_form is not None:
        existing.module_form = bool(module_form)
    confidence = edge_data.get("confidence")
    if confidence is not None:
        # Keep the max on collision, mirroring the in-memory resolver
        # (_resolvers.py:504-505). A pair can carry several resolved calls of
        # differing confidence; a last-write upsert could stamp a real call
        # below _FLOW_CALLS_CONF_FLOOR (0.5) and drop it from flow-path answers.
        # The origin explains the confidence, so it moves only when the
        # confidence does.
        if confidence > (existing.confidence or 0.0):
            existing.resolution_origin = edge_data.get("resolution_origin")
        existing.confidence = max(existing.confidence or 0.0, confidence)


def _edge_values(repository_id: str, e: dict) -> dict:
    """Column values for a new ``graph_edges`` row built from an edge payload."""
    return {"id": _new_uuid(), "repository_id": repository_id, **_edge_content_values(e)}


def _edge_content_values(e: dict) -> dict:
    """The payload-derived columns of a ``graph_edges`` row (no id, no repo)."""
    return {
        "source_node_id": e.get("source_node_id", ""),
        "target_node_id": e.get("target_node_id", ""),
        "imported_names_json": e.get("imported_names_json", "[]"),
        "edge_type": e.get("edge_type", "imports"),
        "confidence": e.get("confidence", 1.0),
        "hint_source": e.get("hint_source"),
        "resolution_origin": e.get("resolution_origin"),
        "call_lines_json": e.get("call_lines_json", "[]"),
        "type_only": bool(e.get("type_only", False)),
        "deferred": bool(e.get("deferred", False)),
        "guarded": bool(e.get("guarded", False)),
        "module_form": bool(e.get("module_form", False)),
    }


def _update_graph_metric(existing: GraphMetric, m: dict) -> None:
    for key in _METRIC_FIELDS:
        if key in m:
            setattr(existing, key, m[key])


_MEMBERSHIP_FIELDS = ("node_type", "scc_id", "scc_size", "symbol_community_id")

# Chunk size for IN (...) deletes — stays under SQLite's host-parameter limit.
_MEMBERSHIP_PRUNE_CHUNK = 500


def _update_graph_node_membership(existing: GraphNodeMembership, m: dict) -> None:
    for key in _MEMBERSHIP_FIELDS:
        if key in m:
            setattr(existing, key, m[key])


async def batch_upsert_graph_nodes(
    session: AsyncSession,
    repository_id: str,
    nodes: list[dict],
) -> None:
    """Upsert graph nodes for a repository in batches of up to 500.

    Each element of *nodes* is a dict with keys matching GraphNode fields
    (excluding id and repository_id which are set here).

    Uses SELECT-then-INSERT/UPDATE for dialect portability.

    *nodes* is a full snapshot of the repo's graph on every call, including the
    incremental update path, where a one-file change leaves the overwhelming
    majority of it identical. The gate skips those rows before they are
    hydrated as ORM objects.
    """
    await _batch_upsert_keyed(
        session,
        GraphNode,
        nodes,
        prefilter=(GraphNode.repository_id == repository_id,),
        item_key_fn=lambda n: n.get("node_id", ""),
        row_key_fn=lambda row: row.node_id,
        update_fn=_update_graph_node,
        gate=UpsertGate(
            key_column=GraphNode.node_id,
            columns=_NODE_FIELDS,
            item_values_fn=_node_gate_values,
            float_columns=_CENTRALITY_COLUMNS,
            float_atol=_CENTRALITY_ATOL,
        ),
        insert_fn=lambda n: {
            "id": _new_uuid(),
            "repository_id": repository_id,
            **{k: v for k, v in n.items() if k not in ("id", "repository_id")},
        },
    )


async def delete_graph_nodes(
    session: AsyncSession,
    repository_id: str,
    node_ids: Sequence[str],
) -> None:
    """Remove selected nodes and their memberships in the caller's transaction.

    Callers own liveness and edge reconciliation. Membership has no foreign-key
    cascade from graph nodes, so retiring a node must remove both rows together.
    """
    for i in range(0, len(node_ids), _BATCH_SIZE):
        batch = node_ids[i : i + _BATCH_SIZE]
        for model in (GraphNodeMembership, GraphNode):
            await session.execute(
                delete(model).where(model.repository_id == repository_id, model.node_id.in_(batch))
            )


async def batch_upsert_graph_edges(
    session: AsyncSession,
    repository_id: str,
    edges: list[dict],
) -> None:
    """Upsert graph edges for a repository.

    Each element of *edges* should have ``source_node_id``, ``target_node_id``,
    ``edge_type``, and optionally ``imported_names_json``, ``confidence``,
    ``hint_source``, ``resolution_origin`` and ``call_lines_json``.

    The unique constraint is (repository_id, source, target, edge_type),
    allowing multiple edge types between the same pair of nodes.
    """
    await _batch_upsert_keyed(
        session,
        GraphEdge,
        edges,
        prefilter=(GraphEdge.repository_id == repository_id,),
        item_key_fn=lambda e: (
            e.get("source_node_id", ""),
            e.get("target_node_id", ""),
            e.get("edge_type", "imports"),
        ),
        row_key_fn=lambda row: (row.source_node_id, row.target_node_id, row.edge_type),
        update_fn=_update_graph_edge,
        insert_fn=lambda e: _edge_values(repository_id, e),
    )


# Chunk size for the scoped edge delete/existence work — stays under SQLite's
# host-parameter limit when a wide catch-up update touches many files.
_EDGE_RECONCILE_CHUNK = 400


async def reconcile_edges_for_files(
    session: AsyncSession,
    repository_id: str,
    source_file_paths: list[str],
    edges: list[dict],  # fresh edges those files own (see below)
    *,
    keep_edge_types: frozenset[str] = frozenset(),
) -> int:
    """Make ``graph_edges`` outgoing from *source_file_paths* match a fresh parse.

    Stored rows of a type in *keep_edge_types* are left as they are, for a
    caller whose fresh set does not cover that type.

    Sibling of :func:`reconcile_symbols_for_files` for the edge table. The
    incremental update path rebuilds the in-memory graph, but only the full-init
    path ever persisted edges, so ``graph_edges`` froze at the last full index:
    new imports/calls stayed invisible and edges a changed file dropped lingered
    as false BFS paths (the Phase E flow-path traversal reads adjacency straight
    from this table). This deletes every edge whose source node belongs to one
    of *source_file_paths* — both the file node and its symbol nodes, including
    symbols the change deleted whose node rows the incremental path never prunes
    — then inserts the fresh set, writing only the rows that differ. Edges *into*
    one of the files from a file outside the list are owned by that other file
    and left untouched, the same file-scoping the symbol reconciler uses. The
    exception is an edge whose fact sits at its target (``TARGET_OWNED_HINTS``),
    which the target's file owns too.

    Returns the number of deleted rows (removed or rewritten).
    """
    from repowise.core.ingestion.models import TARGET_OWNED_HINTS

    scoped = [p for p in dict.fromkeys(source_file_paths) if p]
    if not scoped:
        return 0

    # Every graph node owned by a changed file. Pulled from graph_nodes (not
    # just the fresh edge list) so outgoing edges of a symbol the change deleted
    # — whose node row the incremental path leaves behind — are cleared too. A
    # file node keys on node_id == path; a symbol node carries file_path.
    source_ids: set[str] = set()
    for i in range(0, len(scoped), _EDGE_RECONCILE_CHUNK):
        chunk = scoped[i : i + _EDGE_RECONCILE_CHUNK]
        rows = (
            (
                await session.execute(
                    select(GraphNode.node_id).where(
                        GraphNode.repository_id == repository_id,
                        or_(
                            and_(
                                GraphNode.node_type.in_(("file", ASSET_NODE_TYPE)),
                                GraphNode.node_id.in_(chunk),
                            ),
                            GraphNode.file_path.in_(chunk),
                        ),
                    )
                )
            )
            .scalars()
            .all()
        )
        source_ids.update(rows)
    # Union in the fresh edges' ends in these files, so a brand-new node's edges
    # are rewritten even if the node-row read above raced its insert. Never an
    # end in another file: every edge out of it would read as stale here.
    scope = set(scoped)
    for e in edges:
        ends = [e.get("source_node_id")]
        if e.get("hint_source") in TARGET_OWNED_HINTS:
            ends.append(e.get("target_node_id"))
        source_ids.update(n for n in ends if n and file_of_symbol(n) in scope)
    source_ids.discard("")
    if not source_ids:
        return 0

    # Diff instead of delete-all-then-insert: an update reconciles every file,
    # and nearly all of its rows come back unchanged.
    stored = await _edge_sync.load_owned_edges(
        session,
        repository_id,
        list(source_ids),
        frozenset(TARGET_OWNED_HINTS),
        _EDGE_RECONCILE_CHUNK,
    )
    if keep_edge_types:
        stored = {key: row for key, row in stored.items() if key[2] not in keep_edge_types}
    stale_ids, inserts = _edge_sync.diff_edges(
        stored,
        [_edge_content_values(e) for e in edges],
        lambda values: _column_values(
            GraphEdge, {"id": _new_uuid(), "repository_id": repository_id, **values}
        ),
    )
    await _edge_sync.apply_edge_diff(
        session, repository_id, stale_ids, inserts, _EDGE_RECONCILE_CHUNK
    )
    return len(stale_ids)


async def batch_upsert_graph_metrics(
    session: AsyncSession,
    repository_id: str,
    metrics: dict[str, dict],
) -> None:
    """Materialize the file-level metrics snapshot into ``graph_metrics``.

    *metrics* maps ``node_id`` → a dict with ``pagerank``, ``betweenness``,
    ``community_id``, ``in_degree``, ``out_degree``. Additive to
    ``graph_nodes`` — this is the snapshot read back by
    ``GraphBuilder.load_metrics_from_sql`` on large repos. SELECT-then-write
    for dialect portability (SQLite + Postgres).
    """
    await _batch_upsert_keyed(
        session,
        GraphMetric,
        list(metrics.items()),
        prefilter=(GraphMetric.repository_id == repository_id,),
        item_key_fn=lambda kv: kv[0],
        row_key_fn=lambda row: row.node_id,
        update_fn=lambda existing, kv: _update_graph_metric(existing, kv[1]),
        gate=UpsertGate(
            key_column=GraphMetric.node_id,
            columns=_METRIC_FIELDS,
            item_values_fn=lambda kv: {k: v for k, v in kv[1].items() if k in _METRIC_FIELDS},
            float_columns=_CENTRALITY_COLUMNS,
            float_atol=_CENTRALITY_ATOL,
        ),
        insert_fn=lambda kv: {
            "id": _new_uuid(),
            "repository_id": repository_id,
            "node_id": kv[0],
            "pagerank": float(kv[1].get("pagerank", 0.0)),
            "betweenness": float(kv[1].get("betweenness", 0.0)),
            "community_id": int(kv[1].get("community_id", 0)),
            "in_degree": int(kv[1].get("in_degree", 0)),
            "out_degree": int(kv[1].get("out_degree", 0)),
        },
    )


async def batch_upsert_graph_node_membership(
    session: AsyncSession,
    repository_id: str,
    membership: dict[str, dict],
) -> None:
    """Materialize the SCC + symbol-community snapshot into ``graph_node_membership``.

    *membership* maps ``node_id`` → a dict with ``node_type`` and any of
    ``scc_id`` / ``scc_size`` (file nodes in a size>=2 cycle) /
    ``symbol_community_id`` (symbol nodes). Additive to ``graph_nodes``;
    SELECT-then-write for dialect portability (SQLite + Postgres).

    The snapshot is a full recomputation, so absence is meaningful: a node the
    caller did not send is a node that is no longer in any cycle or community.
    Rows for absent nodes are therefore deleted rather than left behind. Without
    that, a pure upsert let a file that dropped out of a cycle keep its old
    ``scc_id`` / ``scc_size`` forever, and the Stats "largest cycle" record and
    ``get_scc_members`` both read exactly those rows — so a fixed cycle stayed
    on screen indefinitely.
    """
    current = set(membership)
    # The stale scan already has to walk every row this repo owns, so it reads
    # the comparison columns at the same time and hands them to the gate. A
    # second narrow scan measured slower than the writes it was saving on a
    # snapshot where most rows genuinely moved.
    existing_rows = (
        await session.execute(
            select(
                GraphNodeMembership.node_id,
                *[getattr(GraphNodeMembership, c) for c in _MEMBERSHIP_FIELDS],
            ).where(GraphNodeMembership.repository_id == repository_id)
        )
    ).all()
    stale = [row[0] for row in existing_rows if row[0] not in current]
    for i in range(0, len(stale), _MEMBERSHIP_PRUNE_CHUNK):
        await session.execute(
            delete(GraphNodeMembership).where(
                GraphNodeMembership.repository_id == repository_id,
                GraphNodeMembership.node_id.in_(stale[i : i + _MEMBERSHIP_PRUNE_CHUNK]),
            )
        )

    await _batch_upsert_keyed(
        session,
        GraphNodeMembership,
        list(membership.items()),
        prefilter=(GraphNodeMembership.repository_id == repository_id,),
        item_key_fn=lambda kv: kv[0],
        row_key_fn=lambda row: row.node_id,
        update_fn=lambda existing, kv: _update_graph_node_membership(existing, kv[1]),
        gate=UpsertGate(
            key_column=GraphNodeMembership.node_id,
            columns=_MEMBERSHIP_FIELDS,
            item_values_fn=lambda kv: {k: v for k, v in kv[1].items() if k in _MEMBERSHIP_FIELDS},
            # Pruned keys are excluded: their rows are gone by the time the
            # upsert runs, and a snapshot never sends a key it just pruned.
            prefetched={row[0]: row[1:] for row in existing_rows if row[0] in current},
        ),
        insert_fn=lambda kv: {
            "id": _new_uuid(),
            "repository_id": repository_id,
            "node_id": kv[0],
            "node_type": str(kv[1].get("node_type", "file")),
            "scc_id": (None if kv[1].get("scc_id") is None else int(kv[1]["scc_id"])),
            "scc_size": int(kv[1].get("scc_size", 0)),
            "symbol_community_id": (
                None
                if kv[1].get("symbol_community_id") is None
                else int(kv[1]["symbol_community_id"])
            ),
        },
    )


async def get_scc_members(
    session: AsyncSession,
    repository_id: str,
) -> dict[int, list[str]]:
    """Read the persisted file-level cycles as ``scc_id → [node_id, ...]``.

    Only non-trivial SCCs (``scc_size >= 2``) are materialized, so every
    returned group is a real import cycle.
    """
    result = await session.execute(
        select(GraphNodeMembership).where(
            GraphNodeMembership.repository_id == repository_id,
            GraphNodeMembership.scc_id.isnot(None),
        )
    )
    out: dict[int, list[str]] = {}
    for row in result.scalars().all():
        out.setdefault(int(row.scc_id), []).append(row.node_id)
    for members in out.values():
        members.sort()
    return out


async def get_static_only_scc_ids(
    session: AsyncSession,
    repository_id: str,
    sccs: dict[int, list[str]],
) -> set[int]:
    """The ids in *sccs* (as :func:`get_scc_members` reads them) whose cycle is
    static only (:func:`~repowise.core.ingestion.cohesion.is_static_only_cycle`).

    Read off the stored edges between each cycle's own files, with the same
    edge filter the cycle pass used, so the tier always matches the stored
    cycles.
    """
    from repowise.core.ingestion.cohesion import is_static_only_cycle
    from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES

    scc_of = {node: scc_id for scc_id, members in sccs.items() for node in members}
    edges: dict[int, list[dict]] = {scc_id: [] for scc_id in sccs}
    nodes = sorted(scc_of)
    for start in range(0, len(nodes), _BATCH_SIZE):
        rows = await session.execute(
            select(
                GraphEdge.source_node_id,
                GraphEdge.target_node_id,
                GraphEdge.edge_type,
                GraphEdge.hint_source,
                GraphEdge.type_only,
                GraphEdge.deferred,
                GraphEdge.guarded,
                GraphEdge.module_form,
            ).where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.source_node_id.in_(nodes[start : start + _BATCH_SIZE]),
            )
        )
        for row in rows:
            scc_id = scc_of[row.source_node_id]
            if (
                row.source_node_id == row.target_node_id
                or scc_of.get(row.target_node_id) != scc_id
                or row.edge_type in NON_CODE_EDGE_TYPES
            ):
                continue
            edges[scc_id].append(dict(row._mapping))
    return {scc_id for scc_id, found in edges.items() if is_static_only_cycle(found)}


async def _excluded_edge_pairs(
    session: AsyncSession,
    repository_id: str,
    exclude_spec: Any,
) -> tuple[set[str], list[tuple[str, str]]]:
    """The excluded file nodes, and the distinct code-edge pairs touching one."""
    from repowise.core.exclusion import node_is_excluded
    from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES

    node_ids = (
        (
            await session.execute(
                select(GraphNode.node_id).where(
                    GraphNode.repository_id == repository_id,
                    GraphNode.node_type == "file",
                )
            )
        )
        .scalars()
        .all()
    )
    excluded = {n for n in node_ids if node_is_excluded(n, exclude_spec)}
    pairs: list[tuple[str, str]] = []
    ordered = sorted(excluded)
    for i in range(0, len(ordered), _BATCH_SIZE):
        batch = ordered[i : i + _BATCH_SIZE]
        rows = (
            await session.execute(
                select(GraphEdge.source_node_id, GraphEdge.target_node_id)
                .distinct()
                .where(
                    GraphEdge.repository_id == repository_id,
                    GraphEdge.edge_type.not_in(NON_CODE_EDGE_TYPES),
                    or_(
                        GraphEdge.source_node_id.in_(batch),
                        GraphEdge.target_node_id.in_(batch),
                    ),
                )
            )
        ).all()
        pairs.extend((row[0], row[1]) for row in rows)
    return excluded, pairs


async def _drop_excluded_edges_from_degrees(
    session: AsyncSession,
    repository_id: str,
    exclude_spec: Any,
    metrics: dict[str, dict],
) -> None:
    """Subtract edges touching excluded files from stored in/out degrees.

    The snapshot counts distinct file-level code edges — the NetworkX file
    subgraph: file/external nodes, no self-loops, no ``co_changes`` /
    ``documents`` edges — so the adjustment counts the same pairs: distinct
    ``(source, target)`` rows with both ends file-level, minus self-loops and
    non-code edges. A pair with one excluded end decrements the kept end's
    degree; a pair between two excluded files touches no returned row, and a
    pair between two kept files changes nothing. Nothing is subtracted when
    the spec excludes no file node, so a repo with no exclusions reads
    exactly the stored snapshot.
    """
    excluded, pairs = await _excluded_edge_pairs(session, repository_id, exclude_spec)
    for source, target in pairs:
        if source == target or "::" in source or "::" in target:
            continue
        if (source in excluded) == (target in excluded):
            continue
        kept, degree = (target, "in_degree") if source in excluded else (source, "out_degree")
        if kept in metrics:
            metrics[kept][degree] = max(0, metrics[kept][degree] - 1)


async def get_graph_metrics(
    session: AsyncSession,
    repository_id: str,
    *,
    exclude_spec: Any = None,
) -> dict[str, dict]:
    """Read the materialized ``graph_metrics`` snapshot as ``node_id → metrics``.

    With *exclude_spec*, the stored in/out degrees are adjusted so an edge
    with an endpoint in an excluded file is not counted: the snapshot was
    taken at index time, before the file was excluded, so its counts still
    include those edges. Only the degrees move — pagerank, betweenness and
    community stay the stored values. With no spec, the snapshot is returned
    untouched.
    """
    result = await session.execute(
        select(GraphMetric).where(GraphMetric.repository_id == repository_id)
    )
    metrics = {
        row.node_id: {
            "pagerank": row.pagerank,
            "betweenness": row.betweenness,
            "community_id": row.community_id,
            "in_degree": row.in_degree,
            "out_degree": row.out_degree,
        }
        for row in result.scalars().all()
    }
    if exclude_spec is not None:
        await _drop_excluded_edges_from_degrees(session, repository_id, exclude_spec, metrics)
    return metrics


async def get_all_graph_nodes(
    session: AsyncSession,
    repository_id: str,
) -> list[dict]:
    """Read every persisted graph node as a list of plain dicts.

    Used to rehydrate an in-memory :class:`GraphBuilder` from SQL without
    re-parsing or re-resolving the graph (see
    ``repowise.core.pipeline.upgrade.rehydrate_graph_builder``). Each dict
    carries ``node_id`` plus the file/symbol attributes that the NetworkX node
    needs for traversal and rendering.
    """
    result = await session.execute(
        select(GraphNode).where(GraphNode.repository_id == repository_id)
    )
    return [
        {
            "node_id": row.node_id,
            "node_type": row.node_type,
            "language": row.language,
            "symbol_count": row.symbol_count,
            "has_error": row.has_error,
            "is_test": row.is_test,
            "is_entry_point": row.is_entry_point,
            "is_reachability_root": row.is_reachability_root,
            "always_run_reason": row.always_run_reason,
            "public_api": row.public_api,
            "kind": row.kind,
            "name": row.name,
            "qualified_name": row.qualified_name,
            "file_path": row.file_path,
            "start_line": row.start_line,
            "end_line": row.end_line,
            "visibility": row.visibility,
            "signature": row.signature,
            "parent_symbol_id": row.parent_symbol_id,
        }
        for row in result.scalars().all()
    ]


async def get_all_graph_edges(
    session: AsyncSession,
    repository_id: str,
) -> list[dict]:
    """Read every persisted graph edge as a list of plain dicts.

    Companion to :func:`get_all_graph_nodes` for graph rehydration. The
    ``imported_names_json`` column is decoded back into a list so the
    rehydrated edge matches the in-memory shape produced during ingestion.
    """
    result = await session.execute(
        select(GraphEdge).where(GraphEdge.repository_id == repository_id)
    )
    edges: list[dict] = []
    for row in result.scalars().all():
        try:
            imported_names = json.loads(row.imported_names_json or "[]")
        except (ValueError, TypeError):
            imported_names = []
        try:
            call_lines = json.loads(row.call_lines_json or "[]")
        except (ValueError, TypeError):
            call_lines = []
        edges.append(
            {
                "source_node_id": row.source_node_id,
                "target_node_id": row.target_node_id,
                "edge_type": row.edge_type,
                "confidence": row.confidence,
                "imported_names": imported_names,
                "hint_source": row.hint_source,
                "resolution_origin": row.resolution_origin,
                "call_lines": call_lines,
                "type_only": bool(row.type_only),
                "deferred": bool(row.deferred),
                "guarded": bool(row.guarded),
                "module_form": bool(row.module_form),
            }
        )
    return edges


async def get_file_import_edges(
    session: AsyncSession,
    repository_id: str,
) -> list[tuple[str, str]]:
    """``(src, dst)`` for every persisted import edge between two files.

    Two columns rather than whole rows, for callers that only need the
    direction of the file import graph.
    """
    result = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
            GraphEdge.repository_id == repository_id, GraphEdge.edge_type == "imports"
        )
    )
    return [(u, v) for u, v in result.tuples().all() if "::" not in u and "::" not in v]


async def get_import_edges_touching(
    session: AsyncSession, repository_id: str, paths: Sequence[str]
) -> list[tuple[str, str]]:
    """``(src, dst)`` for every file import edge with an end in *paths*."""
    out: list[tuple[str, str]] = []
    paths = list(dict.fromkeys(paths))
    for start in range(0, len(paths), _BATCH_SIZE):
        batch = paths[start : start + _BATCH_SIZE]
        result = await session.execute(
            select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.edge_type == "imports",
                or_(GraphEdge.source_node_id.in_(batch), GraphEdge.target_node_id.in_(batch)),
            )
        )
        out += [(u, v) for u, v in result.tuples().all() if "::" not in u and "::" not in v]
    return list(dict.fromkeys(out))


class LinkRow(NamedTuple):
    """One stored link with how it was found: ``resolution_basis.link_level(origin)``."""

    source: str
    target: str
    edge_type: str
    confidence: float | None
    origin: str | None


_LINK_COLUMNS = (
    GraphEdge.source_node_id,
    GraphEdge.target_node_id,
    GraphEdge.edge_type,
    GraphEdge.confidence,
    GraphEdge.resolution_origin,
)


async def get_links_into(
    session: AsyncSession,
    repository_id: str,
    symbol_ids: Collection[str],
    edge_types: Collection[str] = ("calls",),
) -> list[LinkRow]:
    """Every link of *edge_types* into one of *symbol_ids*; within a target, most
    confident first."""
    ordered = sorted(set(symbol_ids))
    out: list[LinkRow] = []
    for start in range(0, len(ordered), _BATCH_SIZE):
        result = await session.execute(
            select(*_LINK_COLUMNS)
            .where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.target_node_id.in_(ordered[start : start + _BATCH_SIZE]),
                GraphEdge.edge_type.in_(sorted(edge_types)),
            )
            .order_by(
                GraphEdge.target_node_id,
                GraphEdge.confidence.desc(),
                GraphEdge.source_node_id,
                GraphEdge.edge_type,
            )
        )
        out += [LinkRow(*row) for row in result]
    return out


async def get_call_edges_into_files(
    session: AsyncSession, repository_id: str, paths: Sequence[str]
) -> list[LinkRow]:
    """Every ``calls`` edge into a symbol declared in *paths*."""
    out: list[LinkRow] = []
    paths = list(dict.fromkeys(paths))
    for start in range(0, len(paths), 100):  # one LIKE per path; SQLite caps expression depth
        batch = paths[start : start + 100]
        result = await session.execute(
            select(*_LINK_COLUMNS).where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.edge_type == "calls",
                or_(*(GraphEdge.target_node_id.startswith(f"{p}::", autoescape=True) for p in batch)),
            )
        )
        out += [LinkRow(*row) for row in result]
    return out


# ---------------------------------------------------------------------------
# Graph read-side queries (Phase 5 — MCP graph tools)
# ---------------------------------------------------------------------------


async def get_graph_node(
    session: AsyncSession,
    repository_id: str,
    node_id: str,
) -> GraphNode | None:
    """Look up a single GraphNode by its ``node_id`` (file path or symbol ID)."""
    result = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_id == node_id,
        )
    )
    return result.scalar_one_or_none()


def _entity_edge_endpoints(row: Any) -> tuple[str, str]:
    return row[0].source_node_id, row[0].target_node_id


async def _allowed_edge_pairs(
    session: AsyncSession,
    repository_id: str,
    node_id: str,
    edge_types: list[str] | None,
    exclude_spec: Any,
    *columns: Any,
) -> list:
    """*columns* of every edge touching *node_id* with no excluded endpoint.

    For degree counts under exclude rules: the rules are path globs SQL cannot
    match, so the node's edges are read and judged here. The read is bounded by
    this one node's degree.
    """
    from repowise.core.exclusion import edge_is_excluded

    q = select(GraphEdge.source_node_id, GraphEdge.target_node_id, *columns).where(
        GraphEdge.repository_id == repository_id,
        or_(GraphEdge.source_node_id == node_id, GraphEdge.target_node_id == node_id),
    )
    if edge_types:
        q = q.where(GraphEdge.edge_type.in_(edge_types))
    rows = (await session.execute(q)).all()
    return [r for r in rows if not edge_is_excluded(r[0], r[1], exclude_spec)]


async def get_graph_edges_for_node(
    session: AsyncSession,
    repository_id: str,
    node_id: str,
    *,
    direction: str = "both",
    edge_types: list[str] | None = None,
    limit: int = 50,
    exclude_spec: Any = None,
) -> list[GraphEdge]:
    """Return edges adjacent to *node_id*.

    Parameters
    ----------
    direction:
        ``"callers"`` → inbound edges (target == node_id),
        ``"callees"`` → outbound edges (source == node_id),
        ``"both"`` → union of both.
    edge_types:
        Optional filter, e.g. ``["calls"]`` or ``["extends", "implements"]``.
    limit:
        Max edges per direction. **The cut is ranked**: rows come back most
        confident first, ties broken on the other endpoint's id. Without an
        ``ORDER BY`` the survivors were whichever rows the table handed over,
        so a node with more adjacent edges than *limit* could return its
        containment rows and none of its real calls — the failure
        ``routers/files.py`` documents at its own call site rather than fixing
        here. What the consumers do afterwards is the argument for ranking at
        this end: ``mcp_server/_graph_utils`` and ``tool_symbol`` drop anything
        below 0.5, so an unranked cut can hand them 50 rows and leave them
        nothing; and ``routers/symbols`` and ``routers/graph/intelligence``
        **sort by confidence after** the cut, which presented a
        confident-looking order over an arbitrary subset — ranking was already
        the contract there, applied one step too late.

        On SQLite the unranked form was not arbitrary in practice: the rows
        arrive in index order, which is stable but is promised by no query
        planner and by no other backend. Deterministic, and still the wrong
        rows.

        **It costs something, on one direction only.** ``graph_edges`` is
        indexed on ``(repository_id, source_node_id, target_node_id,
        edge_type)``, so the *callees* branch seeks and then sorts a narrow
        match set, while the *callers* branch filters on ``target_node_id``,
        which that index cannot serve — it scanned before and now also builds a
        temp b-tree, losing the early exit the bare ``LIMIT`` gave it. Measured
        on django's 120k-edge index: the hottest node (1,525 inbound edges)
        goes 10.9 ms to 38.2 ms; a low-degree node is unchanged at ~37 ms
        because it was already scanning. The fix is an index on
        ``(repository_id, target_node_id)``, which ``GraphEdge`` now declares
        as ``ix_graph_edges_repo_target``.
    exclude_spec:
        The repo's query-time exclude rules. An edge whose other end is in an
        excluded file is dropped before the per-direction cap, so stale rows
        never take an allowed edge's slot.
    """
    from repowise.core.exclusion import fetch_allowed_edges

    results: list[GraphEdge] = []

    if direction in ("callers", "both"):
        q = select(GraphEdge).where(
            GraphEdge.repository_id == repository_id,
            GraphEdge.target_node_id == node_id,
        )
        if edge_types:
            q = q.where(GraphEdge.edge_type.in_(edge_types))
        q = q.order_by(GraphEdge.confidence.desc(), GraphEdge.source_node_id, GraphEdge.edge_type)
        rows = await fetch_allowed_edges(
            session, q, exclude_spec, limit=limit, endpoints=_entity_edge_endpoints
        )
        results.extend(row[0] for row in rows)

    if direction in ("callees", "both"):
        q = select(GraphEdge).where(
            GraphEdge.repository_id == repository_id,
            GraphEdge.source_node_id == node_id,
        )
        if edge_types:
            q = q.where(GraphEdge.edge_type.in_(edge_types))
        q = q.order_by(GraphEdge.confidence.desc(), GraphEdge.target_node_id, GraphEdge.edge_type)
        rows = await fetch_allowed_edges(
            session, q, exclude_spec, limit=limit, endpoints=_entity_edge_endpoints
        )
        results.extend(row[0] for row in rows)

    return results


async def get_graph_nodes_by_ids(
    session: AsyncSession,
    repository_id: str,
    node_ids: list[str],
) -> dict[str, GraphNode]:
    """Batch-lookup GraphNodes by node_id. Returns ``{node_id: GraphNode}``."""
    if not node_ids:
        return {}
    # Process in batches to stay under SQLite parameter limits
    out: dict[str, GraphNode] = {}
    for i in range(0, len(node_ids), _BATCH_SIZE):
        batch = node_ids[i : i + _BATCH_SIZE]
        result = await session.execute(
            select(GraphNode).where(
                GraphNode.repository_id == repository_id,
                GraphNode.node_id.in_(batch),
            )
        )
        for node in result.scalars().all():
            out[node.node_id] = node
    return out


#: Below this a call into a class is a name-only guess, never listed as constructing it.
CONSTRUCTION_MIN_CONFIDENCE = 0.7


async def construction_edges(
    session: AsyncSession, repository_id: str, symbol_ids: Sequence[str]
) -> dict[str, list[GraphEdge]]:
    """``{constructor id: its class's call in-edges}`` for the Python ``__init__`` ids in *symbol_ids*.

    ``Foo(...)`` binds its edge to the class node by design, the way jedi
    names it, so a constructor's own in-edges hold only ``super().__init__``.
    The calls into the class are the ones that run it. Most confident first;
    a constructor constructing its own class is left out. Ceilings: a
    subclass without its own ``__init__`` runs this one too, and its
    constructions are not folded in; a call that never runs ``__init__``
    (an Enum value lookup ``Color("red")``, a ``__new__`` or metaclass
    returning a cached instance) is folded in all the same.
    """
    owners = {init: cls for init in symbol_ids if (cls := constructed_class(init))}
    if not owners:
        return {}
    by_class: dict[str, list[GraphEdge]] = {}
    classes = sorted(set(owners.values()))
    for i in range(0, len(classes), _BATCH_SIZE):
        result = await session.execute(
            select(GraphEdge)
            .join(
                GraphNode,
                and_(
                    GraphNode.repository_id == GraphEdge.repository_id,
                    GraphNode.node_id == GraphEdge.target_node_id,
                ),
            )
            .where(
                GraphEdge.repository_id == repository_id,
                GraphEdge.target_node_id.in_(classes[i : i + _BATCH_SIZE]),
                GraphEdge.edge_type == "calls",
                GraphEdge.confidence >= CONSTRUCTION_MIN_CONFIDENCE,
                GraphNode.kind == "class",
            )
            .order_by(GraphEdge.confidence.desc(), GraphEdge.source_node_id)
        )
        for edge in result.scalars().all():
            by_class.setdefault(edge.target_node_id, []).append(edge)
    out = {
        init: [e for e in by_class.get(cls, ()) if e.source_node_id != init]
        for init, cls in owners.items()
    }
    return {init: edges for init, edges in out.items() if edges}


async def get_test_file_paths(
    session: AsyncSession,
    repository_id: str,
    paths: Sequence[str] | None = None,
) -> set[str]:
    """Relative paths of every file the ingester classified as test material.

    Reads the flag ingestion already decided per file (#1103 made ``is_test``
    the single canonical answer to "is this a test"). For a file node
    ``node_id`` *is* the repo-relative path, so the result joins straight onto
    ``HealthFileMetric.file_path`` / ``HealthFinding.file_path`` with no
    denormalized column and no migration.

    ``node_type == "file"`` is required, not incidental: symbol nodes carry
    ``is_test`` too and their ``node_id`` is a ``"<path>::<name>"`` composite,
    which would never match a file path but would inflate the read.

    *paths* narrows the read to "which of **these** are tests". A caller that
    only ever asks ``path in result`` for a known path set — ``get_health`` in
    targeted mode, where the caller named the files — pays for a keyed seek on
    ``uq_graph_node`` instead of the repo-wide read. ``None`` keeps the
    repo-wide answer, which is what the dashboard's production/test *split*
    needs (it partitions a finding list whose paths are not known up front).
    Passing an empty sequence means "no paths asked about" and returns an empty
    set without a query — not the same thing as ``None``.

    Narrow in columns, and now optionally in rows. The repo-wide form seeks on
    ``ix_graph_nodes_repo_type`` (0051); before that index it scanned every node
    the repo has (~27 ms on this 36k-node index, ~8 ms after).

    Degrades to "nothing is test material" when the graph is missing or lags
    the health pass. That is the safe direction: a caller sees the unsplit
    world it saw before, never a production file mislabelled as a test.
    Censused on this repo's index — 1,030 test file nodes, none of them absent
    from ``health_file_metrics``.
    """
    if paths is not None and not paths:
        return set()
    q = select(GraphNode.node_id).where(
        GraphNode.repository_id == repository_id,
        GraphNode.node_type == "file",
        GraphNode.is_test.is_(True),
    )
    if paths is not None:
        # Chunked like ``get_graph_nodes_bulk`` above — a ``module:`` target
        # expands to every file in the module, which on a monorepo is more
        # bind parameters than SQLite's limit allows in one statement.
        out: set[str] = set()
        ordered = list(paths)
        for i in range(0, len(ordered), _BATCH_SIZE):
            batch = ordered[i : i + _BATCH_SIZE]
            rows = await session.execute(q.where(GraphNode.node_id.in_(batch)))
            out |= {row[0] for row in rows.all()}
        return out
    result = await session.execute(q)
    return {row[0] for row in result.all()}


async def get_community_members(
    session: AsyncSession,
    repository_id: str,
    community_id: int,
    *,
    node_type: str = "file",
    limit: int = 50,
) -> list[GraphNode]:
    """Return all nodes in a community, ordered by PageRank descending."""
    result = await session.execute(
        select(GraphNode)
        .where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == node_type,
            GraphNode.community_id == community_id,
        )
        .order_by(GraphNode.pagerank.desc())
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_all_file_metrics(
    session: AsyncSession,
    repository_id: str,
) -> list[GraphNode]:
    """Return all file-type GraphNodes (for percentile computation)."""
    result = await session.execute(
        select(GraphNode).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
        )
    )
    return list(result.scalars().all())


async def get_pagerank_percentile(
    session: AsyncSession,
    repository_id: str,
    pagerank: float,
) -> int:
    """Percentile rank (0-100) of *pagerank* among the repo's file nodes.

    Counted in SQL. The callers that want one file's rank used to load every
    file node through :func:`get_all_file_metrics` and scan the list in Python,
    which is the whole repo graph materialized as ORM objects to produce a
    single integer.

    The arithmetic deliberately matches ``mcp_server._graph_utils.percentile_rank``
    — ``round(100 * below / n)`` over every ``node_type == "file"`` row — so
    swapping a caller over does not move the number it prints. Note this is not
    the same figure the Files *index* shows under ``pagerank_pct``: that one
    drops external and framework nodes first and divides by ``n - 1``.
    Reconciling the two is a behaviour change and not this function's job.
    """
    row = (
        await session.execute(
            select(
                func.count().label("total"),
                func.sum(case((GraphNode.pagerank < pagerank, 1), else_=0)).label("below"),
            ).where(
                GraphNode.repository_id == repository_id,
                GraphNode.node_type == "file",
            )
        )
    ).one()
    total = row.total or 0
    if not total:
        return 0
    return round(100.0 * (row.below or 0) / total)


async def get_cross_community_edges(
    session: AsyncSession,
    repository_id: str,
    community_id: int,
    *,
    exclude_spec: Any = None,
) -> list[dict]:
    """Count edges crossing from *community_id* to other communities.

    Returns a list of ``{"target_community_id": int, "edge_count": int}``.
    Uses a join through ``graph_nodes`` to resolve target community. With
    *exclude_spec*, an edge with an endpoint in an excluded file is not
    counted: the rows are read and counted here, since the rules are path
    globs SQL cannot match.
    """
    from repowise.core.ingestion.models import NON_CODE_EDGE_TYPES

    # Alias for the target node lookup
    target_node = GraphNode.__table__.alias("tn")
    source_node = GraphNode.__table__.alias("sn")

    q = (
        select(
            target_node.c.community_id.label("target_community_id"),
            func.count().label("edge_count"),
        )
        .select_from(GraphEdge.__table__)
        .join(
            source_node,
            (GraphEdge.__table__.c.source_node_id == source_node.c.node_id)
            & (GraphEdge.__table__.c.repository_id == source_node.c.repository_id),
        )
        .join(
            target_node,
            (GraphEdge.__table__.c.target_node_id == target_node.c.node_id)
            & (GraphEdge.__table__.c.repository_id == target_node.c.repository_id),
        )
        .where(
            GraphEdge.__table__.c.repository_id == repository_id,
            source_node.c.community_id == community_id,
            target_node.c.community_id != community_id,
            # External code is stored with no community (-1); it is not a target.
            target_node.c.community_id >= 0,
            # Only count file-level edges for meaningful community crossing
            source_node.c.node_type == "file",
            target_node.c.node_type == "file",
            # A doc link or co-change into another community is not coupling to it.
            GraphEdge.__table__.c.edge_type.not_in(NON_CODE_EDGE_TYPES),
        )
        .group_by(target_node.c.community_id)
        .order_by(func.count().desc())
    )
    if exclude_spec:
        from repowise.core.exclusion import edge_is_excluded

        rows = await session.execute(
            q.with_only_columns(
                target_node.c.community_id,
                GraphEdge.__table__.c.source_node_id,
                GraphEdge.__table__.c.target_node_id,
            )
            .group_by(None)
            .order_by(None)
        )
        counts: dict[int, int] = {}
        for cid, src, dst in rows.all():
            if not edge_is_excluded(src, dst, exclude_spec):
                counts[cid] = counts.get(cid, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [{"target_community_id": c, "edge_count": n} for c, n in ranked]
    result = await session.execute(q)
    return [
        {"target_community_id": row.target_community_id, "edge_count": row.edge_count}
        for row in result.all()
    ]


async def get_top_entry_points(
    session: AsyncSession,
    repository_id: str,
    *,
    min_score: float = 0.3,
    limit: int = 20,
    exclude_spec: Any = None,
) -> list[GraphNode]:
    """Return symbol nodes with stored entry_point_score >= *min_score*.

    Scores are stored inside ``community_meta_json``, so they are read in
    memory: the scan reads only the id and that blob, for the symbols whose
    blob names a score, and loads whole rows for the *limit* winners alone.
    Hydrating every symbol node was seconds per call on a 28k-symbol repo.
    A symbol in a file *exclude_spec* matches is skipped before the *limit*
    cut, so it never takes an allowed entry point's place.
    """
    from repowise.core.exclusion import node_is_excluded

    rows = await session.execute(
        select(GraphNode.node_id, GraphNode.community_meta_json).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "symbol",
            GraphNode.community_meta_json.contains("entry_point_score"),
        )
    )

    scored: list[tuple[float, str]] = []
    for node_id, meta_json in rows.tuples().all():
        try:
            meta = json.loads(meta_json or "{}")
        except (json.JSONDecodeError, TypeError):
            continue
        score = meta.get("entry_point_score")
        if score is not None and score >= min_score:
            if node_is_excluded(node_id, exclude_spec):
                continue
            scored.append((score, node_id))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = [node_id for _, node_id in scored[:limit]]
    if not top:
        return []
    nodes = (
        await session.execute(
            select(GraphNode).where(
                GraphNode.repository_id == repository_id,
                GraphNode.node_type == "symbol",
                GraphNode.node_id.in_(top),
            )
        )
    ).scalars()
    by_id = {node.node_id: node for node in nodes}
    return [by_id[node_id] for node_id in top if node_id in by_id]


async def get_node_degree_counts(
    session: AsyncSession,
    repository_id: str,
    node_id: str,
    *,
    edge_types: list[str] | None = None,
    exclude_spec: Any = None,
) -> dict[str, int]:
    """Return in-degree and out-degree for a node from edge counts.

    ``edge_types`` narrows the count the same way it narrows
    :func:`get_graph_edges_for_node`. A caller that presents degree beside a
    list of neighbours should pass the view it used for that list, or the
    count and the list describe different graphs — a file's unfiltered
    in-degree is rendered as "Dependents (N)" above a dependents list, and
    the two disagreed by the file's own symbol count.

    With *exclude_spec*, an edge with an endpoint in an excluded file is not
    counted, so the degree matches a neighbour list filtered by the same rules.
    """
    if exclude_spec:
        counts = {"in_degree": 0, "out_degree": 0}
        for src, dst in await _allowed_edge_pairs(
            session, repository_id, node_id, edge_types, exclude_spec
        ):
            if dst == node_id:
                counts["in_degree"] += 1
            if src == node_id:
                counts["out_degree"] += 1
        return counts
    in_q = (
        select(func.count())
        .select_from(GraphEdge)
        .where(
            GraphEdge.repository_id == repository_id,
            GraphEdge.target_node_id == node_id,
        )
    )
    out_q = (
        select(func.count())
        .select_from(GraphEdge)
        .where(
            GraphEdge.repository_id == repository_id,
            GraphEdge.source_node_id == node_id,
        )
    )
    if edge_types:
        in_q = in_q.where(GraphEdge.edge_type.in_(edge_types))
        out_q = out_q.where(GraphEdge.edge_type.in_(edge_types))
    in_result = await session.execute(in_q)
    out_result = await session.execute(out_q)
    return {
        "in_degree": in_result.scalar() or 0,
        "out_degree": out_result.scalar() or 0,
    }


async def get_node_degree_by_edge_type(
    session: AsyncSession,
    repository_id: str,
    node_id: str,
    *,
    edge_types: list[str] | None = None,
    exclude_spec: Any = None,
) -> dict[str, dict[str, int]]:
    """Return ``edge_type -> {in_degree, out_degree}`` for one node.

    The breakdown :func:`get_node_degree_counts` collapses. A surface that
    groups a node's neighbours by relation kind needs a total *per kind* — and
    getting there by calling the scalar version once per kind is a query per
    row of the answer.

    Edge types with no edges in either direction are absent rather than zero,
    so the caller can treat the mapping as "what this node actually has".
    With *exclude_spec*, edges with an endpoint in an excluded file are not
    counted, as in :func:`get_node_degree_counts`.
    """
    counts: dict[str, dict[str, int]] = {}
    if exclude_spec:
        for src, dst, edge_type in await _allowed_edge_pairs(
            session, repository_id, node_id, edge_types, exclude_spec, GraphEdge.edge_type
        ):
            entry = counts.setdefault(edge_type, {"in_degree": 0, "out_degree": 0})
            if dst == node_id:
                entry["in_degree"] += 1
            if src == node_id:
                entry["out_degree"] += 1
        return counts
    for direction, column in (
        ("in_degree", GraphEdge.target_node_id),
        ("out_degree", GraphEdge.source_node_id),
    ):
        q = (
            select(GraphEdge.edge_type, func.count())
            .where(GraphEdge.repository_id == repository_id, column == node_id)
            .group_by(GraphEdge.edge_type)
        )
        if edge_types:
            q = q.where(GraphEdge.edge_type.in_(edge_types))
        for edge_type, n in await session.execute(q):
            counts.setdefault(edge_type, {"in_degree": 0, "out_degree": 0})[direction] = n
    return counts


def _node_is_excluded_cached(
    node_id: str,
    exclude_spec: Any,
    cache: dict[str, bool],
) -> bool:
    cached = cache.get(node_id)
    if cached is None:
        from repowise.core.exclusion import node_is_excluded

        cached = node_is_excluded(node_id, exclude_spec)
        cache[node_id] = cached
    return cached


async def _count_bulk_degrees_excluding(
    session: AsyncSession,
    repository_id: str,
    present: list[str],
    counts: dict[str, dict[str, int]],
    edge_types: list[str] | None,
    exclude_spec: Any,
) -> dict[str, dict[str, int]]:
    excluded_cache: dict[str, bool] = {}

    for column, key, end_idx in (
        (GraphEdge.target_node_id, "in_degree", 1),
        (GraphEdge.source_node_id, "out_degree", 0),
    ):
        for i in range(0, len(present), _BATCH_SIZE):
            q = select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
                GraphEdge.repository_id == repository_id,
                column.in_(present[i : i + _BATCH_SIZE]),
            )
            if edge_types:
                q = q.where(GraphEdge.edge_type.in_(edge_types))
            rows = (await session.execute(q)).all()
            allowed = (
                row[end_idx]
                for row in rows
                if not (
                    _node_is_excluded_cached(row[0], exclude_spec, excluded_cache)
                    or _node_is_excluded_cached(row[1], exclude_spec, excluded_cache)
                )
            )
            for node_id in allowed:
                counts[node_id][key] += 1
    return counts


async def get_node_degree_counts_bulk(
    session: AsyncSession,
    repository_id: str,
    node_ids: list[str],
    *,
    edge_types: list[str] | None = None,
    exclude_spec: Any = None,
) -> dict[str, dict[str, int]]:
    """Return ``node_id -> {in_degree, out_degree}`` for many nodes at once.

    Three queries total instead of three per node (existence, then one grouped
    count per direction). Callers that need degrees for a set of files were
    otherwise forced into an N+1.

    ``edge_types`` and ``exclude_spec`` narrow the count exactly as they do in
    :func:`get_node_degree_counts`. The two must stay in step: they are the
    single and bulk halves of one question, and both feed ``file_signals``.

    A node absent from the graph is absent from the result, mirroring
    ``get_graph_node`` returning ``None``: consumers distinguish "not a graph
    node" (no entry) from "a node with no edges" (``{0, 0}``), and collapsing
    the two would report isolated files as un-analyzed.
    """
    if not node_ids:
        return {}
    # Batched like ``get_graph_nodes_by_ids`` above: SQLITE_MAX_VARIABLE_NUMBER
    # is 999 on SQLite < 3.32, and the caller's input is unbounded by design (a
    # ``module:`` target expands to every file in the module).
    unique_ids = list(dict.fromkeys(node_ids))
    counts: dict[str, dict[str, int]] = {}
    for i in range(0, len(unique_ids), _BATCH_SIZE):
        existing = await session.execute(
            select(GraphNode.node_id).where(
                GraphNode.repository_id == repository_id,
                GraphNode.node_id.in_(unique_ids[i : i + _BATCH_SIZE]),
            )
        )
        for node_id in existing.scalars().all():
            counts[node_id] = {"in_degree": 0, "out_degree": 0}
    if not counts:
        return {}
    present = list(counts)
    if exclude_spec:
        return await _count_bulk_degrees_excluding(
            session, repository_id, present, counts, edge_types, exclude_spec
        )
    for column, key in (
        (GraphEdge.target_node_id, "in_degree"),
        (GraphEdge.source_node_id, "out_degree"),
    ):
        for i in range(0, len(present), _BATCH_SIZE):
            q = select(column, func.count()).where(
                GraphEdge.repository_id == repository_id,
                column.in_(present[i : i + _BATCH_SIZE]),
            )
            if edge_types:
                q = q.where(GraphEdge.edge_type.in_(edge_types))
            rows = await session.execute(q.group_by(column))
            for node_id, count in rows.all():
                counts[node_id][key] = count or 0
    return counts
