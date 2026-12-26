"""One recognition of a framework's routes, two consumers.

``ingestion.framework_edges`` and ``workspace.extractors.http`` each used to
match ASP.NET's ``.MapGet(...)``, Express's ``router.get(...)``, gin's
``r.GET(...)``, Laravel's ``Route::get(...)`` and axum's ``.route(...)`` with
their own regex, so a fix landed on one side only. The claims under test are
that both now read the same match, that neither consumer's output collapsed into
the other's, and that the shapes neither copy handled — ``MapGroup`` prefixes, a
multi-line axum route, Laravel's third handler spelling — now work.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import networkx as nx
import pytest

from repowise.core.ingestion.framework_edges import add_framework_edges
from repowise.core.ingestion.framework_routes import (
    HTTP_METHODS,
    actix_routes,
    aspnet_groups,
    aspnet_routes,
    axum_routes,
    express_route_chains,
    express_routes,
    go_groups,
    go_routes,
    laravel_routes,
)
from repowise.core.ingestion.models import FileInfo, Symbol
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.context import ResolverContext
from repowise.core.workspace.contracts import bind_symbol_ids
from repowise.core.workspace.extractors.http import HttpExtractor
from repowise.core.workspace.extractors.http.mounts import group_prefixes

from ._repo_index import make_repo_index

# A minimal API written the way the shapes actually co-occur: a nested MapGroup
# chain, a handler named by type and method, and an inline lambda that names
# nothing. Both consumers below read this one text.
PROGRAM_CS = """\
using Microsoft.AspNetCore.Builder;

var app = WebApplication.Create(args);

var api = app.MapGroup("/api");
var orders = api.MapGroup(@"/orders");

orders.MapGet("/{id}", OrderHandlers.GetOrder);
orders.MapPost("", OrderHandlers.CreateOrder);
app.MapDelete($"/tenants/{tenant}/cache", () => Results.NoContent());
app.MapControllers();
"""

HANDLERS_CS = """\
namespace Acme.Api;

