"""A repo-scoped credential is checked against the repository a route or tool reads.

The route walk covers every registered route, so a new one has to say where its
repository comes from before a scoped credential can call it.
"""

from __future__ import annotations

import contextlib
import inspect
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Boolean, DateTime, Float, Integer, String, insert
from sqlalchemy.exc import IntegrityError

import repowise.server.deps as deps
from repowise.core.persistence.models import Base, Repository
from repowise.core.persistence.search import FullTextSearch
from repowise.core.persistence.vector_store import InMemoryVectorStore
from repowise.core.providers.embedding.base import KeylessEmbedder
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.registry import RepoRegistry
from repowise.server import auth
from repowise.server.app import create_app
from repowise.server.auth import Principal
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._enrichment import CrossRepoEnricher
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
    "POST /api/providers/{provider_id}/key",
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


def _all_routes(routes) -> Iterator[object]:
    for route in routes:
        if hasattr(route, "original_router"):
            yield from _all_routes(route.original_router.routes)
        else:
            yield route


def _api_routes(routes) -> Iterator[APIRoute]:
    return (r for r in _all_routes(routes) if isinstance(r, APIRoute))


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


def test_no_route_escapes_the_walk() -> None:
    """A mounted app or a WebSocket has no ``verify_api_key`` for the walk to read."""
    others = {
        getattr(r, "path", repr(r))
        for r in _all_routes(create_app().routes)
        if not isinstance(r, APIRoute)
    }
    assert others == {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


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


def _index_as(root: Path, repo_id: str) -> None:
    """A repo-local index at *root* holding the one row a scope check reads."""
    (root / ".repowise").mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(root / ".repowise" / "wiki.db")) as conn:
        conn.execute("CREATE TABLE repositories (id TEXT)")
        conn.execute("INSERT INTO repositories VALUES (?)", (repo_id,))
        conn.commit()


@pytest.fixture
def served_workspace(workspace_app, tmp_path, monkeypatch):
    """The workspace app as it starts: the config on disk, each member indexed."""
    config = workspace_app.state.workspace_config
    config.save(tmp_path)
    for name, repo_id in (("alpha", ALPHA), ("beta", BETA)):
        _index_as(tmp_path / name, repo_id)
    monkeypatch.setattr(_state, "_registry", RepoRegistry(tmp_path, config))
    monkeypatch.setattr(_state, "_cross_repo_enricher", None)
    return workspace_app


