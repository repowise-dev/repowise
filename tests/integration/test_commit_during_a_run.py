"""A commit made while a run is going is left for the next one, never recorded as indexed."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli

_FIRST = "def first():\n    return 1\n"
_LATE = _FIRST + "\n\ndef late():\n    return first()\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "app.py").write_text(text, encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "change")
    return _git(repo, "rev-parse", "HEAD")


def _new_repo(path: Path) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@t.co")
    _git(path, "config", "user.name", "t")
    return _commit(path, _FIRST)


def _run(*args: str) -> None:
    result = CliRunner().invoke(cli, list(args), catch_exceptions=False)
    assert result.exit_code == 0, result.output


def _indexed(repo: Path) -> tuple[str, str, set[str]]:
    """The sync commit in state.json, the one on the repository row, and the symbols."""
    state = json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))
    db = sqlite3.connect(repo / ".repowise" / "wiki.db")
    try:
        (row,) = db.execute("select head_commit from repositories").fetchone()
        symbols = {name for (name,) in db.execute("select name from wiki_symbols")}
    finally:
        db.close()
    return state["last_sync_commit"], row, symbols


def _commit_before(monkeypatch: Any, module: Any, name: str, repo: Path) -> None:
    """Commit to *repo* once, right before the run reaches *name*, past reading the code."""
    real, late = getattr(module, name), []

    def step(*args: Any, **kwargs: Any) -> Any:
        if not late:
            late.append(_commit(repo, _LATE))
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, step)


@pytest.fixture(autouse=True)
def _own_store(monkeypatch) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)


def test_workspace_init(tmp_path, monkeypatch) -> None:
    from repowise.cli.commands.init_cmd import workspace

    old = _new_repo(tmp_path / "api")
    _new_repo(tmp_path / "web")
    _commit_before(monkeypatch, workspace, "_generate_repo_docs", tmp_path / "api")

    _run("init", str(tmp_path), "--all", "--yes", "--no-prose", "--no-editor-setup")
    assert _indexed(tmp_path / "api") == (old, old, {"first"})

    _run("update", str(tmp_path), "--workspace")
    new = _git(tmp_path / "api", "rev-parse", "HEAD")
    assert _indexed(tmp_path / "api") == (new, new, {"first", "late"})


def test_a_second_workspace_init_at_the_indexed_commit(tmp_path, monkeypatch) -> None:
    from repowise.cli.commands.init_cmd import workspace

    old = _new_repo(tmp_path / "api")
    _new_repo(tmp_path / "web")
    init = ("init", str(tmp_path), "--all", "--yes", "--no-prose", "--no-editor-setup")
    _run(*init)
    _commit_before(monkeypatch, workspace, "_generate_repo_docs", tmp_path / "api")

    _run(*init, "--force")
    assert _git(tmp_path / "api", "rev-parse", "HEAD") != old
    assert _indexed(tmp_path / "api") == (old, old, {"first"})


def test_a_second_init_at_the_indexed_commit(tmp_path, monkeypatch) -> None:
    from repowise.cli.commands.init_cmd import command

    repo = tmp_path / "repo"
    old = _new_repo(repo)
    init = ("init", str(repo), "--yes", "--no-prose", "--no-editor-setup")
    _run(*init)
    _commit_before(monkeypatch, command, "persist_index", repo)

    _run(*init, "--force")
    assert _git(repo, "rev-parse", "HEAD") != old
    assert _indexed(repo) == (old, old, {"first"})


def test_workspace_add(tmp_path, monkeypatch) -> None:
    from repowise.cli.commands.workspace_cmd import _index

    for name in ("api", "web"):
        _new_repo(tmp_path / name)
    _run("init", str(tmp_path), "--all", "--yes", "--no-prose", "--no-editor-setup")
    old = _new_repo(tmp_path / "late")
    _commit_before(monkeypatch, _index, "_document_added_repo", tmp_path / "late")
    monkeypatch.chdir(tmp_path)

    _run("workspace", "add", str(tmp_path / "late"), "--index")
    assert _indexed(tmp_path / "late") == (old, old, {"first"})


def test_update(tmp_path, monkeypatch) -> None:
    from repowise.cli.commands.update_cmd import command

    repo = tmp_path / "repo"
    _new_repo(repo)
    _run("init", str(repo), "--yes", "--no-prose", "--no-editor-setup")
    old = _commit(repo, _FIRST + "\n\ndef added():\n    return 2\n")
    _commit_before(monkeypatch, command, "render_header", repo)

    _run("update", str(repo))
    assert _indexed(repo)[:2] == (old, old)

    _run("update", str(repo))
    new = _git(repo, "rev-parse", "HEAD")
    assert _indexed(repo) == (new, new, {"first", "late"})
