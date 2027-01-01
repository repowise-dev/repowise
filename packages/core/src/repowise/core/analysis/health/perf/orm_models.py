"""Cross-file model index for the static N+1 and table-scale checks.

Django FK/O2O/M2M relations and custom managers are read here; SQLAlchemy
models come from the one SQLAlchemy reader
(:mod:`repowise.core.workspace.sqlalchemy_models`), keyed by where each class
is declared, so two classes of one name keep their own relationships.

Built once per :func:`..lazy_load.collect_lazy_loads` call from every parsed
Python file of the repo (not only the changed ones an incremental update
walks), because a lazy access in file A can only be typed against a model
declared in file B. Byte-prefiltered so a repo with no ORM pays nothing.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.pyparse import parse_python

from ..complexity.ast_utils import _node_text
from .reduction_idioms import field_text, ident, walk

log = structlog.get_logger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from tree_sitter import Node

    from repowise.core.workspace.sqlalchemy_models import Models, Relationship

    from ..source_reader import SourceReader

# Byte prefilter: only a file mentioning one of these is worth parsing for Django.
_RELATION_HINTS: tuple[bytes, ...] = (b"ForeignKey(", b"OneToOneField(", b"ManyToManyField(")

# A manager or queryset class that eager-loads is found by these, even with no relation.
_MANAGER_HINTS: tuple[bytes, ...] = (b"get_queryset",)
_EAGER_QUERYSET_CALLS = frozenset({"select_related", "prefetch_related"})

_DJANGO_FORWARD_KIND = {
    "ForeignKey": "object",
    "OneToOneField": "object",
    "ManyToManyField": "collection",
}
# SQLAlchemy ``lazy=`` values: loaded on first access (a query per row), or with the rows.
_SA_LAZY = frozenset({"select", "dynamic", True})
_SA_EAGER = frozenset(
    {
        "joined", "selectin", "subquery", "immediate", "raise", "raise_on_sql", "noload",
        "write_only", False, None,
    }
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class Relation:
    target: str | None
    orm: str  # "sqlalchemy" | "django"
    kind: str  # "object" | "collection"
    lazy: bool


_UNREAD = ("unread", "", "")


@dataclass(frozen=True, slots=True)
class ModelIndex:
    # Django models by class name, and their relations.
    relations: dict[str, dict[str, Relation]]
    models: frozenset[str]
    # Models whose ``objects`` manager (or queryset) class, defined in this repo, has a
    # ``get_queryset`` that select_related / prefetch_related: the caller's chain hides it.
    custom_managers: frozenset[str] = frozenset()
    # SQLAlchemy models by class name: their column names, ``__tablename__`` and the
    # tables (or models) their ``ForeignKey`` columns point at, lower-cased. Two
    # classes of one name pool what they declare: a loop names its tables by name.
    columns: dict[str, frozenset[str]] = field(default_factory=dict)
    table_names: dict[str, str] = field(default_factory=dict)
    foreign_tables: dict[str, frozenset[str]] = field(default_factory=dict)
    # The repo's SQLAlchemy models, or None when it declares none.
    sqlalchemy: Models | None = None
    # What the loops judged with this index asked it, by file (``model_reads``): the kind,
    # the model and the attribute, or ``""`` for the model itself. ``_UNREAD`` is a file
    # that could not be read, so its questions are not known.
    asked: dict[str, set[tuple[str, str, str]]] = field(default_factory=dict)

    def note(self, path: str, kind: str, name: str = "", attr: str = "") -> None:
        self.asked.setdefault(path, set()).add((kind, name, attr))

    def django_model(self, name: str) -> bool:
        """Whether rows of the Django model *name* load no relation on their own."""
        return name in self.models and name not in self.custom_managers

    def sqlalchemy_model(self, path: str, name: str) -> str | None:
        """The key (``path::Class``) of the mapped class *name* spells in the
        file at *path*: defined there, imported, or the one model of that name."""
        if self.sqlalchemy is None:
            return None
        mod = self.sqlalchemy.repo.module(path)
        model = self.sqlalchemy.named(mod, name) if mod is not None else None
        return model.key if model is not None and model.mapped else None

    def sqlalchemy_relations(self, key: str) -> dict[str, Relation]:
        """The relationships an instance of the model at *key* has (its own,
        its mixins' and its mapped bases'), the ones whose ``lazy=`` is read."""
        if self.sqlalchemy is None:
            return {}
        out = {}
        for attr, rel in self.sqlalchemy.relationships_of(key).items():
            relation = _sa_relation(rel)
            if relation is not None:
                out[attr] = relation
        return out


def _sa_relation(rel: Relationship) -> Relation | None:
    """The reader's relationship as a lazy-load relation; None for a ``lazy=`` not read."""
    if rel.lazy in _SA_LAZY:
        lazy = True
    elif rel.lazy in _SA_EAGER:
        lazy = False
    else:
        return None
    kind = "object" if rel.scalar else "collection"
    return Relation(target=rel.target, orm="sqlalchemy", kind=kind, lazy=lazy)


@dataclass
class _RawClass:
    relations: dict[str, Relation] = field(default_factory=dict)
    bases: list[str] = field(default_factory=list)
    manager_names: set[str] = field(default_factory=set)
    eager_queryset: bool = False


# -- literal readers -----------------------------------------------------------


def _string_content(node: Node | None) -> str | None:
    if node is None or node.type != "string":
        return None
    parts = [c.text.decode("utf-8", "replace") for c in node.children if c.type == "string_content"]
    return "".join(parts) if parts else None


