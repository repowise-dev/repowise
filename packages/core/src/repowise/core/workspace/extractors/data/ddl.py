"""DDL provider dialect: tables declared in ``.sql`` files.

A ``CREATE TABLE`` / ``CREATE VIEW`` in a repo's schema files or migrations is
the strongest ownership signal there is. Parsed with sqlglot in permissive
mode (same engine as the ingestion SQL handler). For a CREATE TABLE statement
sqlglot returns as a command (a ClickHouse engine, T-SQL storage options), the
declaration header names the table.
``ALTER TABLE`` in migrations also asserts ownership, marked ``schema: alter``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext
from .dialect import build_table_provider
from .names import normalize_table_name

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

# CREATE kinds that declare a relation worth a provider contract. INDEX and
# TRIGGER attach to a table but don't declare one.
_CREATE_KINDS = frozenset({"TABLE", "VIEW", "MATERIALIZED VIEW"})

# sqlglot leaves a CREATE TABLE whose body or options it cannot read as a command:
# MySQL ``UNIQUE INDEX ... USING BTREE``, ClickHouse ``ENGINE = MergeTree``, T-SQL
# ``ON [PRIMARY]``. Only a literal table header is safe to recover.
_IDENTIFIER = r"""(?:`(?:``|[^`])+`|"(?:""|[^"])+"|\[[^\]]+\]|[A-Za-z_][A-Za-z_0-9$]*)"""
_CREATE_TABLE_HEADER = re.compile(
    rf"^\s*(?:OR\s+REPLACE\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    rf"(?P<table>{_IDENTIFIER}(?:\s*\.\s*{_IDENTIFIER}){{0,2}})"
    rf"(?:\s+ON\s+CLUSTER\s+(?:'[^']*'|{_IDENTIFIER}))?\s*\(",
    re.IGNORECASE,
)

_SQL_TOKEN = re.compile(
    r"(?m)^[ \t]*(?i:GO)(?:[ \t]+\d+)?[ \t]*(?:--[^\n]*)?$|/\*|--|#|'|\"|`|(?<![\w$])(?:\$[A-Za-z_][A-Za-z_0-9]*\$|\$\$)|;|\\[a-zA-Z]+"
)
_MYSQL_DUMP = re.compile(
    r"(?i)\b(?:CREATE\s+TABLE|LOCK\s+TABLES|INSERT\s+INTO)\s+(?:IF\s+NOT\s+EXISTS\s+)?`"
)
_DDL_START = re.compile(r"(?i)(?:CREATE|ALTER)\b")
_COPY_STDIN = re.compile(r"(?is)COPY\b.*?\bFROM\s+STDIN\s*;")
_COPY_END = re.compile(r"(?m)^\\\.\s*$")


def _mysql(sql: str, dialect: str | None) -> bool:
    return dialect == "mysql" if dialect else bool(_MYSQL_DUMP.search(sql))


def _nested_comments(dialect: str | None, mysql: bool) -> bool:
    """Whether block comments nest, as the sqlglot tokenizer for the dialect reads them."""
    if mysql:
        return False
    try:
        from sqlglot.dialects.dialect import Dialect

        return bool(Dialect.get_or_raise(dialect).tokenizer_class.NESTED_COMMENTS)
    except (ImportError, ValueError):  # no sqlglot, or a dialect it does not know
        return True


def _comment_end(sql: str, pos: int, nested: bool) -> int:
    """Index just past the block comment whose ``/*`` ends at *pos*, or -1 if it never ends.

    Mirrors sqlglot's ``Tokenizer._scan_comment``: a ``*/`` is checked at each position, then
    the scan advances one character and, if comments nest, counts a ``/*`` found there. So a
    ``/*`` right after the opener does not nest, and ``*/*`` closes one level and opens another.
    Event-driven, and linear: the next ``*/`` is searched again only once the scan has passed it.
    """
    count, i, close = 1, pos, -1
    while True:
        if close < i:
            close = sql.find("*/", i)
            if close < 0:
                return -1
        if nested:
            opener = sql.find("/*", i + 1, close + 1)
            if opener >= 0:
                count += 1
                i = opener + 2
                continue
        count -= 1
        if count == 0:
            return close + 2
        i = close + 1
        if nested and sql.startswith("/*", i):
            count += 1
            i += 2


def _line_comment_at(sql: str, pos: int, mysql: bool) -> bool:
    """Whether a line comment starts at *pos*: MySQL ``--`` needs a following space and ``#``
    is a comment only in MySQL."""
    if sql.startswith("--", pos):
        return not mysql or sql[pos + 2 : pos + 3].isspace()
    return mysql and sql.startswith("#", pos)


def _without(sql: str, start: int, end: int, cuts: list[tuple[int, int]]) -> str:
    """``sql[start:end]`` minus the *cuts* ranges inside it (newlines are never cut)."""
    if not cuts:
        return sql[start:end]
    pieces, pos = [], start
    for cut_start, cut_end in cuts:
        pieces.append(sql[pos:cut_start])
        pos = cut_end
    pieces.append(sql[pos:end])
    return "".join(pieces)


