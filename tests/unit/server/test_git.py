"""Tests for git intelligence endpoints."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from httpx import AsyncClient

from repowise.core.analysis.change_health.commit_scan import current_fingerprint
from repowise.core.persistence import crud
from repowise.core.persistence.database import get_session
from tests.unit.server.conftest import create_test_repo

_LAST_FIX_AT = datetime(2026, 3, 1, 12, 0, tzinfo=UTC)


async def _insert_git_metadata(session_factory, repo_id: str) -> None:
    """Insert test git metadata."""
    async with get_session(session_factory) as session:
        await crud.upsert_git_metadata(
            session,
            repository_id=repo_id,
            file_path="src/main.py",
            commit_count_total=50,
            commit_count_90d=10,
            commit_count_30d=3,
            primary_owner_name="Alice",
            primary_owner_email="alice@example.com",
            primary_owner_commit_pct=0.6,
            top_authors_json=json.dumps([{"name": "Alice", "commits": 30}]),
            significant_commits_json=json.dumps([{"sha": "abc", "message": "init"}]),
            co_change_partners_json=json.dumps(
                [{"file_path": "src/utils.py", "co_change_count": 5, "frequency": 5}]
            ),
            is_hotspot=True,
            is_stable=False,
            churn_percentile=0.85,
            age_days=365,
            change_entropy=1.5,
            change_entropy_pct=0.9,
            prior_defect_count=4,
            bug_magnet=True,
            last_fix_at=_LAST_FIX_AT,
            temporal_hotspot_score=12.3,
            commit_count_capped=True,
            original_path="src/old_main.py",
            fix_symbol_counts_json=json.dumps({"src/main.py::run": 3}),
            primary_owner_line_pct=0.45,
        )
        await crud.upsert_git_metadata(
            session,
            repository_id=repo_id,
            file_path="src/utils.py",
            commit_count_total=20,
            commit_count_90d=0,
            commit_count_30d=0,
            primary_owner_name="Bob",
            primary_owner_email="bob@example.com",
            primary_owner_commit_pct=0.9,
            is_hotspot=False,
            is_stable=True,
            churn_percentile=0.2,
            age_days=200,
        )


@pytest.mark.asyncio
async def test_get_git_metadata(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(
        f"/api/repos/{repo['id']}/git-metadata",
        params={"file_path": "src/main.py"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["file_path"] == "src/main.py"
    assert data["commit_count_total"] == 50
    assert data["is_hotspot"] is True
    assert data["primary_owner_name"] == "Alice"
    # Newly surfaced change-complexity + defect-history signals.
    assert data["change_entropy"] == 1.5
    assert data["change_entropy_pct"] == 90.0  # normalized 0-1 -> 0-100
    assert data["prior_defect_count"] == 4
    assert data["temporal_hotspot_score"] == 12.3
    assert data["commit_count_capped"] is True
    assert data["original_path"] == "src/old_main.py"


@pytest.mark.asyncio
async def test_file_detail_carries_symbol_fix_counts(client: AsyncClient, app) -> None:
    """The file page answers "which symbol keeps breaking" without a second call.

    The map is joined onto the file-detail git block rather than onto
    HotspotResponse, so the hotspots list is not made to carry a per-symbol
    dict on every row.
    """
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/files/src/main.py")
    assert resp.status_code == 200, resp.text
    git = resp.json()["git"]
    assert git["fix_symbol_counts"] == {"src/main.py::run": 3}
    # The blame line share rides beside the commit share, never in its place.
    assert git["primary_owner_line_pct"] == 0.45
    assert git["primary_owner_commit_pct"] == 0.6

    # A file the rollup never touched reports an empty map, not a missing key,
    # so a consumer can index into it unconditionally.
    resp = await client.get(f"/api/repos/{repo['id']}/files/src/utils.py")
    assert resp.status_code == 200
    assert resp.json()["git"]["fix_symbol_counts"] == {}
    assert resp.json()["git"]["primary_owner_line_pct"] is None


@pytest.mark.asyncio
async def test_get_git_metadata_not_found(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get(
        f"/api/repos/{repo['id']}/git-metadata",
        params={"file_path": "nonexistent.py"},
    )
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_get_hotspots(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/hotspots")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 1  # Only main.py is a hotspot
    assert payload["has_more"] is False
    data = payload["items"]
    assert len(data) == 1
    assert data[0]["file_path"] == "src/main.py"
    assert data[0]["is_hotspot"] is True
    assert data[0]["change_entropy_pct"] == 90.0
    assert data[0]["prior_defect_count"] == 4
    assert data[0]["original_path"] == "src/old_main.py"
    # The magnet flag rides with its timestamp: consumers must be able to put
    # an age beside it, or they drop the flag rather than show it unanchored.
    assert data[0]["bug_magnet"] is True
    assert data[0]["last_fix_at"].startswith("2026-03-01T12:00:00")


@pytest.mark.asyncio
async def test_hotspots_omit_fix_flag_when_never_fixed(client: AsyncClient, app) -> None:
    """A file with no counted fixes reports the flag off and no timestamp."""
    repo = await create_test_repo(client)
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_git_metadata(
            session,
            repository_id=repo["id"],
            file_path="src/clean.py",
            commit_count_total=30,
            commit_count_90d=9,
            commit_count_30d=2,
            is_hotspot=True,
            is_stable=False,
            churn_percentile=0.8,
            age_days=100,
        )

    resp = await client.get(f"/api/repos/{repo['id']}/hotspots")
    assert resp.status_code == 200
    row = resp.json()["items"][0]
    assert row["prior_defect_count"] == 0
    assert row["bug_magnet"] is False
    assert row["last_fix_at"] is None


@pytest.mark.asyncio
async def test_get_ownership(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/ownership")
    assert resp.status_code == 200
    payload = resp.json()
    data = payload["items"]
    assert payload["total"] == len(data)
    assert len(data) >= 1
    # Both files are under "src" module
    src_entry = next((e for e in data if e["module_path"] == "src"), None)
    assert src_entry is not None
    assert src_entry["file_count"] == 2


@pytest.mark.asyncio
async def test_get_co_changes(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(
        f"/api/repos/{repo['id']}/co-changes",
        params={"file_path": "src/main.py", "min_count": 3},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["file_path"] == "src/main.py"
    assert len(data["co_change_partners"]) == 1
    assert data["co_change_partners"][0]["file_path"] == "src/utils.py"


async def _insert_git_commits(session_factory, repo_id: str) -> None:
    """Insert a small spread of commits with distinct risk scores."""
    from datetime import UTC, datetime

    def _row(sha: str, risk: float, ts: int, **over) -> dict:
        base = {
            "sha": sha,
            "author_name": "Ann",
            "author_email": "ann@example.com",
            "committed_at": datetime.fromtimestamp(ts, tz=UTC),
            "subject": f"commit {sha}",
            "lines_added": 40,
            "lines_deleted": 5,
            "files_changed": 4,
            "dirs_changed": 2,
            "subsystems_changed": 1,
            "entropy": 1.2,
            "is_fix": False,
            "author_experience": 3,
            "change_risk_score": risk,
            "change_risk_level": "high" if risk >= 7 else "moderate" if risk >= 4 else "low",
        }
        base.update(over)
        return base

    async with get_session(session_factory) as session:
        await crud.upsert_git_commits_bulk(
            session,
            repo_id,
            [
                _row("aaaaaaaa11", 2.0, 3000),
                _row("bbbbbbbb22", 8.5, 1000),
                _row("cccccccc33", 5.0, 2000),
            ],
        )


@pytest.mark.asyncio
async def test_get_commits_sorted_by_risk(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"sort": "risk"})
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["total"] == 3
    items = payload["items"]
    # Risk-descending review-priority order.
    assert [c["short_sha"] for c in items] == ["bbbbbbbb", "cccccccc", "aaaaaaaa"]
    assert items[0]["change_risk_score"] == 8.5


async def _insert_scored(session_factory, repo_id: str, scores: list[float]) -> list[str]:
    """One commit per score, oldest first; returns their shas in that order."""
    from datetime import UTC, datetime

    shas = [f"{i:02d}" * 5 for i in range(len(scores))]
    rows = [
        {
            "sha": sha,
            "author_name": "Ann",
            "author_email": "ann@example.com",
            "committed_at": datetime.fromtimestamp(1000 * (i + 1), tz=UTC),
            "subject": f"commit {i}",
            "change_risk_score": score,
            "change_risk_level": "low",
        }
        for i, (sha, score) in enumerate(zip(shas, scores, strict=True))
    ]
    async with get_session(session_factory) as session:
        await crud.upsert_git_commits_bulk(session, repo_id, rows)
    return shas


@pytest.mark.asyncio
async def test_a_commit_ranks_against_earlier_commits_only(client: AsyncClient, app) -> None:
    """A later, larger commit does not move an earlier commit's rank."""
    repo = await create_test_repo(client)
    scores = [float(i) for i in range(1, 10)]
    shas = await _insert_scored(app.state.session_factory, repo["id"], scores)

    async def _rank(sha: str) -> tuple[float | None, str | None]:
        data = (await client.get(f"/api/repos/{repo['id']}/commits/{sha}")).json()
        return data["risk_percentile"], data["review_priority"]

    # The ninth commit is the first with eight before it, and tops them.
    assert await _rank(shas[8]) == (100.0, "high")
    # Too few commits before the first eight to rank them, as for a live change.
    assert await _rank(shas[7]) == (None, None)

    await _insert_scored(app.state.session_factory, repo["id"], [*scores, 50.0])
    assert await _rank(shas[8]) == (100.0, "high")