public static class OrderHandlers
{
    public static IResult GetOrder(int id) => Results.Ok(id);
    public static IResult CreateOrder(OrderRequest body) => Results.Ok();
}
"""


# ---------------------------------------------------------------------------
# The shared recognition
# ---------------------------------------------------------------------------


class TestAspNetRecognition:
    def test_every_map_shape_is_matched_once(self) -> None:
        routes = list(aspnet_routes(PROGRAM_CS))
        assert [(r.verb, r.path, r.receiver, r.handler) for r in routes] == [
            ("GET", "/{id}", "orders", "OrderHandlers.GetOrder"),
            ("POST", "", "orders", "OrderHandlers.CreateOrder"),
            ("DELETE", "/tenants/{tenant}/cache", "app", None),
        ]

    def test_map_controllers_is_not_a_route(self) -> None:
        # `Map(Get|Post|...)` must not swallow the discovery anchor.
        assert not list(aspnet_routes("app.MapControllers();"))

    def test_verbatim_and_interpolated_paths_are_read(self) -> None:
        # Neither Map matcher this replaced handled either prefix; the handling
        # comes from the C# consumer dialect, which did.
        paths = [r.path for r in aspnet_routes('a.MapGet(@"/v", H); a.MapPut($"/w", H);')]
        assert paths == ["/v", "/w"]

    def test_groups_carry_their_parent(self) -> None:
        assert [(g.var, g.parent, g.prefix) for g in aspnet_groups(PROGRAM_CS)] == [
            ("api", "app", "/api"),
            ("orders", "api", "/orders"),
        ]


class TestExpressRecognition:
    def test_receiver_verb_and_path(self) -> None:
        routes = list(express_routes("router.get('/api/users', auth, listUsers);"))
        assert [(r.verb, r.path, r.receiver) for r in routes] == [
            ("GET", "/api/users", "router")
        ]

    def test_middleware_verbs_are_yielded_but_are_not_http_methods(self) -> None:
        # The graph consumer scans `use`/`all` for handler functions; the
        # contract consumer drops them against HTTP_METHODS.
        verbs = {r.verb for r in express_routes("app.use('/api', router); app.all('/x', h);")}
        assert verbs == {"USE", "ALL"}
        assert not verbs & HTTP_METHODS

    def test_a_decorator_is_not_a_route(self) -> None:
        assert not list(express_routes("@app.get('/items')"))

    def test_a_call_with_no_path_still_reports_its_paren(self) -> None:
        (route,) = list(express_routes("app.use(router);"))
        assert route.path is None
        assert route.paren_offset == len("app.use")

    def test_single_arg_setting_get_calls_are_skipped(self) -> None:
        src = (
            "var fn = app.get('etag fn');\n"
            "var env = app.get('env');\n"
            "var trailing = app.get('env',);\n"
            "if (app.get('trust proxy fn')(addr)) {}\n"
            "app.get('/users/:id', show);\n"
            "router.get('*', fallback);\n"
            "app.get(':id', show);\n"
            "app.get('items', listItems);\n"
        )
        routes = [(r.verb, r.path) for r in express_routes(src)]
        assert routes == [
            ("GET", "/users/:id"),
            ("GET", "*"),
            ("GET", ":id"),
            ("GET", "items"),
        ]


class TestExpressRouteChains:
    def test_each_chained_verb_is_a_route_on_its_own_line(self) -> None:
        src = (
            "router\n"
            "  .route('/')\n"
            "  .post(auth('manageUsers'), validate(v.createUser), userController.createUser)\n"
            "  .get(auth('getUsers'), userController.getUsers);\n"
        )
        routes = list(express_route_chains(src))
        assert [(r.verb, r.path, r.receiver) for r in routes] == [
            ("POST", "/", "router"),
            ("GET", "/", "router"),
        ]
        # The offset and paren are the verb call's, not the `route(` head's.
        assert [src[r.offset : r.paren_offset] for r in routes] == [".post", ".get"]
        assert not list(express_routes(src))

    def test_other_links_are_stepped_over_and_all_is_not_an_http_method(self) -> None:
        src = "app.route('/book').all(mw).get(list).put(update)"
        verbs = [r.verb for r in express_route_chains(src)]
        assert verbs == ["ALL", "GET", "PUT"]
        assert "ALL" not in HTTP_METHODS

    def test_a_mount_or_an_options_object_is_not_a_chain(self) -> None:
        # Hono's `app.route('/x', sub)` mounts; Fastify's `route({...})` is one route object.
        src = "app.route('/x', sub).get(h);\nfastify.route({ method: 'GET', url: '/y' });"
        assert not list(express_route_chains(src))

    def test_the_chain_stops_at_an_unbalanced_call(self) -> None:
        assert [r.verb for r in express_route_chains("router.route('/a').get(h).post(")] == ["GET"]


# ---------------------------------------------------------------------------
# Consumer 1 — graph edges
# ---------------------------------------------------------------------------


def _parse_repo(repo: Path, glob: str, language: str) -> dict[str, Any]:
    parser = ASTParser()
    out: dict[str, Any] = {}
    for src in repo.rglob(glob):
        rel = src.resolve().relative_to(repo.resolve()).as_posix()
        fi = FileInfo(
            path=rel,
            abs_path=str(src.resolve()),
            language=language,
            size_bytes=src.stat().st_size,
            git_hash="",
            last_modified=datetime.now(),
            is_test=False,
            is_config=False,
            is_api_contract=False,
            is_entry_point=rel.endswith("Program.cs"),
        )
        out[rel] = parser.parse_file(fi, src.read_bytes())
    return out


def _parsed(repo: Path) -> dict[str, Any]:
    return _parse_repo(repo, "*.cs", "csharp")


def _graph_edges(repo: Path, parsed: dict[str, Any], stack: list[str]) -> nx.DiGraph:
    graph = nx.DiGraph()
    for path in parsed:
        graph.add_node(path)
    ctx = ResolverContext(
        path_set=set(parsed),
        stem_map={Path(p).stem.lower(): [p] for p in parsed},
        graph=graph,
        repo_path=repo,
    )
    add_framework_edges(graph, parsed, ctx, stack)
    return graph


def _providers(repo: Path) -> dict[str, Any]:
    return {
        c.contract_id: c
        for c in HttpExtractor().extract(repo, "api")
        if c.role == "provider"
    }


class TestGraphConsumer:
    def test_minimal_api_handler_links_the_entry_point_to_its_file(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "Program.cs").write_text(PROGRAM_CS, encoding="utf-8")
        (tmp_path / "OrderHandlers.cs").write_text(HANDLERS_CS, encoding="utf-8")
        parsed = _parsed(tmp_path)
        graph = nx.DiGraph()
        for path in parsed:
            graph.add_node(path)
        ctx = ResolverContext(
            path_set=set(parsed),
            stem_map={Path(p).stem.lower(): [p] for p in parsed},
            graph=graph,
            repo_path=tmp_path,
        )
        add_framework_edges(graph, parsed, ctx, ["aspnet"])
        assert graph.has_edge("Program.cs", "OrderHandlers.cs")


# ---------------------------------------------------------------------------
# Consumer 2 — HTTP contracts
# ---------------------------------------------------------------------------


class TestContractConsumer:
    def _extract(self, tmp_path: Path) -> dict[str, Any]:
        (tmp_path / "Program.cs").write_text(PROGRAM_CS, encoding="utf-8")
        return {
            c.contract_id: c
            for c in HttpExtractor().extract(tmp_path, "api")
            if c.role == "provider"
        }

    def test_map_group_prefixes_are_stitched(self, tmp_path: Path) -> None:
        ids = set(self._extract(tmp_path))
        # Without MapGroup these were "/{param}" and an empty path, which the
        # builder drops entirely.
        assert "http::GET::/api/orders/{param}" in ids
        assert "http::POST::/api/orders" in ids

    def test_an_ungrouped_route_keeps_its_literal_path(self, tmp_path: Path) -> None:
        assert "http::DELETE::/tenants/{param}/cache" in self._extract(tmp_path)

    def test_the_handler_is_recorded_for_binding(self, tmp_path: Path) -> None:
        contract = self._extract(tmp_path)["http::GET::/api/orders/{param}"]
        assert contract.meta["handler"] == "OrderHandlers.GetOrder"

    def test_a_lambda_parameter_is_not_a_handler(self, tmp_path: Path) -> None:
        # `async ctx =>` used to yield handler="async", which the graph side only
        # failed to resolve but the contract side would persist and bind by.
        (tmp_path / "Program.cs").write_text(
            'app.MapPut("/z", async ctx => await Do(ctx));\n'
            'app.MapPatch("/y", ctx => Handle(ctx));\n'
            'app.MapGet("/x", Handlers.Get);\n',
            encoding="utf-8",
        )
        handlers = {
            c.contract_id: c.meta.get("handler")
            for c in HttpExtractor().extract(tmp_path, "api")
            if c.role == "provider"
        }
        assert handlers == {
            "http::PUT::/z": None,
            "http::PATCH::/y": None,
            "http::GET::/x": "Handlers.Get",
        }

    def test_a_single_quoted_path_is_still_read(self, tmp_path: Path) -> None:
        # Not valid C#, but both matchers this replaced accepted it, and the
        # gate for this phase is that no framework loses a contract.
        (tmp_path / "Program.cs").write_text("app.MapGet('/legacy', H);\n", encoding="utf-8")
        ids = {c.contract_id for c in HttpExtractor().extract(tmp_path, "api")}
        assert "http::GET::/legacy" in ids


# ---------------------------------------------------------------------------
# What the handler buys: identity
# ---------------------------------------------------------------------------


async def _index_of_repo(tmp_path: Path, glob: str, language: str) -> Any:
    """Open an index over the rows real ingestion produces for the fixtures.

    The symbol ids are never written by hand. C# ingestion mints
    ``OrderHandlers.cs::OrderHandlers::GetOrder`` — class-qualified, not the
    ``<file>::<name>`` shape a fixture would guess — and `Program.cs` is
    top-level statements, so it yields no symbols at all.
    """
    parsed = _parse_repo(tmp_path, glob, language)
    by_file: dict[str, list[Symbol]] = {}
    for rel, pf in parsed.items():
        for sym in pf.symbols:
            sym.file_path = rel
        by_file[rel] = list(pf.symbols)
    return await make_repo_index(tmp_path, by_file, alias="api")


class TestHandlerBinding:
    async def test_a_route_binds_to_its_handler_not_its_registration(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "Program.cs").write_text(PROGRAM_CS, encoding="utf-8")
        (tmp_path / "OrderHandlers.cs").write_text(HANDLERS_CS, encoding="utf-8")
        contracts = [
            c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
        ]
        index = await _index_of_repo(tmp_path, "*.cs", "csharp")
        try:
            # The expected ids come from the parse, not from this file.
            expected = {
                s.name: s.symbol_id
                for s in index.symbols_for_file("OrderHandlers.cs")
                if s.kind == "method"
            }
            assert set(expected) == {"GetOrder", "CreateOrder"}
            bind_symbol_ids(contracts, index)
        finally:
            await index.close()
        bound = {c.contract_id: c.symbol_id for c in contracts}
        assert bound["http::GET::/api/orders/{param}"] == expected["GetOrder"]
        assert bound["http::POST::/api/orders"] == expected["CreateOrder"]
        # The lambda route names no handler and Program.cs has no symbols to fall
        # back to, so it stays unbound — as it did before this change.
        assert bound["http::DELETE::/tenants/{param}/cache"] is None

    async def test_an_ambiguous_handler_is_refused_end_to_end(self, tmp_path: Path) -> None:
        (tmp_path / "Program.cs").write_text(
            'app.MapGet("/a", Handle);\napp.MapGet("/b", Two.Handle);\n', encoding="utf-8"
        )
        for name in ("One", "Two"):
            (tmp_path / f"{name}.cs").write_text(
                f"public static class {name}\n{{\n"
                "    public static IResult Handle() => Results.Ok();\n}\n",
                encoding="utf-8",
            )
        contracts = [
            c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
        ]
        index = await _index_of_repo(tmp_path, "*.cs", "csharp")
        try:
            bind_symbol_ids(contracts, index)
            two = index.symbol_named("Two.Handle")
            one = index.symbol_named("One.Handle")
        finally:
            await index.close()
        # Both really are in the index, so the refusal below is not vacuous.
        assert one is not None and two is not None and one.symbol_id != two.symbol_id
        bound = {c.contract_id: c.symbol_id for c in contracts}
        # Bare `Handle` names two symbols, so it binds to neither.
        assert bound["http::GET::/a"] is None
        # `Two.Handle` carries the qualifier that settles it.
        assert two is not None
        assert bound["http::GET::/b"] == two.symbol_id


# ===========================================================================
# W5b — go, laravel and axum, the three remaining one-construct duplicates
# ===========================================================================

# A gin router written the way the shapes co-occur: nested groups, a handler
# named bare, one named through a package, and a closure that names nothing.
ROUTES_GO = """\
package main

