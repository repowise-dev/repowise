"""#6468: a workspace call without ``repo`` answers about the caller's repo.

The calling session's MCP roots name the member; the configured default stays
the fallback when the client has no roots, or none inside the workspace.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from mcp.types import ListRootsResult, Root

from repowise.core.workspace.registry import RepoRegistry, caller_alias
from repowise.server.mcp_server import _caller_repo, _state
from tests.unit.workspace.test_registry import _make_workspace


@pytest.fixture
def registry(tmp_path):
    (tmp_path / "frontend" / "src").mkdir(parents=True)
    return RepoRegistry(tmp_path, _make_workspace(tmp_path, ["backend", "frontend"], "backend"))


class _Session:
    def __init__(self, roots=(), *, capable=True, fail=None):
        self.capable, self.fail, self.calls = capable, fail, 0
        self.roots = [Root(uri=r.as_uri() if hasattr(r, "as_uri") else r) for r in roots]

    def check_client_capability(self, capability):
        return self.capable

    async def send_request(self, request, result_type, metadata=None):
        assert metadata.related_request_id == "req-1"
        self.calls += 1
        if self.fail == "hang":
            await asyncio.sleep(10)
        if self.fail:
            raise RuntimeError("client refused")
        return ListRootsResult(roots=self.roots)


def test_caller_alias_overrides_the_configured_default(registry):
    assert registry.get_default_alias() == "backend"
    token = caller_alias.set("frontend")
    try:
        assert registry.get_default_alias() == "frontend"
        assert registry.resolve_repo_param(None) == "frontend"
    finally:
        caller_alias.reset(token)
    token = caller_alias.set("gone")  # not a member: the configured default
    try:
        assert registry.get_default_alias() == "backend"
    finally:
        caller_alias.reset(token)


def _context(session, query=None, *, request=True):
    """A request context; *request* False is stdio, which has no HTTP request."""
    http = SimpleNamespace(query_params=query or {}) if request else None
    return SimpleNamespace(request=http, session=session, request_id="req-1")


@pytest.mark.parametrize("sub", ["", "src"])
async def test_a_root_in_a_member_names_it_once_per_session(registry, tmp_path, sub):
    session = _Session([tmp_path / "elsewhere", tmp_path / "frontend" / sub])
    for _ in range(2):
        binding = await _caller_repo.caller_binding(_context(session), registry)
        assert binding == _caller_repo.Binding("frontend")
    assert session.calls == 1


async def test_a_root_uri_is_decoded_once(tmp_path):
    asked: list[str] = []
    recorder = SimpleNamespace(
        resolve_repo_param=lambda path: asked.append(path) or "x",
        match_checkout=lambda path: None,
    )
    for name in ("my dir", "a%41b"):
        session = _Session([tmp_path / name])
        assert (await _caller_repo._roots_binding(session, "req-1", recorder, False)).alias == "x"
    assert asked == [str(tmp_path / "my dir"), str(tmp_path / "a%41b")]


@pytest.mark.parametrize(
    ("session", "reason"),
    [
        (_Session(capable=False), "the client declares no MCP roots"),
        (_Session(["file:///nowhere/at/all"]), "no client root is inside a workspace repo"),
        (_Session(fail="error"), "the client did not answer roots/list"),
        (_Session(fail="hang"), "the client did not answer roots/list"),
    ],
    ids=["no-roots-capability", "outside", "error", "timeout"],
)
async def test_no_usable_root_keeps_the_default_and_is_cached(
    registry, session, reason, monkeypatch
):
    monkeypatch.setattr(_caller_repo, "_ROOTS_TIMEOUT_S", 0.05)
    for _ in range(2):
        binding = await _caller_repo.caller_binding(_context(session), registry)
        assert binding == _caller_repo.Binding(None, reason=reason)
    assert session.calls == (1 if session.capable else 0)
    # stdio: its default is its launch member, so there is nothing to note.
    stdio = await _caller_repo._roots_binding(session, "req-1", registry, False)
    assert stdio.reason is None


async def test_the_url_repo_beats_roots_and_an_unknown_one_is_refused(registry, tmp_path):
    from mcp.server.fastmcp.exceptions import ToolError

    session = _Session([tmp_path / "frontend"])
    binding = await _caller_repo.caller_binding(_context(session, {"repo": "backend"}), registry)
    assert binding == _caller_repo.Binding("backend")
    assert session.calls == 0
    with pytest.raises(ToolError, match=r"server URL's \?repo=: 'nope'") as refused:
        await _caller_repo.caller_binding(_context(session, {"repo": "nope"}), registry)
    assert "backend" not in str(refused.value)  # a scoped token must not learn the aliases
    with pytest.raises(ToolError, match="not 'all'"):
        await _caller_repo.caller_binding(_context(session, {"repo": "all"}), registry)


async def test_roots_list_changed_asks_again(registry, tmp_path):
    session = _Session([tmp_path / "frontend"])
    await _caller_repo.caller_binding(_context(session), registry)
    await _caller_repo.roots_changed(None)
    session.roots = [Root(uri=(tmp_path / "backend").as_uri())]
    assert (await _caller_repo.caller_binding(_context(session), registry)).alias == "backend"
    assert session.calls == 2


async def test_a_change_during_the_ask_is_not_masked(registry, tmp_path):
    session = _Session([tmp_path / "frontend"])
    send = session.send_request

    async def changes_midway(*args, **kwargs):
        await _caller_repo.roots_changed(None)
        return await send(*args, **kwargs)

    session.send_request = changes_midway
    await _caller_repo.caller_binding(_context(session), registry)
    session.send_request = send
    await _caller_repo.caller_binding(_context(session), registry)
    assert session.calls == 2


async def test_roots_spanning_members_use_the_first_and_say_so(registry, tmp_path):
    session = _Session([tmp_path / "frontend", tmp_path / "backend"])
    binding = await _caller_repo.caller_binding(_context(session), registry)
    assert binding.alias == "frontend"
    assert binding.reason == "the client roots span frontend, backend and the first was used"


async def test_a_one_member_workspace_has_nothing_to_note(tmp_path):
    one = RepoRegistry(tmp_path, _make_workspace(tmp_path, ["solo"]))
    binding = await _caller_repo.caller_binding(_context(_Session(capable=False)), one)
    assert binding == _caller_repo.Binding(None)


@pytest.fixture
def served(registry, monkeypatch):
    """Call *tool* through an in-memory client whose roots are *roots*."""
    from mcp.shared.memory import create_connected_server_and_client_session

    from repowise.server.mcp_server import ensure_full_surface, mcp

    @asynccontextmanager
    async def no_lifespan(_server):
        yield {}

    ensure_full_surface()
    monkeypatch.setattr(mcp._mcp_server, "lifespan", no_lifespan)
    monkeypatch.setattr(_state, "_registry", registry)

    real = _caller_repo.caller_binding

    async def call(tool, roots, args=None, *, http=None):
        """*http* is the server URL's query: the call then comes over HTTP, not stdio."""

        async def list_roots(_ctx):
            return ListRootsResult(roots=[Root(uri=r.as_uri()) for r in roots])

        async def over_http(context, registry):
            request = SimpleNamespace(query_params=http) if http is not None else None
            return await real(
                SimpleNamespace(
                    request=request, session=context.session, request_id=context.request_id
                ),
                registry,
            )

        monkeypatch.setattr(_caller_repo, "caller_binding", over_http)
        async with create_connected_server_and_client_session(
            mcp._mcp_server, list_roots_callback=list_roots if roots else None
        ) as client:
            return await client.call_tool(tool, args or {})

    return call


