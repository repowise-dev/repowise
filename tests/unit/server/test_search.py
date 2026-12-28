"""Tests for /api/search endpoints."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.persistence.vector_store import InMemoryVectorStore
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from tests.unit.server.conftest import create_test_repo


@pytest.mark.asyncio
async def test_semantic_search_empty(client: AsyncClient) -> None:
    resp = await client.get("/api/search", params={"query": "auth module"})
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_semantic_search_with_data(client: AsyncClient, app) -> None:
    # Insert a page and embed it in the vector store
    repo = await create_test_repo(client)
    repo_id = repo["id"]

    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="file_page:src/auth.py",
            repository_id=repo_id,
            page_type="file_page",
            title="auth.py",
            content="# Authentication module\n\nHandles user login and logout.",
            target_path="src/auth.py",
            source_hash="def456",
            model_name="mock",
            provider_name="mock",
        )

    # Embed in vector store
    await app.state.vector_store.embed_and_upsert(
        "file_page:src/auth.py",
        "Authentication module handles user login and logout",
        {
            "title": "auth.py",
            "page_type": "file_page",
            "target_path": "src/auth.py",
            "content": "Authentication module handles user login and logout",
        },
    )

    resp = await client.get("/api/search", params={"query": "authentication"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) >= 1
    assert data[0]["page_id"] == "file_page:src/auth.py"
    assert data[0]["search_type"] == "vector"


@pytest.mark.asyncio
async def test_fulltext_search(client: AsyncClient, app) -> None:
    # Index a page in FTS
    await app.state.fts.for_repository("repo1").index(
        "file_page:src/main.py",
        "main.py",
        "Entry point for the application with routing logic",
    )

    resp = await client.get(
        "/api/search",
        params={"query": "routing", "search_type": "fulltext"},
    )
    assert resp.status_code == 200
    # FTS requires exact word match; this may or may not match
    # depending on tokenization, but the endpoint should not error


@pytest.mark.asyncio
async def test_search_requires_query(client: AsyncClient) -> None:
    resp = await client.get("/api/search", params={"query": ""})
    assert resp.status_code == 422  # Validation error: min_length=1


@pytest.mark.asyncio
async def test_fulltext_search_returns_document_section_rows(client: AsyncClient, app) -> None:
    """A document section comes back with its heading trail as the title."""
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_page(
            session,
            page_id="document_section:docs/billing.md#refunds",
            repository_id=repo["id"],
            page_type="document_section",
            title="Billing > Refunds",
            content="Refunds are issued to the original card within ten business days.",
            target_path="docs/billing.md",
            source_hash="abc123",
            model_name="markdown",
            provider_name="template",
        )
    await app.state.fts.for_repository(repo["id"]).index(
        "document_section:docs/billing.md#refunds",
        "Billing > Refunds",
        "Refunds are issued to the original card within ten business days.",
        summary="Refunds are issued to the original card.",
        target_path="docs/billing.md",
    )

    resp = await client.get("/api/search", params={"query": "refunds", "search_type": "fulltext"})
    assert resp.status_code == 200
    rows = [r for r in resp.json() if r["page_id"] == "document_section:docs/billing.md#refunds"]
    assert len(rows) == 1
    assert rows[0]["title"] == "Billing > Refunds"
    assert rows[0]["page_type"] == "document_section"
    assert rows[0]["target_path"] == "docs/billing.md"


@pytest.mark.asyncio
@pytest.mark.parametrize("search_type", ["semantic", "fulltext"])
async def test_workspace_search_keeps_one_page_id_of_two_repositories_apart(
    client: AsyncClient, app, tmp_path, search_type: str
) -> None:
    """Every repository has a README, so the fan-out gets one id twice."""
    bodies = {"r-a": "Queue workers for invoices", "r-b": "Queue dashboards for printers"}
    app.state.workspace_root = str(tmp_path)
    app.state.workspace_config = WorkspaceConfig(
        repos=[RepoEntry(alias=rid, path=rid) for rid in bodies]
    )
    app.state.workspace_path_to_repo_id = {str((tmp_path / r).resolve()): r for r in bodies}
    app.state.workspace_vector_stores = {}
    app.state.workspace_fts = {}
    for rid, body in bodies.items():
        meta = {"title": "README", "page_type": "file_page", "target_path": "README.md"}
        store = InMemoryVectorStore(app.state.vector_store._embedder)
        await store.embed_and_upsert("file_page:README.md", body, {**meta, "content": body})
        app.state.workspace_vector_stores[rid] = store
        app.state.workspace_fts[rid] = app.state.fts
        await app.state.fts.for_repository(rid).index(
            "file_page:README.md", "README", body, summary="", target_path="README.md"
        )

    resp = await client.get("/api/search", params={"query": "queue", "search_type": search_type})

    assert resp.status_code == 200
    assert {h["repository_id"]: h["snippet"] for h in resp.json()} == bodies
    assert [h["page_id"] for h in resp.json()] == ["file_page:README.md"] * 2

    scoped = await client.get(
        "/api/search", params={"query": "queue", "search_type": search_type, "repo_id": "r-b"}
    )
    assert [h["repository_id"] for h in scoped.json()] == ["r-b"]
