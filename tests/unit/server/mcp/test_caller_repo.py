"""A workspace call without ``repo`` answers about the caller's repo.

The server URL's ``?repo=`` or the calling session's MCP roots name the
member; the configured default stays the fallback when neither does.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from types import SimpleNamespace

import pytest
from mcp.types import ListRootsResult, Root

from repowise.core.git_head import CheckoutMatch
from repowise.core.workspace.registry import RepoRegistry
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


_NO_ROOT = "no client root is inside a workspace repo you can read"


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


def _recorder(asked: list[str]):
    """A registry that matches every path to member ``x`` and records it."""
    own = SimpleNamespace(same_checkout=True)
    return SimpleNamespace(match_checkout=lambda path: asked.append(path) or ("x", own))


async def test_a_root_uri_is_decoded_once(tmp_path):
    asked: list[str] = []
    for name in ("my dir", "a%41b", "a%3Ab"):
        session = _Session([tmp_path / name])
        roots, _ = await _caller_repo._client_roots(session, "req-1", _recorder(asked))
        assert list(roots) == ["x"]
    assert asked == [str(tmp_path / name) for name in ("my dir", "a%41b", "a%3Ab")]


@pytest.mark.parametrize("uri", ["file:///c%3A/Users/me/proj", "file:///C:/Users/me/proj"])
async def test_a_windows_drive_root_is_read(uri, monkeypatch):
    import nturl2path

    monkeypatch.setattr(_caller_repo, "url2pathname", nturl2path.url2pathname)
    asked: list[str] = []
    await _caller_repo._client_roots(_Session([uri]), "req-1", _recorder(asked))
    # Since 3.13 url2pathname keeps the drive's case; the registry match is case-blind there.
    assert [path.lower() for path in asked] == ["c:\\users\\me\\proj"]


async def test_a_malformed_windows_root_is_skipped(monkeypatch):
    import nturl2path

    monkeypatch.setattr(_caller_repo, "url2pathname", nturl2path.url2pathname)
    asked: list[str] = []
    session = _Session(["file:///a:b:c", "file:///C:/proj"])
    roots, _ = await _caller_repo._client_roots(session, "req-1", _recorder(asked))
    assert asked[-1] == "C:\\proj" and list(roots) == ["x"]


async def test_a_root_at_the_workspace_root_is_not_a_member(registry, tmp_path):
    binding = await _caller_repo.caller_binding(_context(_Session([tmp_path])), registry)
    assert binding == _caller_repo.Binding(None, reason=_NO_ROOT)


@pytest.mark.parametrize(
    ("session", "reason", "asks"),
    [
        (_Session(capable=False), "the client declares no MCP roots", 0),
        (_Session(["file:///nowhere/at/all"]), _NO_ROOT, 1),
        # A failed ask is not cached: the next call asks again.
        (_Session(fail="error"), "the client did not answer roots/list", 2),
        (_Session(fail="hang"), "the client did not answer roots/list", 2),
    ],
    ids=["no-roots-capability", "outside", "error", "timeout"],
)
async def test_no_usable_root_keeps_the_default(registry, session, reason, asks, monkeypatch):
    monkeypatch.setattr(_caller_repo, "_ROOTS_TIMEOUT_S", 0.05)
    for _ in range(2):
        binding = await _caller_repo.caller_binding(_context(session), registry)
        assert binding == _caller_repo.Binding(None, reason=reason)
    assert session.calls == asks
    # stdio: its default is its launch member, so there is nothing to note.
    stdio = await _caller_repo.caller_binding(_context(session, request=False), registry)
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
    loop = tmp_path / "loop"
    with suppress(OSError):  # no symlinks: the unknown path is still refused
        loop.symlink_to(loop)
    with pytest.raises(ToolError, match=r"server URL's \?repo=: '.*loop'"):
        await _caller_repo.caller_binding(_context(session, {"repo": str(loop)}), registry)


def _worktree_registry(worktree, owner=("frontend",)):
    """A registry where *worktree*, while it exists, is another worktree of ``owner[0]``."""
    match = CheckoutMatch(worktree, False, 0)
    return SimpleNamespace(
        match_checkout=lambda path: (owner[0], match) if worktree.is_dir() else None,
    )


async def test_a_url_repo_path_in_a_worktree_serves_that_worktree(tmp_path):
    worktree = tmp_path / "frontend-wt"
    worktree.mkdir()
    query = {"repo": str(worktree)}
    binding = await _caller_repo.caller_binding(
        _context(_Session(), query), _worktree_registry(worktree)
    )
    assert binding == _caller_repo.Binding("frontend", worktree)


async def test_a_narrowed_scope_applies_to_cached_roots(registry, tmp_path):
    session = _Session([tmp_path / "frontend", tmp_path / "backend"])
    first = await _caller_repo.caller_binding(_context(session), registry, lambda alias: True)
    assert first.alias == "frontend"
    # The scope narrows within the session: the cached roots are filtered again.
    narrowed = await _caller_repo.caller_binding(
        _context(session), registry, lambda alias: alias == "backend"
    )
    assert narrowed == _caller_repo.Binding("backend")
    none = await _caller_repo.caller_binding(_context(session), registry, lambda alias: False)
    # The same reason as a root in no member: unreadable must not tell members apart.
    assert none == _caller_repo.Binding(None, reason=_NO_ROOT)
    assert session.calls == 1


async def test_a_cached_worktree_root_is_matched_again_each_call(tmp_path):
    worktree = tmp_path / "frontend-wt"
    worktree.mkdir()
    owner = ["frontend"]
    registry = _worktree_registry(worktree, owner)
    session = _Session([worktree])
    stdio = _context(session, request=False)
    binding = await _caller_repo.caller_binding(stdio, registry)
    assert binding == _caller_repo.Binding("frontend", worktree)
    owner[0] = "backend"  # the path is now another repo's worktree
    binding = await _caller_repo.caller_binding(stdio, registry)
    assert binding == _caller_repo.Binding("frontend")
    owner[0] = "frontend"
    worktree.rmdir()  # git worktree remove
    binding = await _caller_repo.caller_binding(stdio, registry)
    assert binding == _caller_repo.Binding("frontend")
    assert session.calls == 1  # all from the cached roots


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


async def test_a_one_member_workspace_has_nothing_to_note(tmp_path):
    one = RepoRegistry(tmp_path, _make_workspace(tmp_path, ["solo"]))
    binding = await _caller_repo.caller_binding(_context(_Session(capable=False)), one)
    assert binding == _caller_repo.Binding(None)


@pytest.fixture
def served(registry, monkeypatch):
    """Call *tool* through an in-memory client whose roots are *roots*."""
    from mcp.shared.memory import create_connected_server_and_client_session

    from repowise.server.mcp_server import _tool_selection, ensure_full_surface, mcp

    @asynccontextmanager
    async def no_lifespan(_server):
        yield {}

    ensure_full_surface()
    # A server booted earlier in this process may have trimmed the shared tool list.
    monkeypatch.setattr(mcp._tool_manager, "_tools", dict(_tool_selection._full_surface))
    monkeypatch.setattr(mcp._mcp_server, "lifespan", no_lifespan)
    monkeypatch.setattr(_state, "_registry", registry)

    real = _caller_repo.caller_binding

    async def call(tool, roots, args=None, *, http=None):
        """*http* is the server URL's query: the call then comes over HTTP, not stdio."""

        async def list_roots(_ctx):
            return ListRootsResult(roots=[Root(uri=r.as_uri()) for r in roots])

        async def over_http(context, registry, readable=None):
            request = SimpleNamespace(query_params=http) if http is not None else None
            return await real(
                SimpleNamespace(
                    request=request, session=context.session, request_id=context.request_id
                ),
                registry,
                readable,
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


@pytest.mark.parametrize("tool", ["get_overview", "list_repos"])
@pytest.mark.parametrize("url_repo", ["nope", "frontend"])
async def test_a_scoped_credential_cannot_tell_an_unknown_url_repo_apart(
    served, monkeypatch, tool, url_repo
):
    from repowise.server.auth import Principal
    from repowise.server.mcp_server._server import _RepowiseMCP

    principal = Principal("token:t", "token", frozenset({"backend"}), None)
    monkeypatch.setattr(_RepowiseMCP, "_request_principal", lambda self: principal)
    reply = await served(tool, [], http={"repo": url_repo})
    assert reply.isError and reply.content[0].text == (
        f"Fix the server URL's ?repo=: '{url_repo}' is not a repo you can read in the "
        "server's .repowise-workspace.yaml."
    ), reply.content
    assert not (await served(tool, [], http={"repo": "backend"})).isError


@pytest.mark.parametrize("args", [{}, {"repo": "backend"}, {"repo": "all"}])
async def test_a_bad_url_repo_refuses_every_call(served, args):
    """A server URL mistake is reported on the first call, whatever it names."""
    reply = await served("get_overview", [], args, http={"repo": "nope"})
    assert "Fix the server URL's ?repo=" in reply.content[0].text, reply.content


async def test_a_scoped_credential_is_checked_against_the_callers_repo(
    served, tmp_path, monkeypatch
):
    from repowise.server.auth import Principal
    from repowise.server.mcp_server._server import _RepowiseMCP

    # Checked against the default (backend), this call would be refused.
    principal = Principal("token:t", "token", frozenset({"frontend"}), None)
    monkeypatch.setattr(_RepowiseMCP, "_request_principal", lambda self: principal)
    reply = await served("get_overview", [tmp_path / "frontend"])
    assert "outside this credential's scope" not in reply.content[0].text, reply.content


def _meta(reply) -> dict:
    return json.loads(reply.content[0].text).get("_meta") or {}


@pytest.mark.parametrize("targets", [["nope.py"], ["src", "frontend:src"]])
async def test_a_routed_batch_the_default_answers_in_part_is_noted(served, targets):
    reply = await served("get_context", [], {"targets": targets}, http={})
    assert "default_repo_note" in _meta(reply), reply.content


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


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_symbol", {"symbol_id": "src/fe.py::f"}),  # a path only frontend has
        ("get_symbol", {"symbol_id": "frontend:src/fe.py::f"}),
        ("get_risk", {"changed_files": ["src/fe.py", "gone.py"]}),  # the deleted file follows
        ("get_risk", {"targets": ["src/fe.py", "be.py"]}),  # refused: two repos
        ("get_health", {"targets": ["src/fe.py", "be.py"]}),
        ("get_health", {"targets": ["src/fe.py"]}),
    ],
)
async def test_no_note_when_the_default_did_not_answer_a_routed_call(served, tmp_path, tool, args):
    (tmp_path / "frontend" / "src" / "fe.py").write_text("")
    (tmp_path / "backend").mkdir(exist_ok=True)
    (tmp_path / "backend" / "be.py").write_text("")
    reply = await served(tool, [], args, http={})
    assert "default_repo_note" not in _meta(reply), reply.content


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("get_symbol", {"symbol_id": "nope.py::f"}),
        ("get_risk", {"targets": ["nope.py"]}),
        ("get_health", {"targets": ["nope.py"]}),
    ],
)
async def test_a_target_no_repo_has_is_noted_as_the_defaults(served, tool, args):
    reply = await served(tool, [], args, http={})
    assert "default_repo_note" in _meta(reply), reply.content