def _target_name(node: Node | None) -> str | None:
    """The last dotted segment of a string literal / identifier / attribute."""
    text = _string_content(node)
    if text is not None:
        return text.rsplit(".", 1)[-1] or None
    if node is not None and node.type in ("identifier", "attribute"):
        raw = _node_text(node)
        return raw.rsplit(".", 1)[-1] if raw else None
    return None


def _callee_last_segment(call: Node) -> str | None:
    fn = call.child_by_field_name("function")
    if fn is None:
        return None
    text = _node_text(fn)
    return text.rsplit(".", 1)[-1] if text else None


def _call_args(call: Node) -> tuple[list[Node], dict[str, Node]]:
    args = call.child_by_field_name("arguments")
    positional: list[Node] = []
    kwargs: dict[str, Node] = {}
    for a in args.children if args is not None else ():
        if not a.is_named:
            continue
        if a.type == "keyword_argument":
            name = field_text(a, "name")
            value = a.child_by_field_name("value")
            if name and value is not None:
                kwargs[name] = value
        else:
            positional.append(a)
    return positional, kwargs


def _class_bases(node: Node) -> list[str]:
    args = node.child_by_field_name("superclasses")
    out: list[str] = []
    for c in args.children if args is not None else ():
        if not c.is_named or c.type == "keyword_argument":
            continue
        text = _node_text(c)
        if text:
            out.append(text.rsplit(".", 1)[-1])
    return out


# -- Django ------------------------------------------------------------------------


def _django_target(positional: list[Node], kwargs: dict[str, Node], declaring: str) -> str | None:
    arg = positional[0] if positional else kwargs.get("to")
    if arg is None:
        return None
    text = _string_content(arg)
    if text is not None:
        return declaring if text == "self" else text.rsplit(".", 1)[-1]
    if arg.type in ("identifier", "attribute"):
        raw = _node_text(arg)
        return raw.rsplit(".", 1)[-1] if raw else None
    return None


def _django_reverse_name(kwargs: dict[str, Node], declaring: str, ctor: str) -> str | None:
    value = kwargs.get("related_name")
    if value is not None:
        text = _string_content(value)
        if text is None or "%(" in text or text == "+" or text.endswith("+"):
            return None
        return text
    lower = declaring.lower()
    return lower if ctor == "OneToOneField" else f"{lower}_set"


def _django_relation_from_assignment(
    stmt: Node, declaring: str, is_django_file: bool
) -> tuple[str, Relation, tuple[str, str, Relation] | None] | None:
    if not is_django_file:
        return None
    attr = ident(stmt.child_by_field_name("left"))
    right = stmt.child_by_field_name("right")
    if attr is None or right is None or right.type != "call":
        return None
    ctor = _callee_last_segment(right)
    if ctor not in _DJANGO_FORWARD_KIND:
        return None
    positional, kwargs = _call_args(right)
    target = _django_target(positional, kwargs, declaring)
    relation = Relation(target=target, orm="django", kind=_DJANGO_FORWARD_KIND[ctor], lazy=True)
    pending = None
    reverse_name = _django_reverse_name(kwargs, declaring, ctor)
    if target is not None and reverse_name:
        reverse_kind = "object" if ctor == "OneToOneField" else "collection"
        reverse = Relation(target=declaring, orm="django", kind=reverse_kind, lazy=True)
        pending = (target, reverse_name, reverse)
    return attr, relation, pending


# -- per-file scan + cross-file merge ---------------------------------------------


def _manager_names(stmt: Node) -> set[str]:
    """Every name in ``objects = X()`` / ``X.as_manager()`` / ``X.from_queryset(Y)()``."""
    right = stmt.child_by_field_name("right")
    if ident(stmt.child_by_field_name("left")) != "objects" or right is None:
        return set()
    return {name for n in walk(right) if (name := ident(n))}


def _has_eager_get_queryset(node: Node) -> bool:
    """A ``get_queryset`` in this class body that select_related / prefetch_related."""
    body = node.child_by_field_name("body")
    return body is not None and any(
        fn.type == "function_definition"
        and field_text(fn, "name") == "get_queryset"
        and any(
            c.type == "call" and _callee_last_segment(c) in _EAGER_QUERYSET_CALLS for c in walk(fn)
        )
        for fn in walk(body)
    )


def _scan_class_body(node: Node, name: str, is_django_file: bool, pending: list) -> _RawClass:
    body = node.child_by_field_name("body")
    rc = _RawClass(bases=_class_bases(node), eager_queryset=_has_eager_get_queryset(node))
    for raw_stmt in body.children if body is not None else ():
        if not raw_stmt.is_named:
            continue
        stmt = (
            next((c for c in raw_stmt.children if c.is_named), raw_stmt)
            if raw_stmt.type == "expression_statement"
            else raw_stmt
        )
        if stmt.type != "assignment":
            continue
        if names := _manager_names(stmt):
            rc.manager_names |= names
            continue
        result = _django_relation_from_assignment(stmt, name, is_django_file)
        if result is None:
            continue
        attr, relation, added = result
        rc.relations[attr] = relation
        if added is not None:
            pending.append(added)
    return rc


def _scan_file(
    abs_path: str, language: str, source: bytes, pending: list
) -> dict[str, _RawClass] | None:
    from ..dataflow.parsing import parse_source  # deferred: dataflow imports perf

    parsed = parse_source(abs_path, language, source)
    if parsed is None:
        return None
    root, _lmap = parsed
    is_django_file = b"django" in source
    classes: dict[str, _RawClass] = {}
    for node in walk(root):
        if node.type != "class_definition":
            continue
        name = field_text(node, "name")
        if not name:
            continue
        rc = _scan_class_body(node, name, is_django_file, pending)
        existing = classes.get(name)
        if existing is None:
            classes[name] = rc
        else:
            existing.relations.update(rc.relations)
            existing.bases.extend(rc.bases)
            existing.manager_names |= rc.manager_names
            existing.eager_queryset |= rc.eager_queryset
    return classes