@pytest.fixture
def call_as(served_workspace, monkeypatch):
    """``await call_as(scope, method, path)``: the status a credential limited to *scope* gets."""
    authenticator = _ScopedAuthenticator()
    monkeypatch.setattr(auth, "get_authenticator", lambda: authenticator)
    monkeypatch.setattr(deps, "get_authenticator", lambda: authenticator)

    async def call(scope: set[str], method: str = "GET", path: str = "/api/workspace") -> int:
        authenticator.principal = Principal("token:ci", "token", repo_scope=frozenset(scope))
        transport = ASGITransport(app=served_workspace, raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return (await client.request(method, path, params={"repo_id": ALPHA})).status_code

    return call


async def test_workspace_reads_need_a_scope_that_covers_every_member(
    served_workspace, call_as
) -> None:
    routes = [
        r for r in _api_routes(served_workspace.routes) if r.path.startswith("/api/workspace")
    ]
    reads = [r.path for r in routes if "GET" in r.methods]
    writes = [(_label(r).split()[0], _url(r, BETA)) for r in routes if "GET" not in r.methods]
    assert len(reads) > 15
    assert {m for m, _ in writes} == {"POST", "DELETE"}
    for path in reads:
        for partial in ({ALPHA}, {"beta"}, set()):
            assert await call_as(partial, path=path) == 403, path
        for full in ({ALPHA, BETA}, {"alpha", "beta"}, {ALPHA, "beta", "elsewhere"}):
            assert await call_as(full, path=path) != 403, path
    assert await call_as({ALPHA, BETA}) == 200
    for method, path in writes:
        assert await call_as({ALPHA, BETA}, method, path) == 403, path


class _RoleAuthorizer:
    """A plugin's authorizer: the repositories come from its own table."""

    def __init__(self, allowed: set[str]) -> None:
        self.allowed = allowed

    def can_access_repo(self, principal, identifiers, action=auth.Action.READ):
        identifiers = tuple(identifiers)
        return not identifiers or bool(self.allowed.intersection(identifiers))

    def can_use_tool(self, principal, tool, action=auth.Action.READ):
        return True


@pytest.fixture
def as_member(served_workspace):
    """Serve every request as a plugin's principal that may reach *allowed*."""

    def use(allowed: set[str]) -> AsyncClient:
        authenticator = _ScopedAuthenticator()
        authenticator.principal = Principal("sso:ana", "sso")
        auth.set_authenticator(authenticator)
        auth.set_authorizer(_RoleAuthorizer(allowed))
        return _client(served_workspace)

    yield use
    auth.set_authenticator(None)
    auth.set_authorizer(None)


async def test_workspace_reads_ask_a_plugin_authorizer_about_every_member(
    served_workspace, as_member
) -> None:
    reads = [
        r.path
        for r in _api_routes(served_workspace.routes)
        if r.path.startswith("/api/workspace") and "GET" in r.methods
    ]
    assert len(reads) > 15
    async with as_member({ALPHA}) as client:
        for path in reads:
            assert (await client.get(path)).status_code == 403, path
        listed = (await client.get("/api/repos")).json()
        assert [r["id"] for r in listed] == [ALPHA]
    async with as_member({ALPHA, "beta"}) as client:
        assert (await client.get("/api/workspace")).status_code == 200


async def test_a_workspace_chat_session_asks_a_plugin_authorizer_about_every_member(
    as_member,
) -> None:
    body = {"repo_id": ALPHA, "scope": "workspace"}
    async with as_member({ALPHA}) as client:
        assert (await client.post("/api/chat/sessions", json=body)).status_code == 403
        own = await client.post("/api/chat/sessions", json={**body, "scope": "repo"})
        assert own.status_code == 200, own.text
    async with as_member({ALPHA, BETA}) as client:
        opened = await client.post("/api/chat/sessions", json=body)
        assert opened.status_code == 200, opened.text


async def test_without_a_workspace_a_plugin_principal_is_told_there_is_none(
    served_workspace, as_member
) -> None:
    served_workspace.state.workspace_config = None
    async with as_member({ALPHA}) as client:
        assert (await client.get("/api/workspace/graph")).status_code == 404


async def test_a_member_added_later_closes_the_workspace_until_it_is_covered(
    call_as, tmp_path
) -> None:
    assert await call_as({ALPHA, BETA}) == 200
    # Another process adds it: this server still holds the two it started with.
    config = WorkspaceConfig.load(tmp_path)
    config.add_repo(RepoEntry(path="gamma", alias="gamma"))
    config.save(tmp_path)
    assert await call_as({ALPHA, BETA}) == 403
    assert await call_as({ALPHA, BETA, "gamma"}) == 200
    assert await call_as({ALPHA, BETA, "id-gamma"}) == 403  # no index yet, so no id
    _index_as(tmp_path / "gamma", "id-gamma")
    assert await call_as({ALPHA, BETA, "id-gamma"}) == 200


async def test_a_member_moved_to_another_checkout_is_checked_again(call_as, tmp_path) -> None:
    _index_as(tmp_path / "other", "id-other")
    config = WorkspaceConfig.load(tmp_path)
    config.remove_repo("beta")
    config.add_repo(RepoEntry(path="other", alias="beta"))
    config.save(tmp_path)
    assert await call_as({ALPHA, BETA}) == 403
    assert await call_as({ALPHA, BETA, "id-other"}) == 200


async def test_a_removed_member_still_counts_while_the_map_names_it(
    served_workspace, call_as, monkeypatch
) -> None:
    served_workspace.state.workspace_config.remove_repo("beta")
    served_workspace.state.workspace_config.save(Path(served_workspace.state.workspace_root))
    assert await call_as({ALPHA}) == 200
    old_map = CrossRepoEnricher.from_data(system_graph={"nodes": [{"id": "beta", "repo": "beta"}]})
    monkeypatch.setattr(_state, "_cross_repo_enricher", old_map)
    assert await call_as({ALPHA}) == 403
    assert await call_as({ALPHA, "beta"}) == 200


async def test_an_unreadable_member_list_covers_nobody(call_as, tmp_path) -> None:
    (tmp_path / ".repowise-workspace.yaml").write_text("repos: [", encoding="utf-8")
    assert await call_as({ALPHA, BETA}) == 403


async def test_a_workspace_with_no_member_is_covered_by_no_limited_token(
    served_workspace, call_as, tmp_path
) -> None:
    config = served_workspace.state.workspace_config
    for alias in ("alpha", "beta"):
        config.remove_repo(alias)
    config.save(tmp_path)
    assert await call_as({ALPHA, BETA}) == 403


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
# Every read, with two repositories behind it
# ---------------------------------------------------------------------------

#: In every text column of beta's rows; alpha's never hold it.
CANARY = "quokka"


def _value(table, column, repo_id: str) -> object:
    """A plausible value for *column*, or None to leave it to its default."""
    word = CANARY if repo_id == BETA else "alpha"
    if column.name == "repository_id":
        return repo_id
    if column.foreign_keys:
        target = next(iter(column.foreign_keys)).column.table.name
        return None if isinstance(column.type, Integer) else f"{repo_id}-{target}"
    if isinstance(column.type, (Boolean, Integer, Float)):
        alone = column.primary_key and len(table.primary_key) == 1
        return None if alone else 1
    if isinstance(column.type, DateTime):
        return datetime.now(UTC)
    if column.primary_key:
        return f"{repo_id}-{table.name}"
    if not isinstance(column.type, String) or column.default is not None:
        return None
    if "json" in column.name:
        return None if column.nullable else "[]"
    return f"src/{word}.py" if column.name.endswith("path") else f"{word} {column.name}"


async def _seed_both(engine, root: Path) -> set[str]:
    """A row of each repository in every table that takes one; the tables filled."""
    filled = set()
    for repo_id, name in ((ALPHA, "alpha"), (BETA, CANARY)):
        (root / name / ".repowise").mkdir(parents=True)
        async with engine.begin() as conn:
            await conn.execute(
                insert(Repository.__table__).values(
                    id=repo_id, name=name, local_path=str(root / name), url="", settings_json="{}"
                )
            )
    for table in Base.metadata.sorted_tables:
        if "repository_id" not in table.c:
            continue
        for repo_id in (ALPHA, BETA):
            row = {c.name: _value(table, c, repo_id) for c in table.columns}
            try:
                async with engine.begin() as conn:
                    await conn.execute(
                        insert(table).values({k: v for k, v in row.items() if v is not None})
                    )
                filled.add(table.name)
            except IntegrityError:
                pass  # a column this generic row cannot fill
    return filled


def _object_ids(param: str, tables: set[str]) -> list[str]:
    """Beta's rows that *param* could name: ``finding_id`` tries every ``*finding*`` table."""
    stem = param.removesuffix("_id").removesuffix("_db").split("_")[-1]
    return [f"{BETA}-{t}" for t in sorted(tables) if stem in t] or ["x"]


async def test_no_read_of_one_repository_shows_the_other(
    test_engine, session_factory, as_scoped, tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    tables = await _seed_both(test_engine, tmp_path)
    assert {"wiki_pages", "wiki_symbols", "generation_jobs", "dead_code_findings"} <= tables
    fts = FullTextSearch(test_engine)
    await fts.ensure_index()
    for repo_id, word in ((ALPHA, "alpha"), (BETA, CANARY)):
        await fts.for_repository(repo_id).index(
            f"{repo_id}-wiki_pages", f"{word} needle", f"{word} needle"
        )
    app = create_app()
    app.state.session_factory, app.state.engine = session_factory, test_engine
    app.state.fts = fts
    app.state.vector_store = InMemoryVectorStore(embedder=KeylessEmbedder())

    shown, answered = [], 0
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for route in _api_routes(app.routes):
            if "GET" not in route.methods or route.path in _OWN_AUTH:
                continue
            extra = [p.name for p in route.dependant.path_params if p.name != "repo_id"]
            params = {
                p.alias: "needle"
                for p in route.dependant.query_params
                if p.field_info.is_required()
            }
            params["repo_id"] = ALPHA
            for object_id in _object_ids(extra[-1], tables) if extra else ["x"]:
                url = route.path.replace("{repo_id}", ALPHA)
                for name in extra:
                    url = url.replace(f"{{{name}:path}}", object_id).replace(
                        f"{{{name}}}", object_id
                    )
                response = await client.get(url, params=params)
                answered += response.status_code < 300
                if response.status_code < 300 and CANARY in response.text:
                    shown.append(f"{_label(route)} with {object_id}")
    assert shown == []
    assert answered > 80, "too few routes answered for this to mean anything"


async def test_a_scoped_credential_changes_no_server_wide_setting(
    workspace_app, as_scoped, monkeypatch
) -> None:
    from repowise.server.routers import providers

    written = []
    monkeypatch.setattr(providers, "set_api_key", lambda *a, **k: written.append(a))
    async with _client(workspace_app) as client:
        added = await client.post(
            "/api/providers/openai/key",
            params={"repo_id": ALPHA},
            json={"repo_id": ALPHA, "api_key": "k"},
        )
        removed = await client.delete("/api/providers/openai/key", params={"repo_id": ALPHA})
    assert (added.status_code, removed.status_code, written) == (403, 403, [])


async def test_a_repository_named_like_another_ones_id_is_not_that_one(
    client, session_factory, as_scoped
) -> None:
    from repowise.core.persistence import crud

    async with session_factory() as session:
        session.add(Repository(id=ALPHA, name="alpha", local_path="/a"))
        session.add(Repository(id=BETA, name=ALPHA, local_path="/b"))
        await session.flush()
        await crud.upsert_page(
            session,
            page_id="file_page:b.py",
            repository_id=BETA,
            page_type="file_page",
            title="b",
            content="b",
            target_path="b.py",
            source_hash="h",
            model_name="m",
            provider_name="p",
        )
        await session.commit()
    params = {"page_id": "file_page:b.py", "repo_id": ALPHA}
    assert (await client.get("/api/pages/lookup", params=params)).status_code == 404
    assert (await client.get(f"/api/repos/{BETA}")).status_code == 403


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
            ensure_repo_ids=AsyncMock(),
        ),
    )


