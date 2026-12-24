"""EF Core migrations: the tables a repo's ``Migration`` classes leave in its database.

``dotnet ef migrations add`` writes one class per change into one directory per
context, its file name led by a timestamp. The ``Up`` methods are replayed in that
order, so a table a later migration drops or renames is not declared under the old
name. ``Down`` undoes ``Up`` and is not read.

Ceiling: a name written by hand as a constant, and SQL in ``migrationBuilder.Sql``,
is not read.
"""

from __future__ import annotations

import posixpath
import re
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

# A method's start, or a step with its leading named string arguments:
# `CreateTable(name: "Orders", schema: "sales"`.
_STEP_RE = re.compile(
    r"\bvoid\s+(?P<method>Up|Down)\s*\("
    r"|\.\s*(?P<op>CreateTable|DropTable|RenameTable)\s*\("
    r'(?P<args>(?:\s*\w+:\s*"[^"\n]*",?)+)'
)
_ARG_RE = re.compile(r'(\w+):\s*"([^"\n]*)"')


@dataclass(frozen=True)
class _Step:
    """The table a step takes away and the one it leaves, by normalized name."""

    removed: str | None
    left: str | None
    line: int


def _table(args: dict[str, str], name: str, schema: str) -> str | None:
    table = args.get(name, args.get("name", ""))
    qualifier = args.get(schema, args.get("schema"))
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
            out.append(_step(m["op"], dict(_ARG_RE.findall(m["args"])), line))
    return out


class _MigrationPass:
    """One repo's migrations, replayed once every file is read."""

    def __init__(self) -> None:
        self._files: list[tuple[ScanContext, list[_Step]]] = []

    def scan(self, ctx: ScanContext) -> None:
        steps = _steps(ctx)
        if steps:
            self._files.append((ctx, steps))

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
        return [c for c in live.values() if c is not None]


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
