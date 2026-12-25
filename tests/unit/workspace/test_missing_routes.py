"""An unmatched call is said to have no route only when every fact says so.

Each condition of the rule has a case where it alone fails. The source reads run
on real git checkouts and indexes, and the last tests hold a scoped update to
what a full run says.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import update

from repowise.core.persistence.models import GraphNode
from repowise.core.workspace.config import ContractConfig, RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import Contract, ContractLink, ContractStore
from repowise.core.workspace.diagnostics import (
    ExtractionDiagnostics,
    MissingRoute,
    RouteCallerUsage,
    build_diagnostics,
)
from repowise.core.workspace.extractors.http.dialect import open_route_head
from repowise.core.workspace.extractors.http.paths import normalize_http_path
from repowise.core.workspace.missing_route_evidence import (
    _is_declared_for_framework,
    _mentions,
    mark_missing_routes,
)
from repowise.core.workspace.missing_routes import find_suspects
from repowise.core.workspace.origins import ContractOrigin
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.system_graph import load_system_graph
from repowise.core.workspace.update.phases import run_cross_repo_hooks

from ._repo_index import make_repo_index

CLIENT = "src/client.ts"
CALLER = f"{CLIENT}::loadBadges"
SERVED = ("/api/teams", "/api/teams/{param}", "/api/teams/{param}/roles", "/api/teams/{param}/tags")
MISSING = "http::GET::/api/teams/{param}/badges"


def _route(path: str, repo: str = "api", method: str = "GET", framework: str = "x") -> Contract:
    return Contract(
        repo=repo,
        contract_id=f"http::{method}::{normalize_http_path(path)}",
        contract_type="http",
        role="provider",
        file_path="app/routes.py",
        symbol_name=f"{framework}:{method} {path}",
        confidence=0.9,
        meta={"framework": framework, "method": method},
    )


def _call(path: str, meta: dict | None = None, **fields) -> Contract:
    return Contract(
        repo="web",
        contract_id=f"http::GET::{path}",
        contract_type="http",
        role="consumer",
        file_path=CLIENT,
        symbol_name="fetch",
        confidence=0.9,
        meta={"client": "fetch", "base_token": "API_BASE", **(meta or {})},
        **fields,
    )


def _link(call: Contract) -> ContractLink:
    return ContractLink(
        contract_id=call.contract_id,
        contract_type="http",
        match_type="exact",
        confidence=0.9,
        provider_repo="api",
        provider_file="app/routes.py",
        provider_symbol="handler",
        provider_service=None,
        consumer_repo=call.repo,
        consumer_file=call.file_path,
        consumer_symbol="fetch",
        consumer_service=None,
    )


def _store(call: Contract | None = None, routes=(), stats=None) -> ContractStore:
    served = [_call(p) for p in SERVED]
    missing = call or _call("/api/teams/{param}/badges", symbol_id=CALLER, line=2)
    return ContractStore(
        contracts=[*map(_route, SERVED), *routes, *served, missing],
        contract_links=[_link(c) for c in served],
        extraction_stats=stats or {},
        repo_provenance={"api": {"head": "a" * 40}},
    )


def _suspects(store: ContractStore) -> list:
    found = build_diagnostics(store.contracts, store.contract_links, store.extraction_stats)
    return find_suspects(store.contracts, store.contract_links, found)


# ---------------------------------------------------------------------------
# The stored facts
# ---------------------------------------------------------------------------


def test_a_call_that_holds_every_fact_is_a_suspect():
    (s,) = _suspects(_store())
    assert (s.row.contract_id, s.repo, s.word) == (MISSING, "api", "badges")


def test_no_function_speaks_for_a_call_two_functions_make():
    """One of the two may be used, so neither may name the call a leftover."""
    path = "/api/teams/{param}/badges"
    (s,) = _suspects(_store(routes=[_call(path, symbol_id=CALLER, line=3)]))
    assert s.call.symbol_id == CALLER
    (s,) = _suspects(_store(routes=[_call(path, symbol_id=f"{CLIENT}::all", line=9)]))
    assert s.call.symbol_id is None


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(
            _call("/api/teams/{param}/badges", origin=ContractOrigin.NAME_HEURISTIC),
            id="a guessed client",
        ),
        pytest.param(_call("/api/teams/{param}/${kind}"), id="a segment not read"),
        pytest.param(_call("/api/teams/{param}/x/logo.png"), id="a file"),
        pytest.param(
            _call("/api/teams/{param}/badges", {"base_token": "OTHER"}), id="another base"
        ),
        pytest.param(_call("/api/billing/badges"), id="an area the repo does not serve"),
        pytest.param(_call("/api/teams/{param}/badges", {"external": True}), id="an outside host"),
    ],
)
def test_a_call_missing_one_fact_is_not_a_suspect(call: Contract):
    assert _suspects(_store(call)) == []


@pytest.mark.parametrize(
    "route",
    [
        pytest.param(_route("/api/teams/{param}/badges", method="POST"), id="another method"),
        pytest.param(_route("/teams/{param}/badges"), id="a mount prefix left out"),
        pytest.param(_route("/api/teams/{param}/{param}"), id="an open segment"),
        pytest.param(_route("/api/teams/{rest:path}"), id="a catch-all"),
        pytest.param(_route("/api/teams/*rest"), id="a named splat"),
        pytest.param(_route("/api/teams/**"), id="a Spring catch-all"),
        pytest.param(_route("/teams/{**rest}"), id="a catch-all under a mount left out"),
        pytest.param(_route("/api/teams/", framework="go"), id="a Go subtree"),
        pytest.param(_route("/*", method="*"), id="a root catch-all"),
        pytest.param(_route("/*"), id="a root GET that may be a proxy"),
        pytest.param(_route("/", framework="go"), id="a root Go subtree"),
        pytest.param(_route("/api/teams/{param}/badges", "other", "PUT"), id="in another repo"),
    ],
)
def test_a_route_the_call_might_reach_clears_it(route: Contract):
    assert _suspects(_store(routes=[route])) == []


@pytest.mark.parametrize(
    ("base", "route"),
    [
        pytest.param("", "/backoffice/groups/{param}", id="a prefix the client's base supplies"),
        pytest.param("/svc", "/groups/{param}", id="a prefix the route leaves out"),
        pytest.param("/svc", "/{param}", id="a prefix extraction could not read"),
        pytest.param("", "/backoffice/groups/{r:path}", id="a catch-all under a prefix"),
        pytest.param("/svc", "/groups/{r:path}", id="a catch-all whose prefix is left out"),
    ],
)
def test_a_word_in_a_mounted_routes_parameter_slot_clears_it(base: str, route: str):
    """FastAPI's ``include_router`` and Express's ``app.use`` add the prefix elsewhere."""
    call = _call(f"{base}/groups/archived")
    served = [_route(f"{base}/groups{p}") for p in ("", "/{param}/roles")]
    # A longer route that shares no word with the call says nothing of it.
    served.append(_route("/files/{param}/{param}/{param}"))
    assert _suspects(_store(call, served))
    assert _suspects(_store(call, [*served, _route(route)])) == []


def test_a_next_catch_all_is_read_from_the_file_path():
    route = _route("/api/teams/{path}", framework="nextjs")
    route.file_path = "app/api/teams/[...path]/route.ts"
    assert _suspects(_store(routes=[route])) == []


def test_a_catch_all_elsewhere_clears_nothing():
    assert _suspects(_store(routes=[_route("/api/files/{rest:path}")]))


def test_a_catch_all_under_a_base_path_keeps_the_base():
    """A base set in another file is in the id, never in the route as written."""
    route = _route("/teams/{rest:path}")
    route.contract_id = "http::GET::/v9/teams/{param}"
    assert open_route_head(route) == ["v9", "teams"]


def test_one_route_in_the_area_is_too_few():
    store = _store()
    routes = [c for c in store.contracts if c.role == "provider"]
    for route in routes[1:]:
        route.repo = "other"
    assert _suspects(store) == []


def test_routes_left_out_in_the_repo_clear_it():
    assert _suspects(_store(stats={"api": {"http_provider_unresolved": 1}})) == []


def test_neighbours_split_between_repos_place_nothing():
    store = _store()
    for link in store.contract_links[:2]:
        link.provider_repo = "other"
    assert _suspects(store) == []


# ---------------------------------------------------------------------------
# The source
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, check=True)


def _checkout(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "initial")
    return root


CLIENT_TEXT = """
export function loadBadges(id) {
  return fetch(`${API_BASE}/api/teams/${id}/badges`);
}
"""


async def _name_nodes(repo: Path, symbols: dict[str, dict]) -> None:
    """Give stored graph nodes the fields a symbol has."""
    engine, sessions = await open_repo_db(repo)
    async with sessions() as session:
        for node_id, fields in symbols.items():
            await session.execute(
                update(GraphNode)
                .where(GraphNode.node_id == node_id)
                .values(node_type="symbol", **fields)
            )
        await session.commit()
    await engine.dispose()


async def _marked(
    root: Path,
    api: dict[str, str] | None = None,
    web: dict[str, str] | None = None,
    edges: list[tuple[str, str, str]] | None = None,
    importer: str = "src/page.ts",
    kind: str = "function",
    index_api: bool = True,
    api_symbols: list[tuple[str, bool]] | None = None,
) -> MissingRoute | None:
    """What is said of the one missing call, over an ``api`` and a ``web`` checkout."""
    repos = {
        "api": _checkout(root / "api", {"app/routes.py": "ROUTES = []\n", **(api or {})}),
        "web": _checkout(root / "web", {CLIENT: CLIENT_TEXT, **(web or {})}),
    }
    caller = CALLER if kind == "function" else f"{CLIENT}::Api::loadBadges"
    if index_api:
        await make_repo_index(repos["api"], {}, alias="api", graph_nodes=api_symbols or [])
        await _name_nodes(repos["api"], {n: {"name": "loadBadges"} for n, _ in api_symbols or []})
    await make_repo_index(
        repos["web"],
        {},
        alias="web",
        graph_nodes=[(CLIENT, False), (CLIENT + "::Api", False), (caller, False)],
        graph_edges=[(importer, CLIENT, "imports"), *(edges or [])],
    )
    await _name_nodes(
        repos["web"],
        {
            f"{CLIENT}::Api": {"kind": "class", "name": "Api", "start_line": 1, "end_line": 5},
            caller: {
                "kind": kind,
                "name": "loadBadges",
                "file_path": CLIENT,
                "start_line": 2,
                "end_line": 4,
            },
        },
    )

    store = _store(_call("/api/teams/{param}/badges", symbol_id=caller, line=2))
    found = build_diagnostics(store.contracts, store.contract_links, store.extraction_stats)
    await mark_missing_routes(found, store, repos)
    (row,) = ExtractionDiagnostics.from_dict(found.to_dict()).unmatched_consumers
    return row.missing_route


async def test_a_word_written_nowhere_is_a_missing_route(tmp_path: Path):
    assert await _marked(tmp_path) == MissingRoute(
        repo="api",
        commit="a" * 40,
        line=2,
        function="loadBadges",
        usage=RouteCallerUsage.UNUSED,
        used_in=[],
    )


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"app/more.py": 'add("/{id}/badges", handler)\n'}, id="in a path"),
        pytest.param({"app/more.py": 'NAME = "Badges"\n'}, id="alone, in capitals"),
        pytest.param({"app/more.rb": "get :badges, on: :member\n"}, id="as a Rails action"),
        pytest.param({"app/more.py": 'ROUTE = r"^(badges|medals)$"\n'}, id="in a list"),
        pytest.param(
            {"app/old.py": 'a = 1\rb = "/teams"\rROUTE = "/badges"\r'}, id="after old line ends"
        ),
        pytest.param({"app/badges.py": "x = 1\n"}, id="as a file name"),
        pytest.param({"app/badges/view.py": "x = 1\n"}, id="as a folder"),
    ],
)
async def test_a_word_the_code_writes_says_nothing(tmp_path: Path, files: dict[str, str]):
    assert await _marked(tmp_path, api=files) is None


@pytest.mark.parametrize(
    "files",
    [
        pytest.param({"README.md": "Call `/badges`.\n"}, id="prose"),
        pytest.param({"locales/en.json": '{"title": "badges"}\n'}, id="a translation"),
        pytest.param({"tests/test_x.py": 'client.get("/badges")\n'}, id="a test"),
        pytest.param({"examples/x.py": 'client.get("/badges")\n'}, id="an example"),
        pytest.param({"node_modules/x/i.js": 'get("/badges")\n'}, id="a vendored file"),
        pytest.param({"app/more.py": "badges = []\nold_badges = 1\n"}, id="a variable"),
    ],
)
async def test_a_word_that_serves_nothing_changes_nothing(tmp_path: Path, files: dict[str, str]):
    assert await _marked(tmp_path, api=files) is not None


@pytest.mark.parametrize(
    ("framework", "text"),
    [
        ("flask", '@app.route("/api/teams/<path:rest>")\n'),
        ("laravel", "Route::any('/api/teams/{any}', C::class)->where('any', '.*');\n"),
        ("django", 're_path(r"^api/teams/(?P<rest>[\\w/.-]+)$", view)\n'),
        ("rocket", '#[get("/api/teams/<rest..>")]\n'),
    ],
)
async def test_a_catch_all_only_the_source_shows_clears_the_call(
    tmp_path: Path, framework: str, text: str
):
    api = _checkout(tmp_path / "api", {"app/routes.py": text})
    await make_repo_index(api, {}, alias="api")
    store = _store(routes=[_route("/api/teams/{rest}", framework=framework)])
    found = build_diagnostics(store.contracts, store.contract_links, store.extraction_stats)
    await mark_missing_routes(found, store, {"api": api})
    assert found.unmatched_consumers[0].missing_route is None


async def test_a_repo_with_no_index_confirms_nothing(tmp_path: Path):
    assert await _marked(tmp_path, index_api=False) is None


async def test_a_file_not_added_yet_is_read(tmp_path: Path):
    api = _checkout(tmp_path / "api", {"app/routes.py": "ROUTES = []\n"})
    (api / "app" / "new.py").write_text('add("/badges", handler)\n', encoding="utf-8")
    await make_repo_index(api, {}, alias="api")
    store = _store()
    found = build_diagnostics(store.contracts, store.contract_links, store.extraction_stats)
    await mark_missing_routes(found, store, {"api": api})
    assert found.unmatched_consumers[0].missing_route is None


# ---------------------------------------------------------------------------
# Who uses the calling function
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("web", "edges", "usage", "used_in"),
    [
        pytest.param(
            {"src/page.ts": "loadBadges(1);\n"},
            [("src/page.ts::Page", CALLER, "calls")],
            RouteCallerUsage.USED,
            ["src/page.ts"],
            id="called",
        ),
        pytest.param(
            {"tests/client.test.ts": "loadBadges(1);\n"},
            [("tests/client.test.ts::t", CALLER, "calls")],
            RouteCallerUsage.TESTS_ONLY,
            [],
            id="called by a test",
        ),
        pytest.param(
            {"src/page.ts": "api['loadBadges'](1);\n"},
            [],
            RouteCallerUsage.UNKNOWN,
            [],
            id="named elsewhere, no edge",
        ),
    ],
)
async def test_usage_of_the_calling_function(tmp_path: Path, web, edges, usage, used_in):
    missing = await _marked(tmp_path, web=web, edges=edges)
    assert missing is not None
    assert (missing.usage, missing.used_in) == (usage, used_in)


def test_a_name_in_a_file_not_added_yet_counts(tmp_path: Path):
    root = _checkout(tmp_path, {CLIENT: CLIENT_TEXT})
    (root / "src/new.ts").write_text("loadBadges(1);\n", encoding="utf-8")
    assert ("src/new.ts", 1) in _mentions(root, {"loadBadges"})["loadBadges"]


METHOD_TEXT = """class Api {
  loadBadges(id) {
    return fetch(`${API_BASE}/api/teams/${id}/badges`);
  }
}
"""


async def test_a_method_of_a_plain_class_can_be_unused(tmp_path: Path):
    missing = await _marked(tmp_path, web={CLIENT: METHOD_TEXT}, kind="method")
    assert missing is not None
    assert missing.usage == RouteCallerUsage.UNUSED


async def test_another_repo_with_its_own_function_of_the_name_is_no_use(tmp_path: Path):
    """Two clients that name a call alike say nothing of each other."""
    missing = await _marked(
        tmp_path,
        api={"app/page.ts": "export const loadBadges = 1;\n"},
        api_symbols=[("app/page.ts::loadBadges", False)],
    )
    assert missing is not None
    assert missing.usage == RouteCallerUsage.UNUSED


@pytest.mark.parametrize(
    "case",
    [
        pytest.param({"web": {CLIENT: "@Get()" + CLIENT_TEXT}}, id="decorated"),
        pytest.param(
            {"web": {CLIENT: "@Get() // why" + CLIENT_TEXT}}, id="decorated, with a comment"
        ),
        pytest.param({"importer": "tests/client.test.ts"}, id="imported by a test only"),
        pytest.param(
            {
                "web": {CLIENT: METHOD_TEXT.replace("Api {", "Api extends Component {")},
                "kind": "method",
            },
            id="a method a base class may call",
        ),
        pytest.param({"api": {"app/page.ts": "sdk.loadBadges(1);\n"}}, id="named in another repo"),
    ],
)
async def test_a_function_something_else_may_run_is_not_called_unused(tmp_path: Path, case):
    missing = await _marked(tmp_path, **case)
    assert missing is not None
    assert missing.usage == RouteCallerUsage.UNKNOWN


@pytest.mark.parametrize(
    ("text", "line", "owner"),
    [
        ("@Get()\n// why\nload() {}\n", 3, None),
        ("@app.task\n#retries\ndef load(): ...\n", 3, None),
        ("@Component({})\nexport class A {\n  ngOnInit() {}\n}\n", 3, 2),
        ("class A : android.app.Service() {\n  fun onBind() {}\n}\n", 2, 1),
        ("class A : Base<T>() {\n  fun run() {}\n}\n", 2, 1),
        ("class A :\n  Activity() {\n  fun run() {}\n}\n", 3, 1),
        ("class A(Base):\n    def run(self): ...\n", 2, 1),
    ],
)
def test_what_a_framework_may_run(tmp_path: Path, text: str, line: int, owner: int | None):
    (tmp_path / "a.x").write_text(text, encoding="utf-8")
    function = SimpleNamespace(file_path="a.x", start_line=line)
    assert _is_declared_for_framework(tmp_path, function, owner)


@pytest.mark.parametrize("header", ["class A:", "class A():", "export class A {", "class A\n{"])
def test_a_class_that_builds_on_nothing(tmp_path: Path, header: str):
    name = "a.py" if header.endswith(":") else "a.ts"
    (tmp_path / name).write_text(f"{header}\n\n  load() {{}}\n", encoding="utf-8")
    function = SimpleNamespace(file_path=name, start_line=header.count("\n") + 3)
    assert not _is_declared_for_framework(tmp_path, function, 1)


# ---------------------------------------------------------------------------
# A scoped update says what a full run says
# ---------------------------------------------------------------------------

API_TEXT = """from fastapi import APIRouter

