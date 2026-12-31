"""An index written under an older code origin rule, brought up to date by one update."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from sqlalchemy import text

from repowise.cli.commands.update_cmd.workspace import _repo_staleness
from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core import code_origin
from repowise.core.analysis.execution_graph import is_excluded_execution_path
from repowise.core.persistence.crud import http_routes
from repowise.core.pipeline import held_routes
from repowise.core.pipeline.full_index import index_repo_full
from repowise.core.pipeline.incremental import rescore
from repowise.core.repo_config import config_dependency_fingerprints, config_fingerprint
from repowise.core.workspace import repo_routes, statement_sites
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig
from repowise.core.workspace.contracts import CONTRACTS_VERSION
from repowise.core.workspace.update import (
    RepoUpdateResult,
    update_single_repo_index,
    update_workspace,
)
from repowise.core.workspace.update.workspace_pass import _repo_is_stale

_APP = """\
from flask import Flask, request
from shop import db

app = Flask(__name__)


@app.route("/{name}/items")
def items():
    db.execute("SELECT id FROM items")
    return eval(request.args["q"])
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _run(command: str, repo: Path) -> None:
    result = CliRunner().invoke(cli, [command, str(repo), "--index-only"], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _forget_paths() -> None:
    code_origin.path_origin.cache_clear()
    is_excluded_execution_path.cache_clear()


def _stored(repo: Path) -> dict[str, object]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        origins = dict(db.execute("SELECT file_path, code_origin FROM health_file_metrics"))
        routes = sorted(db.execute("SELECT method, path, file_path FROM http_routes"))
        sites = sorted(db.execute("SELECT file_path, line, name FROM statement_sites"))
        (listed,) = db.execute("SELECT entry_candidates_json FROM kg_project_meta").fetchone()
        findings = sorted(db.execute("SELECT file_path, kind, severity FROM security_findings"))
        # A table without a fingerprint is read again by the next update.
        read_with = [
            db.execute(f"SELECT fingerprint FROM {table}_stamp").fetchone()[0]
            for table in ("http_routes", "statement_sites")
        ]
    return {
        "origins": origins,
        "routes": routes,
        "sites": sites,
        "entries": sorted((e["name"], e["file"]) for e in json.loads(listed)["entries"]),
        "findings": findings,
        "read_with": read_with,
    }


def _stored_classifications(repo: Path) -> dict[str, tuple[bool, bool, str]]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT graph.node_id, graph.is_test, health.is_test, health.code_origin "
            "FROM graph_nodes AS graph "
            "JOIN health_file_metrics AS health "
            "ON health.repository_id = graph.repository_id "
            "AND health.file_path = graph.node_id "
            "WHERE graph.node_type = 'file' AND health.code_origin IS NOT NULL"
        )
        return {
            path: (bool(graph_test), bool(health_test), origin)
            for path, graph_test, health_test, origin in rows
        }


def _contracts(repo: Path) -> list[tuple[str, str, str]]:
    store = json.loads((repo / ".repowise" / "contracts.json").read_text(encoding="utf-8"))
    return sorted((c["role"], c["contract_id"], c["file_path"]) for c in store["contracts"])


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "shop"
    for folder, name in (("web", "shop"), ("web/samples/hello", "hello")):
        (root / folder).mkdir(parents=True)
        (root / folder / "app.py").write_text(_APP.format(name=name), encoding="utf-8")
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    (root / ".repowise").mkdir()
    _git(root, "init", "-q")
    _git(root, "add", "web")
    _git(root, "commit", "-qm", "init")
    return root


def _index_under_the_old_rule(repo: Path) -> None:
    try:
        with pytest.MonkeyPatch.context() as before:
            before.setattr(code_origin, "_is_nested_example", lambda _path: False)
            _forget_paths()
            _run("init", repo)
    finally:
        _forget_paths()
    state_path = repo / ".repowise" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["health_analyzer_version"] -= 1
    state["security_scanner_version"] -= 1
    state_path.write_text(json.dumps(state), encoding="utf-8")
    store_path = repo / ".repowise" / "contracts.json"
    store = json.loads(store_path.read_text(encoding="utf-8"))
    store["version"] = CONTRACTS_VERSION - 1
    store_path.write_text(json.dumps(store), encoding="utf-8")


