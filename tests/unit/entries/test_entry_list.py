"""The entry list of a repository: what is on it, what never is, and that every run stores the same one."""

from __future__ import annotations

import asyncio
import json
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from repowise.cli.helpers import save_state
from repowise.cli.main import cli
from repowise.core.build_units.services import RepoServices
from repowise.core.code_origin import _has_license_file, _is_project_dir, _linguist_rules
from repowise.core.entries.collect import collect_entries, entries_of_run
from repowise.core.entries.model import Entry, EntryList
from repowise.core.entries.pages import page_url
from repowise.core.entries.rules import is_test_symbol
from repowise.core.entries.source import line_reader
from repowise.core.entries.store import dump_entries, load_entries, parse_entries
from repowise.core.generation.flow_pages import plans_for_index
from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.inventory.roots import load_stored_roots
from repowise.core.persistence.models import Repository
from repowise.core.pipeline import rehydrate_graph_builder, reparse_repo
from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.update_lock import release_update_lock
from repowise.core.workspace import repo_routes
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.repo_routes import HeldRoutes, Route


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")


def _build(root: Path, files: dict[str, str], routes: list[Route] = ()) -> tuple[Any, list[Any]]:
    _write(root, files)
    builder, parser, parsed, sources = GraphBuilder(repo_path=root), ASTParser(), [], {}
    traverser = FileTraverser(root)
    infos = list(traverser.traverse())
    traverser.get_repo_structure(infos)
    for info in infos:
        sources[info.path] = Path(info.abs_path).read_bytes()
        parsed.append(parser.parse_file(info, sources[info.path]))
        builder.add_file(parsed[-1])
    builder.set_source_map(sources)
    builder.build()
    builder.held_routes = HeldRoutes(tuple(routes), "")
    return builder, parsed


def _listed(
    root: Path, files: dict[str, str], routes: list[Route] = ()
) -> dict[tuple[str, str], str]:
    """``(kind, name) -> node`` of every entry."""
    builder, parsed = _build(root, files, routes)
    return {(e.kind, e.name): e.node for e in entries_of_run(builder, parsed).entries}


FUNCTIONS = ("function", "method")
CLI = """import click


@click.group()
def cli():
    pass


@cli.command()
def sync():
    run()


def run():
    pass
"""
PYPROJECT = '[project]\nname = "tool"\nversion = "1"\n[project.scripts]\ntool = "{}:cli"\n'


def test_a_script_and_the_module_that_starts_it_are_one_program(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT.format("tool.cli"),
            "tool/__init__.py": "",
            "tool/cli.py": CLI,
            "tool/__main__.py": "from tool.cli import cli\n\nif __name__ == '__main__':\n    cli()\n",
        },
    )
    assert {k: v for k, v in listed.items() if k[0] == "program"} == {
        ("program", "tool"): "tool/cli.py::cli"
    }
    assert listed["command", "tool sync"] == "tool/cli.py::sync"


def test_an_installed_command_other_code_imports_is_still_the_program(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "pyproject.toml": PYPROJECT.format("tool.cli"),
            "tool/__init__.py": "",
            "tool/cli.py": CLI,
            "tool/app.py": "from tool.cli import run\n\nif __name__ == '__main__':\n    run()\n",
        },
    )
    assert {n for (kind, _), n in listed.items() if kind == "program"} == {
        "tool/app.py",
        "tool/cli.py::cli",
    }


def test_a_main_module_and_its_dunder_main_are_one_program(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/main.py": "def main():\n    print(1)\n\n\nif __name__ == '__main__':\n    main()\n",
            "app/__main__.py": "from app.main import main\n\nmain()\n",
        },
    )
    assert [n for (kind, _), n in listed.items() if kind == "program"] == ["app/main.py::main"]


def test_a_server_its_worker_imports_is_a_program(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/main.py": "server = object()\n",
            "app/tasks.py": "from app.main import server\n\nprint(server)\n",
        },
    )
    assert ("program", "app/main.py") in {(k, n) for (k, _), n in listed.items()}


def test_the_main_an_angular_build_starts_from_is_a_program(tmp_path: Path) -> None:
    """The build's anchor on it does not make it a page a web framework loads."""
    boot = "import { bootstrapApplication } from '@angular/platform-browser';\n"
    files = {
        "ui/package.json": '{"name": "ui", "dependencies": {"@angular/core": "20"}}',
        "ui/src/main.ts": boot + "bootstrapApplication(App);\n",
        "site/package.json": '{"name": "site", "dependencies": {"next": "15"}}',
        "site/src/server.ts": "console.log(1);\n",
    }
    builder, parsed = _build(tmp_path, files)
    builder.add_framework_edges([])
    graph = builder.graph()
    assert graph.has_edge("framework:angular", "ui/src/main.ts")
    graph.add_node("framework:nextjs", language="external")
    graph.add_edge("framework:nextjs", "site/src/server.ts", edge_type="framework")
    listed = entries_of_run(builder, parsed).entries
    assert [e.file for e in listed if e.kind == "program"] == ["ui/src/main.ts"]


