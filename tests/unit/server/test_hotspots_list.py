"""The hotspot list: scope, search, filters, sort, rank and facets."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import delete

from repowise.core.analysis.finding_registry import stored_origin
from repowise.core.analysis.health.models import HealthFileMetricData, HealthReport
from repowise.core.ingestion.traverser import TraversalStats
from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GitMetadata, HealthFileMetric
from repowise.core.pipeline.persist.health import save_full_health_report
from repowise.server.services.hotspots import (
    accelerating_clause,
    count_hotspots,
    is_accelerating,
    origin_clause,
)
from tests.unit.server.conftest import create_test_repo

_FIXED = datetime(2026, 9, 1, tzinfo=UTC)

# path, score, commits 90d/30d, age, bus factor, owner, magnet, origin
_ROWS = [
    ("src/core.py", 9.0, 30, 20, 400, 1, "Ada", True, "production"),
    ("src/api.py", 7.0, 20, 2, 400, 2, "Grace", False, "production"),
    ("src/new.py", 6.0, 10, 10, 20, 1, "Ada", False, "production"),  # new, not accelerating
    ("tests/test_core.py", 8.0, 25, 15, 400, 0, "Linus", True, "test"),
    ("build/gen.py", 5.0, 5, 1, 400, 1, "Ada", False, "build"),
    ("src/legacy.py", 4.0, 4, 3, 900, 3, None, False, None),  # no health row
]


async def _seed(session_factory, repo_id: str) -> None:
    async with get_session(session_factory) as session:
        for path, score, c90, c30, age, bf, owner, magnet, origin in _ROWS:
            await crud.upsert_git_metadata(
                session,
                repository_id=repo_id,
                file_path=path,
                commit_count_total=c90 * 2,
                commit_count_90d=c90,
                commit_count_30d=c30,
                age_days=age,
                bus_factor=bf,
                primary_owner_name=owner,
                is_hotspot=True,
                is_stable=False,
                churn_percentile=score / 10,
                temporal_hotspot_score=score,
                prior_defect_count=3 if magnet else 0,
                bug_magnet=magnet,
                last_fix_at=_FIXED if magnet else None,
            )
            if origin is not None:
                session.add(
                    HealthFileMetric(
                        repository_id=repo_id, file_path=path, nloc=10, code_origin=origin
                    )
                )
        # A file that is not a hotspot never lists.
        await crud.upsert_git_metadata(
            session, repository_id=repo_id, file_path="src/calm.py", is_hotspot=False
        )


async def _list(client: AsyncClient, repo_id: str, **params) -> dict:
    resp = await client.get(f"/api/repos/{repo_id}/hotspots", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _paths(payload: dict) -> list[str]:
    return [r["file_path"] for r in payload["items"]]


@pytest.mark.asyncio
async def test_default_lists_every_hotspot_by_score(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])

    page = await _list(client, repo["id"])
    assert _paths(page) == [
        "src/core.py",
        "tests/test_core.py",
        "src/api.py",
        "src/new.py",
        "build/gen.py",
        "src/legacy.py",
    ]
    assert [r["rank"] for r in page["items"]] == [1, 2, 3, 4, 5, 6]
    assert page["total"] == 6
    # Bus factor 0 is "no history", not one owner; the new file is not accelerating.
    assert page["facets"] == {
        "total": 6,
        "bus_factor_1": 3,
        "accelerating": 3,
        "bug_magnet": 2,
        "with_fixes": 2,
    }


@pytest.mark.asyncio
async def test_hold_map_leaves_out_held_origins_and_ranks_within_scope(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])

    page = await _list(client, repo["id"], hold="map")
    assert _paths(page) == ["src/core.py", "src/api.py", "src/new.py", "src/legacy.py"]
    assert [r["rank"] for r in page["items"]] == [1, 2, 3, 4]

    back = await _list(client, repo["id"], hold="map", include="TEST")
    assert "tests/test_core.py" in _paths(back)
    assert "build/gen.py" not in _paths(back)


@pytest.mark.asyncio
async def test_facets_sum_and_match_each_filters_total(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])

    base = await _list(client, repo["id"], hold="map", limit=500)
    facets = base["facets"]
    assert facets["total"] == base["total"] == len(base["items"])
    for name in ("bus_factor_1", "accelerating", "bug_magnet"):
        page = await _list(client, repo["id"], hold="map", filter=name, limit=500)
        assert page["total"] == facets[name] == len(page["items"])
        # The facets describe the searched set, not the filtered page.
        assert page["facets"] == facets
    flags = {r["file_path"]: r["accelerating"] for r in base["items"]}
    assert flags == {
        "src/core.py": True,
        "src/api.py": False,
        "src/new.py": False,
        "src/legacy.py": True,
    }


@pytest.mark.asyncio
async def test_search_matches_path_or_owner_and_keeps_global_rank(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])

    by_owner = await _list(client, repo["id"], q="grace")
    assert _paths(by_owner) == ["src/api.py"]
    assert by_owner["items"][0]["rank"] == 3
    assert by_owner["facets"]["total"] == 1

    by_path = await _list(client, repo["id"], q="LEGACY")
    assert _paths(by_path) == ["src/legacy.py"]

    # LIKE wildcards are literal.
    assert (await _list(client, repo["id"], q="%"))["total"] == 0


@pytest.mark.asyncio
async def test_sort_and_offset_page_through_the_whole_set(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])

    asc = await _list(client, repo["id"], sort="commits", order="asc")
    assert _paths(asc)[0] == "src/legacy.py"
    assert asc["items"][0]["rank"] == 6

    first = await _list(client, repo["id"], limit=4)
    rest = await _list(client, repo["id"], limit=4, offset=4)
    assert first["has_more"] is True and first["next_offset"] == 4
    assert rest["has_more"] is False and rest["next_offset"] is None
    assert len(set(_paths(first)) | set(_paths(rest))) == 6


@pytest.mark.asyncio
async def test_facets_follow_a_git_only_remine(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])
    assert (await _list(client, repo["id"]))["facets"]["total"] == 6

    async with get_session(app.state.session_factory) as session:
        await crud.upsert_git_metadata(
            session,
            repository_id=repo["id"],
            file_path="src/late.py",
            is_hotspot=True,
            commit_count_90d=1,
            commit_count_30d=0,
            churn_percentile=0.1,
        )
    page = await _list(client, repo["id"])
    assert page["facets"]["total"] == page["total"] == 7


@pytest.mark.asyncio
async def test_facets_follow_an_update_that_moves_or_drops_git_rows(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    await _seed(app.state.session_factory, repo["id"])
    before = (await _list(client, repo["id"]))["facets"]

    # An update sends every row, and only one of them moved.
    async with get_session(app.state.session_factory) as session:
        rows = [
            crud.git_metadata_dict(row)
            for row in (await crud.get_all_git_metadata(session, repo["id"])).values()
        ]
        for row in rows:
            if row["file_path"] == "src/core.py":
                row["bus_factor"] = 4
        await crud.upsert_git_metadata_bulk(session, repo["id"], rows)
    moved = (await _list(client, repo["id"]))["facets"]
    assert moved == {**before, "bus_factor_1": before["bus_factor_1"] - 1}

    async with get_session(app.state.session_factory) as session:
        await session.execute(
            delete(GitMetadata).where(
                GitMetadata.repository_id == repo["id"], GitMetadata.file_path == "src/api.py"
            )
        )
    dropped = (await _list(client, repo["id"]))["facets"]
    assert dropped == {**moved, "total": moved["total"] - 1}


@pytest.mark.asyncio
async def test_rejects_unknown_filter_and_sort(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    for params in ({"filter": "hot"}, {"sort": "trend"}, {"order": "up"}):
        resp = await client.get(f"/api/repos/{repo['id']}/hotspots", params=params)
        assert resp.status_code == 422


def test_accelerating_needs_a_prior_window() -> None:
    assert is_accelerating(5, 10, 400)
    assert not is_accelerating(3, 10, 400)
    assert not is_accelerating(10, 10, 30)
    assert not is_accelerating(None, None, None)
    assert accelerating_clause() is not None


@pytest.mark.parametrize(
    ("code_origin", "is_test"),
    [(None, None), (None, True), ("", True), ("", False), ("build", True), ("production", None)],
)
@pytest.mark.asyncio
async def test_origin_clause_matches_stored_origin(app, code_origin, is_test) -> None:
    from sqlalchemy import select

    async with get_session(app.state.session_factory) as session:
        row = HealthFileMetric(
            repository_id="r", file_path="x.py", nloc=1, code_origin=code_origin, is_test=is_test
        )
        session.add(row)
        await session.flush()
        got = await session.scalar(select(origin_clause()).where(HealthFileMetric.id == row.id))
        await session.rollback()
    assert got == stored_origin(code_origin, is_test)


def test_counts_as_hotspot_reads_a_no_row_file_off_its_path() -> None:
    from repowise.core.analysis.held_origins import counts_as_hotspot

    fixture = "packages/ui/__tests__/health/fixtures/fix-first.ts"
    # No health row, test-fixture path: held out.
    assert counts_as_hotspot(True, None, None, unscored_path=fixture) is False
    # No health row, ordinary path: counted.
    assert counts_as_hotspot(True, None, None, unscored_path="src/app.py") is True
    # A stored origin wins over the path.
    assert counts_as_hotspot(True, "production", None, unscored_path=fixture) is True
    # No path given: the old reading, production.
    assert counts_as_hotspot(True, None, None) is True


@pytest.mark.asyncio
async def test_a_no_row_hotspot_reads_its_origin_off_its_path(client: AsyncClient, app) -> None:
    """A hotspot with no health row (a fixture that was never parsed) is held
    out of the list and every count when its path reads as a test, as the Code
    Health map holds it out. Before, the outer join read it as production."""
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    await _seed(app.state.session_factory, repo_id)
    fixture = "packages/ui/__tests__/health/fixtures/fix-first.ts"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_git_metadata(
            session,
            repository_id=repo_id,
            file_path=fixture,
            is_hotspot=True,
            churn_percentile=0.1,
            temporal_hotspot_score=1.0,
        )

    page = await _list(client, repo_id, hold="map")
    assert _paths(page) == ["src/core.py", "src/api.py", "src/new.py", "src/legacy.py"]
    assert page["total"] == page["facets"]["total"] == 4
    # Nothing held, nothing skipped: the fixture lists last by score.
    assert _paths(await _list(client, repo_id))[-1] == fixture

    overview = (await client.get(f"/api/repos/{repo_id}/overview-summary")).json()
    dashboard = (await client.get("/api/repos/summary")).json()["repos"][0]
    git_summary = (await client.get(f"/api/repos/{repo_id}/git-summary")).json()
    assert overview["stats"]["hotspot_count"] == 4
    assert dashboard["hotspot_count"] == 4
    assert git_summary["hotspot_count"] == 4


@pytest.mark.asyncio
async def test_every_hotspot_count_is_the_lists_count(client: AsyncClient, app) -> None:
    """One number per repository: the overview card, the dashboard row, the
    git summary and the list a card links to all count the same hotspots, and
    the decisions page never names more ungoverned hotspots than that.

    Before, the cards counted every flagged row (6 here, a test and a build
    file included) while the list they open shows 4.
    """
    repo = await create_test_repo(client)
    repo_id = repo["id"]
    await _seed(app.state.session_factory, repo_id)

    listed = (await _list(client, repo_id, hold="map"))["total"]
    overview = (await client.get(f"/api/repos/{repo_id}/overview-summary")).json()
    dashboard = (await client.get("/api/repos/summary")).json()["repos"][0]
    git_summary = (await client.get(f"/api/repos/{repo_id}/git-summary")).json()
    decisions = (await client.get(f"/api/repos/{repo_id}/decisions/health")).json()

    assert listed == 4
    assert overview["stats"]["hotspot_count"] == listed
    assert dashboard["hotspot_count"] == listed
    assert git_summary["hotspot_count"] == listed
    assert sorted(decisions["ungoverned_hotspots"]) == sorted(
        ["src/core.py", "src/api.py", "src/new.py", "src/legacy.py"]
    )
    # The overview's top rows are the list's first rows.
    first = _paths(await _list(client, repo_id, hold="map", limit=8))
    assert [h["file_path"] for h in overview["top_hotspots"]] == first


@pytest.mark.asyncio
async def test_banner_generated_hotspot_is_held_out(
    client: AsyncClient, app, tmp_path: Path
) -> None:
    repo = await create_test_repo(client, tmp_path)
    repo_id = repo["id"]
    repo_dir = tmp_path / "test-repo"

    schema_file = repo_dir / "db" / "schema.rb"
    schema_file.parent.mkdir(parents=True, exist_ok=True)
    schema_file.write_text(
        "# This file is auto-generated from the current state of the database.\n"
        "ActiveRecord::Schema.define(version: 2026_01_01) do\nend\n"
    )
    prod_file = repo_dir / "app" / "models" / "order.rb"
    prod_file.parent.mkdir(parents=True, exist_ok=True)
    prod_file.write_text("class Order\nend\n")

    async with get_session(app.state.session_factory) as session:
        for path in ("db/schema.rb", "app/models/order.rb"):
            await crud.upsert_git_metadata(
                session,
                repository_id=repo_id,
                file_path=path,
                commit_count_total=20,
                commit_count_90d=10,
                commit_count_30d=5,
                age_days=100,
                bus_factor=1,
                primary_owner_name="Ada",
                is_hotspot=True,
                is_stable=False,
                churn_percentile=0.9,
                temporal_hotspot_score=9.0,
            )
        hr = HealthReport(
            repo_id=repo_id,
            analyzed_at=datetime.now(UTC),
            metrics=[
                HealthFileMetricData(
                    file_path="app/models/order.rb",
                    score=9.0,
                    max_ccn=1,
                    max_nesting=0,
                    nloc=10,
                    has_test_file=True,
                    code_origin="production",
                )
            ],
        )
        await save_full_health_report(
            session,
            repo_id,
            hr,
            analyzed_commit="abc",
            repo_path=repo_dir,
            traversal_stats=TraversalStats(generated_files=["db/schema.rb"]),
        )

    # In count_hotspots: banner-generated file is absent, production file is present
    async with get_session(app.state.session_factory) as session:
        assert await count_hotspots(session, repo_id) == 1

    # In list_hotspots with hold=map: banner-generated file is absent, production file is present
    page = await _list(client, repo_id, hold="map")
    assert _paths(page) == ["app/models/order.rb"]
    assert "db/schema.rb" not in _paths(page)


@pytest.mark.asyncio
async def test_empty_health_report_does_not_wipe_metrics_with_placeholders(
    app, tmp_path: Path
) -> None:
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    schema = repo_dir / "db" / "schema.rb"
    schema.parent.mkdir()
    schema.write_text("# This file is auto-generated from the current state of the database.\n")

    repo_id = "test-empty-hr"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_repository(
            session, repo_id=repo_id, name="repo", local_path=str(repo_dir)
        )
        await crud.save_health_metrics(
            session,
            repo_id,
            [
                HealthFileMetricData(
                    file_path="app/models/user.rb",
                    score=8.0,
                    max_ccn=2,
                    max_nesting=1,
                    nloc=20,
                    has_test_file=True,
                    is_test=False,
                    code_origin="production",
                )
            ],
        )
        hr = HealthReport(
            repo_id=repo_id,
            analyzed_at=datetime.now(UTC),
            metrics=[],
            findings=[],
        )
        await save_full_health_report(
            session,
            repo_id,
            hr,
            analyzed_commit="abc",
            repo_path=repo_dir,
            traversal_stats=TraversalStats(generated_files=["db/schema.rb"]),
        )
        from sqlalchemy import select

        from repowise.core.persistence.models import HealthFileMetric

        rows = {
            r.file_path: r
            for r in (
                await session.execute(
                    select(HealthFileMetric).where(HealthFileMetric.repository_id == repo_id)
                )
            )
            .scalars()
            .all()
        }
        assert len(rows) == 2
        assert rows["app/models/user.rb"].score == 8.0
        assert rows["db/schema.rb"].code_origin == "generated"
        assert rows["db/schema.rb"].score is None


@pytest.mark.asyncio
async def test_persist_partial_health_with_new_generated_file(app, tmp_path: Path) -> None:
    from sqlalchemy import select

    from repowise.core.persistence.models import HealthFileMetric
    from repowise.core.pipeline.incremental.health import persist_partial_health

    repo_dir = tmp_path / "repo_partial"
    repo_dir.mkdir()
    dot_rw = repo_dir / ".repowise"
    dot_rw.mkdir()
    (dot_rw / "skipped_files.txt").write_text("proto/messages_pb2.py\t0\tgenerated\n")

    repo_id = "test-partial-new-gen"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_repository(
            session, repo_id=repo_id, name="repo_partial", local_path=str(repo_dir)
        )
        hr = HealthReport(
            repo_id=repo_id,
            analyzed_at=datetime.now(UTC),
            metrics=[],
            findings=[],
        )
        await persist_partial_health(session, repo_id, hr, repo_path=repo_dir)

        rows = (
            (
                await session.execute(
                    select(HealthFileMetric).where(HealthFileMetric.repository_id == repo_id)
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].file_path == "proto/messages_pb2.py"
        assert rows[0].code_origin == "generated"
        assert rows[0].score is None


@pytest.mark.asyncio
async def test_persist_partial_health_clears_findings_and_score_when_file_becomes_generated(
    app, tmp_path: Path
) -> None:
    from sqlalchemy import select

    from repowise.core.persistence.models import HealthFileMetric, HealthFinding
    from repowise.core.pipeline.incremental.health import persist_partial_health

    repo_dir = tmp_path / "repo_gains_banner"
    repo_dir.mkdir()
    dot_rw = repo_dir / ".repowise"
    dot_rw.mkdir()
    (dot_rw / "skipped_files.txt").write_text("app/models/dynamic.rb\t0\tgenerated\n")
    dyn_file = repo_dir / "app" / "models" / "dynamic.rb"
    dyn_file.parent.mkdir(parents=True)
    dyn_file.write_text("# This file is auto-generated by the compiler.\n")

    repo_id = "test-gains-banner"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_repository(
            session, repo_id=repo_id, name="repo_gains_banner", local_path=str(repo_dir)
        )
        await crud.save_health_metrics(
            session,
            repo_id,
            [
                HealthFileMetricData(
                    file_path="app/models/dynamic.rb",
                    score=6.5,
                    max_ccn=15,
                    max_nesting=4,
                    nloc=120,
                    has_test_file=True,
                    is_test=False,
                    code_origin="production",
                )
            ],
        )
        await crud.save_health_findings(
            session,
            repo_id,
            [
                {
                    "file_path": "app/models/dynamic.rb",
                    "biomarker_type": "high_ccn",
                    "category": "complexity",
                    "severity": "warning",
                    "line_number": 10,
                    "message": "High cyclomatic complexity",
                }
            ],
        )
        findings_before = (
            (
                await session.execute(
                    select(HealthFinding).where(
                        HealthFinding.repository_id == repo_id,
                        HealthFinding.file_path == "app/models/dynamic.rb",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(findings_before) == 1

        hr = HealthReport(
            repo_id=repo_id,
            analyzed_at=datetime.now(UTC),
            metrics=[],
            findings=[],
        )
        await persist_partial_health(session, repo_id, hr, repo_path=repo_dir)

        findings_after = (
            (
                await session.execute(
                    select(HealthFinding).where(
                        HealthFinding.repository_id == repo_id,
                        HealthFinding.file_path == "app/models/dynamic.rb",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(findings_after) == 0

        row = (
            await session.execute(
                select(HealthFileMetric).where(
                    HealthFileMetric.repository_id == repo_id,
                    HealthFileMetric.file_path == "app/models/dynamic.rb",
                )
            )
        ).scalar_one()
        assert row.code_origin == "generated"
        assert row.score is None
        assert row.nloc == 0


@pytest.mark.asyncio
async def test_persist_health_recompute_preserves_generated_rows(
    app, tmp_path: Path, monkeypatch
) -> None:
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from repowise.cli.commands.health_cmd.persist import _persist_health
    from repowise.core.persistence.models import HealthFileMetric

    repo_dir = tmp_path / "repo_recompute"
    repo_dir.mkdir()
    dot_rw = repo_dir / ".repowise"
    dot_rw.mkdir()
    (dot_rw / "skipped_files.txt").write_text("db/schema.rb\t0\tgenerated\n")
    schema = repo_dir / "db" / "schema.rb"
    schema.parent.mkdir()
    schema.write_text("# This file is auto-generated\n")

    repo_id = "test-recompute-preserve"
    from repowise.core.persistence import create_engine, create_session_factory, init_db

    db_path = tmp_path / "wiki.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    test_engine = create_engine(db_url)
    await init_db(test_engine)
    test_sf = create_session_factory(test_engine)

    async with get_session(test_sf) as session:
        await crud.upsert_repository(
            session, repo_id=repo_id, name="repo_recompute", local_path=str(repo_dir)
        )

    monkeypatch.setattr("repowise.cli.helpers.get_db_url_for_repo", lambda p: db_url)
    monkeypatch.setattr("repowise.cli.helpers.reconcile_schema_best_effort", AsyncMock())
    monkeypatch.setattr("repowise.core.workspace.update.get_head_commit", lambda p: "headsha")

    hr = HealthReport(
        repo_id=repo_id,
        analyzed_at=datetime.now(UTC),
        metrics=[
            HealthFileMetricData(
                file_path="app/models/user.rb",
                score=8.0,
                max_ccn=2,
                max_nesting=1,
                nloc=20,
                has_test_file=True,
                is_test=False,
                code_origin="production",
            )
        ],
        findings=[],
    )

    import asyncio

    await asyncio.to_thread(_persist_health, repo_dir, report=hr)

    async with get_session(test_sf) as session:
        rows = {
            r.file_path: r
            for r in (
                await session.execute(
                    select(HealthFileMetric).where(HealthFileMetric.repository_id == repo_id)
                )
            )
            .scalars()
            .all()
        }
        assert "app/models/user.rb" in rows
        assert "db/schema.rb" in rows
        assert rows["db/schema.rb"].code_origin == "generated"
        assert rows["db/schema.rb"].score is None
    await test_engine.dispose()


@pytest.mark.asyncio
async def test_refresh_unchanged_history_keeps_generated_score_empty(app, tmp_path: Path) -> None:
    from sqlalchemy import select

    from repowise.core.persistence.models import GitMetadata, GraphNode, HealthFileMetric
    from repowise.core.pipeline.incremental.health import (
        persist_partial_health,
        refresh_unchanged_history,
    )

    repo_dir = tmp_path / "repo_refresh_generated"
    repo_dir.mkdir()
    dot_rw = repo_dir / ".repowise"
    dot_rw.mkdir()
    (dot_rw / "skipped_files.txt").write_text("app/models/dynamic.rb\t0\tgenerated\n")
    dyn_file = repo_dir / "app" / "models" / "dynamic.rb"
    dyn_file.parent.mkdir(parents=True)
    dyn_file.write_text("# This file is auto-generated by the compiler.\n")

    repo_id = "test-refresh-generated"
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_repository(
            session, repo_id=repo_id, name="repo_refresh_generated", local_path=str(repo_dir)
        )
        await crud.save_health_metrics(
            session,
            repo_id,
            [
                HealthFileMetricData(
                    file_path="app/models/dynamic.rb",
                    score=6.5,
                    max_ccn=15,
                    max_nesting=4,
                    nloc=120,
                    has_test_file=True,
                    is_test=False,
                    code_origin="production",
                )
            ],
        )
        session.add(
            GraphNode(
                repository_id=repo_id,
                node_id="app/models/dynamic.rb",
                node_type="file",
                name="dynamic.rb",
                file_path="app/models/dynamic.rb",
                language="ruby",
            )
        )
        session.add(
            GitMetadata(
                repository_id=repo_id,
                file_path="app/models/dynamic.rb",
                commit_count_total=5,
                commit_count_90d=2,
                commit_count_30d=1,
            )
        )
        await session.flush()

        hr = HealthReport(
            repo_id=repo_id,
            analyzed_at=datetime.now(UTC),
            metrics=[],
            findings=[],
        )
        await persist_partial_health(session, repo_id, hr, repo_path=repo_dir)
        await refresh_unchanged_history(session, repo_id, repo_dir, skip_paths=set())

        row = (
            await session.execute(
                select(HealthFileMetric).where(
                    HealthFileMetric.repository_id == repo_id,
                    HealthFileMetric.file_path == "app/models/dynamic.rb",
                )
            )
        ).scalar_one()
        assert row.code_origin == "generated"
        assert row.score is None
