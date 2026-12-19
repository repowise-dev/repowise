"""The counts a reader sees on more than one surface read one computation.

Hotspots: the Code Health list and Overview (``count_hotspots``), the
workspace dashboard and CLAUDE.md (``repo_stats``) and the ``init`` progress
line (``shown_hotspot_count``). Safe to remove and worth doing first: the repo
report's tiles against the Dead code summary and Fix first's own counts.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from repowise.core.analysis.health.scoring import hotspot_rows
from repowise.core.analysis.held_origins import shown_hotspot_count
from repowise.core.persistence.crud import get_health_metrics, get_hotspot_file_paths
from repowise.core.persistence.crud.analysis.dead_code import get_dead_code_summary
from repowise.core.persistence.crud.analysis.queue_counts import unit_counts
from repowise.core.persistence.database import init_db
from repowise.core.persistence.models import GitMetadata, HealthFileMetric
from repowise.core.report.first_look.collect import collect_first_look
from repowise.core.workspace.repo_stats import _hotspot_count
from repowise.server.services.hotspots import count_hotspots
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_first_look_collect import NOW, _seed

#: Scored hotspots of every kind, plus two with no health row whose path decides.
_SCORED = {
    "src/app.py": "production",
    "src/api.py": "production",
    "tests/test_app.py": "test",
    "vendor/lib.js": "vendored",
    "tools/gen.py": "tooling",
}
_UNSCORED = ("tests/test_fixture.py", "src/new_module.py")


@pytest.fixture
async def file_session(tmp_path):
    """A store on disk, so the workspace's raw-sqlite read sees it too."""
    db = tmp_path / "wiki.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db.as_posix()}")
    await init_db(engine)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as session:
        yield session, db
    await engine.dispose()


async def test_every_hotspot_count_is_the_lists_count(file_session) -> None:
    session, db = file_session
    rid = (await insert_repo(session)).id
    session.add_all(
        HealthFileMetric(
            repository_id=rid, file_path=p, code_origin=o, score=6.0, nloc=50, is_test=o == "test"
        )
        for p, o in _SCORED.items()
    )
    paths = [*_SCORED, *_UNSCORED, "src/calm.py"]
    session.add_all(
        GitMetadata(repository_id=rid, file_path=p, is_hotspot=p != "src/calm.py") for p in paths
    )
    await session.commit()

    listed = await count_hotspots(session, rid)
    with closing(sqlite3.connect(db)) as conn:
        workspace = _hotspot_count(conn.cursor())
    init_line = shown_hotspot_count({p: {"is_hotspot": p != "src/calm.py"} for p in paths}, _SCORED)

    # Production, tooling and the unscored production file; never tests or vendored code.
    assert listed == workspace == init_line == 4

    # The hotspot health KPI averages the same files, less the unscored one it
    # has no score for, so its caption's count names the files it averaged.
    averaged = hotspot_rows(
        await get_health_metrics(session, rid), await get_hotspot_file_paths(session, rid)
    )
    assert sorted(m.file_path for m in averaged) == ["src/api.py", "src/app.py", "tools/gen.py"]


async def test_report_tiles_quote_the_shared_counts(file_session) -> None:
    async_session, _db = file_session
    rid = await _seed(async_session)
    report = await collect_first_look(async_session, rid, now=NOW)

    dead = report.section("dead_code")
    summary = await get_dead_code_summary(async_session, rid)
    # "Safe to remove" is the Dead code page's deletion-ready count: the
    # check-first unreachable file listed beside it is not in it.
    assert dead.facts["safe"] == summary["safe_to_delete_count"] == 3
    assert dead.facts["safe_exports"] == dead.facts["safe"]

    health = report.section("health")
    items = await unit_counts(async_session, rid, "items")
    # "To do first" is Fix first's due count, the one `repowise health` and
    # get_health print; the lowest-health files listed beside it are context.
    assert health.facts["due"] == items.due
