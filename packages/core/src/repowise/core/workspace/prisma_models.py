"""Prisma models, read from a repository's ``.prisma`` files: the one Prisma model reader.

A model's table is its ``@@map("users")`` name, else the model's own name
(``@@schema("x")`` qualifies it); a scalar field's column is its
``@map("full_name")`` name, else the field's own. A view reads like a model.
What a statement needs is kept: the columns Prisma selects (every scalar field
but ``Unsupported(...)`` and ``@ignore`` ones), the ones it fills on insert
(a client-side ``@default`` and ``@updatedAt``), each relation's key columns
on either side, the implicit many-to-many tables (``_AToB``, columns ``A`` and
``B``), and the datasource's ``relationMode``. The query client calls a
model through its delegate: the model's name with its first letter lowered.

Several schema files (a ``prisma/schema/`` folder) are one schema. A model two
files declare differently is no answer (:meth:`PrismaSchema.model` is None for
it), so a call on it never names one table.

The contract reader (``extractors/data/prisma.py``) keeps its own per-file
model-to-table regex beside the other languages' table dialects.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field

from .unread_files import UnreadFiles

_BLOCK_RE = re.compile(
    r"^[ \t]*(model|view|enum|type|datasource|generator)[ \t]+(\w+)[ \t]*\{", re.M
)
_BLOCK_END_RE = re.compile(r"^[ \t]*\}", re.M)
_FIELD_RE = re.compile(r"^[ \t]*(\w+)[ \t]+(\w+(?:\([^)]*\))?)(\[\])?(\?)?(.*)$")
_STRING_ARG_RE = re.compile(r"""^\(\s*(?:name\s*:\s*)?"([^"]*)"\s*\)""")
_LIST_ARG_RE = re.compile(r"\b(fields|references)\s*:\s*\[([^\]]*)\]")
_SETTING_RE = re.compile(r"""^[ \t]*(\w+)[ \t]*=[ \t]*(.+?)[ \t]*$""", re.M)
#: ``@default`` values the database fills, so Prisma sends no column for them.
_DATABASE_DEFAULTS = ("autoincrement(", "dbgenerated(", "sequence(")


@dataclass(frozen=True)
class PrismaRelation:
    """A relation field's target and how it joins (``fields`` / ``references``
    are field names, on this side and the target's; empty on the side that
    holds no key)."""

    target: str
    name: str | None = None
    fields: tuple[str, ...] = ()
    references: tuple[str, ...] = ()
    is_list: bool = False


@dataclass(frozen=True)
class PrismaField:
    name: str
    type: str
    column: str
    optional: bool = False
    is_list: bool = False
    #: Filled by the client on insert (a client-side ``@default`` or ``@updatedAt``).
    filled: bool = False
    updated_at: bool = False
    relation: PrismaRelation | None = None


@dataclass(frozen=True)
class PrismaModel:
    name: str
    table: str
    path: str
    line: int
    schema: str | None = None
    scalars: tuple[PrismaField, ...] = ()
    relations: tuple[PrismaField, ...] = ()
    #: The id fields' names (``@id``, or ``@@id([...])``).
    ids: frozenset[str] = frozenset()

    @property
    def columns(self) -> frozenset[str]:
        """Every column a plain find selects."""
        return frozenset(f.column for f in self.scalars)

    def column(self, field_name: str) -> str | None:
        """The column of scalar field *field_name*; None for any other name."""
        return next((f.column for f in self.scalars if f.name == field_name), None)

    def relation(self, field_name: str) -> PrismaField | None:
        return next((f for f in self.relations if f.name == field_name), None)

    @property
    def filled(self) -> frozenset[str]:
        """Columns every insert carries whatever its data says."""
        return frozenset(f.column for f in self.scalars if f.filled)

    @property
    def updated(self) -> frozenset[str]:
        """Columns every update carries (``@updatedAt``)."""
        return frozenset(f.column for f in self.scalars if f.updated_at)


@dataclass(frozen=True)
class JoinTable:
    """An implicit many-to-many's table: ``A`` holds the key of the model whose
    name sorts first, ``B`` the other's."""

    table: str
    a: str
    b: str


