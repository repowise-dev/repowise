"""A command that finds no index leaves the folder as it was.

An empty ``.repowise/`` left behind made ``status`` and ``doctor`` read the folder
as indexed.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import require_index
from repowise.cli.main import cli
from tests.unit._cli_runner import split_runner


@pytest.fixture
def folder(tmp_path: Path, monkeypatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "a.py").write_text("x = 1\n")
    (repo / "lcov.info").write_text("TN:\nSF:a.py\nDA:1,1\nend_of_record\n")
    (repo / "stacks.txt").write_text("main;work 5\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    return repo


@pytest.mark.parametrize(
    "args",
    [
        ["update"],
        ["update", "--index-only"],
        ["update", "--full"],
        ["update", "--full", "--dry-run"],
        ["export"],
        ["export", "--format", "structurizr"],
        ["generate-claude-md"],
        ["coverage", "add", "lcov.info"],
        ["evidence", "add", "stacks.txt", "--workload", "w", "--class", "unit_test",
         "--value-kind", "cpu", "--commit", "0" * 40],
        ["health", "--trend"],
    ],
    ids=" ".join,
)
def test_a_command_without_an_index_fails_and_creates_nothing(folder: Path, args) -> None:
    result = CliRunner().invoke(cli, args)
    assert result.exit_code == 1, result.output
    assert "repowise init" in result.output
    assert not (folder / ".repowise").exists()


def test_evidence_add_answers_with_json_without_an_index(folder: Path) -> None:
    result = split_runner().invoke(
        cli,
        ["evidence", "add", "stacks.txt", "--workload", "w", "--class", "unit_test",
         "--value-kind", "cpu", "--commit", "0" * 40, "--format", "json"],
    )
    assert result.exit_code == 1, result.output
    assert json.loads(result.stdout) == {"stored": False, "reason": "no_index"}
    assert not (folder / ".repowise").exists()


def test_a_subfolder_reads_the_index_of_its_checkout(folder: Path) -> None:
    (folder / ".repowise").mkdir()
    (folder / ".repowise" / "wiki.db").touch()
    sub = folder / "src"
    sub.mkdir()

    assert require_index(sub) == folder
