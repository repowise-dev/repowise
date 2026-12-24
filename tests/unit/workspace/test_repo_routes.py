"""The route table: every index stores its HTTP routes and the function serving each."""

from __future__ import annotations

from pathlib import Path

from repowise.core.build_units.model import BuildUnitIndex
from repowise.core.ingestion.graph_fingerprint import graph_fingerprint
from repowise.core.ingestion.models import Symbol
from repowise.core.persistence.crud import (
    list_http_routes,
    stamp_routes_fingerprint,
    stored_routes_fingerprint,
)
from repowise.core.persistence.crud.build_units import replace_build_units
from repowise.core.pipeline.persist.graph import stamp_edges_parser_fingerprint
from repowise.core.workspace.contracts import Contract, bind_symbol_ids
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex, open_repo_index
from repowise.core.workspace.repo_routes import (
    Route,
    read_routes,
    refresh_route_table,
    routes_fingerprint,
    routes_from_contracts,
    routes_relevant,
)

from ._repo_index import make_repo_index, store_units


def _sym(path: str, name: str, start: int, end: int) -> IndexedSymbol:
    return IndexedSymbol(
        symbol_id=f"{path}::{name}",
        name=name,
        qualified_name=name,
        kind="function",
        signature="",
        file_path=path,
        start_line=start,
        end_line=end,
        visibility="public",
    )


def _provider(
    path: str,
    line: int,
    *,
    framework: str,
    route: str = "/x",
    method: str = "GET",
    symbol_id: str | None = None,
    handler: str | None = None,
) -> Contract:
    meta = {"method": method, "path": route, "framework": framework}
    if handler:
        meta["handler"] = handler
    return Contract(
        repo="r",
        contract_id=f"http::{method}::{route}",
        contract_type="http",
        role="provider",
        file_path=path,
        symbol_name=f"{framework}:{method} {route}",
        confidence=0.85,
        line=line,
        symbol_id=symbol_id,
        meta=meta,
    )


def _index(*symbols: IndexedSymbol, root: Path | None = None) -> RepoIndex:
    index = RepoIndex.from_symbols("r", symbols, repo_id="r")
    if root is not None:
        index.repo_path = root
    return index


def _rows(contracts: list[Contract], index: RepoIndex) -> list[Route]:
    """The rows of *contracts* once bound, reading the files below the index's checkout."""
    bind_symbol_ids(contracts, index, root=index.repo_path)
    return routes_from_contracts(contracts)


