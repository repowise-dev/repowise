"""Bearer auth for the MCP HTTP transports (streamable HTTP and SSE).

Installed only when the server's :class:`~repowise.server.auth.Authenticator`
says a credential is configured; with none, the transports are served exactly
as before. The gate speaks the MCP authorization shape: an SDK ``TokenVerifier``
checks the bearer, a 401 carries ``WWW-Authenticate: Bearer
resource_metadata="..."``, and the RFC 9728 protected-resource document is
served at ``/.well-known/oauth-protected-resource``. An OAuth-backed
authenticator therefore plugs in by listing its ``authorization_servers``.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken, TokenVerifier
from starlette.authentication import AuthCredentials
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from repowise.core.registry import ToolEntry
from repowise.server.auth import (
    Action,
    Authenticator,
    Authorizer,
    Principal,
    action_for_safety,
    authorize_repo,
    authorize_tool,
    checks_repo_access,
    get_authenticator,
    get_authorizer,
    is_action_aware,
)

logger = logging.getLogger(__name__)

#: Lists repos rather than reading one; it filters its own output to the scope.
_SELF_SCOPED_TOOLS = frozenset({"list_repos"})
#: Takes ``repo`` as a filter over workspace data whose rows name other repos.
_WORKSPACE_WIDE_TOOLS = frozenset({"get_conformance"})

WELL_KNOWN = "/.well-known/oauth-protected-resource"
#: Externally visible base URL (``https://host[/prefix]``) for the metadata and
#: the 401 challenge, for servers behind a proxy. Otherwise a validated Host.
PUBLIC_URL_ENV = "REPOWISE_PUBLIC_URL"
_HOST_RE = re.compile(r"^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$")
_TOOL_PREFIX = "tool:"
_ALL_TOOLS = "tool:*"


def access_token_for(principal: Principal, token: str) -> AccessToken:
    """Express a principal in the SDK's token shape. Tool scope travels as
    ``tool:<name>`` scopes; repo scope, kind and the principal's own claims as
    claims."""
    scopes = (
        [_ALL_TOOLS]
        if principal.tool_scope is None
        else sorted(_TOOL_PREFIX + t for t in principal.tool_scope)
    )
    claims: dict[str, Any] = {"repowise_kind": principal.kind}
    if principal.repo_scope is not None:
        claims["repowise_repos"] = sorted(principal.repo_scope)
    if principal.claims:
        claims["repowise_claims"] = dict(principal.claims)
    return AccessToken(
        token=token, client_id=principal.id, scopes=scopes, subject=principal.id, claims=claims
    )


def principal_from_access_token(access: AccessToken) -> Principal:
    """The inverse of :func:`access_token_for`, for any SDK verifier's token.
    No ``tool:`` scopes at all means no tool restriction."""
    claims = access.claims or {}
    tools = [s[len(_TOOL_PREFIX) :] for s in access.scopes if s.startswith(_TOOL_PREFIX)]
    repos = claims.get("repowise_repos")
    own_claims = claims.get("repowise_claims")
    return Principal(
        id=access.subject or access.client_id,
        kind=str(claims.get("repowise_kind", "token")),
        repo_scope=frozenset(repos) if isinstance(repos, list) else None,
        tool_scope=None if not tools or "*" in tools else frozenset(tools),
        claims=dict(own_claims) if isinstance(own_claims, dict) else {},
    )


class PrincipalTokenVerifier(TokenVerifier):
    """An MCP SDK ``TokenVerifier`` backed by the server's Authenticator."""

    def __init__(self, authenticator: Authenticator | None = None) -> None:
        self._authenticator = authenticator

    async def verify_token(self, token: str) -> AccessToken | None:
        principal = await (self._authenticator or get_authenticator()).verify_token(token)
        return access_token_for(principal, token) if principal is not None else None


def protected_resource_metadata(resource: str, authorization_servers: tuple[str, ...]) -> dict:
    """RFC 9728 document. ``authorization_servers`` is optional there and
    omitted for static keys, which no authorization server issues."""
    doc: dict[str, Any] = {
        "resource": resource,
        "bearer_methods_supported": ["header"],
        "resource_name": "repowise",
    }
    if authorization_servers:
        doc["authorization_servers"] = list(authorization_servers)
    return doc


def _origin_and_prefix(scope: Scope) -> tuple[str, str]:
    """``scheme://host`` and any path prefix the public URL adds. The Host
    header is used only when it is a plain host[:port]."""
    public = os.environ.get(PUBLIC_URL_ENV, "").strip().rstrip("/")
    if public:
        parts = urlsplit(public)
        return f"{parts.scheme}://{parts.netloc}", parts.path
    scheme = scope.get("scheme") if scope.get("scheme") in ("http", "https") else "http"
    host = Headers(scope=scope).get("host", "")
    if not _HOST_RE.match(host):
        server = scope.get("server")
        host = f"{_bracket(server[0])}:{server[1]}" if server else "localhost"
    return f"{scheme}://{host}", ""


