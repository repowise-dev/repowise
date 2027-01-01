"""`repowise init` exit codes: 0 ready, 2 finished with gaps, 130 interrupted."""

from __future__ import annotations

import json
import signal
import sys
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from repowise.cli.commands.init_cmd import _generate, _ingest, _interactive, command
from repowise.cli.commands.init_cmd._exit import exit_on_gaps, run_gaps
from repowise.cli.exit_codes import EXIT_DEGRADED, EXIT_INTERRUPTED
from repowise.cli.main import cli
from repowise.core.cancellation import (
    CancellationToken,
    PipelineCancelled,
    set_active_token,
)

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


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for var in _KEYS:
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "app.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    return tmp_path


def _init(repo, *flags):
    return CliRunner().invoke(cli, ["init", str(repo), "--no-workspace", *flags])


@pytest.mark.parametrize("signal", [KeyboardInterrupt, PipelineCancelled])
def test_interrupt_while_indexing_exits_130(repo, monkeypatch, signal):
    async def _stop(*_a, **_k):
        raise signal

    monkeypatch.setattr(_ingest, "_index_with_resume", _stop)

    result = _init(repo, "--no-prose", "--yes")

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    assert "Interrupted." in result.output
    assert "repowise init --resume" in result.output


def test_interrupt_after_indexing_exits_130(repo, monkeypatch):
    """Ctrl-C outside the pipeline's own handler, e.g. during generation."""

    def _stop(_run):
        raise KeyboardInterrupt

    monkeypatch.setattr(command, "_generate", _stop)

    result = _init(repo, "--no-prose", "--yes")

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    assert "repowise init --resume" in result.output


def test_prompt_abort_exits_130(repo, monkeypatch):
    """Ctrl-C inside a Click prompt raises click.Abort and still exits 130."""

    def _abort(*_a, **_k):
        raise click.Abort

    monkeypatch.setattr(command, "_generate", _abort)

    result = _init(repo, "--no-prose", "--yes")

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    assert "Interrupted." in result.output
    assert "repowise init --resume" in result.output


def test_prompt_abort_with_json_progress_reports_interrupted(repo, monkeypatch):
    """With --progress json, a Click abort ends with status 'interrupted'."""

    def _abort(*_a, **_k):
        raise click.Abort

    monkeypatch.setattr(command, "_generate", _abort)

    result = CliRunner(mix_stderr=False).invoke(
        cli, ["init", str(repo), "--no-workspace", "--no-prose", "--yes", "--progress", "json"]
    )

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    summary = json.loads(result.stdout.strip().splitlines()[-1])
    assert summary["status"] == "interrupted"


def test_prompt_eof_does_not_exit_130(repo, monkeypatch, capsys):
    """EOF inside a Click prompt stays a plain abort, not exit 130."""

    def _eof(_prompt):
        raise EOFError

    def _confirm(_run):
        click.confirm("Continue?", default=False)

    monkeypatch.setattr(click.termui, "visible_prompt_func", _eof)
    monkeypatch.setattr(command, "_generate", _confirm)

    with pytest.raises(SystemExit) as exc:
        cli.main(["init", str(repo), "--no-workspace", "--no-prose", "--yes"])

    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "Aborted!" in captured.err
    assert "Interrupted." not in captured.out + captured.err


def test_workspace_hook_prompt_eof_skips_hook(repo, monkeypatch, capsys):
    """EOF at the optional workspace repo picker must leave a finished init successful."""

    def _eof(_prompt):
        raise EOFError

    def _offer(_opts):
        written = _interactive.offer_hook_install(command.console, [repo / "a", repo / "b"])
        assert written == []

    monkeypatch.delenv("REPOWISE_SKIP_EDITOR_SETUP", raising=False)
    monkeypatch.setattr(_interactive, "stdin_is_console", lambda: True)
    monkeypatch.setattr("repowise.cli.hooks.status", lambda _path: "missing")
    monkeypatch.setattr(click.termui, "visible_prompt_func", _eof)
    monkeypatch.setattr(command, "_run_init", _offer)

    with pytest.raises(SystemExit) as exc:
        cli.main(["init", str(repo)])

    assert exc.value.code == 0
    captured = capsys.readouterr()
    assert "Repos [all]" in captured.out
    assert "Skipped the hook" in captured.out
    assert "Aborted!" not in captured.err


@pytest.mark.parametrize("progress", ["rich", "json"])
def test_internal_eof_preserves_diagnostic(repo, monkeypatch, capsys, progress):
    """An internal EOF should reach Click unchanged and keep its diagnostic in JSON."""

    def _fail(_opts):
        raise EOFError("truncated index")

    monkeypatch.setattr(command, "_run_init", _fail)

    # Invoke the command directly, before Click's main() converts EOFError to Abort.
    with (
        command.init_command.make_context("init", [str(repo), "--progress", progress]) as ctx,
        pytest.raises(EOFError, match="truncated index"),
    ):
        command.init_command.invoke(ctx)

    if progress == "json":
        summary = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
        assert summary["status"] == "failed"
        assert summary["error"] == "truncated index"


