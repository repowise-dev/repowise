"""EF Core migrations: the tables a repo's ``Migration`` classes leave in its database.

``dotnet ef migrations add`` writes one class per change into one directory per
context, its file name led by a timestamp. The ``Up`` methods are replayed in that
order, so a table a later migration drops or renames is not declared under the old
name. ``Down`` undoes ``Up`` and is not read.

Ceiling: names written by hand as constants, and SQL in ``migrationBuilder.Sql``,
are not read.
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

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

# The leading named string arguments: `name: "Orders", schema: "sales"`.
_STEP_RE = re.compile(
    r"\.\s*(?P<op>CreateTable|DropTable|RenameTable)\s*\("
    r'(?P<args>(?:\s*\w+:\s*"[^"\n]*",?)+)'
)
_ARG_RE = re.compile(r'(\w+):\s*"([^"\n]*)"')
_DOWN_RE = re.compile(r"\bvoid\s+Down\s*\(")

#: ``(schema, table)``, the schema ``None`` for the database's default.
_Table = tuple[str | None, str]


@dataclass(frozen=True)
class _Step:
    op: str
    table: _Table
    renamed: _Table
    line: int


def _steps(ctx: ScanContext) -> list[_Step]:
    """What *ctx*'s ``Up`` does to whole tables, in order."""
    down = _DOWN_RE.search(ctx.content)
    out: list[_Step] = []
    for m in code_matches(ctx, _STEP_RE):
        if down is not None and m.start() > down.start():
            break
        args = dict(_ARG_RE.findall(m["args"]))
        if "name" not in args:
            continue
        table = (args.get("schema"), args["name"])
        renamed = (args.get("newSchema", table[0]), args.get("newName", table[1]))
        out.append(_Step(m["op"], table, renamed, line_at(ctx.content, m.start("args"))))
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
        live: dict[tuple[str, _Table], Contract | None] = {}
        for ctx, steps in sorted(self._files, key=lambda f: posixpath.split(f[0].rel_path)):
            context = posixpath.dirname(ctx.rel_path)
            for step in steps:
                if step.op != "CreateTable":
                    live.pop((context, step.table), None)
                if step.op != "DropTable":
                    live[context, step.renamed] = _created(ctx, step)
        return [c for c in live.values() if c is not None]


def _created(ctx: ScanContext, step: _Step) -> Contract | None:
    schema, table = step.renamed
    return build_table_provider(
        ctx,
        table_raw=f"{schema}.{table}" if schema else table,
        framework="efcore",
        line=step.line,
        origin=ContractOrigin.DDL,
        schema="create",
    )


class EfCoreMigrationDialect:
    name = "efcore-migrations"
    extensions = CSHARP
    requires = ("CreateTable", "DropTable", "RenameTable")

    def repo_pass(self) -> _MigrationPass:
        return _MigrationPass()

    def extract(self, ctx: ScanContext) -> list[Contract]:
        migrations = _MigrationPass()
        migrations.scan(ctx)
        return migrations.finish()


__all__ = ["EfCoreMigrationDialect"]
