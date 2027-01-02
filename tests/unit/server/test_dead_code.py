"""Tests for dead code endpoints."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient

from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from tests.unit.server.conftest import create_test_repo


async def _insert_dead_code(session_factory, repo_id: str) -> str:
    """Insert test dead code findings and return a finding ID."""
    async with get_session(session_factory) as session:
        await crud.replace_dead_code_findings(
            session,
            repo_id,
            [
                {
                    "kind": "unreachable_file",
                    "file_path": "src/dead_module.py",
                    "symbol_name": None,
                    "symbol_kind": None,
                    "confidence": 0.9,
                    "reason": "No imports found",
                    "lines": 50,
                    "safe_to_delete": True,
                    "primary_owner": "Alice",
                    "age_days": 180,
                    "last_commit_at": datetime(2026, 1, 5, tzinfo=UTC),
                    "commit_count_90d": 0,
                },
                {
                    "kind": "unused_export",
                    "file_path": "src/utils.py",
                    "symbol_name": "old_helper",
                    "symbol_kind": "function",
                    "confidence": 0.5,
                    "reason": "No callers",
                    "lines": 10,
                    "start_line": 42,
                    "end_line": 51,
                    "safe_to_delete": False,
                    "primary_owner": "Bob",
                    "age_days": 90,
                    "last_commit_at": datetime(2026, 6, 20, tzinfo=UTC),
                    "commit_count_90d": 7,
                },
            ],
        )

    # Fetch findings to get the ID
    async with get_session(session_factory) as session:
        findings = await crud.get_dead_code_findings(session, repo_id)
        return findings[0].id


@pytest.mark.asyncio
async def test_list_dead_code_empty(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get(f"/api/repos/{repo['id']}/dead-code")
    assert resp.status_code == 200
    assert resp.json() == []


@pytest.mark.asyncio
async def test_list_dead_code_with_data(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/dead-code")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 2


@pytest.mark.asyncio
async def test_list_dead_code_surfaces_staleness(client: AsyncClient, app) -> None:
    """The web surface gets the age signal that used to reach only the agent.

    ``last_commit_at`` is the staleness fact, not ``age_days`` — the latter
    runs from the file's first commit and answers a different question.
    """
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    data = (await client.get(f"/api/repos/{repo['id']}/dead-code")).json()

    unreachable = next(f for f in data if f["kind"] == "unreachable_file")
    assert unreachable["last_commit_at"].startswith("2026-01-05")
    assert unreachable["commit_count_90d"] == 0

    unused = next(f for f in data if f["kind"] == "unused_export")
    assert unused["last_commit_at"].startswith("2026-06-20")
    assert unused["commit_count_90d"] == 7


@pytest.mark.asyncio
async def test_list_dead_code_line_spans(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/dead-code")
    assert resp.status_code == 200
    data = resp.json()

    unreachable = next(f for f in data if f["kind"] == "unreachable_file")
    assert unreachable["start_line"] is None
    assert unreachable["end_line"] is None

    unused_export = next(f for f in data if f["kind"] == "unused_export")
    assert unused_export["start_line"] == 42
    assert unused_export["end_line"] == 51


@pytest.mark.asyncio
async def test_list_dead_code_filter_by_kind(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.get(
        f"/api/repos/{repo['id']}/dead-code",
        params={"kind": "unreachable_file"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["kind"] == "unreachable_file"


@pytest.mark.asyncio
async def test_list_dead_code_safe_only(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.get(
        f"/api/repos/{repo['id']}/dead-code",
        params={"safe_only": True},
    )
    assert resp.status_code == 200
    # The only stored-safe row is a whole file, which reads back as a review
    # candidate: file-level findings are never deletion-ready.
    assert resp.json() == []


@pytest.mark.asyncio
async def test_dead_code_summary(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/dead-code/summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_findings"] == 2
    # The stored-safe row is a whole file, re-derived as review-only.
    assert data["deletable_lines"] == 0
    assert "unreachable_file" in data["by_kind"]


@pytest.mark.asyncio
async def test_dead_code_summary_analyzed_at(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    url = f"/api/repos/{repo['id']}/dead-code/summary"

    # Never analyzed: unknown, not fabricated.
    assert (await client.get(url)).json()["analyzed_at"] is None

    await _insert_dead_code(app.state.session_factory, repo["id"])
    assert (await client.get(url)).json()["analyzed_at"] is not None


@pytest.mark.asyncio
async def test_dead_code_summary_analyzed_at_zero_findings(client: AsyncClient, app) -> None:
    """A stage run that found nothing still reports when it ran."""
    from repowise.core.persistence.crud import replace_dead_code_findings
    from repowise.core.persistence.database import get_session

    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await replace_dead_code_findings(session, repo["id"], [])

    data = (await client.get(f"/api/repos/{repo['id']}/dead-code/summary")).json()
    assert data["total_findings"] == 0
    assert data["analyzed_at"] is not None


@pytest.mark.asyncio
async def test_dead_code_summary_names_production_code_no_pass_judges(
    client: AsyncClient, app
) -> None:
    """A repository of COBOL only has no judged language, so its zero is no all-clear."""
    from repowise.core.persistence.crud import replace_dead_code_findings
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import GraphNode

    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await replace_dead_code_findings(session, repo["id"], [])
        session.add_all(
            GraphNode(repository_id=repo["id"], node_id=p, node_type="file", language="cobol")
            for p in ("cbl/PAY.cbl", "cpy/REC.cpy")
        )
        await session.commit()

    data = (await client.get(f"/api/repos/{repo['id']}/dead-code/summary")).json()
    assert (data["total_findings"], data["judged_languages"], data["not_judged"]) == (
        0,
        [],
        {"cobol": 2},
    )
    assert data["coverage"].startswith("Not judged for COBOL (2 files")


@pytest.mark.asyncio
async def test_completed_job_alone_is_not_analyzed(client: AsyncClient, app) -> None:
    """A finished index job does not prove the stage ran."""
    from datetime import UTC, datetime

    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import GenerationJob

    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        session.add(
            GenerationJob(
                repository_id=repo["id"],
                status="completed",
                finished_at=datetime(2026, 1, 2, tzinfo=UTC),
            )
        )
        await session.commit()

    data = (await client.get(f"/api/repos/{repo['id']}/dead-code/summary")).json()
    assert data["analyzed_at"] is None


@pytest.mark.asyncio
async def test_analyze_dead_code(client: AsyncClient, monkeypatch) -> None:
    # Stub the executor: this test covers the endpoint contract, not the pipeline.
    async def _noop_execute(job_id, app_state, session_factory_override=None):
        return None

    from repowise.server.routers import repos as repos_module

    monkeypatch.setattr(repos_module, "execute_job", _noop_execute)

    repo = await create_test_repo(client)
    resp = await client.post(f"/api/repos/{repo['id']}/dead-code/analyze")
    assert resp.status_code == 202
    data = resp.json()
    assert data["status"] == "accepted"
    assert data["job_id"]

    # The analysis runs as an index-only job through the normal job machinery.
    job_resp = await client.get(f"/api/jobs/{data['job_id']}")
    assert job_resp.status_code == 200
    assert job_resp.json()["config"]["mode"] == "index_only"

    # A second trigger while the job is still pending is rejected.
    resp2 = await client.post(f"/api/repos/{repo['id']}/dead-code/analyze")
    assert resp2.status_code == 409


@pytest.mark.asyncio
async def test_resolve_finding(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    finding_id = await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.patch(
        f"/api/dead-code/{finding_id}",
        json={"status": "acknowledged", "note": "Will fix later"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "acknowledged"
    assert data["note"] == "Will fix later"


@pytest.mark.asyncio
async def test_resolve_finding_not_found(client: AsyncClient) -> None:
    resp = await client.patch(
        "/api/dead-code/nonexistent",
        json={"status": "resolved"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_resolve_finding_invalid_status(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    finding_id = await _insert_dead_code(app.state.session_factory, repo["id"])

    resp = await client.patch(
        f"/api/dead-code/{finding_id}",
        json={"status": "invalid_status"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_stored_safe_unreachable_file_is_review_only_on_every_surface(
    client: AsyncClient, app
) -> None:
    from repowise.core.persistence.models import HealthFileMetric
    from repowise.server.services.attention import _dead_code_items

    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        session.add(
            HealthFileMetric(
                repository_id=repo["id"],
                file_path="src/dead_module.py",
                score=9.0,
                max_ccn=1,
                max_nesting=1,
                nloc=50,
                has_test_file=False,
                module="src",
                is_test=False,
            )
        )

    resp = await client.get(f"/api/repos/{repo['id']}/files/src/dead_module.py")
    assert resp.status_code == 200
    assert [f["safe_to_delete"] for f in resp.json()["dead_code"]] == [False]

    async with get_session(app.state.session_factory) as session:
        items, total, _ = await _dead_code_items(session, repo["id"])
    assert (items, total) == ([], 0)


class _ConsumedLookup:
    """Co-change partners on one file, an HTTP consumer on the other."""

    def has_cross_repo_consumers(self, repo_alias, file_path):
        return [{"repo": "web"}] if file_path == "src/dead_module.py" else []

    def get_repos_depending_on(self, repo_alias):
        return []

    def get_package_consumers(self, repo_alias):
        return []

    def get_contract_links_as_provider(self, repo_alias, file_path):
        return [{"consumer_repo": "web"}] if file_path == "src/utils.py" else []


@pytest.mark.asyncio
async def test_workspace_cut_reaches_list_summary_and_patch(
    client: AsyncClient, app, tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    repo = await create_test_repo(client)
    finding_id = await _insert_dead_code(app.state.session_factory, repo["id"])
    monkeypatch.setattr(app.state, "cross_repo_enricher", _ConsumedLookup(), raising=False)
    monkeypatch.setattr(
        app.state,
        "workspace_config",
        SimpleNamespace(repos=[SimpleNamespace(alias="api", path=".")]),
        raising=False,
    )
    monkeypatch.setattr(app.state, "workspace_root", str(tmp_path), raising=False)
    monkeypatch.setattr(
        app.state,
        "workspace_path_to_repo_id",
        {str(tmp_path.resolve()): repo["id"]},
        raising=False,
    )

    # Co-change keeps 0.9 but withdraws safety; 0.5 * 0.3 = 0.15 falls under the floor.
    listed = (await client.get(f"/api/repos/{repo['id']}/dead-code")).json()
    assert [(f["file_path"], f["confidence"], f["safe_to_delete"]) for f in listed] == [
        ("src/dead_module.py", 0.9, False)
    ]
    assert any("changes together with" in e for e in listed[0]["evidence"])
    # Why it is not safe, and not why it was flagged.
    assert "changes together with" in listed[0]["review_reason"]
    everything = (
        await client.get(f"/api/repos/{repo['id']}/dead-code", params={"min_confidence": 0})
    ).json()
    assert {f["file_path"]: f["confidence"] for f in everything}["src/utils.py"] == 0.15

    summary = (await client.get(f"/api/repos/{repo['id']}/dead-code/summary")).json()
    assert summary["confidence_summary"] == {"high": 1, "medium": 0, "low": 1}
    assert summary["safe_to_delete_count"] == 0

    patched = (
        await client.patch(f"/api/dead-code/{finding_id}", json={"status": "acknowledged"})
    ).json()
    assert patched["confidence"] == 0.9 and patched["safe_to_delete"] is False


def test_workspace_alias_for_an_unmapped_repo_is_none(tmp_path) -> None:
    from types import SimpleNamespace

    from repowise.server.deps import workspace_alias_for

    state = SimpleNamespace(
        workspace_config=SimpleNamespace(repos=[SimpleNamespace(alias="api", path=".")]),
        workspace_root=str(tmp_path),
        workspace_path_to_repo_id={str(tmp_path.resolve()): "r1"},
    )
    assert workspace_alias_for(state, "r1") == "api"
    assert workspace_alias_for(state, "r2") is None
    assert workspace_alias_for(SimpleNamespace(), "r1") is None


@pytest.mark.asyncio
async def test_a_triaged_status_lists_every_finding_with_it(client: AsyncClient, app) -> None:
    """The default list splits open findings only."""
    from sqlalchemy import update

    from repowise.core.persistence.models import DeadCodeFinding, GraphNode

    repo = await create_test_repo(client)
    await _insert_dead_code(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        # A triaged finding is listed while its file is in the index.
        for path in ("src/dead_module.py", "src/utils.py"):
            session.add(GraphNode(repository_id=repo["id"], node_id=path, node_type="file"))
    url = f"/api/repos/{repo['id']}/dead-code"
    for status, shown in (("open", 0), ("false_positive", 2), ("resolved", 2), ("acknowledged", 2)):
        async with get_session(app.state.session_factory) as session:
            await session.execute(update(DeadCodeFinding).values(confidence=0.4, status=status))
        assert len((await client.get(url, params={"status": status})).json()) == shown, status
    # A floor the caller names still holds.
    asked = {"status": "acknowledged", "min_confidence": 0.5}
    assert (await client.get(url, params=asked)).json() == []


@pytest.mark.asyncio
async def test_a_dead_file_is_one_row_in_the_list_and_every_count(client: AsyncClient, app) -> None:
    from repowise.core.persistence.crud.analysis.dead_code import (
        production_counts_by_repo,
        shown_production_findings,
    )
    from repowise.core.persistence.models import GraphNode

    def row(kind: str, path: str, symbol: str | None, safe: bool = False) -> dict:
        return {
            "kind": kind,
            "file_path": path,
            "symbol_name": symbol,
            "symbol_kind": "function" if symbol else None,
            "confidence": 1.0 if safe else 0.6,
            "reason": "Nothing imports it",
            "lines": 5,
            "safe_to_delete": safe,
        }

    repo = (await create_test_repo(client))["id"]
    url = f"/api/repos/{repo}/dead-code"
    factory = app.state.session_factory
    async with get_session(factory) as session:
        session.add(GraphNode(repository_id=repo, node_id="src/gone.py", node_type="file"))
        await crud.replace_dead_code_findings(
            session,
            repo,
            [
                row("unreachable_file", "src/gone.py", None),
                row("unused_export", "src/gone.py", "helper"),
                row("unused_method", "src/gone.py", "run"),
                row("unused_export", "src/gone.py", "deletable", safe=True),
                row("unused_export", "src/alive.py", "old"),
            ],
        )

    listed = (await client.get(url)).json()
    assert {(f["kind"], f["symbol_name"]) for f in listed} == {
        ("unused_export", "deletable"),
        ("unreachable_file", None),
        ("unused_export", "old"),
    }
    (dead_file,) = [f for f in listed if f["kind"] == "unreachable_file"]
    assert dead_file["reason"] == "Nothing imports it. Unused in it: helper, run"

    summary = (await client.get(f"{url}/summary")).json()
    assert summary["total_findings"] == len(listed)
    # A kind counts what its own list, asked for below, holds.
    assert summary["by_kind"] == {"unreachable_file": 1, "unused_export": 3, "unused_method": 1}
    # The figure the overview and the dashboard quote, which reads one kind.
    async with get_session(factory) as session:
        shown, _outside = await shown_production_findings(session, repo, kinds=("unused_export",))
        assert len(shown) == 3
        assert await production_counts_by_repo(session, ("unused_export",)) == {repo: 3}

    # Asked for by kind, each symbol is a row; and so is each answered one.
    exports = (await client.get(url, params={"kind": "unused_export"})).json()
    assert len(exports) == 3
    (method,) = (await client.get(url, params={"kind": "unused_method"})).json()
    for finding in (method, dead_file):
        await client.patch(f"/api/dead-code/{finding['id']}", json={"status": "resolved"})
    answered = (await client.get(url, params={"status": "resolved"})).json()
    assert {f["kind"] for f in answered} == {"unused_method", "unreachable_file"}
