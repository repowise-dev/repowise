"""Routes and calls kept between two reads: used again only while everything they rest on stands."""

from __future__ import annotations

import ast
import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import pytest

import repowise.core
from repowise.core.build_units.services import RepoServices
from repowise.core.workspace import repo_contracts, repo_routes
from repowise.core.workspace.contracts import Contract, _run_extractor
from repowise.core.workspace.extractors.base import ScanContext, select_files
from repowise.core.workspace.extractors.http import HttpExtractor, HttpRouteExtractor
from repowise.core.workspace.extractors.http.express import ExpressDialect
from repowise.core.workspace.extractors.http.file_reads import (
    CALL_READS_FILENAME,
    MAP_CALL_READS_FILENAME,
    MAP_ROUTE_READS_FILENAME,
    ROUTE_READS_FILENAME,
    ROUTE_SOURCES,
    CallReads,
    MapCallReads,
    MapRouteReads,
    RouteReads,
    World,
    _Asked,
    _Path,
)
from repowise.core.workspace.extractors.http.flask import FlaskDialect
from repowise.core.workspace.extractors.http.js_clients import JsClientsDialect
from repowise.core.workspace.extractors.http.python_clients import PythonClientsDialect
from repowise.core.workspace.extractors.http.rust_axum import RustAxumDialect
from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

_CORE = Path(repowise.core.__file__).parent
_HTTP = _CORE / "workspace/extractors/http"

_FILES = {
    # FastAPI: the prefix sits in another file, reached through an import.
    "backend/main.py": (
        "from fastapi import FastAPI\nfrom routers import users\n\napp = FastAPI()\n"
        'app.include_router(users.router, prefix="/api")\n'
    ),
    "backend/routers/users.py": (
        "from fastapi import APIRouter\n\nrouter = APIRouter()\n\n\n"
        '@router.get("/users")\ndef list_users():\n    return []\n'
    ),
    # Go: a register function in another package, placed through go.mod.
    "svc/go.mod": "module example.com/svc\n",
    "svc/main.go": (
        'package main\n\nimport (\n\t"example.com/svc/routes"\n\t"github.com/gin-gonic/gin"\n)\n\n'
        'func main() {\n\tr := gin.Default()\n\troutes.Register(r.Group("/v1"))\n}\n'
    ),
    "svc/routes/routes.go": (
        'package routes\n\nimport "github.com/gin-gonic/gin"\n\n'
        'func Register(g *gin.RouterGroup) {\n\tg.GET("/ping", ping)\n}\n'
    ),
    # Rails: a route file drawn from another.
    "config/routes.rb": "Rails.application.routes.draw do\n  draw :admin\nend\n",
    "config/routes/admin.rb": 'get "/admin/stats", to: "stats#show"\n',
    # Express: a router mounted by the module that requires it.
    "web/app.js": (
        "const express = require('express');\nconst shop = require('./shop');\n"
        "const app = express();\napp.use('/shop', shop);\n"
    ),
    "web/shop.js": (
        "const express = require('express');\nconst router = express.Router();\n"
        "router.get('/items', list);\nmodule.exports = router;\n"
    ),
    # Flask: the view's verbs come from a base class the index places.
    "flask_app/base.py": (
        "from flask.views import MethodView\n\n\n"
        'class CrudView(MethodView):\n    def get(self):\n        return ""\n'
    ),
    "flask_app/items.py": (
        "from flask import Blueprint\n\nfrom flask_app.base import CrudView\n\n"
        'bp = Blueprint("items", __name__)\n\n\n'
        'class Items(CrudView):\n    def delete(self):\n        return ""\n\n\n'
        'bp.add_url_rule("/things", view_func=Items.as_view("items"))\n'
    ),
    # NestJS: the bootstrap's prefix and the controller's path are other files' constants,
    # one of them behind a re-export.
    "nest/src/main.ts": (
        "import { NestFactory } from '@nestjs/core';\nimport { API_PREFIX } from './config';\n"
        "const app = await NestFactory.create(AppModule);\napp.setGlobalPrefix(API_PREFIX);\n"
    ),
    "nest/src/config/index.ts": "export * from './prefix';\n",
    "nest/src/config/prefix.ts": "export const API_PREFIX = 'nest';\n",
    "nest/src/cats.controller.ts": (
        "import { Controller, Get } from '@nestjs/common';\nimport { PATHS } from './paths';\n"
        "@Controller(PATHS.cats)\nexport class Cats {\n  @Get()\n  all() {}\n}\n"
    ),
    "nest/src/paths.ts": "export const PATHS = { cats: 'cats' };\n",
    # Axum: a router nested by name, behind another file's `pub use`.
    "rs/src/main.rs": (
        'mod api;\nmod tags;\nfn app() -> Router { Router::new().nest("/rs", api::router()) }\n'
    ),
    "rs/src/api/mod.rs": "mod posts;\npub use posts::router;\n",
    "rs/src/api/posts.rs": (
        'pub fn router() -> Router { Router::new().route("/posts", get(list)) }\n'
    ),
    "rs/src/tags.rs": ('pub fn router() -> Router { Router::new().route("/tags", get(list)) }\n'),
    # Clients: a call on its own, one through another file's instance, and one
    # through another file's URL builder.
    "web/client.js": "fetch('/api/users');\n",
    "web/http.ts": (
        "import axios from 'axios';\nexport const api = axios.create({ baseURL: '/api' });\n"
    ),
    "web/users.ts": "import { api } from './http';\napi.get('/users');\n",
    "web/endpoints.ts": "export const ping = () => `/v1/ping`;\n",
    "web/ping.ts": (
        "import axios from 'axios';\nimport { ping } from './endpoints';\naxios.get(ping());\n"
    ),
    "web/Orders.vue": (
        "<template><a @click=\"fetch('/open')\">é</a></template>\n"
        "<script setup>\nimport { API } from '@/config';\nfetch(`${API}/list`);\n</script>\n"
    ),
    # A base imported through a path alias and a re-export.
    "tsconfig.json": '{"compilerOptions": {"paths": {"@/*": ["./web/*"]}}}',
    "web/env.ts": "export const API = '/base/v1';\n",
    "web/config.ts": "export { API } from './env';\n",
    "other/config.ts": "export const API = '/other';\n",
    "web/orders.ts": (
        "import axios from 'axios';\nimport { API } from '@/config';\naxios.get(`${API}/orders`);\n"
    ),
    # A wrapper on that base, and a file that calls it beside a `fetch` of its own.
    "web/send.ts": (
        "import { API } from '@/config';\n"
        "export const send = (path, options) => fetch(`${API}${path}`, { method: 'PUT', ...options });\n"
    ),
    "web/save.ts": (
        "import { send } from './send';\nsend('/carts');\nfetch('/health');\n"
    ),
}