def test_a_tool_is_checked_against_every_repo_it_reads(workspace_registry) -> None:
    from repowise.core.registry import mcp_tool_registry
    from repowise.server.mcp_server import ensure_full_surface

    ensure_full_surface()
    for entry in mcp_tool_registry.entries():
        if entry.name == "list_repos":  # filters its own rows
            continue
        # get_conformance filters rows that join repos, so it reads the workspace.
        takes_repo = (
            "repo" in inspect.signature(entry.fn).parameters and entry.name != "get_conformance"
        )
        denied = call_denial(SCOPED, entry.name, {"repo": "alpha"})
        assert (denied is None) is takes_repo, entry.name
        assert call_denial(SCOPED, entry.name, {"repo": "beta"}), entry.name
    everywhere = Principal("token:all", "token", repo_scope=frozenset({ALPHA, BETA}))
    assert call_denial(everywhere, "search_codebase", {"repo": "all"}) is None
    assert call_denial(everywhere, "get_architecture", {}) is None
    assert call_denial(SCOPED, "get_context", {}) is None
    assert call_denial(auth.SHARED_KEY_PRINCIPAL, "get_architecture", {}) is None


async def test_chat_refuses_a_workspace_wide_tool_to_a_limited_caller(
    workspace_registry, monkeypatch
) -> None:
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
    member = Principal("sso:ana", "sso")
    monkeypatch.setattr(auth, "get_authorizer", lambda: _RoleAuthorizer({ALPHA}))
    plugin = await execute_entry(entry, {}, repo="alpha", principal=member, repo_id=ALPHA)
    assert plugin["error_code"] == "repo_not_in_scope"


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