_Merged = dict[str, tuple[dict[str, Relation], list[str]]]


def _merge_collisions(raw: dict[str, list[_RawClass]]) -> _Merged:
    merged: _Merged = {}
    for name, occurrences in raw.items():
        bases = [b for rc in occurrences for b in rc.bases]
        if len(occurrences) == 1:
            merged[name] = (occurrences[0].relations, bases)
            continue
        keys = set(occurrences[0].relations)
        for rc in occurrences[1:]:
            keys &= set(rc.relations)
        relations = {
            k: occurrences[0].relations[k]
            for k in keys
            if all(rc.relations[k] == occurrences[0].relations[k] for rc in occurrences)
        }
        merged[name] = (relations, bases)
    return merged


def _resolve_inherited(
    name: str, merged: _Merged, cache: dict[str, dict[str, Relation]]
) -> dict[str, Relation]:
    if name in cache:
        return cache[name]
    entry = merged.get(name)
    if entry is None:
        return {}
    relations, bases = entry
    result = dict(relations)
    cache[name] = result  # registered before recursing: cycle-safe
    for base in bases:
        if base == name:
            continue
        for k, v in _resolve_inherited(base, merged, cache).items():
            result.setdefault(k, v)
    return result


def build_model_index(parsed_files: Iterable[Any], read_source: SourceReader) -> ModelIndex:
    raw: dict[str, list[_RawClass]] = {}
    pending: list[tuple[str, str, Relation]] = []
    paths: dict[str, str] = {}
    asked: dict[str, set[tuple[str, str, str]]] = {}
    for pf in parsed_files:
        info = pf.file_info
        if info.language != "python":
            continue
        source = read_source(info.abs_path)
        if source is None:
            asked[info.path] = {_UNREAD}
            continue
        paths[info.path] = info.abs_path
        if not any(h in source for h in _RELATION_HINTS + _MANAGER_HINTS):
            continue
        try:
            classes = _scan_file(info.abs_path, info.language, source, pending)
        except Exception:  # one unreadable model file costs its own classes only
            classes = None
        for name, rc in (classes or {}).items():
            raw.setdefault(name, []).append(rc)
    for target, attr, relation in pending:
        for rc in raw.get(target, ()):
            rc.relations.setdefault(attr, relation)
    merged = _merge_collisions(raw)
    cache: dict[str, dict[str, Relation]] = {}
    resolved = {name: _resolve_inherited(name, merged, cache) for name in merged}
    sqlalchemy = _sqlalchemy_models(_Sources(paths, read_source, asked))
    return ModelIndex(
        asked=asked,
        relations=resolved,
        models=frozenset(merged),
        custom_managers=_with_custom_manager(raw, merged),
        sqlalchemy=sqlalchemy,
        **_schema_maps(sqlalchemy),
    )


# -- Django schema: what a model's statements say (statement sites) ----------------

#: Django field classes with exactly one column of their own, named ``<attr>``
#: (or ``db_column=``). Any other ``...Field`` class (a library's, a custom
#: one) may add columns or none, so its model's column list stays open.
_DJANGO_COLUMN_FIELDS = frozenset(
    {
        "AutoField", "BigAutoField", "SmallAutoField", "BigIntegerField", "BinaryField",
        "BooleanField", "CharField", "DateField", "DateTimeField", "DecimalField",
        "DurationField", "EmailField", "FileField", "FilePathField", "FloatField",
        "GenericIPAddressField", "IPAddressField", "ImageField", "IntegerField", "JSONField",
        "NullBooleanField", "PositiveBigIntegerField", "PositiveIntegerField",
        "PositiveSmallIntegerField", "SlugField", "SmallIntegerField", "TextField",
        "TimeField", "URLField", "UUIDField", "ArrayField", "HStoreField",
    }
)  # fmt: skip
#: Relation fields whose column is ``<attr>_id`` (or ``db_column=``).
_DJANGO_KEY_FIELDS = frozenset({"ForeignKey", "OneToOneField"})
#: Field classes with no column of their own on the model's table.
_DJANGO_NO_COLUMN = frozenset({"ManyToManyField", "GenericForeignKey", "GenericRelation"})
#: ``django.contrib.auth`` bases: a model, with columns this reader does not list.
_DJANGO_LIBRARY_MODELS = frozenset({"AbstractUser", "AbstractBaseUser"})
#: Bases that add nothing to a model.
_PLAIN_BASES = frozenset({"object", "Generic", "Protocol"})
#: PostgreSQL's identifier limit: Django shortens a longer default name with a hash.
_MAX_NAME = 63


@dataclass(frozen=True, slots=True)
class DjangoField:
    """One field a Django class body declares (``attr = models.X(...)``)."""

    attr: str
    ctor: str
    line: int
    #: Its column on the model's table; None for none (M2M, generic) or unread.
    column: str | None
    #: A relation's target class name (``"self"`` resolved); None otherwise or unread.
    target: str | None = None
    #: ``related_name=`` as written; None when not given, ``"?"`` when not a literal.
    related_name: str | None = None
    #: A ``ManyToManyField``'s ``through=`` class name.
    through: str | None = None
    unique: bool = False
    primary: bool = False
    #: Its columns are not known (an unknown field class, a ``db_column`` that
    #: is not a literal): the model's column list stays open.
    unread: bool = False
    #: The class is spelled ``models.X`` (a model field, never a form's).
    model_field: bool = False
    #: ``limit_choices_to=``: a form or the admin lists only some target rows.
    limited: bool = False
    #: ``to_field=``: the key points at that target column, not its primary key.
    to_field: bool = False