async def _default_repo(served, roots) -> str:
    reply = await served("list_repos", roots)
    assert not reply.isError, reply.content
    return json.loads(reply.content[0].text)["default_repo"]


async def test_a_tool_call_without_repo_answers_about_the_callers_root(served, tmp_path):
    assert await _default_repo(served, [tmp_path / "frontend" / "src"]) == "frontend"
    assert await _default_repo(served, []) == "backend"
    assert caller_alias.get() is None


@pytest.mark.parametrize(("scope", "denied"), [("backend", True), ("frontend", False)])
async def test_a_scoped_credential_is_checked_against_the_callers_repo(
    served, tmp_path, monkeypatch, scope, denied
):
    from repowise.server.auth import Principal
    from repowise.server.mcp_server._server import _RepowiseMCP

    principal = Principal("token:t", "token", frozenset({scope}), None)
    monkeypatch.setattr(_RepowiseMCP, "_request_principal", lambda self: principal)
    reply = await served("get_overview", [tmp_path / "frontend"])
    refused = "outside this credential's scope" in reply.content[0].text
    assert refused is denied, reply.content


def _meta(reply) -> dict:
    return json.loads(reply.content[0].text).get("_meta") or {}


async def test_a_repo_less_http_call_without_roots_notes_the_default(served):
    note = _meta(await served("get_overview", [], http={}))["default_repo_note"]
    assert note.startswith("Answered about 'backend' because the client declares no MCP roots.")
    assert "?repo=<alias>" in note