def test_a_command_a_manifest_names_counts_in_a_scripts_folder(tmp_path: Path) -> None:
    files = {"scripts/__init__.py": "", "scripts/release.py": CLI}
    assert _listed(tmp_path / "a", files) == {}
    declared = {**files, "pyproject.toml": PYPROJECT.format("scripts.release")}
    listed = _listed(tmp_path / "b", declared)
    assert listed["program", "tool"] == "scripts/release.py::cli"
    assert listed["command", "tool sync"] == "scripts/release.py::sync"


def test_a_sub_command_counts_in_a_scripts_folder_a_manifest_names(tmp_path: Path) -> None:
    source = (
        "import argparse\n\n\ndef cli():\n    subs = argparse.ArgumentParser().add_subparsers()\n"
        "    subs.add_parser('publish')\n    # subs.add_parser('retired')\n"
        '    """Once:\n    subs.add_parser(\'older\')\n    """\n'
    )
    files = {"scripts/__init__.py": "", "scripts/release.py": source}
    assert _listed(tmp_path / "a", files) == {}
    declared = {**files, "pyproject.toml": PYPROJECT.format("scripts.release")}
    listed = _listed(tmp_path / "b", declared)
    assert [name for kind, name in listed if kind == "command"] == ["tool publish"]


def test_a_commander_command_in_a_comment_is_none(tmp_path: Path) -> None:
    source = (
        "const { program } = require('commander');\n"
        "const quote = (s) => s.replace(/\"/g, '');\n/*\nprogram.command('retired');\n*/\n"
        "/* program.command('old'); */ program.command('sync');\nprogram.parse(quote);\n"
    )
    listed = _listed(tmp_path, {"package.json": '{"name": "kit"}', "src/cli.js": source})
    assert [name for kind, name in listed if kind == "command"] == ["sync"]


@pytest.mark.parametrize("front", ["page", "server"])
def test_a_program_whose_config_another_program_loads_is_still_one(
    tmp_path: Path, front: str
) -> None:
    """Both in a circle with it: a page loads one, the other runs the server."""
    runs = "createApp(port);" if front == "page" else "app.listen(port);"
    files = {
        "package.json": '{"name": "shop"}',
        "src/main.ts": f"import {{ port }} from './config';\nexport const app = {{}} as any;\n{runs}\n",
        "src/config.ts": "import { app } from './main';\nexport const port = app ? 1 : 2;\n",
        "src/worker.ts": "import { port } from './config';\nconsole.log(port);\n",
    }
    if front == "page":
        files["index.html"] = (
            '<html><body><script type="module" src="/src/main.ts"></script></body></html>\n'
        )
    listed = _listed(tmp_path, files)
    assert "src/main.ts" in {n for (kind, _), n in listed.items() if kind == "program"}


def test_a_file_another_program_loads_is_not_a_program(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "app/__init__.py": "",
            "app/main.py": "from app.api.main import router\n\nprint(router)\n",
            "app/api/__init__.py": "",
            "app/api/main.py": "router = object()\n",
        },
    )
    assert [node for (kind, _), node in listed.items() if kind == "program"] == ["app/main.py"]


@pytest.mark.parametrize(
    ("front", "runs"),
    [
        ("new Server().listen();\n", True),
        ("module.exports = Server;\n", False),
        ("// if (require.main === module) start();\nmodule.exports = Server;\n", False),
        ("module.exports = function start(app) { app.listen(3000) };\n", False),
        ("const app = new Server();\napp.listen(3000);\nmodule.exports = app;\n", True),
    ],
)
def test_an_index_file_is_a_program_when_it_is_run(tmp_path: Path, front: str, runs: bool) -> None:
    listed = _listed(
        tmp_path / "pay",
        {
            "package.json": '{"name": "pay", "main": "index.js"}',
            "index.js": "const Server = require('./server');\n" + front,
            "server.js": "class Server { listen() {} }\nmodule.exports = Server;\n",
        },
    )
    programs = {node for (kind, _), node in listed.items() if kind == "program"}
    assert programs == ({"index.js"} if runs else set())


def test_a_php_index_is_a_program_only_when_it_loads_the_application(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path / "shop",
        {
            "composer.json": '{"name": "acme/shop"}',
            "public/index.php": "<?php\nrequire __DIR__.'/../vendor/autoload.php';\n(new App)->run();\n",
            "admin/index.php": "<?php\n// Silence is golden, nothing to require.\n",
        },
    )
    assert [n for (kind, _), n in listed.items() if kind == "program"] == ["public/index.php"]


def test_a_program_is_named_as_its_manifest_or_folder_names_the_binary(tmp_path: Path) -> None:
    main = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println(1)\n}\n'
    listed = _listed(
        tmp_path,
        {
            "go/go.mod": "module example.com/kit\n\ngo 1.22\n",
            "go/cmd/worker/run.go": main,
            "rs/Cargo.toml": '[package]\nname = "mt"\nversion = "0.1.0"\n\n'
            '[[bin]]\nname = "mt-admin"\npath = "src/admin.rs"\n\n[[bin]]\nname = "mtd"\n',
            "rs/src/admin.rs": "fn main() {}\n",
            "rs/src/main.rs": "fn main() {}\n",
            "py/pyproject.toml": '[tool.poetry]\nname = "pkg"\n\n[tool.poetry.scripts]\npkg = "pkg.cli:run"\n',
            "py/pkg/cli.py": "def run():\n    pass\n",
        },
    )
    assert {
        name: node.partition("::")[0] for (kind, name), node in listed.items() if kind == "program"
    } == {
        "worker": "go/cmd/worker/run.go",
        "mt-admin": "rs/src/admin.rs",
        "mtd": "rs/src/main.rs",
        "pkg": "py/pkg/cli.py",
    }