@pytest.mark.parametrize("holder", ["frontend", "backend"])
async def test_restoring_an_omission_ref_adds_no_note(served, tmp_path, holder):
    """The ref names its content: no repo was picked for the caller."""
    from repowise.core.distill.store import OmissionStore, default_store_path

    store = OmissionStore(default_store_path(tmp_path / holder))
    ref = store.put("payload", source="mcp:get_context", original_tokens=9, kept_tokens=1)
    store.close()
    reply = await served("get_symbol", [], {"symbol_id": f"repowise#{ref}"}, http={})
    assert json.loads(reply.content[0].text)["content"] == "payload", reply.content
    assert "default_repo_note" not in _meta(reply), reply.content


def test_a_worktree_callers_own_member_is_one_of_the_other_roots(registry, monkeypatch, tmp_path):
    """Its store holds what an explicit repo=<alias> call cut: a restore must look there."""
    from repowise.server.mcp_server._workspace_routing import other_repo_roots

    monkeypatch.setattr(_state, "_registry", registry)
    tokens = _caller_repo.bind(_caller_repo.Binding("frontend", tmp_path / "frontend-wt"))
    try:
        assert dict(other_repo_roots()) == {
            "backend": tmp_path / "backend",
            "frontend": tmp_path / "frontend",
        }
    finally:
        _caller_repo.unbind(tokens)
    assert dict(other_repo_roots()) == {"frontend": tmp_path / "frontend"}


