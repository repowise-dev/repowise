"""A route whose handler is wrapped (``asyncHandler(users.list)``) is served by what is wrapped."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.workspace.extractors.http.wrapped import wrapped_names
from repowise.core.workspace.origins import HANDLER_WRAPS_KEY

from .test_route_handlers import _routes


@pytest.mark.parametrize(
    ("code", "names"),
    [
        ("wrap(users.list)", ("users.list",)),
        ("a.page(pm(hasID(a.List), auth.Read), 3)", ("auth.Read", "a.List")),
        ("wrap<Req>(list)", ("list",)),
        ("this.list.bind(this)", ("this.list",)),
        ("login()", ("login()",)),
        ("log(serve('admin.css', 3, nil))", ("serve()",)),
        # An argument this cannot read may be the handler.
        ("wrap(controllers['x'].list)", ()),
        ("wrap(Service{}.List)", ()),
        ("wrap({ handler: list })", ()),
        ("wrap({ list }, users.show)", ()),
        ("route({ handler: list }, onError)", ()),
        ("compose([auth, list], onError)", ()),
        ("compose([wrap(auth), wrap(list)], onError)", ()),
        ("route({ GET: wrap(list) }, onError)", ()),
        ("wrap({ window: 60, strict: true }, list)", ("list",)),
        ("wrap((req, res) => list(req))", ()),
        ("wrap(func(c echo.Context) error { return nil }, list)", ()),
        # What answers is the last call, which this does not read.
        ("wrap(list).then(send)", ()),
        ("make(list)(users)", ()),
    ],
)
def test_the_names_a_wrapper_is_given(code: str, names: tuple[str, ...]) -> None:
    assert wrapped_names(code) == names


@pytest.mark.parametrize(
    ("handler", "found"),
    [
        ("wrap(users.list)", ("users.list", "users.js::list")),
        ("log(wrap(users.list))", ("users.list", "users.js::list")),
        # Two functions: which one answers is not said.
        ("compose(users.auth, users.list)", None),
        # A name from a package may be the handler.
        ("compose(users.auth, pkg.list)", None),
        # Given a model, a call makes the handler: neither is what the other form wraps.
        ("factory.getAll(Tour)", None),
        ("factory.getAll(users.Tour)", None),
        # Given nothing, the function that makes the handler holds its code.
        ("users.make()", ("users.make", "users.js::make")),
        ("wrap(users.make())", ("users.make", "users.js::make")),
        # One that returns no function made something else, and one that calls `next()`
        # leaves the answer to what comes after it.
        ("wrap(users.connect())", None),
        ("wrap(users.auth)", None),
        # Neither a handler nor a wrapper of one: options read from the request.
        ("graph(users.options)", None),
        ("wrap(users.show)", ("users.show", "users.js::show")),
        ("wrap(users.bare)", ("users.bare", "users.js::bare")),
        ("wrap(users.ids)", None),
        # Called for a failed request only.
        ("route({ list }, users.fail)", None),
        ("express.static('public')", None),
    ],
)
def test_a_wrapped_node_handler(
    tmp_path: Path, handler: str, found: tuple[str, str] | None
) -> None:
    app = "import express from 'express';\nimport pkg from 'pkg';\nimport * as users from './users';\n"
    app += "import * as factory from './factory';\nconst Tour = users.model('x');\n"
    files = {
        "app.js": f"{app}const app = express();\napp.get('/x', {handler});\n",
        "users.js": "export function list(req, res) {}\nexport function auth(req, res, next) { next(); }\n"
        "export function connect() { return new Db(); }\n"
        "export function options(req) { return {}; }\n"
        "export const bare = async ctx => { ctx.body = 1; };\n"
        "export const ids = rows => rows.map(c => c.id);\n"
        "export function fail(err, req, res, next) {}\n"
        "export async function show(ctx) { /* never calls next() */ }\n"
        "export function make() { return (req, res) => {}; }\nexport class Tour {}\n",
        "factory.js": "export const getAll = (Model) => (req, res) => {};\n",
    }
    route = _routes(tmp_path, files)["/x"]
    if found is None:
        assert (route.meta.get("handler"), route.symbol_id) == (None, None)
    else:
        assert (route.meta["handler"], route.symbol_id) == found
        assert HANDLER_WRAPS_KEY not in route.meta


def test_a_wrapped_go_handler(tmp_path: Path) -> None:
    files = {
        "go.mod": "module x\n",
        "auth/auth.go": 'package auth\n\nconst (\n\tRead = Scope("read")\n)\n\nvar Strict = true\n\nfunc Check(c any) {}\n',
        "a.go": 'package main\n\nimport (\n\t"github.com/gin-gonic/gin"\n\t"x/auth"\n)\n\n'
        "type App struct{}\n\nfunc (a *App) List(c *gin.Context) {}\n\n"
        "func (a *App) Login() gin.HandlerFunc { return nil }\n\n"
        "func (a *App) Store() *Store { return nil }\n\nfunc trim(s string) string { return s }\n\n"
        "func routes(a *App, r *gin.Engine) {\n"
        '\tr.GET("/one", a.page(pm(a.List, auth.Read, auth.Strict)))\n'
        '\tr.GET("/two", pm(a.List, auth.Check))\n\tr.GET("/three", a.Login())\n'
        '\tr.GET("/four", pm(a.Store()))\n\tr.GET("/five", serve("x", trim))\n'
        '\tr.GET("/six", a.Login(), later)\n\tr.GET("/seven", a.Login(), a.List)\n}\n',
    }
    routes = _routes(tmp_path, files)
    # A constant is not the handler, so the other name is. Two functions settle nothing.
    assert routes["/one"].symbol_id == "a.go::App::List"
    assert (routes["/two"].symbol_id, routes["/two"].meta[HANDLER_WRAPS_KEY]) == (
        None,
        ["a.List", "auth.Check"],
    )
    assert routes["/three"].symbol_id == "a.go::App::Login"
    assert routes["/seven"].symbol_id == "a.go::App::List"
    # A store, a converter and middleware before a handler this cannot find.
    assert {routes[p].symbol_id for p in ("/four", "/five", "/six")} == {None}


@pytest.mark.parametrize(
    "handler",
    [
        "require(Answer, Users)",  # a variable may hold the handler
        "require(Answer, Index)",
        "require(Answer, Page)",
        "keyed(isAdmin)",
        "HasRole()",
        "keyed(currentUser)",
        "ListUsers(getDB)",
        "wrap(ctx.Trim)",  # the receiver is not what it takes
        "Conv()",
        "Middleware()",
        "timed(ListItems)",  # every service method takes a context
        "timed(loadContext)",
        "timed(Aliased)",
        "wrap(Answer).Handle",  # what is called last is not read
    ],
)
def test_a_go_function_that_is_no_handler(tmp_path: Path, handler: str) -> None:
    files = {
        "go.mod": "module x\n",
        "a.go": 'package main\n\nimport (\n\tstdctx "context"\n\t"net/http"\n)\n\ntype Context struct{}\n\n'
        "func (c *Context) Trim(s string) string { return s }\n\n"
        "var Users = http.HandlerFunc(nil)\n\n"
        'var Index = serve("index.html")\n\nvar (\n\tPage = serve("page.html")\n)\n\n'
        "func Answer(w http.ResponseWriter, r *http.Request) error { return nil }\n\n"
        "func HasRole() func(*http.Request) bool { return nil }\n\n"
        "func isAdmin(r *http.Request) bool { return true }\n\n"
        'func currentUser(r *http.Request) string { return "" }\n\n'
        "func getDB(r *http.Request) *DB { return nil }\n\n"
        "func Conv() func(string) string { return nil }\n\n"
        "func ListItems(ctx context.Context) ([]Item, error) { return nil, nil }\n\n"
        "func Aliased(ctx stdctx.Context) error { return nil }\n\n"
        "func loadContext(id string) error { return nil }\n\n"
        "func Middleware() func(http.Handler) http.Handler { return nil }\n\n"
        "func routes(mux *http.ServeMux, ctx *Context) {\n"
        f'\tmux.Handle("/x", {handler})\n}}\n',
    }
    assert [r.symbol_id for r in _routes(tmp_path, files).values()] == [None]


@pytest.mark.parametrize(
    ("router", "verb", "arguments", "handler"),
    [
        ("gin-gonic/gin", "GET", "a.Require, a.List", "List"),
        ("gin-gonic/gin", "GET", 'a.Require,\n\t\ta.Log("x, y"),\n\t\ta.List,\n\t', "List"),
        ("gin-gonic/gin", "POST", "a.Require, wrap(a.List)", "List"),
        ("gin-gonic/gin", "GET", "a.Require, func(c *gin.Context) {}", None),
        ("cloudwego/hertz/pkg/route", "GET", "a.Require, a.List", "List"),
        ("cloudwego/hertz/pkg/route", "GET", "wrap(a.Show)", "Show"),
        ("cloudwego/hertz/pkg/route", "GET", "a.Make()", "Make"),
        ("gofiber/fiber/v2", "Get", "a.Require, a.List", "List"),
        pytest.param(
            "gin-gonic/gin",
            "GET",
            "a.Require, func(c *gin.Context) {" + "x()\n" * 15_000 + "}",
            None,
            id="too long to find its end",
        ),
        # echo takes the handler first.
        ("labstack/echo/v4", "GET", "a.List, a.Require", "List"),
        ("labstack/echo/v4", "GET", "wrap(a.List), a.Require", "List"),
        ("labstack/echo/v4", "GET", "a.List", "List"),
        # Which order this router has is not known.
        ("other/router", "GET", "a.Require, a.List", None),
    ],
)
def test_a_go_route_given_several_handlers(
    tmp_path: Path, router: str, verb: str, arguments: str, handler: str | None
) -> None:
    files = {
        "go.mod": "module x\n",
        "a.go": f'package main\n\nimport "github.com/{router}"\n\ntype App struct{{}}\n\n'
        "func (a *App) Require(c *gin.Context) {}\n\nfunc (a *App) List(c *gin.Context) {}\n\n"
        "func (a *App) Show(ctx context.Context, c *app.RequestContext) {}\n\n"
        "func (a *App) Make() func(ctx context.Context, c *app.RequestContext) { return nil }\n\n"
        "func routes(a *App) {\n\tr := fiber.New()\n"
        f'\tr.{verb}("/x", {arguments})\n}}\n',
    }
    found = _routes(tmp_path, files)["/x"].symbol_id
    assert found == (handler and f"a.go::App::{handler}")
