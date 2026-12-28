"""FastAPI dependency injection for repowise server.

Provides Depends() callables for:
- Database sessions (async, auto-commit/rollback)
- Vector store access
- Full-text search access
- API key authentication, returning the caller's ``Principal``
"""

from __future__ import annotations

import ipaddress
import logging
import os
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Query, Request, Security
from fastapi.dependencies.models import Dependant
from fastapi.security import APIKeyHeader, SecurityScopes
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection

from repowise.core.persistence.database import get_session
from repowise.server.auth import (
    PER_CALL_TOOL_SCOPE,
    ROUTE_ACTION_ATTR,
    Action,
    Principal,
    authorize_repo,
    authorize_tool,
    checks_repo_access,
    get_authenticator,
    get_authorizer,
)

logger = logging.getLogger(__name__)

_API_KEY = os.environ.get("REPOWISE_API_KEY")
_REPOWISE_HOST = os.environ.get("REPOWISE_HOST", "127.0.0.1")
_header_scheme = APIKeyHeader(name="Authorization", auto_error=False)

# Warn at import time if the server is network-exposed without a key. Only an
# advisory: what a request is actually allowed to do is decided per request
# from the peer address, since REPOWISE_HOST is not always set.
if _API_KEY is None and _REPOWISE_HOST in ("0.0.0.0", "::"):
    logger.warning(
        "SECURITY WARNING: Server is binding to %s without REPOWISE_API_KEY set. "
        "Requests from other hosts will be refused. "
        "Set REPOWISE_API_KEY to serve them, or bind to 127.0.0.1.",
        _REPOWISE_HOST,
    )


def resolve_session_factory(app_state, repo_id: str | None):
    """Pick the session factory whose database contains ``repo_id``.

    In workspace mode each repo has its own ``wiki.db`` registered under
    ``app_state.workspace_sessions[repo_id]``. The primary
    ``app_state.session_factory`` does NOT see those rows. When ``repo_id``
    is ``None`` or unknown, falls back to the primary factory (single-repo
    mode, or the primary repo of a workspace).
    """
    if repo_id:
        ws_sessions = getattr(app_state, "workspace_sessions", None)
        if ws_sessions and repo_id in ws_sessions:
            return ws_sessions[repo_id]
    return app_state.session_factory


def resolve_request_session_factory(request: Request):
    """Return the session factory for the active route's ``repo_id``.

    Reads ``repo_id`` from the path (e.g. ``/api/repos/{repo_id}/...``)
    or query string (e.g. ``/api/pages?repo_id=xxx``), then delegates to
    :func:`resolve_session_factory`. Used by streaming endpoints that
    can't take a single ``Depends(get_db_session)`` because they need to
    open multiple sessions over the request lifetime.
    """
    repo_id = request.path_params.get("repo_id") or request.query_params.get("repo_id")
    return resolve_session_factory(request.app.state, repo_id)


async def get_db_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    """Yield an async DB session with auto-commit on success, rollback on error.

    In workspace mode, routes to the correct repo's DB based on the
    ``repo_id`` path parameter when a matching session factory exists.
    """
    factory = resolve_request_session_factory(request)
    async with get_session(factory) as session:
        yield session


async def get_vector_store(request: Request):
    """Return the vector store from app state."""
    return request.app.state.vector_store


async def get_fts(request: Request):
    """Return the full-text search engine from app state."""
    return request.app.state.fts


async def get_workspace_config(request: Request):
    """Return WorkspaceConfig from app state, or None in single-repo mode."""
    return getattr(request.app.state, "workspace_config", None)


async def get_cross_repo_enricher(request: Request):
    """Return CrossRepoEnricher from app state, or None, reloaded first when its
    files changed on disk and the workspace members did not."""
    state = request.app.state
    enricher = getattr(state, "cross_repo_enricher", None)
    if enricher is not None:
        from repowise.server.mcp_server._enrichment import reload_if_changed

        await reload_if_changed(enricher, getattr(state, "repo_registry", None))
    return enricher