def test_a_program_its_own_modules_import_back_is_one(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "app.py": "db = object()\nfrom models import User\n\nif __name__ == '__main__':\n    print(User)\n",
            "models.py": "from app import db\n\n\nclass User:\n    table = db\n",
        },
    )
    assert "app.py" in listed.values()


def test_a_program_in_a_circle_with_its_config_stays_when_its_test_imports_it(
    tmp_path: Path,
) -> None:
    listed = _listed(
        tmp_path,
        {
            "package.json": '{"name": "api"}',
            "src/main.ts": "import { port } from './config';\n"
            "export const app = { listen: (n: number) => n };\napp.listen(port());\n",
            "src/config.ts": "import { app } from './main';\n"
            "export const port = () => (app ? 3000 : 1);\n",
            "src/main.test.ts": "import { app } from './main';\ntest('up', () => app.listen(1));\n",
            "examples/demo/run.ts": "import { app } from '../../src/main';\napp.listen(2);\n",
            "vitest.config.ts": "import { port } from './src/config';\n"
            "export default { test: { port: port() } };\n",
        },
    )
    assert "src/main.ts" in {n for (kind, _), n in listed.items() if kind == "program"}


def test_a_module_that_imports_its_loader_back_is_not_a_program(tmp_path: Path) -> None:
    """Each feature's ``app.ts`` is in one circle with ``main.ts``, which the command loads."""
    listed = _listed(
        tmp_path,
        {
            "package.json": '{"name": "books", "bin": "bin/books.js"}',
            "bin/books.js": "const { run } = require('../src/main');\nrun();\n",
            "src/main.ts": "import { app } from './budget/app';\n"
            "export const send = (m: string) => app(m);\nexport function run() { send('x'); }\n",
            "src/budget/app.ts": "import { send } from '../main';\n"
            "export const app = (m: string) => { if (!m) send('y'); };\n",
        },
    )
    assert {n for (kind, _), n in listed.items() if kind == "program"} == {"bin/books.js"}


def test_a_script_a_page_loads_is_the_program_and_a_component_never_is(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "package.json": '{"name": "shop"}',
            "index.html": '<html><body><script type="module" src="/src/main.ts"></script></body></html>\n',
            "src/main.ts": "import App from './app.vue';\ncreateApp(App).mount('#app');\n",
            "src/app.vue": "<template><b/></template>\n",
            "src/deploy/run.vue": "<template><b/></template>\n",
        },
    )
    assert {n for (kind, _), n in listed.items() if kind == "program"} == {"src/main.ts"}


MAIN_C = """#include <stdio.h>

static int load(void) { return 1; }
static int run(void) { return load() + load(); }
int main(void) { load(); return run(); }
"""
BANNER = "// Code generated by protoc-gen-go. DO NOT EDIT.\n"
# Below a license the banner does not keep the file out of the index.
PY_BANNER = "# Copyright 2024 X\n# License: MIT\n# AUTO-GENERATED FILE. DO NOT EDIT.\n\n"
MIT = "MIT License\n\nCopyright (c) 2020 Someone Else\n"


@pytest.mark.parametrize(
    "files",
    [
        {"external/zed/LICENSE": "MIT License\n", "external/zed/main.c": MAIN_C},
        {"deps/zed/main.c": MAIN_C, ".gitattributes": "deps/** linguist-vendored\n"},
        {"gen/main.go": BANNER + "package main\n\nfunc main() {\n\tprintln(1)\n}\n"},
        {"deps/zed/main.c": MAIN_C, ".gitattributes": "deps/** linguist-generated\n"},
    ],
    ids=["its own license", "gitattributes vendored", "a banner", "gitattributes generated"],
)
def test_code_that_is_not_ours_has_no_entry_and_takes_no_name(
    tmp_path: Path, files: dict[str, str]
) -> None:
    real = {"main.c": MAIN_C}
    builder, parsed = _build(tmp_path / "app", {**real, **files})
    listed = entries_of_run(builder, parsed)
    assert [(e.name, e.file) for e in listed.entries] == [("app", "main.c")]
    assert listed.counts == {"program": 1}
    builder, parsed = _build(tmp_path / "library", files)
    assert entries_of_run(builder, parsed) == EntryList()
    assert plans_for_index(builder, parsed) == []


def test_a_generated_handler_the_server_registers_is_still_a_route(tmp_path: Path) -> None:
    files = {
        ".gitattributes": "gen/** linguist-generated\n",
        "server.py": "from gen.views import show\n",
        "gen/views.py": "def show():\n    return 1\n",
    }
    route = Route("GET", "/x", "flask", "server.py", 1, "gen/views.py::show")
    stray = Route("GET", "/y", "flask", "gen/views.py", 1, "gen/views.py::show")
    builder, parsed = _build(tmp_path, files, [route, stray])
    names = [e.name for e in entries_of_run(builder, parsed).entries if e.kind == "route"]
    assert names == ["GET /x"]


