"""The repository's file-to-file edges, read once per index state.

The graph views (the zoom map's file view, the community super-graph, the
file graph export) draw arrows between files only, yet each of them used to
read every edge of the repository on every request and drop the rest in
Python. On a 7,900-file repository that is ~380k rows, three quarters of them
symbol edges (``calls``, ``defines``, ``has_method``) that can never join two
files. Read in SQL with both ends tested as file nodes, the file layer is
~80k rows; it only changes when an index run rewrites the graph, so it is kept
per index state like the other graph read models
(:class:`~repowise.core.persistence.index_cache.IndexStampCache`).

Live signals (dead code, decisions, docs) are not part of it: every caller
still reads those per request, so dismissing a finding shows at once.
"""

from __future__ import annotations

import asyncio

from sqlalchemy import Row, exists, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from repowise.core.persistence.index_cache import IndexStampCache
from repowise.core.persistence.models import GraphEdge, GraphNode

__all__ = ["FILE_EDGE_COLUMNS", "clear_file_edge_cache", "load_file_edges"]

#: The columns the graph views read off a file edge. ``imported_names_json``
#: and ``id`` are for the export's link payload.
FILE_EDGE_COLUMNS = (
    GraphEdge.id,
    GraphEdge.source_node_id,
    GraphEdge.target_node_id,
    GraphEdge.imported_names_json,
    GraphEdge.edge_type,
    GraphEdge.confidence,
)

# One entry per repository at its current index state (a workspace serves a
# few repositories from one process); an older state is dropped on rebuild.
# Bounded by rows too: ~80k on a 7,900-file repository, a few tens of MB. Past
# the budget the least recently used repository goes; the newest always stays.
# A fixed ceiling; make it a setting if a deployment needs more resident.
_ROW_BUDGET = 400_000
_file_edges = IndexStampCache(8, weigh=len, budget=_ROW_BUDGET)
# One read per repository at a time, so a cold burst of page loads reads once.
_locks: dict[str, asyncio.Lock] = {}


def clear_file_edge_cache() -> None:
    _file_edges.clear()
    # A lock is bound to the loop that first waited on it.
    _locks.clear()


def _is_file_node(endpoint: object) -> object:
    node = aliased(GraphNode)
    return exists().where(
        node.repository_id == GraphEdge.repository_id,
        node.node_id == endpoint,
        node.node_type == "file",
    )


async def load_file_edges(session: AsyncSession, repo_id: str) -> tuple[Row, ...]:
    """Every edge of *repo_id* whose two ends are file nodes, any edge type.

    Rows carry :data:`FILE_EDGE_COLUMNS` in the order the table reads them,
    the order the whole-table reads they replace saw; a caller that needs a
    stable order sorts. Shared and cached: callers filter by type and exclude
    rules themselves and must not mutate the result.

    The endpoint tests are correlated ``EXISTS`` probes of the node key, the
    shape :func:`~repowise.server.services.c4_builder.architecture._view_edges`
    measured: two ``IN`` lists can make SQLite drive the read from their cross
    product.
    """
    key = await _file_edges.key(session, repo_id)
    if key in _file_edges:
        return _file_edges.get(key)
    async with _locks.setdefault(repo_id, asyncio.Lock()):
        if key in _file_edges:
            return _file_edges.get(key)
        query = select(*FILE_EDGE_COLUMNS).where(
            GraphEdge.repository_id == repo_id,
            _is_file_node(GraphEdge.source_node_id),
            _is_file_node(GraphEdge.target_node_id),
        )
        rows = tuple((await session.execute(query)).all())
        _file_edges.drop_repo(repo_id)
        return _file_edges.remember(key, rows)