def _symbols(root: Path) -> list[IndexedSymbol]:
    """The rows an index stores for the Python files under *root*."""
    out: list[IndexedSymbol] = []
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        module = rel.removesuffix(".py").replace("/", ".")
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            nested = node.body if isinstance(node, ast.ClassDef) else []
            for item, owner in [(node, None), *((n, node) for n in nested)]:
                if not isinstance(item, (ast.ClassDef, ast.FunctionDef)):
                    continue
                names = [owner.name, item.name] if owner else [item.name]
                kind = "class" if isinstance(item, ast.ClassDef) else "function"
                out.append(
                    IndexedSymbol(
                        symbol_id=f"{rel}::{'::'.join(names)}",
                        name=item.name,
                        qualified_name=".".join([module, *names]),
                        kind="method" if owner else kind,
                        signature="",
                        file_path=rel,
                        start_line=item.lineno,
                        end_line=item.end_lineno or item.lineno,
                        visibility="public",
                    )
                )
    return out


def _index(root: Path, symbols: list[IndexedSymbol] | None = None) -> RepoIndex:
    index = RepoIndex.from_symbols("r", symbols or _symbols(root), repo_id="r")
    index.repo_path = root
    return index


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    for rel, text in _FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    (root / ".repowise").mkdir()
    return root


Kept = tuple[RouteReads, CallReads]


def _read(
    root: Path, index: RepoIndex | None, kept: tuple[RouteReads, CallReads | None] | None = None
) -> tuple[list[dict], dict]:
    """Every row, and the counters beside them."""
    routes, calls = kept or (None, None)
    stats: dict[str, int] = {}
    found = HttpExtractor().extract(
        root, "r", repo_index=index, stats=stats, route_reads=routes, call_reads=calls
    )
    return [c.to_dict() for c in found], stats


def _kept(root: Path) -> Kept:
    return RouteReads(root / ".repowise"), CallReads(root / ".repowise")


def _keep(root: Path) -> None:
    """What an index leaves behind: the route table's read, then the contracts' own."""
    routes = RouteReads(root / ".repowise", reuse=False)
    HttpRouteExtractor().extract(root, "r", repo_index=_index(root), route_reads=routes)
    routes.save()
    calls = CallReads(root / ".repowise")
    HttpExtractor().extract(root, "r", repo_index=_index(root), call_reads=calls)
    calls.save()


def test_kept_routes_give_the_contracts_a_fresh_read_gives(repo: Path) -> None:
    cold = _read(repo, _index(repo))
    ids = {c["contract_id"] for c in cold[0] if c["role"] == "provider"}
    assert ids == {
        "http::GET::/api/users",
        "http::GET::/v1/ping",
        "http::GET::/admin/stats",
        "http::GET::/shop/items",
        "http::GET::/things",
        "http::DELETE::/things",
        "http::GET::/nest/cats",
        "http::GET::/rs/posts",
        "http::GET::/tags",
    }
    _keep(repo)
    kept = _kept(repo)
    assert _read(repo, _index(repo), kept) == cold
    assert [r.read for r in kept] == [0, 0]
    assert all(r.reused for r in kept)


