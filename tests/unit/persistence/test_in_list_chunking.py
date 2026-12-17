"""Every ``IN`` list built from repository-sized ids is read and deleted in pieces.

SQLite caps the bound parameters of one statement (999 before 3.32, 32,766
after). The engine here lowers that cap to 999, so each call below passes more
ids than one statement may bind and fails with "too many SQL variables" unless
the list is split.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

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
from repowise.core.persistence.crud.git import (
    prune_fix_events_for_missing_paths,
    prune_fix_events_for_shas,
)
from repowise.core.persistence.models import (
    DeadCodeFinding,
    DecisionRecord,
    FixEvent,
    GitMetadata,
    HealthFileMetric,
    HealthFinding,
    Page,
    WikiSymbol,
)
from repowise.core.pipeline.persist import mark_tombstone_pages
from repowise.core.pipeline.persist.sweeps import sweep_unyielded_module_pages
from repowise.core.pipeline.persist.tombstones import (
    retire_page_ids,
    tombstone_absent_file_pages,
)
from tests.unit.persistence.helpers import insert_repo, make_page_kwargs

_LIMIT = 999
_MANY = 1200


async def _set_cap(session, cap: int) -> None:
    # Through the session's own connection: a second checkout of the shared
    # in-memory connection would roll back the session's transaction.
    raw = await (await session.connection()).get_raw_connection()
    raw.driver_connection._conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, cap)


@pytest.fixture
async def session(async_session):
    await _set_cap(async_session, _LIMIT)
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
    metrics = await get_health_metrics(session, rid, file_paths=paths)
    assert [m.file_path for m in metrics] == [last, first]
    assert [m.file_path for m in await get_health_metrics(session, rid, file_paths=[first])] == [
        first
    ]
    production, _ = await shown_production_findings(session, rid, file_paths=paths)
    assert len(production) == 2


async def test_removing_many_absent_files(session, tmp_path) -> None:
    # Seeding writes thousands of rows in one insert, so the cap is lowered after.
    await _set_cap(session, 32766)
    rid = (await insert_repo(session)).id
    paths = _paths()
    (tmp_path / "kept.py").write_text("x = 1\n", encoding="utf-8")
    now = datetime.now(UTC)
    session.add_all(
        Page(
            **{
                **{k: v for k, v in make_page_kwargs(rid).items() if k != "page_id"},
                "id": f"file_page:{p}",
                "target_path": p,
                "created_at": now,
                "updated_at": now,
            }
        )
        for p in [*paths, "kept.py"]
    )
    session.add_all(
        WikiSymbol(
            repository_id=rid,
            file_path=p,
            symbol_id=f"{p}::f",
            name="f",
            qualified_name="f",
            kind="function",
        )
        for p in paths
    )
    session.add_all(
        FixEvent(repository_id=rid, fix_sha="f" * 40, file_path=p) for p in [*paths, "kept.py"]
    )
    session.add_all(GitMetadata(repository_id=rid, file_path=p) for p in paths)
    await session.commit()
    await _set_cap(session, _LIMIT)

    from repowise.core.pipeline.fix_rollups import apply_fix_rollups

    assert await apply_fix_rollups(session, rid) == _MANY

    marked = await tombstone_absent_file_pages(session, rid, tmp_path)
    assert len(marked) == _MANY
    assert (await session.execute(select(WikiSymbol))).first() is None

    assert await prune_fix_events_for_missing_paths(session, rid, {"kept.py"}) == _MANY

    import pathspec

    from repowise.core.pipeline.incremental.rescore import _load_git_meta

    _, excluded = await _load_git_meta(
        session, rid, tmp_path, [], pathspec.PathSpec.from_lines("gitwildmatch", ["src/"])
    )
    assert len(excluded) == _MANY
    assert (await session.execute(select(GitMetadata))).first() is None