def _written(root: Path, files: dict[str, str]) -> list[Contract]:
    """The routes *files*, written below *root*, register."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return [c for c in HttpExtractor().extract(root, "api") if c.role == "provider"]


def test_an_inline_go_closure_is_not_bound_to_the_function_registering_it() -> None:
    # The contract's line lookup lands on `main`, whose body holds the call.
    index = _index(_sym("main.go", "main", 10, 30))
    (route,) = _rows([_provider("main.go", 14, framework="go")], index)
    assert route.handler_symbol_id is None
    assert (route.file_path, route.line) == ("main.go", 14)


def test_a_named_go_handler_resolves_in_its_own_package_when_the_name_repeats() -> None:
    # `roomGET` is defined in two example apps; the registration's package decides.
    index = _index(
        _sym("chat/main.go", "main", 1, 30),
        _sym("chat/routes.go", "roomGET", 5, 9),
        _sym("advanced/routes.go", "roomGET", 5, 9),
    )
    (route,) = _rows(
        [
            _provider(
                "chat/main.go",
                12,
                framework="go",
                handler="roomGET",
            )
        ],
        index,
    )
    assert route.handler_symbol_id == "chat/routes.go::roomGET"
    assert route.handler == "roomGET"


def test_a_decorated_handler_keeps_the_symbol_declared_below_the_route() -> None:
    index = _index(_sym("api/Users.java", "list", 12, 20))
    (route,) = _rows(
        [_provider("api/Users.java", 11, framework="spring")],
        index,
    )
    assert route.handler_symbol_id == "api/Users.java::list"


def test_an_express_route_names_the_imported_modules_function(tmp_path: Path) -> None:
    contracts = _written(
        tmp_path,
        {
            "user.js": "exports.list = function (req, res) {};\n",
            "post.js": "exports.list = function (req, res) {};\n",
            "index.js": (
                "var express = require('express');\n"
                "var user = require('./user');\n"
                "var app = express();\n"
                "app.get('/users', auth, user.list);\n"
                "app.get('/', function (req, res) { res.send('hi'); });\n"
                "app.get('/w', wrap(user.list));\n"
            ),
        },
    )
    index = _index(_sym("user.js", "list", 1, 1), _sym("post.js", "list", 1, 1), root=tmp_path)
    assert [(r.path, r.handler, r.handler_symbol_id) for r in _rows(contracts, index)] == [
        ("/users", "user.list", "user.js::list"),
        ("/", None, None),
        ("/w", "user.list", "user.js::list"),
    ]


def test_a_route_chain_serves_each_verb_under_the_routers_mount(tmp_path: Path) -> None:
    rows = routes_from_contracts(
        _written(
            tmp_path,
            {
                "app.js": (
                    "const express = require('express');\n"
                    "const app = express();\n"
                    "app.use('/v1/users', require('./routes/user.route'));\n"
                ),
                "routes/user.route.js": (
                    "const express = require('express');\n"
                    "const userController = require('../controllers/user');\n"
                    "const router = express.Router();\n"
                    "router\n"
                    "  .route('/')\n"
                    "  .post(auth('manageUsers'), validate(v.createUser), userController.createUser)\n"
                    "  .get(auth('getUsers'), userController.getUsers);\n"
                    "router.route('/:userId').all(mw).get(userController.getUser).patch(\n"
                    "  (req, res) => res.send('x'));\n"
                    "// router.route('/old').get(userController.old);\n"
                    "/* router.route('/older').get(userController.older); */\n"
                    "module.exports = router;\n"
                ),
            },
        )
    )
    assert [(r.method, r.path, r.line, r.handler) for r in rows] == [
        ("POST", "/v1/users", 6, "userController.createUser"),
        ("GET", "/v1/users", 7, "userController.getUsers"),
        ("GET", "/v1/users/{param}", 8, "userController.getUser"),
        # Two verbs on one line: each takes its own call's last argument, and
        # an inline function names none.
        ("PATCH", "/v1/users/{param}", 8, None),
    ]
    assert {r.framework for r in rows} == {"express"}


def test_two_verbs_of_one_chain_on_one_line_keep_their_own_handlers(tmp_path: Path) -> None:
    rows = routes_from_contracts(
        _written(
            tmp_path,
            {
                "app.js": (
                    "const app = require('express')();\n"
                    "app.route('/a').get(listA).post(createA); app.route('/b').get(listB);\n"
                    "app.route('/x', sub);\n"
                    "app.use('/users', require('./u'));\n"
                    # A chain in a string or a trailing comment is no route and
                    # leaves the live call's handler alone.
                    "const docs = \"app.route('/ghost').get(fake)\";\n"
                    "app.get('/d', live); // app.route('/d').get(dead);\n"
                ),
                # A mounted root GET beside a POST on the path the mount ends in.
                "u.js": (
                    "const router = require('express').Router();\n"
                    "router.route('/').get(home); router.route('/users').post(create);\n"
                    "module.exports = router;\n"
                ),
            },
        )
    )
    assert [(r.method, r.path, r.handler) for r in rows] == [
        ("GET", "/a", "listA"),
        ("GET", "/b", "listB"),
        ("POST", "/a", "createA"),
        ("GET", "/d", "live"),
        ("GET", "/users", "home"),
        ("POST", "/users/users", "create"),
    ]


def test_an_annotation_stack_binds_the_method_it_annotates() -> None:
    # Java and C# spans open at the first annotation, above the route's own.
    index = _index(_sym("api/Users.java", "list", 4, 12))
    (route,) = _rows(
        [_provider("api/Users.java", 5, framework="spring")],
        index,
    )
    assert route.handler_symbol_id == "api/Users.java::list"


def test_a_call_style_route_never_takes_the_next_function_down() -> None:
    # aiohttp's `app.router.add_get('/x', h)` names no handler the dialect reads;
    # the contract's lookup finds the function declared two lines below.
    index = _index(_sym("app.py", "other", 12, 14))
    (route,) = _rows([_provider("app.py", 10, framework="aiohttp")], index)
    assert route.handler_symbol_id is None


def test_a_qualified_handler_never_binds_a_lone_symbol_of_another_owner() -> None:
    # `views.index`: the repo's only `index` is a model method, not the view.
    thing = IndexedSymbol(
        symbol_id="other/models.py::Thing.index",
        name="index",
        qualified_name="Thing.index",
        kind="method",
        signature="",
        file_path="other/models.py",
        start_line=3,
        end_line=4,
        visibility="public",
    )
    index = _index(thing)
    (route,) = _rows(
        [
            _provider(
                "urls.py",
                5,
                framework="django",
                handler="views.index",
            )
        ],
        index,
    )
    assert route.handler_symbol_id is None


def test_a_go_package_qualified_handler_resolves_in_that_package_directory(
    tmp_path: Path,
) -> None:
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd/main.go").write_text(
        'package main\n\nimport "example.com/app/internal/handlers"\n'
    )
    (tmp_path / "internal/handlers").mkdir(parents=True)
    (tmp_path / "internal/handlers/users.go").write_text("package handlers\n")
    index = _index(
        _sym("cmd/main.go", "main", 1, 40),
        _sym("internal/handlers/users.go", "ListUsers", 3, 9),
        _sym("internal/admin/users.go", "ListUsers", 3, 9),
        root=tmp_path,
    )
    (route,) = _rows(
        [_provider("cmd/main.go", 12, framework="go", handler="handlers.ListUsers")], index
    )
    assert route.handler_symbol_id == "internal/handlers/users.go::ListUsers"


def test_a_guessed_go_import_name_its_package_does_not_declare_binds_nothing(
    tmp_path: Path,
) -> None:
    # ``…/api/v1`` is guessed as ``v1`` or ``api`` and claims ``api`` first, but
    # its files say ``package v1``; ``billing/api`` never gets the name.
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd/main.go").write_text(
        'package main\n\nimport (\n\t"example.com/app/api/v1"\n\t"example.com/app/billing/api"\n)\n'
    )
    for directory, package in (("api/v1", "v1"), ("billing/api", "api")):
        (tmp_path / directory).mkdir(parents=True)
        (tmp_path / directory / "handlers.go").write_text(f"package {package}\n")
    index = _index(
        _sym("cmd/main.go", "main", 1, 40),
        _sym("api/v1/handlers.go", "Charge", 3, 9),
        _sym("billing/api/handlers.go", "Charge", 3, 9),
        root=tmp_path,
    )
    (route,) = _rows([_provider("cmd/main.go", 12, framework="go", handler="api.Charge")], index)
    assert route.handler_symbol_id is None


def test_an_unimported_go_package_qualifier_leaves_the_handler_unbound(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd/main.go").write_text("package main\n")
    index = _index(
        _sym("cmd/main.go", "main", 1, 40),
        _sym("tools/legacy/handlers/users.go", "ListUsers", 3, 9),
        root=tmp_path,
    )
    (route,) = _rows(
        [_provider("cmd/main.go", 12, framework="go", handler="handlers.ListUsers")], index
    )
    assert route.handler_symbol_id is None


def test_an_aliased_go_import_resolves_package_qualified_handler(tmp_path: Path) -> None:
    (tmp_path / "go.mod").write_text("module example.com/app\n")
    (tmp_path / "cmd").mkdir()
    (tmp_path / "cmd/main.go").write_text(
        'package main\n\nimport h "example.com/app/internal/handlers"\n'
    )
    index = _index(
        _sym("cmd/main.go", "main", 1, 40),
        _sym("internal/handlers/users.go", "ListUsers", 3, 9),
        _sym("internal/h/users.go", "ListUsers", 3, 9),
        root=tmp_path,
    )
    (route,) = _rows([_provider("cmd/main.go", 12, framework="go", handler="h.ListUsers")], index)
    assert route.handler_symbol_id == "internal/handlers/users.go::ListUsers"


def _go_method(path: str, owner: str, name: str, line: int) -> IndexedSymbol:
    return IndexedSymbol(
        symbol_id=f"{path}::{owner}::{name}",
        name=name,
        qualified_name=f"{path[:-3].replace('/', '.')}.{owner}.{name}",
        kind="method",
        signature="",
        file_path=path,
        start_line=line,
        end_line=line,
        visibility="public",
    )


_GO_API_FILES = {
    "go.mod": "module example.com/app\n",
    "api/enter.go": (
        'package api\n\nimport "example.com/app/api/system"\n\n'
        "var Group = new(ApiGroup)\n\ntype ApiGroup struct {\n\tSystem system.ApiGroup\n}\n"
    ),
    "api/system/enter.go": "package system\n\ntype ApiGroup struct {\n\tSkillsApi\n\tUserApi\n}\n",
    "api/system/skills.go": (
        "package system\n\ntype SkillsApi struct{}\n\nfunc (s *SkillsApi) GetTools() {}\n"
    ),
    "api/system/user.go": (
        "package system\n\ntype UserApi struct{}\n\nfunc (u *UserApi) GetTools() {}\n"
    ),
}
_GO_API_SYMBOLS = (
    _sym("api/enter.go", "ApiGroup", 7, 9),
    _sym("api/system/enter.go", "ApiGroup", 3, 6),
    _go_method("api/system/skills.go", "SkillsApi", "GetTools", 5),
    _go_method("api/system/user.go", "UserApi", "GetTools", 5),
)


def _go_route(tmp_path: Path, router: str, handler: str) -> Route:
    """The route ``router/skills.go`` registers on its ``GET`` line, bound in the index."""
    files = {
        **_GO_API_FILES,
        "router/enter.go": (
            'package router\n\nimport v1 "example.com/app/api"\n\n'
            "var skillsApi = v1.Group.System.SkillsApi\n"
        ),
        "router/skills.go": router,
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text)
    index = _index(
        *_GO_API_SYMBOLS,
        _sym("router/enter.go", "skillsApi", 5, 5),
        _sym("router/skills.go", "Init", 3, len(router.splitlines())),
        root=tmp_path,
    )
    line = next(n for n, text in enumerate(router.splitlines(), 1) if "GET" in text)
    (route,) = _rows(
        [
            _provider(
                "router/skills.go",
                line,
                framework="go",
                handler=handler,
            )
        ],
        index,
    )
    return route


def test_a_go_handler_through_a_package_variable_binds_the_method(tmp_path: Path) -> None:
    """``skillsApi.GetTools``: ``GetTools`` repeats, and the variable's chain picks one."""
    router = (
        "package router\n\nfunc Init(r *gin.RouterGroup) {\n"
        '\tr.GET("getTools", skillsApi.GetTools)\n}\n'
    )
    route = _go_route(tmp_path, router, "skillsApi.GetTools")
    assert route.handler_symbol_id == "api/system/skills.go::SkillsApi::GetTools"


