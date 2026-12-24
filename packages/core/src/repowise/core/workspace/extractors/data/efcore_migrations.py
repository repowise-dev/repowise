"""EF Core migrations: the tables a repo's ``Migration`` classes leave in its database.

``dotnet ef migrations add`` writes one class per change into one directory per
context, its file name led by a timestamp. The ``Up`` methods are replayed in that
order, so a table a later migration drops or renames is not declared under the old
name. ``Down`` undoes ``Up`` and is not read.

Ceiling: only the named arguments the tool writes are read. A name written by hand as a
constant or by position, a step in a helper method, and SQL in ``migrationBuilder.Sql``
are not, and one context split over several directories is read as several.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..calls import code_matches
from ..langs import CSHARP
from .dialect import build_table_provider
from .names import normalize_table_name

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

# A method's start, or a step with its leading named arguments, strings and plain names:
# `CreateTable(name: "Orders", schema: "sales"`. An operator after the last one makes it
# an expression, of which its text is only a part: `name: "app_" + suffix`.
_STEP_RE = re.compile(
    r"\bvoid\s+(?P<method>Up|Down)\s*\("
    r"|\.\s*(?P<op>CreateTable|DropTable|RenameTable)\s*\("
    r'(?P<args>(?:\s*\w+:\s*(?:[$@]*"[^"\n]*"|[\w.]+),?)+)(?P<partial>\s*[+.])?'
)
_ARG_RE = re.compile(r'(\w+):\s*(?:"([^"\n]*)"|[$@]+"|(?!null\b)[\w.]+)')

# The provider an annotation is for: `.Annotation("Sqlite:Autoincrement", true)`. One set
# of migrations may serve several.
_PROVIDER_RE = re.compile(r'"(Sqlite|SqlServer|Npgsql|MySQL|Oracle):', re.IGNORECASE)
_COLUMN_TYPE_RE = re.compile(r'\btype:\s*"([^"\n]+)"')
# The only column types the SQLite provider writes, in this case.
_SQLITE_TYPES = frozenset({"TEXT", "INTEGER", "REAL", "BLOB"})


@dataclass(frozen=True)
class _Step:
    """The table a step takes away and the one it leaves, by normalized name."""

    removed: str | None
    left: str | None
    line: int


def _table(args: dict[str, str], name: str, schema: str) -> str | None:
    """The table *args* name, falling back to the old one where a rename keeps a part.

    An argument that is not a string literal reads as ``""``, and then the table is unread.
    """
    table = args.get(name, args.get("name", ""))
    qualifier = args.get(schema, args.get("schema"))
    if qualifier == "":
        return None
    return normalize_table_name(f"{qualifier}.{table}" if qualifier else table)


def _step(op: str, args: dict[str, str], line: int) -> _Step:
    table = _table(args, "name", "schema")
    if op == "CreateTable":
        return _Step(None, table, line)
    # A rename to a name this file does not write leaves no table it could declare.
    known = op == "RenameTable" and ("newName" in args or "newSchema" in args)
    return _Step(table, _table(args, "newName", "newSchema") if known else None, line)


def _steps(ctx: ScanContext) -> list[_Step]:
    """What *ctx*'s ``Up`` does to whole tables, in order."""
    out: list[_Step] = []
    undoing = False
    for m in code_matches(ctx, _STEP_RE):
        if m["method"]:
            undoing = m["method"] == "Down"
        elif not undoing:
            line = line_at(ctx.content, m.start("op"))
            args = _ARG_RE.findall(m["args"])
            if m["partial"] and args:
                args[-1] = (args[-1][0], "")
            out.append(_step(m["op"], dict(args), line))
    return out


class _MigrationPass:
    """One repo's migrations, replayed once every file is read."""

    def __init__(self) -> None:
        self._files: list[tuple[ScanContext, list[_Step]]] = []
        # What each context's migrations say of their provider.
        self._annotated: dict[str, set[str]] = defaultdict(set)
        self._types: dict[str, set[str]] = defaultdict(set)

    def scan(self, ctx: ScanContext) -> None:
        context = posixpath.dirname(ctx.rel_path)
        self._annotated[context].update(p.lower() for p in _PROVIDER_RE.findall(ctx.content))
        self._types[context].update(_COLUMN_TYPE_RE.findall(ctx.content))
        steps = _steps(ctx)
        if steps:
            self._files.append((ctx, steps))

    def _for_sqlite(self, context: str) -> bool:
        """Whether *context*'s migrations are written for SQLite and no other provider.

        A set annotated for SQLite and another provider is SQLite's by its column types.
        """
        types, annotated = self._types[context], self._annotated[context]
        if annotated == {"sqlite"}:
            return True
        return bool(types) and types <= _SQLITE_TYPES and (not annotated or "sqlite" in annotated)

    def finish(self) -> list[Contract]:
        live: dict[tuple[str, str], Contract | None] = {}
        for ctx, steps in sorted(self._files, key=lambda f: posixpath.split(f[0].rel_path)):
            context = posixpath.dirname(ctx.rel_path)
            for step in steps:
                if step.removed is not None:
                    live.pop((context, step.removed), None)
                if step.left is not None:
                    live[context, step.left] = build_table_provider(
                        ctx,
                        table_raw=step.left,
                        framework="efcore",
                        line=step.line,
                        origin=ContractOrigin.DDL,
                        schema="create",
                    )
        out: list[Contract] = []
        for (context, _), contract in live.items():
            if contract is not None:
                if self._for_sqlite(context):
                    contract.meta["embedded"] = "sqlite"
                out.append(contract)
        return out


class EfCoreMigrationDialect:
    name = "efcore-migrations"
    extensions = CSHARP
    requires = ("MigrationBuilder",)

    def repo_pass(self) -> _MigrationPass:
        return _MigrationPass()

    def extract(self, ctx: ScanContext) -> list[Contract]:
        migrations = _MigrationPass()
        migrations.scan(ctx)
        return migrations.finish()


__all__ = ["EfCoreMigrationDialect"]
