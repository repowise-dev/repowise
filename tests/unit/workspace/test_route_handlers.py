"""One rule says which function handles a route, for contracts and for the route table."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser
from repowise.core.ingestion.js_exports import js_exports
from repowise.core.workspace.contracts import Contract, bind_symbol_ids
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex
from repowise.core.workspace.repo_routes import routes_from_contracts


def _routes(root: Path, files: dict[str, str]) -> dict[str, Contract]:
    """``path -> route`` of *files*, written below *root*, parsed and bound."""
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    parser = ASTParser()
    symbols = [
        IndexedSymbol(
            symbol_id=s.id,
            name=s.name,
            qualified_name=s.qualified_name,
            kind=s.kind,
            signature=s.signature,
            file_path=info.path,
            start_line=s.start_line,
            end_line=s.end_line,
            visibility=s.visibility,
            language=s.language,
        )
        for info in FileTraverser(root).traverse()
        for s in parser.parse_file(info, Path(info.abs_path).read_bytes()).symbols
    ]
    contracts = [c for c in HttpExtractor().extract(root, "api") if c.role == "provider"]
    bind_symbol_ids(contracts, RepoIndex.from_symbols("api", symbols, repo_id="api"), root=root)
    rows = {r.path: r.handler_symbol_id for r in routes_from_contracts(contracts)}
    found = {c.meta["path"]: c for c in contracts}
    assert rows == {path: c.symbol_id for path, c in found.items()}  # the table says the same
    return found


def _handlers(root: Path, files: dict[str, str]) -> dict[str, str | None]:
    return {path: c.symbol_id for path, c in _routes(root, files).items()}


_LIST = "export function list(req, res) {}\n"
_APP = "import express from 'express';\nconst app = express();\n"


@pytest.mark.parametrize(
    ("app", "users", "handler"),
    [
        ("import { list } from './users';\napp.get('/x', list);\n", _LIST, "users.js::list"),
        ("import { list as all } from './users';\napp.get('/x', all);\n", _LIST, "users.js::list"),
        (
            "import * as users from './users';\napp.get('/x', users.list);\n",
            _LIST,
            "users.js::list",
        ),
        (
            "import list from './users';\napp.get('/x', list);\n",
            "function list(req, res) {}\nexport default list;\n",
            "users.js::list",
        ),
        (
            "import users from './users';\napp.get('/x', users.list);\n",
            "const users = { list(req, res) {} };\nexport default users;\n",
            "users.js::users::list",
        ),
        (
            "import users from './users';\napp.get('/x', users.list);\n",
            "class Users { list(req, res) {} }\nexport default new Users();\n",
            "users.js::Users::list",
        ),
        (
            "import { Users } from './users';\nconst users = new Users();\napp.get('/x', users.list);\n",
            "export class Users { list(req, res) {} }\nexport class Other { list(req, res) {} }\n",
            "users.js::Users::list",
        ),
        # A commented-out import names nothing.
        ("// import { list } from './users';\napp.get('/x', list);\n", _LIST, None),
        # An alias is resolved by settings this does not read.
        ("import { list } from '@/users';\napp.get('/x', list);\n", _LIST, None),
        # Which of the two a route sees is not settled.
        (
            "import { Users } from './users';\nlet users = new Users();\nusers = other;\n"
            "app.get('/x', users.list);\n",
            "export class Users { list(req, res) {} }\n",
            None,
        ),
        # The module's own `list` is a method of a class it does not export as itself.
        (
            "import users from './users';\napp.get('/x', users.list);\n",
            "class Rows { list() {} }\nexport function open() {}\n",
            None,
        ),
        # The written function does the work, `list` only answers (or the other way round).
        (
            "import { list } from './users';\napp.get('/x', async (req, res, next) => next(), list);\n",
            _LIST,
            None,
        ),
    ],
)
def test_a_node_handler_is_followed_through_its_import(
    tmp_path: Path, app: str, users: str, handler: str | None
) -> None:
    files = {
        "app.js": _APP + app,
        "users.js": users,
        "admin.js": "export function list(req, res) {}\n",
    }
    assert _handlers(tmp_path, files) == {"/x": handler}


_USE_LIST = "import { list } from './u';\napp.get('/x', list);\n"
_USE_MEMBER = "import users from './u';\napp.get('/x', users.list);\n"
_PRIVATE = "function real(req, res) {}\nfunction list(req, res) {}\n"


@pytest.mark.parametrize(
    ("app", "module", "handler"),
    [
        # What the module exports under the name, not what it calls so itself.
        (_USE_MEMBER, _PRIVATE + "module.exports = { list: real };\n", "u.js::real"),
        (_USE_MEMBER, _PRIVATE + "exports.list = real;\n", "u.js::real"),
        (_USE_LIST, _PRIVATE + "export { real as list };\n", "u.js::real"),
        (_USE_LIST, _PRIVATE + "export { list } from './v';\n", "v.js::list"),
        (_USE_LIST, "export * from './v';\n", "v.js::list"),
        (_USE_LIST, _PRIVATE + "export { real };\n", None),
        (_USE_MEMBER, _PRIVATE + "module.exports = create();\n", None),
        (_USE_MEMBER, _PRIVATE + "exports.list = real;\nexports.list = list;\n", None),
        # Another module's function, and a class the export does not mention.
        (
            _USE_MEMBER,
            "const v = require('./v');\nclass Cache { list() {} }\nmodule.exports = { list: v.list };\n",
            "v.js::list",
        ),
        (
            _USE_MEMBER,
            "const base = {};\nclass Repo { list() {} }\nexport default { ...base };\n",
            None,
        ),
        # A function exported by its own name through a wrapper is still that function...
        (_USE_MEMBER, _PRIVATE + "export default { list: wrap(list) };\n", "u.js::list"),
        (_USE_MEMBER, _PRIVATE + "exports.list = wrap(auth(list));\n", "u.js::list"),
        # ...by another name it may only help to make the handler...
        (_USE_MEMBER, _PRIVATE + "exports.list = allow(real);\n", None),
        (
            _USE_MEMBER,
            "const Users = { list(req, res) {} };\nexport default { list: wrap(\n  Users.list\n) };\n",
            "u.js::Users::list",
        ),
        (
            _USE_MEMBER,
            "let Users\nexport default Users = {\n  list(req, res) {},\n};\n",
            "u.js::list",
        ),
        # ...and a call given anything else makes the handler.
        (_USE_MEMBER, "const Tour = model('x');\nexports.list = factory.all(Tour);\n", None),
        (
            "const h = require('./v').list(1);\nfunction mount(app) {\n"
            "  const users = require('./v').list(2);\n  app.get('/x', users);\n}\n",
            "",
            None,
        ),
        # A value that goes on below its first line is not its first name.
        (_USE_MEMBER, _PRIVATE + "exports.list = real\n  .use(auth)\n  .handler(list);\n", None),
        (_USE_MEMBER, _PRIVATE + "exports.list = real\n  ? list\n  : real;\n", None),
        (_USE_MEMBER, _PRIVATE + "exports.list = real\nexports.open = list\n", "u.js::real"),
        # What a compiler writes first.
        (
            _USE_MEMBER,
            _PRIVATE + "exports.open = exports.list = void 0;\nexports.list = list;\n",
            "u.js::list",
        ),
        # One member of a required module, and an instance of a class it is.
        ("const h = require('./v').list;\napp.get('/x', h);\n", "", "v.js::list"),
        (
            "const users = require('./u').default;\napp.get('/x', users.list);\n",
            "class Users { list(req, res) {} }\nexport default new Users();\n",
            "u.js::Users::list",
        ),
        (
            "const Users = require('./u').Users;\nconst users = new Users();\n"
            "app.get('/x', users.list);\n",
            "class Users { list(req, res) {} }\nexports.Users = Users;\n",
            "u.js::Users::list",
        ),
        # A whole module passed on.
        (_USE_MEMBER, "module.exports = require('./v');\n", "v.js::list"),
        (
            _USE_MEMBER,
            "exports.list = require('./w');\n",
            "w.js::real",
        ),
        # `users` is the default, whose `list` is not the exported one.
        (
            _USE_MEMBER,
            "class Users { list(req, res) {} }\nexport function list() {}\n"
            "export default new Users();\n",
            None,
        ),
        # The wrapper around a whole module is not its handler.
        (
            "import h from './u';\napp.get('/x', h);\n",
            "function wrap(fn) { return fn; }\nfunction list() {}\nmodule.exports = wrap(list);\n",
            None,
        ),
        (
            "const h = require('./u');\napp.get('/x', h);\n",
            "module.exports = list;\nfunction list(req, res) {}\n",
            "u.js::list",
        ),
        # A function's parameter or local hides the import.
        (
            "import { list } from './v';\nfunction mount(app) {\n  const list = wrap(1);\n"
            "  app.get('/x', list);\n}\n",
            "",
            None,
        ),
        (
            "import users from './v';\nfunction mount(app, users) {\n  app.get('/x', users.list);\n}\n",
            "",
            None,
        ),
        (
            "function list() {}\nconst mount = (app, { list }) => {\n  app.get('/x', list);\n};\n",
            "",
            None,
        ),
        ("function list() {}\nconst mount = (app, list) => app.get('/x', list);\n", "", None),
        (
            "function list() {}\nconst mount = (app, list) =>\n  app.on\n"
            "    ? app.get('/x', list)\n    : null;\n",
            "",
            None,
        ),
        # An arrow function that ended on the line above hides nothing.
        (
            "function list() {}\nconst count = (list) => list.length\napp.get('/x', list)\n",
            "",
            "app.js::list",
        ),
        (
            "function mount(app) {\n  const {\n    list,\n    other,\n  } = require('./v');\n"
            "  app.get('/x', list);\n}\n",
            "",
            "v.js::list",
        ),
        # One a function requires itself is read.
        (
            "function mount(app) {\n  const users = require('./v');\n  app.get('/x', users.list);\n}\n",
            "",
            "v.js::list",
        ),
    ],
)
def test_a_node_handler_is_what_its_module_exports(
    tmp_path: Path, app: str, module: str, handler: str | None
) -> None:
    files = {
        "app.js": _APP + app,
        "u.js": module,
        "v.js": "export function list(req, res) {}\n",
        "w.js": "function real(req, res) {}\nmodule.exports = real;\n",
    }
    assert _handlers(tmp_path, files) == {"/x": handler}


def test_a_barrel_with_no_function_of_its_own_is_followed(tmp_path: Path) -> None:
    files = {
        "app.js": _APP + "import all, { users, list } from './c';\n"
        "app.get('/a', all.users.list);\napp.get('/b', users.list);\napp.get('/c', list);\n",
        "c/index.js": "import users from './u';\nexport default { users };\n"
        "export * as users from './u';\nexport { list } from './u';\n",
        "c/u.js": "export function list(req, res) {}\n",
    }
    # `users` is said twice, by the object and by the re-export.
    assert _handlers(tmp_path, files) == {"/a": None, "/b": None, "/c": "c/u.js::list"}
    files["c/index.js"] = "import users from './u';\nexport default { users };\nexport { users };\n"
    found = _handlers(tmp_path, files)
    assert (found["/a"], found["/b"]) == ("c/u.js::list", "c/u.js::list")


def test_a_decorated_function_is_the_handler_when_its_name_is_used_twice(tmp_path: Path) -> None:
    files = {
        "a.py": "from flask import Flask\n\napp = Flask(__name__)\n\n\nclass Users:\n"
        "    def index(self):\n        return 1\n\n\n@app.route('/x')\ndef index():\n    return 2\n",
    }
    assert _handlers(tmp_path, files) == {"/x": "a.py::index"}


def test_a_method_of_an_openapi_block_is_its_own_handler(tmp_path: Path) -> None:
    block = """