def test_a_go_handler_through_a_local_binds_the_method(tmp_path: Path) -> None:
    router = (
        'package router\n\nimport v1 "example.com/app/api"\n\n'
        "func Init(r *gin.RouterGroup) {\n\tapi := v1.Group.System.SkillsApi\n"
        '\tr.GET("getTools", api.GetTools)\n}\n'
    )
    route = _go_route(tmp_path, router, "api.GetTools")
    assert route.handler_symbol_id == "api/system/skills.go::SkillsApi::GetTools"


def test_a_go_parameter_shadowing_the_package_variable_leaves_the_handler_unbound(
    tmp_path: Path,
) -> None:
    router = (
        "package router\n\nfunc Init(r *gin.RouterGroup, skillsApi Handlers) {\n"
        '\tr.GET("getTools", skillsApi.GetTools)\n}\n'
    )
    assert _go_route(tmp_path, router, "skillsApi.GetTools").handler_symbol_id is None


def test_two_router_calls_on_one_line_each_name_their_own_handler(tmp_path: Path) -> None:
    contracts = _written(
        tmp_path,
        {
            "index.js": (
                "var app = require('express')();\n"
                "app.get('/a', first); app.get('/b', second,\n);\n"
                "function first() {}\nfunction second() {}\n"
            )
        },
    )
    index = _index(_sym("index.js", "first", 4, 4), _sym("index.js", "second", 5, 5))
    assert [(r.path, r.handler_symbol_id) for r in _rows(contracts, index)] == [
        ("/a", "index.js::first"),
        ("/b", "index.js::second"),
    ]


