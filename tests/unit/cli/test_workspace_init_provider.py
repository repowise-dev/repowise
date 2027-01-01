"""A workspace init reads decisions with its provider, once the repo's price was accepted.

Pull requests, git history and code comments each have a model stage. A run
launched with an explicit ``--provider`` once reported "No LLM provider is
configured" for them, because the workspace path never handed its provider on.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.cli.commands.init_cmd import workspace as ws_mod
from repowise.cli.commands.init_cmd._decisions import DecisionStep
from repowise.cli.commands.init_cmd.workspace import _ingest_and_generate_repo, _WorkspaceCtx
from repowise.core.decision_lanes import IndexDecisions
from repowise.core.ingestion.git_indexer.records import GitHistoryCoverage, GitIndexSummary


def _fake_result() -> SimpleNamespace:
    return SimpleNamespace(
        health_report=SimpleNamespace(),
        file_count=3,
        symbol_count=9,
        generated_pages=[],
        knowledge_graph_result=None,
        repo_name="repo",
        git_summary=SimpleNamespace(
            history_coverage=GitHistoryCoverage(
                eligible_files=3,
                files_with_history=2,
                global_commits=10,
                per_file_limit=10,
            )
        ),
    )


def _fake_repo(path: Path) -> SimpleNamespace:
    return SimpleNamespace(alias="repo", path=path)


def _ctx(repo: Path, *, provider: Any, dry_run: bool = False, run_mode: str = "fast") -> _WorkspaceCtx:
    return _WorkspaceCtx(
        provider=provider,
        ws_config=SimpleNamespace(get_repo=lambda _alias: SimpleNamespace()),
        editor_options=SimpleNamespace(),
        index_only=False,
        dry_run=dry_run,
        force=False,
        follow_renames=False,
        include_submodules=False,
        exclude_patterns=[],
        skip_tests=False,
        skip_infra=False,
        concurrency=1,
        test_run=False,
        yes=True,
        resume=False,
        onboarding=False,
        wiki_style="default",
        language="en",
        resolved_reasoning="auto",
        embedder_name_resolved="mock",
        embedder_was_requested=False,
        resolved_commit_limit=10,
        # Fast mode indexes without generating, which isolates the index phase.
        run_mode=run_mode,
    )


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Run the index phase against a stubbed pipeline, capturing its kwargs."""
    seen: dict[str, Any] = {}

    async def fake_pipeline(*_a: object, **kwargs: object) -> SimpleNamespace:
        seen.update(kwargs)
        result = _fake_result()
        result.decisions_deferred = kwargs["defer_decisions"]
        return result

    async def noop_async(*_a: object, **_k: object) -> None:
        return None

    monkeypatch.setattr("repowise.core.pipeline.run_pipeline", fake_pipeline)
    monkeypatch.setattr(ws_mod, "persist_result", noop_async)
    monkeypatch.setattr(ws_mod, "extract_and_save", noop_async)
    step = DecisionStep(IndexDecisions(None, "input"), already_read=False)
    monkeypatch.setattr(ws_mod, "plan_decision_step", lambda *_a, **_k: step)
    monkeypatch.setattr(ws_mod, "get_head_commit", lambda *_a, **_k: "c0ffee")
    monkeypatch.setattr(
        ws_mod,
        "save_state",
        lambda _path, state, **_k: seen.update(saved_state=state),
    )
    monkeypatch.setattr(ws_mod, "write_editor_project_files", lambda *_a, **_k: [])
    # The files the index run read, which the views need the text of.
    monkeypatch.setattr(ws_mod, "tree_of_result", lambda _result: "held files")
    monkeypatch.setattr(
        ws_mod,
        "refresh_read_snapshots",
        lambda *args: seen.setdefault("snapshots", []).append(args),
    )
    return seen


def _run(tmp_path: Path, ctx_provider: Any, **ctx_kwargs: Any) -> SimpleNamespace:
    repo = _fake_repo(tmp_path / "repo")
    (repo.path / ".repowise").mkdir(parents=True, exist_ok=True)
    _ingest_and_generate_repo(repo, 1, 1, _ctx(repo.path, provider=ctx_provider, **ctx_kwargs))
    return repo