@dataclass
class PrismaSchema:
    """Every model of a repository's ``.prisma`` files."""

    models: dict[str, PrismaModel | None] = field(default_factory=dict)
    #: ``relationMode = "prisma"``: the client emulates referential actions,
    #: so a write also sends statements on related tables.
    emulated_relations: bool = False
    #: ``previewFeatures`` holds ``relationJoins``: relation loads may join into the parent's statement.
    relation_joins: bool = False
    files: tuple[str, ...] = ()
    #: :meth:`reach` by model name: hundreds of calls ask for the same few models.
    _reached: dict[str, list[tuple[str | None, str | None, frozenset[str]]]] = field(
        default_factory=dict, init=False, repr=False, compare=False
    )

    def model(self, name: str) -> PrismaModel | None:
        return self.models.get(name)

    def delegate(self, name: str) -> tuple[bool, PrismaModel | None]:
        """``(known, model)`` for a client delegate name (``websiteEvent``):
        known False when no model is called that; model None when two schema
        files declare it differently."""
        for model_name, model in self.models.items():
            if model_name[:1].lower() + model_name[1:] == name:
                return True, model
        return False, None

    def join_table(self, owner: PrismaModel, rel: PrismaField) -> JoinTable | None:
        """The implicit many-to-many table *rel* goes through; None for any other relation."""
        info = rel.relation
        if info is None or not rel.is_list or info.fields:
            return None
        target = self.model(info.target)
        back = _opposite(owner, rel, target) if target is not None else None
        if back is None or not back.is_list:
            return None
        first, second = sorted((owner.name, info.target))
        name = info.name or f"{first}To{second}"
        return JoinTable(f"_{name}", "A", "B")

    def key_columns(self, owner: PrismaModel, rel: PrismaField) -> frozenset[str] | None:
        """The target's columns a load of *rel* filters on (``WHERE target.fk IN
        (...)``, or the target's referenced key); None when the reader cannot tell."""
        info = rel.relation
        target = self.model(info.target) if info is not None else None
        if info is None or target is None:
            return None
        if info.references:
            cols = [target.column(r) for r in info.references]
        else:
            back = _opposite(owner, rel, target)
            if back is None or back.relation is None:
                return None
            if not back.relation.fields:
                join = self.join_table(owner, rel)
                if join is None:
                    return None
                # Through the join table: the target loads by its own key.
                cols = [target.column(r) for r in _ids(target)]
            else:
                cols = [target.column(f) for f in back.relation.fields]
        return frozenset(c for c in cols if c is not None) if all(cols) and cols else None

    def reach(self, model: PrismaModel) -> list[tuple[str | None, str | None, frozenset[str]]]:
        """``(table, schema, key columns)`` of *model* and of everything its
        relations reach, join tables included: what one call on it may send
        statements on. The key columns are a table's ids and foreign keys (a
        nested write reads those); a table None is one two files declare
        differently (any table)."""
        if model.name not in self._reached:
            self._reached[model.name] = self._reach(model)
        return self._reached[model.name]

    def _reach(self, model: PrismaModel) -> list[tuple[str | None, str | None, frozenset[str]]]:
        seen: set[str] = set()
        out: dict[str | None, tuple[str | None, frozenset[str]]] = {}
        todo = [model]
        while todo:
            m = todo.pop()
            if m.name in seen:
                continue
            seen.add(m.name)
            fks = {
                c
                for r in m.relations
                if r.relation
                for c in (m.column(f) for f in r.relation.fields)
                if c
            }
            ids = {c for c in (m.column(i) for i in m.ids) if c}
            out[m.table.lower()] = (m.schema, frozenset(ids | fks))
            for rel in m.relations:
                join = self.join_table(m, rel)
                if join is not None:
                    out[join.table.lower()] = (m.schema, frozenset({join.a, join.b}))
                target = self.model(rel.relation.target) if rel.relation else None
                if target is not None:
                    todo.append(target)
                elif rel.relation and rel.relation.target in self.models:
                    out[None] = (None, frozenset())
        return sorted(((t, s, k) for t, (s, k) in out.items()), key=lambda x: x[0] or "")


