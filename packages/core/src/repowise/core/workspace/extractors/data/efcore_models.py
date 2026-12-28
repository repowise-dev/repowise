"""EF Core models: the table each entity of a ``DbContext`` maps to.

By convention that is the name of the ``DbSet`` property holding the entity. ``[Table]`` on
the entity class or ``ToTable`` in its configuration replaces it, and both usually sit in
another file, so the names are settled once the repo is read. A name without a schema is in
the ``HasDefaultSchema`` of its context.

Tests and samples name only their own contexts.

Ceiling: an entity is known by its class name alone. A replaced name counts for the one
context that holds a class of that name, or for the nearest of several in the directory
tree, and for none when two directories are as near. Of several contexts in one file, a
``ToTable`` counts for the one it is in, and for all when it is in none of them. One in a context
that holds no set of the entity counts for the other parts of that class and the classes that name
it as their base, not for those further down. A set of a type parameter is not read, and ``ToTable``
inside ``UsingEntity<Join>`` does not rename the ``Join`` class. A chain on a variable with a ``{``
in it counts for the entity named last, and a second name for a variable (``var x = order;``) is not
followed. A default schema counts where its context
class writes it as a string, for the ``DbSet`` entities of that class and what it names itself.
"""

from __future__ import annotations

import re
from bisect import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, NamedTuple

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
# A type, and what opens and closes its body. One that ends in a `;` has none.
_TYPE_RE = re.compile(r"\b(class|record|struct|interface)\s+(?!where\b)(\w+)|[{};]")
# What a context configures its model in, whatever base class it has.
_CONFIGURES_MODEL_RE = re.compile(r"\bvoid\s+OnModelCreating\s*\(")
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

