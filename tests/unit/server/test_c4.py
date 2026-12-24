"""HTTP-level tests for /api/graph/{repo_id}/c4/{l1,l2,l3}."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from httpx import AsyncClient

from repowise.core.build_units.model import path_language
from repowise.core.ids import ComponentId, parse
from repowise.core.persistence import (
    batch_upsert_graph_edges,
    batch_upsert_graph_nodes,
    bulk_upsert_external_systems,
    link_graph_nodes_to_external_systems,
)
from repowise.core.persistence.models import KnowledgeGraphProjectMeta
from tests.unit._build_units import store_units_at


async def create_test_repo(client: AsyncClient) -> dict:
    """Local copy of tests.unit.server.conftest.create_test_repo so this
    module collects standalone (conftest helpers are not importable as a
    module from every pytest entry point)."""
    repo_dir = Path(tempfile.mkdtemp()) / "test-repo"
    repo_dir.mkdir(exist_ok=True)
    (repo_dir / ".git").mkdir(exist_ok=True)
    resp = await client.post(
        "/api/repos",
        json={
            "index": False,
            "name": "test-repo",
            "local_path": str(repo_dir),
            "url": "https://github.com/example/test-repo",
        },
    )
    assert resp.status_code == 201
    return resp.json()


async def _seed_two_containers(client: AsyncClient, app) -> str:
    """Create a repo + a tiny graph + 2 external deps. Returns repo_id."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]

    async with app.state.session_factory() as session:
        nodes = [
            {"node_id": "packages/core/parser.py", "node_type": "file", "language": "python", "symbol_count": 2},
            {"node_id": "packages/core/graph.py", "node_type": "file", "language": "python", "symbol_count": 3},
            {"node_id": "packages/web/page.tsx", "node_type": "file", "language": "typescript", "symbol_count": 1},
            {"node_id": "external:fastapi", "node_type": "file", "language": "python", "symbol_count": 0},
            {"node_id": "external:react", "node_type": "file", "language": "typescript", "symbol_count": 0},
        ]
        await batch_upsert_graph_nodes(session, repo_id, nodes)
        await batch_upsert_graph_edges(session, repo_id, [
            {"source_node_id": "packages/web/page.tsx", "target_node_id": "packages/core/graph.py", "edge_type": "imports"},
            {"source_node_id": "packages/core/parser.py", "target_node_id": "external:fastapi", "edge_type": "imports"},
            {"source_node_id": "packages/web/page.tsx", "target_node_id": "external:react", "edge_type": "imports"},
        ])
        id_map = await bulk_upsert_external_systems(session, repo_id, [
            {"name": "fastapi", "display_name": "FastAPI", "ecosystem": "pypi", "category": "framework", "version": "0.110", "declared_in": "packages/core/pyproject.toml", "is_dev_dep": False},
            {"name": "react", "display_name": "React", "ecosystem": "npm", "category": "framework", "version": "^18", "declared_in": "packages/web/package.json", "is_dev_dep": False},
        ])
        name_to_id = {n: sid for (n, _), sid in id_map.items()}
        await link_graph_nodes_to_external_systems(session, repo_id, name_to_id)
        await store_units_at(
            session, repo_id, ["packages/core/pyproject.toml", "packages/web/package.json"]
        )
        await session.commit()
    return repo_id