def workspace_alias_for(app_state, repo_id: str) -> str | None:
    """The workspace alias of the member stored as ``repo_id``; None outside a workspace."""
    ws_config = getattr(app_state, "workspace_config", None)
    ws_root = getattr(app_state, "workspace_root", None)
    path_to_id = getattr(app_state, "workspace_path_to_repo_id", None) or {}
    if ws_config is None or ws_root is None:
        return None
    for entry in ws_config.repos:
        if path_to_id.get(str((Path(ws_root) / entry.path).resolve())) == repo_id:
            return entry.alias
    return None


def cross_repo_cut_inputs(request: Request, repo_id: str) -> dict:
    """``lookup`` and ``alias`` for the dead-code cross-repo cut (``serve_findings``)
    on *repo_id*; both ``None`` outside a workspace, which cuts nothing."""
    state = request.app.state
    return {
        "lookup": getattr(state, "cross_repo_enricher", None),
        "alias": workspace_alias_for(state, repo_id),
    }


def client_is_local(request: HTTPConnection) -> bool:
    """True when the request's peer address is a loopback address.

    The keyless-access decision is taken from the peer, not from
    ``REPOWISE_HOST``: that env var describes what an operator intended, and
    nothing on the CLI path sets it, so ``repowise serve --host 0.0.0.0``
    used to bind the world while the auth logic still read "127.0.0.1" and
    let every request through. An unknown peer counts as remote.

    Known limitation: behind a reverse proxy on the same host every peer is
    loopback, so those deployments still need ``REPOWISE_API_KEY``. Forwarded
    headers are deliberately not trusted, since any client can send them:
    ``repowise serve`` and the Docker image start uvicorn with proxy headers
    off, so ``request.client`` is the socket peer. A server started another way
    must do the same.
    """
    client = request.client
    if client is None or not client.host:
        return False
    try:
        return ipaddress.ip_address(client.host).is_loopback
    except ValueError:
        # A non-address peer (a UNIX socket, an ASGI test transport that
        # names itself) is not something we can vouch for.
        return False


def auth_is_open(request: HTTPConnection) -> bool:
    """True when no credential is required (none configured, local caller)."""
    return not get_authenticator().configured() and client_is_local(request)


_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def _loopback_port(value: str) -> int | None:
    """The port of an http(s) origin on a loopback name, else ``None``."""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or parts.hostname not in _LOOPBACK_NAMES:
        return None
    try:
        return parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        return None


def ui_ports(request: HTTPConnection) -> set[int]:
    """The API's own port, and the UI's when ``repowise serve`` started one.

    Nothing else on the usual UI port is trusted by default; a UI started some
    other way sets ``REPOWISE_UI_PORT`` for the API.
    """
    ports = {request.url.port or (443 if request.url.scheme == "https" else 80)}
    raw = os.environ.get("REPOWISE_UI_PORT", "")
    if raw.isdigit():
        ports.add(int(raw))
    return ports


def _not_rebindable(host: str) -> bool:
    """True when a ``Host`` value is a loopback name or a literal address.

    DNS rebinding needs a name the attacker's DNS answers, so an address
    literal (``127.0.0.1``, ``[::1]``, the ``0.0.0.0`` a wildcard bind prints)
    cannot be rebound; any other name can.
    """
    parts = urlsplit(f"http://{host}")
    try:
        parts.port  # noqa: B018 - a malformed port raises here
    except ValueError:
        return False
    name = parts.hostname
    if not name:
        return False
    if name in _LOOPBACK_NAMES:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _hosts_not_rebindable(headers: Headers) -> bool:
    """``Host``, and ``X-Forwarded-Host`` when present, both pass ``_not_rebindable``.

    The UI's proxy and its server-rendered pages put the browser's ``Host`` in
    ``X-Forwarded-Host``, so a rebound name on the UI port is seen here too.
    """
    forwarded = headers.get("x-forwarded-host")
    return _not_rebindable(headers.get("host") or "") and (
        forwarded is None or _not_rebindable(forwarded)
    )


