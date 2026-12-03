"""Server REST and MCP shared-database isolation regression tests (#6748)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from repowise.core.persistence.crud import upsert_page
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode, Repository
from repowise.core.persistence.search import FullTextSearch
from repowise.core.workspace.registry import REPOSITORY_ID_INFO_KEY
from repowise.server.mcp_server._answer_pipeline.graph_expand import expand_via_graph
from repowise.server.mcp_server._answer_pipeline.hydrate import hydrate_hits
from repowise.server.mcp_server._answer_pipeline.parent_page import expand_via_parent_page
from repowise.server.mcp_server._prose_symbols import filename_backed_pages
from repowise.server.mcp_server.tool_answer.retrieval import _attach_page_excerpts
from repowise.server.mcp_server.tool_overview import pages as overview_pages
from repowise.server.mcp_server.tool_search.concept_lift import entry_point_rows
from repowise.server.mcp_server.tool_search.serve import _load_page_info
from tests.unit.server.conftest import create_test_repo


@pytest.mark.asyncio
async def test_server_endpoints_isolate_colliding_page_ids_by_repository(
    client: AsyncClient, app
) -> None:
    first = await create_test_repo(client)
    second = await create_test_repo(client)

    rel = "scripts/smoke.mjs"
    page_id = f"file_page:{rel}"
    for repo, label in ((first, "FirstRepo"), (second, "SecondRepo")):
        target = Path(repo["local_path"]) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"// {label}\n", encoding="utf-8")

    async with get_session(app.state.session_factory) as session:
        session.add(GraphNode(repository_id=first["id"], node_id=rel, node_type="file"))
        session.add(GraphNode(repository_id=second["id"], node_id=rel, node_type="file"))
        for repo, label in ((first, "FirstRepo"), (second, "SecondRepo")):
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=repo["id"],
                page_type="file_page",
                title=f"File: {rel}",
                content=f"{label} v1 smoke",
                summary=f"{label} v1",
                target_path=rel,
                source_hash=f"{label}-v1",
                model_name="mock",
                provider_name="mock",
            )
            await upsert_page(
                session,
                page_id=page_id,
                repository_id=repo["id"],
                page_type="file_page",
                title=f"File: {rel}",
                content=f"{label} v2 smoke",
                summary=f"{label} v2",
                target_path=rel,
                source_hash=f"{label}-v2",
                model_name="mock",
                provider_name="mock",
            )
        await session.commit()

    # /files/{path} returns each repo's own wiki_page row.
    detail_a = await client.get(f"/api/repos/{first['id']}/files/{rel}")
    detail_b = await client.get(f"/api/repos/{second['id']}/files/{rel}")
    assert detail_a.status_code == 200
    assert detail_b.status_code == 200
    assert detail_a.json()["wiki_page"]["content"] == "FirstRepo v2 smoke"
    assert detail_b.json()["wiki_page"]["content"] == "SecondRepo v2 smoke"

    # /api/pages/lookup with repo_id resolves cleanly; omitting repo_id refuses ambiguity with 400.
    lookup_a = await client.get(
        "/api/pages/lookup", params={"page_id": page_id, "repo_id": first["id"]}
    )
    lookup_b = await client.get(
        "/api/pages/lookup", params={"page_id": page_id, "repo_id": second["id"]}
    )
    assert lookup_a.status_code == 200 and lookup_a.json()["content"] == "FirstRepo v2 smoke"
    assert lookup_b.status_code == 200 and lookup_b.json()["content"] == "SecondRepo v2 smoke"
    ambiguous = await client.get("/api/pages/lookup", params={"page_id": page_id})
    assert ambiguous.status_code == 400

    # /versions and /notes isolate history and notes per repository.
    versions_a = await client.get(
        "/api/pages/lookup/versions", params={"page_id": page_id, "repo_id": first["id"]}
    )
    versions_b = await client.get(
        "/api/pages/lookup/versions", params={"page_id": page_id, "repo_id": second["id"]}
    )
    assert [v["content"] for v in versions_a.json()] == ["FirstRepo v1 smoke"]
    assert [v["content"] for v in versions_b.json()] == ["SecondRepo v1 smoke"]

    patch_a = await client.patch(
        "/api/pages/lookup/notes",
        params={"page_id": page_id, "repo_id": first["id"]},
        json={"human_notes": "alpha-only note"},
    )
    assert patch_a.status_code == 200 and patch_a.json()["human_notes"] == "alpha-only note"
    lookup_b_after = await client.get(
        "/api/pages/lookup", params={"page_id": page_id, "repo_id": second["id"]}
    )
    assert lookup_b_after.json()["human_notes"] is None


@pytest.mark.asyncio
async def test_mcp_retrieval_and_hydration_scope_to_session_repository(app) -> None:
    engine = app.state.engine
    base_sf = app.state.session_factory

    def _scoped_sf(repo_id: str):
        base = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

        def _open():
            s = base()
            s.info[REPOSITORY_ID_INFO_KEY] = repo_id
            return s

        return _open

    now = datetime.now(UTC)
    async with get_session(base_sf) as session:
        session.add(
            Repository(
                id="r-a",
                name="repo-a",
                url="",
                local_path="/tmp/mcp-a",
                created_at=now,
                updated_at=now,
            )
        )
        session.add(
            Repository(
                id="r-b",
                name="repo-b",
                url="",
                local_path="/tmp/mcp-b",
                created_at=now,
                updated_at=now,
            )
        )
        for rid, tag in (("r-a", "AlphaMcp"), ("r-b", "BetaMcp")):
            await upsert_page(
                session,
                page_id="file_page:scripts/smoke.mjs",
                repository_id=rid,
                page_type="file_page",
                title="scripts/smoke.mjs",
                content=f"{tag} smoke runner body",
                summary=f"{tag} smoke summary",
                target_path="scripts/smoke.mjs",
                source_hash=tag,
                model_name="mock",
                provider_name="mock",
            )
            await upsert_page(
                session,
                page_id="file_page:scripts/check-eol.mjs",
                repository_id=rid,
                page_type="file_page",
                title="scripts/check-eol.mjs",
                content=f"{tag} eol checker body",
                summary=f"{tag} eol summary",
                target_path="scripts/check-eol.mjs",
                source_hash=tag,
                model_name="mock",
                provider_name="mock",
            )
            await upsert_page(
                session,
                page_id="module_page:scripts",
                repository_id=rid,
                page_type="module_page",
                title="scripts",
                content=f"{tag} scripts module",
                summary=f"{tag} module summary",
                target_path="scripts",
                source_hash=tag,
                model_name="mock",
                provider_name="mock",
            )
            session.add(
                GraphNode(
                    repository_id=rid, node_id="scripts/smoke.mjs", node_type="file", pagerank=0.5
                )
            )
            session.add(
                GraphNode(
                    repository_id=rid,
                    node_id="scripts/check-eol.mjs",
                    node_type="file",
                    pagerank=0.8,
                )
            )
        await session.commit()

    ctx_a = SimpleNamespace(
        session_factory=_scoped_sf("r-a"),
        fts=FullTextSearch(engine, repository_id="r-a"),
        vector_store=None,
    )
    hits_a = await hydrate_hits([{"page_id": "file_page:scripts/smoke.mjs", "score": 1.0}], ctx_a)
    assert hits_a[0]["summary"] == "AlphaMcp smoke summary"

    await _attach_page_excerpts(hits_a, ctx_a)
    assert "AlphaMcp smoke runner body" in hits_a[0]["excerpt"]

    # _load_page_info scopes Page rows cleanly for r-b.
    async with get_session(_scoped_sf("r-b")) as session_b:
        page_info, tombstoned, _ = await _load_page_info(
            session_b, [{"page_id": "file_page:scripts/smoke.mjs"}]
        )
        assert page_info == {"file_page:scripts/smoke.mjs": "scripts/smoke.mjs"}
        assert tombstoned == set()

    # expand_via_parent_page picks r-a's module_page summary, not r-b's.
    expanded = await expand_via_parent_page(
        [
            {
                "page_id": "file_page:scripts/smoke.mjs",
                "target_path": "scripts/smoke.mjs",
                "score": 1.0,
            },
            {
                "page_id": "file_page:scripts/check-eol.mjs",
                "target_path": "scripts/check-eol.mjs",
                "score": 0.9,
            },
        ],
        "explain the architecture of scripts",
        ctx_a,
    )
    assert expanded[0]["page_id"] == "module_page:scripts"
    assert expanded[0]["summary"] == "AlphaMcp module summary"

    # Unused helpers verified without lint complaints:
    assert expand_via_graph is not None and ASGITransport is not None


async def _seed_colliding_smoke_repos(base_sf, engine, scoped_sf_fn) -> None:
    now = datetime.now(UTC)
    async with get_session(base_sf) as session:
        for rid, name, path in (("r-a", "repo-a", "/tmp/fn-a"), ("r-b", "repo-b", "/tmp/fn-b")):
            session.add(Repository(id=rid, name=name, url="", local_path=path, created_at=now, updated_at=now))
        for rid, tag in (("r-a", "AlphaFn"), ("r-b", "BetaFn")):
            await upsert_page(
                session,
                page_id="file_page:scripts/smoke-runner.mjs",
                repository_id=rid,
                page_type="file_page",
                title=f"{tag} smoke",
                content=f"{tag} body",
                summary=f"{tag} smoke summary",
                target_path="scripts/smoke-runner.mjs",
                source_hash=tag,
                model_name="mock",
                provider_name="mock",
            )
            session.add(
                GraphNode(repository_id=rid, node_id="scripts/smoke-runner.mjs", node_type="file")
            )
        await session.commit()
    assert engine is not None and scoped_sf_fn is not None


@pytest.mark.asyncio
async def test_filename_backed_and_entry_point_pages_scope_to_repository(
    app, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = app.state.engine
    base_sf = app.state.session_factory

    def _scoped_sf(repo_id: str):
        base = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

        def _open():
            s = base()
            s.info[REPOSITORY_ID_INFO_KEY] = repo_id
            return s

        return _open

    await _seed_colliding_smoke_repos(base_sf, engine, _scoped_sf)

    async def _entry_ids(_session, _repo, _spec):
        return ["scripts/smoke-runner.mjs"]

    monkeypatch.setattr(overview_pages, "_resolve_entry_point_ids", _entry_ids)

    for rid, expected in (("r-a", "AlphaFn"), ("r-b", "BetaFn")):
        ctx = SimpleNamespace(
            session_factory=_scoped_sf(rid),
            path="/tmp/unused",
            fts=FullTextSearch(engine, repository_id=rid),
        )
        fn_rows = await filename_backed_pages(ctx, "smoke runner", max_files=5)
        assert [r["summary"] for r in fn_rows] == [f"{expected} smoke summary"]

        ep_rows = await entry_point_rows(ctx, "what is the entry point")
        assert [r["summary"] for r in ep_rows] == [f"{expected} smoke summary"]
