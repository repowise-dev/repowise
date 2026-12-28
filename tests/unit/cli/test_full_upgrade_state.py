from __future__ import annotations

import contextlib
import io
import subprocess
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from rich.console import Console

from repowise.cli.commands import upgrade_flow
from repowise.cli.helpers import load_state, save_state
from repowise.core.index_scope import resolve_index_scope


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, capture_output=True, check=True)
    (repo / ".repowise").mkdir()
    save_state(
        repo,
        {
            "last_sync_commit": "old",
            "run_mode": "fast",
            "git_tier": "essential",
            "docs_mode": "none",
        },
    )
    return repo


def _provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        upgrade_flow,
        "resolve_provider",
        lambda *a, **k: SimpleNamespace(provider_name="mock", model_name="mock-model"),
    )
    monkeypatch.setattr("repowise.cli.commands.init_cmd._provider.verify_provider", lambda *a: None)
    monkeypatch.setattr(upgrade_flow, "try_acquire_update_lock", lambda *a, **k: None)
    monkeypatch.setattr(upgrade_flow, "release_update_lock", lambda *a, **k: None)


def test_upgrade_failure_keeps_prior_scope_and_is_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    prior = load_state(repo)
    prior.update(
        config_fingerprint="prior-config",
        config_dependency_fingerprints={"generation": "prior-generation"},
        renderer_fingerprint="prior-renderer",
        last_docs_commit="prior-docs",
    )
    save_state(repo, prior)
    _provider(monkeypatch)

    async def fail(*args, **kwargs):
        kwargs["checkpoint"]("generation")
        raise RuntimeError("health broke")

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", fail)
    with pytest.raises(RuntimeError, match="health broke"):
        upgrade_flow.upgrade_to_full(
            repo,
            provider_name=None,
            model=None,
            reasoning=None,
            concurrency=1,
            yes=True,
        )

    state = load_state(repo)
    assert state["run_mode"] == "fast"
    assert state["git_tier"] == "essential"
    assert state["docs_mode"] == "none"
    assert state["full_upgrade"]["status"] == "failed"
    assert state["full_upgrade"]["retryable"] is True
    assert "generation" in state["full_upgrade"]["completed_stages"]
    for key in (
        "config_fingerprint",
        "config_dependency_fingerprints",
        "renderer_fingerprint",
        "last_docs_commit",
    ):
        assert state[key] == prior[key]


@pytest.mark.parametrize("one_was_written", [False, True])
def test_an_upgrade_whose_pages_all_failed_claims_no_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, one_was_written: bool
) -> None:
    import asyncio

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import upsert_page

    repo = _repo(tmp_path)
    _provider(monkeypatch)
    out = io.StringIO()
    monkeypatch.setattr(upgrade_flow, "console", Console(file=out, width=200))

    async def store() -> None:
        engine = create_engine(get_db_url_for_repo(repo))
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            row = await upsert_repository(session, name="r", local_path=str(repo))
            for name, provider in (("a", "template"), ("b", "mock" if one_was_written else "template")):
                await upsert_page(
                    session,
                    page_id=f"module_page:{name}",
                    repository_id=row.id,
                    page_type="module_page",
                    title=name,
                    content="# Page",
                    summary="Page",
                    target_path=name,
                    source_hash="h",
                    model_name="m",
                    provider_name=provider,
                )
        await engine.dispose()

    asyncio.run(store())
    failed = 1 if one_was_written else 2

    async def run_upgrade(*args, **kwargs):
        outcome = {
            "git_history_coverage": None,
            "file_pages": {"configured_cap": None},
            "search": {"full_text": "available", "semantic": "available", "next_command": None},
            "embedding_error": None,
            "stub_fallbacks": failed,
            "stub_reasons": ["401"],
        }
        return ["page a", "page b"], 2, outcome

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", run_upgrade)
    expected = contextlib.nullcontext() if one_was_written else pytest.raises(click.ClickException)
    with expected as error:
        upgrade_flow.upgrade_to_full(
            repo, provider_name=None, model=None, reasoning=None, concurrency=1, yes=True
        )

    scope = resolve_index_scope(load_state(repo))
    assert f"{2 - failed} documentation pages written" in out.getvalue()
    if one_was_written:
        assert load_state(repo)["docs_mode"] == "llm"
        assert scope["provider"]["name"] == "mock"
    else:
        assert error.value.reason == "all_pages_failed"
        assert load_state(repo)["docs_mode"] == "deterministic"
        assert scope["content_provenance"] == "template"
        assert scope["upgrade"]["status"] == "pending"
        assert scope["provider"]["name"] is None


