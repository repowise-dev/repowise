"""A Python ``__init__``'s callers include the calls constructing its class.

``Foo(...)`` resolves to the class node by design (jedi names the class), so
the constructor's own in-edges hold only ``super().__init__``. get_context
folds the class's call in-edges in after the direct callers, as
``via: "constructs Foo"``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from repowise.core.persistence.models import GraphEdge, GraphNode, Repository

_NOW = datetime(2026, 3, 19, 12, 0, 0, tzinfo=UTC)

CLS = "awscli/formatter.py::OutputStreamFactory"
INIT = f"{CLS}::__init__"
MAKER = "awscli/clidriver.py::CLIOperationCaller::__init__"
SUB = "awscli/custom.py::Child::__init__"


async def _seed(session, *, direct: bool = True) -> None:
    repo = (await session.execute(select(Repository))).scalars().first()

    def node(node_id: str, kind: str) -> None:
        session.add(
            GraphNode(
                id=f"ctor_{node_id}",
                repository_id=repo.id,
                node_id=node_id,
                node_type="symbol",
                name=node_id.split("::")[-1],
                file_path=node_id.split("::")[0],
                kind=kind,
                language="python",
                start_line=1,
                end_line=5,
                created_at=_NOW,
            )
        )

    def edge(source: str, target: str, edge_type: str = "calls", confidence: float = 0.9) -> None:
        session.add(
            GraphEdge(
                id=f"ctor_{source}_{target}_{edge_type}",
                repository_id=repo.id,
                source_node_id=source,
                target_node_id=target,
                edge_type=edge_type,
                confidence=confidence,
                created_at=_NOW,
            )
        )

    node(CLS, "class")
    for sym in (INIT, MAKER, SUB):
        node(sym, "method")
    if direct:
        edge(SUB, INIT)
    edge(MAKER, CLS, confidence=0.95)
    # Below the floor, and a type mention: neither constructs it.
    edge("awscli/noise.py::guess", CLS, confidence=0.5)
    edge("awscli/types.py::hint", CLS, "references")
    await session.flush()


async def _ctx(target: str) -> dict:
    from repowise.server.mcp_server import get_context

    result = await get_context([target], include=["callers"], compact=False)
    return result["targets"][target]


@pytest.mark.asyncio
async def test_constructor_callers_follow_the_direct_ones(setup_mcp, session):
    await _seed(session)

    callers = (await _ctx(INIT))["callers"]

    assert [(c["symbol_id"], c.get("via")) for c in callers] == [
        (SUB, None),
        (MAKER, "constructs OutputStreamFactory"),
    ]
    assert callers[1]["target"] == CLS


@pytest.mark.asyncio
async def test_constructor_callers_alone_still_fill_callers(setup_mcp, session):
    await _seed(session, direct=False)

    t = await _ctx(INIT)

    assert [(c["symbol_id"], c["via"]) for c in t["callers"]] == [
        (MAKER, "constructs OutputStreamFactory")
    ]
    assert "_call_graph_note" not in t


@pytest.mark.asyncio
async def test_a_cut_list_says_construction_rows_follow_the_direct_ones(
    setup_mcp, session, monkeypatch
):
    from repowise.server.mcp_server.tool_context import call_graph

    await _seed(session)
    monkeypatch.setattr(call_graph, "_SYMBOL_NEIGHBOR_LIMIT", 1)

    t = await _ctx(INIT)

    assert [c["symbol_id"] for c in t["callers"]] == [SUB]
    assert (
        "1 of 2 callers: direct callers by confidence, then those constructing its class "
        "(via: constructs OutputStreamFactory)" in t["_callers_note"]
    )


@pytest.mark.asyncio
async def test_the_class_itself_keeps_its_own_callers(setup_mcp, session):
    await _seed(session)

    callers = (await _ctx(CLS))["callers"]

    assert [c["symbol_id"] for c in callers] == [MAKER]
    assert callers[0].get("via") != "constructs OutputStreamFactory"
