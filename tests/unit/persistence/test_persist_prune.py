"""Tests for full-run stale file-scoped row pruning.

A full pipeline result is authoritative for which files exist. When a file
disappears from the latest result (e.g. a directory newly added to
``exclude_patterns``), its previously-persisted rows must be pruned so stale
graph / dead-code / health / git data does not leak into those surfaces.
"""

from __future__ import annotations

from sqlalchemy import select

from repowise.core.persistence.models import (
    CoverageFile,
    DeadCodeFinding,
    GitMetadata,
    GraphEdge,
    GraphMetric,
    GraphNode,
    HealthFileMetric,
    HealthFinding,
    SecurityFinding,
    WikiSymbol,
)
from repowise.core.pipeline.persist import _prune_stale_file_rows
from tests.unit.persistence.helpers import insert_repo

STALE = "tools/debug.js"
KEPT = "src/app.js"


async def _seed(session, repo_id: str) -> None:
    """Seed file-scoped rows for both a stale and a kept file."""
    for path in (STALE, KEPT):
        # graph: one file node + one symbol node owned by the file
        session.add(GraphNode(repository_id=repo_id, node_id=path, node_type="file"))
        session.add(
            GraphNode(
                repository_id=repo_id,
                node_id=f"{path}::main",
                node_type="symbol",
                file_path=path,
            )
        )
        session.add(GraphMetric(repository_id=repo_id, node_id=path))
        session.add(
            WikiSymbol(
                repository_id=repo_id,
                file_path=path,
                symbol_id=f"{path}::main",
                name="main",
                qualified_name="main",
                kind="function",
            )
        )
        session.add(
            SecurityFinding(
                repository_id=repo_id,
                file_path=path,
                kind="hardcoded_secret",
                severity="high",
            )
        )
        session.add(DeadCodeFinding(repository_id=repo_id, kind="unreachable_file", file_path=path))
        session.add(HealthFileMetric(repository_id=repo_id, file_path=path))
        session.add(
            HealthFinding(
                repository_id=repo_id,
                file_path=path,
                biomarker_type="complexity",
                severity="low",
            )
        )
        session.add(
            CoverageFile(
                repository_id=repo_id,
                file_path=path,
                source_format="lcov",
                line_coverage_pct=50.0,
                covered_lines_json="[]",
                total_coverable_lines=10,
            )
        )
        session.add(GitMetadata(repository_id=repo_id, file_path=path))

    # An edge between the two files (references the stale file node).
    session.add(
        GraphEdge(
            repository_id=repo_id,
            source_node_id=KEPT,
            target_node_id=STALE,
            edge_type="imports",
        )
    )
    # An edge that survives (both endpoints kept).
    session.add(
        GraphEdge(
            repository_id=repo_id,
            source_node_id=KEPT,
            target_node_id=f"{KEPT}::main",
            edge_type="contains",
        )
    )
    await session.flush()


async def _paths(session, model, column, repo_id) -> set[str]:
    rows = (
        (await session.execute(select(column).where(model.repository_id == repo_id)))
        .scalars()
        .all()
    )
    return set(rows)


async def test_prune_removes_stale_file_rows(async_session):
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    await _prune_stale_file_rows(async_session, repo.id, {KEPT}, {KEPT})
    await async_session.commit()

    # graph nodes: stale file node + its symbol node gone; kept ones remain.
    node_ids = await _paths(async_session, GraphNode, GraphNode.node_id, repo.id)
    assert node_ids == {KEPT, f"{KEPT}::main"}

    # graph edges referencing the stale node are gone; the kept edge survives.
    edges = (
        (await async_session.execute(select(GraphEdge).where(GraphEdge.repository_id == repo.id)))
        .scalars()
        .all()
    )
    assert [(e.source_node_id, e.target_node_id) for e in edges] == [(KEPT, f"{KEPT}::main")]

    # Every remaining file-scoped table holds only the kept path.
    assert await _paths(async_session, GraphMetric, GraphMetric.node_id, repo.id) == {KEPT}
    assert await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id) == {KEPT}
    assert await _paths(async_session, SecurityFinding, SecurityFinding.file_path, repo.id) == {
        KEPT
    }
    assert await _paths(async_session, DeadCodeFinding, DeadCodeFinding.file_path, repo.id) == {
        KEPT
    }
    assert await _paths(async_session, HealthFileMetric, HealthFileMetric.file_path, repo.id) == {
        KEPT
    }
    assert await _paths(async_session, HealthFinding, HealthFinding.file_path, repo.id) == {KEPT}
    # Coverage waits for the file: no run can measure it again.
    assert await _paths(async_session, CoverageFile, CoverageFile.file_path, repo.id) == {
        KEPT,
        STALE,
    }
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == {KEPT}


async def test_prune_noop_on_empty_current_paths(async_session):
    """Empty current set must NOT wipe the repo (guards broken pipeline runs)."""
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    await _prune_stale_file_rows(async_session, repo.id, set(), set())
    await async_session.commit()

    # All rows for both files still present.
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == {
        STALE,
        KEPT,
    }
    node_ids = await _paths(async_session, GraphNode, GraphNode.node_id, repo.id)
    assert STALE in node_ids and KEPT in node_ids