import "github.com/gin-gonic/gin"

func Setup(r *gin.Engine) {
	api := r.Group("/api")
	v1 := api.Group("/v1")
	v1.GET("/orders/:id", GetOrder)
	v1.POST("/orders", CreateOrder)
	r.GET("/ping", func(c *gin.Context) { c.String(200, "pong") })
	r.HandleFunc("/health", Health)
	r.Any("/catchall", CatchAll)
}
"""

HANDLERS_GO = """\
package main

import "github.com/gin-gonic/gin"

func GetOrder(c *gin.Context)  {}
func CreateOrder(c *gin.Context) {}
func Health(c *gin.Context)    {}
func CatchAll(c *gin.Context)  {}
"""

ROUTES_PHP = """\
<?php

Route::get('/orders/{id}', [OrderController::class, 'show']);
Route::post('/orders', 'OrderController@store');
Route::resource('photos', PhotoController::class);
Route::get('/ping', function () { return 'pong'; });
"""

MAIN_RS = """\
use axum::{routing::get, Router};

pub fn app() -> Router {
    Router::new()
        .route("/orders", get(list_orders).post(create_order))
        .route(
            "/orders/:id",
            get(show_order).delete(remove_order),
        )
        .route("/ping", get(|| async { "pong" }))
}
"""

# Split across two files so "links every chained handler" is a claim a single
# resolved handler cannot satisfy.
COLLECTION_RS = """\
pub async fn list_orders() {}
pub async fn create_order() {}
"""

ITEM_RS = """\
pub async fn show_order() {}
pub async fn remove_order() {}
"""


class TestGoRecognition:
    def test_receiver_verb_path_and_handler(self) -> None:
        routes = [(r.verb, r.path, r.receiver, r.handler) for r in go_routes(ROUTES_GO)]
        assert routes == [
            ("GET", "/orders/:id", "v1", "GetOrder"),
            ("POST", "/orders", "v1", "CreateOrder"),
            ("GET", "/ping", "r", None),
            ("HANDLEFUNC", "/health", "r", "Health"),
            ("ANY", "/catchall", "r", "CatchAll"),
        ]

    def test_a_closure_or_anonymous_struct_is_not_a_handler(self) -> None:
        # Excluding the two keywords that can open one is what stops the tokens
        # `func` and `struct` being read as handler names.
        assert [r.handler for r in go_routes('r.GET("/x", func(c *gin.Context) {})')] == [
            None
        ]
        assert [r.handler for r in go_routes('mux.Handle("/y", struct{}{})')] == [None]

    def test_a_wrapped_handler_is_kept_but_flagged(self) -> None:
        # Middleware wrappers are the dominant real shape in mattermost/grafana.
        # The graph consumer wants the edge; the contract consumer must not bind
        # a route to its middleware.
        (route,) = list(go_routes('r.GET("/x", api.RequireSession(handleUser))'))
        assert (route.handler, route.handler_call) == ("api.RequireSession", True)
        (plain,) = list(go_routes('r.GET("/y", handleUser)'))
        assert (plain.handler, plain.handler_call) == ("handleUser", False)

    def test_groups_carry_their_parent(self) -> None:
        assert [(g.var, g.parent, g.prefix) for g in go_groups(ROUTES_GO)] == [
            ("api", "r", "/api"),
            ("v1", "api", "/v1"),
        ]


class TestLaravelRecognition:
    def test_all_three_handler_spellings(self) -> None:
        routes = [
            (r.verb, r.path, r.handler)
            for r in laravel_routes(ROUTES_PHP)
            if "photos" not in (r.path or "")
        ]
        assert routes == [
            ("GET", "/orders/{id}", "OrderController"),
            ("POST", "/orders", "OrderController"),
            ("GET", "/ping", None),
        ]

    def test_a_namespaced_controller_keeps_its_namespace(self) -> None:
        (route,) = list(
            laravel_routes(r"Route::get('/x', [App\Http\Controllers\Orders::class, 'i']);")
        )
        assert route.handler == r"App\Http\Controllers\Orders"

    def test_a_concatenated_path_with_a_call_in_it(self) -> None:
        # Real monica route: scanning to the next `)` stops inside `config(`, and
        # scanning to the next `,` runs past the call. Only the balanced argument
        # span reads both parts.
        (route,) = list(
            laravel_routes(
                "Route::post(\n    '/telegram/webhook/'.config('x.webhook'),\n"
                "    [TelegramWebhookController::class, 'store']\n);"
            )
        )
        assert (route.path, route.handler) == (
            "/telegram/webhook/",
            "TelegramWebhookController",
        )

    def test_a_chained_name_call_is_outside_the_arguments(self) -> None:
        (route,) = list(
            laravel_routes("Route::get('/x', [C::class, 'i'])->name('login.provider');")
        )
        assert (route.path, route.handler) == ("/x", "C")

    def test_a_non_literal_path_still_yields_its_handler(self) -> None:
        # The graph regexes matched `[^,]*` here; requiring a literal would have
        # dropped the edge.
        (route,) = list(laravel_routes("Route::put($uri, [EditController::class, 'e']);"))
        assert (route.path, route.handler) == (None, "EditController")

    def test_a_resource_expands_to_its_routes_with_its_controller(self) -> None:
        photos = [
            (r.verb, r.path, r.handler)
            for r in laravel_routes(ROUTES_PHP)
            if "photos" in (r.path or "")
        ]
        assert photos == [
            ("GET", "/photos", "PhotoController"),
            ("GET", "/photos/create", "PhotoController"),
            ("POST", "/photos", "PhotoController"),
            ("GET", "/photos/{photo}", "PhotoController"),
            ("GET", "/photos/{photo}/edit", "PhotoController"),
            ("PUT", "/photos/{photo}", "PhotoController"),
            ("PATCH", "/photos/{photo}", "PhotoController"),
            ("DELETE", "/photos/{photo}", "PhotoController"),
        ]


class TestAxumRecognition:
    def test_chained_verbs_share_one_path_and_offset(self) -> None:
        routes = [(r.verb, r.path, r.handler, r.offset) for r in axum_routes(MAIN_RS)]
        assert [(v, p, h) for v, p, h, _ in routes] == [
            ("GET", "/orders", "list_orders"),
            ("POST", "/orders", "create_order"),
            ("GET", "/orders/:id", "show_order"),
            ("DELETE", "/orders/:id", "remove_order"),
            ("GET", "/ping", None),
        ]
        # The two verbs of one call site report the same registration offset.
        assert routes[0][3] == routes[1][3]
        assert routes[2][3] == routes[3][3]

    def test_a_multi_line_route_is_read(self) -> None:
        # The contract matcher this replaced scanned only to end of line, so the
        # verbs of a wrapped `.route(` were invisible to it.
        verbs = [r.verb for r in axum_routes(MAIN_RS) if r.path == "/orders/:id"]
        assert verbs == ["GET", "DELETE"]

    def test_on_names_no_literal_verb(self) -> None:
        (route,) = list(axum_routes('.route("/x", on(MethodFilter::GET, custom))'))
        assert (route.verb, route.handler) == ("ON", None)

    def test_a_lifetime_does_not_open_a_string(self) -> None:
        # `'` is a Rust lifetime; a quote-aware paren scan would swallow the file.
        src = '.route("/x", get(handler::<\'a>))\n.route("/y", post(other))'
        assert [r.path for r in axum_routes(src)] == ["/x", "/y"]

    @pytest.mark.parametrize(
        "handler", ["graphql::<R>", "graphql::<Vec<R>, S>", "\n    graphql,\n"]
    )
    def test_a_generic_or_wrapped_handler_is_named(self, handler: str) -> None:
        (route,) = axum_routes(f'.route("/x", post({handler}))')
        assert route.handler == "graphql"


class TestActixRecognition:
    @pytest.mark.parametrize(
        ("builder", "expected"),
        [
            ("web::get().to(list)", ("GET", "list")),
            ("post().to(users::create)", ("POST", "users::create")),
            ('web::get().guard(guard::Header("a", "b")).to(list)', ("GET", "list")),
            ("\n    web::delete()\n        .to(\n            remove,\n        ),\n", ("DELETE", "remove")),
            ("web::get().to(|| async { ok(v.to(x)) })", ("GET", None)),
        ],
    )
    def test_the_builder_names_its_handler(
        self, builder: str, expected: tuple[str, str | None]
    ) -> None:
        src = f'.route("/x", {builder})'
        assert [(r.verb, r.handler) for r in actix_routes(src)] == [expected]
        assert list(axum_routes(src)) == []

    def test_an_axum_route_is_not_actix(self) -> None:
        assert list(actix_routes(MAIN_RS)) == []


class TestGoConsumers:
    def _write(self, tmp_path: Path) -> None:
        (tmp_path / "routes.go").write_text(ROUTES_GO, encoding="utf-8")
        (tmp_path / "handlers.go").write_text(HANDLERS_GO, encoding="utf-8")

    def test_graph_links_the_router_to_its_handler_file(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        graph = _graph_edges(tmp_path, _parse_repo(tmp_path, "*.go", "go"), ["gin"])
        assert graph.has_edge("routes.go", "handlers.go")

    def test_contracts_keep_their_group_prefixes(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        ids = set(_providers(tmp_path))
        assert "http::GET::/api/v1/orders/{param}" in ids
        assert "http::POST::/api/v1/orders" in ids

    def test_handlefunc_records_no_verb_and_any_records_nothing(
        self, tmp_path: Path
    ) -> None:
        self._write(tmp_path)
        ids = set(_providers(tmp_path))
        assert "http::*::/health" in ids
        # gin's `Any` reaches the graph consumer but is not an HTTP method.
        assert not [i for i in ids if "catchall" in i]

    async def test_a_route_binds_to_its_handler(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        contracts = [
            c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
        ]
        index = await _index_of_repo(tmp_path, "*.go", "go")
        try:
            expected = {
                s.name: s.symbol_id for s in index.symbols_for_file("handlers.go")
            }
            assert "GetOrder" in expected
            bind_symbol_ids(contracts, index)
        finally:
            await index.close()
        bound = {c.contract_id: c.symbol_id for c in contracts}
        assert bound["http::GET::/api/v1/orders/{param}"] == expected["GetOrder"]


class TestLaravelConsumers:
    def _write(self, tmp_path: Path) -> None:
        (tmp_path / "routes").mkdir()
        (tmp_path / "routes" / "api.php").write_text(ROUTES_PHP, encoding="utf-8")
        controllers = tmp_path / "app" / "Http" / "Controllers"
        controllers.mkdir(parents=True)
        for name in ("OrderController", "PhotoController"):
            (controllers / f"{name}.php").write_text(
                f"<?php\nclass {name} {{ public function show() {{}} }}\n", encoding="utf-8"
            )

    def test_graph_links_the_route_file_to_every_controller(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        graph = _graph_edges(tmp_path, _parse_repo(tmp_path, "*.php", "php"), ["laravel"])
        assert graph.has_edge("routes/api.php", "app/Http/Controllers/OrderController.php")
        # The bare `Controller::class` of a resource route is a third spelling
        # that the one shared alternation now covers.
        assert graph.has_edge("routes/api.php", "app/Http/Controllers/PhotoController.php")

    def test_contracts_are_served_under_api_with_resources_expanded(
        self, tmp_path: Path
    ) -> None:
        # routes/api.php is served under /api when nothing declares otherwise.
        self._write(tmp_path)
        assert set(_providers(tmp_path)) == {
            "http::GET::/api/orders/{param}",
            "http::POST::/api/orders",
            "http::GET::/api/ping",
            "http::GET::/api/photos",
            "http::GET::/api/photos/create",
            "http::POST::/api/photos",
            "http::GET::/api/photos/{param}",
            "http::GET::/api/photos/{param}/edit",
            "http::PUT::/api/photos/{param}",
            "http::PATCH::/api/photos/{param}",
            "http::DELETE::/api/photos/{param}",
        }


class TestAxumConsumers:
    def _write(self, tmp_path: Path) -> None:
        (tmp_path / "main.rs").write_text(MAIN_RS, encoding="utf-8")
        (tmp_path / "collection.rs").write_text(COLLECTION_RS, encoding="utf-8")
        (tmp_path / "item.rs").write_text(ITEM_RS, encoding="utf-8")

    def test_graph_links_every_chained_handler(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        graph = _graph_edges(tmp_path, _parse_repo(tmp_path, "*.rs", "rust"), ["axum"])
        # The second verb of each chain was invisible to the regex this replaced,
        # so item.rs is the edge that proves chaining is read.
        assert graph.has_edge("main.rs", "collection.rs")
        assert graph.has_edge("main.rs", "item.rs")

    def test_contracts_are_exactly_the_chained_verbs(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        # Equality, not containment: a nested call inside the method-router
        # argument used to fabricate extra verbs on the same path.
        assert set(_providers(tmp_path)) == {
            "http::GET::/orders",
            "http::POST::/orders",
            "http::GET::/orders/{param}",
            "http::DELETE::/orders/{param}",
            "http::GET::/ping",
        }

    async def test_a_route_binds_to_its_handler(self, tmp_path: Path) -> None:
        self._write(tmp_path)
        contracts = [
            c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
        ]
        index = await _index_of_repo(tmp_path, "*.rs", "rust")
        try:
            expected = {
                s.name: s.symbol_id
                for f in ("collection.rs", "item.rs")
                for s in index.symbols_for_file(f)
            }
            assert {"list_orders", "remove_order"} <= set(expected)
            bind_symbol_ids(contracts, index)
        finally:
            await index.close()
        bound = {c.contract_id: c.symbol_id for c in contracts}
        assert bound["http::GET::/orders"] == expected["list_orders"]
        # The second verb of a chain binds to its own handler, not the first's.
        assert bound["http::DELETE::/orders/{param}"] == expected["remove_order"]


# ===========================================================================
# Shapes the W5b review found: everything below failed before it was fixed.
# ===========================================================================


class TestCommentsInsideARouteCall:
    def test_an_apostrophe_in_a_php_comment_does_not_eat_the_route(self) -> None:
        # `// won't work` opened a string that never closed, so the paren scan
        # failed and the whole route — contract and edge — was dropped.
        (route,) = list(
            laravel_routes(
                "Route::post(\n    '/x',\n    // won't work\n"
                "    [XController::class, 'store']\n);"
            )
        )
        assert (route.verb, route.path, route.handler) == ("POST", "/x", "XController")

    def test_a_hash_comment_is_a_comment_but_an_attribute_is_not(self) -> None:
        (route,) = list(
            laravel_routes("Route::get(\n  '/y',  # it's fine\n  [C::class, 'i']\n);")
        )
        assert route.handler == "C"
        # PHP 8 `#[...]` is an attribute; treating it as a comment would swallow
        # the argument list.
        (attr,) = list(laravel_routes("Route::get('/z', #[Pure] [C::class, 'i']);"))
        assert attr.handler == "C"

    def test_an_unbalanced_paren_in_a_rust_comment_does_not_eat_the_route(self) -> None:
        routes = list(
            axum_routes(
                '.route(\n    "/orders",\n    // see issue (123\n'
                "    get(list_orders),\n)\n"
            )
        )
        assert [(r.verb, r.path, r.handler) for r in routes] == [
            ("GET", "/orders", "list_orders")
        ]

    def test_a_stray_close_paren_in_a_comment_does_not_truncate_the_arguments(
        self,
    ) -> None:
        (route,) = list(
            laravel_routes(
                "Route::post(\n    '/webhook',  // closes with )\n"
                "    [HookController::class, 'store']\n);"
            )
        )
        assert route.handler == "HookController"


class TestNestedCallsDoNotInventRoutes:
    def test_a_verb_inside_another_calls_arguments_is_not_a_method_router(
        self,
    ) -> None:
        # `state.options()` used to fabricate an OPTIONS provider on this path,
        # and `cache.head(id)` a HEAD one bound to a symbol named `id`.
        routes = list(
            axum_routes('.route("/x", get(list_items).with_state(state.options()))')
        )
        assert [(r.verb, r.handler) for r in routes] == [("GET", "list_items")]

    def test_a_closure_body_naming_a_verb_yields_one_route(self) -> None:
        routes = list(
            axum_routes('.route("/cfg", get(move || async move { settings.get(&key) }))')
        )
        assert [(r.verb, r.handler) for r in routes] == [("GET", None)]

    def test_chaining_still_reaches_every_top_level_verb(self) -> None:
        # The depth rule must not cost the thing the depth scan was added for.
        routes = list(axum_routes('.route("/x", get(a).post(b).delete(c))'))
        assert [(r.verb, r.handler) for r in routes] == [
            ("GET", "a"),
            ("POST", "b"),
            ("DELETE", "c"),
        ]


class TestTheHandlerIsNotReadFromTheFirstArgument:
    def test_a_class_constant_in_the_path_expression_is_not_a_handler(self) -> None:
        (route,) = list(
            laravel_routes("Route::get(Legacy::class, [OrderController::class, 'show']);")
        )
        assert route.handler == "OrderController"

    def test_an_at_sign_inside_a_translated_path_is_not_a_legacy_handler(self) -> None:
        (route,) = list(
            laravel_routes("Route::get(trans('Contact@us'), [PageController::class, 's']);")
        )
        assert route.handler == "PageController"

    def test_a_call_with_one_argument_names_no_handler(self) -> None:
        (route,) = list(laravel_routes("Route::get('/only');"))
        assert route.handler is None


class TestGoHandlerShapes:
    def test_a_composite_literal_handler_is_kept(self) -> None:
        # `mux.Handle("/x", healthHandler{})` is a net/http idiom; requiring
        # `,` or `)` after the handler dropped its edge.
        (route,) = list(go_routes('mux.Handle("/x", healthHandler{})'))
        assert (route.handler, route.handler_call) == ("healthHandler", False)

    def test_an_index_expression_is_not_a_handler(self) -> None:
        # `mlog.Any("selected_field", lookup.Submission["k"])` is a logging call,
        # not a route; the matcher this replaced captured it.
        assert not [r.handler for r in go_routes('r.GET("/x", handlers[0])') if r.handler]

    def test_an_empty_path_under_a_group_is_still_that_groups_route(self) -> None:
        src = 'api := r.Group("/api")\napi.GET("", Index)\n'
        (route,) = list(go_routes(src))
        assert route.path == ""
        assert group_prefixes(go_groups(src)) == {"api": "/api"}


class TestQualifiedHandlerBinding:
    async def test_a_rust_path_qualified_handler_binds(self, tmp_path: Path) -> None:
        # `symbol_named` split on `.` only, so `handlers::ping` matched nothing
        # and the route silently fell back to binding its router builder.
        (tmp_path / "main.rs").write_text(
            'use axum::{routing::get, Router};\n\n'
            'pub fn app() -> Router {\n'
            '    Router::new().route("/ping", get(handlers::ping))\n}\n',
            encoding="utf-8",
        )
        (tmp_path / "handlers.rs").write_text("pub async fn ping() {}\n", encoding="utf-8")
        contracts = [
            c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"
        ]
        index = await _index_of_repo(tmp_path, "*.rs", "rust")
        try:
            expected = {s.name: s.symbol_id for s in index.symbols_for_file("handlers.rs")}
            assert "ping" in expected
            builder = {s.name for s in index.symbols_for_file("main.rs")}
            bind_symbol_ids(contracts, index)
        finally:
            await index.close()
        bound = {c.contract_id: c.symbol_id for c in contracts}
        # The fallback this used to take is a real symbol, so the assertion below
        # discriminates rather than merely finding something.
        assert "app" in builder
        assert bound["http::GET::/ping"] == expected["ping"]

    async def test_an_actix_route_binds_its_handler_and_a_closure_nothing(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / "main.rs").write_text(
            "use actix_web::{get, web, App};\n\n"
            "pub fn app() -> App {\n"
            '    App::new().route("/ping", web::get().to(ping))\n'
            '        .route("/ok", web::get().to(|| async { "ok" }))\n}\n\n'
            "pub async fn ping() {}\n\n"
            '#[get("/users")]\npub async fn users() {}\n',
            encoding="utf-8",
        )
        contracts = [c for c in HttpExtractor().extract(tmp_path, "api") if c.role == "provider"]
        index = await _index_of_repo(tmp_path, "*.rs", "rust")
        try:
            names = {s.symbol_id: s.name for s in index.symbols_for_file("main.rs")}
            bind_symbol_ids(contracts, index, root=tmp_path)
        finally:
            await index.close()
        assert {c.meta["framework"] for c in contracts} == {"actix"}
        assert {c.meta["path"]: names.get(c.symbol_id) for c in contracts} == {
            "/ping": "ping",
            "/ok": None,
            "/users": "users",
        }


# ---------------------------------------------------------------------------
# Spring
# ---------------------------------------------------------------------------

SPRING_CONTROLLER = """\
/** @GetMapping("/doc") is documentation. */
@RestController
@RequestMapping({"/api", "/v2/"})
public class OwnerController {
    @GetMapping
    public String root() { return "{"; }
    @PostMapping(value = "/b", produces = "text/plain")
    public String b() { char c = '}'; return ""; }
    @RequestMapping(path = {"/c", "/d"}, method = {RequestMethod.GET, RequestMethod.PUT})
    public String c() { return ""; }
    @RequestMapping("/any")
    public String any() { return ""; }
    @DeleteMapping(PATH)
    public void del() {}
}