_SEND_COMMANDS = ("\\crosstabview", "\\watch")  # besides \g and its variants
_RESET_COMMANDS = ("\\r", "\\reset")
_QUOTES = ("'", '"', "`")


def _odd_backslashes(sql: str, end: int, floor: int) -> bool:
    """Whether an odd run of backslashes ends just before *end* (and after *floor*)."""
    slash = end - 1
    while slash >= floor and sql[slash] == "\\":
        slash -= 1
    return bool((end - slash - 1) % 2)


class _DdlFilter:
    """One pass of :func:`ddl_only` over *sql*: scans tokens and keeps the DDL statements.

    A statement runs from ``start`` to its ``;`` (or a psql send command); ``body`` caches how
    far its leading whitespace and comments were already skipped, and ``cuts`` holds the psql
    command lines removed from it.
    """

    def __init__(self, sql: str, dialect: str | None) -> None:
        self.sql = sql
        self.mysql = _mysql(sql, dialect)
        self.nested = _nested_comments(dialect, self.mysql)
        header = self._trivia(0, len(sql))  # initial comments feed database detection
        self.parts: list[str] = [sql[:header]]
        self.emitted = header
        self.start = self.body = header
        self.cuts: list[tuple[int, int]] = []

    def run(self) -> str:
        pos = self.start
        while (match := _SQL_TOKEN.search(self.sql, pos)) is not None:
            pos = self._step(match)
            if pos < 0:  # an unterminated comment, string or COPY payload ends the file
                return "".join(self.parts)
        if _DDL_START.match(self.sql, self._trivia(self.start, len(self.sql))):
            self._emit(len(self.sql))
        return "".join(self.parts)

    def _trivia(self, pos: int, stop: int) -> int:
        """First index in ``sql[pos:stop]`` that is not whitespace or a comment."""
        sql = self.sql
        while pos < stop:
            if sql[pos].isspace():
                pos += 1
            elif sql.startswith("/*", pos):
                end = _comment_end(sql, pos + 2, self.nested)
                if end < 0 or end > stop:
                    return pos
                pos = end
            elif _line_comment_at(sql, pos, self.mysql):
                end = sql.find("\n", pos, stop)
                pos = stop if end < 0 else end + 1
            else:
                break
        return pos

    def _step(self, match: re.Match[str]) -> int:
        """Handle one token; returns where scanning resumes, or -1 to stop."""
        token, pos = match.group(), match.end()
        if token == "/*":
            return _comment_end(self.sql, pos, self.nested)
        if _line_comment_at(self.sql, match.start(), self.mysql):
            return self._line_end(pos)
        if token in _QUOTES or token.startswith("$"):
            return self._quoted_end(token, pos)
        if token.startswith("\\"):
            return self._meta_command(token, match)
        if token == ";" or token.lstrip()[:2].upper() == "GO":  # sqlcmd's batch separator
            return self._end_statement(match.start(), pos)
        return pos  # ``--`` or ``#`` that is not a comment in this dialect

    def _line_end(self, pos: int) -> int:
        end = self.sql.find("\n", pos)
        return len(self.sql) if end < 0 else end

    def _quoted_end(self, token: str, pos: int) -> int:
        """Index after the string or dollar-quoted body that *token* opened, or -1.

        A doubled quote needs no case: it ends this string and the next token opens another.
        """
        sql = self.sql
        backslash_escapes = self.mysql and token in ("'", '"')
        while True:
            end = sql.find(token, pos)
            if end < 0:
                return -1
            escaped = backslash_escapes and end > pos and _odd_backslashes(sql, end, pos)
            pos = end + len(token)
            if not escaped:
                return pos

    def _meta_command(self, token: str, match: re.Match[str]) -> int:
        """psql: send commands end the statement, \\r and \\reset discard it, others are cut."""
        is_send = token.startswith("\\g") or token in _SEND_COMMANDS
        cursor = match.start()
        while cursor > self.start and self.sql[cursor - 1] in " \t":
            cursor -= 1
        if not is_send and cursor > self.start and self.sql[cursor - 1] != "\n":
            return match.end()  # not at the start of a line: not a command
        pos = self._line_end(match.end())
        if is_send:
            return self._end_statement(match.start(), pos)
        self.body = self._trivia(self.body, cursor)
        if token in _RESET_COMMANDS or self.body >= cursor:
            self._restart(pos)  # buffer cleared, or nothing started yet
        else:
            self.cuts.append((cursor, pos))
        return pos

    def _end_statement(self, stmt_end: int, pos: int) -> int:
        """Keep the statement ending at *stmt_end* if it is DDL; skip a COPY payload."""
        body = self._trivia(self.start, stmt_end)
        if _DDL_START.match(self.sql, body, stmt_end):
            self._emit(stmt_end)
            self.parts.append(";")
            self.emitted = pos
        elif _COPY_STDIN.match(self.sql, body, pos):
            end = _COPY_END.search(self.sql, pos)
            if end is None:
                return -1
            pos = end.end()
        self._restart(pos)
        return pos

    def _emit(self, end: int) -> None:
        self.parts.append("\n" * self.sql.count("\n", self.emitted, self.start))
        self.parts.append(_without(self.sql, self.start, end, self.cuts))

    def _restart(self, pos: int) -> None:
        self.start = self.body = pos
        self.cuts = []


