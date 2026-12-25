"""EF Core models: the table each entity of a ``DbContext`` maps to.

By convention that is the name of the ``DbSet`` property holding the entity. ``[Table]`` on
the entity class or ``ToTable`` in its configuration replaces it, and both usually sit in
another file, so the names are settled once the repo is read.

Tests and samples name only their own contexts.

Ceiling: an entity is known by its class name alone. A replaced name counts for the one
context that holds a class of that name, or for the nearest of several in the directory
tree, and for none when two directories are as near. A set of a type parameter is not
read, and ``ToTable`` inside ``UsingEntity<Join>`` does not rename the ``Join`` class. A chain on a
variable with a ``{`` in it counts for the entity named last, and a second name for a
variable (``var x = order;``) is not followed.
"""

from __future__ import annotations

import re
from bisect import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from repowise.core.code_origin import NON_SERVING_ORIGINS, is_migration_path, path_origin
from repowise.core.workspace.origins import ContractOrigin

from ..base import ScanContext, line_at
from ..calls import code_matches
from ..langs import CSHARP
from ..strings import match_paren
from .dialect import _Found, dedup_emit

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

# A property, not a method, a parameter or a local: `DbSet<Order> Orders {` or `=>`.
_DBSET_RE = re.compile(r"\bDbSet<\s*(?P<entity>[\w.]+)\s*>\??\s+(?P<name>\w+)\s*(?:\{|=>)")
# A type parameter of `DbSet` must be constrained to a class, so it always has this clause.
_TYPE_PARAMETER_RE = re.compile(r"\bwhere\s+(\w+)\s*:")
_TYPE_RE = re.compile(r"\b(class|record|struct|interface)\s+(?!where\b)\w+")
# EF's own record of the model at one migration, with the names of that day.
_SNAPSHOT_RE = re.compile(r":\s*ModelSnapshot\b|\bBuildTargetModel\s*\(")

# A whole argument: `"app_" + suffix` names no table that can be read.
_TABLE = r"(?P<table>\"[^\"\n]+\"|nameof\([\w.\s]+\))(?=\s*[,)])"

# `[Table]` and the class it is on, in the order they are written.
_ATTRIBUTE_RE = re.compile(
    r"\[Table\(\s*(?:name:\s*)?" + _TABLE + r"(?:\s*,\s*Schema\s*=\s*\"(?P<schema>[^\"\n]+)\")?"
    r"|\b(?:class|struct|record(?:\s+(?:class|struct))?)\s+(?!where\b)(?P<declared>\w+)"
)
# `ToTable`, and what says which entity it is for, in the order they are written.
_FLUENT_RE = re.compile(
    r"\.ToTable\(\s*(?:name:\s*)?" + _TABLE + r"(?:\s*,\s*(?:schema:\s*)?\"(?P<schema>[^\"\n]+)\")?"
    r"|\b(?:IEntityTypeConfiguration|EntityTypeBuilder|Entity)<\s*(?P<configured>[\w.]+)\s*>"
    r"|\.Entity\(\s*(?:typeof\(\s*(?P<typed>[\w.]+)\s*\)|\"(?P<quoted>[^\"\n]+)\")?"
    # A part configured in a method of its own.
    r"|\bOwnedNavigationBuilder<[^>\n]*>"
    # The table of a join or of an owned part, not the entity's own.
    r"|\b(?P<other>UsingEntity|OwnsOne|OwnsMany)\b"
)

# The variable or parameter that holds a configuration: `var order = b.Entity<Order>()`,
# `Entity<Order>(order => ` or `EntityTypeBuilder<Order> order`.
_ASSIGNED_RE = re.compile(r"(\w+)\s*=\s*[\w.()\s]*$")
_PARAMETER_RE = re.compile(
    r"\s*(?:[\w.]+\s*)?[(,]\s*(?:\w+:\s*)?(?:static\s+)?(?:\(\s*)?(\w+)\s*\)?\s*=>"
    r"|\??\s*(\w+)\s*(?:[,);]|=(?!>))"
)
# After a `}` in the middle of a chain: `HasKey(o => new { o.X }).ToTable(`.
_CHAIN_GOES_ON_RE = re.compile(r"\s*[),]")
_CALLED_ON_RE = re.compile(r"\b(\w+)\s*[!?]?\s*\.")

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
    #: The entities those names are for, each with its names.
    entities: dict[str, list[_Found]] = field(default_factory=lambda: defaultdict(list))
    #: Each ``DbSet`` property, by the entity it holds.
    sets: list[tuple[str, _Found]] = field(default_factory=list)