def _swap(rel: str, old: str, new: str) -> Callable[[Path], None]:
    def edit(root: Path) -> None:
        path = root / rel
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")

    return edit


def _drop(rel: str) -> Callable[[Path], None]:
    return lambda root: (root / rel).unlink()


def _add(rel: str, text: str) -> Callable[[Path], None]:
    return lambda root: (root / rel).write_text(text, encoding="utf-8")


def _move(rel: str, to: str) -> Callable[[Path], object]:
    return lambda root: (root / rel).rename(root / to)


@pytest.mark.parametrize(
    "edit",
    [
        _swap("backend/main.py", '"/api"', '"/v2"'),
        _swap("backend/routers/users.py", '"/users"', '"/people"'),
        _swap("svc/main.go", '"/v1"', '"/v2"'),
        _swap("web/app.js", "'/shop'", "'/store'"),
        # The base of an instance, and a URL builder, other files call through.
        _swap("web/http.ts", "'/api'", "'/v2'"),
        _swap("web/endpoints.ts", "/v1/ping", "/v2/ping"),
        _drop("web/http.ts"),
        _move("web/endpoints.ts", "web/urls.ts"),
        # A wrapper other files call: its method, its path, its own base.
        _swap("web/send.ts", "'PUT'", "'PATCH'"),
        _swap("web/send.ts", "${API}${path}", "${API}/shop${path}"),
        _swap("web/send.ts", "{ method: 'PUT', ...options }", "build(path)"),
        _swap("web/send.ts", "@/config", "../other/config"),
        _drop("web/send.ts"),
        # A base two files away, and what the import of it leads to.
        _swap("web/env.ts", "/base/v1", "/base/v2"),
        _swap("web/Orders.vue", "/list", "/all"),
        _drop("web/Orders.vue"),
        _swap("web/config.ts", "./env", "../other/config"),
        _swap("tsconfig.json", "./web/*", "./other/*"),
        _drop("tsconfig.json"),
        _drop("web/env.ts"),
        _move("web/config.ts", "web/settings.ts"),
        # A second mount of the same router: neither prefix stands.
        _add(
            "web/other.js",
            "const express = require('express');\nconst shop = require('./shop');\n"
            "const app = express();\napp.use('/outlet', shop);\n",
        ),
        # The constants a NestJS bootstrap and controller import.
        _swap("nest/src/config/prefix.ts", "'nest'", "'v2'"),
        _swap("nest/src/config/prefix.ts", "'nest'", "process.env.PREFIX"),
        _swap("nest/src/config/index.ts", "./prefix", "./gone"),
        _swap("nest/src/paths.ts", "'cats'", "'dogs'"),
        _add("nest/src/config.ts", "export const API_PREFIX = 'nearer';\n"),
        _drop("nest/src/paths.ts"),
        # The Rust router a mount names, and the re-export it goes through.
        _swap("rs/src/main.rs", "/rs", "/v2"),
        _swap("rs/src/api/mod.rs", "posts::router", "crate::tags::router"),
        _swap("rs/src/api/posts.rs", "fn router", "fn posts"),
        _drop("rs/src/api/mod.rs"),
        # The class the index places elsewhere gains a verb.
        _swap("flask_app/base.py", "    def get(self)", "    def post(self)"),
        # Files the extraction asked the disk about, there or not.
        _swap("svc/go.mod", "example.com/svc", "example.com/other"),
        _swap("config/routes/admin.rb", "/admin/stats", "/admin/health"),
        _drop("config/routes/admin.rb"),
        _drop("svc/go.mod"),
        _drop("backend/main.py"),
        _move("web/shop.js", "web/store.js"),
        _move("backend/routers/users.py", "backend/routers/people.py"),
    ],
)
def test_an_edit_reads_again_what_it_moves(repo: Path, edit: Callable[[Path], object]) -> None:
    before = _read(repo, _index(repo))
    _keep(repo)
    edit(repo)
    after = _read(repo, _index(repo))
    assert after != before  # the edit is one that matters
    kept = _kept(repo)
    assert _read(repo, _index(repo), kept) == after
    assert all(r.reused for r in kept)  # and the rest stands


def test_a_symbol_the_index_moved_is_read_again(repo: Path) -> None:
    # No file changes: only what the index says about a base class does.
    _keep(repo)
    symbols = [s for s in _symbols(repo) if s.symbol_id != "flask_app/base.py::CrudView"]
    after = _read(repo, _index(repo, symbols))
    assert after != _read(repo, _index(repo))
    assert _read(repo, _index(repo, symbols), _kept(repo)) == after


