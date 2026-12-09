"""Read ``pg_stat_statements`` once, read-only, and never anything else.

Every statement this module sends is a ``SELECT`` except three ``SET LOCAL``
settings (two timeouts and a ``search_path`` of ``pg_catalog`` only, so no
function another schema defines runs in its place) inside a ``READ ONLY``
transaction that is rolled back, never committed. It never calls
``pg_stat_statements_reset`` and never writes.

The URL is the host's secret: it is parsed by libpq (through psycopg), handed
to the driver, and kept out of every message (a driver error that quotes it or
the password reads ``***``).
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from repowise.core.evidence.sources import SourceRefused, SourceUnavailable

from .window import Snapshot, Statement

#: Seconds for each statement and for the connection itself.
STATEMENT_TIMEOUT_S = 30
CONNECT_TIMEOUT_S = 10
#: Statement text past this is not read: the join needs the start of it
#: (a PostgREST call names its function within the first thousand characters).
QUERY_CHARS = 8000

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_PLAIN_MODES = {"disable", "allow", "prefer"}

#: The role ``repowise-postgres`` needs, for the messages that ask for it.
ROLE_SQL = (
    "CREATE ROLE repowise_stats LOGIN PASSWORD '<password>'; "
    "ALTER ROLE repowise_stats SET default_transaction_read_only = on; "
    "GRANT pg_read_all_stats TO repowise_stats;"
)

Connect = Callable[[Mapping[str, Any]], Any]


def _hosts(info: Mapping[str, Any]) -> list[str] | None:
    """Every host libpq may reach, from the URL or the environment it reads;
    None when a service file names them, so they cannot be known here."""
    if info.get("service") or os.environ.get("PGSERVICE"):
        return None
    hosts: list[str] = []
    for key, variable in (("host", "PGHOST"), ("hostaddr", "PGHOSTADDR")):
        value = info.get(key) or os.environ.get(variable, "")
        hosts += [h.strip() for h in str(value).split(",") if h.strip()]
    return hosts


def _is_local(host: str) -> bool:
    # A path (or an abstract socket, ``@name``) is a Unix socket on this machine.
    return host in _LOCAL_HOSTS or host.startswith(("/", "@"))


def connection_params(url: str, allow_insecure: bool) -> dict[str, Any]:
    """The keyword arguments for the driver, or :class:`SourceRefused`.

    A remote host gets TLS: with no ``sslmode`` in the URL, ``require``; one
    that allows plain text (``disable``, ``allow``, ``prefer``) is refused
    unless *allow_insecure*. GSS encryption is turned off there, so TLS is
    what carries the session, and :func:`psycopg_connect` checks it did. A
    host on this machine (or no host: the local socket) is left as the URL says.
    """
    from psycopg.conninfo import conninfo_to_dict

    try:
        info = conninfo_to_dict(url)
    except Exception:  # the driver's message may quote the URL
        raise SourceRefused(
            "REPOWISE_PLUGIN_POSTGRES_URL is not a Postgres URL; write it as "
            "postgresql://<role>:<password>@<host>:5432/<database>?sslmode=verify-full"
        ) from None
    params: dict[str, Any] = {
        "conninfo": url,
        "connect_timeout": CONNECT_TIMEOUT_S,
        "application_name": "repowise-postgres",
    }
    hosts = _hosts(info)
    if allow_insecure or (hosts is not None and all(_is_local(h) for h in hosts)):
        return params
    mode = info.get("sslmode")
    if mode in _PLAIN_MODES:
        raise SourceRefused(
            f"the URL sets sslmode={mode} for a remote host, which can send the statements "
            "and password in plain text; use sslmode=verify-full (or require), or allow it "
            "with `repowise config set plugins.postgres.allow_insecure true`"
        )
    # Set here, so PGSSLMODE or PGGSSENCMODE in the environment cannot loosen it.
    params.update(sslmode=mode or "require", gssencmode="disable", require_tls=True)
    return params


def psycopg_connect(params: Mapping[str, Any]) -> Any:
    """A psycopg connection whose transactions are ``READ ONLY``."""
    import psycopg

    kwargs = dict(params)
    conninfo = kwargs.pop("conninfo")
    require_tls = kwargs.pop("require_tls", False)
    # No server-side prepared statements: a transaction pooler may sit in front.
    conn = psycopg.connect(conninfo, prepare_threshold=None, **kwargs)
    if require_tls and not conn.pgconn.ssl_in_use:
        conn.close()
        raise SourceRefused("the connection to a remote host is not using TLS; nothing was read")
    conn.read_only = True
    return conn


def _scrub(text: str, secrets: Iterable[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _secrets(url: str) -> list[str]:
    from psycopg.conninfo import conninfo_to_dict

    try:
        password = conninfo_to_dict(url).get("password")
    except Exception:
        password = None
    return [s for s in (url, password) if s]


#: Words a driver uses when the login or the database name is wrong.
_LOGIN_WORDS = ("password authentication failed", "no pg_hba.conf entry", "does not exist")
#: Timed out, a lock wait, too many connections.
_BUSY_STATES = ("57014", "55P03", "53300")


def classify(exc: Exception, url: str) -> Exception:
    """*exc* as the seam's failure: refused for a login or a privilege, unavailable
    when the database is down or slow; anything else as a plain error whose
    message has the URL and password masked."""
    first = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    text = _scrub(first, _secrets(url))
    sqlstate = getattr(exc, "sqlstate", None) or ""
    refused = _refusal(text, sqlstate)
    if refused is not None:
        return refused
    if sqlstate in _BUSY_STATES or type(exc).__name__ in ("OperationalError", "ConnectionTimeout"):
        return SourceUnavailable(f"the database did not answer: {text}")
    return RuntimeError(f"{type(exc).__name__}: {text}")


def _refusal(text: str, sqlstate: str) -> SourceRefused | None:
    """The refusal *text* reads as: a privilege, the login, or no TLS; None otherwise."""
    lowered = text.lower()
    if sqlstate == "42501":
        return SourceRefused(
            f"the role may not read pg_stat_statements ({text}); connect as a role like "
            f"this one, made by an administrator: {ROLE_SQL}"
        )
    if sqlstate.startswith("28") or any(word in lowered for word in _LOGIN_WORDS):
        return SourceRefused(
            f"the database refused the login or the database name: {text}",
            reauth=sqlstate == "28P01" or "password authentication failed" in lowered,
        )
    if "ssl" in lowered and ("not support" in lowered or "required" in lowered):
        return SourceRefused(
            f"the server does not offer TLS ({text}); turn TLS on for it, or allow plain "
            "text on a trusted network with `repowise config set plugins.postgres.allow_insecure true`"
        )
    return None


@contextmanager
def read_only(connect: Connect, params: Mapping[str, Any]) -> Iterator[Any]:
    """A cursor in a ``READ ONLY`` transaction with timeouts, rolled back at the end."""
    conn = connect(params)
    try:
        cur = conn.cursor()
        cur.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_S}s'")
        cur.execute("SET LOCAL lock_timeout = '5s'")
        cur.execute("SET LOCAL search_path = pg_catalog")
        yield cur
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _one(cur: Any, sql: str, params: tuple[Any, ...] = ()) -> Any:
    cur.execute(sql, params)
    return cur.fetchone()


def read_snapshot(cur: Any, role: str | None) -> Snapshot:
    """Every top-level statement of the connected database, as the counters stand.

    *role* narrows it to the statements that role ran. Raises
    :class:`SourceRefused` when the extension is missing or every statement is
    hidden from this role.
    """
    schema, database, server = _extension(cur)
    view = f"{_ident(schema)}.pg_stat_statements"
    cur.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(%s) "
        "AND attnum > 0 AND NOT attisdropped",
        (view,),
    )
    columns = {row[0] for row in cur.fetchall()}
    reset, dealloc = _info(cur, schema)
    cur.execute(_statements_sql(view, columns, role), (role,) if role else ())
    statements, hidden = _statements(cur.fetchall())
    if hidden and not statements:
        raise SourceRefused(
            f"pg_stat_statements hides all {hidden} statements from this role; connect as a "
            f"role that may read them, made by an administrator: {ROLE_SQL}"
        )
    # Read after the counters, so nothing they hold started after the window's end.
    (at,) = _one(cur, "SELECT clock_timestamp()")
    # The role filter too: a cursor read through another filter holds other
    # statements, and subtracting it would put old counts in this window.
    digest = hashlib.sha256(f"{server}:{database}:{role or ''}".encode()).hexdigest()[:16]
    return Snapshot(
        at=at, database=digest, reset=reset, statements=tuple(statements), dealloc=dealloc
    )


def _extension(cur: Any) -> tuple[str, str, str]:
    """``(schema of pg_stat_statements, database, server identity)``, or the refusal."""
    found = _one(
        cur,
        "SELECT n.nspname FROM pg_extension e JOIN pg_namespace n ON n.oid = e.extnamespace "
        "WHERE e.extname = 'pg_stat_statements'",
    )
    database, server = _one(
        cur,
        # Which server and database: a cursor read from another is never subtracted.
        "SELECT current_database(), concat_ws(':', inet_server_addr()::text, "
        "inet_server_port()::text, (SELECT oid FROM pg_database WHERE datname = current_database()))",
    )
    if _one(cur, "SELECT has_function_privilege('pg_control_system()', 'EXECUTE')")[0]:
        # The cluster's own id tells apart two servers on one socket path.
        server += ":" + str(_one(cur, "SELECT system_identifier FROM pg_control_system()")[0])
    if found is None:
        raise SourceRefused(
            f"pg_stat_statements is not installed in database {database}; an administrator "
            "adds it to shared_preload_libraries, restarts, then runs "
            "CREATE EXTENSION pg_stat_statements; in that database"
        )
    return found[0], database, server


def _info(cur: Any, schema: str) -> tuple[Any, int | None]:
    """When the counters were last reset and how many times statements were
    dropped to make room since (PostgreSQL 14 and later); ``(None, None)`` before that."""
    info = f"{_ident(schema)}.pg_stat_statements_info"
    if not _one(cur, "SELECT to_regclass(%s) IS NOT NULL", (info,))[0]:
        return None, None
    reset, dealloc = _one(cur, f"SELECT stats_reset, dealloc FROM {info}")
    return reset, None if dealloc is None else int(dealloc)


def _statements_sql(view: str, columns: set[str], role: str | None) -> str:
    total = "total_exec_time" if "total_exec_time" in columns else "total_time"
    since = "s.stats_since" if "stats_since" in columns else "NULL::timestamptz"
    where = ["s.dbid = (SELECT oid FROM pg_database WHERE datname = current_database())"]
    if "toplevel" in columns:
        # A statement a database function ran is inside its caller's time already.
        where.append("s.toplevel")
    if role:
        where.append("pg_get_userbyid(s.userid) = %s")
    return (
        f"SELECT s.userid::bigint, s.queryid, s.calls, s.{total}, s.rows, "
        f"left(s.query, {QUERY_CHARS}), {since} FROM {view} s WHERE " + " AND ".join(where)
    )


def _statements(rows: list[tuple[Any, ...]]) -> tuple[list[Statement], int]:
    """The readable rows, and how many another role's privacy hid (no ``queryid``)."""
    statements: list[Statement] = []
    hidden = 0
    for userid, queryid, calls, total, nrows, query, since in rows:
        if queryid is None:
            hidden += 1
            continue
        statements.append(
            Statement(
                key=f"{userid}:{queryid}",
                queryid=int(queryid),
                calls=int(calls),
                total_ms=float(total or 0.0),
                rows=None if nrows is None else int(nrows),
                query=None if query == "<insufficient privilege>" else query,
                since=since,
            )
        )
    return statements, hidden


__all__ = [
    "ROLE_SQL",
    "classify",
    "connection_params",
    "psycopg_connect",
    "read_only",
    "read_snapshot",
]