@pytest.fixture
def decision_models(captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The model each decision extraction was given; the pages are written without one."""
    models: list[Any] = []

    async def fake_extract(_result: Any, _path: Path, _step: Any, *, model: Any, **_: Any) -> None:
        models.append(model)

    monkeypatch.setattr(ws_mod, "extract_and_save", fake_extract)
    monkeypatch.setattr(ws_mod, "_run_workspace_generation", lambda **_k: [])
    return models


def test_decisions_are_read_with_the_provider_after_the_pages(
    tmp_path: Path, captured: dict[str, Any], decision_models: list[Any]
) -> None:
    provider = SimpleNamespace(provider_name="omp", model_name="omp/ccs/claude-opus-5")

    _run(tmp_path, provider, run_mode="standard")

    assert captured.get("llm_client") is None
    assert captured["defer_decisions"] is True
    assert decision_models == [provider]
    assert "decision_lanes_pending" not in captured["saved_state"]


def test_a_declined_price_reads_decisions_without_the_provider(
    tmp_path: Path,
    captured: dict[str, Any],
    decision_models: list[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _declined(**_k: Any) -> list[Any]:
        raise ws_mod.CostGateDeclined()

    monkeypatch.setattr(ws_mod, "_run_workspace_generation", _declined)
    monkeypatch.setattr(
        ws_mod, "_run_workspace_deterministic_generation", lambda **_k: ([], "mock")
    )

    _run(tmp_path, SimpleNamespace(provider_name="omp", model_name="omp/m"), run_mode="standard")

    assert decision_models == [None]
    # A later run with a model still knows what it has to read.
    assert "pr" in captured["saved_state"]["decision_lanes_pending"]


def test_a_failed_extraction_is_a_gap_of_its_repo(
    tmp_path: Path, captured: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing(*_a: Any, progress: Any, **_k: Any) -> None:
        progress.on_message("warning", "Decision extraction skipped: boom")

    monkeypatch.setattr(ws_mod, "extract_and_save", failing)
    monkeypatch.setattr(ws_mod, "_run_workspace_generation", lambda **_k: [])
    repo = _fake_repo(tmp_path / "repo")
    (repo.path / ".repowise").mkdir(parents=True)
    provider = SimpleNamespace(provider_name="omp", model_name="omp/m")
    ctx = _ctx(repo.path, provider=provider, run_mode="standard")
    _ingest_and_generate_repo(repo, 1, 1, ctx)

    assert ctx.gaps == ["repo: 1 warning(s) while reading decisions (see above)"]


def test_pages_written_without_reading_decisions_leave_them_pending(tmp_path: Path) -> None:
    """``workspace add`` indexes without a model, then writes the pages with one."""
    index = ws_mod._RepoIndex(
        result=_fake_result(), callback=None, provider=None, indexed_commit="c0ffee"
    )
    provider = SimpleNamespace(provider_name="omp", model_name="omp/m")
    state: dict[str, Any] = {}
    ws_mod._stamp_repo_scope(
        state,
        tmp_path,
        _ctx(tmp_path, provider=provider),
        index,
        ws_mod._RepoDocs(docs_mode="llm"),
    )
    assert "pr" in state["decision_lanes_pending"]


def test_workspace_member_stores_its_read_snapshots(
    tmp_path: Path, captured: dict[str, Any]
) -> None:
    """As single-repo init does: the Fix first write judges every plan and
    finding, so the member's counts are not all "not judged"."""
    repo = _run(tmp_path, SimpleNamespace(provider_name="omp", model_name="omp/default"))

    assert captured["snapshots"] == [(repo.path, "held files")]


def test_workspace_member_persists_the_shared_git_coverage(
    tmp_path: Path, captured: dict[str, Any]
) -> None:
    _run(tmp_path, SimpleNamespace(provider_name="omp", model_name="omp/default"))

    assert captured["saved_state"]["git_history_coverage"] == {
        "eligible_files": 3,
        "files_with_history": 2,
        "unavailable_files": 0,
        "retained_commits": 0,
        "per_file_limit": 10,
        "global_commits": 10,
        "deep_commits": 0,
        "recent_files": 0,
        "deep_files": 0,
        "fallback_files": 0,
        "complete_through_depth": 0,
        "workers": 1,
    }


def test_workspace_member_state_carries_the_fresh_index_stamps(
    tmp_path: Path, captured: dict[str, Any]
) -> None:
    """Unstamped, the first update re-renders and re-scores the repo init just built."""
    from repowise.core.analysis.health import HEALTH_ANALYZER_VERSION
    from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION

    _run(tmp_path, SimpleNamespace(provider_name="omp", model_name="omp/default"))

    state = captured["saved_state"]
    assert state["config_fingerprint"]
    assert state["renderer_fingerprint"]
    assert state["health_analyzer_version"] == HEALTH_ANALYZER_VERSION
    assert state["security_scanner_version"] == SECURITY_SCANNER_VERSION


def test_unavailable_git_history_clears_stale_coverage() -> None:
    from repowise.cli.commands.init_cmd.persistence import (
        apply_git_history_coverage_state,
    )

    state = {"git_history_coverage": {"eligible_files": 99}}
    result = SimpleNamespace(git_summary=GitIndexSummary(0, 0, 0, 0.0))

    apply_git_history_coverage_state(state, result)

    assert "git_history_coverage" not in state


def test_a_repo_path_provider_is_rebound_to_the_repo_being_indexed(
    tmp_path: Path, decision_models: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider that shells out with a working directory has to point at the
    repo under index, not at whichever one resolved it first."""
    rebound = SimpleNamespace(provider_name="codex_cli", model_name="codex_cli/gpt-5.5")
    monkeypatch.setattr(ws_mod, "resolve_provider", lambda *_a, **_k: rebound)

    _run(tmp_path, SimpleNamespace(provider_name="codex_cli", model_name="codex_cli/gpt-5.5"), run_mode="standard")

    assert decision_models == [rebound]


def test_a_dry_run_keeps_the_index_phase_modelless(
    tmp_path: Path, captured: dict[str, Any]
) -> None:
    _run(tmp_path, SimpleNamespace(provider_name="omp", model_name="omp/default"), dry_run=True)

    assert captured.get("llm_client") is None
    assert captured["defer_decisions"] is False
