"""Init calls no model before its price is accepted, and bills the decisions it then reads.

The spend of decision extraction has to reach ``llm_costs`` and the init "Cost"
line as the pages' does (issue #5155).
"""

from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from repowise.core.analysis.decisions.records import DecisionExtractionReport
from repowise.core.providers.llm.base import GeneratedResponse, record_generation_cost


class _Provider:
    """Records its spend on whatever tracker the run attached, as real providers do."""

    provider_name = "anthropic"
    model_name = "claude-sonnet-4-6"

    def __init__(self) -> None:
        self._cost_tracker = None

    async def generate(self, *_args: Any, **_kwargs: Any) -> GeneratedResponse:
        response = GeneratedResponse(content="{}", input_tokens=1000, output_tokens=500)
        await record_generation_cost(self._cost_tracker, model=self.model_name, result=response)
        return response


def _seen_pipeline(seen: dict[str, Any]) -> Any:
    """A pipeline that records what it was given and leaves the decisions to init."""

    async def _pipeline(repo_path: Any, *, defer_decisions: bool = False, **kwargs: Any) -> Any:
        seen.update(kwargs, defer_decisions=defer_decisions)
        return SimpleNamespace(
            repo_name=Path(repo_path).name,
            file_count=1,
            symbol_count=1,
            decisions_deferred=defer_decisions,
            decisions_read=None,
            index_persisted_incrementally=False,
            graph_builder=None,
            git_meta_map={},
            parsed_files=[],
            source_map={},
        )

    return _pipeline


async def _extraction(_repo_path: Any, *, llm_client: Any, **_: Any) -> Any:
    """One labelled decision call when there is a model."""
    from repowise.core.analysis.decisions.extractor import DecisionExtractor

    if llm_client is not None:
        labelled = DecisionExtractor._cost_operation(
            SimpleNamespace(_provider=llm_client), "decision_extraction"
        )
        with labelled:
            await llm_client.generate("system", "user")
    return DecisionExtractionReport(total_found=0, decisions=[], by_source={})


def _run(repo: Path, **overrides: Any) -> Any:
    from repowise.cli.commands.init_cmd._options import InitOptions, InitRun

    fields: dict[str, Any] = {name: None for name in InitOptions.__dataclass_fields__}
    fields.update(
        exclude=(),
        coverage_report=(),
        run_mode="standard",
        concurrency=1,
        onboarding=True,
        editor_setup=False,
        save_key=True,
        yes=True,
        index_only=False,
        follow_renames=False,
        skip_tests=False,
        skip_infra=False,
        dry_run=False,
        resume=False,
        force=False,
        no_cost_tracking=False,
    )
    fields.update(overrides)
    run = InitRun(opts=InitOptions(**fields), repo_path=repo, start=0.0, is_interactive=False)
    run.provider = _Provider()
    return run


def _cost_rows(repo: Path) -> list[tuple[str, int]]:
    db = repo / ".repowise" / "wiki.db"
    if not db.exists():
        return []
    with sqlite3.connect(db) as conn:
        return conn.execute(
            "select operation, count(*) from llm_costs group by operation"
        ).fetchall()


def _index(monkeypatch, run: Any) -> dict[str, Any]:
    import repowise.core.pipeline as pipeline
    from repowise.cli.commands.init_cmd._ingest import index_repository
    from repowise.core.pipeline import orchestrator

    seen: dict[str, Any] = {}
    monkeypatch.delenv("REPOWISE_NO_COST_TRACKING", raising=False)
    monkeypatch.setattr(pipeline, "run_pipeline", _seen_pipeline(seen))
    monkeypatch.setattr(orchestrator, "_run_decision_extraction", _extraction)
    (run.repo_path / ".repowise").mkdir(parents=True, exist_ok=True)
    index_repository(run)
    return seen


def _step(*, already_read: bool = False) -> Any:
    from repowise.cli.commands.init_cmd._decisions import DecisionStep
    from repowise.core.decision_lanes import IndexDecisions

    return DecisionStep(IndexDecisions(None, "input"), already_read)


def _extract(run: Any, *, accepted: bool, already_read: bool = False) -> None:
    """What follows the cost question: generation attaches the tracker, then decisions run."""
    from repowise.cli.commands.init_cmd._decisions import extract_decisions

    run.decision_step = _step(already_read=already_read)
    run.provider._cost_tracker = run.cost_tracker
    run.spend_accepted = accepted
    extract_decisions(run)


def test_indexing_calls_no_model_before_the_price(tmp_path, monkeypatch):
    seen = _index(monkeypatch, _run(tmp_path))

    assert seen.get("llm_client") is None
    assert seen["defer_decisions"] is True
    assert _cost_rows(tmp_path) == []


def test_accepted_decisions_are_billed(tmp_path, monkeypatch):
    run = _run(tmp_path)
    _index(monkeypatch, run)
    _extract(run, accepted=True)

    assert _cost_rows(tmp_path) == [("decision_extraction", 1)]
    assert run.result.llm_cost_usd == run.cost_tracker.session_cost > 0
    assert run.decisions_read == "input"


def test_a_declined_price_reads_decisions_without_the_model(tmp_path, monkeypatch):
    run = _run(tmp_path)
    _index(monkeypatch, run)
    _extract(run, accepted=False)

    assert run.result.decision_report is not None
    assert run.cost_tracker.session_cost == 0
    assert run.decisions_read is None


