"""GET /api/repos/{repo_id}/evidence/errors: the stored production error groups."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from repowise.core.evidence.function_tests import RowTests
from repowise.core.persistence import crud
from repowise.server.routers import runtime_evidence
from tests.unit.server.conftest import create_test_repo
from tests.unit.server.mcp.test_errors_surfaces import LOGIN, SERVICE, SHA, _group, _run


@pytest.fixture
async def ev_client(app, client: AsyncClient) -> AsyncClient:
    app.include_router(runtime_evidence.router)
    return client


async def _seed(session_factory, repo_id: str) -> None:
    async with session_factory() as session:
        run = _run("e1")
        run.repository_id = repo_id
        session.add(run)
        await session.flush()
        for group in (
            _group("e1", "g1"),
            _group(
                "e1",
                "g2",
                exc_type="TimeoutError",
                users=None,
                count=40,
                raised_symbol_id=None,
                raised_line=None,
                raised_reason="release_unknown",
                sample_commit=None,
                method=None,
                route=None,
                handler_symbol_id=None,
                frames_json="[]",
            ),
        ):
            group.repository_id = repo_id
            session.add(group)
        await session.commit()


@pytest.mark.asyncio
async def test_unknown_repo_is_404(ev_client: AsyncClient) -> None:
    assert (await ev_client.get("/api/repos/nope/evidence/errors")).status_code == 404


@pytest.mark.asyncio
async def test_no_error_run_says_so(ev_client: AsyncClient) -> None:
    repo_id = (await create_test_repo(ev_client))["id"]
    body = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors")).json()
    assert body == {"status": "no_error_runs", "runs": [], "groups": [], "total": 0}


@pytest.mark.asyncio
async def test_groups_come_most_users_first_with_their_run(
    ev_client: AsyncClient, session_factory
) -> None:
    repo_id = (await create_test_repo(ev_client))["id"]
    await _seed(session_factory, repo_id)
    body = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors")).json()
    assert body["status"] == "stored" and body["total"] == 2
    (run,) = body["runs"]
    assert run == {
        "run_id": "e1",
        "workload": "sentry:sentry.io/acme/api",
        "environment": "production",
        "window": {"start": "2026-12-05T00:00:00Z", "end": "2026-12-06T00:00:00Z"},
        "measured_at": "2026-12-06T00:00:00Z",
        "groups": 2,
        "placed": 1,
        "unplaced": {"release_unknown": 1},
    }
    first, second = body["groups"]
    assert first == {
        "run_id": "e1",
        "group_key": "g1",
        "type": "KeyError",
        "handled": False,
        "level": None,
        "status": None,
        "count": 812,
        "users": 97,
        "first_seen": "2026-12-05T01:00:00Z",
        "last_seen": None,
        "seen_scope": "window",
        "sample_event": None,
        "sample_commit": SHA,
        "method": "GET",
        "route": "/api/users/{id}",
        "handler": SERVICE,
        "raised_in": LOGIN,
        "raised_line": 23,
        "raised_reason": None,
        "on_stack": [SERVICE],
        "tests": None,
        "tests_basis": None,
    }
    assert (second["raised_in"], second["raised_reason"]) == (None, "release_unknown")

    one = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors?limit=1")).json()
    assert [g["group_key"] for g in one["groups"]] == ["g1"] and one["total"] == 2
    assert (
        await ev_client.get(f"/api/repos/{repo_id}/evidence/errors?limit=501")
    ).status_code == 422


@pytest.mark.asyncio
async def test_a_group_names_the_tests_of_its_raised_in(
    ev_client: AsyncClient, session_factory, monkeypatch
) -> None:
    repo_id = (await create_test_repo(ev_client))["id"]
    await _seed(session_factory, repo_id)
    asked: list[set[str]] = []

    async def row_tests(session, repository_id, symbol_ids):
        asked.append(set(symbol_ids))
        return {LOGIN: RowTests(["tests/test_auth.py::test_login"], "per_test_map")}

    monkeypatch.setattr(crud, "function_row_tests", row_tests)
    first, second = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors")).json()["groups"]
    # One read for the listed groups' raised_in; an unplaced group names none.
    assert asked == [{LOGIN}]
    assert (first["tests"], first["tests_basis"]) == (
        ["tests/test_auth.py::test_login"],
        "per_test_map",
    )
    assert (second["tests"], second["tests_basis"]) == (None, None)


@pytest.mark.asyncio
async def test_a_failed_tests_read_leaves_the_groups_whole(
    ev_client: AsyncClient, session_factory, monkeypatch
) -> None:
    repo_id = (await create_test_repo(ev_client))["id"]
    await _seed(session_factory, repo_id)

    async def boom(*_a, **_k):
        raise RuntimeError("no map")

    monkeypatch.setattr(crud, "function_row_tests", boom)
    body = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors")).json()
    assert [g["group_key"] for g in body["groups"]] == ["g1", "g2"]
    assert all(g["tests"] is None and g["tests_basis"] is None for g in body["groups"])


@pytest.mark.asyncio
async def test_only_the_listed_groups_are_asked_for_tests(
    ev_client: AsyncClient, session_factory, monkeypatch
) -> None:
    repo_id = (await create_test_repo(ev_client))["id"]
    await _seed(session_factory, repo_id)
    called = False

    async def row_tests(*_a, **_k):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(crud, "function_row_tests", row_tests)
    # limit=0 lists no group, so no function is read; a missing symbol reads null.
    body = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors?limit=0")).json()
    assert body["groups"] == [] and body["total"] == 2 and not called
    (first, _) = (await ev_client.get(f"/api/repos/{repo_id}/evidence/errors")).json()["groups"]
    assert called and (first["tests"], first["tests_basis"]) == (None, None)