def test_a_new_file_answers_a_question_that_had_no_answer(tmp_path: Path) -> None:
    """The draw names no file, then it does: the file that asked is read again."""
    root = tmp_path / "repo"
    (root / "config/routes").mkdir(parents=True)
    (root / ".repowise").mkdir()
    (root / "config/routes.rb").write_text(_FILES["config/routes.rb"], encoding="utf-8")
    _keep(root)
    (root / "config/routes/admin.rb").write_text(_FILES["config/routes/admin.rb"], encoding="utf-8")
    # Only the drawing file, whose own text did not change, is handed over.
    drawing = [("config/routes.rb", ".rb", _FILES["config/routes.rb"])]
    found = HttpExtractor().extract(
        root,
        "r",
        files=drawing,
        repo_index=_index(root),
        route_reads=RouteReads(root / ".repowise"),
    )
    assert [c.contract_id for c in found] == ["http::GET::/admin/stats"]


def test_what_was_read_without_an_index_is_read_again_with_one(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    (root / ".repowise").mkdir(parents=True)
    (root / "api.ts").write_text(
        "class Api {\n"
        "  private async call<T>(path: string): Promise<T> {\n"
        "    return (await fetch(path)).json();\n"
        "  }\n"
        "  get() { return this.call<string>('/api/snapshots'); }\n"
        "  any(u: string) { return this.call<string>(u); }\n"
        "}\n",
        encoding="utf-8",
    )
    symbols = [
        IndexedSymbol(
            f"api.ts::{name}", name, f"Api.{name}", "method", name, "api.ts", start, end, "public"
        )
        for name, start, end in (("call", 2, 4), ("get", 5, 5), ("any", 6, 6))
    ]
    kept = _kept(root)
    assert _read(root, None, kept) != _read(root, _index(root, symbols))
    for reads in kept:
        reads.save()
    fresh = _read(root, _index(root, symbols))
    assert fresh[1]["http_consumer_unresolved"] == 1
    kept = _kept(root)
    assert _read(root, _index(root, symbols), kept) == fresh
    for reads in kept:
        reads.save()
    # And the call it could not resolve is counted from the kept rows too.
    kept = _kept(root)
    assert _read(root, _index(root, symbols), kept) == fresh
    assert [r.read for r in kept] == [0, 0]


def test_a_caller_may_change_the_rows_it_gets(repo: Path) -> None:
    # Rows just read, then rows out of the store. An edit in between makes the
    # second save write: it is skipped when nothing was read.
    for edit in (lambda _root: None, _swap("web/client.js", "/api/users", "/api/people")):
        edit(repo)
        routes, calls = kept = _kept(repo)
        found = HttpExtractor().extract(
            repo, "r", repo_index=_index(repo), route_reads=routes, call_reads=calls
        )
        for contract in found:
            contract.service = "changed"
            contract.meta["changed"] = "yes"
        for reads in kept:
            reads.save()
        assert _read(repo, _index(repo), _kept(repo)) == _read(repo, _index(repo))


def test_a_full_read_takes_nothing_from_the_store(repo: Path) -> None:
    _keep(repo)
    routes = RouteReads(repo / ".repowise", reuse=False)
    HttpRouteExtractor().extract(repo, "r", repo_index=_index(repo), route_reads=routes)
    assert routes.reused == 0
    assert routes.read


@pytest.mark.parametrize("left_out", ["web/http.ts", "nest/src/config/prefix.ts"])
def test_a_second_reader_shares_the_mounts_and_changes_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch, left_out: str
) -> None:
    index = _index(repo)
    cold = _read(repo, index)
    routes, calls = RouteReads(repo / ".repowise", reuse=False), CallReads(repo / ".repowise")
    HttpRouteExtractor().extract(repo, "r", repo_index=index, route_reads=routes)
    held = dict(routes._fresh)
    extensions = HttpExtractor.source_extensions()
    files = [f for f in select_files(repo, extensions, None, None) if f[0] != left_out]
    alone = [c.to_dict() for c in HttpExtractor().extract(repo, "r", files=files)]

    def spy_on(dialect: type) -> list[str]:
        collected: list[str] = []
        collect = dialect.collect_mounts
        monkeypatch.setattr(
            dialect,
            "collect_mounts",
            lambda self, ctx: collected.append(ctx.rel_path) or collect(self, ctx),
        )
        return collected

    of_routes, of_calls = spy_on(ExpressDialect), spy_on(JsClientsDialect)
    shared = HttpExtractor().extract(
        repo,
        "r",
        files=files,
        route_reads=MapRouteReads(repo / ".repowise", lender=routes),
        call_reads=MapCallReads(repo / ".repowise", lender=calls),
    )

    assert [c.to_dict() for c in shared] == alone
    assert "web/app.js" not in of_routes  # as the route table's read left it
    assert routes._fresh == held
    # Its call mounts serve the contracts, which still read each file's calls.
    routes.save(), calls.save()
    assert "web/ping.ts" in of_calls  # a file only the map had read yet
    of_calls.clear()
    kept = _kept(repo)
    assert _read(repo, index, kept) == cold
    assert (kept[0].read, kept[1].reused) == (0, 0)
    assert set(of_calls) <= {left_out}