def ddl_only(sql: str, *, dialect: str | None = None) -> str:
    """Keep DDL statements and initial comments without tokenizing dump data.

    psql meta-commands are handled as psql handles its query buffer: ``\\g`` and its variants
    send the statement, ``\\r`` / ``\\reset`` discard it, and any other command line is removed
    from the statement it interrupts.
    """
    return _DdlFilter(sql, dialect).run()


def _qualified_name(node: object) -> str | None:
    """``schema.table`` (or bare ``table``) for a sqlglot Table-ish node."""
    name = getattr(node, "name", "") or ""
    if not name:
        return None
    db = getattr(node, "db", "") or ""
    return f"{db}.{name}" if db else name


def ddl_targets(
    sql: str, *, psql_meta_commands: bool = True, dialect: str | None = None
) -> list[tuple[str, str]]:
    """``(raw_name, schema)`` for each relation *sql* declares.

    ``schema`` is ``create`` for a ``CREATE`` of a relation kind and ``alter``
    for ``ALTER TABLE``. In a ``.sql`` file, a CREATE TABLE sqlglot cannot parse
    is still named by its literal header.
    *psql_meta_commands* is for ``.sql`` files; SQL embedded in code passes
    ``False`` so a stray backslash fails the parse instead of being eaten.
    """
    try:
        from sqlglot import exp
    except ImportError:
        return []
    from repowise.core.ingestion.sql_parse import parse_sql

    try:
        mysql = _mysql(sql, dialect)
        if psql_meta_commands:
            sql = ddl_only(sql, dialect=dialect)
        dialect = dialect or ("mysql" if mysql else None)
        statements = parse_sql(
            sql,
            psql_meta_commands=psql_meta_commands,
            dialect=dialect,
        )
    except Exception:
        return []

    out: list[tuple[str, str]] = []
    for stmt in statements:
        raw, schema = _declared(stmt, exp, psql_meta_commands)
        if raw is not None:
            out.append((raw, schema))
    return out


def _declared(stmt: Any, exp: Any, headers: bool) -> tuple[str | None, str]:
    """``(raw_name, schema)`` a parsed statement declares; the name is ``None`` for any other.

    *exp* is ``sqlglot.exp``. *headers* also reads the literal header of a ``CREATE TABLE``
    that sqlglot returned as a command.
    """
    if isinstance(stmt, exp.Create) and (stmt.kind or "").upper() in _CREATE_KINDS:
        if stmt.find(exp.TemporaryProperty):  # seen by its own session only
            return None, "create"
        target = stmt.this
        if isinstance(target, exp.Schema):
            target = target.this
        return _qualified_name(target), "create"
    if isinstance(stmt, exp.Alter) and (stmt.args.get("kind") or "").upper() == "TABLE":
        return _qualified_name(stmt.this), "alter"
    if headers and isinstance(stmt, exp.Command) and stmt.this.upper() == "CREATE":
        match = _CREATE_TABLE_HEADER.match(stmt.expression or "")
        return (match.group("table") if match else None), "create"
    return None, "create"


def _file_dialect(ctx: ScanContext) -> str | None:
    """The scan's SQL dialect, else the repository's ``sql_dialect``; empty reads as none."""
    dialect = ctx.sql_dialect
    if dialect is None and ctx.repo_root is not None:
        from repowise.core.workspace.config import sql_dialects

        dialect = sql_dialects({"repo": ctx.repo_root})["repo"]
    return dialect or None


def _superseded(prior: Contract | None, schema: str) -> bool:
    """Whether *prior*, the row already kept for a table, stays: only a CREATE replaces an ALTER."""
    return prior is not None and (schema != "create" or prior.meta["schema"] == "create")


class DdlDialect:
    """Providers from ``CREATE``/``ALTER`` statements in ``.sql`` files."""

    name = "ddl"
    extensions = frozenset({".sql"})
    requires = ("CREATE", "create", "Create", "ALTER", "alter", "Alter")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        found: dict[str, Contract] = {}
        for raw, schema in ddl_targets(ctx.content, dialect=_file_dialect(ctx)):
            key = normalize_table_name(raw)
            if key is None or _superseded(found.get(key), schema):
                continue
            contract = build_table_provider(
                ctx, table_raw=raw, framework="sql-ddl", origin=ContractOrigin.DDL, schema=schema
            )
            if contract is not None:
                found[key] = contract
        return list(found.values())
