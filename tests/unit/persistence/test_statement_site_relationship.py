"""A relationship's load site is stored with its relationship (migration 0160)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from repowise.core.evidence.statement_join import Columns, SiteRelationship, StatementSite
from repowise.core.persistence.crud import (
    list_statement_sites,
    relationship_loads,
    replace_statement_sites,
)
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config

REL = SiteRelationship(
    "src/models.py::Project::versions",
    (("src/views.py", 4),),
    ("src/views.py::f",),
    Columns(frozenset({"project_id"})),
    frozenset({"id", "project_id"}),
)
SITES = [
    StatementSite("src/app.py", 2, "sql", "table", "events", "insert", "sql", symbol_id="src/app.py::f"),
    StatementSite("src/models.py", 9, "sql", "table", "versions", "select", "lazy", relationship=REL),
]  # fmt: skip


async def test_a_relationship_site_round_trips_and_is_found_by_its_key(async_session) -> None:
    repo = await insert_repo(async_session)
    await replace_statement_sites(async_session, repo.id, SITES, "fp")
    assert await list_statement_sites(async_session, repo.id) == SITES
    loads = await relationship_loads(async_session, repo.id, {REL.key, "src/x.py::A::b"})
    assert list(loads) == [REL.key]
    assert (loads[REL.key].file_path, loads[REL.key].line) == ("src/models.py", 9)
    assert loads[REL.key].relationship == REL
    assert await relationship_loads(async_session, repo.id, set()) == {}


def _columns(db_path: Path) -> set[str]:
    conn = sqlite3.connect(db_path)
    try:
        return {row[1] for row in conn.execute('PRAGMA table_info("statement_sites")')}
    finally:
        conn.close()


def test_the_migration_adds_and_drops_the_column(tmp_path: Path) -> None:
    from alembic import command

    db_path = tmp_path / "wiki.db"
    config = _alembic_config(db_path)
    command.upgrade(config, "0160")
    assert "relationship_json" in _columns(db_path)
    command.downgrade(config, "0159")
    assert "relationship_json" not in _columns(db_path)
