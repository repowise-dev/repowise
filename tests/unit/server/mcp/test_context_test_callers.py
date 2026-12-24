"""Test callers are counted, not all listed, where production code calls the symbol too."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import GraphEdge, GraphNode, Repository

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)

STORE = "app/store.py::Store"
VIEW = "app/views.py::save_user"


async def _callers(session, sources: list[str]) -> dict:
    from repowise.server.mcp_server import get_context

    repo = (await session.execute(select(Repository))).scalars().first()
    for node_id in (STORE, *sources):
        file, name = node_id.split("::")
        session.add(
            GraphNode(
                id=f"tc_{node_id}",
                repository_id=repo.id,
                node_id=node_id,
                node_type="symbol",
                name=name,
                file_path=file,
                kind="class" if node_id == STORE else "function",
                language="python",
                start_line=1,
                end_line=5,
                created_at=_NOW,
            )
        )
    for i, source in enumerate(sources):
        session.add(
            GraphEdge(
                id=f"tc_{source}",
                repository_id=repo.id,
                source_node_id=source,
                target_node_id=STORE,
                edge_type="calls",
                # Tests first by confidence, so only the origin puts them last.
                confidence=0.95 - i / 1000,
                created_at=_NOW,
            )
        )
    await session.flush()
    result = await get_context([STORE], include=["callers"], compact=False)
    return result["targets"][STORE]


def _tests(count: int) -> list[str]:
    return [f"tests/test_store.py::test_{i:02}" for i in range(count)]


@pytest.mark.asyncio
async def test_many_test_callers_become_a_count_beside_production_ones(setup_mcp, session):
    reply = await _callers(session, [*_tests(12), VIEW])

    assert [c["symbol_id"] for c in reply["callers"]] == [VIEW, *_tests(5)]
    assert (reply["callers_total"], reply["callers_in_tests"]) == (13, 12)
    assert reply["_callers_note"].startswith(
        "Showing 6 of 13 callers: those outside tests by confidence, then 5 of the 12 in tests."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", [_tests(12), [*_tests(10), VIEW]])
async def test_tests_alone_or_a_few_of_them_are_all_listed(setup_mcp, session, sources):
    reply = await _callers(session, sources)

    assert [c["symbol_id"] for c in reply["callers"]] == sources
    assert not {"callers_total", "callers_in_tests", "_callers_note"} & reply.keys()
