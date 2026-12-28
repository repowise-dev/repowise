"""Read-side commands that fail say why, and say what to run next."""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.cli.platform import telemetry


@pytest.fixture
def recorded(monkeypatch: pytest.MonkeyPatch) -> dict:
    outcome: dict = {}
    monkeypatch.setattr(telemetry, "add_command_outcome", outcome.update)
    return outcome


def _indexed_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".repowise").mkdir()
    return repo


def test_context_outside_any_index_names_no_index(tmp_path, recorded):
    (tmp_path / ".git").mkdir()  # a checkout with no index
    result = CliRunner().invoke(cli, ["context", "foo", "--path", str(tmp_path)])

    assert result.exit_code == 1
    assert "repowise init` at the repository root" in result.output
    assert recorded["failure_reason"] == "no_index"


def test_why_reads_an_unquoted_question_as_one_query(tmp_path, monkeypatch, recorded):
    from repowise.cli.commands import _tool_adapters

    asked: list[dict] = []

    def fake_run(repo_path, factory, tool, *, arguments):
        asked.append(arguments)
        return {"error": "Nothing recorded."}

    monkeypatch.setattr(_tool_adapters, "run", fake_run)
    repo = _indexed_repo(tmp_path)
    result = CliRunner().invoke(
        cli, ["why", "why", "is", "auth", "like", "this", "--path", str(repo)]
    )

    assert asked[0]["query"] == "why is auth like this"
    # A failed lookup exits 1 and says it was the tool's answer, not a crash.
    assert result.exit_code == 1
    # A reply that noted no reason falls back to the one catalog slug for it.
    assert recorded["failure_reason"] == "tool_error"


def test_a_tool_error_ends_with_the_reason_the_tool_noted(tmp_path, monkeypatch, recorded):
    """The same reason the MCP call reports as ``error_reason``."""
    import json

    from repowise.cli.commands import _tool_adapters
    from repowise.cli.tool_bridge import ToolReply

    def fake_run(repo_path, factory, tool, *, arguments):
        reply = ToolReply({"error": "Symbol not found: 'x'."})
        reply.error_reason = "not_found"
        return reply

    monkeypatch.setattr(_tool_adapters, "run", fake_run)
    repo = _indexed_repo(tmp_path)
    result = CliRunner().invoke(cli, ["symbol", "x", "--path", str(repo), "--full"])

    assert result.exit_code == 1
    assert json.loads(result.stdout) == {"error": "Symbol not found: 'x'."}
    assert recorded["failure_reason"] == "not_found"


def test_a_failed_health_gate_is_an_intended_exit(monkeypatch):
    from repowise.cli.commands.health_cmd import check
    from repowise.cli.exit_codes import IntendedExit

    verdict = check._Verdict(SimpleNamespace(passed=False), None, "a..b")
    monkeypatch.setattr(check, "_evaluate", lambda *a: verdict)
    monkeypatch.setattr(check, "_EMITTERS", {})
    monkeypatch.setattr(check, "_print_table", lambda v: None)

    result = CliRunner().invoke(check.health_check, ["a..b"])

    assert result.exit_code == 1
    assert isinstance(result.exception, IntendedExit)
    assert result.exception.status == "check_failed"


def _stored_index(monkeypatch, languages: dict[str, str]) -> None:
    from repowise.cli import helpers
    from repowise.core.persistence import crud

    @contextlib.asynccontextmanager
    async def session(_root, **_kw):
        yield object(), "repo-id"

    async def no_metrics(*_a, **_k):
        return []

    async def language_map(*_a, **_k):
        return languages

    monkeypatch.setattr(helpers, "repo_index_session", session)
    monkeypatch.setattr(crud, "get_health_metrics", no_metrics)
    monkeypatch.setattr(crud, "get_file_language_map", language_map)


def test_an_index_with_nothing_health_scores_reads_as_an_empty_report(tmp_path, monkeypatch):
    from repowise.cli.commands.health_cmd.persist import _load_stored_report

    _stored_index(monkeypatch, {"README.md": "markdown", "config.yaml": "yaml"})

    report, hotspots, _ = _load_stored_report(tmp_path)

    assert report.metrics == [] and report.findings == [] and hotspots == set()


def test_an_index_missing_the_analysis_says_how_to_store_it(tmp_path, monkeypatch):
    from repowise.cli.commands.health_cmd.persist import _load_stored_report

    _stored_index(monkeypatch, {"app.py": "python"})

    with pytest.raises(click.ClickException) as raised:
        _load_stored_report(tmp_path)

    assert raised.value.reason == "no_health_analysis"
    assert "repowise health --recompute" in raised.value.message


def test_a_file_as_health_path_is_the_file_to_deep_dive(tmp_path):
    from repowise.cli.commands.health_cmd.command import _split_file_path

    target = tmp_path / "src" / "app.py"
    target.parent.mkdir()
    target.write_text("x = 1\n", encoding="utf-8")

    path, file_path, scores = _split_file_path(str(target), None, ())
    assert (path, file_path, scores) == (str(target.parent.resolve()), target.resolve(), ())

    # With --score it is one more file to score.
    assert _split_file_path(str(target), None, ("a.py",)) == (None, None, ("a.py", str(target)))