@dataclass
class DjangoClass:
    """A class body as the Django reader read it (a model or not: see :class:`DjangoModels`)."""

    name: str
    path: str
    line: int
    bases: list[str]
    fields: list[DjangoField] = field(default_factory=list)
    #: ``class Meta`` assignments read as literals; ``"?"`` for one not read.
    meta: dict[str, Any] = field(default_factory=dict)
    #: ``attr -> every name in its value`` for ``attr = SomeManager()`` style assignments.
    managers: dict[str, frozenset[str]] = field(default_factory=dict)
    methods: frozenset[str] = frozenset()
    #: The file imports Django.
    django_file: bool = False

    @property
    def key(self) -> str:
        return f"{self.path}::{self.name}"


_FIELD_FLAGS = ("unique", "primary_key")


def _literal_value(node: Node | None) -> Any:
    """A string, ``True``/``False``, or a list or tuple of strings; ``"?"`` otherwise."""
    if node is None:
        return "?"
    text = _string_content(node)
    if text is not None:
        return text
    if node.type in ("true", "false"):
        return node.type == "true"
    if node.type in ("list", "tuple"):
        values = [_string_content(c) for c in node.children if c.is_named]
        return tuple(v for v in values if v is not None) if None not in values else "?"
    return "?"


def _django_field(stmt: Node, declaring: str) -> DjangoField | None:
    """The field ``attr = <X>Field(...)`` declares; None for any other assignment."""
    assigned = _assigned_call(stmt)
    if assigned is None:
        return None
    attr, right = assigned
    ctor = _callee_last_segment(right) or ""
    qualified = field_text(right, "function")
    known = ctor in _DJANGO_COLUMN_FIELDS | _DJANGO_KEY_FIELDS | _DJANGO_NO_COLUMN
    if not known and not ctor.endswith(("Field", "Key")):
        return None
    positional, kwargs = _call_args(right)
    flags = {f: _literal_value(kwargs.get(f)) is True for f in _FIELD_FLAGS}
    column, unread = _django_column(attr, ctor, kwargs, known)
    target, related, through = _django_relation_names(ctor, positional, kwargs, declaring)
    return DjangoField(
        attr, ctor, stmt.start_point[0] + 1, None if unread else column, target, related,
        through, flags["unique"] or ctor == "OneToOneField", flags["primary_key"], unread,
        qualified.startswith("models.") or ctor in _DJANGO_KEY_FIELDS,
        "limit_choices_to" in kwargs, "to_field" in kwargs,
    )  # fmt: skip


def _assigned_call(stmt: Node) -> tuple[str, Node] | None:
    """``attr = <call>``: the name and the call; None for any other assignment."""
    attr = ident(stmt.child_by_field_name("left"))
    right = stmt.child_by_field_name("right")
    if attr is None or right is None or right.type != "call":
        return None
    return attr, right


def _django_column(
    attr: str, ctor: str, kwargs: dict[str, Node], known: bool
) -> tuple[str | None, bool]:
    """A field's own column (``db_column=`` or its attribute's), and whether
    its columns are unread (an unknown field class, a ``db_column`` not a literal)."""
    db_column = kwargs.get("db_column")
    named = _string_content(db_column) if db_column is not None else None
    unread = not known or (db_column is not None and named is None)
    column: str | None = None
    if ctor in _DJANGO_COLUMN_FIELDS:
        column = named or attr
    elif ctor in _DJANGO_KEY_FIELDS:
        column = named or f"{attr}_id"
    return column, unread


def _django_relation_names(
    ctor: str, positional: list[Node], kwargs: dict[str, Node], declaring: str
) -> tuple[str | None, str | None, str | None]:
    """A relation field's target, ``related_name`` and ``through`` as written;
    all None for any other field."""
    if not (ctor in _DJANGO_KEY_FIELDS or ctor == "ManyToManyField"):
        return None, None, None
    target = _django_target(positional, kwargs, declaring)
    related = (_string_content(kwargs["related_name"]) or "?") if "related_name" in kwargs else None
    through = (_target_name(kwargs["through"]) or "?") if "through" in kwargs else None
    return target, related, through


def _body_statements(node: Node) -> Iterator[Node]:
    """A class body's statements, expression wrappers and decorators unwrapped."""
    body = node.child_by_field_name("body")
    for raw in body.children if body is not None else ():
        stmt = raw
        if raw.type == "expression_statement":
            stmt = next((c for c in raw.children if c.is_named), raw)
        if stmt.type == "decorated_definition":
            stmt = stmt.child_by_field_name("definition") or stmt
        yield stmt


def _django_manager(stmt: Node) -> tuple[str, frozenset[str]] | None:
    """``attr = SomeManager()`` / ``X.as_manager()`` / ``M.from_queryset(Q)()``."""
    assigned = _assigned_call(stmt)
    if assigned is None:
        return None
    attr, right = assigned
    # Any call: a repo class named here may be a manager (resolved with the repo's classes).
    return attr, frozenset(n for c in walk(right) if (n := ident(c)))


def _django_class(node: Node, name: str, path: str, django_file: bool) -> DjangoClass:
    """What a class body declares for the Django reader."""
    found = DjangoClass(
        name, path, node.start_point[0] + 1, _class_bases(node), django_file=django_file
    )
    methods: set[str] = set()
    for stmt in _body_statements(node):
        if stmt.type == "function_definition":
            methods.add(field_text(stmt, "name"))
        elif stmt.type == "class_definition" and field_text(stmt, "name") == "Meta":
            found.meta = {
                n: _literal_value(s.child_by_field_name("right"))
                for s in _body_statements(stmt)
                if s.type == "assignment" and (n := ident(s.child_by_field_name("left")))
            }
        elif stmt.type == "assignment":
            fld = _django_field(stmt, name)
            if fld is not None:
                found.fields.append(fld)
            elif (manager := _django_manager(stmt)) is not None:
                found.managers[manager[0]] = manager[1]
    found.methods = frozenset(methods)
    return found


