"""Tests for /api/workspace endpoints."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import asynccontextmanager, closing
from datetime import datetime
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from repowise.core.stats_highlights import file_mix
from repowise.core.workspace.cross_repo import MAX_EDGES, MAX_EDGES_PER_REPO_PAIR
from repowise.core.workspace.diagnostics import ExtractionDiagnostics
from repowise.core.workspace.repo_stats import health_before, query_repo_stats
from repowise.core.workspace.test_impact import (
    UnresolvedLink,
    WorkspaceTestImpactResult,
    WorkspaceTestRecommendation,
)
from repowise.server.mcp_server._enrichment import CrossRepoEnricher
from repowise.server.routers import workspace
from repowise.server.schemas.workspace import WorkspaceExtractionDiagnostics

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _make_workspace_app(
    *,
    ws_config=None,
    enricher=None,
    workspace_root: str | None = None,
) -> FastAPI:
    """Build a minimal FastAPI app with workspace router + injected state."""

    @asynccontextmanager
    async def noop_lifespan(app: FastAPI):
        yield

    app = FastAPI(title="workspace-test", lifespan=noop_lifespan)

    @app.exception_handler(LookupError)
    async def not_found_handler(request, exc):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    app.state.workspace_config = ws_config
    app.state.cross_repo_enricher = enricher
    app.state.workspace_root = workspace_root

    app.include_router(workspace.router)
    return app


def _make_ws_config():
    """Build a fake WorkspaceConfig-like object."""
    repo1 = MagicMock()
    repo1.alias = "backend"
    repo1.path = "./backend"
    repo1.is_primary = True
    repo1.indexed_at = "2026-04-12T10:00:00Z"
    repo1.last_commit_at_index = "abc1234"

    repo2 = MagicMock()
    repo2.alias = "frontend"
    repo2.path = "./frontend"
    repo2.is_primary = False
    repo2.indexed_at = None
    repo2.last_commit_at_index = None

    ws_config = MagicMock()
    ws_config.repos = [repo1, repo2]
    ws_config.default_repo = "backend"
    return ws_config


def _make_enricher(tmp_path: Path) -> CrossRepoEnricher:
    """Build a real enricher with sample data."""
    cross_repo_path = tmp_path / "cross_repo_edges.json"
    _write_json(
        cross_repo_path,
        {
            "version": 2,
            "co_changes": [
                {
                    "source_repo": "backend",
                    "source_file": "api/routes.py",
                    "target_repo": "frontend",
                    "target_file": "src/client.ts",
                    "strength": 0.8,
                    "frequency": 5,
                    "last_date": "2026-04-10",
                },
            ],
            "package_deps": [
                {
                    "source_repo": "frontend",
                    "target_repo": "backend",
                    "source_manifest": "package.json",
                    "kind": "npm",
                },
            ],
        },
    )

    contracts_path = tmp_path / "contracts.json"
    _write_json(
        contracts_path,
        {
            "version": 2,
            "generated_at": "2026-04-12T12:00:00Z",
            "contracts": [
                {
                    "repo": "backend",
                    "contract_id": "http::GET::/api/users",
                    "contract_type": "http",
                    "role": "provider",
                    "file_path": "routes.py",
                    "symbol_name": "get_users",
                    "confidence": 0.85,
                    "service": None,
                    "line": 42,
                    "symbol_id": "routes.py::get_users",
                    "meta": {"extraction_layer": "index", "framework": "fastapi"},
                    "schema": {
                        "source": "signature",
                        "request_fields": [{"name": "limit", "type": "int"}],
                        "response_fields": [{"name": "id", "type": "int", "required": True}],
                    },
                },
                {
                    "repo": "frontend",
                    "contract_id": "http::GET::/api/users",
                    "contract_type": "http",
                    "role": "consumer",
                    "file_path": "client.ts",
                    "symbol_name": "fetchUsers",
                    "confidence": 0.75,
                    "service": None,
                    "line": 7,
                    "symbol_id": "client.ts::fetchUsers",
                    "meta": {"extraction_layer": "index", "client": "fetch"},
                },
                {
                    "repo": "backend",
                    "contract_id": "grpc::Auth/Login",
                    "contract_type": "grpc",
                    "role": "provider",
                    "file_path": "auth.py",
                    "symbol_name": "Login",
                    "confidence": 0.85,
                    "service": None,
                },
                {
                    # A consumer nothing provides — the row the detail endpoint
                    # reports an unmatched reason for.
                    "repo": "backend",
                    "contract_id": "http::POST::/api/embed",
                    "contract_type": "http",
                    "role": "consumer",
                    "file_path": "ollama.py",
                    "symbol_name": "embed",
                    "confidence": 0.7,
                    "service": None,
                    "line": 88,
                },
            ],
            "contract_links": [
                {
                    "contract_id": "http::GET::/api/users",
                    "contract_type": "http",
                    "match_type": "exact",
                    "confidence": 0.75,
                    "provider_repo": "backend",
                    "provider_file": "routes.py",
                    "provider_symbol": "get_users",
                    "consumer_repo": "frontend",
                    "consumer_file": "client.ts",
                    "consumer_symbol": "fetchUsers",
                    "provider_service": "services/api",
                    "consumer_service": "services/web",
                    "provider_symbol_id": "routes.py::get_users",
                    "consumer_symbol_id": "client.ts::fetchUsers",
                },
            ],
        },
    )

    # Unmatched reasons live in the system graph, not in contracts.json.
    system_graph_path = tmp_path / "system_graph.json"
    _write_json(
        system_graph_path,
        {
            "version": 1,
            "generated_at": "2026-04-12T12:00:00Z",
            "nodes": [],
            "edges": [],
            "diagnostics": {
                "unmatched_consumers": [
                    {
                        "repo": "backend",
                        "file_path": "ollama.py",
                        "contract_id": "http::POST::/api/embed",
                        "contract_type": "http",
                        "reason": "no_provider",
                    },
                ],
                "unmatched_by_reason": {"no_provider": 1},
            },
        },
    )

    return CrossRepoEnricher(
        cross_repo_path,
        contracts_path=contracts_path,
        system_graph_path=system_graph_path,
    )


def _create_workspace_repo_db(
    workspace_root: Path,
    repo_alias: str,
    *,
    health_rows: list[tuple[float, int]] | None = None,
) -> None:
    repo_dir = workspace_root / repo_alias / ".repowise"
    repo_dir.mkdir(parents=True)
    db_path = repo_dir / "wiki.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE repositories (id TEXT PRIMARY KEY, updated_at TEXT);
            CREATE TABLE graph_nodes (
                id TEXT PRIMARY KEY,
                node_type TEXT NOT NULL DEFAULT 'file',
                language TEXT,
                symbol_count INTEGER DEFAULT 0,
                is_test BOOLEAN NOT NULL DEFAULT 0
            );
            CREATE TABLE wiki_pages (
                id TEXT PRIMARY KEY, confidence REAL, freshness_status TEXT,
                page_type TEXT, provider_name TEXT
            );
            CREATE TABLE wiki_symbols (id TEXT PRIMARY KEY);
            CREATE TABLE git_metadata (
                id TEXT PRIMARY KEY,
                repository_id TEXT,
                file_path TEXT,
                churn_percentile REAL,
                is_hotspot INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE health_file_metrics (
                id TEXT PRIMARY KEY,
                repository_id TEXT,
                file_path TEXT,
                code_origin TEXT,
                is_test INTEGER,
                score REAL NOT NULL,
                nloc INTEGER NOT NULL
            );
            INSERT INTO repositories (id, updated_at)
                VALUES ('repo-backend', '2026-10-20 19:21:15');
            INSERT INTO graph_nodes (id, node_type, language, symbol_count) VALUES
                ('src/a.py', 'file', 'python', 2),
                ('src/b.py', 'file', 'python', 3),
                ('src/a.py::Foo', 'symbol', 'python', 0),
                ('src/a.py::Foo.bar', 'symbol', 'python', 0),
                ('src/b.py::baz', 'symbol', 'python', 0);
            INSERT INTO wiki_symbols (id) VALUES ('sym-foo'), ('sym-bar'), ('sym-baz');
            INSERT INTO wiki_pages (id, confidence, freshness_status) VALUES
                ('page-a', 0.8, 'fresh'),
                ('page-b', 0.6, 'stale'),
                ('page-gone', 0.0, 'tombstone');
            INSERT INTO git_metadata (id, churn_percentile, is_hotspot) VALUES
                ('src/a.py', 0.95, 1),
                ('src/b.py', 0.10, 0);
            """
        )
        for idx, (score, nloc) in enumerate(health_rows or []):
            conn.execute(
                "INSERT INTO health_file_metrics (id, score, nloc) VALUES (?, ?, ?)",
                (f"metric-{idx}", score, nloc),
            )


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace
# ---------------------------------------------------------------------------