def test_a_script_whose_function_is_imported_does_not_become_the_files_main(tmp_path: Path) -> None:
    files = {
        "pyproject.toml": PYPROJECT.format("tool.cli"),
        "tool/__init__.py": "",
        "tool/cli.py": "from tool.worker import cli\n\n\ndef main():\n    return 'old'\n",
        "tool/worker.py": "def cli():\n    return 1\n",
    }
    assert _listed(tmp_path, files)["program", "tool"] == "tool/cli.py"


@pytest.mark.parametrize(
    ("path", "url"),
    [
        ("app/app/page.tsx", "/app"),
        ("src/app/settings/app/page.tsx", "/settings/app"),
        ("packages/app/src/app/page.tsx", "/"),
        ("pages/help/pages/index.tsx", "/help/pages"),
        ("src/routes/(shop)/routes/[id]/+page.svelte", "/routes/{id}"),
        ("web/pages/about.vue", "/about"),
    ],
)
def test_a_page_url_starts_below_the_routers_own_folder(path: str, url: str) -> None:
    assert page_url(path) == url


def test_every_service_is_listed_under_its_own_name(tmp_path: Path) -> None:
    main = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println(1)\n}\n'
    files = {}
    for name in ("orders", "billing"):
        files[f"src/{name}/go.mod"] = f"module example.com/{name}\n\ngo 1.22\n"
        files[f"src/{name}/main.go"] = main
    builder, parsed = _build(tmp_path, files)
    programs = [e for e in entries_of_run(builder, parsed).entries if e.kind == "program"]
    assert [(e.name, e.program) for e in programs] == [
        ("billing", "src/billing"),
        ("orders", "src/orders"),
    ]


def test_a_script_beside_the_server_does_not_take_its_name(tmp_path: Path) -> None:
    listed = _listed(
        tmp_path,
        {
            "backend/pyproject.toml": '[project]\nname = "backend"\nversion = "1"\n',
            "backend/app/main.py": "print('serve')\n",
            "backend/app/seed.py": "def main():\n    pass\n\n\nif __name__ == '__main__':\n    main()\n",
        },
    )
    assert listed["program", "backend"] == "backend/app/main.py"
    assert listed["program", "seed.py"] == "backend/app/seed.py::main"


def test_a_route_belongs_to_the_service_its_row_names(tmp_path: Path) -> None:
    """Its handler may stand in code the service shares."""
    files = {
        "shop/pyproject.toml": '[project]\nname = "shop"\nversion = "1"\n',
        "shop/urls.py": "from common.views import show\n",
        "common/pyproject.toml": '[project]\nname = "common"\nversion = "1"\n',
        "common/views.py": "def show():\n    pass\n",
    }
    row = Route("GET", "/", "django", "shop/urls.py", 1, "common/views.py::show", service="shop")
    builder, parsed = _build(tmp_path, files, [row])
    (route,) = [e for e in entries_of_run(builder, parsed).entries if e.kind == "route"]
    assert (route.program, route.file) == ("shop", "common/views.py")


def test_two_services_may_serve_one_path_with_shared_code(tmp_path: Path) -> None:
    files = {"common/views.py": "def health():\n    return 1\n"}
    routes = [
        Route("GET", "/health", "flask", f"{s}/app.py", 3, "common/views.py::health", service=s)
        for s in ("shop", "bank")
    ]
    found = []
    for order in (routes, routes[::-1]):
        builder, parsed = _build(tmp_path, files, order)
        found.append([e for e in entries_of_run(builder, parsed).entries if e.kind == "route"])
    assert [e.program for e in found[0]] == ["bank", "shop"]
    assert found[0] == found[1]


def test_every_route_with_no_known_function_is_listed_at_its_line(tmp_path: Path) -> None:
    """Two nested groups may both register ``GET /list`` in one file."""
    routes = [Route("GET", "/list", "axum", "src/routes.rs", line) for line in (3, 9)]
    builder, parsed = _build(tmp_path, {"src/routes.rs": "fn routes() {}\n"}, routes)
    listed = [e for e in entries_of_run(builder, parsed).entries if e.kind == "route"]
    assert [(e.name, e.file, e.line) for e in listed] == [
        ("GET /list", "src/routes.rs", 3),
        ("GET /list", "src/routes.rs", 9),
    ]


def test_a_route_counts_where_the_server_registers_it(tmp_path: Path) -> None:
    """In an example folder the server loads, but not in an example nothing loads."""
    files = {
        "shop/server.py": "from shop.example import items\nfrom docs import pages\n",
        "shop/__init__.py": "",
        "shop/example/__init__.py": "",
        "shop/example/items.py": "def items():\n    return []\n",
        "docs/__init__.py": "",
        "docs/pages.py": "def pages():\n    return ''\n",
        "examples/echo/app.py": "def echo():\n    return ''\n",
    }
    routes = [
        Route("GET", path, "flask", file, 1, handler_symbol_id=handler)
        for path, file, handler in (
            ("/items", "shop/example/items.py", "shop/example/items.py::items"),
            ("/docs", "shop/server.py", "docs/pages.py::pages"),
            ("/echo", "examples/echo/app.py", "examples/echo/app.py::echo"),
        )
    ]
    listed = _listed(tmp_path, files, routes)
    assert {name for kind, name in listed if kind == "route"} == {"GET /items", "GET /docs"}