def _bracket(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def _quoted(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _metadata_doc(scope: Scope, resource_path: str) -> dict:
    origin, prefix = _origin_and_prefix(scope)
    servers = tuple(getattr(get_authenticator(), "authorization_servers", ()))
    return protected_resource_metadata(origin + prefix + resource_path, servers)


def _keyless_allows(conn: HTTPConnection) -> bool:
    """Whether a server with no credential serves this request.

    The peer must be loopback, as on the REST API. ``Host`` (and
    ``X-Forwarded-Host``) must not be a name DNS could rebind, and a browser
    ``Origin`` must be on loopback (any port, as the SDK's own loopback
    allowlist), since a wildcard bind turns the SDK's rebinding check off.
    """
    from repowise.server.deps import _hosts_not_rebindable, _loopback_port, client_is_local

    if not client_is_local(conn) or not _hosts_not_rebindable(conn.headers):
        return False
    origin = conn.headers.get("origin")
    return origin is None or _loopback_port(origin) is not None


class BearerGate:
    """ASGI wrapper: serves the metadata document, rejects missing or invalid
    bearers with 401, and hands the principal to the MCP app.

    Whether a credential is configured is checked per request, so a tokens
    file created after start-up gates the transport too. With none, a loopback
    peer passes straight through and any other gets 403, as on the REST API
    (``LocalAuthenticator.authenticate``).
    """

    def __init__(self, app: ASGIApp, endpoint: str) -> None:
        self.app = app
        self.endpoint = endpoint
        self.verifier = PrincipalTokenVerifier()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not get_authenticator().configured():
            if _keyless_allows(HTTPConnection(scope)):
                await self.app(scope, receive, send)
                return
            body = {
                "error": "forbidden",
                "error_description": "This server has no API key, so it answers only "
                "local tools on this machine. Set REPOWISE_API_KEY to serve others.",
            }
            await _send_json(send, 403, body, [])
            return
        root = scope.get("root_path", "")
        path = scope["path"]
        relative = path[len(root) :] if root and path.startswith(root) else path
        resource_path = root + self.endpoint
        if (
            relative in (WELL_KNOWN, WELL_KNOWN + self.endpoint)
            or path == WELL_KNOWN + resource_path
        ):
            await _send_json(send, 200, _metadata_doc(scope, resource_path), [])
            return

        access = None
        auth = Headers(scope=scope).get("authorization", "")
        if auth.lower().startswith("bearer "):
            access = await self.verifier.verify_token(auth[7:])
            if access is not None and access.expires_at and access.expires_at < int(time.time()):
                access = None
        if access is None:
            origin, prefix = _origin_and_prefix(scope)
            # RFC 9728 3.1: the well-known segment goes between host and path.
            metadata_url = f"{origin}{WELL_KNOWN}{prefix}{resource_path}"
            challenge = (
                'Bearer error="invalid_token", error_description="Authentication required", '
                f'resource_metadata="{_quoted(metadata_url)}"'
            )
            body = {"error": "invalid_token", "error_description": "Authentication required"}
            await _send_json(send, 401, body, [(b"www-authenticate", challenge.encode())])
            return

        user = AuthenticatedUser(access)
        scope["user"] = user
        scope["auth"] = AuthCredentials(access.scopes)
        scope.setdefault("state", {})["principal"] = principal_from_access_token(access)
        reset = auth_context_var.set(user)
        try:
            await self.app(scope, receive, send)
        finally:
            auth_context_var.reset(reset)


def gate(app: ASGIApp, endpoint: str) -> BearerGate:
    """Wrap an MCP transport app served at ``endpoint`` (``/mcp`` or ``/sse``)."""
    return BearerGate(app, endpoint)


def metadata_route(resource_path: str) -> Route:
    """The host-root RFC 9728 route for an MCP app mounted under a sub-path,
    e.g. ``metadata_route("/sub/mcp")`` beside ``Mount("/sub", app=...)``."""

    async def endpoint(request: Request) -> Response:
        if not get_authenticator().configured():
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        return JSONResponse(_metadata_doc(request.scope, resource_path))

    return Route(WELL_KNOWN + resource_path, endpoint, methods=["GET"])


async def _send_json(send: Send, status: int, body: dict, headers: list) -> None:
    raw = json.dumps(body).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(raw)).encode()),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": raw})


# ---------------------------------------------------------------------------
# Per-call scope
# ---------------------------------------------------------------------------


def _served_checkout_path(repo: str, served: str | None) -> bool:
    """Whether *repo* is a path the single-repo server resolves to its own repo:
    inside the served checkout or another worktree of it (same rule as tools)."""
    if not served or not Path(repo).is_absolute():
        return False
    from repowise.core.git_head import match_checkout

    return match_checkout(repo, served) is not None


def _call_targets(arguments: dict[str, Any]) -> list[tuple[str | None, ...]]:
    """The repos one tool call would read, each as its accepted identifiers:
    the repo id (None when it cannot be read) and the alias or name."""
    from repowise.server.mcp_server import _state

    repo = arguments.get("repo")
    registry = _state._registry
    if registry is not None:
        try:
            resolved = registry.resolve_repo_param(repo)
        except ValueError:
            return [(repo,)]
        aliases = resolved if isinstance(resolved, list) else [resolved]
        return [(registry.repo_id(alias), alias) for alias in aliases]
    # "." names the served repo, as in the tools (_get_repo).
    if (
        repo
        and Path(repo) != Path(".")
        and not _served_checkout_path(repo, _state.served_path())
    ):
        return [(repo,)]
    served = _state.served_path()
    name = Path(served).name if served else None
    return [(_state._served_repo_id, name)]


