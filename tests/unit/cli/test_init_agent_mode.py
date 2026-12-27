"""`repowise init` for agents: short lines off a terminal, NDJSON under --progress json."""

from __future__ import annotations

import contextlib
import io
import json

import click
import pytest
from click.testing import CliRunner
from rich.console import Console

from repowise.cli import agent_events
from repowise.cli.commands.init_cmd import _ingest
from repowise.cli.commands.init_cmd._agent_summary import init_output
from repowise.cli.main import cli
from repowise.cli.output import LINE_OUTPUT_WIDTH, line_output_width
from repowise.cli.ui.brand import THEME, print_phase_header
from repowise.cli.ui.mode_names import TITLE_BUILT_FROM_CODE
from repowise.cli.ui.progress_json import JsonProgressCallback
from repowise.cli.ui.result_panels import print_completion_panel

_SUMMARY_KEYS = {
    "v",
    "event",
    "status",
    "mode",
    "restart_required",
    "spend",
    "warnings",
    "files_written",
    "next",
    "findings",
    "mcp_tools",
    "restart_hosts",
    "connect",
    "long_running",
    "first_prompt",
    "onboarding",
}

_KEYS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENROUTER_API_KEY",
    "DEEPSEEK_API_KEY",
    "KIMI_API_KEY",
    "GOOGLE_API_KEY",
    "GEMINI_API_KEY",
    "OLLAMA_BASE_URL",
    "LITELLM_API_KEY",
    "REPOWISE_PROVIDER",
    "REPOWISE_EMBEDDER",
)