@pytest.fixture
async def shared_store(session_factory, test_engine, tmp_path, monkeypatch):
    """One configured database with alpha and beta, served from beta's checkout."""
    async with session_factory() as session:
        for repo_id, name in ((BETA, "beta"), (ALPHA, "alpha")):
            session.add(Repository(id=repo_id, name=name, local_path=str(tmp_path / name)))
        await session.commit()
    fts = FullTextSearch(test_engine)
    await fts.ensure_index()
    monkeypatch.setenv("REPOWISE_DB_URL", "sqlite+aiosqlite:///shared.db")
    monkeypatch.setattr(_state, "_registry", None)
    monkeypatch.setattr(_state, "_repo_path", str(tmp_path / "beta"))
    monkeypatch.setattr(_state, "_session_factory", session_factory)
    monkeypatch.setattr(_state, "_fts", fts)
    return fts


async def test_full_text_search_keeps_to_the_served_repository(
    shared_store, session_factory
) -> None:
    from repowise.core.persistence import crud
    from repowise.server.mcp_server._helpers import _resolve_repo_context

    async with session_factory() as session:
        for repo_id, name in ((BETA, "beta"), (ALPHA, "alpha")):
            await crud.upsert_page(
                session,
                page_id=f"file_page:{name}.py",
                repository_id=repo_id,
                page_type="file_page",
                title=f"{name} needle",
                content="needle",
                target_path=f"{name}.py",
                source_hash="h",
                model_name="m",
                provider_name="p",
            )
            await session.flush()
        await session.commit()
    for repo_id, name in ((BETA, "beta"), (ALPHA, "alpha")):
        await shared_store.for_repository(repo_id).index(
            f"file_page:{name}.py", f"{name} needle", "needle"
        )
    ctx = await _resolve_repo_context(None)
    assert [r.page_id for r in await ctx.fts.search("needle")] == ["file_page:beta.py"]