def test_a_run_with_warnings_exits_degraded(repo, monkeypatch):
    """A degraded result: the index is saved and the last line says why."""
    real = _ingest.index_repository

    def _with_warning(run):
        real(run)
        run.run_warnings.append("Git history skipped: repository is shallow")

    monkeypatch.setattr(command, "index_repository", _with_warning)

    result = _init(repo, "--no-prose", "--yes")

    assert result.exit_code == EXIT_DEGRADED, result.output
    assert "Finished with gaps: 1 warning(s) while indexing (see above)." in " ".join(result.output.split())
    assert (repo / ".repowise" / "state.json").exists()


def test_unconfirmed_cost_builds_from_code_and_exits_degraded(repo, monkeypatch):
    """No terminal and no --yes over the gate: built from code, exit 2, names --yes."""
    est = SimpleNamespace(estimated_cost_usd=9.0, cost_range=None, is_calibrated=False)
    monkeypatch.setattr(_generate, "estimate_generation", lambda **_k: ([], est))
    monkeypatch.setattr(_generate, "_print_generation_plan", lambda *_a, **_k: None)

    result = _init(repo, "--provider", "mock")

    assert result.exit_code == EXIT_DEGRADED, result.output
    out = " ".join(result.output.split())
    assert "Finished with gaps: documentation built from code" in out
    assert "Re-run with --yes to accept the cost" in out
    state = json.loads((repo / ".repowise" / "state.json").read_text(encoding="utf-8"))
    assert state["docs_mode"] == "deterministic"


def test_overwrite_guard_names_no_prose(repo):
    (repo / ".repowise").mkdir()
    (repo / ".repowise" / "state.json").write_text(
        json.dumps({"docs_mode": "llm", "last_sync_commit": "abc"}), encoding="utf-8"
    )

    result = _init(repo, "--no-prose")

    assert result.exit_code == 1, result.output
    out = " ".join(result.output.split())
    assert "drop --no-prose" in out
    assert "--index-only" not in out


def test_a_clean_no_prose_run_exits_0(repo):
    """A keyless run on a small repo finishes with nothing to report."""
    result = _init(repo, "--no-prose", "--yes", "--embedder", "mock", "--no-editor-setup")

    assert result.exit_code == 0, result.output
    assert "Finished with gaps" not in result.output


def test_a_page_that_fails_to_render_on_a_no_prose_run_exits_degraded(repo, monkeypatch):
    """A keyless page that cannot render is a real failure, never a skip."""
    from jinja2 import TemplateNotFound

    from repowise.core.generation.page_generator import PageGenerator

    def _missing(*_a, **_k):
        raise TemplateNotFound("stub/repo_overview.j2")

    monkeypatch.setattr(PageGenerator, "_stub_repo_overview", _missing)

    result = _init(repo, "--no-prose", "--yes", "--embedder", "mock", "--no-editor-setup")

    assert result.exit_code == EXIT_DEGRADED, result.output
    assert "Finished with gaps: 1 page failed to generate" in " ".join(result.output.split())


def test_help_names_the_exit_codes():
    result = CliRunner().invoke(cli, ["init", "--help"])
    assert "Exit codes: 0 ready, 2 finished with gaps" in " ".join(result.output.split())


def test_no_gaps_returns_and_any_gap_exits_degraded():
    assert run_gaps(failed_page_ids=[], embed_error=None) == []
    exit_on_gaps([])
    gaps = run_gaps(
        failed_page_ids=["module_page:src/shared"], embed_error="Embedding failed for 1 page(s)."
    )
    assert gaps == [
        "1 page failed to generate; write it with: "
        "repowise generate --page module_page:src/shared",
        "Embedding failed for 1 page(s)",
    ]
    with pytest.raises(SystemExit) as exc:
        exit_on_gaps(gaps)
    assert exc.value.code == EXIT_DEGRADED
    assert exc.value.status == "degraded"


def test_each_gap_reports_a_fixed_kind():
    from repowise.cli.commands.init_cmd._exit import COST_UNCONFIRMED_BUILT, gap_kind
    from repowise.cli.platform import telemetry
    from repowise.cli.providers import embed_failure_message

    pages_gap = run_gaps(failed_page_ids=["module_page:a"], embed_error=None)[0]
    assert gap_kind(pages_gap) == "pages_failed"
    assert gap_kind(embed_failure_message("openai", 3)) == "embed_failed"
    assert gap_kind(f"api: {COST_UNCONFIRMED_BUILT}") == "cost_unconfirmed"
    assert gap_kind("api: documentation not written (failed to generate)") == "docs_failed"
    assert gap_kind("2 warning(s) while indexing (see above)") == "index_warnings"
    assert gap_kind("1 repo(s) failed to index (api)") == "repos_failed"
    assert gap_kind("something new") == "other"

    telemetry.drain_command_outcome()
    with pytest.raises(SystemExit):
        exit_on_gaps(["2 warning(s) while indexing (see above)", COST_UNCONFIRMED_BUILT])
    assert telemetry.drain_command_outcome() == {"gap_kinds": "cost_unconfirmed,index_warnings"}


