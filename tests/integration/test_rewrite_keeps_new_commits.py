"""Commands that reuse the stored graph leave no commit out of the index."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "app.py").write_text(text, encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-qm", "change")
    return _git(repo, "rev-parse", "HEAD")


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


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    path = tmp_path / "repo"
    path.mkdir()
    _git(path, "init", "-q")
    _git(path, "config", "user.email", "t@t.co")
    _git(path, "config", "user.name", "t")
    return path


@pytest.mark.parametrize("command", [["generate", "--all"], ["restyle", "caveman"]], ids=lambda c: c[0])
def test_a_page_rewrite_leaves_new_commits_for_the_next_update(repo, command) -> None:
    old = _commit(repo, "def first():\n    return 1\n")
    _run("init", str(repo), "--provider", "mock", "--yes", "--no-editor-setup")
    new = _commit(repo, "def first():\n    return 1\n\n\ndef added():\n    return first()\n")

    _run(*command, str(repo), "--provider", "mock", "--yes")
    assert _indexed(repo) == (old, old, {"first"})

    _run("update", str(repo), "--provider", "mock")
    assert _indexed(repo) == (new, new, {"first", "added"})


def test_a_restyle_records_what_it_cost(repo, monkeypatch) -> None:
    from repowise.core.providers.llm.base import record_generation_cost
    from repowise.core.providers.llm.mock import MockProvider

    generate = MockProvider.generate

    async def billed(self, *args, **kwargs):
        reply = await generate(self, *args, **kwargs)
        await record_generation_cost(getattr(self, "_cost_tracker", None), model="m", result=reply)
        return reply

    _commit(repo, "def first():\n    return 1\n")
    _run("init", str(repo), "--provider", "mock", "--yes", "--no-editor-setup")

    def calls() -> int:
        db = sqlite3.connect(repo / ".repowise" / "wiki.db")
        try:
            return db.execute("select count(*) from llm_costs").fetchone()[0]
        finally:
            db.close()

    assert calls() == 0
    monkeypatch.setattr(MockProvider, "generate", billed)
    _run("restyle", "caveman", str(repo), "--provider", "mock", "--yes")
    assert calls() > 0


def test_a_full_upgrade_indexes_new_commits_first(repo) -> None:
    _commit(repo, "def first():\n    return 1\n")
    _run("init", str(repo), "--mode", "fast", "--yes", "--no-editor-setup")
    new = _commit(repo, "def first():\n    return 1\n\n\ndef added():\n    return first()\n")

    _run("update", str(repo), "--full", "--provider", "mock", "--yes")
    assert _indexed(repo) == (new, new, {"first", "added"})


def test_a_commit_made_during_the_upgrade_waits_for_the_next_update(repo, monkeypatch) -> None:
    from repowise.cli.commands.update_cmd import catch_up

    _commit(repo, "def first():\n    return 1\n")
    _run("init", str(repo), "--mode", "fast", "--yes", "--no-editor-setup")
    old = _commit(repo, "def first():\n    return 1\n\n\ndef added():\n    return first()\n")
    bring, late = catch_up.bring_commits_in, []

    def bring_then_commit(opts, path):
        outcome = bring(opts, path)
        late.append(_commit(repo, "def first():\n    return 1\n\n\ndef late():\n    return first()\n"))
        return outcome

    monkeypatch.setattr(catch_up, "bring_commits_in", bring_then_commit)
    _run("update", str(repo), "--full", "--provider", "mock", "--yes")
    assert _indexed(repo) == (old, old, {"first", "added"})

    _run("update", str(repo), "--provider", "mock")
    assert _indexed(repo) == (late[0], late[0], {"first", "late"})


def test_a_full_upgrade_refuses_an_index_that_never_finished_a_sync(repo) -> None:
    _commit(repo, "def first():\n    return 1\n")
    _run("init", str(repo), "--mode", "fast", "--yes", "--no-editor-setup")
    path = repo / ".repowise" / "state.json"
    state = json.loads(path.read_text(encoding="utf-8"))
    del state["last_sync_commit"]
    path.write_text(json.dumps(state), encoding="utf-8")

    result = CliRunner().invoke(cli, ["update", str(repo), "--full", "--provider", "mock", "--yes"])
    assert result.exit_code == 1
    assert "No previous sync found" in result.output
    assert json.loads(path.read_text(encoding="utf-8")) == state
