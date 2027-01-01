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
from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

_COMMON = ("--no-workspace", "--no-agents")
_INIT = ("-y", "--embedder", "mock", "--no-editor-setup", "--no-hook", *_COMMON)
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


def _stale_above(repo: Path) -> set[str]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        rows = db.execute(
            "SELECT id FROM wiki_pages WHERE freshness_status = 'stale' AND page_type != 'file_page'"
        )
        return {page_id for (page_id,) in rows}


def _names_caller(repo: Path, path: str) -> tuple[str, bool]:
    """The mark of the page of *path*, and whether the page names caller.py."""
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        status, content = db.execute(
            "SELECT freshness_status, content FROM wiki_pages WHERE id = ?", (f"file_page:{path}",)
        ).fetchone()
    return status, "caller.py" in content


def _repo(tmp_path: Path, init: tuple[str, ...]) -> Path:
    """An indexed repository where caller.py imports old.py."""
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
    _run("init", repo, *_INIT, *init)
    assert _pages(repo) == {"old.py": ("fresh", True), "new.py": ("fresh", False)}
    return repo


def _pages(repo: Path) -> dict[str, tuple[str, bool]]:
    return {path: _names_caller(repo, path) for path in ("old.py", "new.py")}


def _import_new(repo: Path) -> None:
    caller = repo / "caller.py"
    caller.write_text(caller.read_text("utf-8").replace("from old", "from new"), encoding="utf-8")


@pytest.mark.parametrize("uncommitted_first", [False, True], ids=["commit", "uncommitted_first"])
@pytest.mark.parametrize("wiki", _WIKIS)
def test_the_files_an_import_moves_between_are_right_or_stale(
    tmp_path: Path, wiki: str, uncommitted_first: bool
) -> None:
    init, update = _WIKIS[wiki]
    repo = _repo(tmp_path, init)

    _import_new(repo)
    left_stale = {"old.py": ("stale", True), "new.py": ("stale", False)}
    if uncommitted_first:
        _run("update", repo, *update, *_COMMON, "--working-tree")
        assert _pages(repo) == left_stale
    _git(repo, "commit", "-qam", "use the new helper")
    _run("update", repo, *update, *_COMMON)

    # A wiki a model writes renders the page of an unchanged file with the next commit.
    waits = wiki == "model" and not uncommitted_first
    right = {"old.py": ("fresh", False), "new.py": ("fresh", True)}
    assert _pages(repo) == (left_stale if waits else right)


def test_an_index_only_update_of_a_model_wiki_keeps_the_mark(tmp_path: Path) -> None:
    init, update = _WIKIS["model"]
    repo = _repo(tmp_path, init)
    above = _stale_above(repo)
    _import_new(repo)
    _git(repo, "commit", "-qam", "use the new helper")
    _run("update", repo, "--index-only", *_COMMON)
    assert _pages(repo) == {"old.py": ("stale", True), "new.py": ("stale", False)}
    assert _names_caller(repo, "caller.py")[0] == "stale"
    assert _stale_above(repo) == above

    _run("update", repo, *update, *_COMMON)
    assert _pages(repo) == {"old.py": ("fresh", False), "new.py": ("fresh", True)}
    assert _names_caller(repo, "caller.py")[0] == "fresh"


def test_a_workspace_update_marks_the_pages_of_a_moved_import(tmp_path: Path) -> None:
    repo = _repo(tmp_path, _WIKIS["model"][0])
    above = _stale_above(repo)
    WorkspaceConfig(repos=[RepoEntry(path="repo", alias="repo")]).save(tmp_path)
    _import_new(repo)
    _git(repo, "commit", "-qam", "use the new helper")
    _run("update", tmp_path, "--index-only", "--no-agents")
    assert _pages(repo) == {"old.py": ("stale", True), "new.py": ("stale", False)}
    assert _names_caller(repo, "main.py")[0] == "fresh"  # its links stand
    assert _stale_above(repo) == above

    # Code that links as before marks nothing.
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        db.execute("UPDATE wiki_pages SET freshness_status = 'fresh' WHERE id LIKE 'file_page:%'")
    (repo / "new.py").write_text("def helper():\n    return 3\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "another value")
    _run("update", tmp_path, "--index-only", "--no-agents")
    files = ("old.py", "new.py", "caller.py", "main.py")
    assert {_names_caller(repo, path)[0] for path in files} == {"fresh"}

    # Nor does a store that lost its edges: it has no links to compare with.
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db, db:
        db.execute("DELETE FROM graph_edges")
    (repo / "new.py").write_text("def helper():\n    return 4\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "a third value")
    _run("update", tmp_path, "--index-only", "--no-agents")
    assert {_names_caller(repo, path)[0] for path in files} == {"fresh"}
