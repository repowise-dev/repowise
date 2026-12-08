"""``crud.new_error_groups`` over a SQLite store holding several error runs."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from repowise.core.persistence.crud import new_error_groups
from repowise.core.persistence.models import EvidenceErrorGroup, EvidenceRun
from tests.unit.persistence.helpers import insert_repo

FN = "app/api.py::get_user"


def _run(
    repo_id: str, run_id: str, day: int, env: str = "production", measured_day: int | None = None
) -> EvidenceRun:
    return EvidenceRun(
        id=run_id,
        repository_id=repo_id,
        run_key=run_id,
        kind="error_event",
        format="repowise-evidence-v1",
        source="cli",
        workload_name="sentry:sentry.io/acme/api",
        workload_class="production",
        environment=env,
        unit="count",
        window_start=datetime(2026, 12, day, tzinfo=UTC),
        window_end=datetime(2026, 12, day + 1, tzinfo=UTC),
        measured_at=datetime(2026, 12, measured_day or day + 1, tzinfo=UTC),
    )


def _group(repo_id: str, run_id: str, key: str, **kw) -> EvidenceErrorGroup:
    base = {
        "run_id": run_id,
        "group_key": key,
        "repository_id": repo_id,
        "fingerprint": "f" * 64,
        "exc_type": "KeyError",
        "handled": False,
        "level": "error",
        "count": 9,
        "users": 3,
        "raised_symbol_id": FN,
        "raised_line": 12,
        "frames_json": json.dumps([{"symbol_id": FN, "reason": None, "depth": 0, "chain": 0}]),
    }
    base.update(kw)
    return EvidenceErrorGroup(**base)


async def _seed(session, rows) -> None:
    for row in rows:
        session.add(row)
        await session.flush()
    await session.commit()


async def test_no_error_run_reads_none(async_session):
    repo = await insert_repo(async_session)
    assert await new_error_groups(async_session, repo.id) is None


async def test_new_groups_per_workload_and_environment(async_session):
    repo = await insert_repo(async_session)
    r = repo.id
    await _seed(
        async_session,
        [
            # production: three runs; "old" was seen two runs back, "gone" only then.
            _run(r, "p1", 1),
            _run(r, "p2", 2),
            _run(r, "p3", 3),
            # staging: one run only, a baseline.
            _run(r, "s1", 3, env="staging"),
            _group(r, "p1", "sentry:old"),
            _group(r, "p1", "sentry:gone"),
            _group(r, "p3", "sentry:old"),
            _group(r, "p3", "sentry:new", users=5),
            _group(r, "p3", "sentry:new_small", count=2, users=1),
            _group(r, "p3", "sentry:new_handled", handled=True),
            # The same key in staging's only run: not new there, and staging
            # never makes production's groups recurring.
            _group(r, "s1", "sentry:new"),
            _group(r, "s1", "sentry:staging_only"),
        ],
    )
    found = await new_error_groups(async_session, r)
    assert [g["group_key"] for g in found["groups"]] == ["sentry:new"]
    assert found["groups"][0]["run_id"] == "p3"
    assert {run["run_id"] for run in found["runs"]} == {"p3", "s1"}

    # The rule is the fold's keywords.
    loose = await new_error_groups(async_session, r, unhandled_only=False, min_count=1)
    assert [g["group_key"] for g in loose["groups"]] == [
        "sentry:new",
        "sentry:new_handled",
        "sentry:new_small",
    ]


async def test_a_group_the_provider_saw_before_retention_is_not_new(async_session):
    repo = await insert_repo(async_session)
    r = repo.id
    await _seed(
        async_session,
        [
            _run(r, "p1", 4),
            _run(r, "p2", 5),
            _group(
                r,
                "p2",
                "sentry:recurring",
                first_seen=datetime(2026, 11, 1, tzinfo=UTC),
                seen_scope="lifetime",
            ),
            _group(
                r,
                "p2",
                "sentry:fresh",
                first_seen=datetime(2026, 12, 5, 6, tzinfo=UTC),
                seen_scope="lifetime",
            ),
        ],
    )
    found = await new_error_groups(async_session, r)
    assert [g["group_key"] for g in found["groups"]] == ["sentry:fresh"]


async def test_a_run_cut_at_the_group_cap_needs_a_provider_first_seen(async_session):
    repo = await insert_repo(async_session)
    r = repo.id
    cut = _run(r, "p1", 4)
    cut.skipped_json = '{"groups_truncated": 12}'
    await _seed(
        async_session,
        [
            cut,
            _run(r, "p2", 5),
            # May have been among the 12 cut from p1: says nothing about its life.
            _group(r, "p2", "sentry:maybe_cut"),
            _group(
                r,
                "p2",
                "sentry:fresh",
                first_seen=datetime(2026, 12, 5, 6, tzinfo=UTC),
                seen_scope="lifetime",
            ),
        ],
    )
    found = await new_error_groups(async_session, r)
    assert [g["group_key"] for g in found["groups"]] == ["sentry:fresh"]


async def test_the_latest_cut_run_start_bounds_overlapping_windows(async_session):
    repo = await insert_repo(async_session)
    r = repo.id
    # Cut at ingest (units_truncated); the later-measured run starts earlier.
    late_start = _run(r, "p1", 5)
    late_start.units_truncated = 3
    early_start = _run(r, "p2", 3, measured_day=8)
    early_start.units_truncated = 3

    def lifetime(key: str, day: int):
        return _group(
            r, "p3", key, first_seen=datetime(2026, 12, day, tzinfo=UTC), seen_scope="lifetime"
        )

    await _seed(
        async_session,
        [
            _run(r, "p0", 1),  # complete, so memory starts on Dec 1
            late_start,
            early_start,
            _run(r, "p3", 9),
            lifetime("d4", 4),
            lifetime("d5", 5),
        ],
    )
    found = await new_error_groups(async_session, r)
    # Dec 4 is before the Dec 5 cut run started: it may have been cut there.
    assert [g["group_key"] for g in found["groups"]] == ["d5"]
