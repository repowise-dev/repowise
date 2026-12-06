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

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import structlog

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
            c.type == "call" and _callee_last_segment(c) in _EAGER_QUERYSET_CALLS
            for c in walk(fn)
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
    for pf in parsed_files:
        info = pf.file_info
        if info.language != "python":
            continue
        source = read_source(info.abs_path)
        if source is None:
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
    sqlalchemy = _sqlalchemy_models(_Sources(paths, read_source))
    return ModelIndex(
        relations=resolved,
        models=frozenset(merged),
        custom_managers=_with_custom_manager(raw, merged),
        sqlalchemy=sqlalchemy,
        **_schema_maps(sqlalchemy),
    )


class _Sources(Mapping[str, str]):
    """Repo-relative path -> source text, read when asked: only the files the
    reader parses stay in memory (as their parsed modules)."""

    def __init__(self, paths: dict[str, str], read_source: SourceReader) -> None:
        self._paths = paths
        self._read = read_source

    def __getitem__(self, path: str) -> str:
        source = self._read(self._paths[path])
        if source is None:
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
    found = {
        name for name, rcs in raw.items() if any(rc.manager_names & eager for rc in rcs)
    }
    grew = True
    while grew:
        grew = False
        for name, (_relations, bases) in merged.items():
            if name not in found and found.intersection(bases):
                found.add(name)
                grew = True
    return frozenset(found)


__all__ = ["ModelIndex", "Relation", "build_model_index"]