_MAP_EDITS = [
    _swap("backend/main.py", '"/api"', '"/v2"'),
    _swap("svc/go.mod", "example.com/svc", "example.com/other"),
    _swap("web/env.ts", "/base/v1", "/base/v2"),
    _swap("tsconfig.json", "./web/*", "./other/*"),
    _swap("web/send.ts", "'PUT'", "'PATCH'"),
    _drop("web/http.ts"),
    _drop("web/app.js"),
    _move("web/shop.js", "web/store.js"),
]


def _map_read(root: Path, *, kept: bool, left_out: str = "") -> tuple[list[dict], list[int]]:
    """The system map's read: files handed over, no index, mounts lent by the contracts'."""
    files = [
        f
        for f in select_files(root, HttpExtractor.source_extensions(), None, None)
        if f[0] != left_out
    ]
    if not kept:
        return [c.to_dict() for c in HttpExtractor().extract(root, "r", files=files)], []
    routes, calls = _kept(root)
    reads = (
        MapRouteReads(root / ".repowise", lender=routes),
        MapCallReads(root / ".repowise", lender=calls),
    )
    found = HttpExtractor().extract(
        root, "r", files=files, route_reads=reads[0], call_reads=reads[1]
    )
    rows = [c.to_dict() for c in found]
    for one in reads:
        one.save()
    return rows, [one.read for one in reads]


@pytest.mark.parametrize("edit", _MAP_EDITS)
def test_the_second_readers_kept_rows_follow_an_edit(
    repo: Path, edit: Callable[[Path], object]
) -> None:
    _keep(repo)
    before, _ = _map_read(repo, kept=True)
    assert _map_read(repo, kept=True) == (before, [0, 0])
    edit(repo)
    after, _ = _map_read(repo, kept=False)
    assert after != before
    assert _map_read(repo, kept=True)[0] == after
    assert _map_read(repo, kept=True) == (after, [0, 0])


def test_kept_rows_still_fill_an_empty_lender(repo: Path) -> None:
    """Contracts turned on after the map was first drawn find every file's mounts there."""
    _map_read(repo, kept=True)
    files = select_files(repo, HttpExtractor.source_extensions(), None, None)
    lender = CallReads(repo / ".repowise", reuse=False)
    reads = MapCallReads(repo / ".repowise", lender=lender)
    HttpExtractor().extract(repo, "r", files=files, call_reads=reads)
    assert reads.read == 0
    assert lender._fresh.keys() == reads._fresh.keys()
    assert not any(read.rows for read in lender._fresh.values())


def test_a_file_that_leaves_the_second_readers_set_moves_what_asked_about_it(repo: Path) -> None:
    """A file can stop being production code with no change to its own text."""
    before, _ = _map_read(repo, kept=True)
    after, _ = _map_read(repo, kept=False, left_out="backend/main.py")
    assert after != before
    assert _map_read(repo, kept=True, left_out="backend/main.py")[0] == after


@pytest.mark.parametrize("damage", [b"", b"not a pickle", None])
def test_damaged_kept_rows_are_read_again(repo: Path, damage: bytes | None) -> None:
    fresh, _ = _map_read(repo, kept=True)
    for name in (MAP_ROUTE_READS_FILENAME, MAP_CALL_READS_FILENAME):
        path = repo / ".repowise" / name
        path.write_bytes(path.read_bytes()[:-1] + b"?" if damage is None else damage)
    rows, read = _map_read(repo, kept=True)
    assert rows == fresh
    assert all(read)
    assert _map_read(repo, kept=True) == (fresh, [0, 0])


def test_mounts_that_rest_on_another_answer_are_collected_again(tmp_path: Path) -> None:
    """The second reader's world: another file, or none, behind the same import."""
    reads = RouteReads(tmp_path)

    def ask(reader: RouteReads, *targets: str, collect=None) -> list[dict[str, str]]:
        world = World(tmp_path, None, lambda: lambda *_import: targets)
        ctx = ScanContext("r", "a.ts", ".ts", "x", imports=world.imported_file)
        return reader.mounts(ctx, world, collect or _mounts_an_import)

    def second() -> MapRouteReads:
        return MapRouteReads(tmp_path, lender=reads)

    assert ask(reads, "b.ts") == [{"a": "b.ts"}]
    assert ask(second(), "b.ts", collect=_unasked) == [{"a": "b.ts"}]
    assert ask(second()) == [{"a": "None"}]
    assert ask(second(), "b.ts", collect=_unasked) == [{"a": "b.ts"}]  # not replaced