def _part_end(ctx: ScanContext, other: re.Match[str]) -> int:
    """Where what follows a join or an owned part is about the entity again.

    ``OwnsOne`` and ``OwnsMany`` return the entity's own builder when given a second lambda,
    which configures the part. Otherwise the part lasts to the end of the statement, as it
    does for ``UsingEntity``, whose overloads return one builder or the other.
    """
    content = ctx.uncommented
    opened = content.find("(", other.end())
    closed = match_paren(content, opened, len(content)) if opened >= 0 else -1
    if closed < 0:
        return len(content)
    if other["other"] != "UsingEntity" and content.count("=>", opened, closed) > 1:
        return closed
    end = content.find(";", closed)
    return end if end >= 0 else len(content)


def _read(ctx: ScanContext) -> _File:
    out = _File(ctx)
    _read_attributes(ctx, out)
    # `.ToTable(` also ends a foreign key in FluentMigrator, whose files name none of these.
    if ctx.has_any(_FLUENT_TOKENS):
        _read_fluent(ctx, out)
    _read_sets(ctx, out)
    return out


def _named(ctx: ScanContext, m: re.Match[str]) -> _Found:
    table, schema = _literal(m["table"]), m["schema"]
    line = line_at(ctx.content, m.start("table"))
    return f"{schema}.{table}" if schema else table, ContractOrigin.EXPLICIT_TABLE, line


def _read_attributes(ctx: ScanContext, out: _File) -> None:
    """The tables ``[Table]`` names, and the classes it is on."""
    attribute: _Found | None = None
    for m in code_matches(ctx, _ATTRIBUTE_RE):
        if m["table"]:
            attribute = _named(ctx, m)
            out.named.append(attribute)
        elif attribute:
            out.entities[m["declared"]].append(attribute)
            attribute = None


def _holders(ctx: ScanContext, configured: re.Match[str]) -> list[str]:
    """The variable and the parameter that *configured*'s builder goes by."""
    content = ctx.uncommented
    start, end = configured.span()
    assigned = _ASSIGNED_RE.search(content, max(0, start - 120), start)
    parameter = _PARAMETER_RE.match(content, end)
    return [name for m in (assigned, parameter) if m for name in m.groups() if name]


def _configured(ctx: ScanContext, m: re.Match[str], variables: dict[str, str]) -> str | None:
    """The entity *m* configures, noted in *variables* under each name its builder goes by.

    None for an owned part, or ``Entity(name)`` with a variable.
    """
    name = m["configured"] or m["typed"] or m["quoted"]
    entity = _last(name) if name else None
    for holder in _holders(ctx, m):
        if entity:
            variables[holder] = entity
        else:
            variables.pop(holder, None)
    return entity


def _statement_start(ctx: ScanContext, at: int) -> int:
    end = at
    while True:
        end = max(ctx.uncommented.rfind(c, 0, end) for c in ";{}")
        if end < 0 or not ctx.in_string(end):
            return end + 1


def _entity_at(
    ctx: ScanContext, at: int, variables: dict[str, str], last: tuple[str | None, int]
) -> str | None:
    """The entity a ``ToTable`` at *at* is for; *last* is the one named last, and where."""
    entity, named_at = last
    start = _statement_start(ctx, at)
    if named_at >= start:
        return entity  # the statement says its entity itself
    if _CHAIN_GOES_ON_RE.match(ctx.uncommented, start):
        return entity
    # Calls on a variable: `b.ToTable(`, `if (postgres) b.ToTable(`. A name that is not in
    # *variables* is some other builder's.
    called_on = _CALLED_ON_RE.findall(ctx.uncommented, start, at + 1)
    return next((variables[name] for name in called_on if name in variables), None)


