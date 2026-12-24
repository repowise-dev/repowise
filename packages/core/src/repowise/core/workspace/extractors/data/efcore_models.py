"""EF Core models: the table each entity of a ``DbContext`` maps to.

By convention that is the name of the ``DbSet`` property holding the entity. ``[Table]`` on
the entity class or ``ToTable`` in its configuration replaces it, and both usually sit in
another file, so the names are settled once the repo is read.

Ceiling: an entity is known by its class name alone. When several contexts hold a class of
one name, a replaced name counts for the contexts nearest to it in the directory tree.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..calls import code_matches
from ..langs import CSHARP
from .dialect import _Found, dedup_emit

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

# A property, not a method, a parameter or a local: `DbSet<Order> Orders {` or `=>`.
_DBSET_RE = re.compile(r"\bDbSet<\s*(?P<entity>[\w.]+)\s*>\s+(?P<name>\w+)\s*(?:\{|=>)")
# A type parameter of `DbSet` must be constrained to a class, so it always has this clause.
_TYPE_PARAMETER_RE = re.compile(r"\bwhere\s+(\w+)\s*:")

# What names a table, and what says which entity it names, in the order they are written.
_NAMING_RE = re.compile(
    r"\[Table\(\s*(?P<attribute>\"[^\"\n]+\"|nameof\([\w.\s]+\))"
    r"|\.ToTable\(\s*(?P<fluent>\"[^\"\n]+\"|nameof\([\w.\s]+\))"
    r"(?:\s*,\s*(?:schema:\s*)?\"(?P<schema>[^\"\n]+)\")?"
    r"|\b(?:class|record)\s+(?P<declared>\w+)"
    r"|\b(?:IEntityTypeConfiguration|EntityTypeBuilder|Entity)<\s*(?P<configured>[\w.]+)\s*>"
    # The table of a join or of an owned part, not the entity's own.
    r"|\b(?P<other>UsingEntity|OwnsOne|OwnsMany)\b"
)

# A configuration kept in a variable, `var order = builder.Entity<Order>();`, and what a
# `.ToTable(` is called on.
_VARIABLE_RE = re.compile(r"\b(\w+)\s*=\s*\w+\.Entity<\s*([\w.]+)\s*>")
_RECEIVER_RE = re.compile(r"(\w+)\s*$")

# `.ToTable(` also ends a foreign key in FluentMigrator, whose files name none of these.
_FLUENT_TOKENS = ("EntityTypeBuilder", "ModelBuilder", "Entity<")


def _last(name: str) -> str:
    return name.rpartition(".")[2]


def _literal(argument: str) -> str:
    """The table *argument* names: a string's text, or the last part of a ``nameof``."""
    if argument.startswith('"'):
        return argument.strip('"')
    return _last(argument[len("nameof(") : -1].strip())


@dataclass
class _File:
    """What one file says of tables."""

    ctx: ScanContext
    named: list[_Found] = field(default_factory=list)
    #: The entities those names are for.
    entities: set[str] = field(default_factory=set)
    #: Each ``DbSet`` property, by the entity it holds.
    sets: list[tuple[str, _Found]] = field(default_factory=list)


def _read(ctx: ScanContext) -> _File:
    out = _File(ctx)
    variables = {name: _last(entity) for name, entity in _VARIABLE_RE.findall(ctx.content)}
    fluent = ctx.has_any(_FLUENT_TOKENS)
    attributed = False
    entity = None
    for m in code_matches(ctx, _NAMING_RE):
        if m["declared"]:
            if attributed:
                out.entities.add(m["declared"])
            attributed = False
        elif m["configured"]:
            entity = _last(m["configured"])
        elif m["other"]:
            entity = None
        elif m["attribute"] or fluent:
            kind = "attribute" if m["attribute"] else "fluent"
            table = _literal(m[kind])
            if m["schema"]:
                table = f"{m['schema']}.{table}"
            line = line_at(ctx.content, m.start(kind))
            out.named.append((table, ContractOrigin.EXPLICIT_TABLE, line))
            if kind == "attribute":
                attributed = True
                continue
            receiver = _RECEIVER_RE.search(ctx.content, max(0, m.start() - 80), m.start())
            named = variables.get(receiver[1], entity) if receiver else entity
            if named:
                out.entities.add(named)
    parameters = set(_TYPE_PARAMETER_RE.findall(ctx.content))
    for m in code_matches(ctx, _DBSET_RE):
        if m["entity"] not in parameters:
            line = line_at(ctx.content, m.start("name"))
            found = (m["name"], ContractOrigin.NAME_CONVENTION, line)
            out.sets.append((_last(m["entity"]), found))
    return out


def _shared_parents(a: str, b: str) -> int:
    """How many directories *a* and *b* have in common from the top."""
    shared = 0
    for x, y in zip(PurePosixPath(a).parts[:-1], PurePosixPath(b).parts[:-1], strict=False):
        if x != y:
            break
        shared += 1
    return shared


class _ModelPass:
    """One repo's models, named once every file is read."""

    def __init__(self) -> None:
        self._files: list[_File] = []

    def scan(self, ctx: ScanContext) -> None:
        # EF's own record of the model at one migration, with the names of that day.
        if not ctx.has_any(("ModelSnapshot", "BuildTargetModel")):
            self._files.append(_read(ctx))

    def _renamed(self) -> set[tuple[str, str]]:
        """Each context file and entity whose property name is not the table's."""
        holders: dict[str, set[str]] = defaultdict(set)
        for file in self._files:
            for entity, _found in file.sets:
                holders[entity].add(file.ctx.rel_path)
        out: set[tuple[str, str]] = set()
        for file in self._files:
            for entity in file.entities & holders.keys():
                near = {h: _shared_parents(h, file.ctx.rel_path) for h in holders[entity]}
                nearest = max(near.values())
                out.update((h, entity) for h, shared in near.items() if shared == nearest)
        return out

    def finish(self) -> list[Contract]:
        renamed = self._renamed()
        out: list[Contract] = []
        for file in self._files:
            held = [f for entity, f in file.sets if (file.ctx.rel_path, entity) not in renamed]
            out += dedup_emit(file.ctx, "efcore", file.named + held)
        return out


class EfCoreDialect:
    """EF Core: ``DbSet<T> Props`` (table = property), ``[Table("x")]`` and ``ToTable("x")``."""

    name = "efcore"
    extensions = CSHARP
    requires = ("[Table(", "DbSet<", ".ToTable(")

    def repo_pass(self) -> _ModelPass:
        return _ModelPass()

    def extract(self, ctx: ScanContext) -> list[Contract]:
        models = _ModelPass()
        models.scan(ctx)
        return models.finish()


__all__ = ["EfCoreDialect"]
