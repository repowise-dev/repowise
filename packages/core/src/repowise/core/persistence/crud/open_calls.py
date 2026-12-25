"""CRUD for the calls the index could not decide (``open_calls``).

The table holds the packed record of each file's graph node as it is. ``ingestion.open_calls``
alone knows its content: :func:`load_open_calls` puts the records back on file nodes and asks
its reader which calls could run a symbol.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from ...ingestion.open_calls import (
    OPEN_CALLS_ATTR,
    OPEN_CALLS_VERSION,
    OpenCall,
    OpenCalls,
)
from ..models import GraphEdge, GraphNode, OpenCallsRow
from ._shared import _BATCH_SIZE


async def replace_open_calls(session: AsyncSession, repository_id: str, graph: Any) -> int:
    """Make the stored records those of *graph*, and return how many files changed.

    A patched graph carries every file's record, so an update compares them all and
    writes the few that moved. A file whose calls were not read loses its row.
    """
    fresh = {
        path: node[OPEN_CALLS_ATTR]
        for path, node in graph.nodes(data=True)
        if node.get(OPEN_CALLS_ATTR)
    }
    stored = await _records(session, repository_id)
    gone = [path for path, record in stored.items() if fresh.get(path) != record]
    for i in range(0, len(gone), _BATCH_SIZE):
        await session.execute(
            delete(OpenCallsRow).where(
                OpenCallsRow.repository_id == repository_id,
                OpenCallsRow.file_path.in_(gone[i : i + _BATCH_SIZE]),
            )
        )
    rows = [
        {"repository_id": repository_id, "file_path": path, "version": version, "packed": packed}
        for path, (version, packed) in fresh.items()
        if stored.get(path) != (version, packed)
    ]
    for i in range(0, len(rows), _BATCH_SIZE):
        await session.execute(insert(OpenCallsRow), rows[i : i + _BATCH_SIZE])
    return len({*gone, *(row["file_path"] for row in rows)})


async def clear_open_calls(session: AsyncSession, repository_id: str) -> None:
    """Drop every record, so that readers take the repository's calls as not read."""
    await session.execute(delete(OpenCallsRow).where(OpenCallsRow.repository_id == repository_id))


class StoredOpenCalls:
    """The open calls of one stored index."""

    def __init__(self, graph: Any, *, recorded: bool) -> None:
        self._graph = graph
        self._calls = OpenCalls(graph)
        #: Whether the index recorded such calls at all. Without it nothing here is known.
        self.recorded = recorded

    @property
    def unread_files(self) -> frozenset[str]:
        """The indexed files whose calls were not read, or only in part."""
        return self._calls.unread_files

    def reaching(self, node: GraphNode) -> tuple[OpenCall, ...]:
        """The open calls that could run the symbol of *node*."""
        self._graph.add_node(
            node.node_id,
            language=node.language,
            name=node.name,
            parent_name=node.parent_symbol_id,
        )
        return self._calls.reaching(node.node_id)


async def load_open_calls(session: AsyncSession, repository_id: str) -> StoredOpenCalls:
    """Read the repository's open calls. Costs a pass over all of them: keep the result."""
    import networkx as nx

    records = await _records(session, repository_id)
    graph = nx.DiGraph()
    files = await session.execute(
        select(GraphNode.node_id, GraphNode.language, GraphNode.has_error).where(
            GraphNode.repository_id == repository_id,
            GraphNode.node_type == "file",
            # A package from outside is stored as a file too, and has no calls to read.
            GraphNode.language != "external",
        )
    )
    for path, language, has_error in files:
        record = {OPEN_CALLS_ATTR: records[path]} if path in records else {}
        graph.add_node(path, node_type="file", language=language, has_error=has_error, **record)
    overrides = await session.execute(
        select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
            GraphEdge.repository_id == repository_id, GraphEdge.edge_type == "dispatches_to"
        )
    )
    graph.add_edges_from(overrides.tuples(), edge_type="dispatches_to")
    recorded = any(version == OPEN_CALLS_VERSION for version, _ in records.values())
    return StoredOpenCalls(graph, recorded=recorded)


async def _records(session: AsyncSession, repository_id: str) -> dict[str, tuple[int, bytes]]:
    rows = await session.execute(
        select(OpenCallsRow.file_path, OpenCallsRow.version, OpenCallsRow.packed).where(
            OpenCallsRow.repository_id == repository_id
        )
    )
    return {path: (version, packed) for path, version, packed in rows}


__all__ = ["StoredOpenCalls", "clear_open_calls", "load_open_calls", "replace_open_calls"]
