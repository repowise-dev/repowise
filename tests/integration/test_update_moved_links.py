"""After an update no page names a wrong user of its file and says it is up to date."""

from __future__ import annotations

import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli

_COMMON = ("--no-workspace", "--no-agents")
_INIT = ("init", "-y", "--embedder", "mock", "--no-editor-setup", "--no-hook", *_COMMON)
# The way each kind of wiki is written: (init, update).
_WIKIS = {
    "code": (("--no-prose",), ("--index-only",)),
    "model": (("--provider", "mock"), ("--docs", "--provider", "mock")),
}


def _git(repo: Path, *args: str) -> None:
    who = {
        f"GIT_{role}_{key}": value
        for role in ("AUTHOR", "COMMITTER")
        for key, value in (("NAME", "Ada"), ("EMAIL", "ada@example.invalid"))
    }
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, env={**os.environ, **who}
    )


def _run(command: str, repo: Path, *args: str) -> None:
    result = CliRunner().invoke(cli, [command, str(repo), *args])
    assert result.exit_code == 0, result.output


def _names_caller(repo: Path, path: str) -> tuple[str, bool]:
    """The mark of the page of *path*, and whether the page names caller.py."""
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        status, content = db.execute(
            "SELECT freshness_status, content FROM wiki_pages WHERE id = ?", (f"file_page:{path}",)
        ).fetchone()
    return status, "caller.py" in content


@pytest.mark.parametrize("uncommitted_first", [False, True], ids=["commit", "uncommitted_first"])
@pytest.mark.parametrize("wiki", _WIKIS)
def test_the_files_an_import_moves_between_are_right_or_stale(
    tmp_path: Path, wiki: str, uncommitted_first: bool
) -> None:
    init, update = _WIKIS[wiki]
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / ".git" / "info" / "exclude").write_text(".repowise/\n", encoding="utf-8")
    for path, text in {
        "old.py": "def helper():\n    return 1\n",
        "new.py": "def helper():\n    return 2\n",
        "caller.py": "from old import helper\n\n\ndef call():\n    return helper()\n",
        "main.py": "from caller import call\n\ncall()\n",
    }.items():
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "start")
    _run(*_INIT[:1], repo, *_INIT[1:], *init)
    written = {"old.py": ("fresh", True), "new.py": ("fresh", False)}
    assert {path: _names_caller(repo, path) for path in written} == written

    caller = repo / "caller.py"
    caller.write_text(caller.read_text("utf-8").replace("from old", "from new"), encoding="utf-8")
    left_stale = {"old.py": ("stale", True), "new.py": ("stale", False)}
    if uncommitted_first:
        _run("update", repo, *update, *_COMMON, "--working-tree")
        assert {path: _names_caller(repo, path) for path in written} == left_stale
    _git(repo, "commit", "-qam", "use the new helper")
    _run("update", repo, *update, *_COMMON)

    # A wiki a model writes renders the page of an unchanged file with the next commit.
    waits = wiki == "model" and not uncommitted_first
    right = {"old.py": ("fresh", False), "new.py": ("fresh", True)}
    assert {path: _names_caller(repo, path) for path in written} == (left_stale if waits else right)