@pytest.mark.asyncio
async def test_the_high_band_filters_the_repository_not_the_page(client: AsyncClient, app) -> None:
    """The filter keeps the commits whose own rank is high, across the repository."""
    repo = await create_test_repo(client)
    # Eight to rank against, then 9.0 (high), 0.5 (low) and 10.0 (high again).
    scores = [float(i) for i in range(1, 9)] + [9.0, 0.5, 10.0]
    shas = await _insert_scored(app.state.session_factory, repo["id"], scores)

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"kind": "high", "limit": 1})
    assert resp.status_code == 200
    payload = resp.json()

    assert payload["total"] == 2
    assert payload["items"][0]["sha"] == shas[10]
    assert all(c["review_priority"] == "high" for c in payload["items"])
    stats = (await client.get(f"/api/repos/{repo['id']}/commits/stats")).json()
    assert stats["high_priority_count"] == payload["total"]


@pytest.mark.asyncio
async def test_the_fixes_filter_counts_the_whole_repository(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_git_commits_bulk(
            session,
            repo["id"],
            [
                {
                    "sha": "ffffffff44",
                    "author_name": "Ann",
                    "author_email": "ann@example.com",
                    "committed_at": datetime.fromtimestamp(4000, tz=UTC),
                    "subject": "fix: a real one",
                    "lines_added": 3,
                    "lines_deleted": 1,
                    "files_changed": 1,
                    "dirs_changed": 1,
                    "subsystems_changed": 1,
                    "entropy": 0.1,
                    "is_fix": True,
                    "author_experience": 3,
                    "change_risk_score": 1.0,
                    "change_risk_level": "low",
                }
            ],
        )

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"kind": "fixes"})
    assert resp.status_code == 200
    payload = resp.json()

    assert payload["total"] == 1
    assert [c["short_sha"] for c in payload["items"]] == ["ffffffff"]