def from_other_page(request: HTTPConnection) -> bool:
    """True when a browser sent this request for a page that is not this
    server's own UI on loopback.

    ``Host``, and the ``X-Forwarded-Host`` the UI sets, are checked first and
    on every request: a DNS-rebound name is refused on the API port and on the
    UI port whatever other headers came with it, since a browser sends no
    Fetch Metadata to a plain-http origin and no ``Origin`` on a same-origin
    GET. Local tools (the CLI, the VS Code extension, scripts) name loopback or
    an address. After that, a request with neither ``Origin`` nor
    ``Sec-Fetch-Site`` is a tool and returns False; a page cannot forge either.
    """
    headers = request.headers
    if not _hosts_not_rebindable(headers):
        return True
    origin = headers.get("origin")
    site = headers.get("sec-fetch-site")
    if origin is None and site is None:
        return False
    if site not in (None, "same-origin", "none"):
        return True
    if origin is None:
        return False
    port = _loopback_port(origin)
    return port is None or port not in ui_ports(request)


#: Routes a repo-scoped principal may call without naming a repo in the path,
#: because the handler filters its output to, or checks, the principal's scope.
_SCOPE_FILTERED_ROUTES = frozenset(
    {
        ("GET", "/api/repos"),
        ("GET", "/api/repos/summary"),
        ("POST", "/api/chat/sessions"),
        ("GET", "/api/chat/sessions"),
        ("POST", "/api/chat/sessions/{session_id}/messages"),
    }
)


_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def request_action(request: Request) -> Action:
    """What this request does: the action its route declares (``read_route``),
    else ``READ`` for GET, HEAD and OPTIONS and ``WRITE`` for any other method."""
    endpoint = getattr(request.scope.get("route"), "endpoint", None)
    declared = getattr(endpoint, ROUTE_ACTION_ATTR, None)
    if isinstance(declared, Action):
        return declared
    return Action.READ if request.method in _READ_METHODS else Action.WRITE


def declares_query_repo(dependant: Dependant) -> bool:
    """Whether a route, or a dependency of it, declares a ``repo_id`` query parameter."""
    return any(p.alias == "repo_id" for p in dependant.query_params) or any(
        declares_query_repo(d) for d in dependant.dependencies
    )


def _route_repo_id(request: Request) -> str | None:
    """The repo this route acts on: ``repo_id`` from the path, or from the query
    when the route declares that parameter or checks its own output
    (:data:`_SCOPE_FILTERED_ROUTES`). On any other route the handler ignores a
    ``repo_id`` in the query, so it names nothing."""
    in_path = request.path_params.get("repo_id")
    if in_path:
        return in_path
    route = request.scope.get("route")
    dependant = getattr(route, "dependant", None)
    if (request.method, getattr(route, "path", None)) not in _SCOPE_FILTERED_ROUTES and (
        dependant is None or not declares_query_repo(dependant)
    ):
        return None
    return request.query_params.get("repo_id")


#: ``repo_id`` in the query of a route that names its object another way (a page
#: id, a JSON body): it routes the session in a workspace, and a repo-scoped
#: caller must send it. The handler checks the object belongs to that repo.
RoutingRepoId = Annotated[
    str | None,
    Query(
        alias="repo_id",
        description="Repository to act in. Routes to its database in workspace mode, "
        "and is required for a repository-scoped credential.",
    ),
]


async def repo_identifiers(session: AsyncSession, repo: Any) -> tuple[str, ...]:
    """The forms a scope may list *repo* by: its id, and its stored name unless
    that is the id of another repository (names are free text)."""
    from repowise.core.persistence import crud

    if repo.name == repo.id or await crud.get_repository(session, repo.name) is not None:
        return (repo.id,)
    return (repo.id, repo.name)


async def repositories_named(session: AsyncSession, repo_id: str) -> set[str]:
    """The repositories a request's *repo_id* means, by the rule of
    :func:`repo_identifiers`: the one with that id, else those with that name."""
    from sqlalchemy import select

    from repowise.core.persistence import crud
    from repowise.core.persistence.models import Repository

    if await crud.get_repository(session, repo_id) is not None:
        return {repo_id}
    return set(await session.scalars(select(Repository.id).where(Repository.name == repo_id)))