def _tool_entry(tool: str) -> ToolEntry | None:
    """The registry's entry for *tool*, or None for a name it does not know."""
    from repowise.core.registry import mcp_tool_registry
    from repowise.server.mcp_server import ensure_full_surface

    # A served tool is registered already; only a name the registry lacks
    # needs the rest of the catalog, which tool modules import lazily.
    for attempt in range(2):
        if attempt:
            ensure_full_surface()
        for entry in mcp_tool_registry.entries():
            if entry.name == tool:
                return entry
    return None


def tool_action(tool: str) -> Action:
    """``WRITE`` for a tool declared mutating, or one the registry does not
    know (fail closed); otherwise ``READ``."""
    entry = _tool_entry(tool)
    return Action.WRITE if entry is None else action_for_safety(entry.safety)


def _takes_repo(tool: str) -> bool:
    """Whether *tool* reads a ``repo`` argument. False for a name the registry
    does not know (fail closed)."""
    entry = _tool_entry(tool)
    return entry is not None and "repo" in inspect.signature(entry.fn).parameters


def _scope_arguments(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """*arguments* as the repo check reads them: the repo the tool will use.

    A tool that takes no ``repo`` ignores one the caller sent, so it stands
    for nothing. In a workspace such a tool answers across every repo, which
    is ``repo="all"``; on a single-repo server it reads the served repo.
    """
    from repowise.server.mcp_server import _state

    if _takes_repo(tool) and tool not in _WORKSPACE_WIDE_TOOLS:
        return arguments
    return {} if _state._registry is None else {"repo": "all"}


async def may_read_workspace(principal: Principal) -> bool:
    """Whether *principal* may read every repo of the served workspace.

    Decided on every call: it also counts a member added to the workspace file
    since the server started, and one removed that the cross-repo data still names.
    """
    from repowise.server.mcp_server import _state

    registry = _state._registry
    if registry is None:
        return not checks_repo_access(principal)
    await registry.ensure_repo_ids()
    try:
        # Both read member indexes from disk.
        members = await asyncio.to_thread(
            lambda: _call_targets({"repo": "all"}) + registry.unloaded_members()
        )
    except Exception:  # an unreadable member list covers nobody
        logger.warning("workspace_members_unreadable", exc_info=True)
        return False
    # Ceiling: a removed member is known by the alias the loaded map names, and
    # artifacts read from disk (the estate) are not compared. Recording each
    # artifact's member ids when it is written is the upgrade path.
    enricher = _state._cross_repo_enricher
    if enricher is not None:
        members += [(alias,) for alias in enricher.repos - {ids[-1] for ids in members}]
    # A workspace with no member has nothing a limited token covers.
    return bool(members) and all(authorize_repo(principal, ids) for ids in members)


def reads_every_repo(tool: str, arguments: dict[str, Any]) -> bool:
    """Whether the call reads the whole workspace rather than one repo."""
    return _scope_arguments(tool, arguments).get("repo") == "all"


def _call_action(tool: str, authorizer: Authorizer) -> Action:
    # Only an action-aware authorizer reads it; skip the lookup otherwise.
    return tool_action(tool) if is_action_aware(authorizer) else Action.READ


def tool_allowed(principal: Principal, tool: str, authorizer: Authorizer | None = None) -> bool:
    """Whether ``principal`` may run ``tool``, with the tool's action."""
    authorizer = authorizer or get_authorizer()
    return authorize_tool(principal, tool, _call_action(tool, authorizer), authorizer)


def call_denial(principal: Principal, tool: str, arguments: dict[str, Any]) -> str | None:
    """Why ``principal`` may not make this call, or None when it may.

    The repo checked is the one the tool will read (:func:`_scope_arguments`).
    ``repo="all"`` needs every repo it expands to. The context the tool then
    opens is checked again where it is resolved (``_helpers._resolve_repo_context``),
    since only there is the repository known for certain.
    """
    authorizer = get_authorizer()
    action = _call_action(tool, authorizer)
    if not authorize_tool(principal, tool, action, authorizer):
        return f"Tool '{tool}' is outside this credential's scope."
    if tool in _SELF_SCOPED_TOOLS or not checks_repo_access(principal, authorizer):
        return None
    arguments = _scope_arguments(tool, arguments)
    if arguments.get("repo") == "all":
        if not all(
            authorize_repo(principal, ids, action, authorizer) for ids in _call_targets(arguments)
        ):
            return (
                "This call reads every repository (repo='all'), and some are outside "
                "this credential's scope."
            )
        return None
    for identifiers in _call_targets(arguments):
        if not authorize_repo(principal, identifiers, action, authorizer):
            return "Repository is outside this credential's scope."
    return None
