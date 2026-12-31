"""Unit tests for Gin/Echo/Chi framework edges (F5)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import networkx as nx
import pytest

from repowise.core.ingestion.framework_edges import add_framework_edges
from repowise.core.ingestion.models import FileInfo, ParsedFile
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.resolvers.context import ResolverContext


def _file_info(rel: str, abs_path: str) -> FileInfo:
    return FileInfo(
        path=rel,
        abs_path=abs_path,
        language="go",
        size_bytes=100,
        git_hash="",
        last_modified=datetime.now(),
        is_test=False,
        is_config=False,
        is_api_contract=False,
        is_entry_point=False,
    )


def _build_parsed(repo: Path) -> dict[str, ParsedFile]:
    parser = ASTParser()
    out: dict[str, ParsedFile] = {}
    for src in repo.rglob("*.go"):
        rel = src.resolve().relative_to(repo.resolve()).as_posix()
        fi = _file_info(rel, str(src.resolve()))
        out[rel] = parser.parse_file(fi, src.read_bytes())
    return out


def _ctx(repo: Path, parsed: dict[str, ParsedFile]) -> ResolverContext:
    path_set = set(parsed.keys())
    stem_map: dict[str, list[str]] = {}
    for p in path_set:
        stem = Path(p).stem.lower()
        stem_map.setdefault(stem, []).append(p)
    return ResolverContext(path_set=path_set, stem_map=stem_map, graph=nx.DiGraph(), repo_path=repo)


class TestGinRoutes:
    def test_pkg_function_handler(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        users_dir = tmp_path / "users"
        users_dir.mkdir()
        (users_dir / "handler.go").write_text(
            'package users\n\nimport "github.com/gin-gonic/gin"\n\nfunc Index(c *gin.Context) {}\n'
        )
        (tmp_path / "main.go").write_text(
            'package main\n\nimport (\n  "github.com/gin-gonic/gin"\n  "example.com/app/users"\n)\n\n'
            "func main() {\n"
            "  r := gin.Default()\n"
            '  r.GET("/users", users.Index)\n'
            "  r.Run()\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["gin"])
        assert graph.has_edge("main.go", "users/handler.go")

    def test_lambda_handler_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "main.go").write_text(
            'package main\n\nimport "github.com/gin-gonic/gin"\n\n'
            "func main() {\n"
            "  r := gin.Default()\n"
            '  r.GET("/ping", func(c *gin.Context) {})\n'
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        # Should not error or crash
        add_framework_edges(graph, parsed, ctx, tech_stack=["gin"])
        # Single file → no inter-file edges to itself
        assert not graph.has_edge("main.go", "main.go")


@pytest.mark.parametrize(
    ("router", "call", "expected"),
    [
        ("gin", "requireUser, listUsers", {"auth.go", "users.go"}),
        ("gin", "requireUser, logRequest, listUsers", {"auth.go", "log.go", "users.go"}),
        ("gin", "auth.Required(), listUsers", {"users.go"}),
        ("gin", 'auth.Required("a,b", logRequest), listUsers', {"users.go"}),
        ("gin", "requireUser, func(c *gin.Context) { listUsers() }", {"auth.go"}),
        ("gin", "func(c *gin.Context) { logRequest() }, listUsers", {"users.go"}),
        ("gin", "missing, listUsers", {"users.go"}),
        ("gin", "requireUser, auth.Required()", {"auth.go"}),
        ("gin", "requireUser, listUsers, func() { logRequest() }", {"auth.go", "users.go"}),
        ("gin", "requireUser, missing", {"auth.go"}),
        ("gin", "requireUser,\n listUsers,\n", {"auth.go", "users.go"}),
        ("fiber", "requireUser, listUsers", {"auth.go", "users.go"}),
        ("echo", "listUsers, requireUser, logRequest", {"users.go", "auth.go", "log.go"}),
    ],
)
def test_go_route_handlers_and_middleware(tmp_path, router, call, expected):
    package, init, verb = {
        "gin": ("github.com/gin-gonic/gin", "gin.Default()", "GET"),
        "fiber": ("github.com/gofiber/fiber/v2", "fiber.New()", "Get"),
        "echo": ("github.com/labstack/echo/v4", "echo.New()", "GET"),
    }[router]
    (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.22\n")
    (tmp_path / "routes.go").write_text(
        f'package main\nimport "{package}"\nfunc routes() {{\n'
        f' r := {init}\n r.{verb}("/users", {call})\n}}\n'
    )
    for path, name in (
        ("auth.go", "requireUser"),
        ("log.go", "logRequest"),
        ("users.go", "listUsers"),
        ("factory.go", "Required"),
    ):
        (tmp_path / path).write_text(f"package main\nfunc {name}() {{}}\n")
    parsed = _build_parsed(tmp_path)
    graph = nx.DiGraph()
    graph.add_nodes_from(parsed)
    add_framework_edges(graph, parsed, _ctx(tmp_path, parsed), tech_stack=[])
    assert set(graph.successors("routes.go")) == expected


class TestNetHTTP:
    def test_handlefunc_pkg_function(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        h = tmp_path / "handlers"
        h.mkdir()
        (h / "users.go").write_text(
            'package handlers\n\nimport "net/http"\n\n'
            "func Index(w http.ResponseWriter, r *http.Request) {}\n"
        )
        (tmp_path / "main.go").write_text(
            'package main\n\nimport (\n  "net/http"\n  "example.com/app/handlers"\n)\n\n'
            "func main() {\n"
            '  http.HandleFunc("/users", handlers.Index)\n'
            '  http.ListenAndServe(":8080", nil)\n'
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        added = add_framework_edges(graph, parsed, ctx, tech_stack=[])
        assert added >= 1
        assert graph.has_edge("main.go", "handlers/users.go")

    def test_mux_handle_local_function(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "routes.go").write_text(
            'package main\n\nimport "net/http"\n\n'
            "func register(mux *http.ServeMux) {\n"
            '  mux.Handle("/health", health)\n'
            "}\n"
        )
        (tmp_path / "health.go").write_text(
            'package main\n\nimport "net/http"\n\n'
            "var health http.Handler\n\n"
            "func HealthHandler(w http.ResponseWriter, r *http.Request) {}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        # Should not crash; `health` is a var, not a function — no false edge.
        add_framework_edges(graph, parsed, ctx, tech_stack=[])


class TestChiFiberGorillaRoutes:
    """The title-case and chained route shapes link their handlers too."""

    def _edges(self, tmp_path: Path, imp: str, body: str) -> nx.DiGraph:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.22\n")
        (tmp_path / "handlers.go").write_text(
            "package main\n\nfunc listOrders() {}\nfunc payment() {}\n"
        )
        (tmp_path / "main.go").write_text(
            f'package main\n\nimport "{imp}"\n\nfunc main() {{\n{body}}}\n'
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        add_framework_edges(graph, parsed, _ctx(tmp_path, parsed), tech_stack=[])
        return graph

    def test_chi_title_case_verb(self, tmp_path: Path) -> None:
        graph = self._edges(
            tmp_path,
            "github.com/go-chi/chi/v5",
            '  r := chi.NewRouter()\n  r.Get("/orders", listOrders)\n',
        )
        assert graph.has_edge("main.go", "handlers.go")

    def test_fiber_title_case_verb(self, tmp_path: Path) -> None:
        graph = self._edges(
            tmp_path,
            "github.com/gofiber/fiber/v2",
            '  app := fiber.New()\n  app.Get("/orders", listOrders)\n',
        )
        assert graph.has_edge("main.go", "handlers.go")

    def test_gorilla_chain(self, tmp_path: Path) -> None:
        graph = self._edges(
            tmp_path,
            "github.com/gorilla/mux",
            '  r := mux.NewRouter()\n  r.Methods("POST").Path("/paymentAuth").HandlerFunc(payment)\n',
        )
        assert graph.has_edge("main.go", "handlers.go")


class TestGoGRPC:
    def test_register_server_to_impl_file(self, tmp_path: Path) -> None:
        (tmp_path / "go.mod").write_text("module example.com/app\n\ngo 1.21\n")
        (tmp_path / "server.go").write_text(
            "package main\n\n"
            "type greeterServer struct{}\n\n"
            'func (s *greeterServer) SayHello() string { return "hi" }\n'
        )
        (tmp_path / "main.go").write_text(
            'package main\n\nimport "google.golang.org/grpc"\n\n'
            "func main() {\n"
            "  s := grpc.NewServer()\n"
            "  RegisterGreeterServer(s, &greeterServer{})\n"
            "}\n"
        )
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        add_framework_edges(graph, parsed, ctx, tech_stack=["grpc"])
        assert graph.has_edge("main.go", "server.go")


class TestGoRouterGate:
    def test_non_router_unaffected(self, tmp_path: Path) -> None:
        (tmp_path / "main.go").write_text("package main\n\nfunc main() {}\n")
        parsed = _build_parsed(tmp_path)
        graph = nx.DiGraph()
        for p in parsed:
            graph.add_node(p)
        ctx = _ctx(tmp_path, parsed)
        count = add_framework_edges(graph, parsed, ctx, tech_stack=[])
        assert count == 0
