"""Laravel data dialects: Eloquent models, schema migrations, the query builder.

* **Eloquent** (provider): ``protected $table = 'x'`` or ``#[Table('x')]``, or Laravel's own
  convention when a model names none, the snake-case plural of the class
  (``GuestlistEntry`` -> ``guestlist_entries``).
* **Migrations** (provider): ``Schema::create('x', ...)`` declares the table,
  ``Schema::table('x', ...)`` evolves it. Both carry ``meta['schema']``, which
  is what marks the repo that owns the table's schema.
* **Query builder** (consumer): ``DB::table('x')``, read as an insert, update
  or delete when the statement chains one, else a select. A table the query
  joins by name is a ``join``, whatever the statement does. Raw SQL through
  ``DB::select(...)`` is already the SQL-strings dialect's.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import scan_code
from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..calls import code_matches
from ..langs import PHP
from .dialect import (
    dedup_consumers,
    dedup_emit,
    found_names,
)
from .eloquent_calls import GRAMMAR, TABLE_ATTRIBUTE_RE
from .laravel_names import conventional_table
from .model_calls import Held, after_arguments, blanked, closing_brackets, read_chain

if TYPE_CHECKING:
    from collections.abc import Iterator

    from repowise.core.workspace.contracts import Contract


# Query-builder writes whose name does not start with the SQL verb they run.
_WRITE_ALIASES = {"upsert": "insert", "updateorinsert": "update", "truncate": "delete"}


class EloquentDialect:
    """Eloquent models: the table a model names, else the class-name convention."""

    name = "eloquent"
    extensions = PHP
    requires = ("$table", "Model", "Authenticatable")

    _TABLE_RE = re.compile(r"protected\s+\$table\s*=\s*['\"](\w+)['\"]")
    # Only the framework's own bases: a model extending an app base class
    # (`extends BaseModel`) is missed rather than guessed at, and a pivot's
    # default table follows a different rule.
    _MODEL_CLASS_RE = re.compile(
        r"^[ \t]*(?:final[ \t]+)?class[ \t]+(\w+)[ \t]+extends[ \t]+"
        r"\\?(?:[\w\\]*\\)?(?:Model|Authenticatable)\b",
        re.MULTILINE,
    )
    # The file imports Eloquent (or the auth user built on it), so `Model` is
    # that `Model` and not some other library's.
    _ELOQUENT_IMPORT = ("Illuminate\\Database\\Eloquent", "Illuminate\\Foundation\\Auth")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        text = blanked(ctx.content, GRAMMAR, strings=False)
        found = found_names(self._TABLE_RE, text, ContractOrigin.EXPLICIT_TABLE)
        if not found and any(i in text for i in self._ELOQUENT_IMPORT):
            found = found_names(
                TABLE_ATTRIBUTE_RE, text, ContractOrigin.EXPLICIT_TABLE
            ) or found_names(
                self._MODEL_CLASS_RE,
                text,
                ContractOrigin.NAME_CONVENTION,
                conventional_table,
            )
        return dedup_emit(ctx, self.name, found)


class LaravelMigrationDialect:
    """``Schema::create`` / ``Schema::table`` in migrations."""

    name = "laravel-migration"
    extensions = PHP
    requires = ("Schema::",)  # far cheaper than the regexes, which have no literal prefix

    _HEAD = r"\bSchema::(?:connection\s*\([^)]*\)\s*->\s*)?"
    _CREATE_RE = re.compile(_HEAD + r"create\s*\(\s*['\"]([\w.]+)['\"]")
    _ALTER_RE = re.compile(_HEAD + r"table\s*\(\s*['\"]([\w.]+)['\"]")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        created = found_names(self._CREATE_RE, ctx.content, ContractOrigin.DDL)
        altered = found_names(self._ALTER_RE, ctx.content, ContractOrigin.DDL)
        return dedup_emit(ctx, self.name, created, schema="create") + dedup_emit(
            ctx, self.name, altered, schema="alter"
        )


class LaravelQueryDialect:
    """``DB::table('x')`` query-builder access."""

    name = "laravel-db"
    extensions = PHP
    requires = ("DB::",)

    _TABLE_RE = re.compile(
        r"\bDB::(?:connection\s*\([^)]*\)\s*->\s*)?table\s*\(\s*"
        r"(?P<q>['\"])(?P<table>[\w.]+)(?:\s+as\s+\w+)?(?P=q)"
    )
    # A write the statement chains, first wins; anything else reads.
    _WRITE_RE = re.compile(
        r"->\s*(?P<method>insert\w*|upsert|updateOrInsert|update\w*|increment\w*"
        r"|decrement\w*|delete|truncate)\s*\("
    )

    def _verb(self, content: str, start: int) -> str:
        # Only the statement's own chain counts: a `;` or `->write(` inside a
        # string, an argument or a closure passed to it is not this statement's.
        # The scan starts inside `table(`, so chain level is depth -1.
        write = None
        for i, c, depth in scan_code(content, start, hash_comments=True):
            if depth >= 0:
                continue
            if c == ";":
                break
            if c == "-" and (write := self._WRITE_RE.match(content, i)):
                break
        if write is None:
            return "select"
        method = write.group("method").lower()
        if method in _WRITE_ALIASES:
            return _WRITE_ALIASES[method]
        for verb in ("insert", "update", "delete"):
            if method.startswith(verb):
                return verb
        return "update"  # increment / decrement

    def extract(self, ctx: ScanContext) -> list[Contract]:
        tables = list(code_matches(ctx, self._TABLE_RE))
        found = [
            (m.group("table"), self._verb(ctx.content, m.end()), line_at(ctx.content, m.start()))
            for m in tables
        ]
        if ctx.has_any(tuple(GRAMMAR.joins)):
            found.extend(self._joins(ctx, tables))
        return dedup_consumers(ctx, self.name, found)

    def _joins(
        self, ctx: ScanContext, tables: list[re.Match[str]]
    ) -> Iterator[tuple[str, str, int]]:
        """The tables joined by the queries that open at *tables*."""
        code = blanked(ctx.content, GRAMMAR)
        text = blanked(ctx.content, GRAMMAR, strings=False)
        closes = closing_brackets(code)
        for m in tables:
            opened = ctx.content.rfind("(", m.start(), m.start("q"))
            if opened not in closes:
                continue
            start = after_arguments(code, opened, closes)
            chain = read_chain(code, start, Held.QUERY, GRAMMAR, closes)
            for table, at in chain.joined(text, GRAMMAR):
                yield table, "join", line_at(ctx.content, at)
