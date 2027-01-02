"""``repowise coverage suggest-gates``: proposals from CODEOWNERS and the layout."""

from __future__ import annotations

import json

from click.testing import CliRunner

from repowise.cli.main import cli


def _run(repo, *args: str):
    return CliRunner().invoke(cli, ["coverage", "suggest-gates", "--path", str(repo), *args])


def test_outside_a_git_repository_reports_not_a_git_repository(tmp_path) -> None:
    result = _run(tmp_path)

    assert result.exit_code == 2, result.output
    assert "Not a git repository (or git is not installed)." in result.output
    assert "Traceback" not in result.output


def test_outside_a_git_repository_emits_a_json_error(tmp_path) -> None:
    result = _run(tmp_path, "--format", "json")

    assert result.exit_code == 2, result.output
    data = json.loads(result.stdout)
    assert data["error"] == "not_a_git_repository"
    assert "Not a git repository" in data["message"]
