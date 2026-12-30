"""``crud.construction_edges``: a Python ``__init__`` is called by whatever constructs its class."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from repowise.core.persistence.crud import construction_edges
from repowise.core.persistence.crud.analysis.performance import _callers_of
from repowise.core.persistence.models import GraphEdge, GraphNode
from tests.unit.persistence.helpers import insert_repo

NOW = datetime(2026, 12, 6, tzinfo=UTC)
CLS = "pkg/fmt.py::Factory"
INIT = f"{CLS}::__init__"
MAKER = "pkg/cli.py::Caller::__init__"
SUB = "pkg/sub.py::Sub::__init__"


def _seed(session, repo_id: str) -> None:
    def node(node_id: str, kind: str) -> GraphNode:
        return GraphNode(
            repository_id=repo_id, node_id=node_id, node_type="symbol", kind=kind,
            name=node_id.rsplit("::", 1)[-1], file_path=node_id.split("::")[0],
            language="python", created_at=NOW,
        )

    def edge(source: str, target: str, edge_type: str = "calls", conf: float = 0.9) -> GraphEdge:
        return GraphEdge(
            repository_id=repo_id, source_node_id=source, target_node_id=target,
            edge_type=edge_type, confidence=conf, created_at=NOW,
        )

    session.add_all(
        [
            node(CLS, "class"),
            node(INIT, "method"),
            # A function named like a class owner: its calls construct nothing.
            node("pkg/f.py::make", "function"),
            edge(SUB, INIT),
            edge(MAKER, CLS, conf=0.95),
            edge(SUB, CLS),
            edge(INIT, CLS),
            # A name-only guess below the floor constructs nothing.
            edge("pkg/n.py::guess", CLS, conf=0.5),
            edge("pkg/t.py::hint", CLS, "references"),
            edge("pkg/x.py::g", "pkg/f.py::make"),
        ]
    )


async def test_constructions_fold_into_an_init_and_say_which(async_session) -> None:
    repo = await insert_repo(async_session)
    _seed(async_session, repo.id)
    await async_session.flush()

    found = await construction_edges(
        async_session, repo.id, [INIT, CLS, "pkg/f.py::make::__init__", "pkg/a.ts::A::__init__"]
    )
    # Calls only, most confident first, never the constructor itself.
    assert {k: [e.source_node_id for e in v] for k, v in found.items()} == {INIT: [MAKER, SUB]}

    constructs: dict[str, set[str]] = {}
    callers = await _callers_of(async_session, repo.id, [INIT, CLS], constructs)
    # Direct callers first; a caller that also constructs it is listed once, as direct.
    assert callers[INIT] == [SUB, MAKER]
    assert constructs == {INIT: {MAKER}}
    # The class keeps its own in-edges, nothing folded.
    assert set(callers[CLS]) == {MAKER, INIT, SUB, "pkg/t.py::hint", "pkg/n.py::guess"}


async def test_a_caller_is_guessed_only_when_no_link_of_it_is_known(async_session) -> None:
    repo = await insert_repo(async_session)
    _seed(async_session, repo.id)
    await async_session.flush()
    edges = (await async_session.execute(select(GraphEdge))).scalars().all()
    for edge in edges:
        if edge.target_node_id == INIT or edge.source_node_id == MAKER:
            edge.resolution_origin = "receiver_global"
    await async_session.flush()

    guessed: dict[str, set[str]] = {}
    await _callers_of(async_session, repo.id, [INIT, CLS], {}, guessed)
    # SUB's call of the constructor is a guess, but its construction of the class is known.
    assert guessed == {INIT: {MAKER}, CLS: {MAKER}}


async def test_a_swift_init_is_called_by_what_constructs_its_type(async_session) -> None:
    repo = await insert_repo(async_session)
    kinds = {"a.swift::A": "class", "a.swift::A::init#1": "method", "b.swift::go": "function"}
    async_session.add_all(
        GraphNode(
            repository_id=repo.id, node_id=node_id, node_type="symbol", kind=kind,
            name=node_id.rsplit("::", 1)[-1], file_path=node_id.split("::")[0],
            language="swift", created_at=NOW,
        )
        for node_id, kind in kinds.items()
    )
    async_session.add(
        GraphEdge(
            repository_id=repo.id, source_node_id="b.swift::go", target_node_id="a.swift::A",
            edge_type="calls", confidence=0.93, created_at=NOW,
        )
    )
    await async_session.flush()
    found = await construction_edges(async_session, repo.id, ["a.swift::A::init#1", "a.go::A::init"])
    assert {k: [e.source_node_id for e in v] for k, v in found.items()} == {
        "a.swift::A::init#1": ["b.swift::go"]
    }
