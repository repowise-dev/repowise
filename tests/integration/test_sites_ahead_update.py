"""An update that reads the statement sites in a process beside its other steps."""

from __future__ import annotations

import sqlite3
import subprocess
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.pipeline.incremental import persist_index
from repowise.core.pipeline.parse_pool import MP_SPAWN
from repowise.core.workspace import sites_ahead

_DB = """\
def delete_before(client, table, edge):
    return client.table(table).delete().lte("path", edge).execute()
"""
_APP = """\
from db import delete_before


def purge(client):
    return delete_before(client, "pages", 3)
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _run(command: str, repo: Path) -> list[tuple]:
    result = CliRunner().invoke(cli, [command, str(repo), "--index-only"], catch_exceptions=False)
    release_update_lock(repo)
    assert result.exit_code == 0, result.output
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        return sorted(db.execute("SELECT file_path, line, name, symbol_id FROM statement_sites"))


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An indexed repository with a new commit, where any read is worth a process."""
    root = tmp_path / "shop"
    (root / ".repowise").mkdir(parents=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
    (root / "db.py").write_text(_DB)
    (root / "app.py").write_text(_APP)
    _git(root, "init", "-q")
    _git(root, "add", "db.py", "app.py")
    _git(root, "commit", "-qm", "init")
    monkeypatch.setattr(sites_ahead, "_WORTH_BYTES", 1)
    monkeypatch.setattr(sites_ahead, "available_memory_bytes", lambda: 4 << 30)
    monkeypatch.setattr(sites_ahead.os, "cpu_count", lambda: 2)
    assert {row[2] for row in _run("init", root)} == {"pages"}
    (root / "app.py").write_text(_APP.replace("pages", "chunks"))
    _git(root, "commit", "-qam", "chunks")
    return root


@pytest.fixture
def begun(monkeypatch: pytest.MonkeyPatch) -> list[sites_ahead.SitesAhead]:
    """Every process the run begins."""
    seen = []
    begin = sites_ahead.SitesAhead.__init__

    def noted(self, given):
        begin(self, given)
        seen.append(self)

    monkeypatch.setattr(sites_ahead.SitesAhead, "__init__", noted)
    return seen


@pytest.fixture
def taken(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bool, bool]]:
    """Whether each question held calls of the graph, and whether it was answered."""
    seen = []
    take = sites_ahead.SitesAhead.take

    async def noted(self, given):
        answer = await take(self, given)
        seen.append((bool(given.graph), answer is not None))
        return answer

    monkeypatch.setattr(sites_ahead.SitesAhead, "take", noted)
    return seen


def test_an_update_takes_the_sites_read_beside_it(repo: Path, begun, taken) -> None:
    updated = _run("update", repo)

    assert taken == [(True, True)]  # with the calls of the graph the run then stored
    assert {name for _path, _line, name, _symbol in updated} == {"chunks"}
    [ahead] = begun
    assert not ahead._process.is_alive()
    assert _run("init", repo) == updated


@pytest.mark.parametrize("fault", ["no process", "it dies", "it hangs"])
def test_whatever_happens_to_the_process_the_update_reads_the_sites(
    repo: Path, begun, taken, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    begin = sites_ahead.SitesAhead.__init__
    if fault == "no process":

        def refused(*_args):
            raise OSError("no more processes")

        monkeypatch.setattr(MP_SPAWN.Process, "start", refused)
    else:

        def faulty(self, given):
            begin(self, given)
            if fault == "it dies":
                self._process.kill()
            else:
                self._answer = Future()

        monkeypatch.setattr(sites_ahead.SitesAhead, "__init__", faulty)
        monkeypatch.setattr(sites_ahead, "_LATE_S", 1.0 if fault == "it hangs" else 60.0)

    updated = _run("update", repo)

    assert taken == ([] if fault == "no process" else [(True, False)])
    assert {name for _path, _line, name, _symbol in updated} == {"chunks"}
    assert not any(ahead._process.is_alive() for ahead in begun)
    assert _run("init", repo) == updated


def test_a_stopped_update_leaves_no_process(repo: Path, begun, monkeypatch) -> None:
    async def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(persist_index, "refresh_sites", interrupted)
    result = CliRunner().invoke(cli, ["update", str(repo), "--index-only"])
    release_update_lock(repo)
    assert result.exit_code != 0
    [ahead] = begun
    assert not ahead._process.is_alive()
