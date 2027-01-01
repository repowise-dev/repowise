"""Profile spans follow both wait-share revisions, including early development schemas."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from tests.unit.persistence.test_function_blame_commit_shas_migration import _alembic_config


@pytest.mark.parametrize("early_profile", [False, True])
def test_profile_upgrade(tmp_path: Path, early_profile: bool) -> None:
    path = tmp_path / "wiki.db"
    config = _alembic_config(path)
    command.upgrade(config, "0170")
    with closing(sqlite3.connect(path)) as db:
        if early_profile:
            db.execute("ALTER TABLE evidence_runs ADD COLUMN profile_count INTEGER")
            db.execute("ALTER TABLE evidence_runs ADD COLUMN longest_profile_span FLOAT")
            command.stamp(config, "0171")
        command.upgrade(config, "0173")
        db.execute("SELECT wait_share FROM workload_hotness")
        db.execute("SELECT own_wait_share FROM symbol_hotness")
        db.execute("SELECT profile_count, longest_profile_span FROM evidence_runs")
        command.downgrade(config, "0172")
        columns = {r[1] for r in db.execute("PRAGMA table_info(evidence_runs)")}
        assert not columns.intersection({"profile_count", "longest_profile_span"})
        command.upgrade(config, "0173")
