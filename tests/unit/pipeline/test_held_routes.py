"""The routes a run reads before generation are the ones its stored index gives.

Each case indexes a real repo and compares the stored rows with a fresh read of
the stored index: same routes, one read per run, on a full index and on updates.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import pickle
import subprocess
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from click.testing import CliRunner
from sqlalchemy import select, update

from repowise.cli.helpers import save_state
from repowise.cli.main import cli
from repowise.core import code_origin
from repowise.core.analysis import health
from repowise.core.analysis.execution_graph import is_excluded_execution_path
from repowise.core.code_origin import _linguist_rules
from repowise.core.ingestion import ASTParser
from repowise.core.persistence.crud import list_http_routes, stored_routes_fingerprint
from repowise.core.persistence.models import HealthFileMetric, Repository
from repowise.core.pipeline import held_routes, run_pipeline
from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.pipeline.phases import ingestion
from repowise.core.update_lock import release_update_lock
from repowise.core.workspace import repo_contracts, repo_routes
from repowise.core.workspace.config import WORKSPACE_CONFIG_FILENAME
from repowise.core.workspace.extractors.http.file_reads import ROUTE_READS_FILENAME
from repowise.core.workspace.registry import open_repo_db
from repowise.core.workspace.repo_index import RepoIndex

GIN = '"github.com/gin-gonic/gin"'

FILES = {
    "go.mod": "module example.com/app\n\ngo 1.22\n",
    "main.go": f"""package main

import (
	{GIN}

	"example.com/app/plugin"
	"example.com/app/system"
)

func main() {{
	r := gin.Default()
	system.InitBase(r)
	plugin.Mount(r)
	r.Run()
}}
""",
    "system/base.go": f"""package system

import {GIN}

func base(c *gin.Context) {{}}

func InitBase(r *gin.Engine) {{
	r.GET("/base", base)
}}
""",
    # The copy no one mounts: only a test calls it.
    "system/skills.go": f"""package system

import {GIN}

func skills(c *gin.Context) {{}}

func InitSkills(r *gin.Engine) {{
	r.GET("/dead", skills)
}}
""",
    "system/skills_test.go": """package system

import "testing"

func TestSkills(t *testing.T) {
	InitSkills(nil)
}
""",
    "plugin/skills.go": f"""package plugin

import {GIN}

func tools(c *gin.Context) {{}}

func InitSkills(r *gin.Engine) {{
	r.GET("/tools", tools)
}}

func Mount(r *gin.Engine) {{
	InitSkills(r)
}}
""",
    "api/app.py": """from fastapi import FastAPI

app = FastAPI()


@app.get("/users")
def list_users():
    return []
""",
    "api/pyproject.toml": '[project]\nname = "api"\nversion = "1"\n',
    "web/handlers.js": "exports.list = function (req, res) {};\n",
    "web/app.js": """const express = require('express');
const handlers = require('./handlers');
const app = express();
app.get('/items', handlers.list);
""",
    "openapi.yaml": """openapi: 3.0.0
info: {title: Pets, version: '1'}
paths:
  /pets:
    get:
      operationId: listPets
      responses:
        '200': {description: ok}
""",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write(repo: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "T")
    _write(root, FILES)
    (root / ".git" / "info" / "exclude").write_text(".repowise/\n")
    _git(root, "add", ".")
    _git(root, "commit", "-m", "initial")
    return root


@pytest.fixture
def reads(monkeypatch) -> list[bool]:
    """One entry per route read, true when it read the run's own graph."""
    seen: list[bool] = []
    real = repo_routes.read_routes

    async def counted(root, index, *args):
        seen.append(index.graph is not None)
        return await real(root, index, *args)

    monkeypatch.setattr(repo_routes, "read_routes", counted)
    return seen


def _with_store(repo: Path, step: Callable[[Any, str], Awaitable[Any]]) -> Any:
    async def go() -> Any:
        engine, sessions = await open_repo_db(repo)
        try:
            async with sessions() as session:
                repo_id = await session.scalar(select(Repository.id))
                return await step(session, repo_id)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _stored(repo: Path) -> list[repo_routes.Route]:
    return sorted(_with_store(repo, list_http_routes), key=lambda r: r.key)


