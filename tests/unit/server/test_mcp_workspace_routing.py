"""Workspace target routing for get_context, get_symbol, get_risk and get_health.

Builds on the two-repo ``workspace_mcp`` fixture (backend is the default, both
repos have ``src/probe.py``) and adds a third repo so a path can be ambiguous.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.server.mcp_server import _state
from repowise.server.mcp_server._workspace_routing import Route, route_targets
from tests.unit.server.test_mcp_workspace import (  # noqa: F401  (fixture)
    _make_repo_context,
    workspace_mcp,
)


@pytest.fixture
async def routed_ws(workspace_mcp):  # noqa: F811
    root = workspace_mcp.workspace_root
    docs_root = root / "docs-site"
    (docs_root / "src").mkdir(parents=True)
    workspace_mcp._contexts["docs"] = await _make_repo_context("docs", str(docs_root), pages=[])
    workspace_mcp.ws_config.repos.append(SimpleNamespace(alias="docs", path="docs-site"))
    (root / "web-client/src/only_fe.py").write_text("def only_fe():\n    return 1\n")
    for repo in ("web-client", "docs-site"):
        (root / repo / "src/shared.py").write_text("def shared():\n    return 2\n")
    return workspace_mcp


def _by_target(routes: list[Route]) -> dict[str, Route]:
    return {r.target: r for r in routes}


# -- the router -------------------------------------------------------------


async def test_router_is_off_outside_workspace_mode():
    assert _state._registry is None
    assert await route_targets(["src/probe.py", "frontend:src/probe.py"]) is None


async def test_router_rules(routed_ws):
    abs_fe = str(routed_ws.workspace_root / "web-client" / "src" / "only_fe.py")
    routes = _by_target(
        await route_targets(
            [
                "src/probe.py",
                "src/only_fe.py",
                "FRONTEND:src/probe.py::frontend_probe",
                "src/shared.py",
                "src/nowhere.py",
                "module:src",
                "backend_probe",
                abs_fe,
                "src/only_fe.py:1-2",
                "src/only_fe.py:2:5",
            ]
        )
    )
    # Present in the default repo: served there, as before.
    assert routes["src/probe.py"] == Route("src/probe.py", "src/probe.py", "backend")
    assert routes["src/only_fe.py"].repo == "frontend"
    assert routes["src/only_fe.py"].routed
    prefixed = routes["FRONTEND:src/probe.py::frontend_probe"]
    assert (prefixed.repo, prefixed.local) == ("frontend", "src/probe.py::frontend_probe")
    assert routes["src/shared.py"].repo is None
    assert routes["src/shared.py"].candidates == ("frontend", "docs")
    assert routes["src/nowhere.py"].repo == "backend"
    assert routes["src/nowhere.py"].missed
    # Target kinds and bare names never leave the default repo.
    assert routes["module:src"] == Route("module:src", "module:src", "backend")
    assert routes["backend_probe"] == Route("backend_probe", "backend_probe", "backend")
    assert (routes[abs_fe].repo, routes[abs_fe].local) == ("frontend", "src/only_fe.py")
    assert routes["src/only_fe.py:1-2"].repo == "frontend"
    # An editor's line and column, as in ``path:line:col``.
    assert routes["src/only_fe.py:2:5"].repo == "frontend"


async def test_router_never_lets_a_path_escape_its_repo(routed_ws):
    (route,) = await route_targets(["../web-client/src/only_fe.py"])
    assert (route.repo, route.missed) == ("backend", True)


# -- get_context --------------------------------------------------------------


async def test_get_context_default_repo_shape_unchanged(routed_ws):
    from repowise.server.mcp_server import get_context

    implicit = await get_context(targets=["src/probe.py"])
    explicit = await get_context(targets=["src/probe.py"], repo="backend")
    assert implicit["targets"] == explicit["targets"]
    assert "repo" not in implicit["targets"]["src/probe.py"]
    assert set(implicit) == set(explicit)


async def test_get_context_routes_a_mixed_batch(routed_ws):
    from repowise.server.mcp_server import get_context

    targets = [
        "src/probe.py",
        "frontend:src/probe.py",
        "src/only_fe.py",
        "src/shared.py",
        "src/nowhere.py",
    ]
    result = await get_context(targets=targets)
    cards = result["targets"]

    assert list(cards) == targets
    assert "repo" not in cards["src/probe.py"]
    assert cards["src/probe.py"]["docs"]["title"] == "Backend Probe"
    assert cards["frontend:src/probe.py"]["repo"] == "frontend"
    assert cards["frontend:src/probe.py"]["docs"]["title"] == "Frontend Probe"
    assert cards["src/only_fe.py"]["repo"] == "frontend"
    assert cards["src/shared.py"]["candidates"] == ["frontend", "docs"]
    assert "frontend:src/shared.py" in cards["src/shared.py"]["error"]
    assert "Target not found" in cards["src/nowhere.py"]["error"]
    assert 'search_codebase(query=..., repo="all")' in cards["src/nowhere.py"]["hint"]
    assert "_meta" in result


async def test_get_context_miss_keeps_the_default_repo_answer(routed_ws):
    from repowise.server.mcp_server import get_context

    plain = (await get_context(targets=["src/nowhere.py"], repo="backend"))["targets"]
    hinted = (await get_context(targets=["src/nowhere.py"]))["targets"]
    assert hinted["src/nowhere.py"].pop("hint")
    assert hinted == plain


# -- get_symbol ---------------------------------------------------------------


async def test_get_symbol_routes_repo_qualified_id(routed_ws):
    from repowise.server.mcp_server import get_symbol

    result = await get_symbol("frontend:src/probe.py::frontend_probe")
    assert result["repo"] == "frontend"
    assert result["name"] == "frontend_probe"
    assert "frontend_probe" in result["source"]


async def test_get_symbol_routes_a_unique_path(routed_ws):
    from repowise.server.mcp_server import get_symbol

    result = await get_symbol("src/only_fe.py:1-2")
    assert result["repo"] == "frontend"
    assert "only_fe" in json.dumps(result)


async def test_get_symbol_default_repo_unchanged(routed_ws):
    from repowise.server.mcp_server import get_symbol

    result = await get_symbol("src/probe.py::backend_probe")
    assert "repo" not in result
    assert result["name"] == "backend_probe"


async def test_get_symbol_refuses_ambiguous_and_unknown(routed_ws):
    from repowise.server.mcp_server import get_symbol

    ambiguous = await get_symbol("src/shared.py::shared")
    assert ambiguous["candidates"] == ["frontend", "docs"]
    unknown = await get_symbol("src/nowhere.py::x")
    assert "error" in unknown
    assert 'search_codebase(query=..., repo="all")' in unknown["hint"]
    assert "repo" not in unknown


# -- get_risk -----------------------------------------------------------------


async def test_get_risk_routes_to_the_owning_repo(routed_ws):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(targets=["frontend:src/probe.py"])
    assert result["repo"] == "frontend"
    assert list(result["targets"]) == ["frontend:src/probe.py"]
    default = await get_risk(targets=["src/probe.py"])
    assert "repo" not in default


async def test_get_risk_refuses_a_cross_repo_batch(routed_ws):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(targets=["src/probe.py", "src/only_fe.py"])
    assert "get_risk(targets=['src/probe.py'], repo=\"backend\")" in result["error"]
    assert "get_risk(targets=['src/only_fe.py'], repo=\"frontend\")" in result["error"]
    assert result["routes"]["src/only_fe.py"] == {"repo": "frontend"}


async def test_get_risk_refuses_ambiguous_and_unknown(routed_ws):
    from repowise.server.mcp_server import get_risk

    ambiguous = await get_risk(targets=["src/shared.py"])
    assert ambiguous["routes"]["src/shared.py"] == {"candidates": ["frontend", "docs"]}
    unknown = await get_risk(targets=["src/nowhere.py"])
    assert "repo" not in unknown
    assert 'search_codebase(query=..., repo="all")' in unknown["targets"]["src/nowhere.py"]["hint"]


async def test_get_risk_pr_mode_keeps_deleted_files_with_their_change(routed_ws):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(changed_files=["src/only_fe.py", "src/deleted.py"])
    assert result["repo"] == "frontend"
    assert "error" not in result


async def test_get_risk_pr_mode_leaves_a_missing_target_on_the_default_repo(routed_ws):
    from repowise.server.mcp_server import get_risk

    result = await get_risk(targets=["src/nowhere.py"], changed_files=["src/only_fe.py"])
    assert result["routes"]["src/nowhere.py"] == {"repo": "backend"}
    assert result["routes"]["src/only_fe.py"] == {"repo": "frontend"}


# -- get_health ---------------------------------------------------------------


async def test_get_health_routes_to_the_owning_repo(routed_ws):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["frontend:src/probe.py"])
    assert result["repo"] == "frontend"
    assert "frontend_probe_health" in json.dumps(result)
    assert "backend_probe_health" not in json.dumps(result)


async def test_get_health_default_repo_unchanged(routed_ws):
    from repowise.server.mcp_server import get_health

    result = await get_health(targets=["src/probe.py"])
    assert "repo" not in result
    assert "backend_probe_health" in json.dumps(result)


async def test_get_health_refuses_cross_repo_and_ambiguous_hints_unknown(routed_ws):
    from repowise.server.mcp_server import get_health

    mixed = await get_health(targets=["src/probe.py", "src/only_fe.py"])
    assert "get_health(targets=" in mixed["error"]
    ambiguous = await get_health(targets=["src/shared.py"])
    assert ambiguous["routes"]["src/shared.py"] == {"candidates": ["frontend", "docs"]}
    unknown = await get_health(targets=["src/nowhere.py"])
    assert "repo" not in unknown
    assert "search_codebase" in unknown["unresolved"][0]["hint"]


# -- bare symbol names, through the workspace store -----------------------------


@pytest.fixture
async def located_ws(routed_ws):
    from tests.unit.workspace.test_store import write_repo_index

    root = routed_ws.workspace_root
    await write_repo_index(
        root / "backend",
        "backend",
        {"src/probe.py": ["backend_probe", "everywhere"], "auth/login.py": ["login"]},
    )
    await write_repo_index(
        root / "web-client",
        "frontend",
        {
            "src/only_fe.py": ["only_fe", "Widget.paint", "twice", "auth"],
            "src/probe.py": ["everywhere"],
            "gen/out.py": ["generated_only"],
        },
    )
    await write_repo_index(root / "docs-site", "docs", {"src/shared.py": ["twice"]})
    (root / "web-client" / ".gitignore").write_text("gen/\n")
    return routed_ws


async def test_router_routes_bare_names_by_the_locator(located_ws):
    targets = [
        "only_fe",
        "Widget.paint",
        "paint",
        "twice",
        "everywhere",
        "backend_probe",
        "nowhere_at_all",
        "generated_only",
        "auth",
        "only fe",
    ]
    routes = _by_target(await route_targets(targets))
    for name in ("only_fe", "Widget.paint", "paint"):
        assert routes[name] == Route(name, name, "frontend", routed=True)
    assert routes["twice"].repo is None
    assert routes["twice"].candidates == ("frontend", "docs")
    # The default repo keeps a name it has, wherever else it also lives.
    assert routes["everywhere"] == Route("everywhere", "everywhere", "backend")
    assert routes["backend_probe"] == Route("backend_probe", "backend_probe", "backend")
    # Unknown, or only in a file its repo excludes: the default repo, as before.
    assert routes["nowhere_at_all"] == Route("nowhere_at_all", "nowhere_at_all", "backend")
    assert routes["generated_only"] == Route("generated_only", "generated_only", "backend")
    # A default-repo component name stays there, though another repo has the symbol.
    assert routes["auth"] == Route("auth", "auth", "backend")
    # Only identifier-shaped names are looked up.
    assert routes["only fe"] == Route("only fe", "only fe", "backend")
    # Paths and target kinds are untouched by the locator.
    assert (await route_targets(["module:src"]))[0] == Route("module:src", "module:src", "backend")


async def test_paths_only_tools_never_read_the_locator(located_ws):
    from repowise.core.workspace.store import store_path

    (route,) = await route_targets(["only_fe"], paths_only=True)
    assert (route.repo, route.missed) == ("backend", True)
    assert not store_path(located_ws.workspace_root).exists()


async def test_get_context_and_get_symbol_route_a_bare_name(located_ws):
    from repowise.server.mcp_server import get_context, get_symbol

    cards = (await get_context(targets=["only_fe", "twice", "everywhere"]))["targets"]
    assert cards["only_fe"]["repo"] == "frontend"
    assert cards["twice"]["candidates"] == ["frontend", "docs"]
    assert "frontend:twice" in cards["twice"]["error"]
    assert "repo" not in cards["everywhere"]

    assert (await get_symbol("only_fe"))["repo"] == "frontend"
    assert (await get_symbol("twice"))["candidates"] == ["frontend", "docs"]


async def test_get_symbol_finds_an_omission_ref_in_another_repo(located_ws):
    from repowise.core.distill.store import OmissionStore, default_store_path
    from repowise.server.mcp_server import get_symbol

    store = OmissionStore(default_store_path(located_ws.workspace_root / "web-client"))
    ref = store.put("frontend payload", source="mcp:get_context", original_tokens=9, kept_tokens=1)
    store.close()

    result = await get_symbol(f"repowise#{ref}")
    assert result["repo"] == "frontend"
    assert result["content"] == "frontend payload"
    pinned = await get_symbol(f"repowise#{ref}", repo="backend")
    assert "error" in pinned


async def test_a_routed_batch_survives_a_failing_repo(routed_ws, monkeypatch):
    from repowise.server.mcp_server import get_context

    real_get = routed_ws.get

    async def flaky(alias):
        if alias == "frontend":
            raise RuntimeError("index unreadable")
        return await real_get(alias)

    monkeypatch.setattr(routed_ws, "get", flaky)
    result = await get_context(targets=["src/probe.py", "src/only_fe.py"])
    assert result["targets"]["src/probe.py"]["docs"]["title"] == "Backend Probe"
    assert "did not answer" in result["targets"]["src/only_fe.py"]["error"]
    assert result["repos_failed"] == [
        {"repo": "frontend", "reason": "RuntimeError: index unreadable"}
    ]


async def test_a_routed_batch_survives_a_repo_timing_out(routed_ws, monkeypatch):
    import asyncio

    from repowise.server.mcp_server import get_context

    real_get = routed_ws.get

    async def slow(alias):
        if alias == "frontend":
            await asyncio.Event().wait()
        return await real_get(alias)

    monkeypatch.setenv("REPOWISE_WORKSPACE_REPO_TIMEOUT_S", "3")
    monkeypatch.setattr(routed_ws, "get", slow)
    result = await get_context(targets=["src/probe.py", "src/only_fe.py"])
    assert result["targets"]["src/probe.py"]["docs"]["title"] == "Backend Probe"
    assert result["targets"]["src/only_fe.py"]["repo"] == "frontend"
    assert "did not answer" in result["targets"]["src/only_fe.py"]["error"]
    assert result["repos_failed"] == [{"repo": "frontend", "reason": "timed out after 3s"}]


async def test_the_callers_worktree_stands_in_for_its_members_checkout(tmp_path, monkeypatch):
    from repowise.core.workspace.registry import RepoRegistry
    from repowise.server.mcp_server import _caller_repo, _workspace_routing
    from tests.unit.workspace.test_registry import _make_workspace

    (tmp_path / "frontend" / "src").mkdir(parents=True)
    registry = RepoRegistry(tmp_path, _make_workspace(tmp_path, ["backend", "frontend"], "backend"))
    monkeypatch.setattr(_state, "_registry", registry)
    worktree = tmp_path / "frontend-wt"
    (worktree / "src").mkdir(parents=True)
    (tmp_path / "frontend" / "src" / "main.py").write_text("")
    (worktree / "src" / "main.py").write_text("")
    tokens = _caller_repo.bind(_caller_repo.Binding("frontend", worktree))
    try:
        assert _workspace_routing._repo_roots()["backend"] == tmp_path / "backend"
        in_wt, in_main = await route_targets(
            [str(worktree / "src" / "main.py"), str(tmp_path / "frontend" / "src" / "main.py")]
        )
    finally:
        _caller_repo.unbind(tokens)
    assert (in_wt.repo, in_wt.missed) == ("frontend", False)
    # Accepted cost: a path into the member's main checkout no longer routes.
    assert in_main.missed


async def test_a_worktree_bound_to_an_unreadable_member_is_refused(tmp_path, monkeypatch):
    from repowise.core.workspace.registry import RepoRegistry
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server import _caller_repo
    from tests.unit.workspace.test_registry import _make_workspace

    registry = RepoRegistry(tmp_path, _make_workspace(tmp_path, ["backend", "frontend"], "backend"))
    monkeypatch.setattr(_state, "_registry", registry)
    worktree = tmp_path / "frontend-wt"
    (worktree / "src").mkdir(parents=True)
    (worktree / "src" / "wt_only.py").write_text("")
    tokens = _caller_repo.bind(_caller_repo.Binding("frontend", worktree))
    reset = auth.current_principal.set(Principal("token:ci", "token", frozenset({"backend"}), None))
    try:
        (route,) = await route_targets([str(worktree / "src" / "wt_only.py")])
    finally:
        auth.current_principal.reset(reset)
        _caller_repo.unbind(tokens)
    assert route.denial is not None
    assert route.repo is None and not route.routed


# -- principal repo-scope enforcement on routed targets (#6651) -------------


async def test_scoped_token_cannot_read_other_repos_through_routed_targets(located_ws):
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server import get_context, get_health, get_risk, get_symbol

    p = Principal("token:ci", "token", frozenset({"backend"}), None)
    abs_fe = str(located_ws.workspace_root / "web-client" / "src" / "only_fe.py")
    reset = auth.current_principal.set(p)
    try:
        # get_context: prefix, absolute path, unique relative path, bare symbol, unknown prefix hint
        ctx_res = await get_context(
            targets=[
                "src/probe.py",
                "frontend:src/probe.py",
                abs_fe,
                "src/only_fe.py",
                "only_fe",
                "unknown:foo.py",
            ]
        )
        cards = ctx_res["targets"]
        assert cards["src/probe.py"]["docs"]["title"] == "Backend Probe"
        assert "error" in cards["frontend:src/probe.py"]
        assert "outside" in cards["frontend:src/probe.py"]["error"]
        assert "frontend" not in str(cards[abs_fe].get("docs") or "")
        assert "outside" in cards[abs_fe]["error"]
        # Unprefixed targets exclusive to other repos do not route there or leak existence.
        assert cards["src/only_fe.py"].get("repo") != "frontend"
        assert "Target not found" in cards["src/only_fe.py"]["error"]
        assert cards["only_fe"].get("repo") != "frontend"
        assert "frontend" not in (cards["unknown:foo.py"].get("hint") or "")
        assert "docs" not in (cards["unknown:foo.py"].get("hint") or "")

        # get_symbol: prefix, absolute path, bare symbol name
        sym_prefix = await get_symbol("frontend:src/probe.py::frontend_probe")
        assert "outside" in sym_prefix["error"]
        sym_abs = await get_symbol(f"{abs_fe}::only_fe")
        assert "outside" in sym_abs["error"]
        sym_bare = await get_symbol("only_fe")
        assert sym_bare.get("repo") != "frontend"

        # get_risk: prefix, absolute path, unique relative path, changed_files
        risk_prefix = await get_risk(targets=["frontend:src/probe.py"])
        assert "outside" in risk_prefix["error"]
        risk_abs = await get_risk(targets=[abs_fe])
        assert "outside" in risk_abs["error"]
        risk_rel = await get_risk(targets=["src/only_fe.py"])
        assert risk_rel.get("repo") != "frontend"
        risk_changed = await get_risk(changed_files=["frontend:src/deleted.py"])
        assert "outside" in risk_changed["error"]

        # get_health: prefix, absolute path, unique relative path
        health_prefix = await get_health(targets=["frontend:src/probe.py"])
        assert "outside" in health_prefix["error"]
        health_abs = await get_health(targets=[abs_fe])
        assert "outside" in health_abs["error"]
        health_rel = await get_health(targets=["src/only_fe.py"])
        assert health_rel.get("repo") != "frontend"
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_filters_out_of_scope_ambiguity_candidates(located_ws):
    """When principal can access backend + docs (not frontend), shared paths and symbols
    must not leak 'frontend' in ambiguity candidates."""
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server import get_context

    # Add a 4th repo ('mobile') also having src/shared.py and bare symbol `twice`,
    # while principal can read backend, docs, and mobile (NOT frontend).
    root = located_ws.workspace_root
    mobile_root = root / "mobile-app"
    (mobile_root / "src").mkdir(parents=True)
    (mobile_root / "src" / "shared.py").write_text("def twice():\n    return 3\n")
    located_ws._contexts["mobile"] = await _make_repo_context("mobile", str(mobile_root), pages=[])
    located_ws.ws_config.repos.append(SimpleNamespace(alias="mobile", path="mobile-app"))

    from tests.unit.workspace.test_store import write_repo_index

    await write_repo_index(root / "mobile-app", "mobile", {"src/shared.py": ["twice"]})

    p = Principal("token:partial", "token", frozenset({"backend", "docs", "mobile"}), None)
    reset = auth.current_principal.set(p)
    try:
        cards = (await get_context(targets=["src/shared.py", "twice"]))["targets"]
        assert cards["src/shared.py"]["candidates"] == ["docs", "mobile"]
        assert "frontend" not in cards["src/shared.py"]["error"]
        assert cards["twice"]["candidates"] == ["docs", "mobile"]
        assert "frontend" not in cards["twice"]["error"]
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_cannot_read_other_repo_omission_ref(located_ws):
    from repowise.core.distill.store import OmissionStore, default_store_path
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server import get_symbol

    store = OmissionStore(default_store_path(located_ws.workspace_root / "web-client"))
    ref = store.put(
        "secret frontend payload", source="mcp:get_context", original_tokens=9, kept_tokens=1
    )
    store.close()

    p = Principal("token:ci", "token", frozenset({"backend"}), None)
    reset = auth.current_principal.set(p)
    try:
        res = await get_symbol(f"repowise#{ref}")
        assert res.get("repo") != "frontend"
        assert res.get("content") != "secret frontend payload"
        assert "error" in res
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_allows_bare_symbol_in_sole_non_default_allowed_repo(located_ws):
    """A principal scoped to a single non-default repo still resolves bare symbols in it."""
    from repowise.server import auth
    from repowise.server.auth import Principal

    p = Principal("token:fe-only", "token", frozenset({"frontend"}), None)
    reset = auth.current_principal.set(p)
    try:
        (route,) = await route_targets(["only_fe"])
        assert route.repo == "frontend"
        assert route.routed

        (denied_route,) = await route_targets(["backend_probe"])
        assert denied_route.repo is None
        assert "outside" in (denied_route.refusal or "")
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_cannot_read_default_repo_omission_ref(located_ws):
    """When the default repo is outside scope, get_symbol must not read its omission store."""
    from repowise.core.distill.store import OmissionStore, default_store_path
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server import get_symbol

    backend_store = OmissionStore(default_store_path(located_ws.workspace_root / "backend"))
    ref = backend_store.put(
        "secret backend payload", source="mcp:get_context", original_tokens=9, kept_tokens=1
    )
    backend_store.close()

    p = Principal("token:fe-only", "token", frozenset({"frontend"}), None)
    reset = auth.current_principal.set(p)
    try:
        res = await get_symbol(f"repowise#{ref}")
        assert res.get("content") != "secret backend payload"
        assert "error" in res
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_settles_deleted_changed_file_to_visible_repo(located_ws):
    """Deleted changed files settle to the batch's single visible repo instead of being denied."""
    from repowise.server import auth
    from repowise.server.auth import Principal
    from repowise.server.mcp_server._workspace_routing import settle_missing

    p = Principal("token:fe-only", "token", frozenset({"frontend"}), None)
    reset = auth.current_principal.set(p)
    try:
        routes = await route_targets(["frontend:src/only_fe.py", "src/deleted.py"])
        settled = settle_missing(routes, {"src/only_fe.py", "src/deleted.py"})
        assert [r.repo for r in settled] == ["frontend", "frontend"]
        assert settled[1].routed is True
        assert settled[1].denial is None

        ambiguous = await route_targets(["src/deleted.py"])
        unsettled = settle_missing(ambiguous, {"src/deleted.py"})
        assert unsettled[0].repo is None
        assert "outside" in (unsettled[0].refusal or "")
    finally:
        auth.current_principal.reset(reset)


async def test_scoped_token_cannot_tell_a_denied_repo_from_a_missing_one(located_ws, tmp_path):
    """An out-of-scope alias or checkout is refused exactly like one that does not exist."""
    from repowise.server import auth
    from repowise.server.auth import Principal

    root = located_ws.workspace_root
    in_denied = str(root / "web-client" / "src" / "only_fe.py")
    nowhere = str(tmp_path / "elsewhere" / "x.py")
    p = Principal("token:ci", "token", frozenset({"backend"}), None)
    reset = auth.current_principal.set(p)
    try:
        denied, unknown, denied_abs, unrooted = await route_targets(
            ["frontend:src/probe.py", "nope:src/probe.py", in_denied, nowhere]
        )
        assert (
            denied.card()
            == unknown.card()
            == {"error": "Repository is outside this credential's scope."}
        )
        assert denied_abs.card() == unrooted.card() == denied.card()
        assert unknown.repo is None and unrooted.repo is None
    finally:
        auth.current_principal.reset(reset)

    # Unscoped, an unknown prefix and an unrooted path stay ordinary misses.
    unknown, unrooted = await route_targets(["nope:src/probe.py", nowhere])
    assert unknown.missed and unknown.denial is None
    assert unrooted.missed and unrooted.denial is None