def test_a_vercel_cron_and_a_wrangler_cron_are_jobs_on_their_targets(tmp_path: Path) -> None:
    files = {
        "pages/api/cleanup.ts": "export default function handler(req, res) {\n  res.end('ok')\n}\n",
        "vercel.json": (
            '{\n  "crons": [\n    {"path": "/api/cleanup", "schedule": "0 5 * * *"}\n  ]\n}\n'
        ),
        "worker/index.ts": "export async function scheduled(event, env, ctx) {\n  return null\n}\n",
        "worker/wrangler.toml": (
            'name = "worker"\nmain = "index.ts"\n\n[triggers]\ncrons = ["0 7 * * 1"]\n'
        ),
    }
    route = Route(
        "GET",
        "/api/cleanup",
        "next-pages",
        "pages/api/cleanup.ts",
        1,
        "pages/api/cleanup.ts::handler",
    )
    builder, parsed = _build(tmp_path, files, [route])
    entries = entries_of_run(builder, parsed).entries
    assert [(e.name, e.node, e.file, e.line, e.source) for e in entries if e.kind == "job"] == [
        ("0 5 * * *", "pages/api/cleanup.ts::handler", "pages/api/cleanup.ts", 1, "vercel.json:3"),
        (
            "0 7 * * 1",
            "worker/index.ts::scheduled",
            "worker/index.ts",
            1,
            "worker/wrangler.toml:5",
        ),
    ]
    assert [(e.kind, e.name) for e in entries if e.kind != "job"] == [("route", "GET /api/cleanup")]


def test_a_vercel_cron_with_no_matching_route_is_skipped(tmp_path: Path) -> None:
    files = {
        "pages/api/cleanup.ts": "export default function handler() {}\n",
        "vercel.json": '{"crons": [{"path": "/api/missing", "schedule": "0 5 * * *"}]}',
    }
    route = Route(
        "GET",
        "/api/cleanup",
        "next-pages",
        "pages/api/cleanup.ts",
        1,
        "pages/api/cleanup.ts::handler",
    )
    builder, parsed = _build(tmp_path, files, [route])
    assert [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"] == []


def test_a_wrangler_worker_without_a_scheduled_handler_is_skipped(tmp_path: Path) -> None:
    files = {
        "worker/index.ts": "export default { fetch() { return new Response('ok') } }\n",
        "worker/wrangler.toml": 'main = "index.ts"\n[triggers]\ncrons = ["0 7 * * 1"]\n',
    }
    builder, parsed = _build(tmp_path, files)
    assert [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"] == []


def test_two_vercel_projects_with_the_same_path_join_their_own_route(tmp_path: Path) -> None:
    files = {
        "one/pages/api/cleanup.ts": "export default function oneHandler() {}\n",
        "one/vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 1 * * *"}]}',
        "two/pages/api/cleanup.ts": "export default function twoHandler() {}\n",
        "two/vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 2 * * *"}]}',
    }
    routes = [
        Route(
            "GET",
            "/api/cleanup",
            "next-pages",
            f"{name}/pages/api/cleanup.ts",
            1,
            f"{name}/pages/api/cleanup.ts::{name}Handler",
        )
        for name in ("one", "two")
    ]
    builder, parsed = _build(tmp_path, files, routes)
    jobs = [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"]
    assert [(e.name, e.node, e.source) for e in jobs] == [
        ("0 1 * * *", "one/pages/api/cleanup.ts::oneHandler", "one/vercel.json:1"),
        ("0 2 * * *", "two/pages/api/cleanup.ts::twoHandler", "two/vercel.json:1"),
    ]


def test_a_root_vercel_cron_does_not_join_a_nested_projects_route(tmp_path: Path) -> None:
    files = {
        "vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 1 * * *"}]}',
        "one/vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 2 * * *"}]}',
        "one/pages/api/cleanup.ts": "export default function handler() {}\n",
    }
    route = Route(
        "GET",
        "/api/cleanup",
        "next-pages",
        "one/pages/api/cleanup.ts",
        1,
        "one/pages/api/cleanup.ts::handler",
    )
    builder, parsed = _build(tmp_path, files, [route])
    jobs = [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"]
    assert [(e.name, e.node, e.source) for e in jobs] == [
        ("0 2 * * *", "one/pages/api/cleanup.ts::handler", "one/vercel.json:1"),
    ]


def test_a_scheduled_job_seed_in_a_vendored_file_is_not_listed(tmp_path: Path) -> None:
    files = {
        ".gitattributes": "vendor/** linguist-vendored\n",
        "vendor/tasks.py": (
            "from celery import shared_task\n\n@shared_task\ndef cleanup():\n    return 1\n"
        ),
    }
    builder, parsed = _build(tmp_path, files)
    assert [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"] == []


def test_a_root_vercel_cron_does_not_join_another_services_route(tmp_path: Path) -> None:
    files = {
        "vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 1 * * *"}]}',
        "apps/api/package.json": '{"name": "api"}\n',
        "apps/api/pages/api/cleanup.ts": "export default function handler() {}\n",
    }
    route = Route(
        "GET",
        "/api/cleanup",
        "next-pages",
        "apps/api/pages/api/cleanup.ts",
        1,
        "apps/api/pages/api/cleanup.ts::handler",
    )
    builder, parsed = _build(tmp_path, files, [route])
    entries = collect_entries(
        builder.graph(),
        files=[p.file_info for p in parsed],
        routes=[route],
        read=line_reader(tmp_path, None),
        repo_root=tmp_path,
        services=RepoServices.from_paths(["apps/api/package.json"]),
    ).entries
    assert [e for e in entries if e.kind == "job"] == []