async def _repo_identifiers(request: Request, repo_id: str) -> tuple[str, ...]:
    """:func:`repo_identifiers` of the repo stored as *repo_id*, or the id alone."""
    from repowise.core.persistence import crud

    try:
        factory = resolve_session_factory(request.app.state, repo_id)
        async with get_session(factory) as session:
            repo = await crud.get_repository(session, repo_id)
            return await repo_identifiers(session, repo) if repo is not None else (repo_id,)
    except Exception:
        return (repo_id,)


def _reads_workspace(request: Request, action: Action) -> bool:
    """Whether the route answers from every member of the workspace."""
    path = getattr(request.scope.get("route"), "path", None) or ""
    return action is Action.READ and (path + "/").startswith("/api/workspace/")


async def _covers_workspace(principal: Principal) -> bool:
    # Here, not at the top: it loads the MCP SDK, which the web app starts without.
    from repowise.server.mcp_server._http_auth import may_read_workspace

    return await may_read_workspace(principal)


async def _open_to_repo_scope(request: Request, principal: Principal, action: Action) -> bool:
    """Whether a repo-scoped *principal* may call a route that names no repo: a
    filtered listing, or a workspace read when its scope covers every member."""
    path = getattr(request.scope.get("route"), "path", None) or ""
    if (request.method, path) in _SCOPE_FILTERED_ROUTES:
        return True
    return _reads_workspace(request, action) and await _covers_workspace(principal)


async def _enforce_repo_scope(request: Request, principal: Principal) -> None:
    """403 unless the route's repo is in scope for the request's action. A
    repo-scoped principal is refused on routes that name no repo, except those
    :func:`_open_to_repo_scope` allows; an action-aware authorizer decides
    them from the action alone, and is asked about every member before a
    workspace read."""
    authorizer = get_authorizer()
    if not checks_repo_access(principal, authorizer):
        return
    action = request_action(request)
    repo_id = _route_repo_id(request)
    if repo_id:
        if authorize_repo(principal, (repo_id,), action, authorizer):
            return
        identifiers = await _repo_identifiers(request, repo_id)
        if authorize_repo(principal, identifiers, action, authorizer):
            return
    elif principal.repo_scope is not None:
        if await _open_to_repo_scope(request, principal, action):
            return
    elif authorize_repo(principal, (), action, authorizer):
        # Without a workspace the route itself answers that there is none.
        in_workspace = getattr(request.app.state, "workspace_config", None) is not None
        if not (in_workspace and _reads_workspace(request, action)):
            return
        if await _covers_workspace(principal):
            return
    raise HTTPException(status_code=403, detail="Repository is outside this credential's scope")


def request_principal(request: Request) -> Principal | None:
    """The principal ``verify_api_key`` stored on this request, if any."""
    return getattr(request.state, "principal", None)


def repo_checked_principal(request: Request) -> Principal | None:
    """The request's principal when repo checks run for it; None for an
    unrestricted caller."""
    principal = request_principal(request)
    return principal if principal is not None and checks_repo_access(principal) else None


def scoped_repo_id(request: Request) -> str | None:
    """The repo a repo-restricted principal was authorised for on this request;
    None for unrestricted callers and for routes that name no repo."""
    return _route_repo_id(request) if repo_checked_principal(request) is not None else None


async def may_reach_object_repo(
    request: Request, session: AsyncSession, repository_id: str
) -> bool:
    """Whether the caller may do this request's action in the repo that owns an
    object the route loaded by the object's own id.

    ``verify_api_key`` runs before that repo is known, so the handler asks here.
    A ``repo_id`` the request names has to be the owner too.
    """
    from repowise.core.persistence import crud

    principal = repo_checked_principal(request)
    if principal is None:
        return True
    repo = await crud.get_repository(session, repository_id)
    identifiers = await repo_identifiers(session, repo) if repo is not None else (repository_id,)
    named = _route_repo_id(request)
    if named is not None and named not in identifiers:
        return False
    return authorize_repo(principal, identifiers, request_action(request))