def _read_fluent(ctx: ScanContext, out: _File) -> None:
    """The tables ``ToTable`` names, and the entities they are for."""
    variables: dict[str, str] = {}
    last: tuple[str | None, int] = (None, 0)
    part_end = 0
    for m in code_matches(ctx, _FLUENT_RE):
        in_part = m.start() < part_end
        if m["other"]:
            # A part inside another ends with it.
            part_end = part_end if in_part else _part_end(ctx, m)
        elif m["table"]:
            found = _named(ctx, m)
            out.named.append(found)
            entity = _entity_at(ctx, m.start(), variables, last)
            if entity and not in_part:
                out.entities[entity].append(found)
        else:
            last = (_configured(ctx, m, variables), m.start())
            if last[0]:  # also after a part whose end was not found
                part_end = 0


def _read_sets(ctx: ScanContext, out: _File) -> None:
    """The ``DbSet`` properties of the contexts in *ctx*."""
    types = [(m.start(), m[1]) for m in code_matches(ctx, _TYPE_RE) if not ctx.in_string(m.start())]
    parameters = set(_TYPE_PARAMETER_RE.findall(ctx.content))
    for m in code_matches(ctx, _DBSET_RE):
        holder = bisect(types, (m.start(), "")) - 1
        # The context that implements an interface declares the property again.
        if m["entity"] in parameters or (holder >= 0 and types[holder][1] == "interface"):
            continue
        line = line_at(ctx.content, m.start("name"))
        found = (m["name"], ContractOrigin.NAME_CONVENTION, line)
        out.sets.append((_last(m["entity"]), found))


def _shared_parents(a: str, b: str) -> int:
    """How many directories *a* and *b* have in common from the top."""
    shared = 0
    for x, y in zip(PurePosixPath(a).parts[:-1], PurePosixPath(b).parts[:-1], strict=False):
        if x != y:
            break
        shared += 1
    return shared


def _nearest(holders: set[str], path: str) -> set[str]:
    """The context files a name written in *path* counts for."""
    if path in holders:
        return {path}
    shared = {h: _shared_parents(h, path) for h in holders}
    near = {h for h, count in shared.items() if count == max(shared.values())}
    return near if len({PurePosixPath(h).parent for h in near}) == 1 else set()


def _is_production(path: str) -> bool:
    """Whether *path*'s tables are kept: a migration is, whatever its origin."""
    return is_migration_path(path) or path_origin(path) not in NON_SERVING_ORIGINS


class _ModelPass:
    """One repo's models, named once every file is read."""

    def __init__(self) -> None:
        self._files: list[_File] = []

    def scan(self, ctx: ScanContext) -> None:
        if not _SNAPSHOT_RE.search(ctx.content):
            self._files.append(_read(ctx))

    def _renamed(self) -> dict[tuple[str, str], list[_Found]]:
        """The tables of each context file and entity that go by more than the property."""
        sides: dict[bool, list[_File]] = defaultdict(list)
        for file in self._files:
            sides[_is_production(file.ctx.rel_path)].append(file)
        out: dict[tuple[str, str], list[_Found]] = defaultdict(list)
        for files in sides.values():
            holders: dict[str, set[str]] = defaultdict(set)
            for file in files:
                for entity, _found in file.sets:
                    holders[entity].add(file.ctx.rel_path)
            for file in files:
                for entity in file.entities & holders.keys():
                    for holder in _nearest(holders[entity], file.ctx.rel_path):
                        out[holder, entity] += file.entities[entity]
        return out

    def finish(self) -> list[Contract]:
        renamed = self._renamed()
        out: list[Contract] = []
        for file in self._files:
            held = []
            for entity, (name, origin, line) in file.sets:
                tables = renamed.get((file.ctx.rel_path, entity))
                # The context's service has the table, whichever project names it.
                held += [(t, o, line) for t, o, _ in tables] if tables else [(name, origin, line)]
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
