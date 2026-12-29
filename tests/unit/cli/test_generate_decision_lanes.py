"""``generate`` and ``update --full`` price, run and settle the decision lanes a keyless init skipped."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from repowise.cli.commands import decision_lanes as cli_lanes
from repowise.cli.commands import status_cmd, upgrade_flow
from repowise.cli.commands.generate_cmd import command as generate_command
from repowise.cli.helpers import load_state, save_state
from repowise.core.cost_estimator import PageTypePlan
from repowise.core.decision_lanes import (
    PENDING_DECISION_LANES_KEY,
    DecisionLaneOutcome,
    DecisionLanePlan,
)

LANES = ("pr", "git_archaeology", "comment")
MOCK = SimpleNamespace(provider_name="mock", model_name="mock")


def _capture(monkeypatch: pytest.MonkeyPatch, *modules) -> io.StringIO:
    buf = io.StringIO()
    console = Console(file=buf, width=200, force_terminal=False)
    for module in modules:
        monkeypatch.setattr(module, "console", console)
    return buf


def _gate(**kwargs) -> bool:
    gate = generate_command._make_gate(kwargs["dry_run"])
    return gate(
        [PageTypePlan(page_type="module_page", count=3, level=0)],
        kwargs["provider"],
        Path("."),
        yes=True,
        dry_run=kwargs["dry_run"],
        decisions=DecisionLanePlan(LANES, calls=4),
    )


def test_keyless_dry_run_names_the_decision_lanes_on_their_own_line(monkeypatch) -> None:
    buf = _capture(monkeypatch, generate_command, cli_lanes)
    assert _gate(provider=None, dry_run=True) is False
    out = buf.getvalue()
    assert "Writing 3 pages" in out
    # 4 calls at the decision-call heuristic of 7,500 tokens each.
    assert "Decisions from PRs, history and comments: about 30,000 tokens (4 model calls)." in out
    assert "there is no price" in out
    assert "Dry run, nothing generated." in out


def test_priced_dry_run_includes_the_decision_lanes(monkeypatch) -> None:
    buf = _capture(monkeypatch, generate_command, cli_lanes)
    assert _gate(provider=MOCK, dry_run=True) is False
    out = buf.getvalue()
    assert "Decisions from PRs, history and comments: about 30,000 tokens (4 model calls), $0.00." in out
    assert "Estimated" in out


def test_generate_state_write_clears_the_lanes_that_ran(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    state = {PENDING_DECISION_LANES_KEY: list(LANES)}
    outcome = SimpleNamespace(
        total_pages=1,
        remaining_template_pages=0,
        has_model_page=True,
        generated_pages=[],
        decision_lanes=DecisionLaneOutcome(found=2, still_pending=("comment",)),
    )
    generate_command._write_state(tmp_path, state, MOCK, outcome)
    assert load_state(tmp_path)[PENDING_DECISION_LANES_KEY] == ["comment"]

    outcome.decision_lanes = DecisionLaneOutcome(found=0, still_pending=())
    generate_command._write_state(tmp_path, state, MOCK, outcome)
    assert PENDING_DECISION_LANES_KEY not in load_state(tmp_path)


@pytest.mark.parametrize("pending", [(), ("pr",)])
def test_update_full_settles_the_lanes_its_run_reports(monkeypatch, tmp_path: Path, pending) -> None:
    buf = _capture(monkeypatch, upgrade_flow)
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, capture_output=True, check=True)
    (repo / ".repowise").mkdir()
    save_state(repo, {"run_mode": "standard", "docs_mode": "deterministic",
                      PENDING_DECISION_LANES_KEY: list(LANES)})
    monkeypatch.setattr(upgrade_flow, "resolve_provider", lambda *a, **k: MOCK)
    monkeypatch.setattr("repowise.cli.commands.init_cmd._provider.verify_provider", lambda *a: None)
    monkeypatch.setattr(upgrade_flow, "try_acquire_update_lock", lambda *a, **k: None)
    monkeypatch.setattr(upgrade_flow, "release_update_lock", lambda *a, **k: None)

    async def succeed(*_a, **_k):
        return [SimpleNamespace()] if pending else [], 0, {
            "git_history_coverage": None,
            "file_pages": {"configured_cap": None},
            "search": {"full_text": "available", "semantic": "unavailable", "next_command": None},
            "embedding_error": None,
            "decision_lanes_pending": pending,
            "stub_fallbacks": 1 if pending else 0,
        }

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", succeed)
    upgrade_flow.upgrade_to_full(
        repo, provider_name=None, model=None, reasoning=None, concurrency=1, yes=True
    )
    if pending:
        assert load_state(repo)[PENDING_DECISION_LANES_KEY] == ["pr"]
        assert "Upgrade complete with warnings" in buf.getvalue()
        assert "0 documentation pages written" in buf.getvalue()
        assert "1 page(s) could not be written" in buf.getvalue()
        assert buf.getvalue().count("repowise generate") == 1
        assert "Decision extraction incomplete for PRs." in buf.getvalue()
        assert "repowise generate --unwritten --cascade none --dry-run" in buf.getvalue()
    else:
        assert PENDING_DECISION_LANES_KEY not in load_state(repo)
        assert "Decision extraction incomplete" not in buf.getvalue()


def _status(monkeypatch, tmp_path: Path, state: dict, *args: str):
    from click.testing import CliRunner

    (tmp_path / ".repowise").mkdir(exist_ok=True)
    buf = _capture(monkeypatch, status_cmd)
    monkeypatch.setattr(status_cmd, "load_state", lambda _p: state)
    monkeypatch.setattr(status_cmd, "load_config", lambda _p: {})
    monkeypatch.setattr(status_cmd, "db_configured", lambda: False)
    result = CliRunner().invoke(
        status_cmd.status_command, [str(tmp_path), "--no-workspace", *args]
    )
    assert result.exit_code == 0, result.output
    return buf.getvalue(), result.output


def test_status_names_pending_lanes_and_the_command_that_runs_them(monkeypatch, tmp_path) -> None:
    out, _ = _status(monkeypatch, tmp_path, {PENDING_DECISION_LANES_KEY: list(LANES)})
    assert "PRs, history and comments not read yet (needs a model): repowise generate" in out


def test_status_names_the_fast_to_full_command_for_lanes_on_an_index_only_repo(
    monkeypatch, tmp_path
) -> None:
    # `generate` refuses a repo with no documentation.
    state = {PENDING_DECISION_LANES_KEY: list(LANES), "docs_mode": "none", "run_mode": "fast"}
    out, _ = _status(monkeypatch, tmp_path, state)
    assert "(needs a model): repowise update --full" in out
    assert "repowise generate" not in out


def test_status_is_quiet_once_the_lanes_ran(monkeypatch, tmp_path) -> None:
    out, _ = _status(monkeypatch, tmp_path, {"docs_mode": "llm"})
    assert "not read yet" not in out


def test_status_json_carries_the_pending_lanes(monkeypatch, tmp_path) -> None:
    import json

    _, raw = _status(
        monkeypatch, tmp_path, {PENDING_DECISION_LANES_KEY: ["pr"]}, "--format", "json"
    )
    assert json.loads(raw)["decision_lanes_pending"] == ["pr"]


def test_status_json_names_generate_for_a_repo_built_from_code(monkeypatch, tmp_path) -> None:
    import json

    _, raw = _status(monkeypatch, tmp_path, {"docs_mode": "deterministic"}, "--format", "json")
    payload = json.loads(raw)
    # `upgrade_command` stays the Index only signal; the model step is named per mode.
    assert payload["upgrade_command"] is None
    assert payload["model_command"] == "repowise generate"


def test_the_estimate_with_decisions_adds_their_price_and_calls() -> None:
    from repowise.cli.ui.subscription import model_call_count
    from repowise.core.cost_estimator import PageTypePlan, estimate_cost

    pages = estimate_cost([PageTypePlan("module_page", 3, 0)], "openai", "gpt-5.4-nano")
    plan = DecisionLanePlan(("pr", "inline_marker"), 4)
    both = cli_lanes.add_lane_cost(pages, plan, SimpleNamespace(provider_name="openai", model_name="gpt-5.4-nano"))

    lanes = estimate_cost([plan.cost_plan()], "openai", "gpt-5.4-nano")
    assert both.estimated_cost_usd == pages.estimated_cost_usd + lanes.estimated_cost_usd
    assert both.cost_range.high == pages.cost_range.high + lanes.cost_range.high
    assert model_call_count(both.plans) == 7
    # A decision call is not a page: the page count and its embedding stay.
    assert both.total_pages == 3


async def test_a_lane_run_that_raises_keeps_every_lane_pending(monkeypatch) -> None:
    """Pages written before the lanes keep their state write when the lanes fail."""
    buf = _capture(monkeypatch, cli_lanes)

    async def boom(*_a, **_k):
        raise RuntimeError("store locked")

    monkeypatch.setattr(cli_lanes, "run_decision_lanes", boom)
    plan = DecisionLanePlan(LANES, calls=2)
    outcome = await cli_lanes.run_and_report_lanes(
        None, "repo-1", Path("."), plan, provider=SimpleNamespace(), inputs=None
    )
    assert outcome.still_pending == LANES
    assert "store locked" not in buf.getvalue()
    assert "0 found" not in buf.getvalue()
    assert "Decision extraction failed for PRs, history and comments" in buf.getvalue()


@pytest.mark.parametrize("pending,found", [((), 0), (("pr",), 2), (LANES, 0)])
async def test_report_only_counts_completed_sources(monkeypatch, pending, found):
    buf = _capture(monkeypatch, cli_lanes)

    async def run(*args, **kwargs):
        return DecisionLaneOutcome(found=found, still_pending=pending)

    monkeypatch.setattr(cli_lanes, "run_decision_lanes", run)
    await cli_lanes.run_and_report_lanes(
        None, "repo", Path("."), DecisionLanePlan(LANES, calls=2), provider=MOCK, inputs=None
    )
    text = buf.getvalue()
    if not pending:
        assert "0 found" in text
        assert "failed" not in text
        return
    assert "may be missing" in text
    assert "remain pending" in text
    assert "0 found" not in text
    if pending == ("pr",):
        assert "Decisions from history and comments: 2 found" in text
        assert "failed for PRs." in text


@pytest.mark.parametrize("provider", [None, MOCK], ids=["keyless", "priced"])
def test_a_dry_run_records_the_docs_plan_shown_with_or_without_a_price(
    monkeypatch, tmp_path: Path, provider
) -> None:
    """A keyless plan has no price to wait for, so showing it settles the step too."""
    from repowise.core.setup_state import docs_priced

    _capture(monkeypatch, generate_command, cli_lanes)
    (tmp_path / ".repowise").mkdir()
    gate = generate_command._make_gate(True)
    plans = [PageTypePlan(page_type="module_page", count=3, level=0)]
    assert gate(plans, provider, tmp_path, yes=True, dry_run=True) is False
    assert docs_priced(tmp_path) is True


@pytest.mark.parametrize(
    "error, hint",
    [
        (TimeoutError, "timed out"),
        (PermissionError, "Permission denied"),
        (ConnectionError, "Connection failed"),
    ],
)
async def test_lane_error_discloses_only_safe_category(monkeypatch, error, hint):
    buf = _capture(monkeypatch, cli_lanes)

    async def fail(*args, **kwargs):
        raise error("sensitive exception detail")

    monkeypatch.setattr(cli_lanes, "run_decision_lanes", fail)
    result = await cli_lanes.run_and_report_lanes(
        None, "repo", Path("."), DecisionLanePlan(LANES, calls=2), provider=MOCK, inputs=None
    )
    assert result.still_pending == LANES
    assert hint in buf.getvalue()
    assert "sensitive" not in buf.getvalue()


async def test_real_lane_timeout_reaches_the_cli_without_a_progress_sink(monkeypatch, tmp_path):
    import asyncio

    from repowise.core.analysis.decision_extractor import DecisionExtractor
    from repowise.core.pipeline.phases import analysis

    async def stalled(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(DecisionExtractor, "extract_all", stalled)
    monkeypatch.setattr(analysis, "DECISION_EXTRACTION_TIMEOUT_SECS", 0.01)
    buf = _capture(monkeypatch, cli_lanes)
    inputs = SimpleNamespace(
        graph_builder=SimpleNamespace(graph=lambda: None),
        git_meta_map={},
        parsed_files=[],
        source_map={},
    )
    result = await cli_lanes.run_and_report_lanes(
        None, "repo", tmp_path, DecisionLanePlan(LANES, calls=2), provider=MOCK, inputs=inputs
    )
    assert result.still_pending == LANES
    assert "timed out" in buf.getvalue()
    assert "0 found" not in buf.getvalue()


@pytest.mark.parametrize(
    "error, hint",
    [(PermissionError, "Permission denied"), (ConnectionError, "Connection failed")],
)
async def test_extractor_failure_reaches_lane_reporting(monkeypatch, tmp_path, error, hint):
    from repowise.core.analysis.decision_extractor import DecisionExtractor

    async def fail(*args, **kwargs):
        raise error("sensitive exception detail")

    monkeypatch.setattr(DecisionExtractor, "extract_all", fail)
    buf = _capture(monkeypatch, cli_lanes)
    inputs = SimpleNamespace(
        graph_builder=SimpleNamespace(graph=lambda: None),
        git_meta_map={},
        parsed_files=[],
        source_map={},
    )
    result = await cli_lanes.run_and_report_lanes(
        None, "repo", tmp_path, DecisionLanePlan(LANES, calls=2), provider=MOCK, inputs=inputs
    )
    assert result.still_pending == LANES
    assert hint in buf.getvalue()
    assert "sensitive" not in buf.getvalue()
    assert "0 found" not in buf.getvalue()