def test_a_component_read_as_a_script_and_as_itself_is_kept_twice(tmp_path: Path) -> None:
    reads = RouteReads(tmp_path)
    world = World(tmp_path, None)
    for suffix in (".vue", ".ts"):
        ctx = ScanContext("r", "a.vue", suffix, "x")
        assert reads.mounts(ctx, world, lambda ctx: [{"a": ctx.suffix}]) == [{"a": suffix}]


def _mounts_an_import(ctx: ScanContext) -> list[dict[str, str]]:
    return [{"a": str(ctx.imports("a.ts", "./b"))}]


def _unasked(_ctx: ScanContext) -> list[dict[str, str]]:
    raise AssertionError("collected again")


def test_the_noted_answer_is_of_the_text_handed_over(tmp_path: Path) -> None:
    """A file written between two questions: the rows and the digest are of one version."""
    (tmp_path / "a.rb").write_bytes(b"old")
    world = World(tmp_path, None)
    asked, later = _Asked(False), _Asked(False)
    assert (_Path(world, asked) / "a.rb").read_text() == "old"
    assert world.still_says(asked, "all")
    (tmp_path / "a.rb").write_bytes(b"new")
    assert (_Path(world, later) / "a.rb").read_text() == "new"
    assert asked.disk != later.disk
    assert World(tmp_path, None).still_says(later, "all")
    assert not World(tmp_path, None).still_says(asked, "all")
    # One file's rows read from both versions rest on neither.
    assert (_Path(world, asked) / "a.rb").read_text() == "new"
    assert asked.lost


def test_a_folder_that_cannot_be_entered_keeps_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_path: Path) -> bool:
        raise PermissionError

    monkeypatch.setattr(Path, "is_dir", refused)
    assert MapRouteReads(repo / ".repowise")._path is None


def test_an_answer_that_cannot_be_checked_does_not_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = _Asked(None)
    assert not (_Path(World(tmp_path, None), asked) / "a.rb").is_file()
    assert World(tmp_path, None).still_says(asked, "all")

    def refused(_path: Path) -> bool:
        raise PermissionError

    monkeypatch.setattr(Path, "is_file", refused)
    assert not World(tmp_path, None).still_says(asked, "all")


def test_a_path_is_spelled_as_the_platform_does(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    (tmp_path / "a/b.rb").write_bytes(b"x")
    spelled = "a\\b.rb"
    noted = _Path(World(tmp_path, None), _Asked(False)) / spelled
    assert noted.is_file() == (tmp_path / spelled).is_file()


@pytest.mark.parametrize(
    "change", [("parser_dependency_versions", lambda: "x"), ("_get_language", lambda _tag: None)]
)
def test_a_grammar_released_or_repaired_drops_the_store(
    monkeypatch: pytest.MonkeyPatch, change: tuple[str, Callable]
) -> None:
    from repowise.core.ingestion.parser import grammars
    from repowise.core.workspace.extractors.http import file_reads

    file_reads._fingerprint.cache_clear()
    before = file_reads._fingerprint()
    monkeypatch.setattr(grammars, *change)
    file_reads._fingerprint.cache_clear()
    try:
        assert file_reads._fingerprint() != before
    finally:
        file_reads._fingerprint.cache_clear()


@pytest.mark.parametrize(
    ("dialect", "read"), [(FlaskDialect, "extract"), (RustAxumDialect, "collect_mounts")]
)
def test_a_file_a_dialect_failed_on_is_read_again(
    repo: Path, monkeypatch: pytest.MonkeyPatch, dialect: type, read: str
) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(dialect, read, lambda _self, _ctx: 1 / 0)
        _keep(repo)
        short = _read(repo, _index(repo))
    whole = _read(repo, _index(repo))
    assert short != whole
    assert _read(repo, _index(repo), _kept(repo)) == whole


def test_a_file_whose_read_raised_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".repowise").mkdir()
    files = [(f"{name}.js", ".js", f"app.get('/{name}', h);\n") for name in ("a", "b")]
    real = HttpExtractor._file_routes

    def read() -> set[str]:
        reads = RouteReads(tmp_path / ".repowise"), CallReads(tmp_path / ".repowise")
        kwargs = {"stats": {}, "route_reads": reads[0], "call_reads": reads[1]}
        found = _run_extractor(HttpExtractor(), tmp_path, "app", None, files, kwargs)
        for kept in reads:
            kept.save()
        return {c.contract_id for c in found}

    def fails_on_b(self: HttpExtractor, ctx: ScanContext) -> object:
        if ctx.rel_path == "b.js":
            raise ValueError
        return real(self, ctx)

    with monkeypatch.context() as patch:
        patch.setattr(HttpExtractor, "_file_routes", fails_on_b)
        assert read() == {"http::GET::/a"}
    assert read() == {"http::GET::/a", "http::GET::/b"}


