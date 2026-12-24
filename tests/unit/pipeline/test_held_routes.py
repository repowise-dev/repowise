"""The routes a run reads before generation are the ones its stored index gives.

Each case indexes a real repo and compares the stored rows with a fresh read of
the stored index: same routes, one read per run, on a full index and on updates.
"""

from __future__ import annotations

import asyncio
import dataclasses
import pickle
import subprocess
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from sqlalchemy import select

from repowise.cli.helpers import save_state
from repowise.cli.main import cli
from repowise.core.code_origin import _linguist_rules
from repowise.core.persistence.crud import list_http_routes, stored_routes_fingerprint
from repowise.core.persistence.models import Repository
from repowise.core.pipeline import held_routes, run_pipeline
from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.update_lock import release_update_lock
from repowise.core.workspace import repo_routes
from repowise.core.workspace.config import WORKSPACE_CONFIG_FILENAME
from repowise.core.workspace.extractors.http.file_reads import ROUTE_READS_FILENAME
from repowise.core.workspace.registry import open_repo_db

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


def _update(repo: Path, message: str = "edit") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    result = CliRunner().invoke(cli, ["update", str(repo), "--no-workspace"])
    assert result.exit_code == 0, result.output
    release_update_lock(repo)  # held until the process exits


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
        assert reads == [True], what
        updated = _stored(repo)
        assert _paths(updated) == served, what
        assert updated == _reread(repo), what
    # Origins are judged as a full index judges them, also of a file the diff does not name.
    _write(repo, {".gitattributes": "plugin/** linguist-vendored\n", "api/app.py": APP})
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


def test_a_run_that_cannot_promise_the_stored_rows_holds_none(repo: Path, monkeypatch) -> None:
    runs = []
    real = held_routes.hold_routes_of_run

    async def kept(run: Any) -> None:
        runs.append(run)
        await real(run)

    monkeypatch.setattr(held_routes, "hold_routes_of_run", kept)
    asyncio.run(run_pipeline(repo))
    (run,) = runs
    assert run.graph_builder.held_routes is not None
    for change in (
        {"skip_index": True},  # resumed: the graph is the store's
        {"test_run": True},
        {"parsed_files": run.parsed_files[:-1]},
    ):
        run.graph_builder.held_routes = None
        asyncio.run(real(dataclasses.replace(run, **change)))
        assert run.graph_builder.held_routes is None, change

    builder = run.graph_builder
    builder.traversed_file_paths = {info.path for info in run.file_infos}

    def update(parsed_files: list[Any]) -> Any:
        builder.held_routes = None
        asyncio.run(
            held_routes.hold_routes_of_update(repo, [], builder, parsed_files, run.source_map)
        )
        return builder.held_routes

    assert update(run.parsed_files) is not None
    assert update(run.parsed_files[:-1]) is None
    ungrammared = dataclasses.replace(run.parsed_files[0], grammar_missing=True)
    assert update([ungrammared, *run.parsed_files[1:]]) is None
    builder.build_units = dataclasses.replace(
        builder.build_units, failed_ecosystems=frozenset({"npm"})
    )
    assert update(run.parsed_files) is None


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


@pytest.mark.parametrize("stale", ["fingerprint", "handler"])
def test_held_rows_the_store_does_not_match_are_read_again(repo: Path, reads, stale: str) -> None:
    """Services or excludes that changed since the read, or a handler with no symbol row."""
    _index(repo)
    reads.clear()
    before = _stored(repo)

    async def step(session: Any, repo_id: str) -> None:
        current = await stored_routes_fingerprint(session, repo_id)
        read = repo_routes.HeldRoutes(
            (repo_routes.Route("GET", "/x", "a.py", 1, "f", handler_symbol_id="a.py::gone"),)
            if stale == "handler"
            else (),
            current if stale == "handler" else "another",
        )
        await repo_routes.refresh_route_table(session, repo_id, repo, read=read)
        await session.commit()
        assert await stored_routes_fingerprint(session, repo_id) == current

    _with_store(repo, step)
    assert reads == [False]
    assert _stored(repo) == before