def test_only_http_providers_become_rows_and_a_repeat_is_one_row() -> None:
    consumer = _provider("a.py", 3, framework="fastapi")
    consumer.role = "consumer"
    grpc = _provider("a.py", 4, framework="fastapi")
    grpc.contract_type = "grpc"
    twice = _provider("a.py", 5, framework="fastapi")
    rows = routes_from_contracts([consumer, grpc, twice, twice])
    assert rows == [Route("GET", "/x", "fastapi", "a.py", 5)]


_APP = """from fastapi import FastAPI

app = FastAPI()


@app.get("/users/{user_id}")
def get_user(user_id: int):
    return {"id": user_id}
"""


async def test_the_table_is_written_on_index_and_reread_only_when_a_route_can_move(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "app.py").write_text(_APP)
    (repo / "README.md").write_text("# svc\n")
    get_user = Symbol(
        id="app.py::get_user",
        name="get_user",
        qualified_name="get_user",
        kind="function",
        signature="def get_user(user_id: int)",
        start_line=7,
        end_line=8,
        docstring=None,
        visibility="public",
        language="python",
    )
    index = await make_repo_index(repo, {"app.py": [get_user]})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_route_table(session, repo_id, repo) == 1
        assert await list_http_routes(session, repo_id) == [
            Route(
                "GET", "/users/{param}", "fastapi", "app.py", 7,
                handler_symbol_id="app.py::get_user", handler="get_user",
            )
        ]  # fmt: skip
        assert await stored_routes_fingerprint(session, repo_id) == routes_fingerprint(repo)

        # An update whose diff holds no file a route can live in reads nothing.
        (repo / "app.py").write_text(_APP.replace("/users/", "/people/"))
        assert (
            await refresh_route_table(session, repo_id, repo, changed_paths=["README.md"]) is None
        )
        assert (await list_http_routes(session, repo_id))[0].path == "/users/{param}"

        # A changed source file is read again; so is a store read by other extractors.
        assert await refresh_route_table(session, repo_id, repo, changed_paths=["app.py"]) == 1
        assert (await list_http_routes(session, repo_id))[0].path == "/people/{param}"
        # An update with no diff (already up to date) reads only on a moved stamp.
        assert await refresh_route_table(session, repo_id, repo, changed_paths=()) is None
        (repo / "app.py").unlink()
        await stamp_routes_fingerprint(session, repo_id, "older")
        assert await refresh_route_table(session, repo_id, repo, changed_paths=["README.md"]) == 0
        assert await list_http_routes(session, repo_id) == []
    finally:
        await index.close()