class TestGetWorkspace:
    @pytest.mark.asyncio
    async def test_single_repo_mode(self) -> None:
        """No workspace config → is_workspace=false."""
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        assert resp.status_code == 200
        data = resp.json()
        assert data["is_workspace"] is False
        assert data["repos"] == []
        assert data["default_repo"] is None

    @pytest.mark.asyncio
    async def test_workspace_mode(self, tmp_path: Path) -> None:
        """With workspace config → is_workspace=true, repos listed."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(
            ws_config=ws_config,
            enricher=enricher,
            workspace_root="/projects/myworkspace",
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        assert resp.status_code == 200
        data = resp.json()
        assert data["is_workspace"] is True
        assert len(data["repos"]) == 2
        assert data["repos"][0]["alias"] == "backend"
        assert data["repos"][0]["is_primary"] is True
        assert data["default_repo"] == "backend"
        assert data["workspace_root"] == "/projects/myworkspace"

    @pytest.mark.asyncio
    async def test_repo_entry_counts_fresh_pages(self, tmp_path: Path) -> None:
        """Freshness comes from page status; doc_coverage_pct is mean confidence.

        Both over the pages the wiki holds: the tombstone is not a page."""
        _create_workspace_repo_db(tmp_path, "backend")
        app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        backend = next(r for r in resp.json()["repos"] if r["alias"] == "backend")
        assert (backend["page_count"], backend["fresh_page_count"]) == (2, 1)
        assert backend["doc_coverage_pct"] == 70.0

    @pytest.mark.asyncio
    async def test_repo_entry_says_whether_the_index_is_behind_its_checkout(
        self, tmp_path: Path
    ) -> None:
        """Behind, current and unknown are three answers, never two."""
        indexed, moved = "a" * 40, "b" * 40
        _create_workspace_repo_db(tmp_path, "backend")
        _create_workspace_repo_db(tmp_path, "frontend")
        for alias, head in (("backend", moved), ("frontend", indexed)):
            _write_json(
                tmp_path / alias / ".repowise" / "state.json", {"last_sync_commit": indexed}
            )
            (tmp_path / alias / ".git").mkdir()
            (tmp_path / alias / ".git" / "HEAD").write_text(head + "\n", encoding="utf-8")
        app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            repos = {r["alias"]: r for r in (await c.get("/api/workspace")).json()["repos"]}
        assert repos["backend"]["index_behind"] is True
        assert (repos["backend"]["indexed_commit"], repos["backend"]["live_head"]) == (
            indexed[:12],
            moved[:12],
        )
        assert repos["frontend"]["index_behind"] is False

        # No checkout to compare against: unknown, not current.
        (tmp_path / "frontend" / ".git" / "HEAD").unlink()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            repos = {r["alias"]: r for r in (await c.get("/api/workspace")).json()["repos"]}
        assert repos["frontend"]["index_behind"] is None

    @pytest.mark.asyncio
    async def test_member_stats_are_read_again_only_after_the_index_moves(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A live read is kept while the member's wiki.db and state file stay put."""
        _create_workspace_repo_db(tmp_path, "backend")
        db = tmp_path / "backend" / ".repowise" / "wiki.db"
        reads: list[Path] = []

        def read(path: Path) -> dict:
            reads.append(path)
            return query_repo_stats(path)

        monkeypatch.setattr(workspace, "query_repo_stats", read)
        ws_config = _make_ws_config()
        first = workspace._member_stats(ws_config, tmp_path)
        assert workspace._member_stats(ws_config, tmp_path) == first
        assert reads.count(db.resolve()) == 1

        with sqlite3.connect(str(db)) as conn:
            conn.execute("INSERT INTO wiki_pages VALUES ('p9', 0.5, 'fresh', NULL, NULL)")
        again = workspace._member_stats(ws_config, tmp_path)
        assert reads.count(db.resolve()) == 2
        assert again["backend"]["page_count"] == first["backend"]["page_count"] + 1

    @pytest.mark.asyncio
    async def test_cross_repo_summary(self, tmp_path: Path) -> None:
        """Enricher data populates cross_repo_summary."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        data = resp.json()
        assert data["cross_repo_summary"]["co_change_count"] == 1
        assert data["cross_repo_summary"]["package_dep_count"] == 1
        assert data["cross_repo_summary"]["package_diagnostic_count"] == 0
        assert data["cross_repo_summary"]["package_diagnostics_emitted"] == 0
        assert data["cross_repo_summary"]["package_diagnostic_codes"] == []

    @pytest.mark.asyncio
    async def test_contract_summary(self, tmp_path: Path) -> None:
        """Enricher contract data populates contract_summary."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        data = resp.json()
        assert data["contract_summary"]["total_contracts"] == 4
        assert data["contract_summary"]["total_links"] == 1
        assert data["contract_summary"]["links_between_repos"] == 1
        assert data["contract_summary"]["by_type"]["http"] == 3

    @pytest.mark.asyncio
    async def test_no_enricher(self) -> None:
        """Workspace config but no enricher → summaries are null."""
        ws_config = _make_ws_config()
        app = _make_workspace_app(ws_config=ws_config)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace")
        data = resp.json()
        assert data["is_workspace"] is True
        assert data["cross_repo_summary"] is None
        assert data["contract_summary"] is None


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace/contracts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["contracts", "co-changes", "test-impact", "breaking-changes", "conformance"])
async def test_unknown_repo(route):
    config = _make_ws_config()
    config.get_repo.return_value = None
    app = _make_workspace_app(ws_config=config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/workspace/{route}", params={"repo": "nope", "file": "a.py"})
    assert response.status_code == 404
    assert response.json()["detail"] == "Unknown repo alias 'nope' in workspace."


@pytest.mark.asyncio
async def test_contract_filters_without_rows():
    config = _make_ws_config()
    config.get_repo.return_value = config.repos[0]
    app = _make_workspace_app(ws_config=config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        invalid = await client.get("/api/workspace/contracts?role=chef")
        valid = await client.get("/api/workspace/contracts?repo=backend")
    assert invalid.status_code == 422
    assert valid.status_code == 200
    assert valid.json()["contracts"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["contracts", "co-changes", "test-impact", "breaking-changes", "conformance"])
async def test_empty_repo_without_rows(route):
    config = _make_ws_config()
    config.get_repo.return_value = None
    app = _make_workspace_app(ws_config=config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get(f"/api/workspace/{route}", params={"repo": "", "file": "a.py"})
    assert response.status_code == 200
    config.get_repo.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "params", "total_key", "expected_total"),
    [
        ("contracts", {"repo": ""}, "total_contracts", 4),
        ("contracts", {"role": ""}, "total_contracts", 4),
        ("contracts", {"repo": "", "role": ""}, "total_contracts", 4),
        ("co-changes", {"repo": ""}, "total", 1),
    ],
)
async def test_empty_filters_return_unfiltered_rows(tmp_path, route, params, total_key, expected_total):
    config = _make_ws_config()
    config.get_repo.return_value = None
    app = _make_workspace_app(ws_config=config, enricher=_make_enricher(tmp_path))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        unfiltered = await client.get(f"/api/workspace/{route}")
        response = await client.get(f"/api/workspace/{route}", params=params)
    assert response.status_code == 200
    assert response.json()[total_key] == expected_total
    assert response.json() == unfiltered.json()
    config.get_repo.assert_not_called()


class TestGetContracts:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        """404 when not in workspace mode."""
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_returns_all(self, tmp_path: Path) -> None:
        """Returns all contracts and links."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_contracts"] == 4
        assert data["total_links"] == 1
        assert len(data["contracts"]) == 4
        assert len(data["links"]) == 1

    @pytest.mark.asyncio
    async def test_filter_by_type(self, tmp_path: Path) -> None:
        """Filter by contract_type returns only matching."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts", params={"contract_type": "grpc"})
        data = resp.json()
        assert data["total_contracts"] == 1
        assert data["contracts"][0]["contract_type"] == "grpc"
        assert data["total_links"] == 0  # no gRPC links in fixture

    @pytest.mark.asyncio
    async def test_filter_by_repo(self, tmp_path: Path) -> None:
        """Filter by repo returns only that repo's contracts."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts", params={"repo": "frontend"})
        data = resp.json()
        assert data["total_contracts"] == 1
        assert data["contracts"][0]["repo"] == "frontend"

    @pytest.mark.asyncio
    async def test_filter_by_role(self, tmp_path: Path) -> None:
        """Filter by role returns only providers or consumers."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts", params={"role": "provider"})
        data = resp.json()
        assert data["total_contracts"] == 2
        assert all(c["role"] == "provider" for c in data["contracts"])

    @pytest.mark.asyncio
    async def test_no_enricher(self) -> None:
        """Workspace mode but no enricher → empty response."""
        ws_config = _make_ws_config()
        app = _make_workspace_app(ws_config=ws_config)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_contracts"] == 0
        assert data["total_links"] == 0

    @pytest.mark.asyncio
    async def test_search_matches_every_term_across_fields(self, tmp_path: Path) -> None:
        """``q`` is case-insensitive and every term must match somewhere."""
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            by_path = (await c.get("/api/workspace/contracts", params={"q": "USERS"})).json()
            by_file_and_repo = (
                await c.get("/api/workspace/contracts", params={"q": "client.ts frontend"})
            ).json()
            no_hit = (await c.get("/api/workspace/contracts", params={"q": "users grpc"})).json()
        assert by_path["total_contracts"] == 2
        assert by_path["total_links"] == 1
        assert [r["file_path"] for r in by_file_and_repo["contracts"]] == ["client.ts"]
        assert no_hit["total_contracts"] == 0
        assert no_hit["total_links"] == 0

    @pytest.mark.asyncio
    async def test_filter_by_linked(self, tmp_path: Path) -> None:
        """``linked`` splits contracts by whether their own side sits on a link."""
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yes = (await c.get("/api/workspace/contracts", params={"linked": "true"})).json()
            no = (
                await c.get(
                    "/api/workspace/contracts", params={"linked": "false", "role": "provider"}
                )
            ).json()
        assert {(r["repo"], r["file_path"]) for r in yes["contracts"]} == {
            ("backend", "routes.py"),
            ("frontend", "client.ts"),
        }
        assert [r["contract_id"] for r in no["contracts"]] == ["grpc::Auth/Login"]

    @pytest.mark.asyncio
    async def test_include_links_false_omits_rows_but_keeps_the_count(self, tmp_path: Path) -> None:
        """A pager that already holds the links can skip them; the total still counts."""
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            data = (
                await c.get("/api/workspace/contracts", params={"include_links": "false"})
            ).json()
        assert data["links"] == []
        assert data["total_links"] == 1
        assert data["total_contracts"] == 4


