"""One cached code graph behind the REST and MCP path and neighbourhood views.

The REST ``/path`` endpoint built its own graph with no exclude rules, so an
excluded file could be a hop there while ``get_dependency_path`` never routed
through it. Both now read ``load_code_graph``, kept per index state.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import event, update

from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphEdge, GraphNode, Repository
from repowise.server.services import graph_views
from tests.unit.server.conftest import create_test_repo

_A = "src/a.py"
_B = "src/b.py"  # the short route's middle hop, excluded below
_C = "src/c.py"
_D = "src/d.py"
_E = "src/e.py"


async def _seed(session_factory, repo_id: str) -> None:
    """a -> b -> c (short) and a -> d -> e -> c (long); a is the entry point."""
    async with get_session(session_factory) as session:
        for node_id in (_A, _B, _C, _D, _E):
            session.add(
                GraphNode(
                    repository_id=repo_id,
                    node_id=node_id,
                    node_type="file",
                    language="python",
                    pagerank=0.1,
                    is_entry_point=node_id == _A,
                )
            )
        for src, tgt in ((_A, _B), (_B, _C), (_A, _D), (_D, _E), (_E, _C)):
            session.add(
                GraphEdge(
                    repository_id=repo_id,
                    source_node_id=src,
                    target_node_id=tgt,
                    imported_names_json="[]",
                    edge_type="imports",
                )
            )


async def _repo(client: AsyncClient, app, tmp_path: Path, exclude: str | None) -> dict:
    repo = await create_test_repo(client, tmp_path)
    if exclude is not None:
        rw = tmp_path / "test-repo" / ".repowise"
        rw.mkdir()
        (rw / "config.yaml").write_text(f"exclude_patterns:\n  - {exclude}\n", encoding="utf-8")
    await _seed(app.state.session_factory, repo["id"])
    return repo


def _count_builds(monkeypatch) -> list[str]:
    calls: list[str] = []
    real = graph_views._build_code_graph

    async def counting(session, repo_id, exclude_spec):
        calls.append(repo_id)
        return await real(session, repo_id, exclude_spec)

    monkeypatch.setattr(graph_views, "_build_code_graph", counting)
    return calls


@pytest.mark.asyncio
async def test_rest_path_never_routes_through_an_excluded_file(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=_B)

    resp = await client.get(f"/api/graph/{repo['id']}/path", params={"from": _A, "to": _C})

    assert resp.status_code == 200
    assert resp.json()["path"] == [_A, _D, _E, _C]


@pytest.mark.asyncio
async def test_rest_path_without_exclude_rules_takes_the_short_route(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)

    resp = await client.get(f"/api/graph/{repo['id']}/path", params={"from": _A, "to": _C})

    assert resp.json()["path"] == [_A, _B, _C]


@pytest.mark.asyncio
async def test_an_excluded_file_is_not_an_ego_neighbour(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=_B)

    resp = await client.get(f"/api/graph/{repo['id']}/ego", params={"node_id": _A, "hops": 1})

    assert resp.status_code == 200
    body = resp.json()
    assert {n["node_id"] for n in body["nodes"]} == {_A, _D}
    assert body["outbound_count"] == 1


@pytest.mark.asyncio
async def test_an_excluded_ego_centre_is_not_found(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=_B)

    resp = await client.get(f"/api/graph/{repo['id']}/ego", params={"node_id": _B})

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_entry_point_reach_skips_an_excluded_file(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=_B)

    resp = await client.get(f"/api/graph/{repo['id']}/entry-points")

    assert resp.status_code == 200
    body = resp.json()
    assert {n["node_id"] for n in body["nodes"]} == {_A, _C, _D, _E}
    assert all(_B not in (link["source"], link["target"]) for link in body["links"])


@pytest.mark.asyncio
async def test_repeat_requests_at_one_index_state_load_the_graph_once(
    client: AsyncClient, app, tmp_path: Path, monkeypatch
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    builds = _count_builds(monkeypatch)
    url = f"/api/graph/{repo['id']}/path"

    await client.get(url, params={"from": _A, "to": _C})
    # /ego reads the same graph, so it is a hit too.
    await client.get(f"/api/graph/{repo['id']}/ego", params={"node_id": _A})

    edge_reads: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        if "FROM graph_edges" in statement:
            edge_reads.append(statement)

    engine = app.state.engine.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        resp = await client.get(url, params={"from": _A, "to": _C})
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert resp.json()["path"] == [_A, _B, _C]
    assert builds == [repo["id"]]
    assert edge_reads == [], "a cached graph read the edge table again"


@pytest.mark.asyncio
async def test_a_new_index_state_reloads_the_graph(
    client: AsyncClient, app, tmp_path: Path, monkeypatch
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    builds = _count_builds(monkeypatch)
    url = f"/api/graph/{repo['id']}/path"

    assert (await client.get(url, params={"from": _A, "to": _C})).json()["path"] == [_A, _B, _C]

    # An index run drops the b -> c edge and moves the stamp.
    async with get_session(app.state.session_factory) as session:
        await session.execute(
            GraphEdge.__table__.delete().where(
                GraphEdge.repository_id == repo["id"],
                GraphEdge.source_node_id == _B,
            )
        )
        await session.execute(
            update(Repository).where(Repository.id == repo["id"]).values(head_commit="f" * 40)
        )

    resp = await client.get(url, params={"from": _A, "to": _C})

    assert resp.json()["path"] == [_A, _D, _E, _C]
    assert len(builds) == 2


@pytest.mark.asyncio
async def test_a_second_exclude_spec_replaces_the_repository_graph(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    from repowise.core.exclusion import build_exclude_spec

    repo = await _repo(client, app, tmp_path, exclude="unrelated/**")
    spec = build_exclude_spec(tmp_path / "test-repo")
    assert spec is not None

    async with get_session(app.state.session_factory) as session:
        await graph_views.load_code_graph(session, repo["id"], spec)
        narrowed = await graph_views.load_code_graph(session, repo["id"], None)

    kept = [k for k in graph_views._code_graphs._entries if k[1] == repo["id"]]
    assert len(kept) == 1
    assert graph_views._code_graphs.get(kept[0]) is narrowed
    assert graph_views._code_graphs.weight == len(narrowed.nodes) + len(narrowed.edges)


@pytest.mark.asyncio
async def test_graphs_past_the_row_budget_leave_the_least_recently_used_repository(
    client: AsyncClient, app, tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    first = await _repo(client, app, tmp_path / "one", exclude=None)
    second = await _repo(client, app, tmp_path / "two", exclude=None)
    # Each seeded graph is 5 nodes + 5 edges; the budget fits one.
    monkeypatch.setattr(graph_views._code_graphs, "_budget", 15)

    async with get_session(app.state.session_factory) as session:
        await graph_views.load_code_graph(session, first["id"], None)
        await graph_views.load_code_graph(session, second["id"], None)

    assert [k[1] for k in graph_views._code_graphs._entries] == [second["id"]]
    assert graph_views._code_graphs.weight == 10


@pytest.mark.asyncio
async def test_a_cold_burst_of_requests_builds_the_graph_once(
    client: AsyncClient, app, tmp_path: Path, monkeypatch
) -> None:
    import asyncio

    repo = await _repo(client, app, tmp_path, exclude=None)
    builds = _count_builds(monkeypatch)

    async def load():
        async with get_session(app.state.session_factory) as session:
            return await graph_views.load_code_graph(session, repo["id"], None)

    graphs = await asyncio.gather(*(load() for _ in range(4)))

    assert builds == [repo["id"]]
    assert all(g is graphs[0] for g in graphs)


def _call(repo_id: str, src: str, tgt: str, origin: str) -> GraphEdge:
    return GraphEdge(
        repository_id=repo_id,
        source_node_id=src,
        target_node_id=tgt,
        imported_names_json="[]",
        edge_type="calls",
        resolution_origin=origin,
    )


async def _path(client: AsyncClient, repo: dict, src: str, tgt: str) -> dict:
    resp = await client.get(f"/api/graph/{repo['id']}/path", params={"from": src, "to": tgt})
    assert resp.status_code == 200
    return resp.json()


@pytest.mark.asyncio
async def test_a_path_names_its_guessed_call(client: AsyncClient, app, tmp_path: Path) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    async with get_session(app.state.session_factory) as session:
        session.add(_call(repo["id"], _C, _A, "receiver_global"))

    body = await _path(client, repo, _C, _B)

    assert body["path"] == [_C, _A, _B]
    assert body["guessed_hops"] == [0]
    assert f"{_C} -> {_A}" in body["explanation"]
    assert f"{_A} -> {_B}" not in body["explanation"]


@pytest.mark.asyncio
async def test_a_call_that_carries_no_claim_is_no_hop(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    async with get_session(app.state.session_factory) as session:
        for name in ("web/x.ts", "web/y.ts"):
            session.add(
                GraphNode(
                    repository_id=repo["id"], node_id=name, node_type="file", language="typescript"
                )
            )
        session.add(_call(repo["id"], "web/x.ts", "web/y.ts", "global_unique"))

    assert (await _path(client, repo, "web/x.ts", "web/y.ts"))["path"] == []
    ego = await client.get(f"/api/graph/{repo['id']}/ego", params={"node_id": "web/x.ts"})
    assert ego.json()["links"] == []


@pytest.mark.asyncio
async def test_a_guessed_way_back_says_so(client: AsyncClient, app, tmp_path: Path) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    async with get_session(app.state.session_factory) as session:
        session.add(
            GraphNode(
                repository_id=repo["id"], node_id="src/f.py", node_type="file", language="python"
            )
        )
        session.add(
            GraphNode(
                repository_id=repo["id"], node_id="src/g.py", node_type="file", language="python"
            )
        )
        session.add(_call(repo["id"], "src/g.py", "src/f.py", "receiver_global"))

    context = (await _path(client, repo, "src/f.py", "src/g.py"))["visual_context"]

    assert context["reverse_path"]["path"] == ["src/g.py", "src/f.py"]
    guess = "Guessed, matched by name with no import or scope to confirm it: src/g.py -> src/f.py"
    assert guess in context["reverse_path"]["note"]
    assert guess in context["suggestion"]


@pytest.mark.asyncio
async def test_an_equally_short_known_path_wins_over_a_guess(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await _repo(client, app, tmp_path, exclude=None)
    async with get_session(app.state.session_factory) as session:
        for middle in ("src/0.py", "src/z.py"):  # before and after the known route's _B
            session.add(
                GraphNode(
                    repository_id=repo["id"], node_id=middle, node_type="file", language="python"
                )
            )
            session.add(_call(repo["id"], _A, middle, "receiver_global"))
            session.add(_call(repo["id"], middle, _C, "same_file"))

    body = await _path(client, repo, _A, _C)

    assert body["path"] == [_A, _B, _C]
    assert "guessed_hops" not in body


@pytest.mark.parametrize("guess_last", [True, False])
def test_an_arc_keeps_its_known_link_beside_a_guess(guess_last: bool) -> None:
    rows = [
        GraphEdge(source_node_id=_A, target_node_id=_B, edge_type="imports"),
        _call("r", _A, _B, "receiver_global"),
    ]
    graph = graph_views.link_graph([_A, _B], rows if guess_last else rows[::-1])

    assert graph[_A][_B] == {"edge_type": "imports", "guess": False}
