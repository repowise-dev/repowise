"""The postgres source against a fake connection: what it sends, stores and refuses."""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from repowise_postgres import ALLOW_INSECURE, MIN_WINDOW_HOURS, ROLE, URL, StatementSource
from repowise_postgres.snapshot import connection_params

from repowise.core.evidence.format_v1 import parse_evidence
from repowise.core.evidence.sources import (
    SourceNotDue,
    SourceRefused,
    SourceRequest,
    SourceUnavailable,
    batch_v1,
    run_fetch,
)

SECRET = "s3cr3t-pw"
REMOTE = f"postgresql://repowise_stats:{SECRET}@db.example.com:5432/app"
LOCAL = f"postgresql://repowise_stats:{SECRET}@localhost:5432/app"

# userid, queryid, calls, total_ms, rows, query, stats_since, role
SELECT_USERS = (10, 123, 100, 50.0, 100, "SELECT * FROM users WHERE id = $1", None, "app")
SELECT_USERS_ADMIN = (11, 123, 10, 5.0, 10, "<insufficient privilege>", None, "admin")
UPDATE_LITERAL = (
    10,
    -5,
    4,
    8.0,
    4,
    "UPDATE t SET note = 'alice@example.com' WHERE n = 42",
    None,
    "app",
)


def _request(cursor=None, url=REMOTE, **settings):
    return SourceRequest(
        repository_id="r1", cursor=cursor, settings=settings, credentials={URL.key: url}
    )


def _statement_read(db):
    return next((sql, params) for sql, params in db.executed if "pg_stat_statements s" in sql)


def _fetch(db, request):
    return list(StatementSource(connect=db.connect).fetch(request))


def test_reads_only_with_selects_in_a_rolled_back_transaction(db):
    db.rows = [SELECT_USERS, UPDATE_LITERAL]
    _fetch(db, _request())
    for sql, _ in db.executed:
        assert sql.lstrip().split()[0].upper() in {"SELECT", "SET"}, sql
        assert "pg_stat_statements_reset" not in sql
    sets = [sql for sql, _ in db.executed if sql.startswith("SET")]
    assert sets == [
        "SET LOCAL statement_timeout = '30s'",
        "SET LOCAL lock_timeout = '5s'",
        "SET LOCAL search_path = pg_catalog",
    ]
    assert (db.rolled_back, db.committed, db.closed) == (1, 0, 1)


def test_first_sync_is_a_baseline_since_the_reset(db):
    db.rows = [SELECT_USERS, SELECT_USERS_ADMIN, UPDATE_LITERAL]
    [batch] = _fetch(db, _request())
    assert batch.kind == "statement_stats" and batch.commit is None
    assert batch.workload == "prod db" and batch.workload_class is None
    assert batch.document["window"] == {
        "start": "2026-11-01T00:00:00+00:00",
        "end": "2026-12-05T12:00:00+00:00",
    }
    assert "baseline" in batch.note and "2026-11-01 00:00 UTC" in batch.note
    by_fp = {e["statement_fp"]: e for e in batch.entries}
    # Two roles' rows of one statement add up; the readable text wins.
    users = by_fp["000000000000007b"]
    assert users["calls"] == 110 and users["total_ms"] == 55.0 and users["rows"] == 110
    assert users["mean_ms"] == 0.5 and users["query"] == "SELECT * FROM users WHERE id = $1"
    # queryid as two's complement, every literal masked.
    update = by_fp["fffffffffffffffb"]
    assert update["query"] == "UPDATE t SET note = ? WHERE n = ?"
    assert SECRET not in batch.next_cursor


def test_entries_read_as_a_v1_document(db):
    db.rows = [SELECT_USERS, UPDATE_LITERAL]
    [batch] = _fetch(db, _request())
    doc = parse_evidence(batch_v1(batch))
    assert doc.kind == "statement_stats" and len(doc.entries) == 2
    assert doc.window_start is not None and doc.window_end is not None


def test_later_sync_stores_the_difference_since_the_last(db):
    db.rows = [SELECT_USERS, UPDATE_LITERAL]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.rows = [
        (10, 123, 160, 80.0, 160, SELECT_USERS[5], None, "app"),  # 60 more calls
        UPDATE_LITERAL,  # did not run again: left out
        (10, 777, 3, 9.0, 3, "DELETE FROM jobs WHERE id = $1", None, "app"),  # new
    ]
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert second.note is None
    assert second.document["window"] == {
        "start": "2026-12-05T12:00:00+00:00",
        "end": "2026-12-06T12:00:00+00:00",
    }
    by_fp = {e["statement_fp"]: e for e in second.entries}
    assert set(by_fp) == {"000000000000007b", "0000000000000309"}
    assert (by_fp["000000000000007b"]["calls"], by_fp["000000000000007b"]["total_ms"]) == (60, 30.0)
    assert by_fp["0000000000000309"]["calls"] == 3


