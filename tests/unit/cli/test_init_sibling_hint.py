"""A single-repo init next to other git repos names the workspace command."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from click.testing import CliRunner
from rich.console import Console

from repowise.cli.commands.init_cmd import _sibling_hint, command, init_command
from repowise.core.workspace import WORKSPACE_CONFIG_FILENAME


def _repo(path: Path) -> Path:
    (path / ".git").mkdir(parents=True)
    return path


@pytest.fixture
def out(monkeypatch: pytest.MonkeyPatch) -> io.StringIO:
    buf = io.StringIO()
    monkeypatch.setattr(_sibling_hint, "console", Console(file=buf, width=400))
    return buf


def test_counts_the_repos_beside_this_one(tmp_path: Path) -> None:
    backend = _repo(tmp_path / "backend")
    _repo(tmp_path / "frontend")
    assert _sibling_hint.sibling_repo_count(backend) == 2


def test_a_repo_alone_in_its_folder_gets_no_hint(tmp_path: Path, out: io.StringIO) -> None:
    backend = _repo(tmp_path / "backend")
    (tmp_path / "notes").mkdir()
    _sibling_hint.suggest_workspace(backend)
    assert out.getvalue() == ""


def test_a_folder_without_git_beside_repos_gets_no_hint(
    tmp_path: Path, out: io.StringIO
) -> None:
    """A workspace is built from git repos, so it would leave this folder out."""
    _repo(tmp_path / "app")
    _repo(tmp_path / "other")
    plain = tmp_path / "plain"
    plain.mkdir()
    _sibling_hint.suggest_workspace(plain)
    assert out.getvalue() == ""


def test_a_linked_worktree_beside_repos_keeps_the_hint(tmp_path: Path, out: io.StringIO) -> None:
    """Its ``.git`` is a file, not a directory."""
    app = _repo(tmp_path / "app")
    _repo(tmp_path / "other")
    worktree = tmp_path / "app-fix"
    worktree.mkdir()
    (worktree / ".git").write_text(
        f"gitdir: {(app / '.git' / 'worktrees' / 'app-fix').as_posix()}\n", encoding="utf-8"
    )
    _sibling_hint.suggest_workspace(worktree)
    assert "holds 2 git repos" in out.getvalue()


def test_a_workspace_member_gets_no_hint(tmp_path: Path) -> None:
    backend = _repo(tmp_path / "backend")
    _repo(tmp_path / "frontend")
    (tmp_path / WORKSPACE_CONFIG_FILENAME).write_text(
        "repos:\n  - {path: backend, alias: backend}\n  - {path: frontend, alias: frontend}\n",
        encoding="utf-8",
    )
    assert _sibling_hint.sibling_repo_count(backend) == 0


def test_a_clone_under_a_workspace_that_does_not_list_it_gets_no_hint(tmp_path: Path) -> None:
    """The parent is already a workspace, so there is no new one to suggest."""
    clone = _repo(tmp_path / "clone")
    _repo(tmp_path / "frontend")
    (tmp_path / WORKSPACE_CONFIG_FILENAME).write_text(
        "repos:\n  - {path: frontend, alias: frontend}\n", encoding="utf-8"
    )
    assert _sibling_hint.sibling_repo_count(clone) == 0


def test_repos_in_the_home_folder_get_no_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _repo(tmp_path / "backend")
    _repo(tmp_path / "frontend")
    monkeypatch.setattr(_sibling_hint.Path, "home", lambda: tmp_path)
    assert _sibling_hint.sibling_repo_count(backend) == 0


def test_an_unreadable_sibling_gives_no_hint_and_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _repo(tmp_path / "backend")

    def _denied(*_a: object, **_k: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(_sibling_hint, "scan_for_repos", _denied)
    assert _sibling_hint.sibling_repo_count(backend) == 0


def test_the_hint_names_the_parent_folder(tmp_path: Path, out: io.StringIO) -> None:
    backend = _repo(tmp_path / "backend")
    _repo(tmp_path / "frontend")
    _sibling_hint.suggest_workspace(backend)
    text = out.getvalue()
    assert "holds 2 git repos" in text
    assert f'repowise init "{tmp_path}"' in text


@pytest.mark.parametrize(("flags", "hinted"), [((), True), (("--no-workspace",), False)])
def test_init_prints_the_hint_before_the_single_repo_run(
    tmp_path: Path,
    out: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
    flags: tuple[str, ...],
    hinted: bool,
) -> None:
    backend = _repo(tmp_path / "backend")
    _repo(tmp_path / "frontend")
    ran: list[Path] = []
    monkeypatch.setattr(command, "_run_single_repo", lambda _o, path, _s: ran.append(path))
    result = CliRunner().invoke(
        init_command, [str(backend), "--yes", "--no-editor-setup", *flags]
    )
    assert result.exit_code == 0, result.output
    assert ran == [backend.resolve()]
    assert ("repowise init" in out.getvalue()) is hinted
