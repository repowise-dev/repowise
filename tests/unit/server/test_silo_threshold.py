"""Boundary tests for SILO_OWNER_PCT across ownership and module health surfaces."""

from __future__ import annotations

import math

import pytest
from httpx import AsyncClient

from repowise.core.analysis.knowledge_map import SILO_OWNER_PCT
from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.server.services.module_health import build_single_file_health
from tests.unit.server.conftest import create_test_repo

_JUST_ABOVE = math.nextafter(SILO_OWNER_PCT, 1.0)


async def _add_file(
    session,
    repo_id: str,
    file_path: str,
    *,
    owner: str,
    commit_pct: float,
) -> None:
    await crud.upsert_git_metadata(
        session,
        repository_id=repo_id,
        file_path=file_path,
        history_only=False,
        commit_count_total=10,
        primary_owner_name=owner,
        primary_owner_email=f"{owner.lower()}@example.com",
        primary_owner_commit_pct=commit_pct,
    )


def _module_file_specs(module: str, alice_count: int, total: int) -> list[tuple[str, str]]:
    specs: list[tuple[str, str]] = []
    for i in range(total):
        owner = "Alice" if i < alice_count else "Bob"
        specs.append((f"{module}/file_{i}.py", owner))
    return specs


@pytest.mark.asyncio
async def test_ownership_file_boundary(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await _add_file(session, repo["id"], "exact.py", owner="Alice", commit_pct=SILO_OWNER_PCT)
        await _add_file(session, repo["id"], "above.py", owner="Bob", commit_pct=_JUST_ABOVE)

    resp = await client.get(f"/api/repos/{repo['id']}/ownership", params={"granularity": "file"})
    assert resp.status_code == 200, resp.text
    items = {item["module_path"]: item for item in resp.json()["items"]}
    assert items["exact.py"]["is_silo"] is False
    assert items["above.py"]["is_silo"] is True


@pytest.mark.asyncio
async def test_ownership_module_and_module_health_boundary(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)

    # 8/10 == SILO_OWNER_PCT (not a silo); 9/10 is above SILO_OWNER_PCT (a silo).
    specs = _module_file_specs("exact_mod", alice_count=8, total=10)
    specs += _module_file_specs("above_mod", alice_count=9, total=10)

    async with get_session(app.state.session_factory) as session:
        for path, owner in specs:
            await _add_file(session, repo["id"], path, owner=owner, commit_pct=0.5)

    resp = await client.get(f"/api/repos/{repo['id']}/ownership", params={"granularity": "module"})
    assert resp.status_code == 200, resp.text
    items = {item["module_path"]: item for item in resp.json()["items"]}
    assert items["exact_mod"]["owner_pct"] == SILO_OWNER_PCT
    assert items["exact_mod"]["is_silo"] is False
    assert items["above_mod"]["is_silo"] is True

    # Core module health rollup uses the same module-level definition and score penalty.
    health = await client.get(f"/api/repos/{repo['id']}/modules/health")
    assert health.status_code == 200, health.text
    by_mod = {item["module_path"]: item for item in health.json()["items"]}
    exact_health = by_mod["exact_mod"]
    above_health = by_mod["above_mod"]
    assert exact_health["primary_owner_pct"] == SILO_OWNER_PCT
    assert exact_health["is_silo"] is False
    assert above_health["is_silo"] is True
    assert exact_health["health_score"] - above_health["health_score"] == pytest.approx(25.0)


@pytest.mark.asyncio
async def test_single_file_module_health_service_boundary(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await _add_file(session, repo["id"], "single_exact.py", owner="Alice", commit_pct=SILO_OWNER_PCT)
        await _add_file(session, repo["id"], "single_above.py", owner="Bob", commit_pct=_JUST_ABOVE)

        exact = await build_single_file_health(session, repo["id"], "single_exact.py")
        above = await build_single_file_health(session, repo["id"], "single_above.py")

    assert exact is not None and exact["is_silo"] is False
    assert above is not None and above["is_silo"] is True