async def test_a_call_that_names_a_repo_still_reads_the_sessions_default(served, monkeypatch):
    """default_repo and is_default must name the repo a repo-less call answers about."""
    from repowise.server.mcp_server._server import _RepowiseMCP

    seen: list[tuple] = []
    real = _RepowiseMCP._authorized_call

    async def probe(self, principal, name, arguments, tool):
        seen.append((arguments.get("repo"), _state._registry.get_default_alias()))
        seen.append(_caller_repo.current())
        return await real(self, principal, name, arguments, tool)

    monkeypatch.setattr(_RepowiseMCP, "_authorized_call", probe)
    bound = _caller_repo.Binding
    for repo in ("backend", "all"):
        await served("get_overview", [], {"repo": repo}, http={"repo": "frontend"})
        assert seen[-2:] == [(repo, "frontend"), bound("frontend")]
        # Fallen back to the default: a named repo carries no reason, so no note.
        await served("get_overview", [], {"repo": repo}, http={})
        assert seen[-2:] == [(repo, "backend"), bound(None)]


async def test_an_empty_repo_is_a_call_without_one(served):
    reply = await served("get_overview", [], {"repo": ""}, http={})
    assert "default_repo_note" in _meta(reply), reply.content


def test_a_reference_is_marked_with_the_worktree_that_answered(tmp_path):
    """Only a marked reference sends its follow-up back to the worktree."""
    from repowise.server.mcp_server import _checkout
    from repowise.server.mcp_server._references import source_reference
    from repowise.server.mcp_server._workspace_routing import reference_repo

    fields = {"verification_basis": "live", "source_kind": "file"}
    worktree = tmp_path / "frontend-wt"
    token = _checkout.open_call()
    try:
        plain = source_reference("Frontend", "src/a.py", **fields)
        _checkout._note(_checkout.CallerCheckout(worktree, tmp_path / "frontend"))
        marked = source_reference("Frontend", "src/a.py", **fields)
    finally:
        _checkout.close_call(token)
    assert "checkout" not in plain and marked == {**plain, "checkout": str(worktree)}

    tokens = _caller_repo.bind(_caller_repo.Binding("Frontend", worktree))
    try:
        assert reference_repo(marked) == str(worktree)
        assert reference_repo(plain) == "frontend"  # built by the member's own checkout
        assert reference_repo({**plain, "checkout": str(tmp_path / "other-wt")}) == "frontend"
    finally:
        _caller_repo.unbind(tokens)
    assert reference_repo(marked) == "frontend"  # the session left the worktree