def _commit_a_route_file(repo: Path) -> None:
    with (repo / "web" / "app.py").open("a", encoding="utf-8") as fh:
        fh.write("\n\n# Shop\n")
    _git(repo, "commit", "-qam", "comment")


def _update_as_a_workspace_member(repo: Path) -> None:
    """What a workspace update runs for a member an older release indexed."""
    result = asyncio.run(update_single_repo_index(repo, rescore_health=True, rescan_security=True))
    assert result.health_rescored and result.security_rescanned


def test_changed_pytest_testpaths_refreshes_unchanged_health_classifications(repo: Path) -> None:
    config = repo / "pytest.ini"
    config.write_text("[pytest]\ntestpaths = checks\n", encoding="utf-8")
    checks = repo / "checks"
    tests = repo / "tests"
    checks.mkdir()
    tests.mkdir()
    (checks / "test_pay.py").write_text("def test_pay():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    (tests / "test_other.py").write_text("def test_other():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", "pytest.ini", "checks", "tests")
    _git(repo, "commit", "-qm", "configure test paths")
    _run("init", repo)

    assert _stored_classifications(repo)["checks/test_pay.py"] == (True, True, "test")
    assert _stored_classifications(repo)["tests/test_other.py"] == (True, True, "test")

    config.write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    _git(repo, "add", "pytest.ini")
    _git(repo, "commit", "-qm", "move test paths")
    _run("update", repo)

    classifications = _stored_classifications(repo)
    assert classifications["checks/test_pay.py"] == (False, False, "production")
    assert classifications["tests/test_other.py"] == (True, True, "test")


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each route read, by what it was judged against (the run's own graph or the stored
    index), and each read of the statement sites."""
    seen: list[str] = []
    real = repo_routes.read_routes

    async def counted(root: Path, index: Any, *args: Any) -> Any:
        seen.append("run" if index.graph is not None else "stored")
        return await real(root, index, *args)

    read_sites = statement_sites.read_statement_sites

    async def counted_sites(*args: Any) -> Any:
        seen.append("sites")
        return await read_sites(*args)

    monkeypatch.setattr(repo_routes, "read_routes", counted)
    monkeypatch.setattr(statement_sites, "read_statement_sites", counted_sites)
    return seen


@pytest.mark.parametrize(
    "update",
    [lambda repo: _run("update", repo), _update_as_a_workspace_member],
    ids=["repo", "member"],
)
def test_an_update_leaves_no_rows_read_under_the_old_rule(
    repo: Path, reads: list[str], update: Callable[[Path], None]
) -> None:
    example = "web/samples/hello/app.py"
    _index_under_the_old_rule(repo)
    old = _stored(repo)
    assert old["origins"][example] == "production"
    assert ("GET", "/hello/items", example) in old["routes"]
    assert {path for path, *_ in old["sites"]} == {"web/app.py", example}
    assert len({severity for *_, severity in old["findings"]}) == 1
    _commit_a_route_file(repo)
    reads.clear()

    update(repo)
    updated = _stored(repo)

    assert updated["origins"][example] == "docs_example"
    assert updated["routes"] == [("GET", "/shop/items", "web/app.py")]
    assert {path for path, *_ in updated["sites"]} == {"web/app.py"}
    assert all(updated["read_with"])
    assert reads == ["run", "sites"]  # Each once, by the new origins.
    _run("init", repo)
    assert updated == _stored(repo)


@pytest.mark.parametrize(
    "update",
    [lambda repo: _run("update", repo), _update_as_a_workspace_member],
    ids=["repo", "member"],
)
def test_a_rebuilt_graph_and_a_moved_origin_read_the_rows_once(
    repo: Path, reads: list[str], update: Callable[[Path], None]
) -> None:
    """An upgrade that moves both, with no new commit."""
    _index_under_the_old_rule(repo)
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        db.execute("UPDATE repositories SET graph_edges_parser_fingerprint = 'older'")
        db.execute("UPDATE http_routes SET handler_symbol_id = 'gone'")
        db.execute("UPDATE http_routes_stamp SET fingerprint = 'older'")
        db.execute("UPDATE statement_sites_stamp SET fingerprint = 'older'")
    state_path = repo / ".repowise" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    (state.get("graph_update") or {}).pop("built_by", None)
    state_path.write_text(json.dumps(state), encoding="utf-8")
    reads.clear()

    update(repo)
    updated = _stored(repo)

    assert updated["routes"] == [("GET", "/shop/items", "web/app.py")]
    assert {path for path, *_ in updated["sites"]} == {"web/app.py"}
    assert reads == ["run", "sites"]
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        assert db.execute("SELECT handler_symbol_id FROM http_routes").fetchall() == [
            ("web/app.py::items",)
        ]
    _run("init", repo)
    assert updated == _stored(repo)


def test_a_route_that_leaves_the_table_leaves_the_entry_list(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Read by the stored origins, an example the server loads is served until the re-score."""
    example = "web/samples/hello/app.py"
    with (repo / "web" / "app.py").open("a", encoding="utf-8") as fh:
        fh.write("\n\nfrom web.samples.hello.app import app as hello\n")
    _git(repo, "commit", "-qam", "load the example")
    _index_under_the_old_rule(repo)
    old = _stored(repo)
    assert ("GET", "/hello/items", example) in old["routes"]
    assert ("GET /hello/items", example) in old["entries"]
    _commit_a_route_file(repo)

    async def holds_none(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("no routes held")

    monkeypatch.setattr(held_routes, "_read", holds_none)
    _update_as_a_workspace_member(repo)
    updated = _stored(repo)
    assert updated["routes"] == [("GET", "/shop/items", "web/app.py")]
    assert {path for _, path in updated["entries"]} == {"web/app.py"}


@pytest.mark.parametrize("change", ["added", "deleted"])
def test_a_file_that_comes_or_goes_is_not_a_moved_origin(
    repo: Path, reads: list[str], change: str
) -> None:
    _run("init", repo)
    if change == "added":
        (repo / "web" / "more.py").write_text(_APP.format(name="more"), encoding="utf-8")
    else:
        (repo / "web" / "samples" / "hello" / "app.py").unlink()
    _git(repo, "add", "-A", "web")
    _git(repo, "commit", "-qm", change)
    reads.clear()

    _update_as_a_workspace_member(repo)

    # No site was read from the example that went.
    assert reads == (["run", "sites"] if change == "added" else ["run"])
    updated = _stored(repo)
    _run("init", repo)
    assert updated == _stored(repo)


def test_a_new_file_its_path_does_not_place_is_read_again(repo: Path, reads: list[str]) -> None:
    """The first read of the sites has no stored origin for it, and judges it by its path."""
    (repo / ".gitattributes").write_text("web/copied/** linguist-vendored\n", encoding="utf-8")
    _git(repo, "add", ".gitattributes")
    _git(repo, "commit", "-qm", "attributes")
    _run("init", repo)
    copied = "web/copied/app.py"
    (repo / "web" / "copied").mkdir()
    (repo / copied).write_text(_APP.format(name="copied"), encoding="utf-8")
    _git(repo, "add", "web")
    _git(repo, "commit", "-qm", "copied")
    reads.clear()

    _update_as_a_workspace_member(repo)

    updated = _stored(repo)
    assert updated["origins"][copied] == "vendored"
    assert reads == ["run", "sites"]
    assert {path for path, *_ in updated["sites"]} == {"web/app.py"}
    assert {path for *_, path in updated["routes"]} == {"web/app.py"}


def test_a_read_that_fails_in_the_database_is_undone_alone(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _index_under_the_old_rule(repo)
    old = _stored(repo)
    _commit_a_route_file(repo)

    async def fails_halfway(session: Any, *_args: Any) -> None:
        await session.execute(text("DELETE FROM http_routes"))
        await session.execute(text("SELECT * FROM no_such_table"))

    with monkeypatch.context() as broken:
        broken.setattr(http_routes, "replace_http_routes", fails_halfway)
        _update_as_a_workspace_member(repo)
    updated = _stored(repo)
    assert updated["origins"]["web/samples/hello/app.py"] == "docs_example"
    assert updated["routes"] == old["routes"]
    assert [bool(fingerprint) for fingerprint in updated["read_with"]] == [False, True]
    assert {path for path, *_ in updated["sites"]} == {"web/app.py"}

    _run("update", repo)
    assert _stored(repo)["routes"] == [("GET", "/shop/items", "web/app.py")]


def test_an_update_drops_the_contracts_of_a_nested_example(repo: Path) -> None:
    _index_under_the_old_rule(repo)
    assert any(path.startswith("web/samples/") for *_, path in _contracts(repo))
    _run("update", repo)
    assert {path for *_, path in _contracts(repo)} == {"web/app.py"}


@pytest.mark.parametrize("how", ["update", "workspace", "index"])
def test_a_gitattributes_edit_reaches_the_file_it_marks(repo: Path, how: str) -> None:
    """The file itself has no change, and this process read the rules before the edit."""
    _run("init", repo)
    assert _stored(repo)["origins"]["web/app.py"] == "production"
    assert not code_origin.is_vendored_or_generated_path("web/app.py", repo_root=repo)

    (repo / ".gitattributes").write_text("web/app.py linguist-generated\n", encoding="utf-8")
    if how == "update":  # not committed yet
        _run("update", repo)
    elif how == "index":
        asyncio.run(index_repo_full(repo))
    else:
        _git(repo, "add", ".gitattributes")
        _git(repo, "commit", "-qm", "mark")
        assert asyncio.run(update_single_repo_index(repo)).health_rescored
    assert _stored(repo)["origins"]["web/app.py"] == "generated"
    assert code_origin.is_vendored_or_generated_path("web/app.py", repo_root=repo)


def _update_workspace_of(repo: Path) -> RepoUpdateResult:
    members = WorkspaceConfig(repos=[RepoEntry(path=repo.name, alias="shop")])
    (result,) = asyncio.run(update_workspace(repo.parent, members, run_hooks=False))
    return result


def test_a_workspace_scores_a_member_whose_only_change_is_a_mark(repo: Path) -> None:
    """The mark is not committed, so HEAD and the config say the member is up to date."""
    _run("init", repo)
    head = json.loads((repo / ".repowise" / "state.json").read_text("utf-8"))["last_sync_commit"]

    def update() -> RepoUpdateResult:
        return _update_workspace_of(repo)

    assert update().skipped_reason == "up_to_date"
    assert not _repo_staleness(repo, head, False).is_stale

    (repo / ".gitattributes").write_text("web/app.py linguist-generated\n", encoding="utf-8")
    assert _repo_staleness(repo, head, False).is_stale
    assert update().health_rescored
    assert _stored(repo)["origins"]["web/app.py"] == "generated"
    assert update().skipped_reason == "up_to_date"
    assert not _repo_staleness(repo, head, False).is_stale


def test_a_marked_member_without_a_head_is_not_stale(tmp_path: Path) -> None:
    """Its state is never written, so it would be updated on every pass."""
    (tmp_path / ".repowise").mkdir()
    state = {
        "config_fingerprint": config_fingerprint(tmp_path),
        "config_dependency_fingerprints": config_dependency_fingerprints(tmp_path),
    }
    (tmp_path / ".repowise" / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / ".gitattributes").write_text("web/** linguist-generated\n", encoding="utf-8")

    assert not asyncio.run(_repo_is_stale(tmp_path, False))[0]
    assert not _repo_staleness(tmp_path, None, False).is_stale


@pytest.mark.parametrize("member", ["scoring fails", "docs only"])
def test_a_workspace_scores_a_marked_member_once(
    repo: Path, monkeypatch: pytest.MonkeyPatch, member: str
) -> None:
    """One good score, and the next pass has nothing to do. One that fails is owed."""
    tries: list[str] = []
    real = rescore.rescore_health_from_store

    async def tried(*args: Any, **kwargs: Any) -> Any:
        tries.append(member)
        if member == "scoring fails" and len(tries) == 1:
            raise RuntimeError("no score")
        return await real(*args, **kwargs)

    monkeypatch.setattr(rescore, "rescore_health_from_store", tried)
    if member == "docs only":
        _git(repo, "rm", "-rq", "web")
        (repo / "README.md").write_text("# Shop\n", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-qm", "docs only")
    _run("init", repo)
    (repo / ".gitattributes").write_text("web/** linguist-generated\n", encoding="utf-8")

    assert _update_workspace_of(repo).updated
    if member == "scoring fails":
        assert _update_workspace_of(repo).health_rescored
        assert _stored(repo)["origins"]["web/app.py"] == "generated"
    assert _update_workspace_of(repo).skipped_reason == "up_to_date"
    assert len(tries) == (2 if member == "scoring fails" else 1)