struct {0};
#[OpenApi]
impl {0} {{
    #[oai(path = "/{1}", method = "get")]
    async fn list(&self) -> Listed {{ todo!() }}
}}
"""
    files = {"src/main.rs": block.format("Pets", "pets") + block.format("Toys", "toys")}
    assert _handlers(tmp_path, files) == {
        "/pets": "src/main.rs::Pets::list",
        "/toys": "src/main.rs::Toys::list",
    }


def test_modules_exporting_each_others_member_end_the_search(tmp_path: Path) -> None:
    files = {
        "app.js": _APP + "import users from './a';\napp.get('/x', users.list);\n",
        "a.js": "const b = require('./b');\nmodule.exports = { list: b.list };\n",
        "b.js": "const a = require('./a');\nmodule.exports = { list: a.list };\n",
    }
    assert _handlers(tmp_path, files) == {"/x": None}


@pytest.mark.parametrize(
    ("app", "handler"),
    [
        # Declared in the function, wrapper or block the route is registered in.
        (
            "module.exports = function (db) {\n  function list(req, res) {}\n"
            "  app.get('/x', list);\n};\n",
            "app.js::list",
        ),
        ("(function () {\n  function list() {}\n  app.get('/x', list);\n})();\n", "app.js::list"),
        (
            "if (process.env.DEV) {\n  const list = (req, res) => {};\n  app.get('/x', list);\n}\n",
            "app.js::list",
        ),
        # Declared in another function, which the route does not see.
        (
            "import { list } from '@/users';\nfunction other() {\n  function list() {}\n}\n"
            "app.get('/x', list);\n",
            None,
        ),
        (
            "import { list } from './u';\nmodule.exports = function () {\n  function list() {}\n};\n"
            "app.get('/x', list);\n",
            "u.js::list",
        ),
        (
            "function other() {\n  function list() {}\n}\nfunction mount(app) {\n"
            "  const list = make();\n  app.get('/x', list);\n}\n",
            None,
        ),
        # Two functions call a different module by one name.
        (
            "function a(app) {\n  const users = require('./u');\n  app.get('/x', users.list);\n}\n"
            "function b(app) {\n  const users = require('./v');\n}\n",
            None,
        ),
        ("const { list } = require('./u')(db);\napp.get('/x', list);\n", None),
        # The brace of a regex literal opens no block.
        (
            "function fill(tpl) {\n  return /\\{\\w+/.test(tpl);\n}\nfunction list(req, res) {}\n"
            "app.get('/x', list);\n",
            "app.js::list",
        ),
    ],
)
def test_a_node_handler_is_the_one_in_scope(tmp_path: Path, app: str, handler: str | None) -> None:
    files = {"app.js": _APP + app, "u.js": _LIST, "v.js": _LIST}
    assert _handlers(tmp_path, files) == {"/x": handler}


def test_a_commented_out_import_does_not_unmount_a_router(tmp_path: Path) -> None:
    files = {
        "app.js": _APP + "// import users from './old';\nimport users from './users';\n"
        "app.use('/users', users);\n",
        "users.js": "import express from 'express';\nconst router = express.Router();\n"
        "function list(req, res) {}\nrouter.get('/x', list);\nexport default router;\n",
    }
    assert _handlers(tmp_path, files) == {"/users/x": "users.js::list"}


def test_modules_passing_on_each_others_exports_are_each_read_once(tmp_path: Path) -> None:
    hub = "".join(f"export * from './m{i}';\n" for i in range(12))
    files = {
        "app.js": _APP + "import { list, gone } from './index';\n"
        "app.get('/x', list);\napp.get('/y', gone);\n",
        "index.js": hub,
        **{f"m{i}.js": hub + "export * from './index';\n" for i in range(11)},
        "m11.js": _LIST,
    }
    started = time.process_time()
    assert _handlers(tmp_path, files) == {"/x": "m11.js::list", "/y": None}
    assert time.process_time() - started < 5


def test_a_handler_is_followed_through_five_barrels(tmp_path: Path) -> None:
    files = {
        "app.js": _APP + "import { list } from './b0';\napp.get('/x', list);\n",
        **{
            f"b{i}.js": f"import {{ list }} from './b{i + 1}';\nexport {{ list }};\n"
            for i in range(5)
        },
        "b5.js": _LIST,
    }
    assert _handlers(tmp_path, files) == {"/x": "b5.js::list"}


def test_a_long_minified_module_is_read_in_linear_time(tmp_path: Path) -> None:
    started = time.process_time()
    exports = js_exports("export default {" + "e:x," * 60000 + "}")
    assert set(exports.names) == {"e"}
    blanked = "module.exports = { list: function () {" + " " * 100_000 + "} };"
    assert set(js_exports(blanked).names) == {"list"}
    assert time.process_time() - started < 5


def test_a_node_handler_is_followed_through_a_barrel(tmp_path: Path) -> None:
    files = {
        "app.js": "const app = require('express')();\nconst controllers = require('./controllers');\n"
        "app.get('/a', controllers.users.list);\napp.get('/b', controllers.missing.login);\n",
        "controllers/index.js": "const Controllers = module.exports;\n"
        "Controllers.users = require('./users');\n"
        "Controllers.login = function (req, res) {};\n",
        "controllers/users.js": "const users = module.exports;\nusers.list = function (req, res) {};\n",
    }
    # `login` is the barrel's own function, not one of `controllers.missing`.
    assert _handlers(tmp_path, files) == {"/a": "controllers/users.js::users::list", "/b": None}


def test_a_function_ending_every_route_file_is_not_the_handler(tmp_path: Path) -> None:
    def files(n: int) -> dict[str, str]:
        route = "import { respond } from './respond';\nfunction read(req, res, next) {}\n"
        return {
            "respond.js": "export function respond(req, res) {}\n",
            "respond2.js": "export function respond(req, res) {}\n",
            **{f"r{i}.js": f"{_APP}{route}app.get('/x{i}', read, respond);\n" for i in range(n)},
        }

    assert set(_handlers(tmp_path / "few", files(2)).values()) == {"respond.js::respond"}
    routes = _routes(tmp_path / "many", files(5))
    assert {c.symbol_id for c in routes.values()} == {None}


def test_a_node_handler_on_this_is_a_method_of_the_class_around(tmp_path: Path) -> None:
    files = {
        "a.js": "export class Files {\n  router() {\n    const router = express.Router();\n"
        "    router.get('/x', this.show);\n  }\n  show(req, res) {}\n}\n"
        "export class Other {\n  show() {}\n}\n"
    }
    assert _handlers(tmp_path, files) == {"/x": "a.js::Files::show"}


_GO_USERS = (
    "package users\n\ntype API struct{}\n\nfunc New(n int) (*API, error) { return &API{}, nil }\n\n"
    "func (a *API) List(c *gin.Context) {}\n"
)
_GO_OTHER = "package other\n\ntype API struct{}\n\nfunc (a *API) List(c *gin.Context) {}\n"


@pytest.mark.parametrize(
    ("body", "handler"),
    [
        (
            "type Router struct {\n\tusers *users.API\n}\n\n"
            'func (r *Router) Add(g *gin.Engine) {\n\tg.GET("/x", r.users.List)\n}\n',
            "users/api.go::API::List",
        ),
        (
            'func Add(g *gin.Engine) {\n\tapi, err := users.New(1)\n\tg.GET("/x", api.List)\n}\n',
            "users/api.go::API::List",
        ),
        (
            'func Add(g *gin.Engine, api *users.API) {\n\tg.GET("/x", api.List)\n}\n',
            "users/api.go::API::List",
        ),
        # An interface: which type is behind it is not written here.
        (
            "type Lister interface{ List(c *gin.Context) }\n\n"
            'func Add(g *gin.Engine, api Lister) {\n\tg.GET("/x", api.List)\n}\n',
            None,
        ),
        # The second result, and a method's result, are not typed.
        (
            'func Add(g *gin.Engine) {\n\t_, api := users.New(1)\n\tg.GET("/x", api.List)\n}\n',
            None,
        ),
        # `API` is whatever the caller says, not the type of that name.
        (
            "type API struct{}\n\nfunc (a API) List(c *gin.Context) {}\n\n"
            'func Add[API any](g *gin.Engine, api API) {\n\tg.GET("/x", api.List)\n}\n',
            None,
        ),
        (
            "type API struct{}\n\nfunc (a API) List(c *gin.Context) {}\n\ntype Set[T any] struct{}\n\n"
            'func (s *Set[API]) Add(g *gin.Engine, api API) {\n\tg.GET("/x", api.List)\n}\n',
            None,
        ),
        # A local named like the package is not the package.
        ('func Add(g *gin.Engine, users Set) {\n\tg.GET("/x", users.New)\n}\n', None),
    ],
)
def test_a_go_handler_is_the_method_of_the_type_its_value_has(
    tmp_path: Path, body: str, handler: str | None
) -> None:
    files = {
        "go.mod": "module example.com/app\n",
        "main.go": 'package main\n\nimport (\n\t"example.com/app/users"\n'
        f'\t"github.com/gin-gonic/gin"\n)\n\n{body}',
        "users/api.go": _GO_USERS,
        "other/api.go": _GO_OTHER,
    }
    assert _handlers(tmp_path, files) == {"/x": handler}


def test_a_go_handler_is_not_a_function_of_a_test_file(tmp_path: Path) -> None:
    files = {
        "go.mod": "module x\n",
        "a.go": 'package main\n\nimport "github.com/gin-gonic/gin"\n\nfunc main() {\n'
        '\tr := gin.Default()\n\tr.GET("/x", list)\n}\n',
        "a_test.go": "package main\n\nfunc list(c *gin.Context) {}\n",
    }
    assert _handlers(tmp_path, files) == {"/x": None}


def test_a_route_no_handler_is_found_for_says_who_registers_it(tmp_path: Path) -> None:
    files = {
        "app.py": "from aiohttp import web\n\nroutes = web.RouteTableDef()\n\n\n"
        '@routes.get("/a")\nasync def show(request):\n    pass\n\n\n'
        "def setup(app):\n    app.router.add_get('/b', unknown)\n\n\nasync def last(request):\n    pass\n",
    }
    found = _routes(tmp_path, files)
    assert found["/a"].symbol_id == "app.py::show"
    assert (found["/b"].symbol_id, found["/b"].meta["registered_in"]) == (None, "app.py::setup")


def test_a_handlers_file_is_read_as_the_index_walked_it(tmp_path: Path) -> None:
    """The checkout may have moved on since; the texts handed over are what counts."""
    files = {"a.js": _APP + "import { list } from './b';\napp.get('/x', list);\n", "b.js": _LIST}
    (row,) = _routes(tmp_path, files).values()
    symbol = IndexedSymbol("b.js::list", "list", "list", "function", "", "b.js", 1, 1, "public")
    index = RepoIndex.from_symbols("api", [symbol], repo_id="api")
    for texts, expected in ((files, "b.js::list"), ({"a.js": "", "b.js": ""}, None)):
        row.symbol_id = None
        bind_symbol_ids([row], index, root=tmp_path, texts=texts)
        assert row.symbol_id == expected


_CONTROLLERS = "app/Http/Controllers"
_LARAVEL = {
    "composer.json": '{"require": {"laravel/framework": "^12"}, "autoload": {"psr-4": {"App\\\\": "app/"}}}'
}


def _php(namespace: str, body: str) -> str:
    return f"<?php\n\nnamespace App\\Http\\Controllers{namespace};\n\n{body}\n"


def _laravel(root: Path, uses: str, routes: str, files: dict[str, str]) -> dict[str, str | None]:
    web = f"<?php\n\n{uses}\nuse Illuminate\\Support\\Facades\\Route;\n\n{routes}\n"
    controllers = {f"{_CONTROLLERS}/{name}": text for name, text in files.items()}
    return _handlers(root, {**_LARAVEL, "routes/web.php": web, **controllers})


_SHOW = "class UserController\n{\n    public function show() {}\n}"


@pytest.mark.parametrize(
    ("uses", "written"),
    [
        ("use App\\Http\\Controllers\\Admin\\UserController;", "UserController"),
        ("use App\\Http\\Controllers\\Admin\\UserController as Users;", "Users"),
        ("use App\\Http\\Controllers\\Admin\\{HomeController, UserController};", "UserController"),
        ("use App\\Http\\Controllers\\Admin\\{UserController as Users};", "Users"),
        ("use App\\Http\\Controllers;", "Controllers\\Admin\\UserController"),
        ("", "\\App\\Http\\Controllers\\Admin\\UserController"),
    ],
)
def test_a_laravel_route_is_served_by_the_class_its_file_imports(
    tmp_path: Path, uses: str, written: str
) -> None:
    found = _laravel(
        tmp_path,
        uses,
        f"Route::get('/x', [{written}::class, 'show']);",
        {
            "Admin/UserController.php": _php("\\Admin", _SHOW),
            "Api/UserController.php": _php("\\Api", _SHOW),
        },
    )
    assert found == {"/x": f"{_CONTROLLERS}/Admin/UserController.php::UserController::show"}


def test_a_laravel_class_or_resource_says_its_method(tmp_path: Path) -> None:
    found = _laravel(
        tmp_path,
        "use App\\Http\\Controllers\\{PhotoController, PingController};",
        "Route::get('/ping', PingController::class)->name('ping');\n"
        "Route::apiResource('photos', PhotoController::class)->only(['index', 'show']);\n"
        "Route::get('/inline', fn () => app(PingController::class));\n"
        "Route::get('/old', 'PingController@show');",
        {
            "PingController.php": _php(
                "", "class PingController\n{\n    function __invoke() {}\n}"
            ),
            "PhotoController.php": _php("", "class PhotoController\n{\n    function Index() {}\n}"),
        },
    )
    assert found == {
        "/ping": f"{_CONTROLLERS}/PingController.php::PingController::__invoke",
        "/photos": f"{_CONTROLLERS}/PhotoController.php::PhotoController::Index",
        "/photos/{param}": None,  # the controller declares no `show`
        "/inline": None,
        "/old": None,
    }


@pytest.mark.parametrize(
    ("child", "handler"),
    [
        ("class UserController extends Base\n{\n}", "Base.php::Base::show"),
        ("class UserController extends Base\n{\n    use Shows;\n}", "Shows.php::Shows::show"),
        ("class UserController extends Base { use Lists; use Shows; }", "Shows.php::Shows::show"),
        # The trait only asks for the method; the parent has it.
        ("class UserController extends Base\n{\n    use Asks;\n}", "Base.php::Base::show"),
        # A trait of a class written inside a method is not the controller's.
        (
            "class UserController extends Base\n{\n    function a() {\n"
            "        return new class {\n            use Shows;\n        };\n    }\n}",
            "Base.php::Base::show",
        ),
        # Outside the repo, and may declare the method.
        ("class UserController extends \\Vendor\\Base\n{\n}", None),
        ("class UserController extends Base\n{\n    use \\Vendor\\Shows;\n}", None),
        # Two traits declare it, or a trait's method is renamed to it.
        ("class UserController\n{\n    use Shows, AlsoShows;\n}", None),
        ("class UserController extends Base\n{\n    use Lists { index as show; }\n}", None),
        # A comment and a closure use nothing.
        (
            "class UserController extends Base\n{\n    // use Shows;\n    function a() {\n"
            "        $b = 1;\n        return function ()\n            use ($b) {};\n    }\n}",
            "Base.php::Base::show",
        ),
        ("class UserController extends UserController\n{\n}", None),
    ],
)
def test_a_laravel_method_may_come_from_a_trait_or_a_parent(
    tmp_path: Path, child: str, handler: str | None
) -> None:
    found = _laravel(
        tmp_path,
        "use App\\Http\\Controllers\\UserController;",
        "Route::get('/x', [UserController::class, 'show']);",
        {
            "UserController.php": _php("", child),
            "Base.php": _php("", "abstract class Base\n{\n    function show() {}\n}"),
            "Shows.php": _php("", "trait Shows\n{\n    function show() {}\n}"),
            "Asks.php": _php("", "trait Asks\n{\n    abstract function show();\n}"),
            "AlsoShows.php": _php("", "trait AlsoShows\n{\n    function show() {}\n}"),
            "Lists.php": _php("", "trait Lists\n{\n    function index() {}\n}"),
        },
    )
    assert found == {"/x": handler and f"{_CONTROLLERS}/{handler}"}


def test_a_laravel_class_declared_twice_or_elsewhere_serves_nothing(tmp_path: Path) -> None:
    files = {
        **_LARAVEL,
        "routes/web.php": "<?php\nuse App\\Http\\Controllers\\{Once, Twice, Gone};\n"
        "Route::get('/once', [Once::class, 'show']);\n"
        "Route::get('/twice', [Twice::class, 'show']);\nRoute::get('/gone', [Gone::class, 'show']);\n",
        f"{_CONTROLLERS}/Once.php": _php("", "class Once\n{\n    function show() {}\n}"),
        f"{_CONTROLLERS}/Twice.php": _php("", "class Twice\n{\n    function show() {}\n}"),
        "copy/Twice.php": _php("", "class Twice\n{\n    function show() {}\n}"),
        f"{_CONTROLLERS}/Admin/Gone.php": _php(
            "\\Admin", "class Gone\n{\n    function show() {}\n}"
        ),
    }
    assert _handlers(tmp_path, files) == {
        "/once": f"{_CONTROLLERS}/Once.php::Once::show",
        "/twice": None,
        "/gone": None,
    }
