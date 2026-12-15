"""The file-to-file edge layer the graph views share, kept per index state."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphEdge, GraphNode, Repository
from repowise.server.services.file_edges import load_file_edges
from tests.unit.server.conftest import create_test_repo

_A = "src/a.py"
_B = "src/b.py"
_C = "src/c.py"
_FN = "src/b.py::run"


def _edge(repo_id: str, src: str, tgt: str, edge_type: str) -> GraphEdge:
    return GraphEdge(
        repository_id=repo_id,
        source_node_id=src,
        target_node_id=tgt,
        imported_names_json="[]",
        edge_type=edge_type,
    )


async def _seed(session_factory, repo_id: str) -> None:
    async with get_session(session_factory) as session:
        for node_id in (_A, _B, _C):
            session.add(GraphNode(repository_id=repo_id, node_id=node_id, node_type="file"))
        session.add(GraphNode(repository_id=repo_id, node_id=_FN, node_type="function"))
        for src, tgt, edge_type in (
            (_A, _B, "imports"),
            (_B, _C, "co_changes"),
            (_B, _FN, "defines"),
            (_A, _FN, "calls"),
            (_A, "external:requests", "imports"),
        ):
            session.add(_edge(repo_id, src, tgt, edge_type))


async def _load(app, repo_id: str):
    async with get_session(app.state.session_factory) as session:
        return await load_file_edges(session, repo_id)


@pytest.mark.asyncio
async def test_only_edges_between_two_file_nodes_are_read(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await create_test_repo(client, tmp_path)
    await _seed(app.state.session_factory, repo["id"])

    rows = await _load(app, repo["id"])

    assert sorted((r.source_node_id, r.target_node_id, r.edge_type) for r in rows) == [
        (_A, _B, "imports"),
        (_B, _C, "co_changes"),
    ]


@pytest.mark.asyncio
async def test_the_layer_is_read_once_per_index_state(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await create_test_repo(client, tmp_path)
    await _seed(app.state.session_factory, repo["id"])
    first = await _load(app, repo["id"])

    # Rows written without moving the stamp are not seen: the state is the same.
    async with get_session(app.state.session_factory) as session:
        session.add(_edge(repo["id"], _C, _A, "imports"))
    assert await _load(app, repo["id"]) is first

    # An index run moves the stamp, and the next read sees the new graph.
    async with get_session(app.state.session_factory) as session:
        await session.execute(
            update(Repository).where(Repository.id == repo["id"]).values(head_commit="f" * 40)
        )
    rows = await _load(app, repo["id"])
    assert (_C, _A, "imports") in {(r.source_node_id, r.target_node_id, r.edge_type) for r in rows}