async def enforce_body_repo_scope(request: Request, body_repo_id: str | None) -> None:
    """403 unless the caller may do this request's action in the repo its JSON
    body names. A body that names none is a server-wide call, which
    ``verify_api_key`` decided, unless the query named a repo."""
    if repo_checked_principal(request) is None:
        return
    if body_repo_id:
        factory = resolve_session_factory(request.app.state, body_repo_id)
        async with get_session(factory) as session:
            if await may_reach_object_repo(request, session, body_repo_id):
                return
    elif scoped_repo_id(request) is None:
        return
    raise HTTPException(status_code=403, detail="Repository is outside this credential's scope")


async def _served_repo_ids(request: Request) -> list[str]:
    from repowise.core.persistence.models import Repository

    state = request.app.state
    async with get_session(state.session_factory) as session:
        ids = dict.fromkeys(await session.scalars(select(Repository.id)))
    ids.update(dict.fromkeys(getattr(state, "workspace_sessions", None) or {}))
    return list(ids)


async def reachable_repo_ids(request: Request) -> list[str] | None:
    """Ids of the served repos the caller may do this request's action in, for a
    listing that names no repo; None for an unrestricted caller."""
    principal = repo_checked_principal(request)
    if principal is None:
        return None
    action = request_action(request)
    return [
        i
        for i in await _served_repo_ids(request)
        if authorize_repo(principal, await _repo_identifiers(request, i), action)
    ]


async def enforce_every_repo_scope(request: Request) -> None:
    """403 unless the caller may do this request's action in every served repo,
    for a route that changes what they share. A workspace member that has no
    index yet is known by its alias alone."""
    principal = repo_checked_principal(request)
    if principal is None:
        return
    state = request.app.state
    served = await _served_repo_ids(request)
    indexed = {workspace_alias_for(state, i) for i in served}
    ws_config = getattr(state, "workspace_config", None)
    members = [r.alias for r in ws_config.repos] if ws_config is not None else []
    repos = [await _repo_identifiers(request, i) for i in served]
    repos += [(alias,) for alias in members if alias not in indexed]
    action = request_action(request)
    if not all(authorize_repo(principal, identifiers, action) for identifiers in repos):
        raise HTTPException(
            status_code=403,
            detail="This needs access to every repository on the server",
        )


async def verify_api_key(
    security_scopes: SecurityScopes,
    request: Request,
    auth: str | None = Security(_header_scheme),
) -> Principal:
    """Authenticate the caller and return its :class:`Principal`.

    With no credential configured only local callers are served; a request
    from anywhere else is rejected (fail-closed for network-exposed
    deployments, however the server was started). Otherwise requests must
    include ``Authorization: Bearer <key>`` carrying ``REPOWISE_API_KEY`` or a
    scoped token. The principal is also stored on ``request.state.principal``.

    ``auth`` is read again by the authenticator; declaring it here keeps the
    bearer scheme in the OpenAPI document. ``Security(verify_api_key,
    scopes=["tool:<name>"])`` additionally requires those tools in scope. A
    tool-scoped principal is refused on any route that declares neither tool
    scopes nor ``PER_CALL_TOOL_SCOPE``.
    """
    principal = await get_authenticator().authenticate(request)
    request.state.principal = principal
    await _enforce_repo_scope(request, principal)
    scopes = security_scopes.scopes
    if principal.tool_scope is not None and not any(
        s == PER_CALL_TOOL_SCOPE or s.startswith("tool:") for s in scopes
    ):
        raise HTTPException(status_code=403, detail="This credential is limited to tools")
    authorizer = get_authorizer()
    action = request_action(request)
    for scope in scopes:
        tool = scope.removeprefix("tool:")
        if tool != scope and not authorize_tool(principal, tool, action, authorizer):
            raise HTTPException(
                status_code=403, detail=f"Tool '{tool}' is outside this credential's scope"
            )
    return principal