def _ids(model: PrismaModel) -> list[str]:
    return [f.name for f in model.scalars if f.name in model.ids]


def _opposite(owner: PrismaModel, rel: PrismaField, target: PrismaModel) -> PrismaField | None:
    """The relation field on *target* that is *rel*'s other side (one only)."""
    info = rel.relation
    assert info is not None
    found = [
        f
        for f in target.relations
        if f.relation is not None
        and f.relation.target == owner.name
        and f.relation.name == info.name
        and (f is not rel)
    ]
    return found[0] if len(found) == 1 else None


def _strip_comments(text: str) -> str:
    out = []
    for line in text.splitlines():
        cut = _comment_at(line)
        out.append(line[:cut] if cut is not None else line)
    return "\n".join(out)


def _comment_at(line: str) -> int | None:
    quoted = False
    for i, ch in enumerate(line):
        if ch == '"' and (i == 0 or line[i - 1] != "\\"):
            quoted = not quoted
        elif not quoted and line.startswith("//", i):
            return i
    return None


def _attribute(rest: str, name: str) -> str | None:
    """The argument text of attribute ``@name(...)`` in *rest* (``""`` for a bare ``@name``)."""
    for m in re.finditer(rf"@{re.escape(name)}\b", rest):
        if rest[m.start() - 1 : m.start()] == "@":
            continue  # a block attribute (@@map)
        tail = rest[m.end() :]
        if not tail.startswith("("):
            return ""
        depth = 0
        for i, ch in enumerate(tail):
            depth += ch == "("
            depth -= ch == ")"
            if depth == 0:
                return tail[: i + 1]
        return None
    return None


def _names(text: str) -> tuple[str, ...]:
    return tuple(n.strip().split("(")[0].strip() for n in text.split(",") if n.strip())


def _blocks(text: str) -> Iterator[tuple[str, str, str, int]]:
    for m in _BLOCK_RE.finditer(text):
        end = _BLOCK_END_RE.search(text, m.end())
        body = text[m.end() : end.start() if end else len(text)]
        yield m.group(1), m.group(2), body, text.count("\n", 0, m.start(2)) + 1


def _read_model(
    kind_name: str, body: str, path: str, line: int, types: frozenset[str], models: frozenset[str]
) -> PrismaModel | None:
    if re.search(r"^[ \t]*@@ignore\b", body, re.M):
        return None
    mapped = re.search(r"""^[ \t]*@@map\(\s*(?:name\s*:\s*)?"([^"]+)"\s*\)""", body, re.M)
    schema = re.search(r"""^[ \t]*@@schema\(\s*"([^"]+)"\s*\)""", body, re.M)
    block_id = re.search(r"^[ \t]*@@id\(\s*(?:fields\s*:\s*)?\[([^\]]*)\]", body, re.M)
    scalars: list[PrismaField] = []
    relations: list[PrismaField] = []
    ids: set[str] = set(_names(block_id.group(1))) if block_id else set()
    for raw in body.splitlines():
        read = _read_field(raw, types, models)
        if read is None:
            continue
        prisma_field, is_id = read
        if is_id:
            ids.add(prisma_field.name)
        (relations if prisma_field.relation is not None else scalars).append(prisma_field)
    return PrismaModel(
        kind_name,
        mapped.group(1) if mapped else kind_name,
        path,
        line,
        schema.group(1) if schema else None,
        tuple(scalars),
        tuple(relations),
        frozenset(ids),
    )


def _read_field(
    raw: str, types: frozenset[str], models: frozenset[str]
) -> tuple[PrismaField, bool] | None:
    """``(field, whether it is an @id)`` for one body line; None for a line
    that declares no field a statement reads (an attribute, an ``@ignore``,
    an ``Unsupported(...)`` or a composite type)."""
    m = _FIELD_RE.match(raw)
    if m is None or raw.strip().startswith("@"):
        return None
    name, ftype, is_list, optional, rest = m.groups()
    if _attribute(rest, "ignore") is not None or ftype.startswith("Unsupported") or ftype in types:
        return None
    is_id = _attribute(rest, "id") is not None
    if ftype in models:
        return _relation_field(name, ftype, bool(is_list), bool(optional), rest), is_id
    return _scalar_field(name, ftype, bool(is_list), bool(optional), rest), is_id