async def test_roots_spanning_members_are_noted(served, tmp_path):
    reply = await served("get_overview", [tmp_path / "frontend", tmp_path / "backend"], http={})
    assert "Answered about 'frontend' because the client roots span frontend, backend" in (
        _meta(reply)["default_repo_note"]
    )


@pytest.mark.parametrize(
    ("tool", "args", "http"),
    [
        ("get_overview", {"repo": "backend"}, {}),  # explicit repo
        ("get_overview", {}, {"repo": "frontend"}),  # the URL names it
        ("get_overview", {}, None),  # stdio
        ("get_context", {"targets": ["frontend:src"]}, {}),  # routed batch
        ("search_codebase", {"query": "x", "repo": "all"}, {}),
        ("list_repos", {}, {}),
    ],
    ids=["explicit", "url", "stdio", "routed", "all", "list_repos"],
)
async def test_no_note_where_the_default_was_not_silently_used(served, tool, args, http):
    reply = await served(tool, [], args, http=http)
    assert "default_repo_note" not in _meta(reply), reply.content


async def test_the_url_repo_answers_and_is_auth_checked(served, monkeypatch):
    from repowise.server.auth import Principal
    from repowise.server.mcp_server._server import _RepowiseMCP

    assert json.loads((await served("list_repos", [], http={"repo": "frontend"})).content[0].text)[
        "default_repo"
    ] == "frontend"
    principal = Principal("token:t", "token", frozenset({"backend"}), None)
    monkeypatch.setattr(_RepowiseMCP, "_request_principal", lambda self: principal)
    reply = await served("get_overview", [], http={"repo": "frontend"})
    assert "outside this credential's scope" in reply.content[0].text, reply.content


async def test_the_callers_worktree_stands_in_for_its_members_checkout(
    registry, tmp_path, monkeypatch
):
    from repowise.server.mcp_server import _workspace_routing

    monkeypatch.setattr(_state, "_registry", registry)
    worktree = tmp_path / "frontend-wt"
    (worktree / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "main.py").write_text("")
    (worktree / "src" / "main.py").write_text("")
    token = _caller_repo.bind(_caller_repo.Binding("frontend", worktree))
    alias_token = caller_alias.set("frontend")
    try:
        assert _workspace_routing._repo_roots()["frontend"] == worktree
        assert _workspace_routing._repo_roots()["backend"] == tmp_path / "backend"
        in_wt, in_main = await _workspace_routing.route_targets(
            [str(worktree / "src" / "main.py"), str(tmp_path / "frontend" / "src" / "main.py")]
        )
    finally:
        caller_alias.reset(alias_token)
        _caller_repo.unbind(token)
    assert (in_wt.repo, in_wt.missed) == ("frontend", False)
    # Accepted cost: a path into the member's main checkout no longer routes.
    assert in_main.missed