def _lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for var in _KEYS:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("COLUMNS", raising=False)
    (tmp_path / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    return tmp_path


def _init(repo, *flags):
    return CliRunner(mix_stderr=False).invoke(
        cli, ["init", str(repo), "--no-workspace", "--yes", "--no-prose", *flags]
    )


def test_every_event_is_one_versioned_json_line():
    buf = io.StringIO()
    events = agent_events.EventStream(buf)
    callback = JsonProgressCallback(events, stage="persistence")
    callback.on_phase_start("parse", 2)
    callback.on_item_done("parse")
    callback.on_item_label("parse", "app.py")
    callback.on_phase_done("parse")
    callback.on_phase_done("parse")
    with pytest.raises(RuntimeError), callback.step("state"):
        raise RuntimeError("disk full")
    callback.on_message("info", "Scanned 2 files")
    callback.on_message("warning", "Git history skipped")

    lines = _lines(buf.getvalue())
    assert all(line["v"] == agent_events.SCHEMA_VERSION for line in lines)
    assert [(line["event"], line.get("state")) for line in lines] == [
        ("stage", None),
        ("phase", "start"),
        ("phase", "done"),
        ("phase", "start"),
        ("phase", "failed"),
        ("warning", None),
    ]
    done = lines[2]
    assert done["phase"] == "parse"
    assert done["label"] == "Parsing files"
    assert (done["completed"], done["total"], done["unit"]) == (2, 2, "files")
    assert isinstance(done["elapsed_s"], float)
    assert lines[1]["elapsed_s"] is None
    assert lines[5] == {"v": 1, "event": "warning", "level": "warning", "text": "Git history skipped"}
    assert callback.warnings == ["Git history skipped"]


@pytest.mark.parametrize(
    ("raised", "status", "next_commands"),
    [
        (None, "ready", []),
        (SystemExit(0), "ready", []),
        (SystemExit(2), "degraded", []),
        (SystemExit(130), "interrupted", ["repowise init --resume"]),
        (click.ClickException("Not a directory"), "failed", []),
        (SystemExit(1), "failed", []),
    ],
)
def test_every_exit_ends_with_a_summary(tmp_path, capsys, raised, status, next_commands):
    expect = pytest.raises(type(raised)) if raised else contextlib.nullcontext()
    with expect, init_output("json", tmp_path):
        if raised:
            raise raised

    lines = _lines(capsys.readouterr().out)
    assert len(lines) == 1
    summary = lines[0]
    assert summary["event"] == "summary"
    assert summary["status"] == status
    assert set(summary) >= _SUMMARY_KEYS
    assert summary["next"] == next_commands
    assert summary["spend"] == {"tokens": 0, "usd": 0.0}
    if status == "failed" and isinstance(raised, click.ClickException):
        assert summary["error"] == "Not a directory"


def test_only_the_first_summary_is_written():
    buf = io.StringIO()
    events = agent_events.EventStream(buf)
    events.summary(agent_events.summary_fields("degraded", warnings=["x"]))
    events.summary(agent_events.summary_fields("ready"))
    assert [line["status"] for line in _lines(buf.getvalue())] == ["degraded"]


def test_status_follows_the_exit_code():
    assert agent_events.status_for_exit(None) == "ready"
    assert agent_events.status_for_exit(0) == "ready"
    assert agent_events.status_for_exit(2) == "degraded"
    assert agent_events.status_for_exit(130) == "interrupted"
    assert agent_events.status_for_exit(1) == "failed"


def test_off_a_terminal_lines_are_capped_and_panels_are_plain(monkeypatch):
    monkeypatch.delenv("COLUMNS", raising=False)
    buf = io.StringIO()
    console = Console(file=buf, width=400, theme=THEME)
    with line_output_width(console, buf):
        assert console.width == LINE_OUTPUT_WIDTH
        print_phase_header(console, 1, 4, "Ingestion", "Walking the tree")
        print_completion_panel(
            console,
            "repowise index complete",
            [("Files indexed", "1")],
            [("repowise serve", "open the dashboard")],
        )
    assert console.width == 400
    out = buf.getvalue()
    assert max(len(line) for line in out.splitlines()) <= LINE_OUTPUT_WIDTH
    assert "╭" not in out and "│" not in out
    assert "repowise serve" in out


def test_a_terminal_keeps_its_width(monkeypatch):
    monkeypatch.delenv("COLUMNS", raising=False)
    console = Console(file=io.StringIO(), width=180, force_terminal=True)
    stream = io.StringIO()
    stream.isatty = lambda: True  # type: ignore[method-assign]
    with line_output_width(console, stream):
        assert console.width == 180


def test_a_piped_init_stays_within_the_line_width(repo):
    result = _init(repo, "--no-editor-setup")

    assert result.exit_code == 0, result.output
    assert max(len(line) for line in result.stdout.splitlines()) <= LINE_OUTPUT_WIDTH
    assert "╭" not in result.stdout


def test_json_init_writes_only_events_and_ends_with_a_ready_summary(repo, monkeypatch):
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    result = _init(repo, "--no-editor-setup", "--progress", "json")

    assert result.exit_code == 0, result.stderr
    lines = _lines(result.stdout)
    assert {line["event"] for line in lines} >= {"stage", "phase", "summary"}
    summary = lines[-1]
    assert summary["event"] == "summary"
    assert summary["status"] == "ready"
    assert summary["mode"] == {"key": "template", "label": "Built from code", "run_mode": "standard"}
    assert summary["restart_required"] is False
    assert summary["spend"] == {"tokens": 0, "usd": 0.0}
    # serve does not return, so it comes last and is named as long running.
    assert summary["next"] == ["repowise agents add", "repowise serve"]
    assert summary["long_running"] == ["repowise serve"]
    assert summary["first_prompt"].startswith(("Before I change ", "Call Repowise's get_overview"))
    assert "Repowise" in summary["first_prompt"]
    findings = summary["findings"]
    assert set(findings) == {"health", "dead_code", "hotspot", "decision_candidates"}
    assert isinstance(findings["decision_candidates"], int)
    assert findings["dead_code"]["unreachable_files"] >= 0
    # The step the panel leads with, shaped as `next --format json` serves it.
    assert summary["onboarding"] == {
        "stage": "connect_agent",
        "rung": 2,
        "title": "Connect your coding agent",
        "impact": "No agent has called this index yet. Connect one, then ask it about this repo.",
        "command": "repowise agents add",
    }
    # The human screen still happens, on stderr.
    assert TITLE_BUILT_FROM_CODE in result.stderr


def test_json_init_degraded_summary_names_the_gap(repo, monkeypatch):
    from repowise.cli.commands.init_cmd import command

    real = _ingest.index_repository

    def _with_warning(run):
        real(run)
        run.run_warnings.append("Git history skipped: repository is shallow")

    monkeypatch.setattr(command, "index_repository", _with_warning)

    result = _init(repo, "--no-editor-setup", "--progress", "json")

    assert result.exit_code == 2, result.stderr
    summary = _lines(result.stdout)[-1]
    assert summary["status"] == "degraded"
    assert "Git history skipped: repository is shallow" in summary["warnings"]
    assert summary["mode"]["key"] == "template"


def test_json_init_interrupted_summary(repo, monkeypatch):
    async def _stop(*_a, **_k):
        raise KeyboardInterrupt

    monkeypatch.setattr(_ingest, "_index_with_resume", _stop)

    result = _init(repo, "--progress", "json")

    assert result.exit_code == 130, result.stderr
    summary = _lines(result.stdout)[-1]
    assert summary["status"] == "interrupted"
    assert summary["next"] == ["repowise init --resume"]
    assert "Interrupted." in result.stderr


def test_json_workspace_init_ends_with_its_own_summary(tmp_path, monkeypatch):
    import git as gitpython

    for var in _KEYS:
        monkeypatch.delenv(var, raising=False)
    for name in ("api", "web"):
        member = tmp_path / name
        member.mkdir()
        (member / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
        g = gitpython.Repo.init(member)
        g.index.add(["app.py"])
        g.index.commit("init")

    result = CliRunner(mix_stderr=False).invoke(
        cli,
        [
            "init", str(tmp_path), "--yes", "--all", "--no-prose",
            "--no-editor-setup", "--progress", "json",
        ],
    )

    assert result.exit_code == 0, result.stderr
    summary = _lines(result.stdout)[-1]
    assert summary["event"] == "summary" and summary["status"] == "ready"
    assert set(summary) >= _SUMMARY_KEYS
    assert summary["next"] == ["repowise agents add", "repowise serve"]
    assert summary["long_running"] == ["repowise serve"]
    assert summary["first_prompt"].startswith("Call Repowise's get_overview with repo=\"all\"")
    assert "api" in summary["first_prompt"] and "web" in summary["first_prompt"]
    assert summary["restart_required"] is False


def test_workspace_setup_diffs_every_agent_config_not_only_claude(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from repowise.cli import editor_setup
    from repowise.cli.commands.init_cmd import workspace

    seen = {}
    monkeypatch.setattr(
        editor_setup, "detect_editor_setup_outcome", lambda path, **kw: seen.update(kw)
    )
    before = {"vscode": {"x/.vscode/mcp.json": None}}
    ctx = SimpleNamespace(
        dry_run=False, yes=True, first_index=False, editor_setup=True,
        agent_configs_before=before,
    )
    workspace._workspace_setup(tmp_path, ctx, repointed=True)
    assert seen["configs_before"] is before
    assert seen["claude_repointed"] is True


def test_steps_put_the_restart_first_and_the_server_last() -> None:
    fields = agent_events.summary_fields(
        agent_events.STATUS_READY,
        restart_required=True,
        restart_hosts=[{"id": "claude-code", "name": "Claude Code"}],
        first_prompt="Give me a tour",
        next_commands=["repowise generate", "repowise serve"],
        long_running=["repowise serve"],
    )

    assert fields["next"] == ["repowise generate", "repowise serve"]
    assert fields["steps"] == [
        {"do": "restart", "hosts": ["Claude Code"]},
        {"do": "run", "command": "repowise generate", "background": False},
        {"do": "ask", "prompt": "Give me a tour"},
        {"do": "run", "command": "repowise serve", "background": True},
    ]
    quiet = agent_events.summary_fields(agent_events.STATUS_READY, next_commands=["repowise serve"])
    assert [s["do"] for s in quiet["steps"]] == ["run"]