router = APIRouter(prefix="/api/teams")


@router.get("/")
def teams(): ...


@router.get("/{id}")
def team(id): ...


@router.get("/{id}/roles")
def roles(id): ...


@router.get("/{id}/tags")
def tags(id): ...
"""
WEB_TEXT = """const API_BASE = process.env.API_BASE;
export const teams = () => fetch(`${API_BASE}/api/teams`);
export const team = (id) => fetch(`${API_BASE}/api/teams/${id}`);
export const roles = (id) => fetch(`${API_BASE}/api/teams/${id}/roles`);
export const tags = (id) => fetch(`${API_BASE}/api/teams/${id}/tags`);
export const badges = (id) => fetch(`${API_BASE}/api/teams/${id}/badges`);
"""


@pytest.fixture
async def workspace(tmp_path: Path) -> WorkspaceConfig:
    await make_repo_index(_checkout(tmp_path / "api", {"app/teams.py": API_TEXT}), {}, alias="api")
    await make_repo_index(_checkout(tmp_path / "web", {CLIENT: WEB_TEXT}), {}, alias="web")
    return WorkspaceConfig(
        repos=[RepoEntry(path="api", alias="api"), RepoEntry(path="web", alias="web")],
        contracts=ContractConfig(),
    )


def _said(root: Path) -> list[dict]:
    graph = load_system_graph(root)
    assert graph is not None
    return graph.diagnostics.to_dict()["unmatched_consumers"]


async def test_a_word_added_in_one_repo_clears_a_claim_about_an_unchanged_one(
    workspace: WorkspaceConfig, tmp_path: Path
):
    await run_cross_repo_hooks(workspace, tmp_path, ["api", "web"])
    (row,) = _said(tmp_path)
    assert (row["contract_id"], row["missing_route"]["repo"]) == (MISSING, "api")

    api = tmp_path / "api"
    # A form extraction does not read, so the call stays unmatched.
    (api / "app" / "extra.py").write_text('mount("/{id}/badges", handler)\n', encoding="utf-8")
    _git(api, "add", "-A")
    _git(api, "commit", "-q", "-m", "more")
    await run_cross_repo_hooks(workspace, tmp_path, ["api"])
    (scoped,) = _said(tmp_path)
    assert "missing_route" not in scoped

    await run_cross_repo_hooks(workspace, tmp_path, ["api", "web"])
    assert _said(tmp_path) == [scoped]


async def test_a_route_added_then_removed_in_one_repo_moves_the_claim_about_another(
    workspace: WorkspaceConfig, tmp_path: Path
):
    api = tmp_path / "api"
    more = '\n\n@router.get("/{id}/badges")\ndef badges(id): ...\n'
    await run_cross_repo_hooks(workspace, tmp_path, ["api", "web"])
    assert _said(tmp_path)[0]["missing_route"]["repo"] == "api"

    (api / "app" / "teams.py").write_text(API_TEXT + more, encoding="utf-8")
    _git(api, "commit", "-q", "-a", "-m", "add")
    await run_cross_repo_hooks(workspace, tmp_path, ["api"])
    assert _said(tmp_path) == []

    (api / "app" / "teams.py").write_text(API_TEXT, encoding="utf-8")
    _git(api, "commit", "-q", "-a", "-m", "remove")
    await run_cross_repo_hooks(workspace, tmp_path, ["api"])
    scoped = _said(tmp_path)
    assert scoped[0]["missing_route"]["repo"] == "api"

    await run_cross_repo_hooks(workspace, tmp_path, ["api", "web"])
    assert _said(tmp_path) == scoped
