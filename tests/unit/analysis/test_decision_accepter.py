"""An ADR accepts a decision only as committed: staged or edited content is one machine's file."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from repowise.core.analysis.decisions import accepter
from repowise.core.analysis.decisions.accepter import is_tracked

_ADR = "docs/adr/0001-use-jwt.md"


def _git(repo: Path, *args: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com"}
    env |= {"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", *args], cwd=str(repo), capture_output=True, check=True, env=env)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "README.md").write_text("hi\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "-q", "-m", "start")
    return tmp_path


def _write_adr(repo: Path, status: str) -> None:
    path = repo / _ADR
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Use JWT\n\nStatus: {status}\n", encoding="utf-8")


def test_a_committed_adr_is_tracked(repo: Path) -> None:
    _write_adr(repo, "Accepted")
    _git(repo, "add", _ADR)
    _git(repo, "commit", "-q", "-m", "adr")

    assert is_tracked(repo, _ADR)


def test_an_untracked_adr_is_not(repo: Path) -> None:
    _write_adr(repo, "Accepted")

    assert not is_tracked(repo, _ADR)


def test_a_staged_uncommitted_adr_is_not(repo: Path) -> None:
    _write_adr(repo, "Accepted")
    _git(repo, "add", _ADR)

    assert not is_tracked(repo, _ADR)


def test_an_uncommitted_edit_to_a_committed_adr_is_not(repo: Path) -> None:
    _write_adr(repo, "Proposed")
    _git(repo, "add", _ADR)
    _git(repo, "commit", "-q", "-m", "adr")
    _write_adr(repo, "Accepted")

    assert not is_tracked(repo, _ADR)


def test_an_index_flag_does_not_hide_an_edit(repo: Path) -> None:
    _write_adr(repo, "Proposed")
    _git(repo, "add", _ADR)
    _git(repo, "commit", "-q", "-m", "adr")
    _git(repo, "update-index", "--assume-unchanged", _ADR)
    _write_adr(repo, "Accepted")

    assert not is_tracked(repo, _ADR)


def test_a_path_is_read_literally_not_as_a_pattern(repo: Path) -> None:
    (repo / "docs").mkdir()
    (repo / "docs" / "adr1.md").write_text("Status: Accepted\n", encoding="utf-8")
    _git(repo, "add", "docs/adr1.md")
    _git(repo, "commit", "-q", "-m", "adr")
    (repo / "docs" / "adr[1].md").write_text("Status: Accepted\n", encoding="utf-8")

    assert not is_tracked(repo, "docs/adr[1].md")


def test_line_ending_conversion_is_not_an_edit(repo: Path) -> None:
    _git(repo, "config", "core.autocrlf", "true")
    path = repo / _ADR
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"# Use JWT\r\n\r\nStatus: Accepted\r\n")
    _git(repo, "add", _ADR)
    _git(repo, "commit", "-q", "-m", "adr")

    assert is_tracked(repo, _ADR)


def test_a_git_timeout_fails_closed(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="git", timeout=10)

    monkeypatch.setattr(accepter.subprocess, "run", _timeout)

    assert not is_tracked(repo, _ADR)


def test_an_unversioned_directory_has_no_gate_to_fail(tmp_path: Path) -> None:
    _write_adr(tmp_path, "Accepted")

    assert is_tracked(tmp_path, _ADR)