#: A file that imports Django (a comment or a string naming it is not one).
_IMPORTS_DJANGO_RE = re.compile(
    rb"^[ \t]*(?:from[ \t]+django\b|import[ \t][^\n#]*\bdjango\b)", re.MULTILINE
)


@cache
def _class_query(language: Any) -> Any:
    from tree_sitter import Query

    return Query(language, "(class_definition) @class")


def _class_nodes(root: Node, path: str) -> list[Node]:
    """Every class of a parsed Python file in source order, nested ones too."""
    from tree_sitter import QueryCursor

    from repowise.core.ingestion.parser import _get_language, grammar_tag_for

    query = _class_query(_get_language(grammar_tag_for("python", path)))
    # By start: a class starts before the classes inside it.
    found = QueryCursor(query).captures(root).get("class", [])
    return sorted(found, key=lambda node: node.start_byte)


def scan_django_classes(path: str, source: bytes) -> list[DjangoClass]:
    """Every class the file at repo-relative *path* declares, as the Django
    reader reads it; empty when the file does not parse."""
    from ..dataflow.parsing import parse_source  # deferred: dataflow imports perf

    parsed = parse_source(path, "python", source)
    if parsed is None:
        return []
    root, _lmap = parsed
    django_file = _IMPORTS_DJANGO_RE.search(source) is not None
    return [
        _django_class(node, name, path, django_file)
        for node in _class_nodes(root, path)
        if (name := field_text(node, "name"))
    ]


@dataclass(frozen=True, slots=True)
class DjangoRelation:
    """A relation field, from the model declaring it (``owner``) to its target."""

    owner: str
    attr: str
    #: ``fk``, ``o2o`` or ``m2m``.
    kind: str
    line: int
    #: The target model's key; None when its name resolves to no one repo model.
    target: str | None
    #: The target's class name as written (resolved or not).
    target_name: str | None
    #: The owner's column holding the key (``fk`` / ``o2o``).
    column: str | None
    #: The accessor on the target (``owner_set``, ``related_name``); None when
    #: there is none (``"+"``) or it is not read.
    related: str | None
    #: A many-to-many's join table and its columns to the owner and to the target.
    through: tuple[str, str, str] | None = None
    #: ``limit_choices_to=`` (see :attr:`DjangoField.limited`).
    limited: bool = False
    #: ``to_field=`` (see :attr:`DjangoField.to_field`).
    to_field: bool = False


@dataclass
class DjangoModel:
    """A Django model (abstract ones excluded) as its statements spell it."""

    key: str
    name: str
    path: str
    line: int
    #: Its table, lower case; None when the reader cannot tell.
    table: str | None
    #: Its own columns as read (the primary key first).
    columns: tuple[str, ...]
    #: Every column of its selects is in :attr:`columns` and every column there is selected.
    complete: bool
    pk: str | None
    #: ``attr -> column`` for its concrete fields (inherited from abstract bases too).
    attrs: dict[str, str]
    #: ``Meta.ordering`` as field names (``-x`` descending); None when not read.
    ordering: tuple[str, ...] | None
    #: ``attr -> custom``: each manager, custom when it may change what its statements say.
    managers: dict[str, bool]
    #: The column sets a unique constraint covers.
    unique: tuple[frozenset[str], ...]
    proxy: bool = False
    #: The attributes of its foreign keys and one-to-ones (``project`` for ``project_id``).
    keys: frozenset[str] = frozenset()


def _label_value(stmt: ast.stmt) -> ast.expr | None:
    """What *stmt* assigns to ``label``, if it does."""
    if isinstance(stmt, ast.Assign):
        targets = stmt.targets
    elif isinstance(stmt, ast.AnnAssign):
        targets = [stmt.target]
    else:
        return None
    named = any(isinstance(t, ast.Name) and t.id == "label" for t in targets)
    return stmt.value if named else None


def _plain_label(value: ast.expr) -> str | None:
    text = value.value if isinstance(value, ast.Constant) else None
    return text if isinstance(text, str) and re.fullmatch(r"\w+", text) else None