async def test_an_index_from_before_units_were_stored_keeps_its_routes_services(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "shop"
    api = repo / "services" / "api"
    api.mkdir(parents=True)
    (api / "app.py").write_text(_APP)
    (api / "pyproject.toml").write_text('[project]\nname = "users"\n')
    await store_units(repo)
    index = await open_repo_index("shop", repo)
    assert index is not None
    session, repo_id = index.session, index.repo_id

    async def services() -> list[str | None]:
        return [r.service for r in await list_http_routes(session, repo_id)]

    try:
        assert await refresh_route_table(session, repo_id, repo) == 1
        assert await services() == ["services/api"]

        await replace_build_units(session, repo_id, BuildUnitIndex.from_units([], []))
        await stamp_edges_parser_fingerprint(session, repo_id, "older")
        assert await refresh_route_table(session, repo_id, repo, changed_paths=["app.py"]) == 1
        assert await services() == ["services/api"]

        # An index this build wrote can say that the repo has no service.
        await stamp_edges_parser_fingerprint(session, repo_id, graph_fingerprint())
        assert await refresh_route_table(session, repo_id, repo, changed_paths=()) == 1
        assert await services() == [None]
    finally:
        await index.close()


async def test_a_failed_read_keeps_the_rows_and_retries_on_the_next_update(
    tmp_path: Path, monkeypatch
) -> None:
    from repowise.core.workspace import repo_routes

    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "app.py").write_text(_APP)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_route_table(session, repo_id, repo) == 1

        async def broken(*_args, **_kwargs):
            raise RuntimeError("extractor failed")

        monkeypatch.setattr(repo_routes, "read_routes", broken)
        assert await refresh_route_table(session, repo_id, repo, changed_paths=["app.py"]) is None
        assert len(await list_http_routes(session, repo_id)) == 1
        assert await stored_routes_fingerprint(session, repo_id) is None
    finally:
        await index.close()


