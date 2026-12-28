"""Pure section builders of ``services/overview_payload``."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from repowise.core.entries.model import CLI, PROGRAM, ROUTE, Entry, EntryList
from repowise.core.entries.store import save_entries
from repowise.core.persistence import upsert_repository
from repowise.core.persistence.models import Page
from repowise.server.services.overview_payload import (
    count_silos,
    defect_accuracy,
    first_starts,
    how_it_works,
    snapshot_history,
    sync_times,
)

_T0 = datetime(2026, 9, 1, tzinfo=UTC)
_T1 = datetime(2026, 9, 2, tzinfo=UTC)
_T2 = datetime(2026, 9, 3, tzinfo=UTC)


def test_count_silos_needs_one_owner_over_80_percent_of_files() -> None:
    rows = [("a/x.py", "ann")] * 5 + [("b/x.py", "ann"), ("b/y.py", "bob"), ("c/z.py", None)]
    assert count_silos(rows) == 1


def _job(status: str, mode: str | None, finished_at=None, **kw):
    config = "{}" if mode is None else f'{{"mode": "{mode}"}}'
    return SimpleNamespace(
        id=kw.get("id", "j"),
        status=status,
        config_json=config,
        finished_at=finished_at,
        model_name=kw.get("model_name"),
    )


def test_sync_times_splits_resync_from_sync_and_finds_active_job() -> None:
    jobs = [
        _job("running", None, id="active"),
        _job("completed", "full_resync", _T2),
        _job("completed", "incremental", _T1, model_name="m1"),
    ]
    assert sync_times(jobs, None) == {
        "last_sync_at": _T1.isoformat(),
        "last_resync_at": _T2.isoformat(),
        "last_sync_model": "m1",
        "active_job_id": "active",
    }


def test_sync_times_falls_back_to_repo_updated_at_only_after_resync() -> None:
    resync = [_job("completed", "full_resync", _T1)]
    assert sync_times(resync, _T2)["last_sync_at"] == _T2.isoformat()
    assert sync_times(resync, _T0)["last_sync_at"] is None
    assert sync_times([], _T0)["last_sync_at"] == _T0.isoformat()


def test_sync_times_reports_the_later_of_the_sync_job_and_the_row_stamp() -> None:
    # A CLI sync after the last server job: the stamp is the last sync, and the
    # job's model does not describe it.
    newer_cli = sync_times([_job("completed", "incremental", _T0, model_name="m1")], _T2)
    assert newer_cli["last_sync_at"] == _T2.isoformat()
    assert newer_cli["last_sync_model"] is None

    # A server job after the stamp (a job stamps the row before it finishes).
    newer_job = sync_times([_job("completed", "incremental", _T2, model_name="m1")], _T1)
    assert newer_job["last_sync_at"] == _T2.isoformat()
    assert newer_job["last_sync_model"] == "m1"


def test_sync_times_compares_a_naive_row_stamp_as_utc() -> None:
    naive_stamp = datetime(2026, 9, 3)
    jobs = [_job("completed", "incremental", _T1)]
    assert sync_times(jobs, naive_stamp)["last_sync_at"] == naive_stamp.isoformat()


def test_defect_accuracy_survives_a_malformed_details_blob() -> None:
    metric = SimpleNamespace(file_path="a.py", score=3.0, nloc=10, has_test_file=False, module="a")
    bad = SimpleNamespace(
        file_path="a.py", biomarker_type="prior_defect", details_json="{not json", health_impact=1.0
    )
    # Must not raise; the panel is best-effort.
    defect_accuracy([metric], [bad])


def test_snapshot_history_rounds_and_keeps_missing_hotspot_none() -> None:
    snap = SimpleNamespace(
        recent=[
            SimpleNamespace(
                taken_at=None, average_health=7.456, hotspot_health=None, analyzer_version=49
            )
        ]
    )
    # Each point names the scoring that wrote it, so a move across a scoring
    # change is not read as news.
    assert snapshot_history(snap) == [
        {"taken_at": None, "average_health": 7.46, "hotspot_health": None, "analyzer_version": 49}
    ]


def test_snapshot_history_draws_one_point_per_day() -> None:
    """Two indexes on one day are one point of the sparkline: the later one."""

    def at(day: int, hour: int, avg: float) -> SimpleNamespace:
        return SimpleNamespace(
            taken_at=datetime(2026, 11, day, hour, tzinfo=UTC),
            average_health=avg,
            hotspot_health=None,
            analyzer_version=49,
        )

    snap = SimpleNamespace(recent=[at(22, 9, 8.0), at(23, 9, 8.8), at(23, 18, 8.6)])

    assert [(p["taken_at"][:10], p["average_health"]) for p in snapshot_history(snap)] == [
        ("2026-11-22", 8.0),
        ("2026-11-23", 8.6),
    ]


def test_snapshot_history_counts_days_not_runs() -> None:
    """Many runs on the newest day do not push older days off the sparkline."""
    from repowise.server.services.overview_payload import HEALTH_HISTORY_POINTS

    days = [
        SimpleNamespace(
            taken_at=datetime(2026, 10, d, tzinfo=UTC),
            average_health=7.0,
            hotspot_health=None,
            analyzer_version=49,
        )
        for d in range(1, HEALTH_HISTORY_POINTS + 2)
    ]
    reruns = [
        SimpleNamespace(
            taken_at=datetime(2026, 10, 31, h, tzinfo=UTC),
            average_health=8.0,
            hotspot_health=None,
            analyzer_version=49,
        )
        for h in range(20)
    ]

    history = snapshot_history(SimpleNamespace(recent=days + reruns))

    assert len(history) == HEALTH_HISTORY_POINTS
    assert history[-1]["taken_at"].startswith("2026-10-31T19")


def test_first_starts_counts_the_two_largest_kinds_in_reading_order() -> None:
    routes = [Entry(f"a.py::r{i}", ROUTE, f"GET /{i}") for i in range(5)]
    commands = (Entry("c.py::go", CLI, "app go"),)
    # The stored list is cut, the counts are not.
    listed = EntryList((*routes, *commands), {ROUTE: 6000, PROGRAM: 14, CLI: 1})
    assert first_starts(listed) == {
        "programs": [],
        "kinds": [{"kind": PROGRAM, "count": 14}, {"kind": ROUTE, "count": 6000}],
    }


@pytest.mark.parametrize(
    ("names", "said"),
    [("abc", ["a", "b", "c"]), ("abcd", []), ("aa", [])],
)
def test_first_starts_names_up_to_three_programs(names: str, said: list[str]) -> None:
    programs = tuple(Entry(f"{i}.py", PROGRAM, n) for i, n in enumerate(names))
    found = first_starts(EntryList(programs, {PROGRAM: len(names)}))
    assert found == {"programs": said, "kinds": [{"kind": PROGRAM, "count": len(names)}]}


def test_first_starts_claims_nothing_without_entries() -> None:
    assert first_starts(None) is None
    assert first_starts(EntryList()) is None


async def test_how_it_works_needs_the_page_and_tells_unknown_from_known(
    session,
) -> None:
    repo = await upsert_repository(session, name="r", local_path="/tmp/r")
    assert await how_it_works(session, repo.id) is None

    page_id = "onboarding:onboarding/how_it_works"
    page = Page(
        id=page_id,
        repository_id=repo.id,
        page_type="onboarding",
        title="How It Works",
        content="",
        target_path="onboarding/how_it_works",
        source_hash="h",
        model_name="template",
        provider_name="template",
        generation_level=0,
        confidence=1.0,
        freshness_status="fresh",
        created_at=_T0,
        updated_at=_T0,
    )
    session.add(page)
    await session.commit()
    # An index from before the list was kept.
    assert await how_it_works(session, repo.id) == {"page_id": page_id, "starts": None}

    api = Entry("api.py", PROGRAM, "api", file="api.py")
    await save_entries(session, repo.id, EntryList((api,), {PROGRAM: 1}))
    found = await how_it_works(session, repo.id)
    assert found["starts"] == {
        "programs": ["api"],
        "kinds": [{"kind": PROGRAM, "count": 1}],
    }

    page.freshness_status = "tombstone"
    await session.commit()
    assert await how_it_works(session, repo.id) is None