class DjangoModels:
    """The repo's Django models, found through their bases, keyed ``path::Class``.

    A class is a model when its bases reach ``models.Model`` (in a file that
    imports Django), a repo model or abstract model, or a ``django.contrib.auth``
    base; or when it declares Django fields over a base the repo does not
    declare (a library's model base), with its column list open. Two repo
    classes of one name resolve through neither (a relation onto that name
    stays unresolved).
    """

    def __init__(self, classes: Iterable[DjangoClass], texts: Mapping[str, str]) -> None:
        self.classes: dict[str, DjangoClass] = {c.key: c for c in classes}
        self.by_name: dict[str, list[DjangoClass]] = {}
        for cls in self.classes.values():
            self.by_name.setdefault(cls.name, []).append(cls)
        self._texts = texts
        self._kinds: dict[str, str | None] = {}
        self.models: dict[str, DjangoModel] = {}
        for cls in self.classes.values():
            model = self._model(cls)
            if model is not None:
                self.models[model.key] = model
        self.relations: list[DjangoRelation] = [
            rel for model in self.models.values() for rel in self._relations(model)
        ]

    # -- resolution ---------------------------------------------------------

    def named(self, name: str | None) -> DjangoClass | None:
        """The one repo class of *name*, or None."""
        found = self.by_name.get(name or "", [])
        return found[0] if len(found) == 1 else None

    def model_named(self, name: str | None) -> DjangoModel | None:
        """The one repo model of *name*, or None."""
        found = [
            self.models[c.key] for c in self.by_name.get(name or "", []) if c.key in self.models
        ]
        return found[0] if len(found) == 1 else None

    def kind(self, cls: DjangoClass) -> str | None:
        """``model``, ``abstract`` or None (not a model) for *cls*."""
        if cls.key not in self._kinds:
            self._kinds[cls.key] = None  # cycle-safe
            self._kinds[cls.key] = self._read_kind(cls)
        return self._kinds[cls.key]

    def _read_kind(self, cls: DjangoClass) -> str | None:
        modelish = False
        unknown = False
        for base in cls.bases:
            says = self._base_says(cls, base)
            modelish |= says is True
            unknown |= says is None
        # A library's model base: fields spelled ``models.X`` say it is a model.
        declares = any(f.model_field for f in cls.fields)
        if not modelish and not (unknown and cls.django_file and declares):
            return None
        return "abstract" if cls.meta.get("abstract") is True else "model"

    def _base_says(self, cls: DjangoClass, base: str) -> bool | None:
        """Whether *base* makes *cls* a model: True, False, or None when it is
        a base the repo does not declare (a library's, maybe a model)."""
        parent = self.named(base)
        if base == "Model" and cls.django_file and parent is None:
            return True
        if parent is not None and parent is not cls:
            return self.kind(parent) is not None
        if base in _DJANGO_LIBRARY_MODELS:
            return True
        return False if base in _PLAIN_BASES else None

    def _lineage(
        self, cls: DjangoClass, seen: frozenset[str] = frozenset()
    ) -> tuple[list[DjangoClass], DjangoClass | None, bool]:
        """*cls*'s abstract repo ancestors (nearest first, *cls* first), the
        concrete repo model it inherits from (multi-table or proxy), and
        whether a base the reader cannot read adds to it."""
        chain, concrete, unread = [cls], None, False
        seen = seen | {cls.key}
        for base in cls.bases:
            parent = self.named(base)
            if parent is not None and parent.key in seen and parent is not cls:
                unread = True  # a cycle of bases: what it adds is not read
                continue
            if parent is None or parent is cls:
                unread |= self._unread_base(cls, base)
                continue
            kind = self.kind(parent)
            if kind == "abstract":
                more, up, deeper = self._lineage(parent, seen)
                chain.extend(more)
                concrete = concrete or up
                unread |= deeper
            elif kind == "model":
                concrete = concrete or parent
        return chain, concrete, unread

    @staticmethod
    def _unread_base(cls: DjangoClass, base: str) -> bool:
        """Whether *base*, not a repo class, may add to *cls* (``models.Model`` adds nothing)."""
        return base not in _PLAIN_BASES and not (base == "Model" and cls.django_file)

    @staticmethod
    def _app_config_labels(apps: str) -> list[str | None]:
        """The ``label`` each class of *apps* ends up with (``None`` for a non-literal)."""
        try:
            tree = parse_python(apps)
        except SyntaxError:
            return []
        classes = [node for node in tree.body if isinstance(node, ast.ClassDef)]
        assigned = [[v for stmt in cls.body if (v := _label_value(stmt))] for cls in classes]
        # A later assignment in the class body replaces an earlier one.
        return [_plain_label(values[-1]) for values in assigned if values]

    def label(self, path: str) -> str | None:
        """The app label of the module at *path*: ``Meta.app_label`` aside, the
        package holding ``models.py`` (or the ``models/`` package), renamed by
        an ``AppConfig.label`` in its ``apps.py``."""
        parts = path.split("/")
        if "models" in parts[:-1]:  # first: `shop/models/models.py` is of `shop`
            at = len(parts) - 2 - parts[:-1][::-1].index("models")
            pkg = parts[:at]
        elif parts[-1] == "models.py" and len(parts) >= 2:
            pkg = parts[:-1]
        else:
            return None
        if not pkg:
            return None
        apps = self._texts.get("/".join([*pkg, "apps.py"])) or ""
        assigned = self._app_config_labels(apps)
        if not assigned:
            return pkg[-1]
        if any(value is None for value in assigned):
            return None
        literals = {value for value in assigned if value is not None}
        return next(iter(literals)) if len(literals) == 1 else None

    def _table(self, cls: DjangoClass, label: str | None) -> str | None:
        db_table = cls.meta.get("db_table")
        if isinstance(db_table, str) and db_table and db_table != "?":
            return db_table.lower()
        if "db_table" in cls.meta or label is None:
            return None
        table = f"{label}_{cls.name}".lower()
        return table if len(table) <= _MAX_NAME else None

    def _model(self, cls: DjangoClass) -> DjangoModel | None:
        if self.kind(cls) != "model":
            return None
        chain, concrete, unread = self._lineage(cls)
        if cls.meta.get("proxy") is True:
            return self._proxy(cls, concrete)
        fields = [f for c in reversed(chain) for f in c.fields]
        label = self._app_label(cls)
        pk = _primary_key(fields, concrete)
        columns, complete = _model_columns(fields, concrete, unread)
        ordering = self._ordering(chain, concrete)
        unique = _unique_sets(cls, fields)
        return DjangoModel(
            cls.key, cls.name, cls.path, cls.line, self._table(cls, label),
            columns, complete, pk or "id",
            {f.attr: f.column for f in fields if f.column}, ordering,
            _default_first(self._managers(chain), cls.meta), unique,
            keys=frozenset(f.attr for f in fields if f.ctor in _DJANGO_KEY_FIELDS),
        )  # fmt: skip

    def _proxy(self, cls: DjangoClass, concrete: DjangoClass | None) -> DjangoModel | None:
        """A proxy model: its concrete model's table and columns under its own name."""
        base = self._model(concrete) if concrete is not None else None
        if base is None:
            return None
        own = self._managers(self._lineage(cls)[0], default=False)
        # Its own managers come first (the first is its default), then its base's.
        inherited = {k: v for k, v in base.managers.items() if k not in own}
        managers = _default_first({**own, **inherited} if own else base.managers, cls.meta)
        return replace_model(
            base, key=cls.key, name=cls.name, path=cls.path, line=cls.line, proxy=True,
            managers=managers,
        )  # fmt: skip

    def _app_label(self, cls: DjangoClass) -> str | None:
        """``Meta.app_label`` when a literal, else its module's app label; None when not read."""
        app_label = cls.meta.get("app_label")
        if isinstance(app_label, str) and app_label and app_label != "?":
            return app_label
        return None if "app_label" in cls.meta else self.label(cls.path)

    @staticmethod
    def _ordering(chain: list[DjangoClass], concrete: DjangoClass | None) -> tuple[str, ...] | None:
        for c in chain:
            if "ordering" in c.meta:
                value = c.meta["ordering"]
                return value if isinstance(value, tuple) else None
        return () if concrete is None else None

    def _managers(self, chain: list[DjangoClass], *, default: bool = True) -> dict[str, bool]:
        """Each manager attribute: custom when its class (or its queryset's) is
        not Django's own ``Manager``, or the repo's and defines ``get_queryset``;
        with *default*, Django's ``objects`` when none is declared."""
        out: dict[str, bool] = {}
        for c in reversed(chain):
            for attr, names in c.managers.items():
                if self._is_manager(names):
                    out[attr] = self._custom_manager(names)
        if not out and default:
            out["objects"] = False
        return out

    def _is_manager(self, names: frozenset[str]) -> bool:
        """Whether ``attr = <call of names>`` builds a manager: Django's, a
        ``...Manager`` class, ``as_manager``/``from_queryset``, or a repo class
        whose bases are a manager's or a QuerySet's."""
        if names & {"Manager", "as_manager", "from_queryset"}:
            return True
        for name in names:
            cls = self.named(name)
            bases = cls.bases if cls is not None else []
            if name.endswith("Manager") or any(b.endswith(("Manager", "QuerySet")) for b in bases):
                return True
        return False

    def _custom_manager(self, names: frozenset[str]) -> bool:
        for name in names - {"models", "Manager", "as_manager", "from_queryset"}:
            cls = self.named(name)
            if cls is None or "get_queryset" in cls.methods:
                return True
        return False

    def _relations(self, model: DjangoModel) -> Iterator[DjangoRelation]:
        cls = self.classes[model.key]
        if model.proxy:
            return
        chain, _concrete, _unread = self._lineage(cls)
        for fld in (f for c in reversed(chain) for f in c.fields):
            kind = {"ForeignKey": "fk", "OneToOneField": "o2o", "ManyToManyField": "m2m"}.get(
                fld.ctor
            )
            if kind is None:
                continue
            target = self.model_named(fld.target)
            yield DjangoRelation(
                model.key, fld.attr, kind, fld.line, target.key if target else None, fld.target,
                fld.column if kind != "m2m" else None, self._accessor(fld, kind, model),
                self._through(fld, model, target) if kind == "m2m" else None, fld.limited,
                fld.to_field,
            )  # fmt: skip

    @staticmethod
    def _accessor(fld: DjangoField, kind: str, owner: DjangoModel) -> str | None:
        related = fld.related_name
        if related is None:
            return owner.name.lower() if kind == "o2o" else f"{owner.name.lower()}_set"
        if related == "?" or related.endswith("+"):
            return None
        label = owner.table.split("_", 1)[0] if owner.table and "_" in owner.table else ""
        related = related.replace("%(class)s", owner.name.lower()).replace(
            "%(model_name)s", owner.name.lower()
        )
        related = related.replace("%(app_label)s", label) if label else related
        return None if "%(" in related else related

    def _through(
        self, fld: DjangoField, owner: DjangoModel, target: DjangoModel | None
    ) -> tuple[str, str, str] | None:
        if target is None or target.table is None or owner.table is None:
            return None
        if fld.through is not None:
            return self._through_model(fld.through, owner, target)
        table = f"{owner.table}_{fld.attr}".lower()
        if len(table) > _MAX_NAME:
            return None
        own, other = owner.name.lower(), target.name.lower()
        if owner.key == target.key:
            return (table, f"from_{own}_id", f"to_{other}_id")
        return (table, f"{own}_id", f"{other}_id")

    def _through_model(
        self, name: str, owner: DjangoModel, target: DjangoModel
    ) -> tuple[str, str, str] | None:
        """A ``through=`` model's table and its key columns to the owner and the target."""
        through = self.model_named(name)
        if through is None or through.table is None:
            return None
        keys = [r for r in self._relations(through) if r.kind in ("fk", "o2o")]
        return _join_columns(through.table, keys, owner, target)