def test_upgrade_stamps_full_only_after_all_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    prior = load_state(repo)
    prior.update(provider="mock", model="mock-model")
    save_state(repo, prior)
    _provider(monkeypatch)

    async def succeed(*args, **kwargs):
        for stage in ("git_backfill", "generation", "search", "health"):
            kwargs["checkpoint"](stage)
        return (
            [],
            0,
            {
                "git_history_coverage": {"files_eligible": 2, "files_measured": 2},
                "file_pages": {
                    "configured_cap": 1,
                    "effective_cap": 1,
                    "eligible": 2,
                    "generated": 1,
                    "omitted": 1,
                },
                "search": {
                    "full_text": "available",
                    "semantic": "unavailable",
                    "next_command": "repowise reindex",
                },
                "embedding_error": "no embedder",
            },
        )

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", succeed)
    upgrade_flow.upgrade_to_full(
        repo,
        provider_name=None,
        model=None,
        reasoning=None,
        concurrency=1,
        yes=True,
    )
    scope = load_state(repo)["index_scope"]
    assert scope["run_mode"] == "standard"
    assert scope["content_provenance"] == "model"
    assert scope["git_tier"] == "full"
    assert scope["file_pages"]["omitted"] == 1
    assert scope["search"]["semantic"] == "unavailable"
    assert scope["upgrade"]["status"] == "complete"
    assert scope["provider"]["reused"] is True


def test_upgrade_cancellation_keeps_retryable_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    _provider(monkeypatch)

    async def cancel(*args, **kwargs):
        kwargs["checkpoint"]("git_backfill")
        kwargs["checkpoint"]("generation")
        raise SystemExit(130)

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", cancel)
    with pytest.raises(SystemExit):
        upgrade_flow.upgrade_to_full(
            repo,
            provider_name=None,
            model=None,
            reasoning=None,
            concurrency=1,
            yes=True,
        )

    state = load_state(repo)
    assert state["docs_mode"] == "none"
    assert state["full_upgrade"]["status"] == "resumable"
    assert state["full_upgrade"]["retryable"] is True
    assert state["full_upgrade"]["next_stage"] == "search"


def test_upgrade_with_placeholder_pages_completes_and_names_the_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    _provider(monkeypatch)
    out = io.StringIO()
    monkeypatch.setattr(upgrade_flow, "console", Console(file=out, width=200))

    async def with_placeholders(*args, **kwargs):
        for stage in ("git_backfill", "generation", "search", "health"):
            kwargs["checkpoint"](stage)
        return (
            [],
            10,
            {
                "git_history_coverage": None,
                "file_pages": {"configured_cap": None},
                "search": {"full_text": "available", "semantic": "available", "next_command": None},
                "embedding_error": None,
                "stub_fallbacks": 2,
                "stub_reasons": ["ollama: model runner has unexpectedly stopped"],
            },
        )

    monkeypatch.setattr(upgrade_flow, "_run_upgrade", with_placeholders)
    upgrade_flow.upgrade_to_full(
        repo, provider_name=None, model=None, reasoning=None, concurrency=1, yes=True
    )

    state = load_state(repo)
    assert state["full_upgrade"]["status"] == "complete"
    assert state["git_tier"] == "full"
    printed = out.getvalue()
    assert "2 page(s) could not be written" in printed
    assert "model runner has unexpectedly stopped" in printed
    assert "repowise generate" in printed


