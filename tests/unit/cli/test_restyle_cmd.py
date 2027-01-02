"""Tests for `repowise restyle` and `repowise wiki-styles` (CLI surface).

These cover the validation/guard rails that run *before* any generation — the
expensive regeneration path itself is exercised by the generation suite. The key
guarantees: unknown styles are rejected, restyle refuses repos with no pages, and
the listing surfaces the built-in catalogue + current style.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands import restyle_cmd
from repowise.cli.main import cli


def _write_state(repo: Path, state: dict) -> None:
    d = repo / ".repowise"
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(state), encoding="utf-8")


def _write_config(repo: Path, cfg: dict) -> None:
    import yaml

    d = repo / ".repowise"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.yaml").write_text(yaml.dump(cfg), encoding="utf-8")


def test_wiki_styles_lists_builtins(tmp_path):
    result = CliRunner().invoke(cli, ["wiki-styles", str(tmp_path)])
    assert result.exit_code == 0
    for name in ("comprehensive", "caveman", "reference", "tutorial"):
        assert name in result.output


def test_wiki_styles_marks_current(tmp_path):
    _write_config(tmp_path, {"wiki_style": "caveman"})
    result = CliRunner().invoke(cli, ["wiki-styles", str(tmp_path)])
    assert result.exit_code == 0
    # caveman line should be flagged current
    caveman_line = next(line for line in result.output.splitlines() if "caveman" in line)
    assert "current" in caveman_line


def test_restyle_no_style_shows_current_and_options():
    """With no STYLE arg, restyle prints the current style + catalogue (no regen)."""
    runner = CliRunner()
    with runner.isolated_filesystem() as fs:
        _write_config(Path(fs), {"wiki_style": "reference"})
        result = runner.invoke(cli, ["restyle"])
    assert result.exit_code == 0
    assert "Current wiki style" in result.output
    assert "reference" in result.output
    assert "caveman" in result.output  # catalogue shown


def test_restyle_verbose_configures_cli_logging(monkeypatch, tmp_path):
    calls: list[bool] = []
    monkeypatch.setattr(
        restyle_cmd,
        "configure_cli_logging",
        lambda *, verbose=False: calls.append(verbose),
    )

    result = CliRunner().invoke(
        cli,
        ["restyle", "caveman", str(tmp_path), "--yes", "--verbose"],
    )

    assert result.exit_code == 1
    assert "No index found" in result.output
    assert calls == [True]


def test_restyle_unknown_style_errors(tmp_path):
    result = CliRunner().invoke(cli, ["restyle", "bogus", str(tmp_path)])
    # A mistyped STYLE is a usage error (Click convention: exit code 2), not a
    # generic failure — see the telemetry usage_error classification.
    assert result.exit_code == 2
    assert "Unknown style" in result.output
    assert "comprehensive" in result.output  # lists valid choices


def test_restyle_requires_index(tmp_path):
    result = CliRunner().invoke(cli, ["restyle", "caveman", str(tmp_path), "--yes"])
    assert result.exit_code == 1
    assert "No index found" in result.output


def test_restyle_refuses_repo_with_no_pages(tmp_path):
    _write_state(tmp_path, {"docs_enabled": False, "last_sync_commit": "abc"})
    result = CliRunner().invoke(cli, ["restyle", "caveman", str(tmp_path), "--yes"])
    assert result.exit_code == 1
    assert "no wiki pages to restyle" in result.output


def test_restyle_warns_but_does_not_refuse_on_stub_wiki(tmp_path):
    # Restyling a wiki with no written prose writes the subsystem pages in the
    # chosen style, so the guard must let it through after saying what it costs.
    _write_state(tmp_path, {"docs_mode": "deterministic", "last_sync_commit": "abc"})
    result = CliRunner().invoke(cli, ["restyle", "caveman", str(tmp_path), "--yes"])
    assert "no written prose yet" in result.output
    assert "no wiki pages to restyle" not in result.output


def test_restyle_known_styles_accepted_past_validation(tmp_path):
    """All four built-ins clear name validation (they fail later on no-index)."""
    for style in ("comprehensive", "caveman", "reference", "tutorial"):
        result = CliRunner().invoke(cli, ["restyle", style, str(tmp_path), "--yes"])
        # Past the unknown-style guard → fails on the missing index instead.
        assert "Unknown style" not in result.output
        assert "No index found" in result.output


@pytest.mark.parametrize(
    "edited",
    [{}, {"embedder": "openai", "embedding_model": "text-embedding-3-large"}],
    ids=["nothing-pending", "embedding-model-edited"],
)
def test_a_restyle_settles_its_style_and_no_edit_made_before_it(tmp_path, monkeypatch, edited):
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd.config_changes import classify_config_changes
    from repowise.cli.helpers import config_fingerprint, load_config, load_state, save_state
    from repowise.core.repo_config import config_dependency_fingerprints

    _write_config(tmp_path, {"embedder": "openai"})
    save_state(
        tmp_path,
        {
            "docs_mode": "llm",
            "config_fingerprint": config_fingerprint(tmp_path),
            "config_dependency_fingerprints": config_dependency_fingerprints(tmp_path),
        },
    )

    _write_config(tmp_path, {"embedder": "openai", **edited})

    async def rewrite(*_args, **_kwargs):
        return [object()]

    provider = SimpleNamespace(provider_name="mock", model_name="mock")
    monkeypatch.setattr(restyle_cmd, "resolve_provider", lambda *_a, **_k: provider)
    monkeypatch.setattr(restyle_cmd, "_run_restyle", rewrite)

    result = CliRunner().invoke(cli, ["restyle", "caveman", str(tmp_path), "--yes"])

    assert result.exit_code == 0, result.output
    config = load_config(tmp_path)
    assert config["wiki_style"] == "caveman"
    changes = classify_config_changes(tmp_path, load_state(tmp_path), config)
    assert changes.generation_changed is bool(edited)


def test_a_restyle_ranks_symbols_by_their_stored_complexity(tmp_path, monkeypatch):
    """Restyle parses again, and a parse alone leaves every symbol at complexity 1."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import repowise.cli.commands.upgrade_flow as upgrade_flow
    import repowise.core.pipeline as pipeline
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.models import WikiSymbol
    from repowise.core.pipeline.resume import rehydrate

    url = f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}"
    monkeypatch.setenv("REPOWISE_DB_URL", url)

    async def _store() -> None:
        engine = create_engine(url)
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name=tmp_path.name, local_path=str(tmp_path))
            session.add(
                WikiSymbol(
                    repository_id=repo.id,
                    file_path="a.py",
                    symbol_id="a.py::f",
                    name="f",
                    qualified_name="a.f",
                    kind="function",
                    complexity_estimate=7,
                )
            )
        await engine.dispose()

    asyncio.run(_store())
    symbol = SimpleNamespace(id="a.py::f", name="f", complexity_estimate=1)
    parsed = SimpleNamespace(file_info=SimpleNamespace(path="a.py"), symbols=[symbol])
    ranked_by: list[int] = []

    async def generate(**kwargs):
        ranked_by.append(kwargs["parsed_files"][0].symbols[0].complexity_estimate)
        return []

    monkeypatch.setattr(upgrade_flow, "_reparse", lambda *_a: ([parsed], {}, None))
    monkeypatch.setattr(pipeline, "rehydrate_graph_builder", AsyncMock())
    monkeypatch.setattr(pipeline, "run_generation", generate)
    monkeypatch.setattr(rehydrate, "rehydrate_git_meta_map", AsyncMock(return_value={}))
    provider, config = SimpleNamespace(), SimpleNamespace(max_concurrency=1)
    asyncio.run(restyle_cmd._run_restyle(tmp_path, provider, config, exclude_patterns=[]))
    assert ranked_by == [7]
