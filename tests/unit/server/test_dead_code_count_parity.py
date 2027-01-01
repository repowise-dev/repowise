"""The overview, repo stats, dashboard and graph read the Dead code page's count (#6798).

Each repo is seeded with open findings in production code, in a docs example
and in a test file, plus an acknowledged one in production code and one stored
below the default list's floor. Every reader counts only the open production
findings on that list, as the Dead code page does.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from repowise.core.code_origin import path_origin
from repowise.core.persistence.crud.analysis.dead_code import (
    production_counts_by_repo,
    shown_production_findings,
)
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import DeadCodeFinding
from repowise.server.services.node_signals import collect_node_signals
from repowise.server.services.overview_payload import stat_strip
from tests.unit.server.conftest import create_test_repo

_FINDINGS = (
    # (kind, path, status, confidence)
    ("unused_export", "src/api.py", "open", 0.9),
    ("unused_export", "docs/examples/demo.py", "open", 0.9),
    ("unused_export", "tests/test_api.py", "open", 0.9),
    ("unused_export", "src/legacy.py", "acknowledged", 0.9),
    ("unused_export", "src/maybe.py", "open", 0.4),
    ("unreachable_file", "src/orphan.py", "open", 0.9),
    ("unreachable_file", "docs/examples/old.py", "open", 0.9),
    ("unreachable_file", "src/loaded_by_name.py", "open", 0.4),
)


def test_seeded_paths_have_the_origins_the_tests_assume() -> None:
    assert path_origin("src/api.py") == "production"
    assert path_origin("docs/examples/demo.py") != "production"
    assert path_origin("tests/test_api.py") != "production"


async def _seed(session_factory, repo_id: str) -> None:
    async with get_session(session_factory) as session:
        for kind, path, status, confidence in _FINDINGS:
            session.add(
                DeadCodeFinding(
                    repository_id=repo_id,
                    kind=kind,
                    file_path=path,
                    confidence=confidence,
                    lines=4,
                    status=status,
                )
            )


@pytest.fixture
async def seeded(client: AsyncClient, app):
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])
    return app.state.session_factory, repo["id"]


@pytest.mark.asyncio
async def test_kinds_scopes_the_shown_read(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        found, outside = await shown_production_findings(session, repo_id, kinds=("unused_export",))
    assert [f.file_path for f in found] == ["src/api.py"]
    assert sum(outside.values()) == 2


@pytest.mark.asyncio
async def test_batched_counts_match_the_per_repo_read(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        counts = await production_counts_by_repo(session, ("unused_export",))
        found, _outside = await shown_production_findings(
            session, repo_id, kinds=("unused_export",)
        )
    assert counts == {repo_id: len(found)} == {repo_id: 1}


@pytest.mark.asyncio
async def test_batched_counts_refuse_zombie_packages(seeded) -> None:
    factory, _repo_id = seeded
    async with get_session(factory) as session:
        with pytest.raises(ValueError):
            await production_counts_by_repo(session, ("zombie_package",))


@pytest.mark.asyncio
async def test_overview_stat_strip_counts_production_exports(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        strip = await stat_strip(session, repo_id)
    assert strip["dead_export_count"] == 1


@pytest.mark.asyncio
async def test_repo_stats_count_production_exports(seeded, client: AsyncClient) -> None:
    _factory, repo_id = seeded
    resp = await client.get(f"/api/repos/{repo_id}/stats")
    assert resp.status_code == 200
    assert resp.json()["dead_export_count"] == 1


@pytest.mark.asyncio
async def test_dashboard_counts_production_exports(seeded, client: AsyncClient) -> None:
    _factory, repo_id = seeded
    rows = (await client.get("/api/repos/summary")).json()["repos"]
    assert next(r for r in rows if r["id"] == repo_id)["dead_export_count"] == 1


@pytest.mark.asyncio
async def test_graph_marks_only_production_files_dead(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        signals = await collect_node_signals(session, repo_id)
    dead = {path for path, s in signals.items() if s.is_dead}
    assert dead == {"src/orphan.py"}