@pytest.mark.asyncio
async def test_an_unknown_kind_is_rejected_rather_than_ignored(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"kind": "spicy"})

    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_the_feed_defaults_to_recency(client: AsyncClient, app) -> None:
    """Risk order shows only the top tercile, so it is no longer the default."""
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits")

    assert [c["short_sha"] for c in resp.json()["items"]] == [
        "aaaaaaaa",
        "cccccccc",
        "bbbbbbbb",
    ]


@pytest.mark.asyncio
async def test_get_commits_sorted_by_date(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"sort": "date"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert [c["short_sha"] for c in items] == ["aaaaaaaa", "cccccccc", "bbbbbbbb"]


@pytest.mark.asyncio
async def test_get_commit_detail_has_drivers(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")
    assert resp.status_code == 200
    data = resp.json()
    assert data["sha"] == "bbbbbbbb22"
    assert data["author_experience"] == 3
    # Re-scoring the stored features reproduces the persisted score exactly.
    assert data["change_risk_score"] == 8.5
    # The reportable drivers only: nf/nd/ns still enter the score, but their
    # fitted signs are collinearity with diff size, so they explain nothing.
    feats = {d["feature"] for d in data["drivers"]}
    assert feats == {"la", "ld", "entropy", "exp"}


@pytest.mark.asyncio
async def test_commit_detail_names_the_files_without_a_checkout(
    client: AsyncClient, app
) -> None:
    """Stored at index time, so hosted answers this too."""
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    await _insert_git_metadata(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        await crud.upsert_git_commit_files_bulk(
            session,
            repo["id"],
            [
                {
                    "sha": "bbbbbbbb22",
                    "file_path": "src/main.py",
                    "lines_added": 30,
                    "lines_deleted": 4,
                },
                {
                    "sha": "bbbbbbbb22",
                    "file_path": "gone.py",
                    "lines_added": 1,
                    "lines_deleted": 1,
                },
            ],
        )

    resp = await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")

    assert resp.status_code == 200
    files = resp.json()["files"]
    # Biggest churn first.
    assert [f["path"] for f in files] == ["src/main.py", "gone.py"]
    assert files[0]["lines_added"] == 30
    # Joined from the per-file git rollup.
    assert files[0]["prior_fixes"] == 4
    # An untracked path reports unknown, which is not zero.
    assert files[1]["prior_fixes"] is None


@pytest.mark.asyncio
async def test_commit_detail_is_empty_of_files_on_an_older_index(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")

    assert resp.status_code == 200
    assert resp.json()["files"] == []


@pytest.mark.asyncio
async def test_commit_detail_reports_what_the_commit_did_to_health(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        stored = await crud.get_repository(session, repo["id"])
        await crud.upsert_commit_health_bulk(
            session,
            repo["id"],
            [
                {
                    **current_fingerprint(stored.local_path),
                    "sha": "bbbbbbbb22",
                    "status": "partial",
                    "introduced_count": 2,
                    "worsened_count": 1,
                    "resolved_count": 4,
                    "files_analyzed": 3,
                    "files_skipped": 1,
                    "findings_stored": 1,
                }
            ],
            [
                {
                    "sha": "bbbbbbbb22",
                    "change_finding_id": "f0",
                    "position": 0,
                    "change_kind": "worsened",
                    "dimension": "defect",
                    "biomarker_type": "complex_method",
                    "severity": "critical",
                    "severity_before": "high",
                    "file_path": "src/main.py",
                    "symbol": "run",
                    "line_start": 12,
                    "line_end": 60,
                    "attribution_basis": "added_lines",
                    "reason": "run has cyclomatic complexity 26",
                }
            ],
        )

    resp = await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")

    assert resp.status_code == 200
    health = resp.json()["health"]
    assert health["status"] == "partial"
    assert (health["introduced_count"], health["worsened_count"]) == (2, 1)
    assert health["resolved_count"] == 4
    # One finding stored against three counted: the cap, reported honestly.
    (finding,) = health["findings"]
    assert finding["severity_before"] == "high"
    assert finding["path"] == "src/main.py"
    assert finding["attribution_basis"] == "added_lines"
    assert (health["improved_count"], health["moved_count"]) == (0, 0)
    assert finding["moved_from"] is None


@pytest.mark.asyncio
async def test_commit_detail_names_where_a_moved_finding_came_from(
    client: AsyncClient, app
) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    async with get_session(app.state.session_factory) as session:
        stored = await crud.get_repository(session, repo["id"])
        await crud.upsert_commit_health_bulk(
            session,
            repo["id"],
            [
                {
                    **current_fingerprint(stored.local_path),
                    "sha": "bbbbbbbb22",
                    "status": "available",
                    "worsened_count": 1,
                    "improved_count": 2,
                    "moved_count": 7,
                    "findings_stored": 1,
                }
            ],
            [
                {
                    "sha": "bbbbbbbb22",
                    "change_finding_id": "f0",
                    "position": 0,
                    "change_kind": "worsened",
                    "dimension": "defect",
                    "biomarker_type": "complex_method",
                    "severity": "critical",
                    "file_path": "src/pkg/run.py",
                    "symbol": "run",
                    "attribution_basis": "moved",
                    "reason": "run has cyclomatic complexity 26",
                    "moved_from_path": "src/main.py",
                    "moved_from_symbol": "run",
                }
            ],
        )

    health = (await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")).json()["health"]

    assert (health["improved_count"], health["moved_count"]) == (2, 7)
    assert health["findings"][0]["moved_from"] == {"path": "src/main.py", "symbol": "run"}


@pytest.mark.asyncio
async def test_an_unscanned_commit_has_no_health_block(client: AsyncClient, app) -> None:
    """Absent, not empty — "not analysed" is not "changed nothing"."""
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits/bbbbbbbb")

    assert resp.status_code == 200
    assert resp.json()["health"] is None


@pytest.mark.asyncio
async def test_get_commit_not_found(client: AsyncClient) -> None:
    repo = await create_test_repo(client)
    resp = await client.get(f"/api/repos/{repo['id']}/commits/deadbeef")
    assert resp.status_code == 404


async def _insert_agent_commit(session_factory, repo_id: str) -> None:
    from datetime import UTC, datetime

    async with get_session(session_factory) as session:
        await crud.upsert_git_commits_bulk(
            session,
            repo_id,
            [
                {
                    "sha": "dddddddd44",
                    "author_name": "claude",
                    "author_email": "bot@example.com",
                    "committed_at": datetime.fromtimestamp(4000, tz=UTC),
                    "subject": "agent commit",
                    "lines_added": 10,
                    "lines_deleted": 2,
                    "files_changed": 1,
                    "dirs_changed": 1,
                    "subsystems_changed": 1,
                    "entropy": 0.5,
                    "is_fix": False,
                    "author_experience": 1,
                    "change_risk_score": 3.0,
                    "change_risk_level": "low",
                    "agent_name": "claude-code",
                    "agent_autonomy_tier": 2,
                    "agent_channel": "git_footer",
                    "agent_confidence": "high",
                }
            ],
        )


@pytest.mark.asyncio
async def test_commits_carry_agent_provenance_and_top_driver(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    await _insert_agent_commit(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"sort": "date"})
    assert resp.status_code == 200
    items = resp.json()["items"]
    assert items[0]["sha"] == "dddddddd44"
    assert items[0]["agent_name"] == "claude-code"
    assert items[0]["agent_autonomy_tier"] == 2
    assert items[0]["agent_confidence"] == "high"
    assert items[0]["author_experience"] == 1
    # Human rows carry no agent attribution but do carry a top driver.
    human = items[-1]
    assert human["agent_name"] is None
    assert isinstance(human["top_driver"], str) and human["top_driver"]

    detail = await client.get(f"/api/repos/{repo['id']}/commits/dddddddd")
    assert detail.status_code == 200
    assert detail.json()["agent_channel"] == "git_footer"


@pytest.mark.asyncio
async def test_commits_carry_the_author_total_behind_the_new_contributor_badge(
    client: AsyncClient, app
) -> None:
    """The badge keys on this, not on ``author_experience``.

    Experience is a running count, so it is near zero for everyone at the old
    edge of the indexed window; a total does not move with a commit's position
    in it. Ann's three commits must all report 3, including her earliest.
    """
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    await _insert_agent_commit(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits", params={"sort": "date"})
    assert resp.status_code == 200
    items = {c["short_sha"]: c for c in resp.json()["items"]}

    assert items["aaaaaaaa"]["author_commit_count"] == 3
    assert items["bbbbbbbb"]["author_commit_count"] == 3
    assert items["cccccccc"]["author_commit_count"] == 3
    # A different author with a single commit is the genuine new contributor.
    assert items["dddddddd"]["author_commit_count"] == 1

    detail = await client.get(f"/api/repos/{repo['id']}/commits/aaaaaaaa")
    assert detail.status_code == 200
    assert detail.json()["author_commit_count"] == 3


@pytest.mark.asyncio
async def test_commits_authorship_filter(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    await _insert_agent_commit(app.state.session_factory, repo["id"])

    agents = await client.get(f"/api/repos/{repo['id']}/commits", params={"authorship": "agent"})
    assert agents.status_code == 200
    assert agents.json()["total"] == 1
    assert agents.json()["items"][0]["agent_name"] == "claude-code"

    # No commit carries a human attestation: unmarked commits are unknown, never human.
    humans = await client.get(f"/api/repos/{repo['id']}/commits", params={"authorship": "human"})
    assert humans.json()["total"] == 0
    unknown = await client.get(
        f"/api/repos/{repo['id']}/commits", params={"authorship": "unknown"}
    )
    assert unknown.json()["total"] == 3
    assert all(c["attribution"] == "unknown" for c in unknown.json()["items"])


@pytest.mark.asyncio
async def test_commit_stats_risk_histogram(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits/stats")
    assert resp.status_code == 200
    data = resp.json()

    hist = data["risk_histogram"]
    assert len(hist) == 20  # 0.5-wide bins across the 0-10 score axis
    assert sum(b["count"] for b in hist) == 3
    # Fixture scores 2.0 / 5.0 / 8.5 land in their own bins, nowhere else.
    filled = {b["start"]: b["count"] for b in hist if b["count"]}
    assert filled == {2.0: 1, 5.0: 1, 8.5: 1}

    # The cuts must sit inside the distribution and keep their order, so the
    # chart's dashed lines land where the priority pills change.
    assert data["moderate_cut"] < data["high_cut"]
    assert 2.0 <= data["moderate_cut"] <= 8.5


@pytest.mark.asyncio
async def test_commit_stats_histogram_empty_without_scores(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)

    resp = await client.get(f"/api/repos/{repo['id']}/commits/stats")
    assert resp.status_code == 200
    data = resp.json()
    assert data["risk_histogram"] == []
    assert data["moderate_cut"] is None
    assert data["high_cut"] is None


@pytest.mark.asyncio
async def test_agent_trend(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_commits(app.state.session_factory, repo["id"])
    await _insert_agent_commit(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/commits/agent-trend")
    assert resp.status_code == 200
    data = resp.json()
    assert data["enabled"] is True
    assert data["total_commits"] == 4
    assert data["agent_commits"] == 1
    assert data["unknown_commits"] == 3
    assert data["human_attested_commits"] == 0
    # 1 of 4 commits has a known source: below the floor, so no share is shown.
    assert data["coverage_pct"] == 25.0
    assert data["agent_pct_of_covered"] is None
    assert data["suppressed_reason"] == "coverage_below_floor"
    assert data["agent_names"] == [{"name": "claude-code", "count": 1}]
    # All four fixture commits share the epoch-1970 month bucket.
    assert len(data["buckets"]) == 1
    bucket = data["buckets"][0]
    assert bucket["total_commits"] == 4
    assert bucket["tier_counts"] == {"2": 1}


@pytest.mark.asyncio
async def test_get_git_summary(client: AsyncClient, app) -> None:
    repo = await create_test_repo(client)
    await _insert_git_metadata(app.state.session_factory, repo["id"])

    resp = await client.get(f"/api/repos/{repo['id']}/git-summary")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total_files"] == 2
    assert data["hotspot_count"] == 1
    assert data["stable_count"] == 1
    assert len(data["top_owners"]) == 2