class TestContractWireFields:
    """The list endpoint carries everything but ``schema``."""

    @pytest.mark.asyncio
    async def test_entry_carries_line_symbol_id_and_meta(self, tmp_path: Path) -> None:
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        entry = next(e for e in resp.json()["contracts"] if e["symbol_name"] == "get_users")
        assert entry["line"] == 42
        assert entry["symbol_id"] == "routes.py::get_users"
        assert entry["meta"]["framework"] == "fastapi"

    @pytest.mark.asyncio
    async def test_entry_tolerates_a_row_without_them(self, tmp_path: Path) -> None:
        """A contract that never bound to a line still serializes."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        entry = next(e for e in resp.json()["contracts"] if e["symbol_name"] == "Login")
        assert entry["line"] is None
        assert entry["symbol_id"] is None
        assert entry["meta"] == {}

    @pytest.mark.asyncio
    async def test_schema_stays_off_the_list(self, tmp_path: Path) -> None:
        """``schema`` is the one field the list must not carry - it is the bulk."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        for entry in resp.json()["contracts"]:
            assert "schema" not in entry
            assert "contract_schema" not in entry

    @pytest.mark.asyncio
    async def test_link_carries_symbol_ids_and_provider_service(self, tmp_path: Path) -> None:
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts")
        link = resp.json()["links"][0]
        assert link["provider_service"] == "services/api"
        assert link["consumer_service"] == "services/web"
        assert link["provider_symbol_id"] == "routes.py::get_users"
        assert link["consumer_symbol_id"] == "client.ts::fetchUsers"


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace/contracts/detail
# ---------------------------------------------------------------------------


class TestGetContractDetail:
    @staticmethod
    def _app(tmp_path: Path):
        return _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))

    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "routes.py", "id": "http::GET::/api/users"},
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_provider_returns_schema_and_link(self, tmp_path: Path) -> None:
        """The whole point of the route: one contract, with its schema."""
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "routes.py", "id": "http::GET::/api/users"},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["contract"]["symbol_name"] == "get_users"
        assert data["contract_schema"]["source"] == "signature"
        assert data["contract_schema"]["response_fields"][0]["name"] == "id"
        assert len(data["links"]) == 1
        assert data["links"][0]["consumer_repo"] == "frontend"
        assert data["unmatched_reason"] is None

    @pytest.mark.asyncio
    async def test_consumer_side_finds_its_link(self, tmp_path: Path) -> None:
        """A consumer matches on the consumer columns, not the provider ones."""
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "frontend", "file": "client.ts", "id": "http::GET::/api/users"},
            )
        data = resp.json()
        assert data["contract"]["role"] == "consumer"
        assert len(data["links"]) == 1
        assert data["contract_schema"] is None
        assert data["unmatched_reason"] is None

    @pytest.mark.asyncio
    async def test_a_call_with_no_route_says_what_is_known_of_it(self, tmp_path: Path) -> None:
        call = _call_with_no_route("http::POST::/api/embed", "unused", "embed")
        enricher = _make_enricher(tmp_path)
        params = {"repo": "backend", "file": "ollama.py", "id": "http::POST::/api/embed"}
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            before = (await c.get("/api/workspace/contracts/detail", params=params)).json()
            enricher.get_diagnostics = lambda: {
                "unmatched_consumers": [{**call, "repo": "backend", "file_path": "ollama.py"}]
            }
            after = (await c.get("/api/workspace/contracts/detail", params=params)).json()
        assert before["missing_route"] is None
        assert after["missing_route"] == {**call["missing_route"], "line": None}

    @pytest.mark.asyncio
    async def test_unmatched_consumer_reports_its_reason(self, tmp_path: Path) -> None:
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "ollama.py", "id": "http::POST::/api/embed"},
            )
        data = resp.json()
        assert data["links"] == []
        assert data["unmatched_reason"] == "no_provider"

    @pytest.mark.asyncio
    async def test_orphan_provider_has_no_reason(self, tmp_path: Path) -> None:
        """A provider nobody calls is the normal state, not an unmatched one."""
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "auth.py", "id": "grpc::Auth/Login"},
            )
        data = resp.json()
        assert data["links"] == []
        assert data["unmatched_reason"] is None

    @pytest.mark.asyncio
    async def test_repo_is_part_of_the_identity(self, tmp_path: Path) -> None:
        """The same contract_id in the wrong repo is a miss, not the other row."""
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "frontend", "file": "routes.py", "id": "http::GET::/api/users"},
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_unknown_contract(self, tmp_path: Path) -> None:
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "nope.py", "id": "http::GET::/nope"},
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_missing_param_is_rejected(self, tmp_path: Path) -> None:
        """All three identity params are required."""
        transport = ASGITransport(app=self._app(tmp_path))
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/contracts/detail", params={"repo": "backend"})
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_no_enricher(self) -> None:
        """Workspace mode with no contract data is a 404, not an empty detail."""
        app = _make_workspace_app(ws_config=_make_ws_config())
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/contracts/detail",
                params={"repo": "backend", "file": "routes.py", "id": "http::GET::/api/users"},
            )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace/co-changes
# ---------------------------------------------------------------------------