# After a table name: a schema that cannot be read, such as `Schemas.Stock`. `null` is none, and
# a lambda configures the table.
_UNREAD_SCHEMA_RE = re.compile(
    r"\s*,\s*(?:(?:schema:|Schema\s*=)(?!\s*null\b)"
    r"|(?!null\b|\w+:|Schema\s*=|(?:static\s+)?\(?\s*\w+\s*\)?\s*=>)\S)"
)
# No schema is read from anything but a whole string.
_DEFAULT_SCHEMA_RE = re.compile(
    r"\.HasDefaultSchema\(\s*(?:(?:schema:\s*)?\"(?P<schema>[^\"\n]+)\"\s*\))?"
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


class _Table(NamedTuple):
    """A table as it is written, and whether that leaves its schema to the context."""

    found: _Found
    bare: bool = True

    def under(self, schema: str | None) -> _Table:
        """This table in a context whose default schema is *schema*."""
        if not (self.bare and schema):
            return self
        name, origin, line = self.found
        return _Table((f"{schema}.{name}", origin, line), bare=False)


class _Type(NamedTuple):
    """A type declaration: where it is, its keyword and name, and what is between that and its body."""

    at: int
    keyword: str
    name: str
    heading: str = ""

    def extends(self, name: str) -> bool:
        """Whether *name* is among its bases."""
        bases = self.heading.partition(":")[2]
        return re.search(rf"\b{name}\b", bases) is not None


@dataclass
class _File:
    """What one file says of tables."""

    ctx: ScanContext
    #: Each table named, the entity its statement or class is about, and the type ``ToTable`` is in.
    named: list[tuple[str | None, _Table, _Type | None]] = field(default_factory=list)
    #: The entities that go by those names, each with its names and the types they are in.
    entities: dict[str, list[tuple[_Table, _Type | None]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    #: Each ``DbSet`` property, by the entity it holds, its context and that one's default schema.
    sets: list[tuple[str, _Table, _Type | None, str | None]] = field(default_factory=list)
    #: The types that configure a model of their own.
    models: set[_Type | None] = field(default_factory=set)


class _Types:
    """The types a file declares, and the default schema each sets.

    What is written in a type's body counts for that type, but not what is in a type nested in it.
    """

    def __init__(self, ctx: ScanContext) -> None:
        self._read_bodies(ctx)
        schemas: dict[_Type | None, set[str | None]] = defaultdict(set)
        for m in code_matches(ctx, _DEFAULT_SCHEMA_RE):
            schemas[self.holder(m.start())].add(m["schema"])
        # One that depends on a condition is not known.
        self._schemas = {t: next(iter(s)) for t, s in schemas.items() if len(s) == 1}
        self.models = {
            self.holder(m.start())
            for m in code_matches(ctx, _CONFIGURES_MODEL_RE)
            if not ctx.in_string(m.start())
        }

    def _read_bodies(self, ctx: ScanContext) -> None:
        """Note at each brace which type's body goes on after it."""
        self._braces: list[int] = []
        self._holders: list[_Type | None] = [None]
        opened: list[_Type | None] = [None]
        declared: _Type | None = None
        named_to = 0
        for m in code_matches(ctx, _TYPE_RE):
            if ctx.in_string(m.start()):
                continue
            if m[1]:
                declared, named_to = _Type(m.start(), m[1], m[2]), m.end()
                continue
            if m[0] == "{":
                if declared:
                    heading = ctx.uncommented[named_to : m.start()]
                    declared = declared._replace(heading=heading)
                opened.append(declared or opened[-1])
            elif m[0] == "}" and len(opened) > 1:
                opened.pop()
            declared = None
            self._braces.append(m.start())
            self._holders.append(opened[-1])

    def holder(self, at: int) -> _Type | None:
        return self._holders[bisect(self._braces, at)]

    def in_interface(self, at: int) -> bool:
        holder = self.holder(at)
        return holder is not None and holder.keyword == "interface"

    def default_schema(self, at: int) -> str | None:
        return self._schemas.get(self.holder(at))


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
    types = _Types(ctx)
    out.models = types.models
    _read_attributes(ctx, out)
    # `.ToTable(` also ends a foreign key in FluentMigrator, whose files name none of these.
    if ctx.has_any(_FLUENT_TOKENS):
        _read_fluent(ctx, out, types)
    _read_sets(ctx, out, types)
    return out


def _named(ctx: ScanContext, m: re.Match[str]) -> _Table:
    line = line_at(ctx.content, m.start("table"))
    table = _Table((_literal(m["table"]), ContractOrigin.EXPLICIT_TABLE, line))
    if m["schema"]:
        return table.under(m["schema"])
    return table._replace(bare=not _UNREAD_SCHEMA_RE.match(ctx.uncommented, m.end("table")))


def _read_attributes(ctx: ScanContext, out: _File) -> None:
    """The tables ``[Table]`` names, and the classes it is on."""
    attribute: _Table | None = None
    for m in code_matches(ctx, _ATTRIBUTE_RE):
        if m["table"]:
            attribute = _named(ctx, m)
            out.named.append((None, attribute, None))
        elif attribute:
            out.named[-1] = (m["declared"], attribute, None)
            out.entities[m["declared"]].append((attribute, None))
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


def _read_fluent(ctx: ScanContext, out: _File, types: _Types) -> None:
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
            table = _named(ctx, m).under(types.default_schema(m.start()))
            entity = _entity_at(ctx, m.start(), variables, last)
            # A part is in its owner's context.
            within = types.holder(m.start())
            out.named.append((last[0] if in_part else entity, table, within))
            if entity and not in_part:
                out.entities[entity].append((table, within))
        else:
            last = (_configured(ctx, m, variables), m.start())
            if last[0]:  # also after a part whose end was not found
                part_end = 0


def _read_sets(ctx: ScanContext, out: _File, types: _Types) -> None:
    """The ``DbSet`` properties of the contexts in *ctx*."""
    parameters = set(_TYPE_PARAMETER_RE.findall(ctx.content))
    for m in code_matches(ctx, _DBSET_RE):
        # The context that implements an interface declares the property again.
        if m["entity"] in parameters or types.in_interface(m.start()):
            continue
        line = line_at(ctx.content, m.start("name"))
        table = _Table((m["name"], ContractOrigin.NAME_CONVENTION, line))
        context, schema = types.holder(m.start()), types.default_schema(m.start())
        out.sets.append((_last(m["entity"]), table, context, schema))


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


#: By file, the contexts in it that hold an entity, each with its default schema.
_Contexts = dict[str, dict[_Type | None, str | None]]
#: By context file, context and entity, the tables the entity goes by instead of the property.
_Renamed = dict[tuple[str, _Type | None, str], list[_Table]]
#: By file, entity it names a table for and type it does so in, the default schemas of the
#: contexts that name counts for.
_Schemas = dict[tuple[str, str | None, _Type | None], set[str | None]]


def _contexts(files: list[_File]) -> dict[str, _Contexts]:
    """The contexts in *files* that hold each entity."""
    out: dict[str, _Contexts] = defaultdict(lambda: defaultdict(dict))
    for file in files:
        for entity, _table, context, schema in file.sets:
            out[entity][file.ctx.rel_path][context] = schema
    return out


def _related(holders: _Contexts, within: _Type) -> _Contexts:
    """The contexts in *holders* that are a part of *within* or name it as their base."""
    kept = {
        path: {
            context: schema
            for context, schema in contexts.items()
            if context and (context.name == within.name or context.extends(within.name))
        }
        for path, contexts in holders.items()
    }
    return {path: contexts for path, contexts in kept.items() if contexts}


def _counts_for(
    holders: _Contexts, file: _File, within: _Type | None
) -> list[tuple[str, _Type | None, str | None]]:
    """The contexts a name written in *file*, in the type *within*, counts for.

    Each with its file and its default schema.
    """
    path = file.ctx.rel_path
    own = holders.get(path, {})
    if within is not None and within in own:
        return [(path, within, own[within])]
    if within is not None and within in file.models:
        # A context names tables for itself, also one that holds the entity in no set.
        holders = _related(holders, within)
        if not holders:
            return []
    near = _nearest(set(holders), path)
    return [(h, context, schema) for h in near for context, schema in holders[h].items()]


def _settle_file(
    file: _File, contexts: dict[str, _Contexts], renamed: _Renamed, schemas: _Schemas
) -> None:
    """Note in *renamed* and *schemas* what the names in *file* say of *contexts*."""
    path = file.ctx.rel_path
    for entity, within in {(e, w) for e, _table, w in file.named if e in contexts}:
        counted = _counts_for(contexts[entity], file, within)
        schemas[path, entity, within].update(schema for _, _, schema in counted)
    for entity in file.entities.keys() & contexts.keys():
        for table, within in file.entities[entity]:
            for holder, context, _ in _counts_for(contexts[entity], file, within):
                renamed[holder, context, entity].append(table)


class _ModelPass:
    """One repo's models, named once every file is read."""

    def __init__(self) -> None:
        self._files: list[_File] = []

    def scan(self, ctx: ScanContext) -> None:
        if not _SNAPSHOT_RE.search(ctx.content):
            self._files.append(_read(ctx))

    def _settle(self) -> tuple[_Renamed, _Schemas]:
        """What the entities of each context go by, and the schemas of the names in each file."""
        sides: dict[bool, list[_File]] = defaultdict(list)
        for file in self._files:
            sides[_is_production(file.ctx.rel_path)].append(file)
        renamed: _Renamed = defaultdict(list)
        schemas: _Schemas = defaultdict(set)
        for files in sides.values():
            contexts = _contexts(files)
            for file in files:
                _settle_file(file, contexts, renamed, schemas)
        return renamed, schemas

    def finish(self) -> list[Contract]:
        renamed, schemas = self._settle()
        out: list[Contract] = []
        for file in self._files:
            path = file.ctx.rel_path
            found: list[_Found] = []
            for entity, table, within in file.named:
                # In each context that holds the entity, or as written.
                defaults = schemas.get((path, entity, within)) or {None}
                found += [table.under(s).found for s in sorted(defaults, key=lambda s: s or "")]
            for entity, table, context, schema in file.sets:
                # The context's service has the table, whichever project names it.
                for held in renamed.get((path, context, entity)) or [table]:
                    name, origin, _ = held.under(schema).found
                    found.append((name, origin, table.found[2]))
            out += dedup_emit(file.ctx, "efcore", found)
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