def _join_columns(
    table: str, keys: list[DjangoRelation], owner: DjangoModel, target: DjangoModel
) -> tuple[str, str, str] | None:
    """A join table's one key column to the owner and one to the target; None
    for a self relation or when either is not exactly one."""
    to_owner = [r.column for r in keys if r.target == owner.key]
    to_target = [r.column for r in keys if r.target == target.key]
    if owner.key == target.key or len(to_owner) != 1 or len(to_target) != 1:
        return None
    return (table, str(to_owner[0]), str(to_target[0]))


def _primary_key(fields: list[DjangoField], concrete: DjangoClass | None) -> str | None:
    """The primary key column: a field's, a child model's link to its parent, or None (``id``)."""
    pk = next((f.column for f in fields if f.primary), None)
    if concrete is not None and pk is None:
        pk = f"{concrete.name.lower()}_ptr_id"
    return pk


def _model_columns(
    fields: list[DjangoField], concrete: DjangoClass | None, unread: bool
) -> tuple[tuple[str, ...], bool]:
    """A model's own columns (the implicit ``id`` first), and whether they are all it selects."""
    implicit = [] if any(f.primary for f in fields) or concrete is not None else ["id"]
    columns = [*implicit, *(f.column for f in fields if f.column)]
    complete = not unread and concrete is None and not any(f.unread for f in fields)
    return tuple(dict.fromkeys(columns)), complete


