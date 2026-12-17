"""Every ``IN`` list built from repository-sized ids is read and deleted in pieces.

SQLite caps the bound parameters of one statement (999 before 3.32, 32,766
after). The engine here lowers that cap to 999, so each call below passes more
ids than one statement may bind and fails with "too many SQL variables" unless
the list is split.
"""

from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import select

from repowise.core.persistence.batches import scalars_in
from repowise.core.persistence.crud.analysis import (
    get_dead_code_findings,
    get_health_findings,
    get_health_metrics,
)
from repowise.core.persistence.crud.analysis.dead_code import shown_production_findings
from repowise.core.persistence.crud.decision_repairs import _delete_decisions
from repowise.core.persistence.crud.git import prune_fix_events_for_shas
from repowise.core.persistence.models import (
    DeadCodeFinding,
    DecisionRecord,
    FixEvent,
    HealthFileMetric,
    HealthFinding,
    Page,
)
from repowise.core.pipeline.persist import mark_tombstone_pages
from repowise.core.pipeline.persist.sweeps import sweep_unyielded_module_pages
from repowise.core.pipeline.persist.tombstones import retire_page_ids
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs

_LIMIT = 999
_MANY = 1200


@pytest.fixture
async def session(async_engine, async_session):
    async with async_engine.connect() as conn:
        raw = await conn.get_raw_connection()
        raw.driver_connection._conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, _LIMIT)
    return async_session


def _paths(n: int = _MANY) -> list[str]:
    return [f"src/f{i}.py" for i in range(n)]


async def _page(session, repo_id: str, page_id: str, page_type: str, target: str) -> None:
    from repowise.core.persistence.crud import upsert_page

    await upsert_page(
        session,
        **make_page_kwargs(repo_id, page_id=page_id, page_type=page_type, target_path=target),
    )


async def test_the_cap_is_real(session) -> None:
    rid = (await insert_repo(session)).id
    with pytest.raises(Exception, match="too many SQL variables"):
        await session.execute(select(Page).where(Page.id.in_(_paths())))
    assert await scalars_in(session, select(Page), Page.id, _paths()) == []
    assert rid


async def test_tombstoning_many_deleted_files(session) -> None:
    rid = (await insert_repo(session)).id
    paths = _paths()
    await _page(session, rid, f"file_page:{paths[-1]}", "file_page", paths[-1])
    await session.commit()

    marked = await mark_tombstone_pages(session, rid, [(p, []) for p in paths])
    assert marked == [f"file_page:{paths[-1]}"]


async def test_retiring_and_sweeping_many_page_ids(session) -> None:
    rid = (await insert_repo(session)).id
    ids = [f"module_page:m{i}" for i in range(_MANY)]
    await _page(session, rid, ids[-1], "module_page", "m_last")
    await session.commit()

    assert await retire_page_ids(session, rid, ids) == [ids[-1]]
    swept = await sweep_unyielded_module_pages(
        session, rid, ids, {"a.py": "module_page:kept"}, ["module_page:kept"]
    )
    assert swept == []


async def test_deleting_many_decisions_and_fix_events(session) -> None:
    rid = (await insert_repo(session)).id
    record = DecisionRecord(repository_id=rid, title="Use Redis", status="proposed")
    session.add(record)
    session.add(FixEvent(repository_id=rid, fix_sha="f" * 40, file_path="a.py"))
    await session.commit()

    await _delete_decisions(session, [*(f"d{i}" for i in range(_MANY)), record.id])
    assert await session.get(DecisionRecord, record.id) is None

    shas = {f"{i:040x}" for i in range(_MANY)} | {"f" * 40}
    assert await prune_fix_events_for_shas(session, rid, shas) == 1


async def test_reading_findings_and_metrics_for_many_files(session) -> None:
    rid = (await insert_repo(session)).id
    paths = _paths()
    # Two files in different pieces, the stronger one in the later piece, so
    # the order and the cap have to hold across pieces.
    first, last = paths[0], paths[-1]
    session.add_all(
        [
            HealthFinding(
                repository_id=rid,
                file_path=first,
                biomarker_type="complex_method",
                severity="high",
                health_impact=1.0,
            ),
            HealthFinding(
                repository_id=rid,
                file_path=last,
                biomarker_type="complex_method",
                severity="high",
                health_impact=5.0,
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unused_export",
                file_path=first,
                symbol_name="a",
                confidence=0.5,
            ),
            DeadCodeFinding(
                repository_id=rid,
                kind="unused_export",
                file_path=last,
                symbol_name="b",
                confidence=0.9,
            ),
            HealthFileMetric(repository_id=rid, file_path=first, score=8.0),
            HealthFileMetric(repository_id=rid, file_path=last, score=3.0),
        ]
    )
    await session.commit()

    health = await get_health_findings(session, rid, file_paths=paths)
    assert [f.file_path for f in health] == [last, first]
    dead = await get_dead_code_findings(session, rid, file_paths=paths, limit=1)
    assert [f.file_path for f in dead] == [last]
    assert {m.file_path for m in await get_health_metrics(session, rid, file_paths=paths)} == {
        first,
        last,
    }
    await shown_production_findings(session, rid, file_paths=paths)