def test_a_mount_a_client_dialect_contradicts_leaves_the_listing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route table's read has no client dialects, so it lists a key the contracts' read drops."""

    class Lists(FlaskDialect):
        def collect_mounts(self, ctx) -> dict[str, str]:
            return {"shared:key": "/a"}

        def extract(self, ctx) -> list[Contract]:
            listed = [key for key in ctx.mounts if key.startswith("shared:")]
            return super().extract(ctx) if listed else []

    class Contradicts(PythonClientsDialect):
        mount_requires = ("",)

        def collect_mounts(self, ctx) -> dict[str, str]:
            return {"shared:key": "/b"}

    for extractor in (HttpExtractor, HttpRouteExtractor):
        monkeypatch.setattr(extractor, "provider_dialects", (Lists(),))
    monkeypatch.setattr(HttpExtractor, "consumer_dialects", ())
    listed = _read(repo, _index(repo))
    _keep(repo)
    monkeypatch.setattr(HttpExtractor, "consumer_dialects", (Contradicts(),))
    dropped = _read(repo, _index(repo))
    assert dropped != listed
    assert _read(repo, _index(repo), (_kept(repo)[0], None)) == dropped


def test_a_store_copied_with_its_checkout_names_the_new_repo(repo: Path) -> None:
    _keep(repo)
    found = HttpExtractor().extract(
        repo, "copy", repo_index=_index(repo), route_reads=RouteReads(repo / ".repowise")
    )
    assert {c.repo for c in found} == {"copy"}


@pytest.mark.parametrize("damage", ["missing", "garbage", "other code"])
def test_a_store_that_cannot_be_used_only_costs_time(
    repo: Path, damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    cold = _read(repo, _index(repo))
    _keep(repo)
    stores = [repo / ".repowise" / ROUTE_READS_FILENAME, repo / ".repowise" / CALL_READS_FILENAME]
    if damage == "missing":
        for store in stores:
            store.unlink()
    elif damage == "garbage":
        for store in stores:
            store.write_bytes(store.read_bytes()[:-20])
    else:
        from repowise.core.workspace.extractors.http import file_reads

        monkeypatch.setattr(file_reads, "_fingerprint", lambda: "another version")
    kept = _kept(repo)
    assert _read(repo, _index(repo), kept) == cold
    assert [r.reused for r in kept] == [0, 0]


def test_a_question_that_cannot_be_asked_again_keeps_nothing(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dialect that lists a directory gets the real path, and its file is read each time."""
    from repowise.core.workspace.extractors.http import express

    real = express.ExpressDialect.extract
    listed: list[int] = []

    def listing(self, ctx):
        listed.append(len(list(ctx.repo_root.glob("web/*.js"))))
        return real(self, ctx)

    monkeypatch.setattr(express.ExpressDialect, "extract", listing)
    _keep(repo)
    kept = _kept(repo)
    assert _read(repo, _index(repo), kept) == _read(repo, _index(repo))
    assert kept[0].read
    assert set(listed) == {3}


# -- What the store trusts the dialects with ------------------------------------

#: Modules that read the disk. Each must reach it through the ``repo_root`` of
#: the context it was handed (or a root derived from it), and be covered by an
#: edit above; a file ``apex_callouts`` finds by a glob is read each time.
_DISK_READERS = {
    "apex_callouts", "fastapi", "flask_views", "go_register", "js_constants", "rails_routes",
    "rust_mounts",
}  # fmt: skip
_DISK_CALLS = {
    "exists", "glob", "is_dir", "is_file", "isdir", "isfile", "iter_glob", "iterdir",
    "listdir", "open", "read_bytes", "read_text", "rglob", "scandir", "stat",
}  # fmt: skip
_ROOTLESS = {"Path", "cwd", "getcwd", "abspath"}
_SHARED = ("base", "calls", "dialect", "from_index", "langs", "strings")


def _calls(tree: ast.AST) -> set[str]:
    return {
        f.attr if isinstance(f, ast.Attribute) else f.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(f := n.func, (ast.Attribute, ast.Name))
    }


def test_no_other_dialect_reads_the_disk() -> None:
    """A dialect that starts to must join ``_DISK_READERS`` with an edit test of
    its own: the store hears only what goes through the context."""
    modules = [p for p in _HTTP.glob("*.py") if p.stem not in ("__init__", "extractor", "file_reads")]
    readers = {p.stem for p in modules if _calls(_tree(p)) & _DISK_CALLS}
    assert readers == _DISK_READERS
    for path in modules:
        rootless = _calls(_tree(path)) & _ROOTLESS
        assert not rootless or path.stem == "apex_callouts", path.name