async def test_prune_scoped_to_repo(async_session):
    """Pruning one repo must not touch another repo's rows."""
    repo_a = await insert_repo(async_session, local_path="/tmp/repo-a", name="a")
    repo_b = await insert_repo(async_session, local_path="/tmp/repo-b", name="b")
    await _seed(async_session, repo_a.id)
    await _seed(async_session, repo_b.id)

    await _prune_stale_file_rows(async_session, repo_a.id, {KEPT}, {KEPT})
    await async_session.commit()

    # repo_b is untouched.
    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo_b.id) == {
        STALE,
        KEPT,
    }


async def test_prune_keeps_git_indexed_unparsed_file(async_session):
    """git_metadata keys off the git set, so a git-tracked unparsed file survives."""
    unparsed = "src/unparsed-but-git-indexed.js"
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)
    async_session.add(GitMetadata(repository_id=repo.id, file_path=unparsed))
    await async_session.flush()

    # Graph set lacks the unparsed file; git set includes it.
    await _prune_stale_file_rows(async_session, repo.id, {KEPT}, {KEPT, unparsed})
    await async_session.commit()

    assert await _paths(async_session, GitMetadata, GitMetadata.file_path, repo.id) == {
        KEPT,
        unparsed,
    }
    # It was never parsed, so it has no graph node either way.
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == {
        KEPT,
        f"{KEPT}::main",
    }


async def test_prune_retains_health_metric_for_generated_file_while_pruning_graph_rows(
    async_session,
):
    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    # STALE file is in current_health_file_paths, but absent from current_graph_file_paths.
    await _prune_stale_file_rows(
        async_session,
        repo.id,
        {KEPT},
        {KEPT},
        current_health_file_paths={KEPT, STALE},
    )
    await async_session.commit()

    # GraphNode, WikiSymbol, SecurityFinding, DeadCodeFinding for STALE are pruned.
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == {
        KEPT,
        f"{KEPT}::main",
    }
    assert await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id) == {KEPT}
    assert await _paths(async_session, SecurityFinding, SecurityFinding.file_path, repo.id) == {
        KEPT
    }
    assert await _paths(async_session, DeadCodeFinding, DeadCodeFinding.file_path, repo.id) == {
        KEPT
    }

    # But HealthFileMetric for STALE survives because it is in current_health_file_paths.
    assert await _paths(async_session, HealthFileMetric, HealthFileMetric.file_path, repo.id) == {
        KEPT,
        STALE,
    }


async def test_persist_pipeline_result_prunes_stale_graph_rows_for_file_becoming_generated(
    async_session, monkeypatch
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from repowise.core.ingestion.traverser import TraversalStats
    from repowise.core.pipeline.persist import persist_pipeline_result

    repo = await insert_repo(async_session)
    await _seed(async_session, repo.id)

    monkeypatch.setattr(
        "repowise.core.pipeline.persist.persist_ingestion", AsyncMock(return_value=0)
    )
    monkeypatch.setattr("repowise.core.pipeline.persist.persist_git", AsyncMock())
    monkeypatch.setattr("repowise.core.pipeline.persist.persist_analysis", AsyncMock())
    monkeypatch.setattr("repowise.core.pipeline.persist.persist_generation", AsyncMock())
    monkeypatch.setattr(
        "repowise.core.pipeline.persist._sweep_stale_generated_pages", AsyncMock(return_value=[])
    )
    monkeypatch.setattr(
        "repowise.core.pipeline.persist.sweep_store_hygiene", AsyncMock(return_value=[])
    )
    monkeypatch.setattr("repowise.core.pipeline.page_tree_sync.rebuild_page_tree", AsyncMock())

    gb = MagicMock()
    gb.graph().number_of_nodes.return_value = 1
    gb.graph().number_of_edges.return_value = 0

    file_info_kept = SimpleNamespace(path=KEPT)
    parsed_kept = SimpleNamespace(file_info=file_info_kept)
    result = SimpleNamespace(
        file_infos=[file_info_kept],
        traversal_stats=TraversalStats(generated_files=[STALE]),
        git_metadata_list=[{"file_path": KEPT}],
        generated_pages=[],
        authoritative_page_types=None,
        preserved_page_ids=None,
        parsed_files=[parsed_kept],
        graph_builder=gb,
    )

    await persist_pipeline_result(result, async_session, repo.id, scan_commit_health=False)
    await async_session.commit()

    # GraphNode, WikiSymbol, SecurityFinding for STALE must be pruned
    assert await _paths(async_session, GraphNode, GraphNode.node_id, repo.id) == {
        KEPT,
        f"{KEPT}::main",
    }
    assert await _paths(async_session, WikiSymbol, WikiSymbol.file_path, repo.id) == {KEPT}
    assert await _paths(async_session, SecurityFinding, SecurityFinding.file_path, repo.id) == {
        KEPT
    }
    assert await _paths(async_session, DeadCodeFinding, DeadCodeFinding.file_path, repo.id) == {
        KEPT
    }
    # But HealthFileMetric for STALE survives because it is in current_health_file_paths
    assert await _paths(async_session, HealthFileMetric, HealthFileMetric.file_path, repo.id) == {
        KEPT,
        STALE,
    }