async def test_the_repository_a_tool_opens_is_the_one_authorized(shared_store) -> None:
    """Whatever led to it: no argument, a name, or another checkout's own index."""
    from repowise.server.mcp_server._helpers import _resolve_repo_context, authorize_context

    with auth.acting_as(SCOPED):
        assert (await _resolve_repo_context(ALPHA)) is not None
        for repo in (None, "beta", BETA):
            with pytest.raises(LookupError, match="scope"):
                await _resolve_repo_context(repo)
    beta = await _resolve_repo_context(BETA)
    with auth.acting_as(SCOPED), pytest.raises(LookupError, match="scope"):
        await authorize_context(beta)


async def test_chat_never_falls_to_the_servers_default(shared_store) -> None:
    from repowise.server.chat_datasets import dataset_names, load_rows
    from repowise.server.chat_tools import LocalToolBackend

    tools = LocalToolBackend(None, repo_alias=None, repo_id=ALPHA, principal=SCOPED)
    assert tools.pinned_repo == ALPHA
    assert LocalToolBackend(None, repo_alias=None, repo_id=ALPHA).pinned_repo is None
    with auth.acting_as(SCOPED), pytest.raises(LookupError, match="scope"):
        await load_rows(dataset_names()[0], None)


def test_cross_repo_rows_and_kept_answers_follow_what_a_caller_may_read(
    workspace_registry, monkeypatch
) -> None:
    from repowise.server.mcp_server.tool_answer.synthesis import _hash_answer_identity

    links = object()
    monkeypatch.setattr(_state, "_cross_repo_enricher", links)
    everywhere = Principal("token:all", "token", repo_scope=frozenset({ALPHA, BETA}))
    unscoped = _hash_answer_identity("q", None)
    assert _state.visible_enricher() is links
    with auth.acting_as(everywhere):
        assert _state.visible_enricher() is links
        assert _hash_answer_identity("q", None) == unscoped
    with auth.acting_as(SCOPED):
        assert _state.visible_enricher() is None
        assert _hash_answer_identity("q", None) != unscoped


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
