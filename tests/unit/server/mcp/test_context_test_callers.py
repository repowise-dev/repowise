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
        "Showing 6 of 13 callers: those outside tests by confidence, tests last (12 in all)."
    )


@pytest.mark.asyncio
async def test_a_caller_the_cap_had_cut_takes_the_room_of_a_test(setup_mcp, session, monkeypatch):
    from repowise.server.mcp_server.tool_context import call_graph

    monkeypatch.setattr(call_graph, "_SYMBOL_NEIGHBOR_LIMIT", 13)
    example = "examples/quickstart.py::run"
    reply = await _callers(session, [*_tests(12), VIEW, example])

    assert [c["symbol_id"] for c in reply["callers"]] == [VIEW, example, *_tests(5)]


@pytest.mark.asyncio
async def test_a_note_never_says_tests_follow_when_none_is_listed(setup_mcp, session, monkeypatch):
    from repowise.server.mcp_server.tool_context import call_graph

    monkeypatch.setattr(call_graph, "_SYMBOL_NEIGHBOR_LIMIT", 13)
    examples = [f"examples/ex_{i:02}.py::run" for i in range(13)]
    reply = await _callers(session, [VIEW, *_tests(12), *examples])

    rows = [c["symbol_id"] for c in reply["callers"]]
    assert rows == [VIEW, *examples[:12]]
    assert reply["_callers_note"].startswith(
        "Showing 13 of 26 callers: those outside tests by confidence, "
        "12 callers in tests not shown."
    )


@pytest.mark.asyncio
async def test_callers_of_a_wrapper_follow_only_from_outside_tests(setup_mcp, session):
    # Both wrappers forward to the class and share its name in part, one is a test helper.
    helper, factory = "tests/zz_helpers.py::make_store", "app/factory.py::make_store"
    repo = (await session.execute(select(Repository))).scalars().first()
    for caller, wrapper in (
        ("tests/a.py::uses", helper),
        ("tests/b.py::boots", factory),
        ("app/main.py::boot", factory),
        ("app/seed.py::fill", helper),
    ):
        session.add(
            GraphEdge(
                id=f"tc_{caller}",
                repository_id=repo.id,
                source_node_id=caller,
                target_node_id=wrapper,
                edge_type="calls",
                confidence=0.9,
                created_at=_NOW,
            )
        )
    reply = await _callers(session, [*_tests(12), helper, factory])

    rows = [(c["symbol_id"], c.get("via_wrapper")) for c in reply["callers"]]
    assert rows == [
        (factory, None),
        *((t, None) for t in _tests(5)),
        ("app/seed.py::fill", helper),
        ("app/main.py::boot", factory),
    ]
    note = reply["_callers_note"]
    assert note.startswith("Showing 6 of 14 callers: ") and "tests last (13 in all)" in note
    assert note.endswith(
        "Rows added after them, through a wrapper (via_wrapper): 2. "
        "Callers of a wrapper, in tests, not shown: 2."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("sources", [_tests(12), [*_tests(10), VIEW]])
async def test_tests_alone_or_a_few_of_them_are_all_listed(setup_mcp, session, sources):
    reply = await _callers(session, sources)

    assert [c["symbol_id"] for c in reply["callers"]] == sources
    assert not {"callers_total", "callers_in_tests", "_callers_note"} & reply.keys()


@pytest.mark.asyncio
async def test_a_guessed_call_is_marked_at_both_ends_and_counted_per_file(setup_mcp, session):
    from repowise.server.mcp_server import get_context

    await _callers(session, [VIEW, "app/jobs.py::sync"])
    edges = (
        await session.execute(select(GraphEdge).where(GraphEdge.target_node_id == STORE))
    ).scalars()
    for edge in edges:
        known = edge.source_node_id == VIEW
        edge.resolution_origin = "import_scoped" if known else "receiver_typed_global"
    await session.flush()

    async def rows(target: str, side: str) -> list[dict]:
        reply = await get_context([target], include=[side], compact=False)
        return reply["targets"][target][side]

    marked = {c["symbol_id"]: c.get("guess") for c in await rows(STORE, "callers")}
    assert marked == {VIEW: None, "app/jobs.py::sync": True}
    assert [c.get("guess") for c in await rows("app/jobs.py::sync", "callees")] == [True]
    assert [c.get("guess") for c in await rows(VIEW, "callees")] == [None]
