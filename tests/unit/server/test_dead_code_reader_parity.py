"""Every dead-code count reads the findings the Dead code page counts.

Open findings in production code only (decision: dead code lists and counts
production code on every surface). Each reader is seeded with one open
production finding (10 lines), one acknowledged finding (5 lines) and one open
finding in a test file (7 lines); each must count only the first.
"""

from __future__ import annotations

import json

import pytest
from httpx import AsyncClient

from repowise.core.components.store import component_rollups
from repowise.core.persistence import crud
from repowise.core.persistence.crud.analysis.dead_code import dead_file_paths
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import DeadCodeFinding
from repowise.server.services.module_health import aggregate_modules, build_single_file_health
from tests.unit.server.conftest import create_test_repo

_FINDINGS = (
    ("src/main.py", 10, "open"),
    ("src/utils.py", 5, "acknowledged"),
    ("tests/test_main.py", 7, "open"),
)


async def _seed(session_factory, repo_id: str) -> None:
    async with get_session(session_factory) as session:
        for path, lines, status in _FINDINGS:
            await crud.upsert_git_metadata(
                session,
                repository_id=repo_id,
                file_path=path,
                commit_count_total=5,
                primary_owner_name="Alice",
                primary_owner_email="alice@example.com",
                primary_owner_commit_pct=1.0,
                top_authors_json=json.dumps(
                    [{"name": "Alice", "email": "alice@example.com", "commit_count": 5}]
                ),
            )
            session.add(
                DeadCodeFinding(
                    repository_id=repo_id,
                    kind="unreachable_file",
                    file_path=path,
                    confidence=0.9,
                    lines=lines,
                    primary_owner="Alice",
                    status=status,
                )
            )


@pytest.fixture
async def seeded(client: AsyncClient, app):
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])
    return app.state.session_factory, repo["id"]


@pytest.mark.asyncio
async def test_module_health_counts_open_production_findings(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        modules = await aggregate_modules(session, repo_id)
    assert sum(m.dead_code_lines for m in modules.values()) == 10
    assert sum(m.dead_code_count for m in modules.values()) == 1


@pytest.mark.asyncio
async def test_single_file_health_leaves_out_acted_on_findings(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        utils = await build_single_file_health(session, repo_id, "src/utils.py")
        main = await build_single_file_health(session, repo_id, "src/main.py")
    assert (utils["dead_code_count"], utils["dead_code_lines"]) == (0, 0)
    assert (main["dead_code_count"], main["dead_code_lines"]) == (1, 10)


@pytest.mark.asyncio
async def test_component_rollup_counts_open_production_findings(seeded) -> None:
    factory, repo_id = seeded
    paths = [path for path, _, _ in _FINDINGS]
    async with get_session(factory) as session:
        rollups = await component_rollups(session, repo_id, {"app": paths}, test_files=set())
    assert rollups["app"]["dead_code"]["lines"] == 10
    assert rollups["app"]["dead_code"]["findings"] == 1


@pytest.mark.asyncio
async def test_architecture_dead_files_are_open_production_files(seeded) -> None:
    factory, repo_id = seeded
    async with get_session(factory) as session:
        assert await dead_file_paths(session, repo_id) == {"src/main.py"}