def test_a_failed_extraction_is_a_gap_and_is_tried_again(tmp_path, monkeypatch):
    from repowise.core.pipeline import orchestrator

    async def _failing(_repo_path: Any, *, progress: Any, **_: Any) -> None:
        progress.on_message("warning", "Decision extraction skipped: boom")

    run = _run(tmp_path)
    _index(monkeypatch, run)
    monkeypatch.setattr(orchestrator, "_run_decision_extraction", _failing)
    _extract(run, accepted=True)

    assert run.gaps == ["1 warning(s) while reading decisions (see above)"]
    assert run.decisions_read is None


def test_one_failed_call_is_a_gap_and_is_tried_again(tmp_path, monkeypatch):
    from repowise.core.pipeline import orchestrator

    async def _partial(*_a: Any, **_k: Any) -> Any:
        return DecisionExtractionReport(
            total_found=0, decisions=[], by_source={}, failed_calls={"inline_marker": 1}
        )

    run = _run(tmp_path)
    _index(monkeypatch, run)
    monkeypatch.setattr(orchestrator, "_run_decision_extraction", _partial)
    _extract(run, accepted=True)

    assert run.gaps == ["1 warning(s) while reading decisions (see above)"]
    assert run.decisions_read is None


def test_decisions_a_model_already_read_are_not_extracted_again(tmp_path, monkeypatch):
    run = _run(tmp_path)
    _index(monkeypatch, run)
    _extract(run, accepted=True, already_read=True)

    assert _cost_rows(tmp_path) == []


def test_no_cost_tracking_keeps_decision_spend_in_memory(tmp_path, monkeypatch):
    run = _run(tmp_path, no_cost_tracking=True)
    _index(monkeypatch, run)
    _extract(run, accepted=True)

    assert _cost_rows(tmp_path) == []
    # Still counted, so the run can report it; only the ledger is skipped.
    assert run.cost_tracker.session_cost > 0


def test_a_run_that_calls_no_model_builds_no_tracker(tmp_path, monkeypatch):
    run = _run(tmp_path, index_only=True)
    seen = _index(monkeypatch, run)

    assert run.cost_tracker is None
    assert seen["defer_decisions"] is False


def test_a_dry_run_does_not_check_the_provider(tmp_path, monkeypatch):
    from repowise.cli.commands.init_cmd import _provider

    called: list[Any] = []
    monkeypatch.setattr(_provider, "verify_provider", lambda *a: called.append(a))
    monkeypatch.setattr(_provider, "_resolve_or_fall_back", lambda run: None)
    monkeypatch.setattr(_provider, "_print_provider_summary", lambda run: None)
    _provider.resolve_docs_provider(_run(tmp_path, dry_run=True, embedder_name="mock"))
    assert called == []
    _provider.resolve_docs_provider(_run(tmp_path, embedder_name="mock"))
    assert len(called) == 1


def test_generation_bills_the_same_tracker_so_the_cost_line_totals_both(tmp_path, monkeypatch):
    from repowise.cli.commands.init_cmd import generation
    from repowise.core.generation.cost_tracker import CostTracker

    def _no_second_tracker(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("generation must reuse the run's tracker")

    monkeypatch.setattr(generation.console, "print", lambda *a, **k: None)
    monkeypatch.setattr(generation, "run_async", lambda coro: coro.close() or [])
    monkeypatch.setattr(generation, "_enrich_knowledge_graph", lambda **kw: None)
    monkeypatch.setattr(generation, "build_cost_tracker", _no_second_tracker)

    tracker = CostTracker()
    provider = _Provider()
    asyncio.run(tracker.record("claude-sonnet-4-6", 1000, 500, "decision_extraction"))
    mined = tracker.session_cost
    result = SimpleNamespace(
        repo_name="repo",
        parsed_files=[],
        source_map={},
        graph_builder=MagicMock(),
        repo_structure=MagicMock(),
        git_meta_map={},
        vector_store=object(),
    )
    generation.run_repo_generation(
        repo_path=tmp_path,
        result=result,
        provider=provider,
        gen_config=SimpleNamespace(max_concurrency=1, deterministic=False),
        concurrency=1,
        embedder_name_resolved="mock",
        resume=False,
        verbose=False,
        cost_tracker=tracker,
    )

    assert provider._cost_tracker is tracker
    assert result.llm_cost_usd == mined > 0


def test_workspace_init_bills_each_repos_decisions_after_its_price(tmp_path, monkeypatch):
    import repowise.core.pipeline as pipeline
    from repowise.cli.commands.init_cmd import workspace
    from repowise.core.pipeline import orchestrator

    seen: dict[str, Any] = {}
    monkeypatch.delenv("REPOWISE_NO_COST_TRACKING", raising=False)
    monkeypatch.setattr(pipeline, "run_pipeline", _seen_pipeline(seen))
    monkeypatch.setattr(orchestrator, "_run_decision_extraction", _extraction)
    (tmp_path / ".repowise").mkdir()
    ctx = SimpleNamespace(
        force=False,
        resolved_commit_limit=0,
        follow_renames=False,
        exclude_patterns=[],
        include_submodules=False,
        run_mode="standard",
        index_only=False,
        dry_run=False,
    )
    repo = SimpleNamespace(path=tmp_path, alias="r")
    monkeypatch.setattr(workspace, "plan_decision_step", lambda *_a, **_k: _step())
    index = workspace._index_repo(repo, ctx, _Provider())
    assert seen.get("llm_client") is None
    assert _cost_rows(tmp_path) == []

    index.provider._cost_tracker = index.cost_tracker
    declined = workspace._RepoDocs(docs_mode="deterministic")
    workspace._extract_repo_decisions(repo, ctx, index, declined)
    assert _cost_rows(tmp_path) == []

    workspace._extract_repo_decisions(repo, ctx, index, workspace._RepoDocs(docs_mode="llm"))
    assert _cost_rows(tmp_path) == [("decision_extraction", 1)]