def test_a_statement_counted_again_after_eviction_keeps_its_new_counts(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.rows = [(10, 123, 7, 2.0, 7, SELECT_USERS[5], None, "app")]
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert second.entries[0]["calls"] == 7


def test_a_statement_restarted_in_the_window_keeps_its_new_counts(db):
    db.rows = [(10, 123, 100, 50.0, 100, SELECT_USERS[5], db.reset, "app")]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    restarted = db.at - timedelta(hours=1)
    db.rows = [(10, 123, 150, 70.0, 150, SELECT_USERS[5], restarted, "app")]
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert second.entries[0]["calls"] == 150


def test_a_reset_too_recent_waits_for_the_minimum_window(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.reset = db.at - timedelta(minutes=5)
    with pytest.raises(SourceNotDue, match="since the counters' reset") as raised:
        _fetch(db, _request(cursor=first.next_cursor))
    assert raised.value.due_at == db.reset + timedelta(hours=12)


def test_dropped_statements_in_the_window_are_named(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.dealloc = 3
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert "dropped statements 3 times" in second.note


def test_the_window_ends_after_the_counters_are_read(db):
    db.rows = [SELECT_USERS]
    _fetch(db, _request())
    sqls = [sql for sql, _ in db.executed]
    read = next(i for i, sql in enumerate(sqls) if "pg_stat_statements s" in sql)
    assert sqls.index("SELECT clock_timestamp()") > read


def test_another_cluster_on_the_same_socket_is_a_new_baseline(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.system_id = 42
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert "baseline" in second.note


def test_reset_between_syncs_starts_the_window_at_the_reset(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.reset = db.at - timedelta(hours=13)
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert second.document["window"]["start"] == db.reset.isoformat()
    assert "reset" in second.note and second.entries[0]["calls"] == 100


def test_too_soon_keeps_the_cursor_and_says_when(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=2)
    with pytest.raises(SourceNotDue, match="shorter than 12 hours") as raised:
        _fetch(db, _request(cursor=first.next_cursor))
    assert raised.value.due_at == first.measured_at + timedelta(hours=12)
    [later] = _fetch(db, _request(cursor=first.next_cursor, **{MIN_WINDOW_HOURS.key: 1}))
    assert later.note is None


def test_cursor_from_another_database_is_a_new_baseline(db):
    db.rows = [SELECT_USERS]
    [first] = _fetch(db, _request())
    db.at += timedelta(hours=24)
    db.server = "10.0.0.9:5432:16384"
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert "baseline" in second.note and second.entries[0]["calls"] == 100


def _packed(doc):
    import base64
    import json
    import zlib

    raw = zlib.compress(json.dumps(doc).encode())
    return "pgss1:" + base64.urlsafe_b64encode(raw).decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "pgss1:not-base64!",
        "other-cursor",
        _packed({"at": "2026-12-05T00:00:00+00:00", "db": "x", "c": []}),
        _packed({"at": "2026-12-05T00:00:00+00:00", "db": "x", "c": {"1:2": [1e999, 0, 0]}}),
        _packed({"at": "2026-12-05T00:00:00", "db": "x", "c": {}}),
    ],
)
def test_unreadable_cursor_is_a_new_baseline(db, cursor):
    db.rows = [SELECT_USERS]
    [batch] = _fetch(db, _request(cursor=cursor))
    assert "baseline" in batch.note


def test_a_changed_role_filter_is_a_new_baseline(db):
    db.rows = [SELECT_USERS, (11, 999, 5, 1.0, 5, "SELECT 1", None, "admin")]
    [first] = _fetch(db, _request(**{ROLE.key: "app"}))
    db.at += timedelta(hours=24)
    [second] = _fetch(db, _request(cursor=first.next_cursor))
    assert "baseline" in second.note


def test_role_setting_narrows_the_read(db):
    db.rows = [SELECT_USERS, (11, 999, 5, 1.0, 5, "SELECT 1", None, "admin")]
    [batch] = _fetch(db, _request(**{ROLE.key: "app"}))
    assert [e["statement_fp"] for e in batch.entries] == ["000000000000007b"]
    sql, params = _statement_read(db)
    assert "pg_get_userbyid(s.userid) = %s" in sql and params == ("app",)


def test_reads_top_level_statements_of_this_database_only(db):
    db.rows = [SELECT_USERS]
    _fetch(db, _request())
    sql = _statement_read(db)[0]
    assert "s.toplevel" in sql and "datname = current_database()" in sql


def test_older_postgres_columns(db):
    db.columns = ["userid", "dbid", "queryid", "query", "calls", "total_time", "rows"]
    db.reset, db.has_info = None, False
    db.rows = [SELECT_USERS]
    [batch] = _fetch(db, _request())
    sql = _statement_read(db)[0]
    assert "s.total_time" in sql and "toplevel" not in sql
    assert batch.document["window"]["start"] is None
    assert "since their last reset." in batch.note


def test_missing_extension_is_refused_with_the_fix(db):
    db.schema = None
    with pytest.raises(SourceRefused, match="CREATE EXTENSION pg_stat_statements"):
        _fetch(db, _request())


def test_every_statement_hidden_asks_for_the_role(db):
    db.rows = [(11, None, 10, 5.0, 10, "<insufficient privilege>", None, "admin")]
    with pytest.raises(SourceRefused, match="GRANT pg_read_all_stats TO repowise_stats"):
        _fetch(db, _request())


class _DriverError(Exception):
    def __init__(self, text, sqlstate=None):
        super().__init__(text)
        self.sqlstate = sqlstate


class OperationalError(_DriverError):
    """Named as psycopg names it, which is how the source tells a connection failure."""


@pytest.mark.parametrize(
    ("error", "expected", "text"),
    [
        (
            OperationalError(f"connection failed: FATAL: password authentication failed {REMOTE}"),
            SourceRefused,
            "refused the login",
        ),
        (
            _DriverError("permission denied for view pg_stat_statements", "42501"),
            SourceRefused,
            "pg_read_all_stats",
        ),
        (
            _DriverError("canceling statement due to statement timeout", "57014"),
            SourceUnavailable,
            "did not answer",
        ),
        (OperationalError("connection refused"), SourceUnavailable, "did not answer"),
        (
            OperationalError('connection failed: FATAL: database "ap" does not exist'),
            SourceRefused,
            "database name",
        ),
        (
            OperationalError("server does not support SSL, but SSL was required"),
            SourceRefused,
            "TLS",
        ),
    ],
)
def test_driver_errors_map_to_the_seam_and_hide_the_url(db, error, expected, text):
    db.fail_on, db.error = "FROM pg_extension", error
    with pytest.raises(expected, match=text) as caught:
        _fetch(db, _request())
    assert SECRET not in str(caught.value) and REMOTE not in str(caught.value)
    # Only a rejected password asks for new credentials.
    assert getattr(caught.value, "reauth", False) is ("password authentication" in str(error))


async def _never_store(batch):
    raise AssertionError("nothing to store")


def test_other_errors_fail_the_fetch_with_the_password_masked(db):
    db.fail_on, db.error = "FROM pg_extension", ValueError(f"odd reply near {SECRET}")
    source = StatementSource(connect=db.connect)
    outcome = asyncio.run(run_fetch(source, _request(), _never_store))
    assert outcome.status == "failed" and outcome.cursor is None
    assert SECRET not in outcome.error and "***" in outcome.error


def test_run_fetch_moves_the_cursor_and_carries_the_note(db):
    db.rows = [SELECT_USERS]
    stored = []

    async def store(batch):
        stored.append(batch)
        return {"stored": True}

    outcome = asyncio.run(run_fetch(StatementSource(connect=db.connect), _request(), store))
    assert outcome.status == "ok" and outcome.cursor == stored[0].next_cursor
    assert outcome.notes == [stored[0].note]


def test_remote_url_gets_tls_required(monkeypatch):
    monkeypatch.setenv("PGSSLMODE", "disable")
    monkeypatch.setenv("PGGSSENCMODE", "require")
    params = connection_params(REMOTE, False)
    assert (params["sslmode"], params["gssencmode"], params["require_tls"]) == (
        "require",
        "disable",
        True,
    )
    assert connection_params(REMOTE + "?sslmode=verify-full", False)["sslmode"] == "verify-full"


@pytest.mark.parametrize(
    ("variable", "value"),
    [("PGHOSTADDR", "203.0.113.7"), ("PGHOST", "db.example.com"), ("PGSERVICE", "prod")],
)
def test_a_remote_host_from_the_environment_needs_tls(monkeypatch, variable, value):
    for name in ("PGHOST", "PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, value)
    assert connection_params("postgresql:///app", False)["sslmode"] == "require"


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer"])
def test_remote_url_without_tls_is_refused_unless_allowed(mode):
    url = f"{REMOTE}?sslmode={mode}"
    with pytest.raises(SourceRefused, match="allow_insecure") as caught:
        connection_params(url, False)
    assert SECRET not in str(caught.value)
    assert "sslmode" not in connection_params(url, True)


@pytest.mark.parametrize(
    "url",
    [
        LOCAL,
        f"postgresql://u:{SECRET}@127.0.0.1/app?sslmode=disable",
        "postgresql:///app",
        "host=/var/run/postgresql dbname=app",
    ],
)
def test_local_url_is_left_as_written(url, monkeypatch):
    for name in ("PGHOST", "PGHOSTADDR", "PGSERVICE"):
        monkeypatch.delenv(name, raising=False)
    assert "sslmode" not in connection_params(url, False)


def test_mixed_hosts_need_tls():
    url = f"postgresql://u:{SECRET}@localhost:5432,db.example.com:5432/app"
    assert connection_params(url, False)["sslmode"] == "require"


def test_bad_url_is_refused_without_quoting_it():
    with pytest.raises(SourceRefused) as caught:
        connection_params(f"postgresql://u:{SECRET}@host/app?nosuchoption=1", False)
    assert SECRET not in str(caught.value)


def test_no_url_is_refused(db):
    with pytest.raises(SourceRefused, match="REPOWISE_PLUGIN_POSTGRES_URL"):
        _fetch(db, _request(url=None))


def test_insecure_setting_is_read(db):
    db.rows = [SELECT_USERS]
    _fetch(db, _request(url=REMOTE + "?sslmode=disable", **{ALLOW_INSECURE.key: True}))
    assert "sslmode" not in db.params[0] and "require_tls" not in db.params[0]
