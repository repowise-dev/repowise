"""A repo-scoped credential is checked against the repository a route or tool reads.

The route walk covers every registered route, so a new one has to say where its
repository comes from before a scoped credential can call it.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

import repowise.server.deps as deps
from repowise.core.persistence.models import Repository
from repowise.core.persistence.vector_store import InMemoryVectorStore
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.server import auth
from repowise.server.app import create_app
from repowise.server.auth import Principal
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._http_auth import call_denial

ALPHA, BETA = "id-alpha", "id-beta"
SCOPED = Principal("token:ci", "token", repo_scope=frozenset({ALPHA}))

#: Routes that do not use ``verify_api_key``. Each needs its own reason.
_OWN_AUTH = {
    "/health": "liveness, no repository data",
    "/metrics": "counts over the whole server, no repository named",
    "/api/jobs/{job_id}/stream": "a token signed for that one job",
    "/api/webhooks/github": "signature, then the principal's scope on the matched repo",
    "/api/webhooks/gitlab": "token, then the principal's scope on the matched repo",
    "/api/webhooks/gitea": "signature, then the principal's scope on the matched repo",
}

#: Handlers that take the query ``repo_id`` for routing only and check the page
#: they load, or the repo their body names, against it.
_CHECKED_IN_HANDLER = {
    "get_page_versions_by_query",
    "update_page_notes",
    "set_active",
    "add_provider_key",
}


#: Routes that name no repository: they answer about the server, the workspace or
#: an object by its own id, and refuse a repo-scoped credential. A route that
#: reads one repository belongs here only if it cannot take a ``repo_id``.
_NAMES_NO_REPO = {
    "POST /api/repos",
    "GET /api/jobs/{job_id}",
    "POST /api/jobs/{job_id}/cancel",
    "GET /api/symbols/{symbol_db_id}",
    "PATCH /api/dead-code/{finding_id}",
    "PATCH /api/mcp/tools",
    "GET /api/meta/changelog",
    "POST /api/feedback",
    "POST /api/telemetry/view",
    "POST /api/telemetry/upgrade-notice",
    "GET /api/platform/identity",
    "POST /api/platform/publish",
    "GET /api/setup/onboarding",
    "PATCH /api/setup/onboarding",
}


class _ScopedAuthenticator:
    authorization_servers: tuple[str, ...] = ()
    principal = SCOPED

    def configured(self) -> bool:
        return True

    async def verify_token(self, token: str) -> Principal:
        return self.principal

    async def authenticate(self, request) -> Principal:
        return self.principal


@pytest.fixture
def as_scoped() -> Iterator[None]:
    auth.set_authenticator(_ScopedAuthenticator())
    yield
    auth.set_authenticator(None)


def _client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# Every registered route
# ---------------------------------------------------------------------------


def _api_routes(routes) -> Iterator[APIRoute]:
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _api_routes(route.original_router.routes)


def _calls(dependant: Dependant) -> Iterator[object]:
    for dep in dependant.dependencies:
        yield dep.call
        yield from _calls(dep)


def _takes_repo(dependant: Dependant) -> bool:
    """Whether the endpoint or a dependency of it has a ``repo_id`` argument."""
    own = dependant.path_params + dependant.query_params
    return any(p.name == "repo_id" for p in own) or any(
        _takes_repo(d) for d in dependant.dependencies
    )


def _url(route: APIRoute, repo_id: str) -> str:
    url = route.path.replace("{repo_id}", repo_id)
    for param in route.dependant.path_params:
        url = url.replace(f"{{{param.name}:path}}", "x").replace(f"{{{param.name}}}", "x")
    return url


def _label(route: APIRoute) -> str:
    return f"{sorted(route.methods)[0]} {route.path}"


def _has_source(route: APIRoute) -> bool:
    return "{repo_id}" in route.path or deps.declares_query_repo(route.dependant)


def _undeclared(route: APIRoute) -> str | None:
    """What the route still has to say about the repository it reads, if anything."""
    if deps.verify_api_key not in set(_calls(route.dependant)):
        return None if route.path in _OWN_AUTH else "add verify_api_key, or a reason in _OWN_AUTH"
    if _has_source(route):
        if _takes_repo(route.dependant) or route.endpoint.__name__ in _CHECKED_IN_HANDLER:
            return None
        return "repo_id is declared but the handler does not take it"
    if route.path.startswith("/api/workspace") or _label(route) in _NAMES_NO_REPO:
        return None
    if (_label(route).split()[0], route.path) in deps._SCOPE_FILTERED_ROUTES:
        return None
    return "take repo_id, or list the route in _NAMES_NO_REPO"


def test_every_route_names_the_repository_it_reads() -> None:
    routes = list(_api_routes(create_app().routes))
    assert len(routes) > 200
    assert {_label(r): why for r in routes if (why := _undeclared(r))} == {}


def test_a_route_that_names_no_repository_is_reported() -> None:
    app = FastAPI()

    @app.get("/api/new", dependencies=[Depends(deps.verify_api_key)])
    async def new_route():
        return {}

    assert [_undeclared(r) for r in _api_routes(app.routes)] == [
        "take repo_id, or list the route in _NAMES_NO_REPO"
    ]


async def test_every_route_refuses_another_repository(as_scoped, monkeypatch) -> None:
    async def no_name(request, repo_id):
        return (repo_id,)  # the app has no database here

    monkeypatch.setattr(deps, "_repo_identifiers", no_name)
    app = create_app()
    answered = []
    async with _client(app) as client:
        for route in _api_routes(app.routes):
            method = _label(route).split()[0]
            if route.path in _OWN_AUTH or (method, route.path) in deps._SCOPE_FILTERED_ROUTES:
                continue
            # With no source, an in-scope id in the query must not open it.
            query = {"repo_id": BETA if _has_source(route) else ALPHA}
            response = await client.request(method, _url(route, BETA), params=query)
            if response.status_code != 403:
                answered.append(f"{_label(route)} -> {response.status_code}")
    assert answered == []


# ---------------------------------------------------------------------------
# Workspace and tool-surface routes, with data behind them
# ---------------------------------------------------------------------------


@pytest.fixture
async def workspace_app(tmp_path, session_factory):
    async with session_factory() as session:
        for repo_id, name in ((ALPHA, "alpha"), (BETA, "beta")):
            (tmp_path / name / ".repowise").mkdir(parents=True)
            session.add(Repository(id=repo_id, name=name, local_path=str(tmp_path / name)))
        await session.commit()
    app = create_app()
    app.state.session_factory = session_factory
    app.state.workspace_root = str(tmp_path)
    app.state.workspace_config = WorkspaceConfig(
        version=1,
        repos=[RepoEntry(path=n, alias=n) for n in ("alpha", "beta")],
        default_repo="alpha",
    )
    app.state.cross_repo_enricher = None
    return app


async def test_workspace_answers_a_full_credential_and_refuses_a_scoped_one(
    workspace_app, monkeypatch
) -> None:
    async with _client(workspace_app) as client:
        monkeypatch.setattr(deps, "_API_KEY", "key")
        full = await client.get("/api/workspace", headers={"Authorization": "Bearer key"})
        assert full.status_code == 200
        assert {r["alias"] for r in full.json()["repos"]} == {"alpha", "beta"}
        auth.set_authenticator(_ScopedAuthenticator())
        try:
            scoped = await client.get("/api/workspace", params={"repo_id": ALPHA})
        finally:
            auth.set_authenticator(None)
    assert scoped.status_code == 403
    assert "beta" not in scoped.text


async def test_the_body_names_the_repo_a_tool_surface_update_writes(
    workspace_app, as_scoped, tmp_path
) -> None:
    async with _client(workspace_app) as client:
        response = await client.patch(
            "/api/mcp/tools",
            params={"repo_id": ALPHA},
            json={"repo_id": BETA, "tools": "get_answer"},
        )
    assert response.status_code == 403
    assert not (tmp_path / "beta" / ".repowise" / "config.yaml").exists()


async def test_search_never_answers_from_another_repos_store(
    client, app, session_factory, tmp_path
) -> None:
    class Semantic:
        dimensions = 2

        async def embed(self, texts, kind="document"):
            return [[1.0, 0.0] for _ in texts]

    async with session_factory() as session:
        session.add(Repository(id=ALPHA, name="alpha", local_path=str(tmp_path / "alpha")))
        await session.commit()
    store = InMemoryVectorStore(embedder=Semantic())
    await store.embed_and_upsert("file_page:b.py", "beta page", {"title": "beta page"})
    app.state.vector_store = store
    response = await client.get(
        "/api/search", params={"query": "page", "search_type": "semantic", "repo_id": ALPHA}
    )
    assert response.status_code == 200
    assert response.json() == []


# ---------------------------------------------------------------------------
# MCP over HTTP
# ---------------------------------------------------------------------------


@pytest.fixture
def workspace_registry(tmp_path, monkeypatch) -> None:
    ids = {"alpha": ALPHA, "beta": BETA}
    for name in ids:
        (tmp_path / name).mkdir()

    def resolve(repo):
        if repo == "all":
            return list(ids)
        if repo is None or repo in ids:
            return repo or "alpha"
        raise ValueError(repo)

    monkeypatch.setattr(
        _state,
        "_registry",
        SimpleNamespace(
            workspace_root=tmp_path,
            ws_config=SimpleNamespace(get_repo=lambda alias: SimpleNamespace(path=alias)),
            get_all_aliases=lambda: list(ids),
            get_default_alias=lambda: "alpha",
            resolve_repo_param=resolve,
            repo_id=ids.get,
        ),
    )


def test_a_tool_is_checked_against_every_repo_it_reads(workspace_registry) -> None:
    from repowise.core.registry import mcp_tool_registry
    from repowise.server.mcp_server import ensure_full_surface

    ensure_full_surface()
    for entry in mcp_tool_registry.entries():
        if entry.name == "list_repos":  # filters its own rows
            continue
        takes_repo = "repo" in inspect.signature(entry.fn).parameters
        denied = call_denial(SCOPED, entry.name, {"repo": "alpha"})
        assert (denied is None) is takes_repo, entry.name
        assert call_denial(SCOPED, entry.name, {"repo": "beta"}), entry.name
    assert call_denial(SCOPED, "get_conformance", {})
    assert call_denial(SCOPED, "get_context", {}) is None
    assert call_denial(auth.SHARED_KEY_PRINCIPAL, "get_architecture", {}) is None


async def test_chat_refuses_a_workspace_wide_tool_to_a_scoped_caller(workspace_registry) -> None:
    from repowise.core.registry import mcp_tool_registry
    from repowise.server.chat_tools import execute_entry
    from repowise.server.mcp_server import ensure_full_surface

    ensure_full_surface()
    entry = next(e for e in mcp_tool_registry.entries() if e.name == "get_architecture")
    scoped = await execute_entry(entry, {}, repo="alpha", principal=SCOPED, repo_id=ALPHA)
    assert scoped["error_code"] == "repo_not_in_scope"
    full = await execute_entry(
        entry, {}, repo="alpha", principal=auth.SHARED_KEY_PRINCIPAL, repo_id=ALPHA
    )
    assert full.get("error_code") != "repo_not_in_scope"


def test_a_single_repo_server_checks_the_served_repo(monkeypatch) -> None:
    monkeypatch.setattr(_state, "_registry", None)
    monkeypatch.setattr(_state, "_repo_path", "/work/beta")
    monkeypatch.setattr(_state, "_served_repo_id", BETA)
    assert call_denial(SCOPED, "get_architecture", {"repo": ALPHA})


async def test_a_named_repo_is_the_one_a_single_repo_server_reads(
    session_factory, test_engine, tmp_path, monkeypatch
) -> None:
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.search import FullTextSearch
    from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

    async with session_factory() as session:
        for repo_id, name in ((BETA, "beta"), (ALPHA, "alpha")):
            session.add(Repository(id=repo_id, name=name, local_path=str(tmp_path / name)))
        await session.commit()
    fts = FullTextSearch(test_engine)
    await fts.ensure_index()
    monkeypatch.setattr(_state, "_registry", None)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path / "beta"))
    monkeypatch.setattr(_state, "_session_factory", session_factory)
    monkeypatch.setattr(_state, "_fts", fts)
    for repo, expected in ((ALPHA, ALPHA), ("alpha", ALPHA), ("beta", BETA), (None, BETA)):
        ctx = await _resolve_repo_context(repo)
        assert ctx.path == tmp_path / ("alpha" if expected == ALPHA else "beta")
        async with get_session(ctx.session_factory) as session:
            assert (await _get_repo(session)).id == expected


def test_workspace_wide_reads_keep_to_the_callers_repos(workspace_registry, tmp_path) -> None:
    from repowise.server.mcp_server.tool_answer.documents import _roots
    from repowise.server.mcp_server.tool_overview.workspace import _build_workspace_footer

    ctx = SimpleNamespace(alias="alpha")
    root: Path = tmp_path / "alpha"
    assert [r[0] for r in _roots(ctx, root, None, None)] == [None, "beta"]
    assert _build_workspace_footer()["other_repos"] == ["beta"]
    reset = auth.current_principal.set(SCOPED)
    try:
        assert [r[0] for r in _roots(ctx, root, None, None)] == [None]
        assert _build_workspace_footer() is None
    finally:
        auth.current_principal.reset(reset)