def _reread(repo: Path) -> list[repo_routes.Route]:
    """What a read of the stored index gives."""

    async def step(session: Any, repo_id: str) -> Any:
        services = await repo_routes._stored_services(session, repo_id)
        return await repo_routes._read_stored_index(
            session, repo_id, repo, services, "", None, None
        )

    return sorted(_with_store(repo, step).routes, key=lambda r: r.key)


def _index(repo: Path) -> None:
    asyncio.run(index_repo_full(repo))
    save_state(repo, {"last_sync_commit": _git(repo, "rev-parse", "HEAD"), "docs_enabled": False})


def _update(repo: Path, message: str = "edit", dirty: dict[str, str] | None = None) -> None:
    """Commit what was written and update; *dirty* files are edited after the commit."""
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    _write(repo, dirty or {})
    result = CliRunner().invoke(cli, ["update", str(repo), "--no-workspace"])
    assert result.exit_code == 0, result.output
    release_update_lock(repo)  # held until the process exits


def _never_parse(monkeypatch, path: str) -> list[str]:
    """Make *path* fail to parse; returns the paths refused so far."""
    real = ASTParser.parse_file
    refused: list[str] = []

    def parse(self: ASTParser, info: Any, *args: Any, **kwargs: Any) -> Any:
        if info.path == path:
            refused.append(path)
            raise ValueError("cannot parse")
        return real(self, info, *args, **kwargs)

    def no_pool(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("no worker processes")

    monkeypatch.setattr(ASTParser, "parse_file", parse)
    # A worker process would not see the patch above; without a pool files parse here.
    monkeypatch.setattr(ingestion, "run_with_deadline", no_pool)
    return refused


def _paths(routes: list[repo_routes.Route]) -> set[str]:
    return {r.path for r in routes}


def test_a_full_index_stores_the_routes_it_read_before_generation(
    repo: Path, reads, monkeypatch
) -> None:
    from repowise.core.pipeline._run import generation

    seen = []
    real = generation.run_generation_phase

    async def generating(run: Any) -> None:
        seen.append(len(run.graph_builder.held_routes.routes))
        await real(run)

    monkeypatch.setattr(generation, "run_generation_phase", generating)
    _index(repo)
    assert reads == [True]
    assert seen == [4]
    stored = _stored(repo)
    assert _paths(stored) == {"/base", "/tools", "/users", "/items"}
    handlers = {r.path: r.handler_symbol_id for r in stored}
    assert handlers["/base"] == "system/base.go::base"
    assert handlers["/items"] == "web/handlers.js::list"
    assert {r.path: r.service for r in stored}["/users"] == "api"
    assert stored == _reread(repo)


APP = FILES["api/app.py"]
ACTIX = """use actix_web::{web, App};

pub fn app() -> App {
    App::new().route("/ping", web::get().to(ping))
}

pub async fn ping() {}
"""
ACTIX_SCOPE = """use actix_web::{web, App};
mod pings;

pub fn app() -> App {
    App::new().service(web::scope("/api").configure(pings::routes))
}
"""
ACTIX_PINGS = """use actix_web::web;

pub fn routes(cfg: &mut web::ServiceConfig) {
    cfg.service(web::resource("/ping").route(web::get().to(ping)));
}

pub async fn ping() {}
"""
MOUNTED = FILES["main.go"].replace("\tr.Run()", "\tsystem.InitSkills(r)\n\tr.Run()")

#: (what an update brings, the files it writes or deletes, the paths then served). Each builds on
#: the one before.
EDITS: list[tuple[str, dict[str, str | None], set[str]]] = [
    (
        "a handler renamed in another file than its route",
        {"web/handlers.js": "exports.all = function (req, res) {};\n"},
        {"/base", "/tools", "/users", "/items"},
    ),
    (
        "a file moved, its route renamed",
        {"api/app.py": None, "api/server.py": APP.replace("/users", "/people")},
        {"/base", "/tools", "/people", "/items"},
    ),
    (
        "production code calling the copy only a test called",
        {"main.go": MOUNTED},
        {"/base", "/tools", "/dead", "/people", "/items"},
    ),
    (
        "that call gone",
        {"main.go": FILES["main.go"]},
        {"/base", "/tools", "/people", "/items"},
    ),
    (
        "a file moved into tests, another now generated",
        {
            "api/server.py": None,
            "tests/api/server.py": APP,
            "system/base.go": "// Code generated by gen. DO NOT EDIT.\n" + FILES["system/base.go"],
        },
        {"/tools", "/items"},
    ),
    ("a route file deleted", {"web/app.js": None}, {"/tools"}),
    ("a Rust route added", {"rs/src/main.rs": ACTIX}, {"/tools", "/ping"}),
    (
        "its function now for tests only",
        {"rs/src/main.rs": ACTIX.replace("pub fn app", "#[cfg(test)]\npub fn app")},
        {"/tools"},
    ),
    (
        "a Rust route under another file's scope",
        {"rs/src/main.rs": ACTIX_SCOPE, "rs/src/pings.rs": ACTIX_PINGS},
        {"/tools", "/api/ping"},
    ),
    (
        "that scope moved, in the other file only",
        {"rs/src/main.rs": ACTIX_SCOPE.replace("/api", "/v2")},
        {"/tools", "/v2/ping"},
    ),
    (
        "the function it named now called something else",
        {"rs/src/pings.rs": ACTIX_PINGS.replace("fn routes", "fn all_routes")},
        {"/tools", "/ping"},
    ),
]


def test_every_update_stores_what_its_stored_index_gives(repo: Path, reads) -> None:
    _index(repo)
    for what, edit, served in EDITS:
        reads.clear()
        for rel, text in edit.items():
            if text is None:
                (repo / rel).unlink()
        _write(repo, {rel: text for rel, text in edit.items() if text is not None})
        _update(repo, what)
        # The store keeps the symbols of a generated file, which the run no longer walks.
        generated = "DO NOT EDIT" in (repo / "system/base.go").read_text(encoding="utf-8")
        assert reads == ([True, False] if generated else [True]), what
        updated = _stored(repo)
        assert _paths(updated) == served, what
        assert updated == _reread(repo), what
    # Origins are judged as a full index judges them, also of a file the diff does not name.
    _write(repo, {".gitattributes": "plugin/** linguist-vendored\n"})
    _linguist_rules.cache_clear()  # kept for the life of a process
    _update(repo, "a folder marked vendored")
    updated = _stored(repo)
    assert "/tools" not in _paths(updated)
    _index(repo)
    assert updated == _stored(repo)


def test_an_update_that_moves_no_route_reads_none_and_holds_the_stored_rows(
    repo: Path, reads, monkeypatch
) -> None:
    _index(repo)
    before = _stored(repo)
    reads.clear()
    held = []
    real = held_routes.routes_to_store
    monkeypatch.setattr(
        held_routes,
        "routes_to_store",
        lambda builder: (held.append(builder.held_routes), real(builder))[1],
    )
    _write(repo, {"README.md": "# App\n"})
    _update(repo)
    assert reads == []
    assert sorted(held[0].routes, key=lambda r: r.key) == before == _stored(repo)
    assert not held[0].fresh


def test_a_failed_read_leaves_the_index_to_read_the_store(repo: Path, reads, monkeypatch) -> None:
    def boom(*_args: Any) -> None:
        raise RuntimeError("no")

    monkeypatch.setattr(held_routes, "_run_index", boom)
    _index(repo)
    assert reads == [False]
    assert "/users" in _paths(_stored(repo))


def test_a_file_edited_after_the_read_is_stored_as_the_run_saw_it(
    repo: Path, reads, monkeypatch
) -> None:
    """The rows match the symbols beside them, and the next update has the edit in its diff."""
    from repowise.core.pipeline import persist

    real = persist.persist_pipeline_result

    async def edited(*args: Any, **kwargs: Any) -> Any:
        _write(repo, {"api/app.py": FILES["api/app.py"].replace("/users", "/people")})
        return await real(*args, **kwargs)

    monkeypatch.setattr(persist, "persist_pipeline_result", edited)
    _index(repo)
    assert "/users" in _paths(_stored(repo))
    _update(repo)
    updated = _stored(repo)
    assert "/people" in _paths(updated)
    assert updated == _reread(repo)
    assert reads[:2] == [True, True]


def test_held_routes_stay_in_the_run_that_read_them(repo: Path) -> None:
    result = asyncio.run(run_pipeline(repo))
    builder = result.graph_builder
    assert builder.held_routes.routes
    assert pickle.loads(pickle.dumps(builder)).held_routes is None
    builder._invalidate_metric_caches()
    assert builder.held_routes is None


def test_a_resumed_a_test_and_a_failed_run_hold_none_and_say_why(repo: Path, monkeypatch) -> None:
    runs = []
    real = held_routes.hold_routes_of_run

    async def kept(run: Any) -> None:
        runs.append(run)
        await real(run)

    monkeypatch.setattr(held_routes, "hold_routes_of_run", kept)
    asyncio.run(run_pipeline(repo))
    (run,) = runs
    builder = run.graph_builder
    assert builder.held_routes is not None
    assert builder.routes_not_held is None
    for change, reason in (({"skip_index": True}, "resumed run"), ({"test_run": True}, "test run")):
        builder.held_routes = builder.routes_not_held = None
        asyncio.run(real(dataclasses.replace(run, **change)))
        assert (builder.held_routes, builder.routes_not_held) == (None, reason)
    builder.routes_not_held = builder.build_units = None
    asyncio.run(real(run))
    assert builder.held_routes is None
    assert "no build units" in builder.routes_not_held


@pytest.mark.parametrize(
    "path", ["web/handlers.js", "api/app.py", "system/skills.go", "plugin/skills.go"]
)
def test_a_file_that_never_parses_does_not_stop_the_early_read(
    repo: Path, reads, monkeypatch, path: str
) -> None:
    """Its routes are the ones the stored index gives, on the full index and on updates."""
    refused = _never_parse(monkeypatch, path)
    _index(repo)
    assert refused
    assert reads == [True]
    assert _stored(repo) == _reread(repo)
    reads.clear()
    reads.clear()
    _write(repo, {"api/more.py": FILES["api/app.py"].replace("/users", "/more")})
    _update(repo)
    # The store has no rows of it, so the graph is known to be whole without a snapshot too.
    assert reads == [True]
    updated = _stored(repo)
    assert "/more" in _paths(updated)
    assert updated == _reread(repo)


def test_a_file_that_stops_parsing_keeps_the_rows_its_stored_symbols_give(
    repo: Path, reads, monkeypatch
) -> None:
    _index(repo)
    reads.clear()
    refused = _never_parse(monkeypatch, "api/app.py")
    _write(repo, {"api/app.py": FILES["api/app.py"].replace("/users", "/people")})
    _update(repo)
    assert refused
    # Read early for the pages, then against the symbols the store kept: no snapshot here,
    # so the graph is short of them.
    assert not (repo / ".repowise" / "graph_seed_edges.pkl").exists()
    assert reads == [True, False]
    updated = _stored(repo)
    assert "/people" in _paths(updated)
    assert updated == _reread(repo)


def test_a_file_that_stops_parsing_keeps_its_stored_origin(repo: Path, reads, monkeypatch) -> None:
    _index(repo)
    # The first update scores every file again, which later ones do only now and then.
    _write(repo, {"README.md": "# App\n"})
    _update(repo)
    reads.clear()

    async def judged_vendored(session: Any, repo_id: str) -> None:
        await session.execute(
            update(HealthFileMetric)
            .where(HealthFileMetric.file_path == "api/app.py")
            .values(code_origin="vendored")
        )
        await session.commit()

    _with_store(repo, judged_vendored)
    next((repo / ".repowise").rglob("parse_cache.pkl")).unlink()
    refused = _never_parse(monkeypatch, "api/app.py")
    _write(repo, {"api/more.py": FILES["api/app.py"].replace("/users", "/more")})
    _update(repo)
    assert refused
    assert reads == [True, False]
    updated = _stored(repo)
    assert "/users" not in _paths(updated)
    assert updated == _reread(repo)


def _forget_origins() -> None:
    """Both caches answer by path alone, for every later test of the process."""
    code_origin.path_origin.cache_clear()
    is_excluded_execution_path.cache_clear()


@pytest.fixture
def release_calling_api_docs() -> Iterator[Callable[[], None]]:
    """Installs a release that reads everything under ``api/`` as docs, until the test ends."""
    with pytest.MonkeyPatch.context() as patch:

        def install() -> None:
            bumped = health.HEALTH_ANALYZER_VERSION + 1
            for module in (health, health.version):
                patch.setattr(module, "HEALTH_ANALYZER_VERSION", bumped)
            patch.setattr(code_origin, "_is_docs_example", lambda _path, dirs, _root: "api" in dirs)
            _forget_origins()

        yield install
    _forget_origins()


def test_an_upgrade_that_moves_origins_does_not_hold_the_stored_rows(
    repo: Path, reads, release_calling_api_docs
) -> None:
    _index(repo)
    assert "/users" in _paths(_stored(repo))
    reads.clear()
    release_calling_api_docs()
    _write(repo, {"README.md": "# App\n"})
    _update(repo)
    updated = _stored(repo)
    # The run's own read judged by the origins the re-score then stored.
    assert reads == [True]
    assert _paths(updated) == {"/base", "/tools", "/items"}
    assert updated == _reread(repo)


def test_a_file_left_out_of_the_run_does_not_come_back_with_a_second_read(
    repo: Path, reads, monkeypatch
) -> None:
    _index(repo)
    assert "/users" in _paths(_stored(repo))
    reads.clear()
    refused = _never_parse(monkeypatch, "web/handlers.js")
    _write(
        repo,
        {
            ".repowiseIgnore": "api/\n",
            "web/handlers.js": FILES["web/handlers.js"] + "// edited\n",
        },
    )
    _update(repo)
    assert refused
    assert reads == [True, False]
    assert "/users" not in _paths(_stored(repo))


@pytest.mark.parametrize("contracts", ["on", "off", "workspace member"])
def test_the_repos_contracts_get_the_held_reads_once_the_rows_are_stored(
    repo: Path, reads, contracts: str
) -> None:
    left = repo / ".repowise" / ROUTE_READS_FILENAME
    left.parent.mkdir()
    if contracts == "off":
        (left.parent / "config.yaml").write_text("contracts:\n  in_repo: false\n")
    elif contracts == "workspace member":
        (repo.parent / WORKSPACE_CONFIG_FILENAME).write_text(
            f"version: 1\nrepos:\n  - {{path: {repo.name}, alias: app}}\n"
        )
    result = asyncio.run(run_pipeline(repo))
    assert (result.graph_builder.held_routes.reads is not None) == (contracts == "on")
    assert not left.exists()
    _index(repo)
    assert left.exists() == (contracts == "on")
    assert reads == [True, True]


def test_an_uncommitted_edit_reads_the_routes_against_the_stored_symbols(repo: Path, reads) -> None:
    """An update stores no symbols of a file it was not given, though the run parsed it."""
    _index(repo)
    reads.clear()
    _write(repo, {"web/app.js": FILES["web/app.js"].replace("/items", "/things")})
    _update(repo, dirty={"web/handlers.js": FILES["web/handlers.js"].replace("list", "show")})
    assert reads == [True, False]
    assert "/things" in _paths(_stored(repo))
    assert _stored(repo) == _reread(repo)


@pytest.mark.parametrize("stale", ["fingerprint", "index", "graph"])
def test_held_rows_the_store_does_not_match_are_read_again(repo: Path, reads, stale: str) -> None:
    """Services or excludes that changed since the read, other symbols, or a graph short of edges."""
    _index(repo)
    reads.clear()
    before = _stored(repo)

    async def step(session: Any, repo_id: str) -> None:
        current = await stored_routes_fingerprint(session, repo_id)
        index = await repo_routes._load_index(session, repo_id, repo)
        read = repo_routes.HeldRoutes(
            (),
            "another" if stale == "fingerprint" else current,
            index_fingerprint="another" if stale == "index" else index.fingerprint(),
            graph_whole=stale != "graph",
        )
        await repo_routes.refresh_route_table(session, repo_id, repo, read=read)
        await session.commit()
        assert await stored_routes_fingerprint(session, repo_id) == current

    _with_store(repo, step)
    assert reads == [False]
    assert _stored(repo) == before


def test_an_update_reads_the_stored_symbols_once_for_routes_and_contracts(
    repo: Path, monkeypatch
) -> None:
    """The contracts are the ones a run that reads them itself stores."""
    _index(repo)
    loads: list[str] = []
    real = RepoIndex._load_symbols

    async def counted(self: RepoIndex, repo_id: str) -> None:
        loads.append(repo_id)
        await real(self, repo_id)

    monkeypatch.setattr(RepoIndex, "_load_symbols", counted)
    _write(repo, {"web/app.js": FILES["web/app.js"].replace("/items", "/things")})
    _update(repo)
    assert len(loads) == 1

    def contracts() -> dict[str, Any]:
        stored = json.loads(repo_contracts.repo_contracts_path(repo).read_text("utf-8"))
        del stored["generated_at"], stored["repo_provenance"]
        return stored

    updated = contracts()
    assert "/things" in json.dumps(updated)
    repo_contracts.repo_contracts_path(repo).unlink()
    asyncio.run(repo_contracts.run_repo_contract_extraction(repo))
    assert len(loads) == 2
    assert contracts() == updated


def test_a_graph_read_back_from_the_store_holds_the_stored_routes(repo: Path, monkeypatch) -> None:
    """With the build units its services come from; a failed read holds none and raises nothing."""
    from repowise.core.build_units.services import services_of_build
    from repowise.core.ingestion import GraphBuilder
    from repowise.core.persistence.crud import build_units

    _index(repo)
    stored = _stored(repo)

    def held() -> GraphBuilder:
        builder = GraphBuilder(repo_path=repo)
        assert builder.build_units is None

        async def step(session: Any, repo_id: str) -> None:
            await held_routes.hold_stored_routes(session, repo_id, builder)

        _with_store(repo, step)
        return builder

    builder = held()
    assert sorted(builder.held_routes.routes, key=lambda r: r.key) == stored
    assert held_routes.routes_to_store(builder) is None
    assert services_of_build(builder) is not None

    async def broken(*_args: Any) -> None:
        raise RuntimeError("no units")

    monkeypatch.setattr(build_units, "load_build_units", broken)
    builder = held()
    assert builder.held_routes is None
    assert "no units" in builder.routes_not_held


@pytest.mark.parametrize(
    "path", ["full index", "test run", "update", "read back", "read back, failing"]
)
def test_a_run_without_routes_holds_the_last_entry_list(repo: Path, monkeypatch, path: str) -> None:
    """A failed read clears the stamp of the routes and leaves the stored list, so a graph
    read back after it (``generate --stale``) has no routes either."""
    from repowise.core.entries.store import load_entries
    from repowise.core.ingestion import GraphBuilder
    from repowise.core.persistence.crud import build_units, stamp_routes_fingerprint

    _index(repo)
    stored = _with_store(repo, load_entries)
    assert stored.entries

    async def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no read")

    builder = GraphBuilder(repo_path=repo)
    if path in ("full index", "test run"):
        run = SimpleNamespace(
            graph_builder=builder,
            repo_path=repo,
            skip_index=False,
            test_run=path == "test run",
        )
        asyncio.run(held_routes.hold_routes_of_run(run))
    elif path == "update":
        monkeypatch.setattr(held_routes, "_stored_if_unmoved", broken)
        asyncio.run(held_routes.hold_routes_of_update(repo, [], builder, [], {}))
    else:
        monkeypatch.setattr(build_units, "load_build_units", broken)

        async def read_back(session: Any, repo_id: str) -> None:
            if path == "read back":
                await stamp_routes_fingerprint(session, repo_id, None)
            await held_routes.hold_stored_routes(session, repo_id, builder)

        _with_store(repo, read_back)
    assert builder.held_routes is None
    assert builder.stored_entries == stored
