"""A folder the walk cannot list stops it, unless git says nothing in it is tracked."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest

from repowise.core.fs_walk import UnlistableDirectoryError
from repowise.core.ingestion.traverser import FileTraverser
from repowise.core.pipeline.phases.ingestion import _emit_traversal_summary

obeys_modes = pytest.mark.skipif(
    os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0,
    reason="needs POSIX permissions a non-root user obeys",
)


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder with ``app.py``, ``billing/`` and ``data/``, not yet a git repository."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    root = tmp_path / "repo"
    for rel in ("app.py", "billing/core/settle.py", "data/dump.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("x = 1\n", encoding="utf-8")
    return root


@pytest.fixture
def repo(tree: Path) -> Path:
    """*tree* in git, with ``data/`` untracked."""
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    subprocess.run(["git", "add", "app.py", "billing"], cwd=tree, check=True)
    return tree


def _walked(root: Path, **options: bool) -> set[str]:
    return {info.path for info in FileTraverser(root, **options).traverse()}


@pytest.mark.parametrize("folder", ["billing", "billing/core"])
def test_a_tracked_folder_stops_the_walk_and_is_named(
    repo: Path, deny_listing: Callable, folder: str
) -> None:
    deny_listing(repo / folder)
    with pytest.raises(UnlistableDirectoryError) as stop:
        _walked(repo)
    assert f"'{folder}'" in str(stop.value)
    assert ".repowiseIgnore" in str(stop.value)

    deny_listing(repo / folder, None)
    assert _walked(repo) == {"app.py", "billing/core/settle.py", "data/dump.py"}


def test_an_untracked_folder_is_skipped_and_the_run_says_so(
    repo: Path, deny_listing: Callable
) -> None:
    deny_listing(repo / "data")
    traverser = FileTraverser(repo)
    assert {info.path for info in traverser.traverse()} == {"app.py", "billing/core/settle.py"}

    progress = Mock()
    _emit_traversal_summary(progress, traverser.stats, included=2)
    said = [c.args for c in progress.on_message.call_args_list if "Could not open" in c.args[1]]
    assert [level for level, _ in said] == ["notice"]
    assert "Could not open data," in said[0][1]


@pytest.mark.parametrize("ignore_file", [".gitignore", ".repowiseIgnore"])
def test_an_ignored_folder_is_never_listed(
    tree: Path, deny_listing: Callable, ignore_file: str
) -> None:
    (tree / ignore_file).write_text("billing/\n", encoding="utf-8")
    deny_listing(tree / "billing")
    assert {p for p in _walked(tree) if p.endswith(".py")} == {"app.py", "data/dump.py"}


def test_a_folder_that_vanished_is_not_an_error(repo: Path, deny_listing: Callable) -> None:
    deny_listing(repo / "billing", FileNotFoundError)
    assert _walked(repo) == {"app.py", "data/dump.py"}


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_the_root_always_stops_the_walk(
    repo: Path, deny_listing: Callable, error: type[OSError]
) -> None:
    deny_listing(repo, error)
    with pytest.raises(UnlistableDirectoryError, match="repo"):
        _walked(repo)


def test_without_git_any_folder_stops_the_walk(tree: Path, deny_listing: Callable) -> None:
    deny_listing(tree / "data")
    with pytest.raises(UnlistableDirectoryError, match="data"):
        _walked(tree)


def test_an_empty_git_listing_stops_the_walk(tree: Path, deny_listing: Callable) -> None:
    """Git tracks nothing yet, which reads the same as git failing to answer."""
    subprocess.run(["git", "init", "-q"], cwd=tree, check=True)
    deny_listing(tree / "data")
    with pytest.raises(UnlistableDirectoryError, match="data"):
        _walked(tree)


@pytest.mark.parametrize("option", ["include_submodules", "include_nested_repos"])
def test_nested_checkouts_stop_the_walk(repo: Path, deny_listing: Callable, option: str) -> None:
    """The parent's listing does not name the files a nested checkout tracks."""
    deny_listing(repo / "data")
    with pytest.raises(UnlistableDirectoryError, match="data"):
        _walked(repo, **{option: True})


@obeys_modes
@pytest.mark.parametrize("mode", [0o100, 0o400])
@pytest.mark.parametrize(("folder", "stops"), [("billing", True), ("data", False)])
def test_a_folder_missing_read_or_search_permission(
    repo: Path, mode: int, folder: str, stops: bool
) -> None:
    """0100 cannot be listed; 0400 lists, but nothing in it can be read."""
    (repo / folder).chmod(mode)
    try:
        if stops:
            with pytest.raises(UnlistableDirectoryError, match=folder):
                _walked(repo)
        else:
            assert _walked(repo) == {"app.py", "billing/core/settle.py"}
    finally:
        (repo / folder).chmod(0o755)