def _relation_field(name: str, ftype: str, is_list: bool, optional: bool, rest: str) -> PrismaField:
    rel_args = _attribute(rest, "relation") or ""
    named = re.search(r"""^\(\s*(?:name\s*:\s*)?"([^"]*)\"""", rel_args)
    lists = dict(_LIST_ARG_RE.findall(rel_args))
    return PrismaField(
        name,
        ftype,
        name,
        optional,
        is_list,
        relation=PrismaRelation(
            ftype,
            named.group(1) if named else None,
            _names(lists.get("fields", "")),
            _names(lists.get("references", "")),
            is_list,
        ),
    )


def _scalar_field(name: str, ftype: str, is_list: bool, optional: bool, rest: str) -> PrismaField:
    col = _STRING_ARG_RE.match(_attribute(rest, "map") or "")
    default = _attribute(rest, "default")
    updated = _attribute(rest, "updatedAt") is not None
    filled = updated or (default is not None and not any(d in default for d in _DATABASE_DEFAULTS))
    return PrismaField(
        name,
        ftype,
        col.group(1) if col else name,
        optional,
        is_list,
        filled,
        updated,
    )


def read_prisma_schema(texts: Mapping[str, str], unread: UnreadFiles) -> PrismaSchema | None:
    """The models of every ``.prisma`` file in *texts* (``rel path -> source``);
    None when no file declares a model. Of the files of *unread* only the names count."""
    files = {p: _strip_comments(t) for p, t in texts.items() if p.lower().endswith(".prisma")}
    if not any("model" in t for t in files.values()):
        return None
    out = PrismaSchema(files=tuple(sorted(files)))
    types, names = _read_settings(out, files, unread)
    for path, text in sorted(files.items()):
        if path in unread:
            continue
        with unread.reading(path):
            for kind, name, body, line in _blocks(text):
                if kind not in ("model", "view"):
                    continue
                model = _read_model(name, body, path, line, frozenset(types), frozenset(names))
                if model is not None:
                    _add_model(out, name, model)
    return out if out.models else None


def _read_settings(
    out: PrismaSchema, files: Mapping[str, str], unread: UnreadFiles
) -> tuple[set[str], set[str]]:
    """The composite type and model names *files* declare; the datasource's
    ``relationMode`` and the generator's ``relationJoins`` go on *out*."""
    types: set[str] = set()
    names: set[str] = set()
    for path, text in files.items():
        if path in unread:
            found = _BLOCK_RE.findall(text)
            types.update(name for kind, name in found if kind == "type")
            names.update(name for kind, name in found if kind in ("model", "view"))
            _add_settings(out, text)
            continue
        with unread.reading(path):
            for kind, name, body, _line in _blocks(text):
                if kind == "type":
                    types.add(name)
                elif kind in ("model", "view"):
                    names.add(name)
                elif kind in ("datasource", "generator"):
                    _add_settings(out, body)
    return types, names


def _add_settings(out: PrismaSchema, body: str) -> None:
    for key, value in _SETTING_RE.findall(body):
        out.emulated_relations |= key == "relationMode" and value.strip('"') == "prisma"
        out.relation_joins |= key == "previewFeatures" and "relationJoins" in value


def _add_model(out: PrismaSchema, name: str, model: PrismaModel) -> None:
    """Add *model* to *out*; a model two files declare differently is None."""
    if name in out.models and _same(out.models[name], model) is False:
        out.models[name] = None
    else:
        out.models.setdefault(name, model)


def _same(a: PrismaModel | None, b: PrismaModel) -> bool:
    return a is not None and (a.table, a.schema, a.scalars, a.relations) == (
        b.table,
        b.schema,
        b.scalars,
        b.relations,
    )


__all__ = [
    "JoinTable",
    "PrismaField",
    "PrismaModel",
    "PrismaRelation",
    "PrismaSchema",
    "read_prisma_schema",
]
