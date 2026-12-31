"""graph_edges.heritage: persisted, rehydrated, and kept uncuttable in break_cycle."""

from __future__ import annotations

from repowise.core.analysis.health.refactoring.break_cycle import (
    _greedy_mfas,
    _uncuttable_edges,
)
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.persistence.crud import (
    batch_upsert_graph_edges,
    batch_upsert_graph_nodes,
    get_all_graph_edges,
    get_all_graph_nodes,
)
from tests.unit.persistence.helpers import insert_repo


async def test_heritage_type_use_round_trips_rehydrates_and_stays_uncuttable(async_session) -> None:
    repo = await insert_repo(async_session)
    await batch_upsert_graph_nodes(
        async_session,
        repo.id,
        [
            {"node_id": "Sub.java", "node_type": "file", "language": "java"},
            {"node_id": "Base.java", "node_type": "file", "language": "java"},
        ],
    )
    await batch_upsert_graph_edges(
        async_session,
        repo.id,
        [
            {
                "source_node_id": "Sub.java",
                "target_node_id": "Base.java",
                "edge_type": "type_use",
                "heritage": True,
            },
            {
                "source_node_id": "Base.java",
                "target_node_id": "Sub.java",
                "edge_type": "imports",
            },
        ],
    )
    await async_session.commit()

    edges = await get_all_graph_edges(async_session, repo.id)
    marks = {(e["source_node_id"], e["target_node_id"]): e["heritage"] for e in edges}
    assert marks[("Sub.java", "Base.java")] is True
    assert marks[("Base.java", "Sub.java")] is False

    rehydrated = GraphBuilder.from_persisted(
        await get_all_graph_nodes(async_session, repo.id), edges
    )
    g = rehydrated.graph()
    assert g["Sub.java"]["Base.java"]["heritage"] is True
    assert "heritage" not in g["Base.java"]["Sub.java"]

    members = ("Base.java", "Sub.java")
    cycle_edges = [("Sub.java", "Base.java"), ("Base.java", "Sub.java")]
    uncuttable = _uncuttable_edges(g, members, cycle_edges)
    assert ("Sub.java", "Base.java") in uncuttable
    assert _greedy_mfas(members, cycle_edges, uncuttable=uncuttable) == [
        ("Base.java", "Sub.java")
    ]

    # Updating heritage to False clears the flag on rehydration.
    await batch_upsert_graph_edges(
        async_session,
        repo.id,
        [
            {
                "source_node_id": "Sub.java",
                "target_node_id": "Base.java",
                "edge_type": "type_use",
                "heritage": False,
            }
        ],
    )
    await async_session.commit()
    reloaded = GraphBuilder.from_persisted(
        await get_all_graph_nodes(async_session, repo.id),
        await get_all_graph_edges(async_session, repo.id),
    )
    assert "heritage" not in reloaded.graph()["Sub.java"]["Base.java"]


def test_incremental_edge_path_carries_heritage() -> None:
    """The incremental writer emits the same row as the full one, ``heritage`` included."""
    from types import SimpleNamespace

    from repowise.core.pipeline.persist import _changed_file_edges, _edge_row

    builder = GraphBuilder()
    graph = builder.graph()
    graph.add_node("Sub.java", node_type="file")
    graph.add_node("Base.java", node_type="file")
    graph.add_edge("Sub.java", "Base.java", edge_type="type_use", heritage=True)
    parsed = [SimpleNamespace(file_info=SimpleNamespace(path="Sub.java"))]

    _, rows = _changed_file_edges(builder, parsed, ["Sub.java"])
    assert rows == [_edge_row("Sub.java", "Base.java", graph["Sub.java"]["Base.java"])]
    assert rows[0]["heritage"] is True