def test_an_update_that_finishes_before_the_lock_keeps_its_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)

    def update_then_lock(path: Path, _head: str | None) -> None:
        save_state(path, {**load_state(path), "last_sync_commit": "newer"})

    async def decline(*_args, **_kwargs):
        raise click.Abort

    monkeypatch.setattr(upgrade_flow, "resolve_provider", lambda *_a, **_k: SimpleNamespace(
        provider_name="mock", model_name="mock"
    ))
    monkeypatch.setattr("repowise.cli.commands.init_cmd._provider.verify_provider", lambda *_a: None)
    monkeypatch.setattr(upgrade_flow, "try_acquire_update_lock", update_then_lock)
    monkeypatch.setattr(upgrade_flow, "_run_upgrade", decline)
    upgrade_flow.upgrade_to_full(
        repo, provider_name="mock", model=None, reasoning=None, concurrency=1, yes=True
    )
    assert load_state(repo)["last_sync_commit"] == "newer"


@pytest.mark.parametrize("pinned_embedder", [None, "ollama"])
@pytest.mark.parametrize("traversal_changed", [False, True])
def test_upgrade_completion_records_consumed_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pinned_embedder: str | None,
    traversal_changed: bool,
) -> None:
    from repowise.cli.commands.update_cmd.command import _current_renderer_fingerprint
    from repowise.cli.commands.update_cmd.config_changes import classify_config_changes
    from repowise.cli.errors import reasoned_error
    from repowise.cli.helpers import config_fingerprint, load_config, save_config_partial
    from repowise.core.repo_config import config_dependency_fingerprints

    repo = _repo(tmp_path)
    prior = load_state(repo)
    prior.update(
        config_fingerprint=config_fingerprint(repo),
        config_dependency_fingerprints=config_dependency_fingerprints(repo),
        renderer_fingerprint=_current_renderer_fingerprint(repo),
        last_docs_commit="older",
    )
    save_state(repo, prior)
    save_config_partial(repo, language="zh", embedder=pinned_embedder)
    if traversal_changed:
        save_config_partial(repo, exclude_patterns=["ignored.py"])
    before_config = (repo / ".repowise" / "config.yaml").read_bytes()
    assert classify_config_changes(repo, prior, load_config(repo)).generation_changed

    def no_provider(*_args, **_kwargs):
        raise reasoned_error("No provider configured.", reason="no_provider_configured")

    async def succeed(*_args, **kwargs):
        for stage in ("git_backfill", "generation", "search", "health"):
            kwargs["checkpoint"](stage)
        return (
            [],
            0,
            {
                "git_history_coverage": None,
                "file_pages": {"configured_cap": None},
                "search": {"full_text": "available", "semantic": "available", "next_command": None},
                "embedding_error": None,
            },
        )

    monkeypatch.setattr(upgrade_flow, "resolve_provider", no_provider)
    monkeypatch.setattr(upgrade_flow, "_run_upgrade", succeed)
    monkeypatch.setattr(upgrade_flow, "get_head_commit", lambda _repo: "current-head")
    monkeypatch.setenv("REPOWISE_EMBEDDER", pinned_embedder or "mock")
    upgrade_flow.upgrade_to_full(
        repo, provider_name=None, model=None, reasoning=None, concurrency=1, yes=True
    )

    state = load_state(repo)
    changes = classify_config_changes(repo, state, load_config(repo))
    assert changes.changed is traversal_changed
    assert changes.traversal_changed is traversal_changed
    assert changes.rebuild_required is traversal_changed
    if traversal_changed:
        assert state["config_fingerprint"] == prior["config_fingerprint"]
        assert state["config_dependency_fingerprints"] == prior["config_dependency_fingerprints"]
    else:
        assert not changes.generation_changed
    # The pages were written over the graph indexed at "old", wherever HEAD is now.
    assert state["last_sync_commit"] == state["last_docs_commit"] == "old"
    assert state["renderer_fingerprint"] == _current_renderer_fingerprint(repo)
    assert state["full_upgrade"]["status"] == "complete"
    if pinned_embedder:
        assert (repo / ".repowise" / "config.yaml").read_bytes() == before_config