def _unique_sets(cls: DjangoClass, fields: list[DjangoField]) -> tuple[frozenset[str], ...]:
    """The column sets a unique constraint covers (an empty one: a constraint not read)."""
    unique = tuple(frozenset({f.column}) for f in fields if f.unique and f.column)
    together = cls.meta.get("unique_together")
    if together not in (None, ()) or "constraints" in cls.meta:
        unique += (frozenset(),)  # a constraint the reader does not read
    return unique


def _default_first(managers: dict[str, bool], meta: dict[str, Any]) -> dict[str, bool]:
    """*managers* with ``Meta.default_manager_name``'s first (the one Django's
    own loads use); the first one custom when that name is not read."""
    if "default_manager_name" not in meta:
        return managers
    name = meta["default_manager_name"]
    if not isinstance(name, str) or name not in managers:
        first = next(iter(managers), None)
        return {**managers, first: True} if first is not None else managers
    return {name: managers[name], **{k: v for k, v in managers.items() if k != name}}


def replace_model(model: DjangoModel, **changes: Any) -> DjangoModel:
    """*model* with *changes* (a proxy takes its concrete model's table and columns)."""
    from dataclasses import replace

    return replace(model, **changes)


#: A file worth reading for Django classes.
_DJANGO_FILE_HINTS = ("django", "class ")


def read_django_models(texts: Mapping[str, str]) -> DjangoModels:
    """The Django models the Python files of *texts* (``rel path -> source``) declare."""
    classes: list[DjangoClass] = []
    for path, text in texts.items():
        if path.endswith(".py") and all(h in text for h in _DJANGO_FILE_HINTS):
            try:
                classes.extend(scan_django_classes(path, text.encode("utf-8", "replace")))
            except Exception as exc:  # one unreadable file costs its own classes only
                log.debug("django_models_scan_failed", path=path, error=str(exc))
    return DjangoModels(classes, texts)


class _Sources(Mapping[str, str]):
    """Repo-relative path -> source text, read when asked: only the files the
    reader parses stay in memory (as their parsed modules)."""

    def __init__(
        self,
        paths: dict[str, str],
        read_source: SourceReader,
        asked: dict[str, set[tuple[str, str, str]]],
    ) -> None:
        self._paths = paths
        self._read = read_source
        self._asked = asked

    def __getitem__(self, path: str) -> str:
        source = self._read(self._paths[path])
        if source is None:
            self._asked.setdefault(path, set()).add(_UNREAD)
            raise KeyError(path)
        return source.decode("utf-8", "replace")

    def get(self, path: str, default: Any = None) -> Any:
        try:
            return self[path]
        except KeyError:
            return default

    def __iter__(self) -> Iterator[str]:
        return iter(self._paths)

    def __len__(self) -> int:
        return len(self._paths)


def _sqlalchemy_models(texts: Mapping[str, str]) -> Models | None:
    from repowise.core.workspace.sqlalchemy_models import read_models

    try:
        return read_models(texts)
    except Exception as exc:  # an unreadable schema leaves the SQLAlchemy checks silent
        log.debug("sqlalchemy_models_failed", error=str(exc))
        return None


def _schema_maps(models: Models | None) -> dict[str, Any]:
    """The column, table-name and foreign-key maps of :class:`ModelIndex`, for
    every mapped class. A class takes what its mixins and mapped bases declare,
    and two classes of one name pool theirs: more key columns only ever make a
    table read as larger, never smaller."""
    columns: dict[str, set[str]] = {}
    foreign: dict[str, set[str]] = {}
    tables: dict[str, str] = {}
    for model in models.by_key.values() if models is not None else ():
        if not model.mapped:
            continue
        for found in models.lineage(model.key):
            columns.setdefault(model.name, set()).update(found.columns.values())
            foreign.setdefault(model.name, set()).update(found.fk_refs)
        tables.setdefault(model.name, model.table)
    return {
        "columns": {n: frozenset(c) for n, c in columns.items()},
        "table_names": tables,
        "foreign_tables": {n: frozenset(f) for n, f in foreign.items()},
    }


def _with_custom_manager(raw: dict[str, list[_RawClass]], merged: _Merged) -> frozenset[str]:
    """Models whose ``objects`` class eager-loads in ``get_queryset``, or inherit one."""
    eager = {name for name, rcs in raw.items() if any(rc.eager_queryset for rc in rcs)}
    found = {name for name, rcs in raw.items() if any(rc.manager_names & eager for rc in rcs)}
    grew = True
    while grew:
        grew = False
        for name, (_relations, bases) in merged.items():
            if name not in found and found.intersection(bases):
                found.add(name)
                grew = True
    return frozenset(found)


__all__ = [
    "DjangoClass",
    "DjangoField",
    "DjangoModel",
    "DjangoModels",
    "DjangoRelation",
    "ModelIndex",
    "Relation",
    "build_model_index",
    "read_django_models",
    "scan_django_classes",
]
