"""Regression tests ensuring `.repowiseIgnore` applies across git, query, health, and fix_history."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.exclusion import build_exclude_spec, is_excluded
from repowise.core.ingestion.git_indexer.indexer import GitIndexer
from repowise.core.persistence.crud.analysis.health.exclude import health_exclude_spec
from repowise.server.mcp_server.tool_change_risk.prior_fixes import _read_prior_fixes


def test_build_exclude_spec_includes_repowise_ignore_and_invalidates(tmp_path: Path) -> None:
    ignore = tmp_path / ".repowiseIgnore"
    ignore.write_text(".pnp.cjs\n", encoding="utf-8")

    spec = build_exclude_spec(tmp_path)
    assert is_excluded(".pnp.cjs", spec) is True
    assert is_excluded("src/app.py", spec) is False

    ignore.write_text(".pnp.cjs\ngenerated/**\n", encoding="utf-8")
    spec2 = build_exclude_spec(tmp_path)
    assert is_excluded("generated/bundle.js", spec2) is True


@pytest.mark.asyncio
async def test_health_exclude_spec_includes_repowise_ignore(tmp_path: Path) -> None:
    (tmp_path / ".repowiseIgnore").write_text(".pnp.cjs\n", encoding="utf-8")

    class _FakeSession:
        async def get(self, _model, _repo_id):
            return SimpleNamespace(local_path=str(tmp_path), settings_json="{}")

    spec = await health_exclude_spec(_FakeSession(), "repo-1", repo_path=tmp_path)
    assert spec is not None
    assert spec.match_file(".pnp.cjs") is True
    assert spec.match_file("src/main.py") is False


def test_git_indexer_excludes_repowise_ignore_paths(tmp_path: Path) -> None:
    (tmp_path / ".repowiseIgnore").write_text(".pnp.cjs\nvendor/\n", encoding="utf-8")
    indexer = GitIndexer(tmp_path)
    assert indexer._exclude.match_file(".pnp.cjs") is True
    assert indexer._exclude.match_file("vendor/lib.py") is True
    assert indexer._exclude.match_file("src/main.py") is False


@pytest.mark.asyncio
async def test_read_prior_fixes_filters_repowise_ignore_paths(tmp_path: Path) -> None:
    (tmp_path / ".repowiseIgnore").write_text(".pnp.cjs\n", encoding="utf-8")
    ctx = SimpleNamespace(path=tmp_path, session_factory=object())
    impact = await _read_prior_fixes(ctx, {".pnp.cjs": {1, 2}})
    assert impact.status == "unsupported"
