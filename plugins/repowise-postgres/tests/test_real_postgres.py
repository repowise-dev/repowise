"""Against a real Postgres with pg_stat_statements, when one is given.

Set ``REPOWISE_POSTGRES_TEST_URL`` to an administrator URL of a scratch
database that has the extension (the test runs statements there to count),
and ``REPOWISE_POSTGRES_TEST_STATS_URL`` to the read-only role's URL from the
README. Skipped otherwise, as in CI.
"""

from __future__ import annotations

import os
import time

import pytest
from repowise_postgres import MIN_WINDOW_HOURS, URL, StatementSource
from repowise_postgres.snapshot import connection_params, psycopg_connect

from repowise.core.evidence.sources import SourceRequest

ADMIN = os.environ.get("REPOWISE_POSTGRES_TEST_URL")
STATS = os.environ.get("REPOWISE_POSTGRES_TEST_STATS_URL")
pytestmark = pytest.mark.skipif(not (ADMIN and STATS), reason="no test database given")


def _sync(cursor=None):
    request = SourceRequest(
        repository_id="r1",
        cursor=cursor,
        settings={MIN_WINDOW_HOURS.key: 0},
        credentials={URL.key: STATS},
    )
    return list(StatementSource().fetch(request))


def _run(sql, times):
    import psycopg

    with psycopg.connect(ADMIN, autocommit=True) as conn:
        for i in range(times):
            conn.execute(sql, (i,))


def test_baseline_then_the_window_since():
    [first] = _sync()
    assert "baseline" in first.note
    time.sleep(0.05)
    _run("SELECT email FROM users WHERE id = %s", 25)
    [second] = _sync(first.next_cursor)
    assert second.note is None
    [users] = [e for e in second.entries if "FROM users" in (e.get("query") or "")]
    assert users["calls"] == 25
    assert users["query"] == "SELECT email FROM users WHERE id = $1"
    assert second.document["window"]["start"] == first.document["window"]["end"]


def test_the_connection_cannot_write():
    import psycopg

    with psycopg_connect(connection_params(STATS, False)) as conn:
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("CREATE TABLE repowise_should_not_exist (id int)")
        conn.rollback()
