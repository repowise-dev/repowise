"""The generate summary accounts for every planned page and prints the cost."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from rich.console import Console

from repowise.cli.commands.generate_cmd import command
from repowise.cli.commands.generate_cmd.engine import GenerateOutcome
from repowise.core.generation.models import STUB_FALLBACK_ERROR


def _page(pid: str, **meta: object) -> SimpleNamespace:
    return SimpleNamespace(page_id=pid, metadata=dict(meta))


def _render(outcome: GenerateOutcome) -> str:
    rec = Console(record=True, width=300)
    with patch.object(command, "console", rec):
        command._report_outcome(outcome, 12.0)
    return rec.export_text()


def _outcome(**kw: object) -> GenerateOutcome:
    planned = {f"module_page:m{i}" for i in range(10)}
    base = dict(
        generated_pages=[
            _page("module_page:m0"),
            _page("module_page:m1"),
            _page("module_page:m2", reused_from_prior_run=True),
            _page("module_page:m3", **{STUB_FALLBACK_ERROR: "boom"}),
        ],
        total_pages=40,
        marked_stale=0,
        remaining_template_pages=1,
        plan=SimpleNamespace(generate_ids=planned),
        has_model_page=True,
        swept_page_ids=["module_page:m4", "module_page:m5", "module_page:m6", "module_page:gone"],
        cost_usd=0.4321,
        tokens=12345,
        stale_page_ids={"module_page:m7", "module_page:other"},
    )
    base.update(kw)
    return GenerateOutcome(**base)  # type: ignore[arg-type]


def test_account_for_plan_puts_every_planned_page_in_one_bucket() -> None:
    o = _outcome()
    counts = command._account_for_plan(o.plan.generate_ids, o.generated_pages, o.swept_page_ids)
    assert counts == {
        "written": 2,
        "unchanged": 1,
        "failed": 1,
        "retired": 3,
        "not_produced": 3,
    }
    assert sum(counts.values()) == len(o.plan.generate_ids)


def test_report_names_each_bucket_the_cost_and_next_steps() -> None:
    out = _render(_outcome())
    assert "Generated 3 of 10 planned pages (1 unchanged, no model call) in 12.0s." in out
    assert (
        "Not generated: 3 retired (merged into pages this run wrote), "
        "3 not produced (the code no longer yields them), 1 failed (kept as a stub)."
    ) in out
    assert "Cost: $0.432 (12,345 tokens)." in out
    assert "1 page(s) still unwritten. Run repowise generate --unwritten" in out
    # m7 was planned and not produced, so only the other stale page is retryable.
    assert "1 page(s) still stale. Run repowise generate --stale" in out
    assert "1 stale page(s) were not produced this run" in out


def test_failed_pages_print_their_reason_once() -> None:
    reason = "claude -p is not signed in. Run `claude auth login` as this user."
    out = _render(
        _outcome(
            generated_pages=[
                _page(f"module_page:m{i}", **{STUB_FALLBACK_ERROR: reason}) for i in range(3)
            ],
            swept_page_ids=[],
        )
    )
    assert "3 failed (kept as a stub)" in out
    assert out.count(reason) == 1


def test_exit_status_fails_only_when_nothing_was_written() -> None:
    failed = {STUB_FALLBACK_ERROR: "not signed in"}
    all_failed = _outcome(
        generated_pages=[_page(f"module_page:m{i}", **failed) for i in range(3)],
        swept_page_ids=[],
    )
    assert command._wrote_nothing_and_failed(all_failed)
    # A rerun that reuses some pages and fails the rest still wrote nothing.
    reused_and_failed = _outcome(
        generated_pages=[
            _page("module_page:m0", reused_from_prior_run=True),
            _page("module_page:m1", **failed),
        ],
        swept_page_ids=[],
    )
    assert command._wrote_nothing_and_failed(reused_and_failed)
    # Partial success keeps its pages and exits 0.
    assert not command._wrote_nothing_and_failed(_outcome())
    # Nothing failed (every page reused, or nothing planned): exit 0.
    reused = _outcome(
        generated_pages=[_page("module_page:m0", reused_from_prior_run=True)], swept_page_ids=[]
    )
    assert not command._wrote_nothing_and_failed(reused)
    empty = _outcome(generated_pages=[], plan=SimpleNamespace(generate_ids=set()))
    assert not command._wrote_nothing_and_failed(empty)


def test_clean_run_prints_no_leftover_lines() -> None:
    out = _render(
        _outcome(
            generated_pages=[_page(f"module_page:m{i}") for i in range(10)],
            swept_page_ids=[],
            remaining_template_pages=0,
            stale_page_ids=set(),
            cost_usd=0.0,
            tokens=0,
        )
    )
    assert "Generated 10 of 10 planned pages in 12.0s." in out
    assert "Not generated" not in out
    assert "Cost: $0.000 (0 tokens)." in out
    assert "Every concept page is now written." in out
    assert "stale" not in out


def test_a_run_where_every_page_failed_says_so_and_names_the_reason(monkeypatch, tmp_path) -> None:
    import click
    import pytest

    failed = {STUB_FALLBACK_ERROR: "not signed in"}
    all_failed = _outcome(
        generated_pages=[_page(f"module_page:m{i}", **failed) for i in range(3)],
        swept_page_ids=[],
    )
    monkeypatch.setattr(command, "resolve_repo_path", lambda p: tmp_path)
    monkeypatch.setattr(command, "load_dotenv", lambda p: None)
    monkeypatch.setattr(command, "load_state", lambda p: {"last_sync_commit": "abc"})
    monkeypatch.setattr(command, "load_config", lambda p: {})
    monkeypatch.setattr(command, "has_documentation", lambda p: None)
    monkeypatch.setattr(command, "_generate_provider", lambda *a, **k: None)
    monkeypatch.setattr(command, "_generation_config", lambda *a: None)
    monkeypatch.setattr(command, "_announce_embedder", lambda *a: ("openai", True))
    monkeypatch.setattr(command, "_reembed_after_upgrade", lambda *a: pytest.fail("re-embedded"))
    monkeypatch.setattr(command, "_write_state", lambda *a, **k: None)
    monkeypatch.setattr(command, "run_scoped_generation", lambda *a, **k: None)
    results = iter([True, all_failed])
    monkeypatch.setattr(command, "run_async", lambda coro: next(results))
    rec = Console(record=True, width=300)
    monkeypatch.setattr(command, "console", rec)

    with pytest.raises(click.exceptions.Exit) as exc:
        command.run_generate(str(tmp_path), unwritten=True, yes=True)
    assert exc.value.exit_code == 1
    assert exc.value.reason == "all_pages_failed"
    assert "No page was written: every planned page failed." in rec.export_text()


def test_the_kind_most_failed_pages_share_is_reported() -> None:
    """all_pages_failed alone cannot say whether a key, a limit or the network failed it."""
    from repowise.cli.platform import telemetry
    from repowise.core.generation.models import STUB_FALLBACK_HINT

    def failed(kind: str | None) -> SimpleNamespace:
        hint = {STUB_FALLBACK_HINT: {"kind": kind, "message": "m"}} if kind else {}
        return _page("module_page:m", **{STUB_FALLBACK_ERROR: "boom"}, **hint)

    telemetry.drain_command_outcome()
    command._record_page_failure_kind(
        [failed("rate_limit"), failed("rate_limit"), failed("auth"), _page("module_page:ok")]
    )
    assert telemetry.drain_command_outcome() == {"page_failure_kind": "rate_limit"}

    command._record_page_failure_kind([failed(None), failed("made_up")])
    assert telemetry.drain_command_outcome() == {"page_failure_kind": "other"}

    command._record_page_failure_kind([_page("module_page:ok")])
    assert telemetry.drain_command_outcome() == {}


def test_a_windows_nul_stdin_is_not_asked_the_cascade_question(monkeypatch) -> None:
    """``< NUL`` passes isatty() on Windows, and the empty read failed the run."""
    import io
    import sys

    from repowise.cli import _stdio

    class _Nul(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(sys, "stdin", _Nul())
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(_stdio, "_windows_console", lambda stream: False)

    _, interactive, _ = command._selection(
        all_pages=False,
        unwritten=False,
        stale=False,
        path_globs=(),
        page_ids=(),
        cascade=None,
        yes=False,
    )

    assert interactive is False


async def test_a_refused_key_stops_the_run_before_any_page(monkeypatch, tmp_path) -> None:
    import click
    import pytest

    from repowise.cli.commands.generate_cmd import engine
    from repowise.core.pipeline import scoped_generation
    from repowise.core.providers.llm.base import ProviderError

    calls: list[str] = []

    class _Refused:
        provider_name = "openai"
        model_name = "m"

        async def generate(self, *args, **kwargs):
            calls.append("check")
            raise ProviderError("openai", "401", status_code=401)

    async def rehydrate(*a, **k):
        return SimpleNamespace(parsed_files=[], records=[], deps={})

    async def generation(*a, **k):
        pytest.fail("generation started")

    planned = {"module_page:a"}
    plan = SimpleNamespace(
        generate_ids=planned, unknown_page_ids=(), cost_plans=[], stale_ids=set()
    )
    monkeypatch.setattr(scoped_generation, "rehydrate_repo", rehydrate)
    monkeypatch.setattr(scoped_generation, "execute_scoped_generation", generation)
    monkeypatch.setattr(engine, "resolve_scope", lambda **k: plan)
    monkeypatch.setattr(engine, "narrow_to_model_written", lambda p, records: p)
    monkeypatch.setattr("repowise.core.decision_lanes.plan_decision_lanes", lambda *a: None)
    (tmp_path / ".repowise").mkdir()

    async def run(*, accepted: bool):
        return await engine.run_scoped_generation(
            tmp_path,
            _Refused(),
            None,
            intent=None,
            cascade_mode="none",
            exclude_patterns=[],
            embedder_name="mock",
            yes=True,
            dry_run=False,
            gate_cost=lambda *a, **k: accepted,
            check_provider=command._provider_check(_Refused(), "auto", tmp_path),
        )

    # A declined cost, and a selection with no pages, spend no call.
    assert await run(accepted=False) is None
    plan.generate_ids = set()
    assert await run(accepted=True) is None
    assert calls == []

    plan.generate_ids = planned
    with pytest.raises(click.ClickException) as exc:
        await run(accepted=True)
    assert exc.value.reason == "provider_validation_failed"
    assert not (tmp_path / ".repowise" / "state.json").exists()