def _tree(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"))


def _imports(path: Path) -> set[str]:
    """The ``repowise.core`` files *path* imports by absolute name, spelled as in ROUTE_SOURCES."""
    tree = _tree(path)
    hinted = {
        id(n)
        for block in ast.walk(tree)
        if isinstance(block, ast.If) and getattr(block.test, "id", "") == "TYPE_CHECKING"
        for n in ast.walk(block)
    }
    out = set()
    for n in ast.walk(tree):
        if not isinstance(n, ast.ImportFrom) or n.level or id(n) in hinted:
            continue
        parts = (n.module or "").split(".")
        if parts[:2] == ["repowise", "core"]:
            for name in n.names:
                for tail in ([*parts[2:], name.name], parts[2:]):
                    stem = _CORE.joinpath(*tail)
                    if stem.with_suffix(".py").is_file():
                        out.add("/".join(tail) + ".py")
                        break
    return out


def test_the_store_is_dropped_when_code_behind_a_route_changes() -> None:
    """Every module the dialects import counts in the fingerprint."""
    read = [
        *_HTTP.glob("*.py"),
        *(_CORE / f"workspace/extractors/{name}.py" for name in _SHARED),
        *(_CORE / "ingestion").glob("framework_routes*.py"),
    ]
    imported = set().union(*(_imports(p) for p in read))
    imported |= {p.relative_to(_CORE).as_posix() for p in read}
    #: The walk, its settings and a file listing: they decide which files are
    #: read, never what one says. An import is compared as the file it leads to, and a
    #: component as the script taken out of it. A package's name table says nothing.
    elsewhere = {
        "fs_walk.py", "ingestion/traverser.py", "workspace/config.py",
        "analysis/import_drift.py", "ingestion/models.py", "ingestion/sfc_source.py",
        "lazy_exports.py",
    }  # fmt: skip
    missing = {
        m
        for m in imported - elsewhere
        if not any(m == s or m.startswith(f"{s}/") for s in ROUTE_SOURCES)
    }
    assert not missing


# -- Through the two reads of an index ------------------------------------------

_SPEC = """openapi: 3.0.0
paths:
  /api/users:
    get:
      operationId: listUsers
      responses:
        "200": {description: ok}
"""


def _contracts(root: Path) -> dict:
    repo_contracts.repo_contracts_path(root).unlink(missing_ok=True)
    asyncio.run(repo_contracts.run_repo_contract_extraction(root))
    return json.loads(repo_contracts.repo_contracts_path(root).read_text(encoding="utf-8"))


def test_a_new_service_moves_no_route_read(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A service is assigned and the OpenAPI document merged on every run, over kept rows."""
    (repo / "backend/openapi.yaml").write_text(_SPEC, encoding="utf-8")
    made: list[RouteReads] = []

    class Spy(RouteReads):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            made.append(self)

    from repowise.core.workspace import repo_index
    from repowise.core.workspace.extractors.http import file_reads

    services: list[str] = []

    async def stored(repos: dict[str, Path]) -> dict[str, RepoServices]:
        return dict.fromkeys(repos, RepoServices.from_paths(services))

    monkeypatch.setattr(repo_index, "load_services_by_repo", stored)
    monkeypatch.setattr(file_reads, "RouteReads", Spy)

    def provider() -> dict:
        (row,) = [
            c
            for c in _contracts(repo)["contracts"]
            if c["contract_id"] == "http::GET::/api/users" and c["role"] == "provider"
        ]
        return row

    reads = RouteReads(repo / ".repowise", reuse=False)
    HttpRouteExtractor().extract(repo, "repo", route_reads=reads)
    reads.save()
    before = provider()
    services.append("backend")
    after = provider()
    assert after.get("service") != before.get("service")
    assert after["service"] == "backend"
    assert [(r.read, bool(r.reused)) for r in made] == [(0, True)] * 2
    (repo / ".repowise" / ROUTE_READS_FILENAME).unlink()
    assert provider() == after


def test_only_a_repo_that_reads_its_contracts_keeps_routes(repo: Path) -> None:
    assert repo_routes._reads_for_contracts(repo, reuse=False) is not None
    assert repo_routes._calls_for_contracts(repo) is not None
    assert all(reads._lender for reads in repo_routes.map_reads(repo, None))
    (repo / ".repowise/config.yaml").write_text("contracts:\n  in_repo: false\n", encoding="utf-8")
    assert repo_routes._reads_for_contracts(repo, reuse=False) is None
    assert repo_routes._calls_for_contracts(repo) is None
    assert not any(reads._lender for reads in repo_routes.map_reads(repo, None))


def test_calls_an_earlier_run_kept_are_not_replaced_by_mounts(repo: Path) -> None:
    _keep(repo)
    assert repo_routes._calls_for_contracts(repo) is None
