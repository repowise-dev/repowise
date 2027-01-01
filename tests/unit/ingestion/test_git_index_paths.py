"""An index of a subfolder gets the git rows an index of the same files at a repository's top gets."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from repowise.core.ingestion.git_indexer import GitIndexer
from repowise.core.ingestion.git_indexer.index_paths import (
    IndexPaths,
    folder_prefix,
    keyed_by_git_root,
)

#: Holds a folder of its own name, so a prefix taken off twice, or never, shows.
FOLDER = "pkg"
FUNCTION = "def work(x):\n    y = x + {n}\n    z = y * 2\n    return z\n"


def _git(root: Path, *args: str, day: int = 1) -> None:
    when = f"2026-06-{day:02d}T12:00:00+00:00"
    env = {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    who = ["-c", "user.name=Alice", "-c", "user.email=alice@example.com"]
    subprocess.run(
        ["git", *who, *args], cwd=root, check=True, capture_output=True, env={**os.environ, **env}
    )


def _commit(root: Path, folder: Path, files: dict[str, str | None], message: str, day: int) -> None:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink() if text is None else path.write_text(text, encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message, day=day)


def _history(root: Path, folder: Path) -> Path:
    """The same seven commits on *folder*, which may be *root* itself."""
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    names = ("lib/a.py", "lib/b.py", "pkg/a.py", "notes.md", "skip/c.py")
    _commit(root, folder, dict.fromkeys(names, FUNCTION.format(n=0)), "start", 1)
    for n in range(1, 6):
        text = FUNCTION.format(n=n)
        _commit(root, folder, {"lib/a.py": text, "lib/b.py": text}, f"fix: crash number {n}", 1 + n)
    _commit(root, folder, {"lib/b.py": None, "lib/moved.py": FUNCTION.format(n=5)}, "move", 8)
    return folder


@pytest.fixture
def below(tmp_path: Path) -> Path:
    return _history(tmp_path / "mono", tmp_path / "mono" / FOLDER)


@pytest.fixture
def top(tmp_path: Path) -> Path:
    return _history(tmp_path / "alone", tmp_path / "alone")


def _rows(rows) -> list:
    """*rows* without the shas and run times two repositories cannot share."""
    drop = {"sha", "fix_sha", "blame_index", "history_blame_index", "significant_commits_json"}
    return sorted(
        json.dumps({k: v for k, v in row.items() if k not in drop}, sort_keys=True, default=str)
        for row in rows
    )


async def test_a_full_index_of_the_folder_equals_one_of_the_same_repository(
    below: Path, top: Path
) -> None:
    def indexer(path: Path) -> GitIndexer:
        return GitIndexer(path, exclude_patterns=["skip/"])

    summary, rows = await indexer(below).index_repo("below")
    wanted, wanted_rows = await indexer(top).index_repo("top")

    paths = {row["file_path"] for row in rows}
    assert paths == {"lib/a.py", "lib/moved.py", "pkg/a.py", "notes.md"}
    assert _rows(rows) == _rows(wanted_rows)
    assert _rows(summary.commit_file_rows) == _rows(wanted.commit_file_rows)
    assert _rows(summary.fix_event_rows) == _rows(wanted.fix_event_rows)
    assert summary.fix_event_rows
    by_path = {row["file_path"]: row for row in rows}
    assert by_path["lib/a.py"]["blame_index"].lines
    partners = json.loads(by_path["lib/a.py"]["co_change_partners_json"])
    assert [p["file_path"] for p in partners] == ["lib/moved.py"]


async def test_an_update_hands_out_the_same_rows_as_the_full_index(below: Path) -> None:
    _, full = await GitIndexer(below).index_repo("below")
    partners: dict = {}
    idle: dict = {}
    files = {row["file_path"] for row in full}

    rows = await GitIndexer(below).index_changed_files(
        ["lib/a.py"], all_files=files, co_change_sink=partners, idle_decay_sink=idle
    )

    stored = {row["file_path"]: row for row in full}
    assert [row["file_path"] for row in rows] == ["lib/a.py"]
    for key in ("commit_count_total", "prior_defect_count", "co_change_partners_json"):
        assert rows[0][key] == stored["lib/a.py"][key]
    assert idle.keys() == files - {"lib/a.py"}
    assert all(row["file_path"] == path for path, row in idle.items())
    assert [p["file_path"] for p in partners["lib/moved.py"]] == ["lib/a.py"]


async def test_the_catch_up_walks_use_the_same_names(below: Path) -> None:
    summary, _ = await GitIndexer(below).index_repo("below")
    indexer, commit_files = GitIndexer(below), []

    indexer.capture_new_commit_rows(file_rows_sink=commit_files)
    fixes, _, tracked, _ = indexer.capture_new_fix_events()

    assert _rows(commit_files) == _rows(summary.commit_file_rows)
    assert _rows(fixes) == _rows(summary.fix_event_rows)
    assert tracked == {"lib/a.py", "lib/moved.py", "pkg/a.py", "skip/c.py"}


def test_blame_and_row_lookups_take_the_index_s_names(below: Path) -> None:
    indexer = GitIndexer(below, exclude_patterns=["skip/"])

    assert indexer.blame_indexes(["lib/a.py", "gone.py"]).keys() == {"lib/a.py"}
    asked = ["lib/a.py", "notes.md", "skip/c.py", f"{FOLDER}/lib/a.py"]
    assert indexer.with_row(asked) == {"lib/a.py", "notes.md"}


def test_episodes_name_files_as_the_index_does(below: Path) -> None:
    from repowise.core.precedent.store import EpisodeStore

    (below / ".repowise").mkdir()
    GitIndexer(below, record_episodes=True).capture_new_fix_events()

    with EpisodeStore.open_for_repo(below) as store:
        nodes = {path for (path,) in store._conn.execute("SELECT path FROM episode_nodes")}
    assert nodes == {"lib/a.py"}


@pytest.mark.parametrize(
    ("git", "index"),
    [
        ("a/b/c.py", "c.py"),
        ("a/b/a/b/c.py", "a/b/c.py"),
        ("a/b2/c.py", "../../a/b2/c.py"),
        ("c.py", "../../c.py"),
    ],
)
def test_a_path_goes_over_the_border_and_back(git: str, index: str) -> None:
    paths = IndexPaths("a/b")
    assert paths.to_index(git) == index
    assert paths.to_git(index) == git


def test_old_rows_are_told_from_new_ones(below: Path, top: Path) -> None:
    assert folder_prefix(below) == FOLDER
    assert folder_prefix(top) == ""
    assert keyed_by_git_root(below, ["pkg/lib/a.py", "pkg/notes.md"])
    # ``pkg/a.py`` is a file of the folder ``pkg``, under its new name.
    assert not keyed_by_git_root(below, ["lib/a.py", "pkg/a.py", "notes.md"])
    # A file that is gone under both names says nothing.
    assert not keyed_by_git_root(below, ["lib/a.py", "pkg/gone.py"])
    assert not keyed_by_git_root(top, ["pkg/lib/a.py"])