def test_a_first_interrupt_stops_at_the_next_step_start_but_lets_a_checkpoint_run():
    started = []
    progress = _ingest._StopAtStepStart(
        SimpleNamespace(on_phase_start=lambda phase, total: started.append(phase))
    )
    token = CancellationToken()
    set_active_token(token)
    try:
        progress.on_phase_start("parse", 3)
        token.cancel()
        progress.on_phase_start("checkpoint.index", None)
        with pytest.raises(PipelineCancelled):
            progress.on_phase_start("graph.metrics", 4)
    finally:
        set_active_token(None)

    assert started == ["parse", "checkpoint.index"]


@pytest.mark.skipif(sys.platform == "win32", reason="raises SIGINT in this process")
def test_a_first_ctrl_c_is_acknowledged_once_and_exits_130(repo, monkeypatch):
    from repowise.core.pipeline.phases import ingestion

    real = ingestion._build_graph

    async def _ctrl_c_then_build(*args, **kwargs):
        signal.raise_signal(signal.SIGINT)
        await real(*args, **kwargs)

    monkeypatch.setattr(ingestion, "_build_graph", _ctrl_c_then_build)

    result = _init(repo, "--no-prose", "--yes")

    assert result.exit_code == EXIT_INTERRUPTED, result.output
    out = " ".join(result.output.split())
    assert out.count(_ingest.STOPPING_NOTICE) == 1
    assert "repowise init --resume" in out


def test_failed_pages_gap_names_the_command_that_writes_them():
    """Exit 2's contract: the last line names the gap and its fix."""
    from repowise.cli.commands.init_cmd._exit import failed_pages_gap

    two = failed_pages_gap(["module_page:src/a", "flow_page:src/b.py::Run.go"])
    assert two.endswith(
        "repowise generate --page module_page:src/a --page flow_page:src/b.py::Run.go"
    )
    assert two.startswith("2 pages failed")
    spaced = failed_pages_gap(["module_page:my docs"])
    assert spaced.endswith("--page 'module_page:my docs'")
    many = failed_pages_gap([f"module_page:m{i}" for i in range(5)])
    assert many == "5 pages failed to generate; write them with: repowise generate --unwritten"
    structural = failed_pages_gap(["file_page:src/a.py"])
    assert structural.endswith("repowise init --resume")


def test_a_run_built_from_code_resumes_its_failed_pages_from_code():
    """``generate`` needs a model, which a --no-prose run did not use."""
    from repowise.cli.commands.init_cmd._exit import failed_pages_gap

    gap = failed_pages_gap(["module_page:src/a"], from_code=True)
    assert gap.endswith("write it with: repowise init --resume --no-prose")
    assert run_gaps(failed_page_ids=["module_page:src/a"], embed_error=None, from_code=True) == [
        gap
    ]


def test_indexing_warnings_report_which_step_warned():
    from repowise.cli.commands.init_cmd._exit import warning_kinds

    kinds = warning_kinds(
        [
            "Git indexing skipped: Failed to initialize: Bad git executable.",
            "Git history skipped for partial clone (filter: blob:none) to avoid fetching",
            "No parser installed for: kotlin (3 files). These files are indexed",
            # Names the analyses it would recompute, and is still a checkpoint.
            "Analysis checkpoint not saved (disk full); a resumed run will have to "
            "recompute dead code, health and decisions.",
            "Decision extraction skipped: boom",
            "  ↳ coverage lcov.info: unreadable",
            "Health analysis skipped: boom",
            "something new",
        ]
    )
    assert kinds == (
        "checkpoint,coverage,decisions,git,git_partial_clone,grammar_missing,health,other"
    )
    # The exception text after the colon never decides the label.
    assert warning_kinds(["Health analysis skipped: no coverage table"]) == "health"
    assert warning_kinds(["  ↳ 3 report file(s) did not map to the repo tree"]) == "coverage"


def test_init_while_an_update_holds_the_lock_names_the_owner_and_a_reason(repo):
    from repowise.core.update_lock import release_update_lock, try_acquire_update_lock

    assert try_acquire_update_lock(repo, None) is None
    try:
        result = CliRunner().invoke(
            cli, ["init", str(repo), "--no-workspace", "--no-prose", "--yes"], standalone_mode=False
        )
    finally:
        release_update_lock(repo)

    assert getattr(result.exception, "reason", None) == "update_running"
    assert str(result.exception).startswith("Another `repowise update` (pid ")


def test_provider_validation_failure_says_where_the_key_came_from_and_the_way_round(
    repo, monkeypatch
):
    from repowise.cli.commands.init_cmd._provider import _validation_fix

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-bad")
    fix = _validation_fix("anthropic", repo)
    assert "read from env:ANTHROPIC_API_KEY" in fix
    assert "--provider" in fix
    assert "repowise init --no-prose" in fix
    keyless = _validation_fix("codex", repo)
    assert keyless.startswith("Choose another provider with --provider")