def test_full_upgrade_matches_standard_init_blame_and_coupling(tmp_path: Path) -> None:
    """Issue #5217: fast init followed by update --full yields function blame and hidden coupling."""
    import asyncio
    import json

    from click.testing import CliRunner
    from sqlalchemy import select

    from repowise.cli.main import cli
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.database import resolve_db_url
    from repowise.core.persistence.models import GitFunctionBlame, GitMetadata, HealthFinding

    def _build_history(repo_dir: Path) -> Path:
        repo_dir.mkdir(parents=True)
        subprocess.run(["git", "init"], cwd=str(repo_dir), capture_output=True, check=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=str(repo_dir), check=True)
        subprocess.run(["git", "config", "user.name", "T"], cwd=str(repo_dir), check=True)
        for i in range(6):
            if i == 0:
                (repo_dir / "c.py").write_text("def func_c(z):\n    return z\n")
            (repo_dir / "a.py").write_text(f"def func_a(x):\n    return x + {i}\n")
            (repo_dir / "b.py").write_text(f"def func_b(y):\n    return y * {i}\n")
            subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
            subprocess.run(["git", "commit", "-m", f"commit {i}"], cwd=str(repo_dir), check=True)
        return repo_dir

    async def _query_blame_and_coupling(
        repo_dir: Path,
    ) -> tuple[list[tuple], int, dict[str, tuple]]:
        engine = create_engine(resolve_db_url(repo_dir))
        try:
            sf = create_session_factory(engine)
            async with get_session(sf) as session:
                blame = [
                    (b.symbol_id, b.mod_count)
                    for b in await session.scalars(
                        select(GitFunctionBlame).order_by(GitFunctionBlame.symbol_id)
                    )
                ]
                findings = (
                    await session.scalars(
                        select(HealthFinding).where(
                            HealthFinding.biomarker_type == "hidden_coupling"
                        )
                    )
                ).all()
                git_rows = (await session.scalars(select(GitMetadata))).all()
                files = {
                    r.file_path: (
                        r.churn_percentile,
                        [
                            (p["file_path"], p["structural"])
                            for p in json.loads(r.co_change_partners_json or "[]")
                        ],
                    )
                    for r in git_rows
                }
                return blame, len(findings), files
        finally:
            await engine.dispose()

    runner = CliRunner()
    fast_repo = _build_history(tmp_path / "fast_repo")
    init_res = runner.invoke(cli, ["init", "-y", "--mode", "fast", str(fast_repo)])
    assert init_res.exit_code == 0, init_res.output

    blame_before, hc_before, _ = asyncio.run(_query_blame_and_coupling(fast_repo))
    assert blame_before == []
    assert hc_before == 0

    up_res = runner.invoke(cli, ["update", "--full", "-y", str(fast_repo)])
    assert up_res.exit_code == 0, up_res.output

    blame_after, hc_after, files_after = asyncio.run(_query_blame_and_coupling(fast_repo))

    std_repo = _build_history(tmp_path / "std_repo")
    std_res = runner.invoke(
        cli, ["init", "-y", "--mode", "standard", "--index-only", str(std_repo)]
    )
    assert std_res.exit_code == 0, std_res.output

    blame_std, hc_std, files_std = asyncio.run(_query_blame_and_coupling(std_repo))

    assert blame_after
    assert hc_after > 0
    assert blame_after == blame_std
    assert hc_after == hc_std
    assert files_after["a.py"] == (files_std["a.py"][0], [("b.py", "unexplained")])
    assert files_after["a.py"][0] > 0.0
    assert files_after == files_std
