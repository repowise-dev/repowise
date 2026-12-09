"""``on_message`` must reach an agent, not just a terminal.

Routing pipeline failures through ``progress.on_message`` is only an
improvement over ``logger.warning`` if that channel survives the absence of a
TTY. Agent-driven mode — scripted ``repowise init --yes``, CI, a subprocess
call — is the primary path and has no terminal at all, so if Rich suppressed
these lines when stdout is a pipe the fix would be worth nothing precisely
where it is needed most.

It does survive: Rich's ``Live`` only splices its own render into the output
when the console is interactive, and otherwise lets the caller's renderables
through untouched. That is a property of a third-party library, which is
exactly the kind of assumption that should be pinned by a test rather than
believed.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import ClassVar

import pytest
from rich.console import Console
from rich.progress import Progress, TextColumn

from repowise.cli.ui.progress import RichProgressCallback
from repowise.core.pipeline.progress import emit_warning


def _non_tty_console() -> tuple[Console, io.StringIO]:
    """A console whose file is a pipe, the way a piped CLI run gets one."""
    buf = io.StringIO()
    console = Console(file=buf, width=200)
    assert console.is_terminal is False, "fixture must model a non-TTY"
    return console, buf


def test_a_warning_reaches_a_piped_stdout() -> None:
    """The load-bearing assumption, stated as an assertion."""
    console, buf = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_phase_start("parse", 10)
        callback.on_message("warning", "Parallel parsing unavailable (boom)")

    assert "Parallel parsing unavailable (boom)" in buf.getvalue()


def test_emit_warning_reaches_a_piped_stdout() -> None:
    """Through the helper the pipeline actually calls, not just the method."""
    console, buf = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        emit_warning(RichProgressCallback(bar, console), "Index checkpoint not saved (disk full)")

    assert "Index checkpoint not saved (disk full)" in buf.getvalue()


def test_emit_warning_tolerates_a_missing_channel() -> None:
    """A reporting failure must never abort a run that was otherwise fine."""

    class _NoMessages:
        pass

    class _Raises:
        def on_message(self, level: str, text: str) -> None:
            raise RuntimeError("console is gone")

    emit_warning(None, "nobody listening")
    emit_warning(_NoMessages(), "no such method")
    emit_warning(_Raises(), "raises")


def test_warnings_are_collected_for_the_run_record() -> None:
    """Printing is for humans; an agent needs it after the output is gone."""
    console, _ = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_message("info", "Scanned 12,431 files")
        callback.on_message("warning", "Execution flow tracing skipped (boom)")
        callback.on_message("error", "Analysis checkpoint not saved (disk full)")

    # ``info`` carries neutral facts and is not a degradation.
    assert callback.warnings == [
        "Execution flow tracing skipped (boom)",
        "Analysis checkpoint not saved (disk full)",
    ]


def test_degraded_run_is_recorded_in_state_json(tmp_path: Path, monkeypatch) -> None:
    """The machine-readable half.

    Exit code and completion panel look identical whether or not a phase
    silently degraded, so ``state.json`` is where a scripted run finds out.
    """
    from repowise.cli.commands.init_cmd import persistence

    (tmp_path / ".repowise").mkdir(parents=True)
    monkeypatch.setattr(persistence, "get_head_commit", lambda _p: "abc123")
    monkeypatch.setattr(persistence, "run_async", lambda _c: 7)
    monkeypatch.setattr(persistence, "stamp_offered_slots", lambda *a, **k: None)
    monkeypatch.setattr(persistence, "config_fingerprint", lambda _p: "fp")
    monkeypatch.setattr(persistence, "head_commit_ts", lambda _p: None)
    monkeypatch.setattr(persistence, "save_config", lambda *a, **k: None)

    class _Provider:
        provider_name = "openai"
        model_name = "gpt-5.6-luna"

    class _Result:
        generated_pages: ClassVar[list] = []
        knowledge_graph_result = None
        health_report = None

    persistence.save_full_state_and_config(
        repo_path=tmp_path,
        result=_Result(),
        provider=_Provider(),
        phase_timings={},
        degraded=["Execution flow tracing skipped (boom)"],
        embedder_name_resolved="openai",
        exclude_patterns=[],
        commit_limit=None,
        resolved_commit_limit=500,
        resolved_reasoning="medium",
    )

    state = json.loads((tmp_path / ".repowise" / "state.json").read_text(encoding="utf-8"))
    assert state["degraded"] == ["Execution flow tracing skipped (boom)"]


def test_a_clean_run_records_no_degraded_key(tmp_path: Path, monkeypatch) -> None:
    """An empty list is a third state nothing should have to interpret."""
    from repowise.cli.commands.init_cmd import persistence

    (tmp_path / ".repowise").mkdir(parents=True)
    monkeypatch.setattr(persistence, "get_head_commit", lambda _p: "abc123")
    monkeypatch.setattr(persistence, "run_async", lambda _c: 7)
    monkeypatch.setattr(persistence, "stamp_offered_slots", lambda *a, **k: None)
    monkeypatch.setattr(persistence, "config_fingerprint", lambda _p: "fp")
    monkeypatch.setattr(persistence, "head_commit_ts", lambda _p: None)
    monkeypatch.setattr(persistence, "save_config", lambda *a, **k: None)

    class _Provider:
        provider_name = "openai"
        model_name = "gpt-5.6-luna"

    class _Result:
        generated_pages: ClassVar[list] = []
        knowledge_graph_result = None
        health_report = None

    persistence.save_full_state_and_config(
        repo_path=tmp_path,
        result=_Result(),
        provider=_Provider(),
        phase_timings={},
        degraded=[],
        embedder_name_resolved="openai",
        exclude_patterns=[],
        commit_limit=None,
        resolved_commit_limit=500,
        resolved_reasoning="medium",
    )

    state = json.loads((tmp_path / ".repowise" / "state.json").read_text(encoding="utf-8"))
    assert "degraded" not in state


def test_a_clean_rerun_clears_a_previous_runs_degradation(tmp_path: Path, monkeypatch) -> None:
    """The key describes *this* run, or it is absent.

    Both writers read the previous state.json back and mutate it, so only ever
    setting the key would mark a repo degraded permanently: the re-run that
    fixed the problem writes nothing, the stale list is re-serialised, and
    every later ``update`` carries it forward.
    """
    from repowise.cli.commands.init_cmd import persistence

    (tmp_path / ".repowise").mkdir(parents=True)
    monkeypatch.setattr(persistence, "get_head_commit", lambda _p: "abc123")
    monkeypatch.setattr(persistence, "run_async", lambda _c: 7)
    monkeypatch.setattr(persistence, "stamp_offered_slots", lambda *a, **k: None)
    monkeypatch.setattr(persistence, "config_fingerprint", lambda _p: "fp")
    monkeypatch.setattr(persistence, "head_commit_ts", lambda _p: None)
    monkeypatch.setattr(persistence, "save_config", lambda *a, **k: None)

    class _Provider:
        provider_name = "openai"
        model_name = "gpt-5.6-luna"

    class _Result:
        generated_pages: ClassVar[list] = []
        knowledge_graph_result = None
        health_report = None

    def _save(degraded: list[str]) -> dict:
        persistence.save_full_state_and_config(
            repo_path=tmp_path,
            result=_Result(),
            provider=_Provider(),
            phase_timings={},
            degraded=degraded,
            embedder_name_resolved="openai",
            exclude_patterns=[],
            commit_limit=None,
            resolved_commit_limit=500,
            resolved_reasoning="medium",
        )
        return json.loads((tmp_path / ".repowise" / "state.json").read_text(encoding="utf-8"))

    assert _save(["Execution flow tracing skipped (boom)"])["degraded"]
    # The fix lands and the next run is clean.
    assert "degraded" not in _save([])


def test_a_key_quoted_back_by_a_provider_is_not_written_to_disk() -> None:
    """Auth errors echo the offending key, and these messages interpolate them.

    That was transient terminal output. Once the same text is persisted to
    ``.repowise/state.json`` it is a secret at rest in the file agents read.
    """
    from repowise.cli.ui.progress import redact_secrets

    console, _ = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_message(
            "warning",
            "Decision extraction skipped: Incorrect API key provided: sk-abcd1234efgh5678",
        )

    assert callback.warnings == [
        "Decision extraction skipped: Incorrect API key provided: [redacted]"
    ]
    # The paths and counts that make these messages useful must survive.
    kept = redact_secrets("No parser installed for: bash (1,204 files) at /repo/.repowise/.env")
    assert kept == "No parser installed for: bash (1,204 files) at /repo/.repowise/.env"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("auth failed: glpat" + "-0123456789abcdefghij", "auth failed: [redacted]"),
        ("register: GR1348941" + "0123456789abcdefghij", "register: [redacted]"),
        ("pat " + "0123456789ABCDEFGHIJ" * 3 + "0123456789abcdef" + "AZDO0123", "pat [redacted]"),
        (
            "fatal: could not read https://ci:Zq8vT2mLw9@git.internal/r.git",  # pragma: allowlist secret
            "fatal: could not read https://***@git.internal/r.git",
        ),
        # Nothing to hide: a username alone, an scp-style remote, a plain URL.
        ("ssh://git@github.com/o/r.git", "ssh://git@github.com/o/r.git"),
        ("git@github.com:o/r.git", "git@github.com:o/r.git"),
        ("see https://host:8443/a@b", "see https://host:8443/a@b"),
    ],
)
def test_forge_tokens_and_url_credentials_are_redacted(text: str, expected: str) -> None:
    from repowise.cli.ui.progress import redact_secrets

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "phase_fn",
    [
        pytest.param("flows", id="execution-flow-tracing"),
        pytest.param("hints", id="dynamic-edge-hints"),
    ],
)
def test_a_swallowed_pipeline_failure_is_now_reported(phase_fn: str) -> None:
    """The shape of the defect, at the two sites that most often hide it.

    Both of these catch, log at ``warning``, and continue. The CLI pins
    ``repowise.core`` to ERROR, so before this the run printed nothing and the
    resulting wiki was quietly missing a whole class of content.
    """
    console, buf = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        if phase_fn == "flows":
            emit_warning(callback, "Execution flow tracing skipped (boom); entry-point scores")
        else:
            emit_warning(callback, "Dynamic edge hints skipped (boom); framework-wired call edges")

    assert "skipped (boom)" in buf.getvalue()
    assert callback.warnings and "skipped (boom)" in callback.warnings[0]


def test_notices_are_shown_but_not_recorded_as_degradation() -> None:
    """Size-skip lines and progress tips are informational, not degradations.

    ``init`` persists ``callback.warnings`` as ``state["degraded"]`` and the MCP
    server serves it on every reply, so a ``notice`` must render but never be
    collected (#3185).
    """
    console, buf = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_message("notice", "  Not indexed: big.cs (9,745 KB, over the 2,048 KB limit)")
        callback.on_message("warning", "Execution flow tracing skipped (boom)")

    assert "Not indexed: big.cs" in buf.getvalue()
    assert callback.warnings == ["Execution flow tracing skipped (boom)"]


def test_size_skipped_files_do_not_reach_state_degraded() -> None:
    """End to end through init's collection: a skipped large file leaves
    ``state["degraded"]`` empty, while a real degradation still lands there."""
    from repowise.core.ingestion.traverser import SkippedSourceFile
    from repowise.core.pipeline.phases.ingestion import _emit_traversal_summary

    class _Stats:
        total_paths_walked = 10
        lang_counts: ClassVar[dict] = {}
        skipped_source_files: ClassVar[list] = [
            SkippedSourceFile("src/TestData.g.cs", 9745, "over_max_size"),
            SkippedSourceFile("src/hw.h", 520, "minified"),
        ]

    console, buf = _non_tty_console()
    with Progress(TextColumn("{task.description}"), console=console) as bar:
        callback = RichProgressCallback(bar, console)
        _emit_traversal_summary(callback, _Stats(), included=8)
        assert callback.warnings == []
        callback.on_message("warning", "Git indexing skipped: boom")

    assert "Not indexed: src/TestData.g.cs" in buf.getvalue()
    assert callback.warnings == ["Git indexing skipped: boom"]


def test_a_step_start_reaches_a_piped_stdout() -> None:
    """A log must name the long step it is in, not only the ones that finished."""
    from repowise.cli.ui.progress_display import make_progress

    console, buf = _non_tty_console()
    with make_progress(console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_phase_start("git", None)
        started = buf.getvalue()
        # Re-announcing with the total does not print a second start line.
        callback.on_phase_start("git", 3)
        for _ in range(3):
            callback.on_item_done("git")
        callback.on_phase_done("git")

    assert "Indexing file history" in started
    assert buf.getvalue().count("Indexing file history") == 2  # start + done


def test_a_failed_step_prints_no_done_row_when_its_done_report_follows() -> None:
    """The git phase closes as failed, then reports done for timings and hooks."""
    from repowise.cli.ui.progress_display import make_progress
    from repowise.core.pipeline.progress import emit_phase_failed

    console, buf = _non_tty_console()
    with make_progress(console) as bar:
        callback = RichProgressCallback(bar, console)
        callback.on_phase_start("git", None)
        emit_phase_failed(callback, "git")
        callback.on_phase_done("git")
        # A step run again after it closed gets a fresh start line.
        callback.on_phase_start("git", None)

    assert buf.getvalue().count("Indexing file history") == 2  # two start lines


def _init_options(**overrides):
    from repowise.cli.commands.init_cmd._options import InitOptions

    defaults = {
        "path": None,
        "provider_name": None,
        "model": None,
        "embedder_name": None,
        "skip_tests": False,
        "skip_infra": False,
        "dry_run": False,
        "yes": False,
        "resume": False,
        "force": False,
        "concurrency": 10,
        "reasoning": None,
        "test_run": False,
        "prose": None,
        "index_only": False,
        "docs_opt": None,
        "run_mode": "standard",
        "exclude": (),
        "commit_limit": None,
        "follow_renames": None,
        "no_claude_md": False,
        "seed_from": None,
        "no_seed": False,
        "agents_md": None,
        "codex_setup": None,
        "distill_hook": None,
        "hook": None,
        "editor_setup": True,
        "save_key": True,
        "include_submodules": False,
        "no_workspace": False,
        "init_all": False,
        "repos": None,
        "onboarding": True,
        "max_file_pages_opt": None,
        "coverage_report": (),
        "wiki_style": None,
        "language_opt": None,
        "no_cost_tracking": False,
        "verbose": False,
        "progress": "rich",
    }
    defaults.update(overrides)
    return InitOptions(**defaults)


def test_progress_json_implies_noninteractive_without_approving_spend() -> None:
    """``--progress json`` disables prompts while preserving explicit ``--yes`` for spend."""
    from repowise.cli.commands.init_cmd._options import resolve_structural_flags
    from repowise.cli.commands.init_cmd._prepare import _interactive_gate

    json_opts = resolve_structural_flags(_init_options(progress="json", yes=False))
    assert json_opts.yes is True
    assert json_opts.approve_spend is False
    assert (
        _interactive_gate(
            isatty=True,
            provider_name=json_opts.provider_name,
            index_only=json_opts.index_only,
            yes=json_opts.yes,
            resume=json_opts.resume,
        )
        is False
    )

    json_yes_opts = resolve_structural_flags(_init_options(progress="json", yes=True))
    assert json_yes_opts.yes is True
    assert json_yes_opts.approve_spend is True

    rich_opts = resolve_structural_flags(_init_options(progress="rich", yes=False))
    assert rich_opts.yes is False
    assert rich_opts.approve_spend is False
    assert (
        _interactive_gate(
            isatty=True,
            provider_name=rich_opts.provider_name,
            index_only=rich_opts.index_only,
            yes=rich_opts.yes,
            resume=rich_opts.resume,
        )
        is True
    )


def test_cost_gate_declines_without_prompting_in_json_progress_on_tty(monkeypatch) -> None:
    """Over-threshold spend in ``--progress json`` without ``--yes`` never prompts on stdout."""
    import sys
    from types import SimpleNamespace

    import click

    from repowise.cli import agent_events
    from repowise.cli.cost_gate import COST_GATE_USD, cost_gate_declined

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)

    def _boom(*_a, **_k):
        raise AssertionError("click.confirm must not be called in --progress json mode")

    monkeypatch.setattr(click, "confirm", _boom)

    est = SimpleNamespace(estimated_cost_usd=COST_GATE_USD + 1.0)
    console, _ = _non_tty_console()
    with agent_events.open_stream(console):
        assert cost_gate_declined(est, yes=False, message="Continue?") is True
        assert cost_gate_declined(est, yes=True, message="Continue?") is False


def test_init_progress_json_on_tty_emits_only_json_lines(tmp_path: Path, monkeypatch) -> None:
    """``repowise init --progress json`` on a TTY never opens the plan screen."""
    import sys

    from click.testing import CliRunner

    from repowise.cli.commands.init_cmd import _questions
    from repowise.cli.commands.init_cmd.command import init_command

    (tmp_path / "app.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        _questions,
        "_ask_questions",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("plan screen must not open")),
    )

    runner = CliRunner(mix_stderr=False)
    result = runner.invoke(
        init_command,
        [str(tmp_path), "--progress", "json", "--no-editor-setup", "--no-workspace"],
    )
    assert result.exit_code == 0, result.output
    stdout_lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert stdout_lines, "expected JSON event lines on stdout"
    for line in stdout_lines:
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"non-JSON stdout line: {line!r}") from exc
        assert isinstance(parsed, dict)
        assert "event" in parsed