class TestGetCoChanges:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        """404 when not in workspace mode."""
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_returns_all(self, tmp_path: Path) -> None:
        """Returns co-change pairs."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert len(data["co_changes"]) == 1
        assert data["co_changes"][0]["source_repo"] == "backend"
        assert data["co_changes"][0]["strength"] == 0.8

    @pytest.mark.asyncio
    async def test_filter_by_repo(self, tmp_path: Path) -> None:
        """Filter by repo returns matching pairs."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes", params={"repo": "backend"})
        data = resp.json()
        assert data["total"] == 1

    @pytest.mark.asyncio
    async def test_filter_by_repo_no_match(self, tmp_path: Path) -> None:
        """Filter by non-existent repo returns empty."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes", params={"repo": "nonexistent"})
        data = resp.json()
        assert data["total"] == 0
        assert data["co_changes"] == []

    @pytest.mark.asyncio
    async def test_min_strength_filter(self, tmp_path: Path) -> None:
        """min_strength filter excludes weak pairs."""
        ws_config = _make_ws_config()
        enricher = _make_enricher(tmp_path)
        app = _make_workspace_app(ws_config=ws_config, enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            # Our only co-change has strength 0.8 — filter above it
            resp = await c.get("/api/workspace/co-changes", params={"min_strength": "0.9"})
        data = resp.json()
        assert data["total"] == 0

    @pytest.mark.asyncio
    async def test_no_enricher(self) -> None:
        """Workspace mode but no enricher -> empty."""
        ws_config = _make_ws_config()
        app = _make_workspace_app(ws_config=ws_config)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("stored", "total_mined", "expected"),
        [
            (1, 1, None),  # nothing dropped
            (1, 9, "per_repo_pair"),  # trimmed below the global budget
            (MAX_EDGES, MAX_EDGES + 5, "total"),  # the workspace-wide cap stopped it
        ],
    )
    async def test_reports_which_cap_trimmed(
        self, tmp_path: Path, stored: int, total_mined: int, expected: str | None
    ) -> None:
        """The page words its scope from the cap that applied, not a guess."""
        enricher = _make_enricher(tmp_path)
        row = enricher._co_changes[0]
        enricher._co_changes = [dict(row, source_file=f"f{i}.py") for i in range(stored)]
        enricher._total_co_changes = total_mined
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            # A filter narrower than the overlay must not change the verdict.
            resp = await c.get("/api/workspace/co-changes", params={"limit": 1})
        data = resp.json()
        assert data["truncated_by"] == expected
        assert data["per_repo_pair_cap"] == MAX_EDGES_PER_REPO_PAIR
        assert data["total_cap"] == MAX_EDGES


class TestGetCoChangeStructure:
    @staticmethod
    async def _get(tmp_path: Path, **params: str) -> dict:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get("/api/workspace/co-changes/structure", params=params)
        assert resp.status_code == 200
        return resp.json()

    @pytest.mark.asyncio
    async def test_pair_linked_by_contract(self, tmp_path: Path) -> None:
        """Either orientation of the pair finds the link between the two files."""
        data = await self._get(
            tmp_path,
            source_repo="frontend",
            source_file="client.ts",
            target_repo="backend",
            target_file="routes.py",
        )
        assert [lk["contract_id"] for lk in data["pair_links"]] == ["http::GET::/api/users"]
        assert data["repo_links_total"] == 1
        assert data["repo_links_by_type"] == {"http": 1}
        assert data["source_file_links"] == 1
        assert data["target_file_links"] == 1

    @pytest.mark.asyncio
    async def test_pair_with_no_declared_link(self, tmp_path: Path) -> None:
        """A pair the contracts do not connect still reports the repo-level links."""
        data = await self._get(
            tmp_path,
            source_repo="backend",
            source_file="api/routes.py",
            target_repo="frontend",
            target_file="src/client.ts",
        )
        assert data["pair_links"] == []
        assert data["repo_links_total"] == 1
        assert data["source_file_links"] == 0
        assert data["target_file_links"] == 0

    @pytest.mark.asyncio
    async def test_all_four_params_required(self, tmp_path: Path) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/co-changes/structure", params={"source_repo": "backend"}
            )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace/graph
# ---------------------------------------------------------------------------


class TestGetWorkspaceGraph:
    @pytest.mark.asyncio
    async def test_uses_canonical_health_score_from_repo_metrics(self, tmp_path: Path) -> None:
        ws_config = _make_ws_config()
        _create_workspace_repo_db(
            tmp_path,
            "backend",
            health_rows=[(2.0, 10), (9.0, 30)],
        )
        app = _make_workspace_app(
            ws_config=ws_config,
            workspace_root=str(tmp_path),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/graph")

        assert resp.status_code == 200
        backend = next(n for n in resp.json()["nodes"] if n["name"] == "backend")
        assert backend["health_score"] == 72.5

    @pytest.mark.asyncio
    async def test_no_health_score_when_repo_metrics_are_missing(
        self,
        tmp_path: Path,
    ) -> None:
        """Doc confidence and hotspots are not code health, so no score stands in."""
        ws_config = _make_ws_config()
        _create_workspace_repo_db(tmp_path, "backend")
        app = _make_workspace_app(
            ws_config=ws_config,
            workspace_root=str(tmp_path),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/graph")

        assert resp.status_code == 200
        backend = next(n for n in resp.json()["nodes"] if n["name"] == "backend")
        assert backend["health_score"] is None
        assert "health_score_source" not in backend

    @pytest.mark.asyncio
    async def test_weights_a_zero_nloc_file_as_one_line(self, tmp_path: Path) -> None:
        """A zero-nloc row still counts once, rather than dropping out of the average.

        The score is a weighted mean over nloc, so a naive weight would let an
        empty file contribute nothing. Both scores here would otherwise average
        to 80.0; the clamped weight is what makes it 60.0.
        """
        ws_config = _make_ws_config()
        _create_workspace_repo_db(
            tmp_path,
            "backend",
            health_rows=[(4.0, 0), (8.0, 1)],
        )
        app = _make_workspace_app(
            ws_config=ws_config,
            workspace_root=str(tmp_path),
        )
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/graph")

        assert resp.status_code == 200
        backend = next(n for n in resp.json()["nodes"] if n["name"] == "backend")
        assert backend["health_score"] == 60.0


# ---------------------------------------------------------------------------
# Tests — query_repo_stats
# ---------------------------------------------------------------------------


class TestQueryRepoStats:
    def _make_wiki_db(
        self,
        db_path: Path,
        rows: list[tuple[int, float]],
        *,
        graph_nodes: list[tuple[str, str, str]] | None = None,
    ) -> None:
        """Create a minimal wiki.db with a git_metadata table.

        ``rows`` is a list of ``(is_hotspot, churn_percentile)`` tuples.
        churn_percentile is stored on the real 0.0-1.0 scale.

        ``graph_nodes`` is an optional list of ``(node_id, node_type, language)``
        tuples inserted into ``graph_nodes``, letting a test model the mix of
        file and symbol rows the real table contains.
        """
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(db_path)) as conn:
            # query_repo_stats reads several tables before the hotspot count;
            # a missing table aborts the whole block, so create the minimal set.
            conn.executescript(
                """
                CREATE TABLE repositories (id TEXT PRIMARY KEY, updated_at TEXT);
                CREATE TABLE graph_nodes (
                    id TEXT PRIMARY KEY,
                    node_type TEXT NOT NULL DEFAULT 'file',
                    language TEXT,
                    symbol_count INTEGER DEFAULT 0,
                    is_test BOOLEAN NOT NULL DEFAULT 0
                );
                CREATE TABLE wiki_pages (
                    id TEXT PRIMARY KEY, confidence REAL, freshness_status TEXT,
                    page_type TEXT, provider_name TEXT
                );
                CREATE TABLE wiki_symbols (id TEXT PRIMARY KEY);
                CREATE TABLE git_metadata (
                    id TEXT PRIMARY KEY,
                    repository_id TEXT,
                    file_path TEXT,
                    is_hotspot INTEGER NOT NULL DEFAULT 0,
                    churn_percentile REAL NOT NULL DEFAULT 0.0
                );
                CREATE TABLE health_file_metrics (
                    id TEXT PRIMARY KEY,
                    repository_id TEXT,
                    file_path TEXT,
                    code_origin TEXT,
                    is_test INTEGER
                );
                INSERT INTO repositories (id) VALUES ('repo-1');
                """
            )
            for idx, (is_hotspot, churn) in enumerate(rows):
                conn.execute(
                    "INSERT INTO git_metadata (id, repository_id, file_path, is_hotspot,"
                    " churn_percentile) VALUES (?, 'repo-1', ?, ?, ?)",
                    (f"g{idx}", f"src/f{idx}.py", is_hotspot, churn),
                )
            for node_id, node_type, language in graph_nodes or []:
                conn.execute(
                    "INSERT INTO graph_nodes (id, node_type, language) VALUES (?, ?, ?)",
                    (node_id, node_type, language),
                )

    @pytest.mark.parametrize(
        ("snapshots", "expected"),
        [
            ([("2026-12-10", 7.4, 5), ("2026-12-12", 7.8, 5), ("2026-12-20", 8.1, 5)], 78.0),
            # The scoring changed in between, so the scores do not compare.
            ([("2026-12-12", 7.8, 4), ("2026-12-20", 8.1, 5)], None),
            # Nothing scored since, and nothing scored by then.
            ([("2026-12-12", 7.8, 5)], None),
            ([("2026-12-20", 8.1, 5)], None),
        ],
    )
    def test_health_before(self, tmp_path: Path, snapshots, expected) -> None:
        db_path = tmp_path / "wiki.db"
        with closing(sqlite3.connect(str(db_path))) as conn, conn:
            conn.execute(
                "CREATE TABLE health_snapshots"
                " (id TEXT, taken_at TEXT, average_health REAL, analyzer_version INTEGER)"
            )
            conn.executemany(
                "INSERT INTO health_snapshots VALUES (?1, ?1 || ' 10:00:00.000000', ?2, ?3)",
                snapshots,
            )
        assert health_before(db_path, datetime(2026, 12, 14)) == expected
        assert health_before(tmp_path / "none.db", datetime(2026, 12, 14)) is None

    @pytest.mark.parametrize(
        ("provider", "written"), [("template", False), ("openai", True), (None, None)]
    )
    def test_says_whether_a_model_wrote_the_overview(self, tmp_path: Path, provider, written) -> None:
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(db_path, rows=[(1, 0.99)])
        with closing(sqlite3.connect(str(db_path))) as conn, conn:
            if provider:
                conn.execute(
                    "INSERT INTO wiki_pages VALUES ('p', 1.0, 'fresh', 'repo_overview', ?)",
                    (provider,),
                )
        stats = query_repo_stats(db_path)
        assert stats["overview_written"] is written
        assert stats["hotspot_count"] == 1

    def test_hotspot_count_uses_is_hotspot_flag(self, tmp_path: Path) -> None:
        """hotspot_count reflects the canonical is_hotspot column.

        Regression for #440: the old ``churn_percentile >= 90`` predicate
        never matched because churn_percentile is stored on a 0.0-1.0 scale,
        so every repo reported 0 hotspots. The high churn values here would
        all read as < 1.0, proving the count comes from is_hotspot.
        """
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(
            db_path,
            rows=[(1, 0.99), (1, 0.95), (0, 0.10)],
        )

        stats = query_repo_stats(db_path)

        assert stats["hotspot_count"] == 2

    def test_hotspot_count_on_a_store_without_origins(self, tmp_path: Path) -> None:
        """A store from before health rows carried an origin still counts its flags."""
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(db_path, rows=[(1, 0.99), (1, 0.95), (0, 0.10)])
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute("DROP TABLE health_file_metrics")

        assert query_repo_stats(db_path)["hotspot_count"] == 2

    def test_hotspot_count_leaves_out_held_origins(self, tmp_path: Path) -> None:
        """The workspace card counts the hotspots the Code Health list shows:
        a hotspot whose stored origin the list holds out (a test here) is not one."""
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(db_path, rows=[(1, 0.99), (1, 0.95), (0, 0.10)])
        with sqlite3.connect(str(db_path)) as conn:
            conn.execute(
                "INSERT INTO health_file_metrics (id, repository_id, file_path, code_origin)"
                " VALUES ('h0', 'repo-1', 'src/f0.py', 'test')"
            )

        assert query_repo_stats(db_path)["hotspot_count"] == 1

    def test_symbol_count_is_the_symbol_index(self, tmp_path: Path) -> None:
        """The figure `/api/repos/{id}/stats` reports: symbol index rows, not
        the per-file emission counts (5 here)."""
        _create_workspace_repo_db(tmp_path, "backend")

        stats = query_repo_stats(tmp_path / "backend" / ".repowise" / "wiki.db")

        assert stats["symbol_count"] == 3

    def test_hotspot_count_zero_when_no_hotspots(self, tmp_path: Path) -> None:
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(db_path, rows=[(0, 0.99), (0, 0.80)])

        stats = query_repo_stats(db_path)

        assert stats["hotspot_count"] == 0

    def test_file_count_excludes_symbol_nodes(self, tmp_path: Path) -> None:
        """Regression: graph_nodes stores file *and* symbol rows.

        file_count must only count node_type='file' rows. Previously an
        unfiltered COUNT(*) inflated the number by every symbol (function,
        class, etc.) indexed alongside each file — roughly 10x on real repos.
        """
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(
            db_path,
            rows=[],
            graph_nodes=[
                ("src/a.py", "file", "python"),
                ("src/b.py", "file", "python"),
                ("src/c.py", "file", "python"),
                # Every file contributes several symbol rows to the same table.
                ("src/a.py::Foo", "symbol", "python"),
                ("src/a.py::Foo.bar", "symbol", "python"),
                ("src/a.py::Foo.baz", "symbol", "python"),
                ("src/b.py::qux", "symbol", "python"),
                ("src/b.py::quux", "symbol", "python"),
                ("src/c.py::corge", "symbol", "python"),
                # Import targets: a package and a path traversal never parsed.
                ("external:os", "file", "external"),
                ("src/generated", "file", "unknown"),
            ],
        )

        stats = query_repo_stats(db_path)

        assert stats["file_count"] == 3

    def test_top_language_excludes_symbol_nodes(self, tmp_path: Path) -> None:
        """Regression: top-language must be derived from file rows only.

        A language with fewer files can still "win" on an unfiltered count
        if its files happen to contain lots of symbol rows. Here Python has
        more files (3) than JavaScript (1), but JavaScript's single file has
        many more symbol rows — an unfiltered query would incorrectly pick
        JavaScript as the top language.
        """
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(
            db_path,
            rows=[],
            graph_nodes=[
                ("src/a.py", "file", "python"),
                ("src/b.py", "file", "python"),
                ("src/c.py", "file", "python"),
                ("src/dense.js", "file", "javascript"),
                ("src/dense.js::f1", "symbol", "javascript"),
                ("src/dense.js::f2", "symbol", "javascript"),
                ("src/dense.js::f3", "symbol", "javascript"),
                ("src/dense.js::f4", "symbol", "javascript"),
                ("src/dense.js::f5", "symbol", "javascript"),
            ],
        )

        top_language = query_repo_stats(db_path)["top_language"]

        assert top_language == "python"

    def test_top_language_is_not_the_language_of_the_tests(self, tmp_path: Path) -> None:
        db_path = tmp_path / ".repowise" / "wiki.db"
        files = ["main.go", "tests/a.py", "tests/b.py"]
        self._make_wiki_db(
            db_path,
            rows=[],
            graph_nodes=[(f, "file", "go" if f.endswith(".go") else "python") for f in files],
        )
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE graph_nodes SET is_test = 1 WHERE id LIKE 'tests/%'")

        assert query_repo_stats(db_path)["top_language"] == "go"

    def test_top_language_ignores_import_targets(self, tmp_path: Path) -> None:
        """A repo importing more packages than it has files is not written in "external"."""
        db_path = tmp_path / ".repowise" / "wiki.db"
        self._make_wiki_db(
            db_path,
            rows=[],
            graph_nodes=[
                ("src/a.py", "file", "python"),
                ("external:os", "file", "external"),
                ("external:sys", "file", "external"),
            ],
        )

        assert query_repo_stats(db_path)["top_language"] == "python"

    @pytest.mark.parametrize(
        ("languages", "expected"),
        [
            pytest.param(
                ["python", "python", "markdown", "markdown", "markdown"], "python", id="docs"
            ),
            pytest.param(["python", "python", "go", "go", "markdown"], "go", id="tie"),
            pytest.param(["json", "markdown", "markdown"], "markdown", id="docs-only"),
        ],
    )
    def test_top_language_agrees_with_the_overview(
        self, tmp_path: Path, languages: list[str], expected: str
    ) -> None:
        """The overview's first code language; the most common one with no code."""
        db_path = tmp_path / ".repowise" / "wiki.db"
        nodes = [(f"f{i}", "file", language) for i, language in enumerate(languages)]
        self._make_wiki_db(db_path, rows=[], graph_nodes=nodes)

        mix = file_mix({"node_id": path, "language": language} for path, _, language in nodes)
        ranked = mix["languages"] or mix["docs_config_languages"]

        assert query_repo_stats(db_path)["top_language"] == expected == ranked[0]["language"]