async def test_an_update_reads_the_files_it_already_walked(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.workspace.extractors import base

    files = {
        "app.py": _APP.replace("\n", "\r\n"),
        "web/server.js": "const app = require('express')();\napp.use('/api', users);\n"
        "app.get('/health', (req, res) => res.send('ok'));\n",
        "web/client.ts": "export const load = () => fetch('/users/1');\n",
        "skipped/app.py": _APP,
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "config.yaml").write_text("exclude_patterns: [skipped/]\n")
    walked = await read_routes(tmp_path, None)
    assert {r.path for r in walked} == {"/users/{param}", "/health"}

    # A file that failed to parse is held without its bytes.
    held = {rel: None if rel == "web/server.js" else text.encode() for rel, text in files.items()}
    monkeypatch.setattr(base, "walk_source_files", lambda *_a, **_k: 1 / 0)
    assert await read_routes(tmp_path, None, held) == walked


def test_routes_alone_are_the_providers_of_the_full_read(tmp_path: Path) -> None:
    from repowise.core.workspace.extractors import HttpExtractor, HttpRouteExtractor

    (tmp_path / "app.py").write_text(_APP)
    (tmp_path / "api.ts").write_text(
        "const api = axios.create({ baseURL: '/api' });\n"
        "export const load = () => api.get('/users');\n"
        "router.post('/users', create);\n"
    )
    every = HttpExtractor().extract(tmp_path)
    routes = HttpRouteExtractor().extract(tmp_path)
    assert {c.role for c in every} == {"provider", "consumer"}
    assert routes == [c for c in every if c.role == "provider"]


async def test_a_missing_checkout_keeps_the_stored_rows(tmp_path: Path) -> None:
    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "app.py").write_text(_APP)
    index = await make_repo_index(repo, {})
    try:
        assert await refresh_route_table(index.session, index.repo_id, repo) == 1
        assert await refresh_route_table(index.session, index.repo_id, tmp_path / "gone") is None
        assert len(await list_http_routes(index.session, index.repo_id)) == 1
    finally:
        await index.close()


async def test_a_failed_write_keeps_the_rows_and_clears_the_stamp(
    tmp_path: Path, monkeypatch
) -> None:
    import pytest

    from repowise.core.persistence.crud import http_routes

    repo = tmp_path / "svc"
    repo.mkdir()
    (repo / "app.py").write_text(_APP)
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_route_table(session, repo_id, repo) == 1

        async def broken(*_args, **_kwargs):
            raise RuntimeError("disk full")

        monkeypatch.setattr(http_routes, "replace_http_routes", broken)
        with pytest.raises(RuntimeError):
            await refresh_route_table(session, repo_id, repo, changed_paths=["app.py"])
        assert len(await list_http_routes(session, repo_id)) == 1
        assert await stored_routes_fingerprint(session, repo_id) is None
    finally:
        await index.close()


def test_an_app_router_export_list_binds_the_local_it_exports(tmp_path: Path) -> None:
    files = {
        "app/api/a/route.ts": (
            "const handler = async (req: Request) => Response.json({});\n"
            "export { handler as GET, handler as POST };\n"
        ),
        "app/api/c/route.ts": (
            "const GET = withAuth(async () => Response.json({}));\n"
            "export { GET };\n"
            "export const { PUT } = handlers;\n"
        ),
        # The local is declared elsewhere: never bound by its name repo-wide,
        # nor to a method here that shares it.
        "app/api/d/route.ts": (
            "import { other } from './x';\nclass Foo { other() {} }\nexport { other as GET };\n"
        ),
        "app/api/g/route.ts": "class Bar { handler() {} }\nexport { handler as GET };\n",
        # A re-export with a comment before its `from` is still a re-export.
        "app/api/h/route.ts": (
            "const handler = () => {};\nexport { handler as GET } /* fwd */ from './o';\n"
        ),
        "app/api/e/route.ts": 'export { GET } from "../c/route";\n',
        "lib/other.ts": "export function other() {}\n",
        # An alias of another verb, and an export list above a function it
        # does not export: never the function below.
        "app/api/f/route.ts": (
            "export async function PATCH() {}\n"
            "export const PUT = PATCH;\n"
            'export { GET } from "../c/route";\n'
            "async function helper() {}\n"
        ),
    }
    contracts = _written(tmp_path, files)
    index = _index(
        _sym("app/api/a/route.ts", "handler", 1, 1),
        _sym("app/api/c/route.ts", "GET", 1, 1),
        _sym("lib/other.ts", "other", 1, 1),
        _sym("app/api/f/route.ts", "PATCH", 1, 1),
        _sym("app/api/f/route.ts", "helper", 4, 4),
        _method("app/api/d/route.ts", "Foo", "other", 2),
        _method("app/api/g/route.ts", "Bar", "handler", 1),
        _sym("app/api/h/route.ts", "handler", 1, 1),
        root=tmp_path,
    )
    rows = _rows(contracts, index)
    assert [(r.method, r.path, r.handler, r.handler_symbol_id) for r in rows] == [
        ("GET", "/api/a", "handler", "app/api/a/route.ts::handler"),
        ("POST", "/api/a", "handler", "app/api/a/route.ts::handler"),
        ("GET", "/api/c", "GET", "app/api/c/route.ts::GET"),
        ("PUT", "/api/c", None, None),
        ("GET", "/api/d", None, None),
        ("GET", "/api/e", None, None),
        ("PATCH", "/api/f", None, "app/api/f/route.ts::PATCH"),
        ("PUT", "/api/f", "PATCH", "app/api/f/route.ts::PATCH"),
        ("GET", "/api/f", None, None),
        ("GET", "/api/g", "handler", None),
        ("GET", "/api/h", None, None),
    ]


