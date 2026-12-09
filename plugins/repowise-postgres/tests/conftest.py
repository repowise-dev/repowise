"""A fake psycopg connection that answers the plugin's reads and records every statement."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

AT = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
RESET = datetime(2026, 11, 1, 0, 0, tzinfo=UTC)
COLUMNS = [
    "userid",
    "dbid",
    "toplevel",
    "queryid",
    "query",
    "calls",
    "total_exec_time",
    "rows",
    "stats_since",
]


class FakeCursor:
    def __init__(self, db: FakeDatabase) -> None:
        self.db = db
        self._result: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        self.db.executed.append((sql, params))
        if self.db.fail_on and self.db.fail_on in sql:
            raise self.db.error
        if "FROM pg_extension" in sql:
            self._result = [(self.db.schema,)] if self.db.schema else []
        elif sql.startswith("SELECT current_database()"):
            self._result = [("app", self.db.server)]
        elif "has_function_privilege" in sql:
            self._result = [(self.db.system_id is not None,)]
        elif "pg_control_system()" in sql:
            self._result = [(self.db.system_id,)]
        elif "clock_timestamp()" in sql:
            self._result = [(self.db.at,)]
        elif "FROM pg_attribute" in sql:
            self._result = [(c,) for c in self.db.columns]
        elif "to_regclass(%s) IS NOT NULL" in sql:
            self._result = [(self.db.reset is not None or self.db.has_info,)]
        elif "pg_stat_statements_info" in sql:
            self._result = [(self.db.reset, self.db.dealloc)]
        elif "FROM " in sql and "pg_stat_statements s" in sql:
            rows = self.db.rows
            if params:
                rows = [r for r in rows if r[-1] == params[0]]
            self._result = [r[:7] for r in rows]
        else:
            self._result = []

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._result[0] if self._result else None

    def fetchall(self) -> list[tuple[Any, ...]]:
        return list(self._result)


class FakeDatabase:
    """Rows are (userid, queryid, calls, total_ms, rows, query, stats_since, role)."""

    def __init__(self) -> None:
        self.schema: str | None = "public"
        self.at = AT
        self.reset: datetime | None = RESET
        self.has_info = True
        self.dealloc: int | None = 0
        self.system_id: int | None = 7715669794964134232
        self.server = "10.0.0.5:5432:16384"
        self.columns = list(COLUMNS)
        self.rows: list[tuple[Any, ...]] = []
        self.executed: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_on: str | None = None
        self.error: Exception = RuntimeError("boom")
        self.params: list[dict[str, Any]] = []
        self.read_only_flags: list[bool] = []
        self.rolled_back = 0
        self.committed = 0
        self.closed = 0

    def connect(self, params: dict[str, Any]) -> FakeConnection:
        self.params.append(dict(params))
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, db: FakeDatabase) -> None:
        self.db = db

    def cursor(self) -> FakeCursor:
        return FakeCursor(self.db)

    def rollback(self) -> None:
        self.db.rolled_back += 1

    def commit(self) -> None:  # never called; counted to prove it
        self.db.committed += 1

    def close(self) -> None:
        self.db.closed += 1


@pytest.fixture
def db() -> FakeDatabase:
    return FakeDatabase()
