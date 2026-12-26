"""The hotspot line of a page follows the flag the same update stores."""

from __future__ import annotations

import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.generation.structural_labels import resolve_structural_labels


def _commit(repo: Path, names: list[str], value: int) -> None:
    for name in names:
        lines = "\n".join(f"    x{i} = {value} + {i}" for i in range(80))
        text = f"def {name}():\n{lines}\n    return x0\n"
        (repo / f"{name}.py").write_text(text, encoding="utf-8", newline="\n")
    who = ["-c", "user.name=t", "-c", "user.email=t@e.x", "-c", "core.autocrlf=false"]
    for args in (["add", "."], ["commit", "-qm", "change"]):
        subprocess.run(["git", *who, *args], cwd=repo, check=True, capture_output=True)


def _run(repo: Path, monkeypatch: pytest.MonkeyPatch, command: str, *args: str) -> None:
    (repo / ".repowise").mkdir(exist_ok=True)
    monkeypatch.setenv("REPOWISE_DB_URL", f"sqlite+aiosqlite:///{repo / '.repowise' / 'wiki.db'}")
    result = CliRunner().invoke(cli, [command, str(repo), "--no-workspace", *args])
    release_update_lock(repo)
    assert result.exit_code == 0, result.output


def _hot(repo: Path) -> tuple[set[str], set[str], set[str]]:
    """Files stored as hotspots, files whose page says so, and pages that are not fresh."""
    line = resolve_structural_labels("en")["history_hotspot"]
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as db:
        flags = db.execute("SELECT file_path FROM git_metadata WHERE is_hotspot").fetchall()
        pages = db.execute(
            "SELECT target_path, content, freshness_status FROM wiki_pages"
            " WHERE page_type = 'file_page'"
        ).fetchall()
    return (
        {path for (path,) in flags},
        {path for path, text, _ in pages if line in text},
        {path for path, _, fresh in pages if fresh != "fresh"},
    )


def test_a_page_says_what_its_update_stores(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "shop"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    _commit(repo, ["a", "b", "c", "d"], 0)
    for value in range(1, 5):
        _commit(repo, ["a"], value)
    flags = ["--no-prose", "--yes", "--no-editor-setup", "--embedder", "mock"]
    _run(repo, monkeypatch, "init", *flags)
    assert _hot(repo) == ({"a.py"}, {"a.py"}, set())

    # b.py takes the place of a.py, which this update does not touch.
    for value in range(1, 8):
        _commit(repo, ["b"], value)
    _run(repo, monkeypatch, "update")

    assert _hot(repo) == ({"b.py"}, {"b.py"}, set())