# ---------------------------------------------------------------------------
# GET /api/workspace/system-graph + /diagnostics
# ---------------------------------------------------------------------------


def _make_system_graph_enricher(tmp_path: Path) -> CrossRepoEnricher:
    """Enricher backed by a real, core-built system graph artifact."""
    from repowise.core.workspace.contracts import Contract, ContractLink
    from repowise.core.workspace.cross_repo import CrossRepoOverlay, CrossRepoPackageDep
    from repowise.core.workspace.system_graph import build_system_graph

    contracts = [
        Contract(
            repo="backend",
            contract_id="http::GET::/api/users",
            contract_type="http",
            role="provider",
            file_path="routes.py",
            symbol_name="get_users",
            confidence=0.85,
        ),
        Contract(
            repo="frontend",
            contract_id="http::GET::/api/users",
            contract_type="http",
            role="consumer",
            file_path="client.ts",
            symbol_name="fetchUsers",
            confidence=0.75,
        ),
        Contract(
            repo="backend",
            contract_id="http::GET::/orphan",
            contract_type="http",
            role="provider",
            file_path="routes.py",
            symbol_name="orphan",
            confidence=0.85,
        ),
    ]
    links = [
        ContractLink(
            contract_id="http::GET::/api/users",
            contract_type="http",
            match_type="exact",
            confidence=0.75,
            provider_repo="backend",
            provider_file="routes.py",
            provider_symbol="get_users",
            provider_service=None,
            consumer_repo="frontend",
            consumer_file="client.ts",
            consumer_symbol="fetchUsers",
            consumer_service=None,
        ),
    ]
    overlay = CrossRepoOverlay(
        package_deps=[
            CrossRepoPackageDep(
                source_repo="frontend",
                target_repo="backend",
                source_manifest="package.json",
                kind="npm_local_path",
            ),
        ]
    )
    graph = build_system_graph(contracts, links, overlay, {}, generated_at="t")

    _write_json(tmp_path / "system_graph.json", graph.to_dict())
    return CrossRepoEnricher(
        tmp_path / "cross_repo_edges.json",
        system_graph_path=tmp_path / "system_graph.json",
    )