def _method(path: str, owner: str, name: str, line: int) -> IndexedSymbol:
    return IndexedSymbol(
        symbol_id=f"{path}::{owner}.{name}",
        name=name,
        qualified_name=f"{owner}.{name}",
        kind="method",
        signature="",
        file_path=path,
        start_line=line,
        end_line=line,
        visibility="public",
    )


def test_a_go_module_path_can_move_a_route() -> None:
    assert routes_relevant(["api/go.mod"])
    assert not routes_relevant(["README.md"])


async def test_a_changed_composer_file_rereads_the_routes_as_an_index_does(tmp_path: Path) -> None:
    repo, controller = tmp_path / "shop", "app/Http/UserController.php"
    for rel, text in {
        "composer.json": '{"autoload": {"psr-4": {"Shop\\\\": "app/"}}}',
        "routes/web.php": "<?php\nRoute::get('/me', [\\App\\Http\\UserController::class, 'show']);\n",
        controller: "<?php\nnamespace App\\Http;\nclass UserController\n{\n    function show() {}\n}\n",
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    owner, method = f"{controller}::UserController", f"{controller}::UserController::show"
    symbols = [
        Symbol(
            id=symbol_id,
            name=symbol_id.rpartition("::")[2],
            qualified_name=symbol_id,
            kind=kind,
            signature="",
            start_line=start,
            end_line=end,
            docstring=None,
            visibility="public",
            language="php",
        )
        for symbol_id, kind, start, end in ((owner, "class", 3, 6), (method, "method", 5, 5))
    ]
    index = await make_repo_index(repo, {controller: symbols})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_route_table(session, repo_id, repo) == 1
        # Nothing in the repo autoloads the class's namespace.
        assert (await list_http_routes(session, repo_id))[0].handler_symbol_id is None

        (repo / "composer.json").write_text('{"autoload": {"psr-4": {"App\\\\": "app/"}}}')
        changed = ["composer.json"]
        assert await refresh_route_table(session, repo_id, repo, changed_paths=changed) == 1
        updated = await list_http_routes(session, repo_id)
        assert updated[0].handler_symbol_id == method
        assert await refresh_route_table(session, repo_id, repo) == 1
        assert await list_http_routes(session, repo_id) == updated
    finally:
        await index.close()


async def test_a_renamed_crate_rereads_the_routes_as_an_index_does(tmp_path: Path) -> None:
    repo = tmp_path / "shop"
    for rel, text in {
        "Cargo.toml": '[workspace]\nmembers = ["app", "users"]\n',
        "app/Cargo.toml": '[package]\nname = "app"\n',
        "app/src/main.rs": 'fn app() -> Router { Router::new().nest("/api", users::router()) }\n',
        "users/Cargo.toml": '[package]\nname = "user-routes"\n',
        "users/src/lib.rs": 'pub fn router() -> Router { Router::new().route("/me", get(me)) }\n',
    }.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    (repo / ".repowise").mkdir()
    index = await make_repo_index(repo, {})
    session, repo_id = index.session, index.repo_id
    try:
        assert await refresh_route_table(session, repo_id, repo) == 1
        # No crate is called `users`, so nothing is known to mount its router.
        assert (await list_http_routes(session, repo_id))[0].path == "/me"

        (repo / "users/Cargo.toml").write_text('[package]\nname = "users"\n')
        changed = ["users/Cargo.toml"]
        assert await refresh_route_table(session, repo_id, repo, changed_paths=changed) == 1
        updated = await list_http_routes(session, repo_id)
        assert updated[0].path == "/api/me"
        assert await refresh_route_table(session, repo_id, repo) == 1
        assert await list_http_routes(session, repo_id) == updated
    finally:
        await index.close()