async def test_l1_endpoint_returns_system_and_externals(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(f"/api/graph/{repo_id}/c4/l1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["system"]["name"] == "test-repo"
    assert [p["id"] for p in body["people"]] == ["person:user"]
    assert {e["name"] for e in body["external_systems"]} == {"fastapi", "react"}
    # User → system + system → 2 externals
    assert len(body["relations"]) == 3


async def test_l2_endpoint_returns_containers_and_aggregated_edges(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(f"/api/graph/{repo_id}/c4/l2")
    assert resp.status_code == 200
    body = resp.json()
    paths = {c["path"] for c in body["containers"]}
    assert paths == {"packages/core", "packages/web"}

    edges = {(r["source_id"], r["target_id"]) for r in body["relations"]}
    assert ("pkg:packages/web", "pkg:packages/core") in edges
    assert ("pkg:packages/core", "ext:fastapi") in edges
    assert ("pkg:packages/web", "ext:react") in edges


async def test_l3_endpoint_requires_container_id(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(f"/api/graph/{repo_id}/c4/l3")
    assert resp.status_code == 422  # missing query param


async def test_l3_endpoint_returns_components_for_container(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(
        f"/api/graph/{repo_id}/c4/l3",
        params={"container_id": "pkg:packages/core"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["container"]["path"] == "packages/core"
    # All files in packages/core sit at the container root → the labeled root
    # bucket, never the leaky "_root" token.
    comp_names = {c["name"] for c in body["components"]}
    assert comp_names == {"(root)"}
    comp_ids = {c["id"] for c in body["components"]}
    assert "_root" not in comp_ids
    # The root bucket must not smuggle the symbol separator into a ``cmp:`` id:
    # ``cmp:packages/core::root`` parses back as a symbol called ``root``.
    assert all("::" not in cid for cid in comp_ids)
    assert all(parse(cid) == ComponentId("packages/core", is_root_bucket=True) for cid in comp_ids)
    # Only fastapi (used from packages/core), react is filtered out
    assert {e["name"] for e in body["external_systems"]} == {"fastapi"}


async def test_l3_endpoint_returns_404_for_unknown_container(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(
        f"/api/graph/{repo_id}/c4/l3",
        params={"container_id": "pkg:does/not/exist"},
    )
    assert resp.status_code == 404


async def test_l1_endpoint_on_empty_repo(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get(f"/api/graph/{repo['id']}/c4/l1")
    assert resp.status_code == 200
    body = resp.json()
    assert body["external_systems"] == []
    assert body["system"]["name"] == "test-repo"


async def test_structurizr_endpoint_returns_a_model_fragment(
    client: AsyncClient, app
) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(f"/api/graph/{repo_id}/c4/structurizr")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    assert 'filename="repowise-model.dsl"' in resp.headers["content-disposition"]
    body = resp.text
    assert body.startswith("#")
    assert "\nmodel {\n" in body
    assert "container " in body


async def test_structurizr_endpoint_standalone_returns_a_workspace(
    client: AsyncClient, app
) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(
        f"/api/graph/{repo_id}/c4/structurizr",
        params={"standalone": "true", "components": "true"},
    )
    assert resp.status_code == 200
    assert 'filename="workspace.dsl"' in resp.headers["content-disposition"]
    assert "workspace " in resp.text
    assert "views {" in resp.text
    assert "component " in resp.text


async def test_structurizr_endpoint_can_drop_externals(client: AsyncClient, app) -> None:
    repo_id = await _seed_two_containers(client, app)
    resp = await client.get(
        f"/api/graph/{repo_id}/c4/structurizr", params={"externals": "false"}
    )
    assert resp.status_code == 200
    assert "FastAPI" not in resp.text


async def test_structurizr_endpoint_on_an_empty_repo(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get(f"/api/graph/{repo['id']}/c4/structurizr")
    assert resp.status_code == 200
    assert "softwareSystem" in resp.text


def test_an_awkward_directory_name_still_yields_a_usable_id() -> None:
    """A directory named ``a::b`` is legal on POSIX and reaches these helpers.

    The path is repo-derived and lands on the request path with no handler
    above it, so a raise here would be a 500 on the C4 endpoints and a hard
    abort of the export. Prefixed ids are unambiguous whatever they contain,
    so these round-trip instead.
    """
    from repowise.core.ids import ComponentId, ContainerId, parse
    from repowise.server.services.c4_builder.components import component_id
    from repowise.server.services.c4_builder.containers import container_id

    assert parse(container_id("weird::pkg")) == ContainerId("weird::pkg")
    assert parse(component_id("weird::dir")) == ComponentId("weird::dir")
    assert parse(component_id("weird::dir", is_root_bucket=True)) == ComponentId(
        "weird::dir", is_root_bucket=True
    )


def test_a_directory_named_like_the_root_marker_is_skipped_not_fatal() -> None:
    """One unspellable directory costs its own component, not the whole view."""
    from repowise.server.services.c4_builder.components import _bucket_into_components

    class _Node:
        def __init__(self, node_id: str) -> None:
            self.node_id = node_id
            self.symbol_count = 1
            self.language = "python"

    components, file_index = _bucket_into_components(
        [_Node("pkg/odd#root/a.py"), _Node("pkg/fine/b.py")],
        "pkg",
        "(root)",
    )
    names = {c.name for c in components}
    assert "fine" in names
    assert not any("#root" in c.path for c in components)
    assert "pkg/odd#root/a.py" not in file_index


async def _components(client: AsyncClient, app, files: list[str]) -> dict[str, dict[str, str]]:
    """``{container path: {component id: component path}}`` for a repository of *files*."""
    repo_id = (await create_test_repo(client))["id"]
    async with app.state.session_factory() as session:
        await batch_upsert_graph_nodes(
            session,
            repo_id,
            [
                {"node_id": f, "node_type": "file", "language": path_language(f), "symbol_count": 1}
                for f in files
            ],
        )
        await store_units_at(session, repo_id, files)
        await session.commit()
    out = {}
    for container in (await client.get(f"/api/graph/{repo_id}/c4/l2")).json()["containers"]:
        params = {"container_id": container["id"]}
        body = (await client.get(f"/api/graph/{repo_id}/c4/l3", params=params)).json()
        out[container["path"]] = {c["id"]: c["path"] for c in body["components"]}
    return out


async def test_a_container_inside_another_keeps_its_files(client: AsyncClient, app) -> None:
    """Each level gives a file to the deepest container, so none is lost between two."""
    files = ["apps/package.json", "apps/api/x.ts", "apps/web/package.json", "apps/web/ui/y.ts"]
    found = await _components(client, app, files)
    assert {c: set(paths.values()) for c, paths in found.items()} == {
        "apps": {"apps", "apps/api"},
        "apps/web": {"apps/web", "apps/web/ui"},
    }


async def test_two_packages_in_one_folder_share_no_component(client: AsyncClient, app) -> None:
    """The second container is named by its manifest; its components keep their folders."""
    files = ["package.json", "client/app.ts", "shared/a.ts"]
    files += ["pyproject.toml", "server/api.py", "shared/b.py"]
    found = await _components(client, app, files)
    assert set(found) == {"", "pyproject.toml"}
    assert {"client", "shared"} <= set(found[""].values())
    assert {"server", "shared"} <= set(found["pyproject.toml"].values())
    assert not set(found[""]) & set(found["pyproject.toml"])


async def test_l3_relations_with_root_container(client: AsyncClient, app) -> None:
    """A root manifest adds a catch-all ``""`` container. Its file mapping must
    not overwrite the focused container's component mapping, or every L3 edge
    inside a nested container is lost."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    async with app.state.session_factory() as session:
        files = [
            "pyproject.toml",
            "scripts/run.py",
            "packages/core/pyproject.toml",
            "packages/core/parser/lex.py",
            "packages/core/graph/build.py",
        ]
        await batch_upsert_graph_nodes(
            session,
            repo_id,
            [
                {"node_id": f, "node_type": "file", "language": "python", "symbol_count": 1}
                for f in files
            ],
        )
        await batch_upsert_graph_edges(session, repo_id, [
            {"source_node_id": "packages/core/graph/build.py", "target_node_id": "packages/core/parser/lex.py", "edge_type": "imports"},
            {"source_node_id": "scripts/run.py", "target_node_id": "packages/core/graph/build.py", "edge_type": "imports"},
        ])
        await store_units_at(session, repo_id, files)
        await session.commit()

    l2 = (await client.get(f"/api/graph/{repo_id}/c4/l2")).json()
    assert {c["path"] for c in l2["containers"]} == {"", "packages/core"}

    body = (
        await client.get(
            f"/api/graph/{repo_id}/c4/l3", params={"container_id": "pkg:packages/core"}
        )
    ).json()
    comp_ids = {c["id"] for c in body["components"]}
    edges = {(r["source_id"], r["target_id"]) for r in body["relations"]}
    # The in-container edge survives as component → component.
    assert any(s in comp_ids and t in comp_ids and s != t for s, t in edges)
    # The root container's file still shows as an inbound container edge.
    assert any(s == "pkg:." and t in comp_ids for s, t in edges)

    # And the root container's own L3 sees the outbound edge to packages/core.
    root = (
        await client.get(f"/api/graph/{repo_id}/c4/l3", params={"container_id": "pkg:."})
    ).json()
    assert ("pkg:packages/core" in {r["target_id"] for r in root["relations"]})


async def test_zoom_map_endpoint_returns_json_and_restores_the_collector(
    client: AsyncClient, app
) -> None:
    import gc

    repo_id = await _seed_two_containers(client, app)
    async with app.state.session_factory() as session:
        entries = json.dumps(["packages/core/parser.py"])
        session.add(KnowledgeGraphProjectMeta(repository_id=repo_id, entry_points_json=entries))
        await session.commit()
    assert gc.isenabled()
    resp = await client.get(f"/api/graph/{repo_id}/zoom-map")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/json"
    body = resp.json()
    root = next(n for n in body["nodes"] if n["id"] == body["root_id"])
    assert root["entry_files"] == [
        {"path": "packages/core/parser.py", "walkthrough_page_id": None}
    ]
    assert gc.isenabled()


def test_cyclic_gc_pause_nests_and_keeps_a_disabled_collector_disabled() -> None:
    import gc

    from repowise.server.routers.c4 import _cyclic_gc_paused

    assert gc.isenabled()
    with _cyclic_gc_paused():
        assert not gc.isenabled()
        with _cyclic_gc_paused():
            assert not gc.isenabled()
        assert not gc.isenabled()
    assert gc.isenabled()

    gc.disable()
    try:
        with _cyclic_gc_paused():
            pass
        assert not gc.isenabled()
    finally:
        gc.enable()


def test_cyclic_gc_pause_ends_with_the_request_that_started_it() -> None:
    import gc

    from repowise.server.routers.c4 import _cyclic_gc_paused

    first, second = _cyclic_gc_paused(), _cyclic_gc_paused()
    first.__enter__()
    second.__enter__()
    assert not gc.isenabled()
    # The first request ends while the second is still building: the
    # collector comes back now, not when the overlap finally drains.
    first.__exit__(None, None, None)
    assert gc.isenabled()
    second.__exit__(None, None, None)
    assert gc.isenabled()