class Plain {
    @GetMapping("/plain")
    public void plain() {}
}
"""


def test_spring_routes_read_every_argument_shape() -> None:
    from repowise.core.ingestion.framework_routes import (
        spring_class_paths,
        spring_route_prefixes,
        spring_routes,
    )

    class_paths = spring_class_paths(SPRING_CONTROLLER)
    got = [
        (r.verb, r.path, spring_route_prefixes(class_paths, r.offset))
        for r in spring_routes(SPRING_CONTROLLER)
    ]
    prefixes = ("/api", "/v2")
    assert got == [
        ("GET", "", prefixes),
        ("POST", "/b", prefixes),
        ("GET", "/c", prefixes),
        ("GET", "/d", prefixes),
        ("PUT", "/c", prefixes),
        ("PUT", "/d", prefixes),
        ("ALL", "/any", prefixes),
        ("DELETE", None, prefixes),
        # A class after the mapped one does not inherit its prefix.
        ("GET", "/plain", ("",)),
    ]


def test_spring_contracts_compose_each_prefix_and_skip_what_they_cannot_read(
    tmp_path: Path,
) -> None:
    (tmp_path / "OwnerController.java").write_text(SPRING_CONTROLLER)
    (tmp_path / "PetController.kt").write_text(
        '@RestController\n@RequestMapping("/pets")\nclass PetController {\n'
        '    @GetMapping(path = ["/{id}"])\n    fun one(): String = ""\n}\n'
    )
    # A root route, bare or spelled "/", is the one route `GET /`.
    (tmp_path / "Welcome.java").write_text(
        "@RestController\npublic class Welcome {\n"
        "    @GetMapping\n    public String a() { return null; }\n"
        '    @GetMapping("/")\n    public String b() { return null; }\n}\n'
    )
    ids = {
        c.contract_id
        for c in HttpExtractor().extract(tmp_path, "backend")
        if c.role == "provider"
    }
    assert ids == {
        "http::GET::/api",
        "http::GET::/v2",
        "http::POST::/api/b",
        "http::POST::/v2/b",
        "http::GET::/api/c",
        "http::GET::/v2/c",
        "http::GET::/api/d",
        "http::GET::/v2/d",
        "http::PUT::/api/c",
        "http::PUT::/v2/c",
        "http::PUT::/api/d",
        "http::PUT::/v2/d",
        "http::GET::/plain",
        "http::GET::/pets/{param}",
        "http::GET::/",
    }


def test_spring_routes_survive_char_literals_and_raw_strings() -> None:
    from repowise.core.ingestion.framework_routes import spring_routes

    def paths(src: str) -> list[str | None]:
        return [r.path for r in spring_routes(src)]

    # A char literal holding a quote read as a string start masks the rest.
    assert paths("""class A { char c='"'; @GetMapping("/real") void a(){} }""") == ["/real"]
    assert paths(
        """class A { @GetMapping("/real") void a(){ char c='"'; } """
        """@GetMapping("/two") void b(){} }"""
    ) == ["/real", "/two"]
    assert paths(
        r"""class A { char q='\''; char b='\\'; @GetMapping("/esc") void a(){} }"""
    ) == ["/esc"]
    # A mapping quoted in a Java text block or a Kotlin raw string is no route.
    block = '"' * 3
    java = 'class A { String s = BLOCK\n @GetMapping("/no") "x" BLOCK; @GetMapping("/yes") void a(){} }'
    kotlin = 'class A { val s = BLOCK@GetMapping("/no")BLOCK\n @GetMapping("/yes") fun a() = 1 }'
    assert paths(java.replace("BLOCK", block)) == ["/yes"]
    assert paths(kotlin.replace("BLOCK", block)) == ["/yes"]


def _functional_routes(tmp_path: Path, body: str, package: str = "web.servlet.function") -> set[str]:
    (tmp_path / "Routes.java").write_text(
        f"import static org.springframework.{package}.RouterFunctions.route;\n"
        f"class Routes {{\n{body}\n}}\n"
    )
    return {
        c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"
    }


@pytest.mark.parametrize("package", ["web.servlet.function", "web.reactive.function.server"])
def test_spring_functional_routes(tmp_path: Path, package: str) -> None:
    body = """
    RouterFunction<ServerResponse> routes(Handler h) {
        return route().GET("/fn/orders", h::list)
            // .DELETE("/commented", h::gone)
            .POST("/fn/orders", accept(JSON), h::create).build();
    }"""
    assert _functional_routes(tmp_path, body, package) == {
        "http::GET::/fn/orders",
        "http::POST::/fn/orders",
    }


def test_spring_functional_routes_compose_nested_paths(tmp_path: Path) -> None:
    body = """
    Object routes = route()
        .path("/api", b1 -> b1
            .GET("/{id}", h::one)
            .nest(accept(JSON), b2 -> b2.GET(h::list))
            .path("/deep", b2 -> { b2.PUT("/x", h::x); b2.DELETE("/y", h::y); }))
        .path("/sup", () -> route().GET("/s", h::s).build())
        .GET("/after", h::after)
        .build();
    Object nested = RouterFunctions.nest(path("/static"), route().GET("/n", h::n).build());"""
    assert _functional_routes(tmp_path, body) == {
        "http::GET::/api/{param}",
        "http::GET::/api",
        "http::PUT::/api/deep/x",
        "http::DELETE::/api/deep/y",
        "http::GET::/sup/s",
        "http::GET::/after",
        "http::GET::/static/n",
    }


def test_spring_functional_routes_skip_what_they_cannot_read(tmp_path: Path) -> None:
    body = """
    Object routes = route()
        .GET(Paths.ORDERS, h::list)
        .GET(h::anyPath)
        .path(Paths.API, b -> b.GET("/below", h::below))
        .nest(custom(), b -> b.GET("/custom", h::custom))
        .path("/api", this::orders)
        .add(users())
        .build();
    RouterFunction<ServerResponse> orders() { return route().GET("/orders", h::x).build(); }
    RouterFunction<ServerResponse> users() { return route().GET("/users", h::x).build(); }"""
    assert _functional_routes(tmp_path, body) == {"http::GET::/users"}


def test_spring_functional_routes_need_the_spring_import(tmp_path: Path) -> None:
    body = 'Object routes = route().GET("/x", h::x).build();'
    assert _functional_routes(tmp_path, body, "elsewhere") == set()


def test_spring_functional_routes_in_kotlin(tmp_path: Path) -> None:
    (tmp_path / "Routes.kt").write_text(
        "import org.springframework.web.servlet.function.RouterFunctions\n"
        "fun routes() = RouterFunctions.route()\n"
        '    .GET("/a") { ServerResponse.ok().build() }\n'
        '    .path("/api") { b -> b.GET("/b") { ok() } }\n'
        '    .path("/it") { it.POST("/c") { ok() } }\n'
        "    .build()\n"
    )
    got = {c.contract_id for c in HttpExtractor().extract(tmp_path, "svc") if c.role == "provider"}
    assert got == {"http::GET::/a", "http::GET::/api/b", "http::POST::/it/c"}