class TestGetSystemGraph:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/system-graph")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_empty_when_no_graph(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/system-graph")
        assert resp.status_code == 200
        assert resp.json()["nodes"] == []

    @pytest.mark.asyncio
    async def test_returns_nodes_and_typed_edges(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/system-graph")
        assert resp.status_code == 200
        data = resp.json()
        assert {n["id"] for n in data["nodes"]} == {"backend", "frontend"}
        kinds = {(e["source"], e["target"], e["kind"]) for e in data["edges"]}
        assert ("frontend", "backend", "http") in kinds  # consumer -> provider
        assert ("frontend", "backend", "package") in kinds  # dependent -> dependency
        assert {(e["kind"], e["family"]) for e in data["edges"]} == {
            ("http", "runtime"),
            ("package", "build"),
        }
        assert data["groups"] == []  # two services: too few to group
        assert {n["group"] for n in data["nodes"]} == {None}
        assert "diagnostics" in data
        assert data["declared_packages"] == []
        assert all("contract_refs" in e and "ref_count" not in e for e in data["edges"])

    @pytest.mark.asyncio
    async def test_both_views_serve_the_declared_packages(self, tmp_path: Path) -> None:
        _make_system_graph_enricher(tmp_path)
        path = tmp_path / "system_graph.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        row = {
            "repo": "backend",
            "source": "backend::api",
            "source_service": "backend::api",
            "source_package": "api",
            "source_folder": "api",
            "target": None,
            "target_service": "backend::libs/core",
            "target_package": "core",
            "target_folder": "libs/core",
            "manifest": "api/pyproject.toml",
        }
        raw["declared_packages"] = [row]
        _write_json(path, raw)
        enricher = CrossRepoEnricher(tmp_path / "cross_repo_edges.json", system_graph_path=path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            full = (await c.get("/api/workspace/system-graph")).json()
            lean = (await c.get("/api/workspace/system-graph?view=map")).json()
        assert full["declared_packages"] == lean["declared_packages"] == [row]

    @pytest.mark.asyncio
    async def test_fills_family_on_an_older_artifact(self, tmp_path: Path) -> None:
        _make_system_graph_enricher(tmp_path)
        path = tmp_path / "system_graph.json"
        raw = json.loads(path.read_text(encoding="utf-8"))
        for edge in raw["edges"]:
            del edge["family"]
        _write_json(path, raw)
        enricher = CrossRepoEnricher(tmp_path / "cross_repo_edges.json", system_graph_path=path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            data = (await c.get("/api/workspace/system-graph")).json()
        assert {(e["kind"], e["family"]) for e in data["edges"]} == {
            ("http", "runtime"),
            ("package", "build"),
        }

    @pytest.mark.asyncio
    async def test_returns_service_groups(self, tmp_path: Path) -> None:
        from repowise.core.workspace.contracts import Contract
        from repowise.core.workspace.cross_repo import CrossRepoOverlay
        from repowise.core.workspace.system_graph import build_system_graph

        repos = [f"{fam}-{i}" for fam in ("billing", "search", "misc") for i in range(15)]
        contracts = [
            Contract(
                repo=r,
                contract_id=f"http::GET::/{r}",
                contract_type="http",
                role="provider",
                file_path="h.py",
                symbol_name="h",
                confidence=0.9,
            )
            for r in repos
        ]
        graph = build_system_graph(contracts, [], CrossRepoOverlay(), {})
        _write_json(tmp_path / "system_graph.json", graph.to_dict())
        enricher = CrossRepoEnricher(
            tmp_path / "cross_repo_edges.json", system_graph_path=tmp_path / "system_graph.json"
        )
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            data = (await c.get("/api/workspace/system-graph")).json()
        assert [g["id"] for g in data["groups"]] == ["name:billing", "name:misc", "name:search"]
        assert data["groups"][0] == {
            "id": "name:billing",
            "label": "billing",
            "source": "name",
            "member_count": 15,
        }
        assert {n["group"] for n in data["nodes"] if n["repo"].startswith("search")} == {
            "name:search"
        }

    @pytest.mark.asyncio
    async def test_map_view_is_lean(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            full = (await c.get("/api/workspace/system-graph")).json()
            resp = await c.get("/api/workspace/system-graph", params={"view": "map"})
        assert resp.status_code == 200
        lean = resp.json()
        assert "diagnostics" not in lean
        assert [n["id"] for n in lean["nodes"]] == [n["id"] for n in full["nodes"]]
        assert [e["id"] for e in lean["edges"]] == [e["id"] for e in full["edges"]]
        http = next(e for e in lean["edges"] if e["kind"] == "http")
        assert http["contract_refs"] is None
        assert http["ref_count"] == 1
        assert lean["groups"] == full["groups"]
        assert all("family" in e for e in lean["edges"])

    @pytest.mark.asyncio
    async def test_map_view_empty_when_no_graph(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/system-graph", params={"view": "map"})
            bad = await c.get("/api/workspace/system-graph", params={"view": "nope"})
        assert resp.status_code == 200
        assert resp.json() == {
            "version": 1,
            "generated_at": "",
            "nodes": [],
            "edges": [],
            "groups": [],
            "declared_packages": [],
        }
        assert bad.status_code == 422


class TestGetBlastRadius:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/blast-radius", params={"target": "backend"})
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_empty_when_no_graph(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/blast-radius", params={"target": "backend"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["impacted"] == []
        assert data["unresolved_targets"] == ["backend"]

    @pytest.mark.asyncio
    async def test_changing_provider_impacts_consumer(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/blast-radius", params={"target": "backend"})
        assert resp.status_code == 200
        data = resp.json()
        # frontend consumes backend's http contract AND package-depends on it.
        assert "frontend" in {n["id"] for n in data["impacted"]}
        assert data["structural_count"] >= 1
        assert "frontend" in data["impacted_repos"]
        assert data["undetermined_targets"] == []
        assert data["evidence"]["state"] == "measured"

    @pytest.mark.asyncio
    async def test_architecture_states_its_evidence(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/architecture")
        assert resp.status_code == 200
        data = resp.json()
        assert data["score"] is not None
        assert data["evidence"]["state"] == "measured"

    @pytest.mark.asyncio
    async def test_architecture_without_a_graph_claims_no_score(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/architecture")
        assert resp.status_code == 200
        data = resp.json()
        assert data["score"] is None
        assert data["architecture_type"] == "undetermined"

    @pytest.mark.asyncio
    async def test_unresolved_target_reported(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/blast-radius", params={"target": "ghost"})
        data = resp.json()
        assert data["unresolved_targets"] == ["ghost"]
        assert data["impacted"] == []

    @pytest.mark.asyncio
    async def test_target_is_required(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config())
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/blast-radius")
        assert resp.status_code == 422  # missing required query param


class TestGetDiagnostics:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/diagnostics")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_reports_orphans_and_counts(self, tmp_path: Path) -> None:
        enricher = _make_system_graph_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/diagnostics")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_providers"] == 2
        assert data["total_consumers"] == 1
        assert data["total_links"] == 1
        assert len(data["orphan_providers"]) == 1
        assert data["orphan_providers"][0]["contract_id"] == "http::GET::/orphan"

    def test_extraction_diagnostics_schema_matches_core_payload(self) -> None:
        diagnostics = ExtractionDiagnostics()
        payload = diagnostics.to_dict()

        assert set(payload) == set(WorkspaceExtractionDiagnostics.model_fields)


# ---------------------------------------------------------------------------
# GET /api/workspace/actions
# ---------------------------------------------------------------------------


def _call_with_no_route(contract_id: str, usage: str, function: str | None = None) -> dict:
    return {
        "repo": "frontend",
        "file_path": "client.ts",
        "contract_id": contract_id,
        "contract_type": "http",
        "reason": "no_provider",
        "missing_route": {
            "repo": "backend",
            "commit": "0123456789abcdef",
            "function": function,
            "usage": usage,
            "used_in": ["pages/teams.ts"] if usage == "used" else [],
        },
    }


def _named(contract_id: str, symbol_name: str) -> dict:
    return {
        "repo": "frontend",
        "file_path": "client.ts",
        "contract_id": contract_id,
        "contract_type": "http",
        "role": "consumer",
        "symbol_name": symbol_name,
    }


@pytest.mark.parametrize(
    ("contract_id", "symbol_name", "path"),
    [
        ("http::GET::/oldteams", "axios:GET /oldTeams", "/oldTeams"),
        (
            "http::GET::/api/teams/{param}/allroles",
            "fetch:GET https://api.example.com/api/Teams/${teamId}/allRoles?${q}",
            "/api/Teams/{param}/allRoles",
        ),
        ("http::GET::/v1/oldteams", "fetch:GET ${BASE}/oldTeams", "/v1/oldTeams"),
        ("http::GET::/teams/{param}", "fetch:GET https://Teams/teams/${id}", None),
        ("http::GET::/v1/teams", "fetch:GET ${a ? b : c}/teams?to=/V1/Teams", None),
        ("http::GET::/teams", "fetch:GET /teams", None),
        ("http::GET::/teams", "", None),
    ],
)
def test_a_path_is_served_in_the_letter_case_of_the_code(contract_id, symbol_name, path) -> None:
    from repowise.core.workspace.reads import unmatched_paths

    call = _named(contract_id, symbol_name)
    found = unmatched_paths([call], [call])
    assert found == ({("frontend", "client.ts", contract_id): path} if path else {})
    assert unmatched_paths([call], []) == {}


class TestMissingRouteStep:
    @pytest.mark.asyncio
    async def test_the_step_and_the_row_name_the_path_as_the_code_writes_it(
        self, tmp_path: Path
    ) -> None:
        contract_id = "http::GET::/oldteams"
        _write_json(
            tmp_path / "contracts.json",
            {"version": 2, "contracts": [_named(contract_id, "axios:GET /oldTeams")]},
        )
        enricher = CrossRepoEnricher(
            tmp_path / "absent.json", contracts_path=tmp_path / "contracts.json"
        )
        rows = [_call_with_no_route(contract_id, "unknown")]
        enricher.get_diagnostics = lambda: {"unmatched_consumers": rows}
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            (step,) = (await c.get("/api/workspace/actions")).json()["cross_repo"]
            (row,) = (await c.get("/api/workspace/diagnostics")).json()["unmatched_consumers"]
        assert "`GET /oldTeams`" in step["impact"]
        assert (row["path"], row["contract_id"]) == ("/oldTeams", contract_id)

    @staticmethod
    async def _steps(rows: list[dict]) -> list[dict]:
        enricher = CrossRepoEnricher(Path("absent.json"))
        enricher.get_diagnostics = lambda: {"unmatched_consumers": rows}
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            return (await c.get("/api/workspace/actions")).json()["cross_repo"]

    @pytest.mark.asyncio
    async def test_a_call_that_is_only_unmatched_is_no_step(self) -> None:
        row = _call_with_no_route("http::GET::/teams", "unused")
        del row["missing_route"]
        assert await self._steps([row]) == []

    @pytest.mark.asyncio
    async def test_one_call(self) -> None:
        assert await self._steps([_call_with_no_route("http::GET::/teams", "unused", "f")]) == [
            {
                "kind": "missing_route",
                "title": "Check 1 call with no route",
                "impact": (
                    "`frontend` calls `GET /teams`. No route in `backend` fits, read at commit 0123456."
                    " Nothing in this workspace uses it, so it is probably a leftover."
                ),
                "count": 1,
                "repos": ["backend", "frontend"],
            }
        ]

    @pytest.mark.asyncio
    async def test_many_calls_name_three_and_count_each_use_that_was_proven(self) -> None:
        uses = ["unused", "unused", "used", "unknown", "tests_only"]
        rows = [_call_with_no_route(f"http::GET::/r{i}", u, "f") for i, u in enumerate(uses)]
        (step,) = await self._steps(rows)
        assert step["title"] == "Check 5 calls with no route"
        assert step["impact"] == (
            "`frontend` calls `GET /r0`, `GET /r1`, `GET /r2` and 2 more. No route in `backend` fits,"
            " read at commit 0123456. Nothing in this workspace uses 2 of them, so they are"
            " probably leftovers. Code outside tests uses 1 of them, so it may fail for users."
        )

    @pytest.mark.asyncio
    async def test_a_call_two_files_make_is_named_once(self) -> None:
        rows = [_call_with_no_route("http::GET::/teams", "unknown", "f") for _ in range(2)]
        rows[1]["file_path"] = "src/other.ts"
        (step,) = await self._steps(rows)
        assert step["count"] == 2
        assert step["impact"] == (
            "`frontend` calls `GET /teams` in 2 files. No route in `backend` fits,"
            " read at commit 0123456."
        )

    @pytest.mark.asyncio
    async def test_the_calls_not_named_are_counted_once_each(self) -> None:
        rows = [_call_with_no_route(f"http::GET::/r{i}", "unknown", "f") for i in range(4)]
        rows.append({**rows[3], "file_path": "src/other.ts"})
        (step,) = await self._steps(rows)
        assert "`GET /r2` and 1 more." in step["impact"]


# ---------------------------------------------------------------------------
# GET /api/workspace/breaking-changes
# ---------------------------------------------------------------------------


def _make_breaking_enricher(tmp_path: Path) -> CrossRepoEnricher:
    """Enricher backed by a real, core-built breaking-change report artifact."""
    from repowise.core.workspace.breaking_change import detect_breaking_changes
    from repowise.core.workspace.contracts import Contract, ContractLink, ContractStore

    prev = ContractStore(
        contracts=[
            Contract(
                repo="backend",
                contract_id="http::GET::/api/users",
                contract_type="http",
                role="provider",
                file_path="routes.py",
                symbol_name="get_users",
                confidence=0.85,
            ),
        ],
        contract_links=[
            ContractLink(
                contract_id="http::GET::/api/users",
                contract_type="http",
                match_type="exact",
                confidence=0.75,
                provider_repo="backend",
                provider_file="routes.py",
                provider_symbol="get_users",
                provider_service=None,
                consumer_repo="frontend",
                consumer_file="client.ts",
                consumer_symbol="fetchUsers",
                consumer_service=None,
            ),
        ],
    )
    report = detect_breaking_changes(prev, ContractStore(), generated_at="t")
    _write_json(tmp_path / "breaking_changes.json", report.to_dict())
    return CrossRepoEnricher(
        tmp_path / "cross_repo_edges.json",
        breaking_changes_path=tmp_path / "breaking_changes.json",
    )


class TestCrossRepoAction:
    """Do next's cross-repository work comes from the breaking-change report."""

    async def _cross_repo(
        self, tmp_path: Path, consumers: list[str], *, same_name: bool = False, **changed: str
    ) -> list[dict]:
        _make_breaking_enricher(tmp_path)
        path = tmp_path / "breaking_changes.json"
        report = json.loads(path.read_text(encoding="utf-8"))
        [change] = report["changes"]
        change.update(changed)
        change["impacted_consumers"] = [
            {**change["impacted_consumers"][0], "repo": repo, "same_name": same_name}
            for repo in consumers
        ]
        _write_json(path, report)
        app = _make_workspace_app(
            ws_config=_make_ws_config(),
            enricher=CrossRepoEnricher(
                tmp_path / "cross_repo_edges.json", breaking_changes_path=path
            ),
        )
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            return (await c.get("/api/workspace/actions")).json()["cross_repo"]

    @pytest.mark.asyncio
    async def test_names_the_repository_a_break_reaches(self, tmp_path: Path) -> None:
        [action] = await self._cross_repo(tmp_path, ["frontend"])
        assert action["count"] == 1
        assert action["repos"] == ["frontend"]
        assert action["impact"].endswith("is linked to: frontend.")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("consumers", [[], ["backend"]])
    async def test_a_break_no_other_repository_consumes_is_no_action(
        self, tmp_path: Path, consumers: list[str]
    ) -> None:
        assert await self._cross_repo(tmp_path, consumers) == []

    @pytest.mark.asyncio
    async def test_a_warning_with_a_consumer_is_a_change_to_check(self, tmp_path: Path) -> None:
        [action] = await self._cross_repo(tmp_path, ["frontend"], severity="warning")
        assert action["kind"] == "changed_contract"
        assert action["title"] == "Check 1 contract change that reaches another repository"

    @pytest.mark.asyncio
    async def test_a_table_only_named_alike_is_no_consumer(self, tmp_path: Path) -> None:
        assert await self._cross_repo(tmp_path, ["frontend"], same_name=True) == []

    @pytest.mark.asyncio
    async def test_schemas_that_could_not_be_compared_are_no_action(self, tmp_path: Path) -> None:
        kept = await self._cross_repo(
            tmp_path, ["frontend"], severity="warning", kind="schema_comparison_uncertain"
        )
        assert kept == []


class TestGetBreakingChanges:
    def test_response_model_preserves_comparison_evidence(self) -> None:
        from repowise.server.schemas.workspace import WorkspaceBreakingChange

        payload = WorkspaceBreakingChange(
            kind="field_enum_changed",
            severity="breaking",
            contract_id="http::POST::/orders",
            contract_type="http",
            provider_repo="api",
            provider_file="openapi.yaml",
            provider_symbol="openapi:POST /orders",
            detail="request enum narrowed",
            side="request",
            comparison_source="openapi",
            comparison_key="openapi-wire-v1",
            field_name="body.priority",
        ).model_dump(exclude_none=True)

        assert payload["side"] == "request"
        assert payload["comparison_source"] == "openapi"
        assert payload["comparison_key"] == "openapi-wire-v1"

    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/breaking-changes")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_empty_when_no_report(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/breaking-changes")
        assert resp.status_code == 200
        assert resp.json()["changes"] == []

    @pytest.mark.asyncio
    async def test_reports_removed_endpoint_with_consumer(self, tmp_path: Path) -> None:
        enricher = _make_breaking_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/breaking-changes")
        assert resp.status_code == 200
        data = resp.json()
        assert data["breaking_count"] == 1
        assert data["changes"][0]["kind"] == "removed_endpoint"
        assert data["changes"][0]["impacted_consumers"][0]["repo"] == "frontend"
        assert data["impacted_repos"] == ["frontend"]

    @pytest.mark.asyncio
    async def test_filter_by_repo_recomputes_rollups(self, tmp_path: Path) -> None:
        enricher = _make_breaking_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/breaking-changes", params={"repo": "nope"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["changes"] == []
        assert data["total"] == 0
        assert data["impacted_repos"] == []


# ---------------------------------------------------------------------------
# GET /api/workspace/conformance
# ---------------------------------------------------------------------------


def _make_conformance_enricher(tmp_path: Path) -> CrossRepoEnricher:
    """Enricher backed by a real, core-built conformance report artifact."""
    from repowise.core.workspace.config import ConformanceRule
    from repowise.core.workspace.conformance import build_conformance_report
    from repowise.core.workspace.system_graph import SystemEdge, SystemGraph, SystemNode

    graph = SystemGraph(
        nodes=[
            SystemNode(id="frontend", repo="frontend", service_path=None, name="frontend"),
            SystemNode(id="db", repo="db", service_path=None, name="db"),
        ],
        edges=[
            SystemEdge(
                id="frontend->db:http",
                source="frontend",
                target="db",
                kind="http",
                match_type="exact",
                confidence=1.0,
                weight=1,
                structural=True,
            ),
            SystemEdge(
                id="db->frontend:http",
                source="db",
                target="frontend",
                kind="http",
                match_type="exact",
                confidence=1.0,
                weight=1,
                structural=True,
            ),
        ],
    )
    report = build_conformance_report(
        graph,
        [
            ConformanceRule(source="frontend", target="db"),
            ConformanceRule(source="fronted", target="db"),
        ],
        generated_at="t",
    )
    _write_json(tmp_path / "conformance.json", report.to_dict())
    return CrossRepoEnricher(
        tmp_path / "cross_repo_edges.json",
        conformance_path=tmp_path / "conformance.json",
    )


class TestGetConformance:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/conformance")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_empty_when_no_report(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/conformance")
        assert resp.status_code == 200
        body = resp.json()
        assert body["violations"] == []
        assert body["cycles"] == []

    @pytest.mark.asyncio
    async def test_reports_violation_and_cycle(self, tmp_path: Path) -> None:
        enricher = _make_conformance_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/conformance")
        assert resp.status_code == 200
        data = resp.json()
        assert data["violation_count"] == 1
        assert data["cycle_count"] == 1
        assert data["violations"][0]["source"] == "frontend"
        assert data["violations"][0]["target"] == "db"
        assert set(data["violating_repos"]) == {"frontend", "db"}
        # A rule that matches no service is not one that nothing breaks.
        assert data["empty_matchers"] == [
            {"where": "Rule fronted !-> db", "matcher": "fronted", "suggestion": "frontend"}
        ]
        assert (data["matchers_not_checked"], data["renamed_matchers"]) == (None, [])
        assert data["pattern_changes"] == []

    @pytest.mark.asyncio
    async def test_filter_by_repo(self, tmp_path: Path) -> None:
        enricher = _make_conformance_enricher(tmp_path)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=enricher)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/conformance", params={"repo": "frontend"})
        assert resp.status_code == 200
        data = resp.json()
        # frontend participates in both the violation and the cycle
        assert data["violation_count"] == 1
        assert data["cycle_count"] == 1

        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/conformance", params={"repo": "unrelated"})
        data = resp.json()
        assert data["violation_count"] == 0
        assert data["cycle_count"] == 0


# ---------------------------------------------------------------------------
# Tests — per-repo query budget
# ---------------------------------------------------------------------------


class TestRepoQueryBudget:
    """Pin the per-repo sqlite cost of the workspace listing.

    Workspace repos each live in their own wiki.db, so unlike the dashboard's
    /api/repos/summary there is no shared table to GROUP BY and the total query
    count is necessarily O(repos). What must stay flat is the cost *per* repo:
    this fails if someone adds a query to the loop or reintroduces a second
    sweep over the same databases.
    """

    QUERIES_PER_REPO = 6
    CONNECTIONS_PER_REPO = 2

    def _config_for(self, aliases: list[str]):
        ws_config = MagicMock()
        repos = []
        for i, alias in enumerate(aliases):
            r = MagicMock()
            r.alias = alias
            r.path = f"./{alias}"
            r.is_primary = i == 0
            r.indexed_at = None
            r.last_commit_at_index = None
            repos.append(r)
        ws_config.repos = repos
        ws_config.default_repo = aliases[0]
        return ws_config

    async def _measure(self, tmp_path: Path, count: int) -> tuple[int, int]:
        """Return (statements, connections) for one GET /api/workspace."""
        root = tmp_path / f"ws{count}"
        aliases = [f"repo{i}" for i in range(count)]
        for alias in aliases:
            _create_workspace_repo_db(root, alias, health_rows=[(7.0, 100)])

        statements = 0
        connections = 0
        real_connect = sqlite3.connect

        def counting_connect(*args, **kwargs):
            nonlocal connections
            connections += 1
            conn = real_connect(*args, **kwargs)

            def trace(_stmt):
                nonlocal statements
                statements += 1

            conn.set_trace_callback(trace)
            return conn

        app = _make_workspace_app(
            ws_config=self._config_for(aliases),
            workspace_root=str(root),
        )
        transport = ASGITransport(app=app)
        with patch.object(sqlite3, "connect", counting_connect):
            async with AsyncClient(transport=transport, base_url="http://test") as c:
                resp = await c.get("/api/workspace")
        assert resp.status_code == 200
        assert len(resp.json()["repos"]) == count
        return statements, connections

    @pytest.mark.asyncio
    async def test_per_repo_cost_does_not_grow_with_repo_count(self, tmp_path: Path) -> None:
        two_stmts, two_conns = await self._measure(tmp_path, 2)
        six_stmts, six_conns = await self._measure(tmp_path, 6)

        assert two_stmts / 2 == six_stmts / 6, (
            f"per-repo statements moved from {two_stmts / 2} (2 repos) to "
            f"{six_stmts / 6} (6 repos) — the loop is doing more work per repo"
        )
        assert two_conns / 2 == six_conns / 6, (
            f"per-repo connections moved from {two_conns / 2} to {six_conns / 6}"
        )

    @pytest.mark.asyncio
    async def test_per_repo_cost_is_pinned(self, tmp_path: Path) -> None:
        """Pinned so "flat" has a value, and so a second sweep cannot slip back in.

        Six stats queries plus one weighted health average, over one connection
        for the stats block and one for the health read.
        """
        statements, connections = await self._measure(tmp_path, 3)
        assert statements == self.QUERIES_PER_REPO * 3
        assert connections == self.CONNECTIONS_PER_REPO * 3


def _store_member_stats(root: Path, aliases: list[str]) -> None:
    """What a workspace refresh writes for *aliases*: their current stats rows."""
    from repowise.core.workspace.repo_stats import stamped_member_stats
    from repowise.core.workspace.store import (
        RepoRows,
        WorkspaceStore,
        repo_stamp,
        store_path,
    )

    store = WorkspaceStore(store_path(root))
    for alias in aliases:
        repo = (root / alias).resolve()
        stamp, stats = stamped_member_stats(repo / ".repowise" / "wiki.db")
        rows = RepoRows(indexed=True, stats=stats, stats_stamp=stamp)
        store.replace_repo(alias, str(repo), repo_stamp(repo), rows)
    store.close()


@pytest.mark.asyncio
async def test_health_a_week_ago_is_read_only_when_asked_for(tmp_path: Path) -> None:
    _create_workspace_repo_db(tmp_path, "backend", health_rows=[(8.0, 10)])
    app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
    with patch.object(workspace, "health_before", return_value=75.0) as read:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            plain = (await c.get("/api/workspace")).json()["repos"][0]
            assert not read.called
            asked = (await c.get("/api/workspace", params={"week_ago": True})).json()["repos"][0]
    assert plain["health_week_ago"] is None
    assert asked["health_week_ago"] == 75.0


class TestMemberStatsFromTheStore:
    """The listing and graph read a current workspace store instead of every index."""

    async def _get(self, root: Path, url: str) -> dict:
        app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(root))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            resp = await c.get(url)
        assert resp.status_code == 200
        return resp.json()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("url", ["/api/workspace", "/api/workspace/graph"])
    async def test_store_response_equals_the_per_repo_reads(self, tmp_path: Path, url) -> None:
        _create_workspace_repo_db(tmp_path, "backend", health_rows=[(2.0, 10), (9.0, 30)])
        live = await self._get(tmp_path, url)
        _store_member_stats(tmp_path, ["backend"])

        with patch.object(sqlite3, "connect", wraps=sqlite3.connect) as connect:
            stored = await self._get(tmp_path, url)

        assert stored == live
        # One connection, the store's; no member index is opened.
        assert connect.call_count == 1
        assert "workspace.db" in str(connect.call_args.args[0])

    @pytest.mark.asyncio
    async def test_a_write_after_the_refresh_is_read_live(self, tmp_path: Path) -> None:
        _create_workspace_repo_db(tmp_path, "backend")
        _store_member_stats(tmp_path, ["backend"])
        with sqlite3.connect(str(tmp_path / "backend" / ".repowise" / "wiki.db")) as conn:
            conn.execute("INSERT INTO wiki_symbols (id) VALUES ('sym-late')")

        data = await self._get(tmp_path, "/api/workspace")

        backend = next(r for r in data["repos"] if r["alias"] == "backend")
        assert backend["symbol_count"] == 4


class TestGetTestImpact:
    """`/api/workspace/test-impact`: consumer tests for a provider change."""

    @staticmethod
    def _install_helper(monkeypatch: pytest.MonkeyPatch, fn) -> None:
        """Point the route's ``cross_repo_tests`` import at *fn*.

        The module is created when it is absent, so this test pins the route's
        own behaviour without depending on the helper's implementation.
        """
        name = "repowise.server.mcp_server._test_impact"
        module = sys.modules.get(name) or ModuleType(name)
        monkeypatch.setitem(sys.modules, name, module)
        monkeypatch.setattr(module, "cross_repo_tests", fn, raising=False)

    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        app = _make_workspace_app()
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/test-impact",
                params={"repo": "backend", "file": "api/routes.py"},
            )
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_file_is_required(self) -> None:
        app = _make_workspace_app(ws_config=_make_ws_config())
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/test-impact", params={"repo": "backend"})
        assert resp.status_code == 422

    @pytest.mark.asyncio
    async def test_no_contract_data_names_its_reason(self) -> None:
        """Without an enricher the answer is empty but says why, not a 404."""
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/test-impact",
                params={"repo": "backend", "file": "api/routes.py"},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["recommendations"] == []
        assert data["summary"]["reason"] == "no_contract_data"

    @pytest.mark.asyncio
    async def test_helper_returning_none_is_an_empty_answer(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _none(alias: str, changed_files: list[str]):
            return None

        self._install_helper(monkeypatch, _none)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/test-impact",
                params={"repo": "backend", "file": "api/routes.py"},
            )
        assert resp.status_code == 200
        assert resp.json()["summary"]["reason"] == "no_contract_data"

    @pytest.mark.asyncio
    async def test_repeated_file_params_reach_the_helper(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, object] = {}

        async def _capture(alias: str, changed_files: list[str]):
            seen["alias"] = alias
            seen["files"] = list(changed_files)
            return WorkspaceTestImpactResult()

        self._install_helper(monkeypatch, _capture)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/test-impact",
                params=[
                    ("repo", "backend"),
                    ("file", "api/routes.py"),
                    ("file", "api/models.py"),
                ],
            )
        assert resp.status_code == 200
        assert seen["alias"] == "backend"
        assert seen["files"] == ["api/routes.py", "api/models.py"]

    @pytest.mark.asyncio
    async def test_rows_keep_symbol_ids_and_unresolved_reasons(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The boundary carries the symbol id, the basis, and the reason."""
        result = WorkspaceTestImpactResult(
            recommendations=[
                WorkspaceTestRecommendation(
                    test_id="tests/test_client.py::test_users",
                    test_file="tests/test_client.py",
                    consumer_repo="frontend",
                    consumer_files=["src/client.ts"],
                    consumer_symbol_ids=["src/client.ts::fetchUsers"],
                    provider_repo="backend",
                    contract_ids=["http::GET::/api/users"],
                    contract_types=["http"],
                    basis="measured",
                    via="coverage-map",
                    confidence=0.9,
                    source_files=["api/routes.py"],
                    evidence=[{"basis": "measured", "via": "coverage-map"}],
                )
            ],
            recommendations_total=1,
            recommendations_emitted=1,
            unresolved=[
                UnresolvedLink(
                    consumer_repo="frontend",
                    consumer_file="src/orders.ts",
                    consumer_symbol_id=None,
                    provider_repo="backend",
                    provider_file="api/routes.py",
                    contract_id="http::GET::/api/orders",
                    contract_type="http",
                    reason="unbound",
                    detail=None,
                )
            ],
            files_analyzed=[
                {
                    "consumer_repo": "frontend",
                    "consumer_file": "src/client.ts",
                    "state": "measured",
                    "measured_tests_count": 1,
                    "inferred_tests_count": 0,
                    "via": "coverage-map",
                    "provider_repos": ["backend"],
                    "contract_ids": ["http::GET::/api/users"],
                    "consumer_symbol_ids": ["src/client.ts::fetchUsers"],
                }
            ],
            summary={"states": {"measured": 1, "inferred": 0, "none": 0, "unresolved": 0}},
        )

        async def _result(alias: str, changed_files: list[str]):
            return result

        self._install_helper(monkeypatch, _result)
        app = _make_workspace_app(ws_config=_make_ws_config(), enricher=_make_enricher(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get(
                "/api/workspace/test-impact",
                params={"repo": "backend", "file": "api/routes.py"},
            )
        assert resp.status_code == 200
        data = resp.json()
        row = data["recommendations"][0]
        assert row["consumer_symbol_ids"] == ["src/client.ts::fetchUsers"]
        assert row["basis"] == "measured"
        assert row["confidence"] == 0.9
        assert data["unresolved"][0]["reason"] == "unbound"
        assert data["unresolved"][0]["consumer_symbol_id"] is None
        assert data["files_analyzed"][0]["state"] == "measured"
        assert data["summary"]["states"]["measured"] == 1


@pytest.mark.asyncio
async def test_workspace_indexed_at_comes_from_the_member_store(tmp_path: Path) -> None:
    """A member updated on its own leaves the config's time behind the store's."""
    _create_workspace_repo_db(tmp_path, "backend")
    app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        repos = (await c.get("/api/workspace")).json()["repos"]

    by_alias = {r["alias"]: r["indexed_at"] for r in repos}
    # backend: the store stamp over the config's 2026-04-12; frontend has no store.
    assert by_alias == {"backend": "2026-10-20T19:21:15+00:00", "frontend": None}


# ---------------------------------------------------------------------------
# Tests — GET /api/workspace/setup
# ---------------------------------------------------------------------------


class TestGetWorkspaceSetup:
    @pytest.mark.asyncio
    async def test_not_workspace_mode(self) -> None:
        transport = ASGITransport(app=_make_workspace_app())
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            resp = await c.get("/api/workspace/setup")
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_aggregates_members_and_names_those_with_steps_left(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from repowise.server.schemas.actions import WorkspaceSetupRepo

        rows = {
            "backend": WorkspaceSetupRepo(
                alias="backend", path="./backend", repo_id="r1", status="available",
                index_state="up_to_date", agent_calls=3, sync=True, coverage="on",
                evidence="found", open=2, offer="finish_setup", essentials_done=True,
            ),
            "frontend": WorkspaceSetupRepo(
                alias="frontend", path="./frontend", repo_id=None, status="not_indexed",
                reason="Not indexed yet.",
            ),
        }  # fmt: skip

        async def member(request, r, repo_id):
            return rows[r.alias]

        monkeypatch.setattr(workspace, "_member_setup", member)
        monkeypatch.setattr(workspace, "_member_stats", lambda *a, **k: {})
        app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            data = (await c.get("/api/workspace/setup", params={"flavor": "claude-code"})).json()
        assert [r["alias"] for r in data["repos"]] == ["backend", "frontend"]
        assert data["essentials_done"] == 1 and data["open"] == 2
        assert data["offer"] == "finish_setup"
        assert data["prompt"].startswith("You are Claude Code")
        assert "this workspace: `./backend`." in data["prompt"]
        assert "`./frontend`" not in data["prompt"]

    @pytest.mark.asyncio
    async def test_first_calls_are_the_setup_rows_own_and_open_no_index(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from repowise.core.analysis.actions import setup as setup_rules

        asked: list[Path] = []

        def usage(root):
            asked.append(Path(root))
            at = "2026-11-20T10:00:00Z" if Path(root).name == "backend" else None
            return {"agent_calls": 1, "claude_code_calls": 0, "first_call_at": at}

        monkeypatch.setattr(setup_rules, "agent_usage", usage)
        monkeypatch.setattr(workspace, "resolve_session_factory", MagicMock(side_effect=AssertionError))
        app = _make_workspace_app(ws_config=_make_ws_config(), workspace_root=str(tmp_path))
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
            data = (await c.get("/api/workspace/setup/first-calls")).json()
        # The member with no call yet is left out.
        assert data == {"first_calls": {"backend": "2026-11-20T10:00:00Z"}}
        assert asked == [(tmp_path / m.path).resolve() for m in _make_ws_config().repos]

        # A member that cannot be read is left out, not a failed poll.
        for error in (PermissionError, RuntimeError):

            def broken(root, error=error):
                if Path(root).name != "backend":
                    raise error(root)
                return usage(root)

            monkeypatch.setattr(setup_rules, "agent_usage", broken)
            assert workspace._first_calls(_make_ws_config(), tmp_path) == data["first_calls"]

        async with AsyncClient(
            transport=ASGITransport(app=_make_workspace_app()), base_url="http://test"
        ) as c:
            assert (await c.get("/api/workspace/setup/first-calls")).status_code == 404

    def test_stored_data_that_no_longer_counts_reads_stale_never_on(self) -> None:
        assert workspace._evidence_state(True, (), stale=True) == "stale"
        assert workspace._evidence_state(True, ()) == "on"
        # Nothing stored: stale says nothing, a file on disk is still found.
        assert workspace._evidence_state(False, ("x",), stale=True) == "found"
        assert workspace._evidence_state(None, ()) is None

    @pytest.mark.asyncio
    async def test_an_unindexed_member_is_named_not_read(self) -> None:
        member = _make_ws_config().repos[1]
        row = await workspace._member_setup(MagicMock(), member, None)
        assert row.status == "not_indexed" and row.open == 0 and not row.essentials_done
