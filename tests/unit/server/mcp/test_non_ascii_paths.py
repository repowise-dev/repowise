"""What git prints about a file named ``café.py`` reaches an answer under that name."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from repowise.core.ingestion.source_view import DiskSource
from repowise.server.mcp_server._code_rationale import grep_comment_candidates
from repowise.server.mcp_server._meta import _changed_files_between
from repowise.server.mcp_server.tool_answer.data_shape import _grep_identifier_files


def _git(root: Path, *args: str) -> str:
    identity = ("-c", "user.name=Alice", "-c", "user.email=alice@example.com")
    run = subprocess.run(
        ["git", *identity, *args], cwd=root, check=True, capture_output=True, encoding="utf-8"
    )
    return run.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "café.py").write_text(
        "# The caller list is capped at 50 to keep the answer short.\nrow_json = 50\n",
        encoding="utf-8",
    )
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "add")
    return tmp_path


def test_a_value_grep_names_the_file(repo):
    hits = DiskSource(repo).grep("row_json", limit=5)
    assert hits == [("café.py", 2, "row_json = 50")]


def test_a_rationale_grep_names_the_file(repo):
    assert grep_comment_candidates(str(repo), "why is the caller list capped at 50") == ["café.py"]


def test_an_identifier_grep_names_the_file(repo):
    assert _grep_identifier_files(repo, "row_json") == ["café.py"]


def test_a_file_changed_since_the_index_is_named(repo):
    indexed = _git(repo, "rev-parse", "HEAD")
    (repo / "café.py").write_text("row_json = 51\n", encoding="utf-8")
    _git(repo, "commit", "-qam", "change")
    assert _changed_files_between(str(repo), indexed, _git(repo, "rev-parse", "HEAD")) == {"café.py"}