def test_an_excluded_projects_vercel_file_still_owns_its_routes(tmp_path: Path) -> None:
    files = {
        "vercel.json": '{"crons": [{"path": "/api/cleanup", "schedule": "0 1 * * *"}]}',
        "examples/demo/vercel.json": (
            '{"crons": [{"path": "/api/cleanup", "schedule": "0 2 * * *"}]}'
        ),
        "examples/demo/pages/api/cleanup.ts": "export default function handler() {}\n",
    }
    route = Route(
        "GET",
        "/api/cleanup",
        "next-pages",
        "examples/demo/pages/api/cleanup.ts",
        1,
        "examples/demo/pages/api/cleanup.ts::handler",
    )
    builder, parsed = _build(tmp_path, files, [route])
    entries = entries_of_run(builder, parsed).entries
    assert [e for e in entries if e.kind == "job"] == []


def test_two_wrangler_crons_on_one_line_do_not_reuse_an_earlier_line(tmp_path: Path) -> None:
    files = {
        "worker/index.ts": "export async function scheduled() {\n  return null\n}\n",
        "worker/wrangler.toml": (
            'name = "worker"\n# 0 8 * * 1 runs daily\nmain = "index.ts"\n'
            '[triggers]\ncrons = ["0 7 * * 1", "0 8 * * 1"]\n'
        ),
    }
    builder, parsed = _build(tmp_path, files)
    jobs = [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"]
    assert [(e.name, e.source) for e in jobs] == [
        ("0 7 * * 1", "worker/wrangler.toml:5"),
        ("0 8 * * 1", "worker/wrangler.toml:5"),
    ]


def test_a_wrangler_jsonc_cron_joins_its_scheduled_handler(tmp_path: Path) -> None:
    files = {
        "worker/src/index.ts": "export function scheduled() {}\n",
        "worker/wrangler.jsonc": (
            '{\n  // deployed worker\n  "main": "src/index.ts",\n'
            '  "triggers": {"crons": ["*/5 * * * *"],},\n}\n'
        ),
    }
    builder, parsed = _build(tmp_path, files)
    (job,) = [e for e in entries_of_run(builder, parsed).entries if e.kind == "job"]
    assert (job.name, job.node, job.file, job.source) == (
        "*/5 * * * *",
        "worker/src/index.ts::scheduled",
        "worker/src/index.ts",
        "worker/wrangler.jsonc:4",
    )


def test_a_dotnet_project_is_one_program(tmp_path: Path) -> None:
    project = '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><OutputType>Exe</OutputType></PropertyGroup></Project>'
    platform = "namespace Shop;\npublic class Program {\n    static void Main(string[] args) {\n        Run(args);\n    }\n}\n"
    listed = _listed(
        tmp_path,
        {
            "Shop/Shop.csproj": project,
            "Shop/Program.cs": "var app = Build();\napp.Run();\n",
            "Shop/Platforms/iOS/Program.cs": platform,
            "Shop/Platforms/Tizen/Program.cs": platform,
            "Admin/Admin.csproj": project,
            "Admin/Program.cs": "var app = Build();\napp.Run();\n",
        },
    )
    programs = {name: node for (kind, name), node in listed.items() if kind == "program"}
    assert programs == {"Shop": "Shop/Program.cs", "Admin": "Admin/Program.cs"}


ROUTES_PY = """from db import load


def show(id):
    return render(load(id))


def render(row):
    return clean(row)


def clean(row):
    return escape(trim(row))


def trim(row):
    return row


def escape(row):
    return row
"""
DB_PY = """def load(id):
    return connect(id)


def connect(id):
    return id


class Store:
    def __init__(self, id):
        self.rows = load(id)
        self.open()

    def open(self):
        return connect(1)
"""


def test_flow_pages_start_at_known_entries_only(tmp_path: Path) -> None:
    """``Store`` has a longer walk, but it is a constructor and not on the list."""
    route = Route(
        "GET", "/rows/{param}", "flask", "routes.py", 4, handler_symbol_id="routes.py::show"
    )
    builder, parsed = _build(tmp_path, {"routes.py": ROUTES_PY, "db.py": DB_PY}, [route])
    plans = plans_for_index(builder, parsed)
    assert [(p.kind, p.entry_id) for p in plans] == [("route", "routes.py::show")]


def test_routes_with_no_known_function_get_no_page_of_their_own(tmp_path: Path) -> None:
    """The code at the top of the file belongs to every route in it."""
    inline = [Route("GET", p, "express", "routes.py", 1) for p in ("/a", "/b")]
    builder, parsed = _build(tmp_path, {"routes.py": ROUTES_PY, "db.py": DB_PY}, inline)
    assert ("route", "GET /a") in {
        (e.kind, e.name) for e in entries_of_run(builder, parsed).entries
    }
    assert "route" not in {p.kind for p in plans_for_index(builder, parsed)}


def test_a_rust_test_inside_a_source_file_is_never_listed(tmp_path: Path) -> None:
    source = """pub fn list() {}

#[cfg(test)]
mod checks {
    #[tokio::test]
    async fn removes_and_restores() {
        super::list();
    }

    mod nested {
        pub fn deep() {}
    }

    struct Fake;
    impl Fake {
        fn serve(&self) {}
    }
}
"""
    node = "src/log.rs::checks::removes_and_restores"
    routes = [
        Route("GET", "/x", "axum", "src/log.rs", 6, handler_symbol_id=node),
        Route("GET", "/list", "axum", "src/log.rs", 1, handler_symbol_id="src/log.rs::list"),
        # A test's own router, over a handler that ships.
        Route("GET", "/only", "axum", "src/log.rs", 7, handler_symbol_id="src/log.rs::list"),
    ]
    cargo = '[package]\nname = "log"\nversion = "0.1.0"\n'
    builder, parsed = _build(tmp_path, {"Cargo.toml": cargo, "src/log.rs": source}, routes)
    assert node in builder.graph()
    listed = entries_of_run(builder, parsed).entries
    assert [(e.name, e.node) for e in listed if e.kind == "route"] == [
        ("GET /list", "src/log.rs::list")
    ]
    functions = {n for n, a in builder.graph().nodes(data=True) if a.get("kind") in FUNCTIONS}
    assert {n for n in functions if not is_test_symbol(builder.graph(), n)} == {"src/log.rs::list"}
    assert len(functions) == 4


def test_a_manifest_command_whose_file_the_graph_does_not_hold_is_listed_by_file(
    tmp_path: Path,
) -> None:
    """A graph read back from the store may be older than the files parsed beside it."""
    builder, parsed = _build(
        tmp_path,
        {
            "pyproject.toml": '[project]\nname = "t"\n\n[project.scripts]\nt = "t.cli:main"\n',
            "t/cli.py": "def main():\n    pass\n",
        },
    )
    builder.graph().remove_nodes_from(["t/cli.py", "t/cli.py::main"])
    assert [e.node for e in entries_of_run(builder, parsed).entries] == ["t/cli.py"]


def test_a_run_without_routes_has_no_list_rather_than_a_shorter_one(tmp_path: Path) -> None:
    builder, parsed = _build(tmp_path, {"a.py": "def f():\n    pass\n"})
    assert entries_of_run(builder, parsed) == EntryList((), {})
    builder.held_routes = None
    assert entries_of_run(builder, parsed) is None


@pytest.mark.parametrize("stored", [None, "", "[]", '["src/main.py"]', '{"version": 0}'])
def test_a_column_no_list_was_written_to_is_not_an_empty_list(stored: str | None) -> None:
    assert parse_entries(stored) is None


def test_a_cut_list_keeps_the_full_counts(monkeypatch, tmp_path: Path) -> None:
    from repowise.core.entries import store

    monkeypatch.setattr(store, "MAX_STORED", 1)
    routes = [Route("GET", f"/{n}", "flask", "a.py", n) for n in range(3)]
    builder, parsed = _build(tmp_path, {"a.py": "x = 1\n"}, routes)
    listed = parse_entries(dump_entries(entries_of_run(builder, parsed)))
    assert (len(listed.entries), listed.counts) == (1, {"route": 3})


def test_a_cut_takes_from_the_largest_kinds_only(monkeypatch) -> None:
    from repowise.core.entries import store

    monkeypatch.setattr(store, "MAX_STORED", 10)
    sizes = {"program": 2, "route": 40, "tool": 3, "ui_page": 9}
    entries = tuple(Entry(f"{k}{n}", k, f"{k}{n:02}") for k in sizes for n in range(sizes[k]))
    listed = parse_entries(dump_entries(EntryList(entries, sizes)))
    kept = [e.kind for e in listed.entries]
    assert {k: kept.count(k) for k in sizes} == {"program": 2, "route": 3, "tool": 2, "ui_page": 3}
    assert listed.counts == sizes
    assert kept == sorted(kept, key=list(sizes).index)


# -- stored by a run ------------------------------------------------------------

REPO = {
    "pyproject.toml": PYPROJECT.format("tool.cli"),
    "tool/__init__.py": "",
    "tool/cli.py": CLI,
    "tool/api.py": "from fastapi import FastAPI\n\napp = FastAPI()\n\n\n@app.get('/rows')\ndef rows():\n    return []\n",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _index(repo: Path) -> None:
    asyncio.run(index_repo_full(repo))
    save_state(repo, {"last_sync_commit": _git(repo, "rev-parse", "HEAD"), "docs_enabled": False})


def _update(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    result = CliRunner().invoke(cli, ["update", str(repo), "--no-workspace"])
    assert result.exit_code == 0, result.output
    release_update_lock(repo)  # held until the process exits


def _with_store(repo: Path, step: Callable[[Any, str], Awaitable[Any]]) -> Any:
    async def go() -> Any:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                return await step(session, await session.scalar(select(Repository.id)))
        finally:
            await engine.dispose()

    return asyncio.run(go())


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _write(root, REPO)
    (root / ".git" / "info" / "exclude").write_text(".repowise/\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "initial")
    return root


def test_an_update_stores_the_list_a_full_index_stores(repo: Path) -> None:
    def stored() -> EntryList:
        return _with_store(repo, load_entries)

    _index(repo)
    first = stored()
    assert {"program", "command", "route"} <= set(first.counts)
    roots = _with_store(repo, load_stored_roots)
    assert {e.node for e in first.entries if e.kind == "route"} <= roots.route_handlers

    edits = {
        "a route and a command added": {
            "tool/api.py": REPO["tool/api.py"]
            + "\n\n@app.post('/rows')\ndef add():\n    return 1\n",
            "tool/cli.py": REPO["tool/cli.py"] + "\n\n@cli.command()\ndef push():\n    run()\n",
        },
        "the script renamed in the manifest": {
            "pyproject.toml": REPO["pyproject.toml"].replace("tool = ", "kit = "),
        },
        "a second command file": {"tool/jobs.py": REPO["tool/cli.py"].replace("sync", "pull")},
        "that file marked vendored": {".gitattributes": "tool/jobs.py linguist-vendored\n"},
        "a file no entry is in": {"notes.md": "# Notes\n"},
        "another project's file": {
            "vendors/kit/pull.py": REPO["tool/cli.py"].replace("sync", "pull")
        },
        "its license beside it": {"vendors/kit/LICENSE": MIT},
        "a file made by hand": {"tool/pb.py": REPO["tool/cli.py"].replace("sync", "emit")},
        "that file generated": {
            "tool/pb.py": PY_BANNER + REPO["tool/cli.py"].replace("sync", "emit")
        },
    }
    ours = {
        "a second command file": "tool/jobs.py",
        "another project's file": "vendors/kit/pull.py",
        "a file made by hand": "tool/pb.py",
    }
    for what, edit in edits.items():
        _write(repo, edit)
        for rules in (_linguist_rules, _is_project_dir, _has_license_file):
            rules.cache_clear()  # read once per process
        _update(repo, what)
        updated = stored()
        listed_files = {e.file for e in updated.entries}
        assert listed_files & {*ours.values()} == ({ours[what]} if what in ours else set()), what
        _index(repo)
        assert updated == stored(), what
    names = {(e.kind, e.name) for e in stored().entries}
    assert {("route", "POST /rows"), ("command", "kit push"), ("program", "kit")} <= names
    assert json.loads(dump_entries(stored()))["version"] == 1


def test_pages_written_again_from_the_store_know_the_same_entries(repo: Path) -> None:
    """The graph read back has no file texts, and a banner or a license is read from one."""
    command = REPO["tool/cli.py"]
    _write(
        repo,
        {
            "vendors/kit/LICENSE": MIT,
            "vendors/kit/pull.py": command.replace("sync", "pull"),
            "tool/pb.py": PY_BANNER + command.replace("sync", "emit"),
        },
    )
    _index(repo)
    stored = _with_store(repo, load_entries)
    assert "command" in stored.counts
    assert not {"vendors/kit/pull.py", "tool/pb.py"} & {e.file for e in stored.entries}

    async def read_back(session: Any, repo_id: str) -> GraphBuilder:
        return await rehydrate_graph_builder(session, repo_id, repo)

    parsed, _, _ = reparse_repo(repo, [])
    assert entries_of_run(_with_store(repo, read_back), parsed) == stored


def test_an_update_that_deletes_the_last_source_file_empties_the_list(repo: Path) -> None:
    _index(repo)
    assert _with_store(repo, load_entries).entries
    for rel in REPO:
        (repo / rel).unlink()
    _write(repo, {"notes.md": "# Notes\n"})
    _update(repo, "only notes left")
    assert _with_store(repo, load_entries) == EntryList()


def test_an_update_that_cannot_read_the_routes_keeps_the_stored_list(
    repo: Path, monkeypatch
) -> None:
    _index(repo)
    before = _with_store(repo, load_entries)
    assert before.counts["route"]

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no routes")

    monkeypatch.setattr(repo_routes, "read_routes", broken)
    # A list built again over the stored routes would lose the command.
    _write(
        repo,
        {
            "tool/api.py": REPO["tool/api.py"]
            + "\n\n@app.post('/rows')\ndef add():\n    return 1\n",
            "tool/cli.py": REPO["tool/cli.py"].replace("@cli.command()", ""),
        },
    )
    _update(repo, "a route added, a command removed")
    assert _with_store(repo, load_entries) == before
