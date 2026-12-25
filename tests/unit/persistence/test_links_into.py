"""``crud.get_links_into`` and ``get_call_edges_into_files`` say how each link was found."""

from __future__ import annotations

from repowise.core.changes.structure import _callers_graph
from repowise.core.persistence.crud import LinkRow, get_call_edges_into_files, get_links_into
from repowise.core.persistence.models import GraphEdge
from tests.unit.persistence.helpers import insert_repo

TARGET = "pkg/sql.py::order_by"
OTHER = "pkg/sql.py::limit"
GUESS = LinkRow("a.py::f", TARGET, "calls", 0.5, "global_unique")
SURE = LinkRow("z.py::g", TARGET, "calls", 0.9, "import_scoped")
OLD = LinkRow("m.py::h", OTHER, "calls", 0.9, None)
HELD = LinkRow("k.py::TABLE", TARGET, "references", 0.9, "import_scoped")


async def _seed(session) -> str:
    repo = await insert_repo(session)
    session.add_all(
        GraphEdge(
            repository_id=repo.id,
            source_node_id=row.source,
            target_node_id=row.target,
            edge_type=row.edge_type,
            confidence=row.confidence,
            resolution_origin=row.origin,
        )
        for row in (GUESS, SURE, OLD, HELD)
    )
    await session.flush()
    return repo.id


async def test_links_into_symbols_most_confident_first(async_session) -> None:
    repo_id = await _seed(async_session)
    assert await get_links_into(async_session, repo_id, [TARGET, OTHER]) == [OLD, SURE, GUESS]
    both = await get_links_into(async_session, repo_id, {TARGET}, ("calls", "references"))
    assert both == [HELD, SURE, GUESS]
    assert await get_links_into(async_session, repo_id, []) == []


async def test_calls_into_a_file_keep_their_origin(async_session) -> None:
    repo_id = await _seed(async_session)
    found = await get_call_edges_into_files(async_session, repo_id, ["pkg/sql.py"])
    assert set(found) == {GUESS, SURE, OLD}
    graph = await _callers_graph(async_session, repo_id, ["pkg/sql.py"])
    assert {(e["source"], e["resolution_origin"]) for e in graph["links"]} == {
        ("a.py::f", "global_unique"),
        ("z.py::g", "import_scoped"),
        ("m.py::h", None),
    }


async def test_calls_into_a_file_are_of_that_file_only(async_session) -> None:
    repo_id = await _seed(async_session)
    near = ("pkg/sql.pyx::order_by", "PKG/sql.py::order_by", "pkg/sql.py", "pkg/sqlxpy::order_by")
    async_session.add_all(
        GraphEdge(
            repository_id=repo_id,
            source_node_id="a.py::f",
            target_node_id=target,
            edge_type="calls",
            confidence=0.5,
        )
        for target in near
    )
    await async_session.flush()
    found = await get_call_edges_into_files(async_session, repo_id, ["pkg/sql.py"])
    assert {row.target for row in found} == {TARGET, OTHER}


async def test_what_a_benchmark_measures_skips_the_calls_no_claim_may_rest_on(async_session) -> None:
    from repowise.core.evidence.compare_history import _callees
    from repowise.core.persistence.crud.analysis.evidence import benchmark_callees

    bench, wrong, right = "web/a.bench.ts::__module__", "web/x.ts::describe", "web/y.ts::sort"
    repo = await insert_repo(async_session)
    async_session.add_all(
        GraphEdge(
            repository_id=repo.id,
            source_node_id=bench,
            target_node_id=target,
            edge_type="calls",
            confidence=0.9,
            resolution_origin=origin,
        )
        for target, origin in ((wrong, "global_unique"), (right, "import_scoped"))
    )
    await async_session.flush()

    assert await benchmark_callees(async_session, repo.id, [bench]) == {bench: [right]}
    assert await _callees(async_session, repo.id, [bench]) == {bench: (right,)}
