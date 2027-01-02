"""A failed statement of one step leaves the rest of the write whole, on Postgres too.

Postgres refuses every statement after a failed one until the transaction goes back to a
savepoint. SQLite does not, so the session here is made to.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace

import networkx as nx
import pytest
from sqlalchemy import event, func, select, text

from repowise.core.persistence.models import GraphNode, WikiSymbol
from repowise.core.pipeline.incremental import health, prune_deleted_files
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_persist_prune import KEPT, STALE, _paths, _seed


@contextmanager
def _fails_like_postgres(engine, statement: str) -> Iterator[None]:
    """Fail the first statement that starts with *statement*, then all until a rollback."""
    state = {"armed": True, "aborted": False}

    def before(_conn, _cursor, sql, *_rest) -> None:
        if sql.startswith("ROLLBACK TO SAVEPOINT"):
            state["aborted"] = False
        elif state["aborted"]:
            raise RuntimeError("current transaction is aborted")
        elif state["armed"] and " ".join(sql.split()).startswith(statement):
            state.update(armed=False, aborted=True)
            raise RuntimeError("the statement failed")

    event.listen(engine.sync_engine, "before_cursor_execute", before)
    try:
        yield
        assert not state["armed"], "the statement never ran"
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", before)


async def _prune(session, repo_id: str, repo_path) -> list[str]:
    graph = nx.DiGraph()
    graph.add_node(KEPT, node_type="file")
    skipped: list[str] = []
    await prune_deleted_files(
        session,
        repo_id,
        repo_path,
        SimpleNamespace(graph=lambda: graph),
        {KEPT},
        health_report=None,
        skip=lambda step, exc: skipped.append(f"{step}: {exc}"),
        log=lambda _message: None,
        degraded=None,
        timings=None,
    )
    return skipped


async def test_a_failed_delete_undoes_its_prune_and_nothing_else(
    async_engine, async_session, tmp_path
) -> None:
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    with _fails_like_postgres(async_engine, "DELETE FROM wiki_symbols"):
        skipped = await _prune(async_session, repo.id, tmp_path)
        await async_session.commit()

    assert skipped == ["Deleted-file prune: the statement failed"]
    # The graph rows went before the symbols: back with them, for the next update to prune.
    assert STALE in await _paths(async_session, GraphNode, GraphNode.node_id, repo.id)
    assert STALE in await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id)

    assert await _prune(async_session, repo.id, tmp_path) == []
    assert STALE not in await _paths(async_session, GraphNode, GraphNode.node_id, repo.id)
    assert STALE not in await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id)


async def test_a_failed_synthetic_prune_keeps_the_file_prune(
    async_engine, async_session, tmp_path, monkeypatch
) -> None:
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    async def fails(session, *_args) -> None:
        await session.execute(text("SELECT 1 AS broken"))

    monkeypatch.setattr("repowise.core.pipeline.persist.prune_absent_synthetic_nodes", fails)
    with _fails_like_postgres(async_engine, "SELECT 1 AS broken"):
        skipped = await _prune(async_session, repo.id, tmp_path)
        await async_session.commit()

    assert skipped == ["Synthetic graph node prune: the statement failed"]
    assert STALE not in await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id)


@pytest.mark.parametrize("blamed", [set(), {KEPT}], ids=["", "blame"])
async def test_a_failed_history_read_keeps_the_health_write(
    async_engine, async_session, tmp_path, monkeypatch, blamed
) -> None:
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    async def fails(session, *_args, **_kwargs) -> None:
        await session.execute(text("SELECT 1 AS broken"))

    monkeypatch.setattr(health, "refresh_unchanged_history", fails)
    report = SimpleNamespace(function_blame_rows=[], function_blame_files=blamed)
    with _fails_like_postgres(async_engine, "SELECT 1 AS broken"):
        await health._settle_history(async_session, repo.id, report, [KEPT], tmp_path, None)
        # What the health write does next still runs.
        assert await async_session.scalar(select(func.count()).select_from(WikiSymbol))
        await async_session.commit()
