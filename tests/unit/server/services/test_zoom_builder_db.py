"""build_zoom_map over a seeded graph, with the repository's manifests on disk."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from repowise.core.persistence import (
    batch_upsert_graph_edges,
    batch_upsert_graph_nodes,
    bulk_upsert_external_systems,
    link_graph_nodes_to_external_systems,
    upsert_repository,
)
from repowise.core.persistence.models import KnowledgeGraphProjectMeta, Page
from repowise.server.services.c4_builder.containers import detect_containers
from repowise.server.services.zoom_builder import build_zoom_map
from repowise.server.services.zoom_builder.tree import file_id
from tests.unit._build_units import store_units_at

_NOW = datetime(2026, 9, 1, tzinfo=UTC)


async def _seed(session, checkout):
    """A root CLI package and a nested worker package that reaches a database."""
    repo = await upsert_repository(session, name="acme", local_path=str(checkout))
    files = {
        "pyproject.toml": "toml",
        "src/acme/cli/main.py": "python",
        "src/acme/core/engine.py": "python",
        "worker/pyproject.toml": "toml",
        "worker/tasks/run_jobs.py": "python",
        "worker/store.py": "python",
    }
    nodes = [
        {"node_id": path, "node_type": "file", "language": lang, "symbol_count": 1}
        for path, lang in files.items()
    ]
    names = {"pyproject.toml": "acme-tool", "worker/pyproject.toml": "acme-worker"}
    await store_units_at(session, repo.id, files, names)
    nodes.append({"node_id": "external:sqlalchemy.orm", "node_type": "file", "language": "python"})
    await batch_upsert_graph_nodes(session, repo.id, nodes)
    edges = [
        ("src/acme/cli/main.py", "src/acme/core/engine.py"),
        ("worker/tasks/run_jobs.py", "worker/store.py"),
        ("worker/store.py", "external:sqlalchemy.orm"),
    ]
    await batch_upsert_graph_edges(
        session,
        repo.id,
        [{"source_node_id": s, "target_node_id": t, "edge_type": "imports"} for s, t in edges],
    )
    id_map = await bulk_upsert_external_systems(
        session,
        repo.id,
        [
            {
                "name": "sqlalchemy",
                "display_name": "SQLAlchemy",
                "ecosystem": "pypi",
                "category": "service",
                "io_kind": "db",
                "declared_in": "worker/pyproject.toml",
                "is_dev_dep": False,
            }
        ],
    )
    await link_graph_nodes_to_external_systems(
        session, repo.id, {name: sid for (name, _), sid in id_map.items()}
    )
    session.add(
        KnowledgeGraphProjectMeta(
            repository_id=repo.id,
            entry_points_json=json.dumps(["src/acme/cli/main.py", "worker/tasks/run_jobs.py"]),
        )
    )
    await session.commit()
    return repo


@pytest.mark.asyncio
async def test_build_zoom_map_serves_containers_externals_and_technologies(async_session, tmp_path):
    repo = await _seed(async_session, tmp_path)
    zoom = await build_zoom_map(async_session, repo.id)

    by_path = {c.path: c for c in zoom.containers}
    assert set(by_path) == {"", "worker"}
    # The root goes by the repository, the package by its name. Kinds are from the entry points.
    assert (by_path[""].name, by_path[""].kind) == ("acme", "cli")
    assert (by_path["worker"].name, by_path["worker"].kind) == ("acme-worker", "worker")
    assert by_path["worker"].technologies[0] == "Python"

    assert [e.display_name for e in zoom.externals] == ["SQLAlchemy"]
    assert {r.target_id for r in zoom.external_relations} == {zoom.externals[0].id}
    assert zoom.nodes[file_id("worker/store.py")].container_ids == ("pkg:worker",)
    assert "Python" in zoom.nodes[zoom.root_id].technologies


@pytest.mark.asyncio
async def test_an_entry_file_leads_to_its_walkthrough_while_the_page_is_there(
    async_session, tmp_path
):
    repo = await _seed(async_session, tmp_path)

    async def entry_files():
        zoom = await build_zoom_map(async_session, repo.id)
        return {e.path: e.walkthrough_page_id for e in zoom.nodes[zoom.root_id].entry_files}

    cli, jobs = "src/acme/cli/main.py", "worker/tasks/run_jobs.py"
    # A repository without docs.
    assert await entry_files() == {cli: None, jobs: None}

    page_id = f"flow_page:{cli}::main"
    page = Page(
        id=page_id,
        repository_id=repo.id,
        page_type="flow_page",
        title="How acme works",
        content="",
        target_path=f"{cli}::main",
        source_hash="h",
        model_name="template",
        provider_name="template",
        generation_level=0,
        confidence=1.0,
        freshness_status="fresh",
        created_at=_NOW,
        updated_at=_NOW,
    )
    async_session.add(page)
    await async_session.commit()
    assert await entry_files() == {cli: page_id, jobs: None}

    page.freshness_status = "tombstone"
    await async_session.commit()
    assert await entry_files() == {cli: None, jobs: None}


async def _seed_services(session, checkout, manifests):
    """Two services and a shared folder; none of the manifests is an indexed file."""
    repo = await upsert_repository(session, name="shop", local_path=str(checkout))
    files = ("src/cart/main.go", "src/cart/store/db.go", "src/mail/main.go", "tools/gen.go")
    await batch_upsert_graph_nodes(
        session,
        repo.id,
        [
            {"node_id": path, "node_type": "file", "language": "go", "symbol_count": 1}
            for path in files
        ],
    )
    await store_units_at(session, repo.id, manifests)
    await session.commit()
    return repo


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manifests", "expected"),
    [
        # Each service has its own; ``tools`` belongs to none.
        (["src/cart/go.mod", "src/mail/go.mod"], {"src/cart": 2, "src/mail": 1}),
        # One at the root: its top-level folders are not containers.
        (["go.mod"], {"": 4}),
        # None declared: the top-level folders stand in.
        ([], {"src": 3, "tools": 1}),
    ],
)
async def test_containers_match_the_container_diagram(
    async_session, tmp_path, manifests, expected
):
    repo = await _seed_services(async_session, tmp_path, manifests)
    zoom = await build_zoom_map(async_session, repo.id)
    diagram, _, _ = await detect_containers(async_session, repo.id)
    assert {c.path: c.file_count for c in zoom.containers} == expected
    assert {c.path: c.file_count for c in diagram} == expected
