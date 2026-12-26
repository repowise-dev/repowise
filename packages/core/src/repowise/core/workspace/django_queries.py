"""Django QuerySets as statement sites: what a query sends, and the function that sends it.

Read by :mod:`.statement_sites` for Python files; the models come from the one
Django model reader (:func:`repowise.core.analysis.health.perf.orm_models.read_django_models`).
A QuerySet is lazy: ``Check.objects.filter(project=p)`` sends nothing until
something evaluates it (a loop, ``list``/``len``/``bool``, ``get``, ``first``,
``count``, ``exists``, ...). This module follows a QuerySet inside one function,
through local names (``q = q.filter(...)``, every assignment of a name merged:
a filter only some assignments add is optional), and places one site at each
evaluation, in the function holding it, with what the statement will say:

* its table (``Meta.db_table``, else ``<app_label>_<model>``);
* its columns: the model's concrete columns (``<fk>_id``, ``db_column``, the
  implicit ``id``), ``only``/``defer``/``values``/``values_list``, open after
  ``select_related``; a ``count``, ``exists`` or ``aggregate`` says its form;
* its filter columns: each ``filter``/``exclude``/``get``/``Q`` lookup on a
  field of the model with a lookup that renders the column first (``exact``,
  ``in``, ``gt``, ``isnull``, ...). Any other lookup, one through a relation,
  ``**kwargs`` or a ``Q`` built elsewhere leaves the list open.

Roots: ``Model.objects`` (or any manager the model declares), ``self``/``cls``
in a model or in a manager or QuerySet class one model uses, a related manager
(``check.ping_set``, ``channel.checks``: typed when the instance is, else every
relation of that accessor name), ``get_object_or_404`` and ``apps.get_model``.

Precision first. A QuerySet that leaves the function (returned, passed on,
stored on an object or class, a template context) or a model class handed to
other code (``admin.site.register(M)``, ``Meta: model = M``, a view's
``queryset``, an ``"app.Model"`` string) keeps an open site on its table, so
its statements stay ambiguous. Django also sends statements no code line
shows; each adds a site with no function (``via="lazy"``), so a statement one
of them could send is never named for a function: a model's load by primary
key (a foreign key's access, ``refresh_from_db``, authentication), its writes
(an instance's ``save``/``delete`` from anywhere), each relation's own load (a
reverse foreign key's per-row ``WHERE t.fk = $1``, a many-to-many's, a
one-to-one's), and a unique field's check (``full_clean``) when production code
calls one. A reverse foreign key's load site carries its relationship, so the
join names it when only it can send a statement (``issuer="relationship"``).

Ceilings: a QuerySet is not followed into or out of another function (it
escapes), raw SQL is the literal-SQL reader's, and writes are never named.
Upgrade path: follow a QuerySet through repo calls as :mod:`.orm_queries` does.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, cast

from repowise.core.code_origin import is_migration_path
from repowise.core.evidence.statement_join import (
    UNREAD_FILTER,
    Clauses,
    Columns,
    SiteRelationship,
    StatementSite,
)
from repowise.core.pyparse import child_nodes

if TYPE_CHECKING:
    from repowise.core.analysis.health.perf.orm_models import (
        DjangoModel,
        DjangoModels,
        DjangoRelation,
    )

    from .statement_sites import _Module, _Repo

#: Methods that return a QuerySet with the same rows' table.
_CHAIN = frozenset(
    {
        "all", "filter", "exclude", "order_by", "distinct", "select_related",
        "prefetch_related", "only", "defer", "values", "values_list", "annotate", "alias",
        "reverse", "using", "select_for_update", "none", "extra", "complex_filter",
        "get_queryset",
    }
)  # fmt: skip
#: Methods that send a select: the QuerySet's rows, or one of them.
_ROWS = frozenset(
    {"get", "first", "last", "earliest", "latest", "in_bulk", "get_or_create",
     "update_or_create", "iterator"}
)  # fmt: skip
_COUNT = frozenset({"count"})
_EXISTS = frozenset({"exists", "contains"})
_AGGREGATE = frozenset({"aggregate"})
#: Writes: an instance's save or delete from anywhere sends the same, so
#: their statements are never named; ``delete`` may select first.
_WRITES = frozenset({"update", "create", "bulk_create", "bulk_update", "delete"})
#: Methods that return one instance of the model.
_INSTANCE = frozenset({"get", "first", "last", "earliest", "latest", "create"})
#: Builtins that evaluate a QuerySet passed to them.
_EVALUATING = frozenset(
    {"list", "tuple", "set", "frozenset", "len", "bool", "sorted", "sum", "any", "all",
     "max", "min", "enumerate", "zip", "dict", "reversed", "iter", "next", "map", "filter"}
)  # fmt: skip
_SHORTCUTS = {"get_object_or_404": "get", "get_list_or_404": "rows"}
#: Builtins that take an iterator without advancing it (``iter(it)``, ``bool(it)``).
_LAZY_WRAPPERS = frozenset({"iter", "bool", "enumerate", "zip", "reversed", "map", "filter"})
#: QuerySet methods no common collection or other ORM spells: one called on an
#: ``x.<accessor>`` of unknown ``x`` shows it is a related manager.
_DJANGO_ONLY = frozenset(
    {"exclude", "select_related", "prefetch_related", "only", "defer", "values_list",
     "annotate", "extra", "complex_filter", "select_for_update", "in_bulk",
     "get_or_create", "update_or_create", "earliest", "latest"}
)  # fmt: skip
#: Methods of a list or set that iterate the QuerySet passed to them.
#: How many calls deep a QuerySet passed to a module's own function is followed.
_MAX_PASS = 3
_SET_OPERATIONS = frozenset({"union", "intersection", "difference"})
_CONSUMING = frozenset({"extend", "update", "union", "intersection", "difference"})
#: Lookups whose SQL writes the column first, by name (``t.col = $1``, ``IN``, ``IS NULL``).
_PLAIN_LOOKUPS = frozenset({"exact", "in", "gt", "gte", "lt", "lte", "isnull", "range"})
#: Django's built-in lookups and transforms (any other ``__part`` crosses a relation).
_LOOKUPS = _PLAIN_LOOKUPS | frozenset(
    {"iexact", "contains", "icontains", "startswith", "istartswith", "endswith", "iendswith",
     "date", "year", "iso_year", "month", "day", "week", "week_day", "iso_week_day", "quarter",
     "time", "hour", "minute", "second", "regex", "iregex", "search", "unaccent", "trigram_similar",
     "has_key", "has_keys", "has_any_keys", "contained_by", "overlap", "len"}
)  # fmt: skip
#: QuerySet methods that run a QuerySet passed to them as its own statement.
_EVALUATES_ARGUMENT = frozenset({"in_bulk", "bulk_create", "bulk_update"})
#: Calls a QuerySet goes into as a subquery of the statement around it.
_SUBQUERY = frozenset({"Subquery", "Exists"})
#: Calls a model class goes into without leaving the code it is read in.
_HARMLESS_CALLS = frozenset({"isinstance", "issubclass", "type", "cast", "super", "repr", "str"})
_RELATION_CTORS = frozenset({"ForeignKey", "OneToOneField", "ManyToManyField", "TreeForeignKey"})
#: Instance methods that run a unique-field check (``SELECT 1 ... WHERE col = $1``).
_VALIDATING = ("full_clean", "validate_unique", "validate_constraints")


@dataclass(frozen=True)
class _ModelRef:
    model: DjangoModel
    #: A migration's historical model (``apps.get_model``): its fields then are not read.
    historical: bool = False


@dataclass(frozen=True)
class _Inst:
    model: DjangoModel


@dataclass(frozen=True)
class _QS:
    """What one QuerySet will send, as far as the code says."""

    model: DjangoModel
    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    #: Its filter columns are exactly ``required`` and some of ``optional``.
    closed: bool = True
    #: The columns it selects; None when not read.
    columns: frozenset[str] | None = None
    #: ``columns`` is every column it selects.
    columns_closed: bool = False
    #: Its column list holds an expression (``annotate``) or the reader cannot say.
    computed: bool | None = False
    prefetch: tuple[str, ...] = ()
    none: bool = False
    #: Read from ``x.<accessor>`` on a value not known to be a model instance:
    #: only a method no other library spells proves it a related manager.
    unsure: bool = False


#: A value: a model class, an instance, or a QuerySet on one of several tables.
_Value = _ModelRef | _Inst | tuple[_QS, ...] | None


def _base_qs(model: DjangoModel, custom: bool) -> _QS:
    """``Model.objects``: every column; a custom manager may change anything."""
    if custom:
        return _QS(model, closed=False, columns=None, computed=None)
    return _QS(
        model, columns=frozenset(model.columns) if model.columns else None,
        columns_closed=model.complete,
    )  # fmt: skip


def _merge_qs(a: _QS, b: _QS) -> _QS:
    """Either of two QuerySets on one model (a name assigned twice)."""
    required = a.required & b.required
    return _QS(
        a.model,
        required,
        (a.required | a.optional | b.required | b.optional) - required,
        a.closed and b.closed,
        a.columns if a.columns == b.columns else None,
        a.columns_closed and b.columns_closed and a.columns == b.columns,
        a.computed if a.computed == b.computed else None,
        tuple(dict.fromkeys(a.prefetch + b.prefetch)),
        a.none and b.none,
        a.unsure or b.unsure,
    )


def _merge(values: list[_Value]) -> _Value:
    """One value for a name bound several times; None when they differ in kind."""
    found = [v for v in values if v is not _NEUTRAL]
    if not found or any(v is None for v in found):
        return None
    first = found[0]
    if isinstance(first, (_ModelRef, _Inst)):
        return first if all(_same_ref(v, first) for v in found) else None
    tuples = [v for v in found if isinstance(v, tuple)]
    if len(tuples) != len(found):
        return None
    return _merge_tuples(tuples)


def _same_ref(value: _Value, first: _ModelRef | _Inst) -> bool:
    """*value* is a model class or an instance as *first* is, of its model."""
    return (
        isinstance(value, (_ModelRef, _Inst))
        and type(value) is type(first)
        and value.model.key == first.model.key
    )


def _merge_tuples(found: list[tuple[_QS, ...]]) -> tuple[_QS, ...]:
    """QuerySets on several tables, merged per model."""
    by_model: dict[str, _QS] = {}
    for alternatives in found:
        for qs in alternatives:
            seen = by_model.get(qs.model.key)
            by_model[qs.model.key] = qs if seen is None else _merge_qs(seen, qs)
    return tuple(by_model.values())


#: A binding that adds nothing (``q = None`` before the real one).
_NEUTRAL: _Value = _ModelRef.__new__(_ModelRef)  # a sentinel no model ever equals
#: A method no repo class of the model defines.
_UNREAD = object()


def _defined(mod: _Module, cls_name: str, method: str) -> tuple[ast.ClassDef, ast.AST] | None:
    """The class *cls_name* of *mod* and its method *method*."""
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.ClassDef) and node.name == cls_name:
            item = _method_named(node, method)
            if item is not None:
                return node, item
    return None


def _method_named(cls: ast.ClassDef, name: str) -> ast.AST | None:
    """The first method *name* in the body of *cls*."""
    return next(
        (
            i
            for i in cls.body
            if isinstance(i, (ast.FunctionDef, ast.AsyncFunctionDef)) and i.name == name
        ),
        None,
    )


@dataclass
class _Accessor:
    """What ``instance.<name>`` reads: a related manager or one related instance."""

    owner: str  # the model the accessor sits on
    rows: str | None  # the model whose rows it selects
    column: str | None  # the filter column of its load
    many: bool  # a manager (reverse foreign key, many-to-many), not one instance
    relation: DjangoRelation


@dataclass
class _Found:
    sites: list[StatementSite] = field(default_factory=list)
    #: ``accessor name -> (path, line)`` of every attribute read of that name.
    reads: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    validates: bool = False


class _Reader:
    def __init__(self, repo: _Repo, models: DjangoModels) -> None:
        self.repo = repo
        self.models = models
        self.found = _Found()
        self.accessors: dict[str, list[_Accessor]] = {}
        for rel in models.relations:
            for name, accessor in _accessors(models, rel):
                self.accessors.setdefault(name, []).append(accessor)
        # Manager and QuerySet classes, by name, to the models that use them.
        self.manager_models: dict[str, list[DjangoModel]] = {}
        for model in models.models.values():
            for name in self._manager_classes(model):
                self.manager_models.setdefault(name, []).append(model)
        self._returns: dict[tuple[str, str], _Value] = {}
        self._returning: set[tuple[str, str]] = set()
        self._inner_imports: dict[str, frozenset[str]] = {}
        self.labels = {
            (label, model.name.lower()): model
            for model in models.models.values()
            if (label := models.label(model.path)) is not None
        }

    def _manager_classes(self, model: DjangoModel) -> Iterator[str]:
        """The repo manager and QuerySet classes *model* declares, by name (once per declaration)."""
        for c in self._chain(model):
            for names in c.managers.values():
                if self.models._is_manager(names):
                    yield from (name for name in names if self.models.named(name) is not None)

    def inner_imports(self, mod: _Module) -> frozenset[str]:
        """Names a ``from x import y`` below *mod*'s top level binds: no
        function needs to be searched for an import of any other."""
        if mod.path not in self._inner_imports:
            self._inner_imports[mod.path] = frozenset(
                alias.asname or alias.name
                for node, parent in mod.parents.items()
                if isinstance(node, ast.ImportFrom) and parent is not mod.tree
                for alias in node.names
            )
        return self._inner_imports[mod.path]

    def method_returns(self, owner: tuple[_QS, ...], method: str) -> _Value | object:
        """What a method the repo's manager or QuerySet class defines returns
        (``Profile.objects.for_user(u)``: an instance), merged over its
        ``return`` statements; :data:`_UNREAD` when no such method is read."""
        out: list[_Value] = []
        for qs in owner:
            found = self._method(qs.model, method)
            if found is None:
                return _UNREAD
            key = (qs.model.key, method)
            if key in self._returning:
                return None
            if key not in self._returns:
                self._returning.add(key)
                self._returns[key] = self._read_returns(*found)
                self._returning.discard(key)
            out.append(self._returns[key])
        return _merge(out)

    def _method(
        self, model: DjangoModel, name: str
    ) -> tuple[_Module, ast.ClassDef, ast.AST] | None:
        """The one definition of method *name* in the repo manager and QuerySet classes *model* uses."""
        found: list[tuple[_Module, ast.ClassDef, ast.AST]] = []
        for c in self._chain(model):
            for names in c.managers.values():
                found.extend(self._class_methods(names, name))
        unique = {id(f[2]): f for f in found}
        return next(iter(unique.values())) if len(unique) == 1 else None

    def _class_methods(
        self, names: Iterable[str], name: str
    ) -> Iterator[tuple[_Module, ast.ClassDef, ast.AST]]:
        """Method *name* in each repo class of *names* that defines it."""
        for cls_name in names:
            cls = self.models.named(cls_name)
            if cls is None or name not in cls.methods:
                continue
            mod = self.repo.module(cls.path)
            node = _defined(mod, cls.name, name) if mod is not None else None
            if mod is not None and node is not None:
                yield (mod, *node)

    def _read_returns(self, mod: _Module, cls: ast.ClassDef, fn: ast.AST) -> _Value:
        nodes = _own(fn)
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in nodes):
            return None
        scope = _Scope(_ModuleReader(self, mod), fn, cls, nodes)
        values = [
            _NEUTRAL if n.value is None or (isinstance(n.value, ast.Constant) and n.value.value is None)
            else scope.value(n.value)
            for n in nodes
            if isinstance(n, ast.Return)
        ]  # fmt: skip
        return _merge(values)

    def ancestry(self, key: str) -> list[str]:
        """*key* and the concrete models it inherits from (a proxy's, a child's)."""
        out: list[str] = []
        cls = self.models.classes.get(key)
        while cls is not None and cls.key not in out:
            out.append(cls.key)
            cls = self.models._lineage(cls)[1]
        return out

    def _chain(self, model: DjangoModel) -> list:
        cls = self.models.classes.get(model.key)
        return self.models._lineage(cls)[0] if cls is not None else []

    def names(self) -> list[str]:
        """Words a file must hold to send a Django statement this reads."""
        out = {m.name for m in self.models.models.values()} | set(self.accessors)
        out |= set(self.manager_models) | set(_SHORTCUTS) | {"get_model", "Model", *_VALIDATING}
        return sorted(out)

    # -- the walk -------------------------------------------------------------

    def read(self) -> list[StatementSite]:
        names = self.names()
        for path in self.repo.calling(*names):
            self.repo.module(path)
        for mod in list(self.repo.modules.values()):
            # Ceiling: a data migration runs once, at deploy, on historical models
            # whose fields this does not read; its statements are not read.
            if not mod.path.endswith(".py") or is_migration_path(mod.path):
                continue
            with self.repo.unread.reading(mod.path):
                _ModuleReader(self, mod).read()
        return self.found.sites + list(self._load_sites())

    # -- sites with no function ----------------------------------------------

    def _load_sites(self) -> Iterator[StatementSite]:
        for model in self.models.models.values():
            if model.table is None or model.proxy:
                continue
            yield _lazy(model, model.table, filters=Columns(frozenset({model.pk})))
            for verb in ("insert", "update", "delete"):
                yield StatementSite(
                    model.path, model.line, "sql", "table", model.table, verb, "lazy"
                )
            if self.found.validates:
                yield from _unique_sites(model)
        for rel in self.models.relations:
            yield from self._relation_sites(rel)

    def _relation_sites(self, rel: DjangoRelation) -> Iterator[StatementSite]:
        owner = self.models.models[rel.owner]
        target = self.models.models.get(rel.target) if rel.target else None
        if rel.kind in ("fk", "o2o"):
            if target is not None and target.table is not None and rel.to_field:
                # Loaded by another of the target's columns: any of its selects.
                yield _lazy(target, target.table, at=(owner.path, rel.line))
            elif target is not None and target.table is not None:
                # The forward access: the target by its key, as its own refresh.
                yield _lazy(
                    target, target.table, filters=Columns(frozenset({target.pk})),
                    at=(owner.path, rel.line),
                    relationship=SiteRelationship(
                        f"{owner.path}::{owner.name}::{rel.attr}", self._reads(rel.attr),
                        to_one=True,
                    ),
                )  # fmt: skip
            if owner.table is not None and rel.column is not None:
                yield from self._reverse_sites(rel, owner, target)
        elif rel.kind == "m2m":
            yield from self._m2m_sites(rel, owner, target)

    def _reverse_sites(
        self, rel: DjangoRelation, owner: DjangoModel, target: DjangoModel | None
    ) -> Iterator[StatementSite]:
        """The loads of the owner's rows by their key (``WHERE owner.fk = $1``):
        a reverse accessor's per-row load, a prefetch, a delete's cascade."""
        assert owner.table is not None and rel.column is not None
        custom = _custom_default(owner)
        key = Columns(frozenset({rel.column}), closed=not custom)
        relationship = None
        if rel.kind == "fk" and target is not None and rel.related and not custom:
            relationship = SiteRelationship(
                f"{target.path}::{target.name}::{rel.related}",
                self._reads(rel.related),
                key_filter=Columns(frozenset({rel.column})),
                loads=frozenset(owner.columns) if owner.complete else frozenset(),
                order=_order(owner),
                on_access=True,
                column_first=True,
            )
        yield from _key_loads(owner, key, (owner.path, rel.line), relationship)

    def _m2m_sites(
        self, rel: DjangoRelation, owner: DjangoModel, target: DjangoModel | None
    ) -> Iterator[StatementSite]:
        """A many-to-many's two managers: the target's rows by the owner's key
        in the join table, the owner's rows by the target's."""
        if rel.through is None:
            for model in self._candidates(rel.target_name, target):
                if model.table is not None:
                    yield _lazy(model, model.table, at=(owner.path, rel.line))
            if owner.table is not None:
                yield _lazy(owner, owner.table, at=(owner.path, rel.line))
            return
        _table, to_owner, to_target = rel.through
        assert target is not None
        for model, column in ((target, to_owner), (owner, to_target)):
            if model.table is None:
                continue
            custom = _custom_default(model)
            key = Columns(frozenset({column}), closed=not custom)
            yield from _key_loads(model, key, (owner.path, rel.line), None, prefetch=True)

    def hop(self, model: DjangoModel, name: str) -> DjangoModel | None:
        """The model a lookup's first part reaches from *model*: a relation
        field's target, or a relation onto *model* by its query name."""
        found = []
        for rel in self.models.relations:
            if rel.owner == model.key and rel.attr == name:
                found.append(rel.target)
            elif self._query_name(rel, model) == name:
                found.append(rel.owner)
        keys = set(found)
        return (
            self.models.models.get(keys.pop() or "")
            if len(keys) == 1 and None not in keys
            else None
        )

    def _query_name(self, rel: DjangoRelation, model: DjangoModel) -> str | None:
        """The name a lookup from *model* crosses *rel* backwards by; None when
        *rel* does not point at *model* or has no reverse name."""
        if rel.target != model.key or rel.related is None:
            return None
        owner = self.models.models[rel.owner].name.lower()
        return owner if rel.related in (owner, f"{owner}_set") else rel.related

    def framework_sites(
        self, model: DjangoModel, kind: str, admin: ast.ClassDef | None, at: tuple[str, int]
    ) -> Iterator[StatementSite]:
        """What Django's admin (``kind`` ``admin``, ``admin_unread``, ``inline``)
        or a ``ModelForm`` (``form``) sends for *model*, as sites with no
        function: the change list's filters, a form's unique checks, and the
        choices of each relation field it shows (every row of the target)."""
        if model.table is None:
            return
        yield from self._page_sites(model, model.table, kind, admin, at)
        yield from self._choice_sites(model, at)

    def _page_sites(
        self,
        model: DjangoModel,
        table: str,
        kind: str,
        admin: ast.ClassDef | None,
        at: tuple[str, int],
    ) -> Iterator[StatementSite]:
        """What the admin page, inline or form of *kind* selects from *model*'s table."""
        path, line = at
        if kind == "form":
            yield from _unique_sites(model, at)
            return
        if kind == "inline":
            keys = {r.column for r in self.models.relations if r.owner == model.key and r.column}
            filters = Columns(frozenset(), frozenset({model.pk, *keys}), True)
            yield StatementSite(
                path, line, "sql", "table", table, "select", "lazy", filters=filters
            )
            return
        classes = (
            {c.name: c for c in self.repo.module(path).classes} if self.repo.module(path) else {}
        )
        found = _admin_filters(model, admin, classes) if kind == "admin" else None
        yield StatementSite(path, line, "sql", "table", table, "select", "lazy", filters=found)

    def _choice_sites(self, model: DjangoModel, at: tuple[str, int]) -> Iterator[StatementSite]:
        """The choices of each relation field a form or admin page of *model*
        shows: every row of the target."""
        path, line = at
        for rel in self.models.relations:
            if rel.owner != model.key:
                continue
            target = self.models.models.get(rel.target or "")
            choices = None if rel.limited else Columns(frozenset())
            for model_ in self._candidates(rel.target_name, target):
                if model_.table is not None:
                    yield StatementSite(
                        path, line, "sql", "table", model_.table, "select", "lazy", filters=choices
                    )

    def _candidates(self, name: str | None, resolved: DjangoModel | None) -> list[DjangoModel]:
        if resolved is not None:
            return [resolved]
        return [
            self.models.models[c.key]
            for c in self.models.by_name.get(name or "", [])
            if c.key in self.models.models
        ]

    def _reads(self, name: str | None) -> tuple[tuple[str, int], ...] | None:
        """The lines that read accessor *name*, when it is one relation's alone."""
        if name is None or len(self.accessors.get(name, ())) != 1:
            return None
        return tuple(sorted(set(self.found.reads.get(name, ()))))


def _lazy(
    model: DjangoModel,
    table: str,
    *,
    filters: Columns | None = None,
    at: tuple[str, int] | None = None,
    relationship: SiteRelationship | None = None,
) -> StatementSite:
    path, line = at or (model.path, model.line)
    return StatementSite(
        path, line, "sql", "table", table, "select", "lazy", filters=filters,
        relationship=relationship,
    )  # fmt: skip


def _key_loads(
    model: DjangoModel,
    key: Columns,
    at: tuple[str, int],
    relationship: SiteRelationship | None,
    *,
    prefetch: bool = False,
) -> Iterator[StatementSite]:
    """What a related manager on *model*'s rows sends by *key* with no code line
    (a template's ``check.ping_set.all`` / ``.count``, a serializer, a prefetch,
    a delete's cascade), one site per form: the rows (every column, or a floor
    when the reader did not read them all), a count or ``exists`` (one item), a
    delete's cascade (``only`` the primary key), and for a many-to-many its
    prefetch (the join key rides along as an expression)."""
    assert model.table is not None
    custom = _custom_default(model)
    rows = (
        None
        if custom or not model.columns
        else Columns(frozenset(model.columns), frozenset(), model.complete)
    )
    path, line = at
    base = StatementSite(path, line, "sql", "table", model.table, "select", "lazy", filters=key)
    whole = rows is not None and rows.closed
    form = Clauses(derived=False, computed=False, width=len(model.columns)) if whole else None
    yield replace(base, columns=rows, clauses=form, relationship=relationship)
    yield replace(base, clauses=Clauses(derived=False, computed=True, width=1))  # count
    # ``exists``: ``SELECT $1 AS "a"``, no column of the table.
    yield replace(
        base,
        columns=Columns(frozenset(), frozenset(), True),
        clauses=Clauses(derived=False, width=1),
    )
    yield replace(base, columns=Columns(frozenset(), frozenset({model.pk}), True))
    if prefetch:
        yield replace(base, clauses=Clauses(derived=False, computed=True))


def _unique_sites(model: DjangoModel, at: tuple[str, int] | None = None) -> Iterator[StatementSite]:
    """A unique check (``SELECT 1 AS a ... WHERE col = $1 [AND NOT id = $2] LIMIT 1``)."""
    assert model.table is not None
    path, line = at or (model.path, model.line)
    for columns in model.unique:
        filters = Columns(columns, frozenset({model.pk}), True) if columns else None
        yield StatementSite(
            path, line, "sql", "table", model.table, "select", "lazy",
            filters=filters, clauses=Clauses(derived=False, width=1),
        )  # fmt: skip


def _order(model: DjangoModel) -> tuple[str, ...] | None:
    """``Meta.ordering`` as the join reads a statement's ``ORDER BY``; None when unread."""
    if model.ordering is None or model.table is None:
        return None
    out = []
    for item in model.ordering:
        name = item.lstrip("-")
        column = model.pk if name == "pk" else model.attrs.get(name)
        if column is None or "__" in name or item.startswith("?"):
            return None
        out.append(f"{model.table}.{column}{' desc' if item.startswith('-') else ''}".lower())
    return tuple(out)


def _accessors(models: DjangoModels, rel: DjangoRelation) -> Iterator[tuple[str, _Accessor]]:
    """Each accessor *rel* gives: forward on its owner, reverse on its target."""
    if rel.kind in ("fk", "o2o"):
        yield rel.attr, _Accessor(rel.owner, rel.target, None, False, rel)
        if rel.related:
            yield (
                rel.related,
                _Accessor(rel.target or "", rel.owner, rel.column, rel.kind == "fk", rel),
            )
    else:
        through = rel.through
        yield rel.attr, _Accessor(rel.owner, rel.target, through[1] if through else None, True, rel)
        if rel.related:
            yield (
                rel.related,
                _Accessor(rel.target or "", rel.owner, through[2] if through else None, True, rel),
            )


# ---------------------------------------------------------------------------
# One module
# ---------------------------------------------------------------------------


#: Nodes :func:`_own` does not look inside: another scope, or one with no child.
_NOT_ENTERED = frozenset(
    {ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Name, ast.Constant}
)


def _own(node: ast.AST) -> list[ast.AST]:
    """Nodes of a scope (a function body, a module), not those of functions or classes in it."""
    out: list[ast.AST] = []
    stack = child_nodes(node)
    while stack:
        cur = stack.pop()
        out.append(cur)
        if type(cur) not in _NOT_ENTERED:
            stack.extend(child_nodes(cur))
    return out


def _scopes(tree: ast.Module) -> Iterator[tuple[ast.AST, ast.ClassDef | None, list[ast.AST]]]:
    """Every scope with the class directly holding it (a method's class) and its own nodes."""
    stack: list[tuple[ast.AST, ast.ClassDef | None]] = [(tree, None)]
    while stack:
        node, cls = stack.pop()
        nodes = _own(node)
        yield node, cls, nodes
        stack.extend(_child_scopes(node, cls, nodes))


def _child_scopes(
    node: ast.AST, cls: ast.ClassDef | None, nodes: list[ast.AST]
) -> Iterator[tuple[ast.AST, ast.ClassDef | None]]:
    """The functions and classes among scope *node*'s own *nodes*, each with the class holding it."""
    holder = cls if isinstance(node, ast.ClassDef) else None
    for child in nodes:
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child, holder
        elif isinstance(child, ast.ClassDef):
            yield child, child


class _ModuleReader:
    def __init__(self, reader: _Reader, mod: _Module) -> None:
        self.r = reader
        self.mod = mod
        self.models = reader.models
        self.migration = is_migration_path(mod.path)
        self.inner_imports = reader.inner_imports(mod)

    def read(self) -> None:
        for node in self.mod.nodes:
            if not isinstance(node, ast.Attribute):
                continue
            if node.attr in self.r.accessors and isinstance(node.ctx, ast.Load):
                self.r.found.reads.setdefault(node.attr, []).append((self.mod.path, node.lineno))
            elif node.attr in _VALIDATING:
                self.r.found.validates = True
        for scope, cls, nodes in _scopes(self.mod.tree):
            _Scope(self, scope, cls, nodes).read()

    def model_of(self, name: str, at: ast.AST) -> DjangoModel | None:
        """The repo model *name* spells in this module: defined here, imported, or the one of that name."""
        from .statement_sites import _import_of

        here = self.models.models.get(f"{self.mod.path}::{name}")
        if here is not None:
            return here
        inner = name in self.inner_imports
        imported = _import_of(self.mod, at, name) if inner else self.mod.imports.get(name)
        if imported is not None:
            source, original = imported
            return self._from_module(source, original)
        return None if name in self.mod.bound else self.models.model_named(name)

    def _from_module(self, dotted: str, name: str) -> DjangoModel | None:
        module = self.r.repo.module_named(dotted, self.mod.path, name)
        if module is None:
            return None  # outside the repo (django.contrib.auth.models), or not one file
        path = module.path
        found = self.models.models.get(f"{path}::{name}")
        if found is not None:
            return found
        # A package re-export: the one model of that name.
        model = self.models.model_named(name)
        return model if model is not None and path.endswith("__init__.py") else None

    def module_model(self, node: ast.Attribute) -> DjangoModel | None:
        """``models.Check`` where ``models`` is a repo module imported by name."""
        if not isinstance(node.value, ast.Name):
            return None
        owner = node.value.id
        dotted = self.mod.module_aliases.get(owner)
        if dotted is None and owner in self.mod.imports:
            source, original = self.mod.imports[owner]
            dotted = f"{source}.{original}" if source else original
        if dotted is None or dotted not in self.r.repo.by_dotted:
            return None
        return self._from_module(dotted, node.attr)

    def string_model(self, text: str) -> DjangoModel | None:
        label, _, name = text.partition(".")
        return self.r.labels.get((label, name.lower())) if name and "." not in name else None


def _outside_bases(bases: Iterable[str], repo: list[str]) -> bool:
    """Whether a base is neither a repo class (*repo*) nor Django's manager or QuerySet."""
    known = {*repo, "Manager", "QuerySet", "BaseManager"}
    return any(b not in known for b in bases)


def _manager_qs(owner: _ModelRef, attr: str) -> _Value:
    """``Model.<attr>``: the QuerySet of a manager the model declares or of
    Django's own; None for any other attribute."""
    if owner.historical and attr in ("objects", "_default_manager", "_base_manager"):
        return (_base_qs(owner.model, True),)
    if attr in owner.model.managers:
        return (_base_qs(owner.model, owner.model.managers[attr]),)
    if attr in ("_default_manager", "_base_manager"):
        return (_base_qs(owner.model, attr == "_default_manager" and _custom_default(owner.model)),)
    return None


def _super_get_queryset(func: ast.Attribute) -> bool:
    """``super().get_queryset``."""
    value = func.value
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "super"
        and func.attr == "get_queryset"
    )


def _unread_method(owner: tuple[_QS, ...], method: str) -> tuple[_QS, ...]:
    """A method this does not read: a QuerySet on the same tables saying nothing more."""
    if method in _SET_OPERATIONS:
        # ``(SELECT ...) UNION (SELECT ...)``: the first select's filters, and an unread one.
        return tuple(
            _QS(
                qs.model, qs.required | {UNREAD_FILTER}, closed=False, columns=None,
                computed=None, unsure=qs.unsure,
            )
            for qs in owner
        )  # fmt: skip
    return tuple(
        _QS(qs.model, closed=False, columns=None, computed=None, unsure=qs.unsure) for qs in owner
    )


def _in_bulk_filters(qs: _QS, call: ast.Call) -> _QS:
    """``in_bulk(ids)``: an ``IN`` on ``field_name`` (the primary key by default)."""
    if not call.args and not any(k.arg == "id_list" for k in call.keywords):
        return qs  # every row
    field = next((k.value for k in call.keywords if k.arg == "field_name"), None)
    if field is None:
        column = qs.model.pk
    elif isinstance(field, ast.Constant) and isinstance(field.value, str):
        column = _attr_column(qs.model, field.value)
    else:
        column = None
    if column is None:
        return replace(qs, closed=False)
    return replace(qs, required=qs.required | {column})


def _unsure_value(owner: tuple[_QS, ...], method: str) -> _Value:
    """A method on a QuerySet that may be no QuerySet: nothing it returns is
    followed, and any other method's result stays as unsure."""
    if method in _INSTANCE | _ROWS | _COUNT | _EXISTS | _AGGREGATE | _WRITES:
        return None
    return _unread_method(owner, method)


def _shortcut_call(node: ast.AST | None) -> bool:
    """``get_object_or_404(...)`` / ``get_list_or_404(...)`` called by name."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _SHORTCUTS
    )


def _iterated(node: ast.AST, parent: ast.AST | None) -> bool:
    """``for x in qs``, ``[... for x in qs]``, ``f(*qs)``, ``[*qs]``: unpacked here."""
    if isinstance(parent, (ast.For, ast.AsyncFor, ast.comprehension)) and parent.iter is node:
        return True
    return isinstance(parent, ast.Starred)


def _compared(node: ast.AST, parent: ast.Compare) -> str:
    """``x in qs`` iterates the QuerySet; any other comparison sends nothing."""
    if node not in parent.comparators:
        return "ignore"
    ops = parent.ops[parent.comparators.index(cast(ast.expr, node))]
    return "rows" if isinstance(ops, (ast.In, ast.NotIn)) else "ignore"


def _string_args(call: ast.Call) -> list[str]:
    """The string literals among a call's positional arguments."""
    return [a.value for a in call.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]


def _marked(qs: _QS, method: str, call: ast.Call) -> _QS:
    """``none``, ``select_related``, ``prefetch_related``; any other chain
    method leaves what the QuerySet says as it is."""
    if method == "none":
        return replace(qs, none=True)
    if method == "select_related":
        return replace(qs, columns_closed=False)
    if method == "prefetch_related":
        return replace(qs, prefetch=qs.prefetch + tuple(_string_args(call)))
    return qs


def _annotated(qs: _QS, method: str, call: ast.Call) -> _QS:
    """``annotate``, ``alias``, ``extra``: the column list is no longer read."""
    # An aggregate or function adds an expression item (``COUNT(...) AS "n"``).
    computed = True if method == "annotate" and _expressions(call) else None
    return replace(
        qs,
        columns=None,
        columns_closed=False,
        computed=computed,
        closed=qs.closed and method != "extra",
    )


def _selection_unread(qs: _QS, method: str, call: ast.Call, names: list[str]) -> bool:
    """Whether a column-picking call names more than fields by string
    (``values`` with keywords), or the columns before it are not read."""
    if len(names) != len(call.args) or (qs.columns is None and method != "values"):
        return True
    return bool(call.keywords) and method == "values"


def _picked(qs: _QS, method: str, names: list[str], picked: frozenset[str]) -> _QS:
    """What ``only``, ``defer``, ``values`` or ``values_list`` of the columns *picked* selects."""
    if method == "only":
        return replace(qs, columns=picked | {qs.model.pk}, columns_closed=qs.columns_closed)
    if method == "defer":
        return replace(
            qs, columns=(qs.columns or frozenset()) - picked, columns_closed=qs.columns_closed
        )
    if method == "values_list" and not names:
        return qs
    return replace(qs, columns=picked, columns_closed=True)


def _last(values: list[_Value]) -> _Value:
    """The last of *values*; None when there is none or it adds nothing."""
    return values[-1] if values and values[-1] is not _NEUTRAL else None


def _one_instance(found: _Value) -> _Value:
    """A row of a QuerySet on one table: an instance of its model; None otherwise."""
    return _Inst(found[0].model) if isinstance(found, tuple) and len(found) == 1 else None


def _names_in(target: ast.AST | None) -> list[str]:
    """Every name in an assignment target (``a``, ``a, (b, c)``, ``x[a]``)."""
    if target is None:
        return []
    return [n.id for n in ast.walk(target) if isinstance(n, ast.Name)]


#: The nodes :meth:`_Scope._bind_node` finds a name in.
_BINDING = frozenset(
    {ast.Assign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension}
    | {ast.AugAssign, ast.withitem, ast.ExceptHandler, ast.Global, ast.Nonlocal, ast.Import}
)


def _unfollowed_names(node: ast.AST) -> list[str]:
    """Names a statement binds to something not followed: an augmented
    assignment, ``with ... as``, ``except ... as``, ``global``, ``import``."""
    if isinstance(node, ast.AugAssign):
        return _names_in(node.target)
    if isinstance(node, ast.withitem):
        return _names_in(node.optional_vars)
    if isinstance(node, ast.ExceptHandler):
        return [node.name] if node.name else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    if isinstance(node, ast.Import):  # ``from x import M`` resolves through ``_import_of``
        return [(alias.asname or alias.name).split(".")[0] for alias in node.names]
    return []


class _Scope:
    """One function body (or a module or class body: nothing there is followed)."""

    def __init__(
        self,
        mr: _ModuleReader,
        node: ast.AST,
        cls: ast.ClassDef | None,
        nodes: list[ast.AST],
        bound: dict[str, _Value] | None = None,
        depth: int = 0,
    ) -> None:
        self.mr = mr
        self.r = mr.r
        self.node = node
        #: Parameters bound to a caller's QuerySet (:meth:`_pass`), and how deep that is.
        self.bound = bound or {}
        self.depth = depth
        self.cls = cls
        self.function = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        self.values: dict[int, _Value] = {}
        self.binds: dict[str, list[ast.AST]] = {}
        self.unknown: set[str] = set()
        self.partial: dict[str, list[_Value]] = {}
        self.merged: dict[str, _Value] = {}
        self.each: dict[str, list[_Value]] = {}
        self.busy: set[str] = set()
        #: The scope's own nodes (:func:`_own`).
        self.nodes = nodes
        if self.function:
            self._read_binds()

    # -- bindings -------------------------------------------------------------

    def _read_binds(self) -> None:
        fn = self.node
        assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        args = fn.args
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if a is not None:
                self.unknown.add(a.arg)
        for node in self.nodes:
            if type(node) in _BINDING:
                self._bind_node(node)
        for nodes in self.binds.values():
            nodes.sort(key=_position)

    def _bind_node(self, node: ast.AST) -> None:
        """The names one statement of the function binds: followed, or unknown."""
        if isinstance(node, ast.Assign):
            for t in node.targets:
                self._bind_target(t, node)
        elif (
            isinstance(node, (ast.AnnAssign, ast.NamedExpr)) and node.value is not None
        ) or isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            self._bind_target(node.target, node)
        else:
            self.unknown.update(_unfollowed_names(node))

    def _bind_target(self, target: ast.AST, node: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self.binds.setdefault(target.id, []).append(node)
        elif isinstance(target, ast.Tuple) and isinstance(node, ast.Assign) and target.elts:
            self._bind_tuple(target, node)
        else:
            self.unknown.update(_names_in(target))

    def _bind_tuple(self, target: ast.Tuple, node: ast.Assign) -> None:
        """``a, b = ...``: only ``obj`` of ``obj, created = M.objects.get_or_create(...)``
        is followed (an instance), every other name is unknown."""
        if not target.elts:
            return
        first = target.elts[0]
        self.unknown.update(
            n.id for n in ast.walk(target) if isinstance(n, ast.Name) and n is not first
        )
        if not isinstance(first, ast.Name):
            return
        if self._get_or_create(node.value):
            self.binds.setdefault(first.id, []).append(node)
        else:
            self.unknown.add(first.id)

    def _get_or_create(self, value: ast.expr) -> bool:
        return (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
            and value.func.attr in ("get_or_create", "update_or_create")
        )

    def _bound_value(self, node: ast.AST, name: str) -> _Value:
        if isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            return _one_instance(self.value(node.iter))
        # :meth:`_bind_node` binds only these, and an ``AnnAssign`` only with a value.
        assert (
            isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and node.value is not None
        )
        value = node.value
        first = node.targets[0] if isinstance(node, ast.Assign) else None
        if (
            isinstance(first, ast.Tuple)
            and first.elts
            and isinstance(first.elts[0], ast.Name)
            and first.elts[0].id == name
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Attribute)
        ):
            # get_or_create's receiver (:meth:`_bind_tuple` binds no other tuple).
            return _one_instance(self.value(value.func.value))
        if isinstance(value, ast.Constant) and value.value is None:
            return _NEUTRAL
        return self.value(value)

    def name_value(self, name: str, at: ast.AST, *, merged: bool = False) -> _Value:
        """What *name* holds where *at* reads it. A name assigned only by
        statements of the function's own body (no branch, no loop) holds its
        last assignment before *at*; else every assignment, merged (*merged*
        always merges: how the name is used anywhere)."""
        if name in self.partial:
            return self._partial_value(name)
        if (
            not merged
            and name in self.binds
            and name not in self.unknown
            and self._sequential(name)
        ):
            return self._value_before(name, at)
        if name in self.merged:
            return self.merged[name]
        return self._merged_value(name, at)

    def _partial_value(self, name: str) -> _Value:
        """*name* read while its own assignments are read: those read so far."""
        values = self.partial[name]
        if self._sequential(name):
            return _last(values)
        return _merge(values) if values else None

    def _value_before(self, name: str, at: ast.AST) -> _Value:
        """A name assigned only by the function's own statements: its last assignment before *at*."""
        self.name_value(name, at, merged=True)  # reads each assignment once
        values = self.each.get(name, [])
        return _last(
            [v for b, v in zip(self.binds[name], values, strict=False) if _end(b) <= _start(at)]
        )

    def _merged_value(self, name: str, at: ast.AST) -> _Value:
        """Every assignment of *name* merged, or what it holds when this scope does not assign it."""
        if self.cls is not None and self.function and self._first_param() == name:
            return self._self_value(name) if name not in self.binds else None
        if name in self.bound and name not in self.binds:
            return self.bound[name]
        if name in self.unknown or name in self.busy:
            return None
        binds = self.binds.get(name)
        if not binds:
            return self._outer_name(name, at)
        return self._read_assignments(name, binds)

    def _read_assignments(self, name: str, binds: list[ast.AST]) -> _Value:
        """Read each assignment of *name* once (a read of it meanwhile sees
        :meth:`_partial_value`) and keep them, merged."""
        self.busy.add(name)
        self.partial[name] = []
        for bind in binds:
            self.partial[name].append(self._bound_value(bind, name))
        values = self.partial.pop(name)
        self.busy.discard(name)
        self.each[name] = values
        self.merged[name] = _merge(values)
        return self.merged[name]

    def _sequential(self, name: str) -> bool:
        body = getattr(self.node, "body", [])
        binds = self.binds.get(name, ())
        return self.function and all(
            isinstance(b, (ast.Assign, ast.AnnAssign)) and b in body for b in binds
        )

    def _outer_name(self, name: str, at: ast.AST) -> _Value:
        """A name not bound here: ``self``/``cls`` in a method, or a model class."""
        if self.function and name in self.unknown:
            return None
        model = self.mr.model_of(name, at)
        return _ModelRef(model) if model is not None else None

    def _first_param(self) -> str | None:
        fn = self.node
        assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        params = [*fn.args.posonlyargs, *fn.args.args]
        static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in fn.decorator_list)
        return params[0].arg if params and not static else None

    def _defines_get_queryset(self) -> bool:
        """Whether this manager or QuerySet class (or a repo base of it) may change
        every statement through it: a ``get_queryset`` of its own, or a base the
        repo does not declare other than Django's."""
        cls = self.r.models.named(self.cls.name) if self.cls is not None else None
        seen: set[str] = set()
        while cls is not None and cls.key not in seen:
            seen.add(cls.key)
            repo = [b for b in cls.bases if self.r.models.named(b) is not None]
            if "get_queryset" in cls.methods or len(repo) > 1 or _outside_bases(cls.bases, repo):
                return True
            cls = self.r.models.named(repo[0]) if repo else None
        return cls is None and not seen

    def _self_value(self, name: str) -> _Value:
        assert self.cls is not None
        fn = self.node
        assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        classmethod_ = any(
            isinstance(d, ast.Name) and d.id == "classmethod" for d in fn.decorator_list
        )
        model = self.r.models.models.get(f"{self.mr.mod.path}::{self.cls.name}")
        if model is not None:
            return _ModelRef(model) if classmethod_ else _Inst(model)
        users = self.r.manager_models.get(self.cls.name, [])
        if users and not classmethod_:
            # A manager or QuerySet class: ``self`` is a QuerySet of each model using it.
            custom = self._defines_get_queryset()
            return tuple(_base_qs(m, custom) for m in {m.key: m for m in users}.values())
        return None

    # -- values ---------------------------------------------------------------

    def value(self, node: ast.AST) -> _Value:
        key = id(node)
        if key not in self.values:
            self.values[key] = None  # recursion-safe
            self.values[key] = self._value(node)
        return self.values[key]

    def _value(self, node: ast.AST) -> _Value:
        if isinstance(node, ast.Name):
            return self.name_value(node.id, node)
        if isinstance(node, ast.Attribute):
            return self._attribute(node)
        if isinstance(node, ast.Call):
            return self._call(node)
        if isinstance(node, ast.Subscript):
            inner = self.value(node.value)
            if isinstance(inner, tuple):
                if isinstance(node.slice, ast.Slice):
                    return inner
                return _Inst(inner[0].model) if len(inner) == 1 else None
        return None

    def _attribute(self, node: ast.Attribute) -> _Value:
        owner = self.value(node.value)
        if isinstance(owner, _ModelRef):
            return _manager_qs(owner, node.attr)
        if isinstance(owner, tuple) and node.attr == "model" and len(owner) == 1:
            return _ModelRef(owner[0].model)
        if owner is None and isinstance(node.value, ast.Name):
            model = self.mr.module_model(node)
            if model is not None:
                return _ModelRef(model)
        if isinstance(owner, _Inst) and node.attr == "__class__":
            return _ModelRef(owner.model)
        return self._accessor(owner, node)

    def _accessor(self, owner: _Value, node: ast.Attribute) -> _Value:
        """``instance.<accessor>``: typed by the instance, else every relation
        of that name, and then only when a QuerySet method follows (``x.checks``
        alone may be anything: a module's function, another object's field)."""
        found, typed = self._accessors_read(owner, node)
        if not found:
            return None
        many = [a for a in found if a.many]
        if len(many) != len(found):
            one = [a.rows for a in found if not a.many and a.rows]
            return (
                _Inst(self.r.models.models[one[0]]) if len(one) == 1 and len(found) == 1 else None
            )
        managers = self._related_managers(many)
        if typed or not isinstance(managers, tuple):
            return managers
        if all(node.attr == f"{qs.model.name.lower()}_set" for qs in managers):
            return managers  # Django's own reverse name (``check.ping_set``)
        # Ceiling: ``x.checks`` on an untyped ``x`` may be any object's
        # ``checks``; it stays open until a Django-only method proves it.
        return tuple(replace(qs, unsure=True) for qs in managers)

    def _accessors_read(
        self, owner: _Value, node: ast.Attribute
    ) -> tuple[list[_Accessor] | None, bool]:
        """The relations ``owner.<name>`` may read, and whether the instance's
        own: else every one of that name when a QuerySet method follows (an
        instance of a proxy or child model reads its parent's too)."""
        found = self.r.accessors.get(node.attr)
        if not found or isinstance(owner, (_ModelRef, tuple)):
            return None, False
        if isinstance(owner, _Inst):
            line = self.r.ancestry(owner.model.key)
            own = [a for a in found if a.owner in line]
            return (own, True) if own else (None, False)
        if not self._continued(node) or self._module_name(node.value):
            return None, False
        return found, False

    def _related_managers(self, many: list[_Accessor]) -> _Value:
        """The QuerySets of related managers: each target's rows by the relation's key."""
        out = []
        for a in many:
            model = self.r.models.models.get(a.rows or "")
            if model is None:
                return None
            base = _base_qs(model, _custom_default(model))
            filters = frozenset({a.column}) if a.column else frozenset()
            out.append(replace(base, required=filters, closed=base.closed and a.column is not None))
        return tuple(out)

    def _call(self, node: ast.Call) -> _Value:
        func = node.func
        if isinstance(func, ast.Name):
            return self._name_call(node, func.id)
        if not isinstance(func, ast.Attribute):
            return None
        if func.attr == "get_model":
            return self._get_model(node)
        owner = self.value(func.value)
        if not isinstance(owner, tuple):
            return self._self_queryset() if _super_get_queryset(func) else None
        return self._method_value(node, func.attr, owner)

    def _name_call(self, node: ast.Call, name: str) -> _Value:
        """``type(instance)``, or a shortcut that returns one instance (``get_object_or_404``)."""
        if name == "type" and len(node.args) == 1:
            inst = self.value(node.args[0])
            return _ModelRef(inst.model) if isinstance(inst, _Inst) else None
        if name in _SHORTCUTS and node.args:
            inner = self._as_qs(node.args[0])
            if inner and _SHORTCUTS[name] == "get" and len(inner) == 1:
                return _Inst(inner[0].model)
        return None

    def _method_value(self, node: ast.Call, method: str, owner: tuple[_QS, ...]) -> _Value:
        """What a QuerySet method called on *owner* returns."""
        if method not in _CHAIN and any(qs.unsure for qs in owner):
            return _unsure_value(owner, method)
        if method in _INSTANCE or method in ("get_or_create", "update_or_create"):
            return _Inst(owner[0].model) if len(owner) == 1 and method in _INSTANCE else None
        if method in _ROWS | _COUNT | _EXISTS | _AGGREGATE | _WRITES:
            return None
        if method in _CHAIN:
            return tuple(self._apply(qs, method, node) for qs in owner)
        # A method of the repo's manager or QuerySet: what its returns give.
        returned = self.r.method_returns(owner, method)
        if returned is not _UNREAD:
            return returned
        return _unread_method(owner, method)

    def _continued(self, node: ast.AST) -> bool:
        """Whether a QuerySet method is called on *node* (``node.filter(...)``)."""
        parent = self._parent(node)
        call = self._parent(parent) if isinstance(parent, ast.Attribute) else None
        return isinstance(call, ast.Call) and call.func is parent

    def _module_name(self, node: ast.AST) -> bool:
        """A name bound to a module (``views.checks``)."""
        if not isinstance(node, ast.Name):
            return False
        name = node.id
        if name in self.mr.mod.module_aliases:
            return True
        imported = self.mr.mod.imports.get(name)
        return (
            imported is not None
            and (f"{imported[0]}.{imported[1]}" if imported[0] else imported[1])
            in self.r.repo.by_dotted
        )

    def _self_queryset(self) -> _Value:
        if self.cls is None:
            return None
        users = self.r.manager_models.get(self.cls.name, [])
        return tuple(_base_qs(m, False) for m in {m.key: m for m in users}.values()) or None

    def _get_model(self, node: ast.Call) -> _Value:
        """``apps.get_model("app", "Model")`` or ``get_model("app.Model")``."""
        args = [
            a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)
        ]
        if len(args) != len(node.args) or not args:
            return None
        text = ".".join(args) if len(args) == 2 else args[0]
        model = self.mr.string_model(text)
        return _ModelRef(model, historical=self.mr.migration) if model is not None else None

    def _as_qs(self, node: ast.AST) -> tuple[_QS, ...] | None:
        found = self.value(node)
        if isinstance(found, _ModelRef):
            if "objects" not in found.model.managers and not found.model.managers:
                return None
            custom = _custom_default(found.model)
            return (_base_qs(found.model, custom),)
        return found if isinstance(found, tuple) else None

    # -- chain methods ---------------------------------------------------------

    def _apply(self, qs: _QS, method: str, call: ast.Call) -> _QS:
        if qs.unsure and method in _DJANGO_ONLY:
            qs = replace(qs, unsure=False)
        if method in ("filter", "exclude", "complex_filter"):
            return self._filtered(qs, call)
        if method in ("only", "defer", "values", "values_list"):
            return self._selected(qs, method, call)
        if method in ("annotate", "alias", "extra"):
            return _annotated(qs, method, call)
        return _marked(qs, method, call)

    def _selected(self, qs: _QS, method: str, call: ast.Call) -> _QS:
        names = _string_args(call)
        if _selection_unread(qs, method, call, names):
            return replace(qs, columns=None, columns_closed=False, computed=None)
        if method == "values" and not names:
            return qs if qs.computed is False else replace(qs, columns=None, columns_closed=False)
        picked = self._columns(qs.model, names, alias=method in ("values", "values_list"))
        if picked is None or qs.computed is not False:
            return replace(qs, columns=None, columns_closed=False, computed=None)
        return _picked(qs, method, names, picked)

    @classmethod
    def _columns(
        cls, model: DjangoModel, names: list[str], *, alias: bool
    ) -> frozenset[str] | None:
        """The columns of the fields *names*; None when one is not read."""
        columns = [cls._column(model, n, alias=alias) for n in names]
        return None if None in columns else frozenset(c for c in columns if c)

    @staticmethod
    def _column(model: DjangoModel, name: str, *, alias: bool) -> str | None:
        """A local field's column; with *alias* (``values``), only when the
        statement names it under that column (``AS`` the same name)."""
        if name == "pk" or name == model.pk:
            return None if alias and name != model.pk else model.pk
        column = _attr_column(model, name)
        if column is None:
            return None
        return None if alias and column != name else column

    def _filtered(self, qs: _QS, call: ast.Call) -> _QS:
        required, closed = set(qs.required), qs.closed
        for kw in call.keywords:
            if kw.arg is None:
                closed = False
                continue
            column = self._lookup(qs.model, kw.arg, kw.value)
            if column is None:
                closed = False
            else:
                required.add(column)
        for arg in call.args:
            found = self._q(qs.model, arg)
            if found is None:
                closed = False
            else:
                columns, all_read = found
                required |= columns
                closed &= all_read
        return replace(qs, required=frozenset(required), closed=closed)

    def _q(self, model: DjangoModel, node: ast.AST) -> tuple[set[str], bool] | None:
        """The columns a ``Q(...)`` tree (``|``, ``&``, ``~``) names, and whether all were read."""
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitOr, ast.BitAnd)):
            return self._q_both(model, node)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Invert):
            return self._q(model, node.operand)
        if not (
            isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Q"
        ):
            return None
        return self._q_columns(model, node)

    def _q_both(self, model: DjangoModel, node: ast.BinOp) -> tuple[set[str], bool] | None:
        """``Q(...) | Q(...)``, ``Q(...) & Q(...)``: the columns of both sides."""
        left, right = self._q(model, node.left), self._q(model, node.right)
        if left is None or right is None:
            return None
        return left[0] | right[0], left[1] and right[1]

    def _q_columns(self, model: DjangoModel, node: ast.Call) -> tuple[set[str], bool]:
        """The columns one ``Q(...)`` call's lookups name, and whether all were read."""
        columns: set[str] = set()
        read = not node.args
        for kw in node.keywords:
            column = self._lookup(model, kw.arg, kw.value) if kw.arg else None
            if column is None:
                read = False
            else:
                columns.add(column)
        return columns, read

    def _lookup(self, model: DjangoModel, key: str, value: ast.expr) -> str | None:
        """The column a lookup renders first by name (``t.col = $1``), or None."""
        if self._is_query(value):
            return None  # a subquery's text: its own WHERE rides along
        column, plain = _field_column(model, key, self.r.hop)
        return column if plain else None

    def _is_query(self, node: ast.expr) -> bool:
        return any(
            isinstance(self.value(n), tuple)
            for n in ast.walk(node)
            if isinstance(n, (ast.Call, ast.Name, ast.Attribute))
        )

    # -- uses ---------------------------------------------------------------------

    def read(self) -> None:
        for node in self.nodes:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self._string(node)
            elif isinstance(
                node, (ast.Name, ast.Attribute, ast.Call, ast.Subscript)
            ) and not isinstance(getattr(node, "ctx", None), (ast.Store, ast.Del)):
                self._read_value(node)

    def _read_value(self, node: ast.Name | ast.Attribute | ast.Call | ast.Subscript) -> None:
        """One expression read: a QuerySet used, or a model class handed on."""
        found = self.value(node)
        if isinstance(node, ast.Call) and self.function:
            self._shortcut(node)
        if isinstance(found, tuple):
            self._use(node, found)
        elif isinstance(found, _ModelRef) and isinstance(node, (ast.Name, ast.Attribute, ast.Call)):
            self._model_use(node, found.model)

    def _shortcut(self, call: ast.Call) -> None:
        """``get_object_or_404(Model, ...)``: the shortcut evaluates the model's QuerySet."""
        name = call.func.id if isinstance(call.func, ast.Name) else None
        if (
            name not in _SHORTCUTS
            or not call.args
            or not isinstance(self.value(call.args[0]), _ModelRef)
        ):
            return
        for qs in self._as_qs(call.args[0]) or ():
            self._evaluate(qs, _SHORTCUTS[name], call.args[0], call)

    def _parent(self, node: ast.AST) -> ast.AST | None:
        return self.mr.mod.parents.get(node)

    def _use(self, node: ast.expr, found: tuple[_QS, ...]) -> None:
        parent = self._parent(node)
        if not self.function:
            self._open(node, found)
            return
        kind = self._context(node, parent)
        if kind in ("chain", "ignore", "passed"):
            return
        if kind == "open":
            self._open(node, found)
            return
        for qs in found:
            self._evaluate(qs, kind, node, parent)

    def _context(self, node: ast.AST, parent: ast.AST | None) -> str:
        """How a QuerySet expression is used: continued (``chain``), sent
        (``rows``, ``count``, ...), dropped (``ignore``) or passed on (``open``)."""
        if isinstance(parent, ast.Attribute) and parent.value is node:
            return self._method_context(parent)
        if isinstance(parent, ast.Subscript) and parent.value is node:
            return "chain" if isinstance(parent.slice, ast.Slice) else "rows"
        if isinstance(parent, ast.BoolOp) and parent.values[-1] is node:
            # ``a or qs`` may be the QuerySet itself: used as the whole expression
            # is; a method on the whole (``(a or qs).filter``) is not followed.
            kind = self._context(parent, self._parent(parent))
            return kind if kind in ("rows", "ignore") else "open"
        if _iterated(node, parent) or self._bool_context(node, parent):
            return "rows"
        if isinstance(parent, ast.Compare):
            return _compared(node, parent)
        return self._handed_context(node, parent)

    def _method_context(self, attribute: ast.Attribute) -> str:
        """``qs.<method>(...)``: the method when it sends, else ``chain``."""
        call = self._parent(attribute)
        if not (isinstance(call, ast.Call) and call.func is attribute):
            return "ignore"  # ``qs.query``, ``qs.model``: no statement
        method = attribute.attr
        if method == "iterator":
            return self._iterator_context(call)
        return method if method in _ROWS | _COUNT | _EXISTS | _AGGREGATE | _WRITES else "chain"

    def _iterator_context(self, call: ast.Call) -> str:
        """``qs.iterator()`` sends when it is consumed: here (a loop, ``list``),
        nothing when dropped, and wherever it goes when it leaves (open)."""
        parent = self._parent(call)
        if _iterated(call, parent):
            return "iterator"
        if isinstance(parent, ast.Call) and call in parent.args:
            name = parent.func.id if isinstance(parent.func, ast.Name) else None
            if name not in _LAZY_WRAPPERS and self._consumes(parent, name):
                return "iterator"
        return "ignore" if isinstance(parent, ast.Expr) else "open"

    def _handed_context(self, node: ast.AST, parent: ast.AST | None) -> str:
        """A QuerySet handed to a call, a keyword or a name, or dropped."""
        if isinstance(parent, ast.Call) and node in parent.args:
            return self._argument_context(node, parent)
        if isinstance(parent, ast.keyword):
            call = self._parent(parent)
            return "ignore" if isinstance(call, ast.Call) and self._subquery(call) else "open"
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) and parent.value is node:
            return self._assigned(parent)
        return "ignore" if isinstance(parent, ast.Expr) else "open"

    def _argument_context(self, node: ast.AST, call: ast.Call) -> str:
        """A QuerySet passed by position to *call*."""
        name = call.func.id if isinstance(call.func, ast.Name) else None
        if self._consumes(call, name):
            return "rows"
        if name in _SHORTCUTS and call.args[0] is node:
            return "get" if _SHORTCUTS[name] == "get" else "rows"
        if self._subquery(call):
            return "ignore"
        return "passed" if self._pass(call, node) else "open"

    def _consumes(self, call: ast.Call, name: str | None) -> bool:
        """``list(qs)``, ``len(qs)``, ``seen.update(qs)``, ``out.extend(qs)``: the call iterates it."""
        if name in _EVALUATING:
            return True
        return (
            isinstance(call.func, ast.Attribute)
            and call.func.attr in _CONSUMING
            and not isinstance(self.value(call.func.value), tuple)
        )

    def _pass(self, call: ast.Call, arg: ast.AST) -> bool:
        """A QuerySet passed by position to a function this module defines (a
        nested helper, a module-level one) called by name: that function is
        read with its parameter bound to it, so its sites sit where it sends
        (up to :data:`_MAX_PASS` calls deep). False when it cannot be placed."""
        if not isinstance(call.func, ast.Name) or self.depth >= _MAX_PASS:
            return False
        if any(isinstance(a, ast.Starred) for a in call.args) or any(
            k.arg is None for k in call.keywords
        ):
            return False
        target = self._local_function(call.func.id)
        if target is None or not isinstance(self.value(arg), tuple):
            return False
        params = [a.arg for a in [*target.args.posonlyargs, *target.args.args]]
        index = call.args.index(cast(ast.expr, arg))
        if index >= len(params):
            return False
        name = params[index]
        bound = {name: self.value(arg)}
        callee = _Scope(self.mr, target, None, _own(target), bound, self.depth + 1)
        if name in callee.binds:
            return False  # reassigned there: its value is not one
        callee.read()
        return True

    def _local_function(self, name: str) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
        """The one function *name* is in this scope: nested here, else at module level."""
        found = [
            n for n in [*self.nodes, *self.mr.mod.tree.body]
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name
        ]  # fmt: skip
        nested = [n for n in found if n in self.nodes]
        pick = nested or found
        if len(pick) != 1 or name in self.binds or (not nested and name in self.mr.mod.rebound):
            return None
        return pick[0]

    def _subquery(self, call: ast.Call) -> bool:
        """A call that puts its QuerySet argument inside another statement's text."""
        if isinstance(call.func, ast.Name) and call.func.id in _SUBQUERY:
            return True
        if (
            isinstance(call.func, ast.Attribute)
            and call.func.attr in _CHAIN | _ROWS | _COUNT | _EXISTS | _WRITES
            and call.func.attr not in _EVALUATES_ARGUMENT
        ):
            return isinstance(self.value(call.func.value), tuple)
        return False

    def _bool_context(self, node: ast.AST, parent: ast.AST | None) -> bool:
        if isinstance(parent, (ast.If, ast.While, ast.IfExp, ast.Assert)) and parent.test is node:
            return True
        if isinstance(parent, ast.UnaryOp) and isinstance(parent.op, ast.Not):
            return True
        return isinstance(parent, ast.BoolOp)

    def _assigned(self, stmt: ast.Assign | ast.AnnAssign | ast.NamedExpr) -> str:
        """A QuerySet bound to a local name the reader follows, else passed on."""
        target = stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
        if isinstance(stmt, ast.Assign) and len(stmt.targets) != 1:
            return "open"
        if not isinstance(target, ast.Name):
            return "open"
        if self._closure_reads(target.id):
            return "open"  # a nested function sends it, whenever it runs
        merged = self.name_value(target.id, target, merged=True)
        return "ignore" if isinstance(merged, tuple) else "open"

    def _closure_reads(self, name: str) -> bool:
        """Whether a function or class nested in this one reads *name*."""
        return any(
            isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Load)
            for nested in self.nodes
            if isinstance(nested, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            for n in ast.walk(nested)
        )

    def _evaluate(self, qs: _QS, kind: str, node: ast.expr, parent: ast.AST | None) -> None:
        if qs.none or qs.model.table is None:
            return
        call = self._parent(parent) if isinstance(parent, ast.Attribute) else None
        qs = self._sent_filters(qs, kind, call, parent)
        if kind in ("update", "create", "bulk_create", "bulk_update"):
            return
        if qs.unsure and kind not in _DJANGO_ONLY:
            self._open(node, (qs,))
            return
        line = _evaluation_line(node, parent)
        self.r.found.sites.append(_site(self.mr.mod.path, line, qs, kind, call))
        if kind not in _COUNT | _EXISTS | _AGGREGATE:
            self.r.found.sites.extend(self._prefetch_sites(qs, line))

    def _sent_filters(
        self, qs: _QS, kind: str, call: ast.AST | None, parent: ast.AST | None
    ) -> _QS:
        """*qs* with the lookups the sending call adds (``get(pk=1)``,
        ``in_bulk(ids)``, ``get_object_or_404(M, pk=1)``)."""
        if isinstance(call, ast.Call) and kind in ("get", "get_or_create", "update_or_create"):
            return self._filtered(qs, _lookup_call(call))
        if kind == "in_bulk" and isinstance(call, ast.Call):
            return _in_bulk_filters(qs, call)
        if kind in ("get", "rows") and _shortcut_call(parent):
            assert isinstance(parent, ast.Call)
            return self._filtered(
                qs, ast.Call(func=parent.func, args=parent.args[1:], keywords=parent.keywords)
            )
        return qs

    def _prefetch_sites(self, qs: _QS, line: int) -> Iterator[StatementSite]:
        for name in qs.prefetch:
            accessors = () if "__" in name else self.r.accessors.get(name, ())
            for a in accessors:
                site = self._prefetch_site(qs, a, line)
                if site is not None:
                    yield site

    def _prefetch_site(self, qs: _QS, a: _Accessor, line: int) -> StatementSite | None:
        """The load a ``prefetch_related`` of accessor *a* sends for *qs*'s rows; None when it is not one of its model's."""
        if a.owner != qs.model.key:
            return None
        rows = self.r.models.models.get(a.rows or "")
        if rows is None or rows.table is None:
            return None
        column = a.column if a.many else rows.pk
        custom = _custom_default(rows)
        filters = Columns(frozenset({column}), closed=not custom) if column else None
        return StatementSite(
            self.mr.mod.path, line, "sql", "table", rows.table, "select", "model", filters=filters
        )

    def _open(self, node: ast.AST, found: Iterable[_QS]) -> None:
        """Open sites: whoever evaluates the QuerySet may add to it, never take
        away, so its filter columns read so far are a floor."""
        line = getattr(node, "lineno", 0)
        for qs in found:
            if qs.model.table is not None and not qs.none:
                floor = Columns(qs.required, frozenset(), False) if qs.required else None
                self.r.found.sites.append(
                    StatementSite(
                        self.mr.mod.path,
                        line,
                        "sql",
                        "table",
                        qs.model.table,
                        "select",
                        "open",
                        filters=floor,
                    )
                )

    # -- model classes and strings -------------------------------------------------

    def _model_use(self, node: ast.expr, model: DjangoModel) -> None:
        parent = self._parent(node)
        if isinstance(parent, ast.Attribute) and parent.value is node:
            return  # ``M.objects`` (followed as a QuerySet), ``M.DoesNotExist``
        if self._harmless(node, parent) or self._bound_model(node, parent):
            return
        handed = self._handed_to_django(node, parent)
        if handed is None:
            self._open(node, [_base_qs(model, True)])
            return
        kind, admin = handed
        self.r.found.sites.extend(
            self.r.framework_sites(model, kind, admin, (self.mr.mod.path, node.lineno))
        )

    def _bound_model(self, node: ast.expr, parent: ast.AST | None) -> bool:
        """``model = Check`` in a function, the name holding a model class
        wherever it is bound: its uses are read."""
        if not (
            self.function
            and isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr))
            and parent.value is node
        ):
            return False
        target = parent.targets[0] if isinstance(parent, ast.Assign) else parent.target
        return isinstance(target, ast.Name) and isinstance(
            self.name_value(target.id, target, merged=True), _ModelRef
        )

    def _handed_to_django(
        self, node: ast.AST, parent: ast.AST | None
    ) -> tuple[str, ast.ClassDef | None] | None:
        """Where Django's own code takes the model and what it sends is known:
        an admin registration (``admin.site.register(M[, MAdmin])``,
        ``@admin.register(M)``), a ``ModelForm``'s ``Meta.model``, an admin
        inline's ``model``. ``(kind, the admin class when read)``; None otherwise."""
        if (
            isinstance(parent, ast.Call)
            and _callee_name(parent) == "register"
            and node in parent.args
        ):
            return self._registered(parent)
        if not (
            isinstance(parent, ast.Assign) and parent.value is node and len(parent.targets) == 1
        ):
            return None
        target = parent.targets[0]
        holder = self._parent(parent)
        if not (
            isinstance(target, ast.Name)
            and target.id == "model"
            and isinstance(holder, ast.ClassDef)
        ):
            return None
        return self._model_holder(holder)

    def _registered(self, call: ast.Call) -> tuple[str, ast.ClassDef | None]:
        """An admin registration: the admin class when it is read."""
        holder = self._parent(call)
        if isinstance(holder, ast.ClassDef) and call in holder.decorator_list:
            return "admin", holder
        if len(call.args) == 1:
            return "admin", None
        second = call.args[1]
        found = self._class_named(second.id) if isinstance(second, ast.Name) else None
        return ("admin", found) if found is not None else ("admin_unread", None)

    def _model_holder(self, holder: ast.ClassDef) -> tuple[str, ast.ClassDef | None] | None:
        """``model = M`` in class *holder*: a ``ModelForm``'s ``Meta`` or an admin inline."""
        if holder.name == "Meta":
            outer = self._parent(holder)
            if isinstance(outer, ast.ClassDef) and any(
                _last_base(b).endswith("ModelForm") for b in outer.bases
            ):
                return "form", None
            return None
        if any(_last_base(b).endswith("Inline") for b in holder.bases):
            return "inline", None
        return None

    def _class_named(self, name: str) -> ast.ClassDef | None:
        found = [c for c in self.mr.mod.classes if c.name == name]
        return found[0] if len(found) == 1 else None

    def _harmless(self, node: ast.AST, parent: ast.AST | None) -> bool:
        """A model class used where no statement can come of it."""
        if isinstance(parent, ast.Call):
            return _harmless_call(node, parent)
        if isinstance(parent, ast.keyword):
            return self._harmless_keyword(parent)
        if isinstance(parent, (ast.ClassDef, ast.Compare, ast.Expr)):
            return True
        if isinstance(parent, ast.Subscript) and parent.value is not node:
            return True  # ``QuerySet[Check]``: a type
        if isinstance(parent, (ast.Tuple, ast.List)) and isinstance(self._parent(parent), ast.Call):
            return _type_check(self._parent(parent))
        return self._annotation(node)

    def _harmless_keyword(self, keyword: ast.keyword) -> bool:
        """``sender=M`` (a signal), or a keyword of a relation field."""
        call = self._parent(keyword)
        ctor = _callee_name(call) if isinstance(call, ast.Call) else None
        return keyword.arg == "sender" or ctor in _RELATION_CTORS

    def _annotation(self, node: ast.AST) -> bool:
        child, cur = node, self._parent(node)
        while cur is not None:
            if isinstance(cur, ast.arg) and cur.annotation is child:
                return True
            if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)) and cur.returns is child:
                return True
            if isinstance(cur, ast.AnnAssign) and cur.annotation is child:
                return True
            if not isinstance(cur, (ast.Subscript, ast.Tuple, ast.BinOp, ast.Attribute, ast.List)):
                return False
            child, cur = cur, self._parent(cur)
        return False

    def _string(self, node: ast.Constant) -> None:
        """``"app.Model"`` outside a relation field: settings or code that loads it by name."""
        if self.mr.migration or "." not in node.value or len(node.value) > 100:
            return
        model = self.mr.string_model(node.value)
        if model is None or self._model_loader_arg(node):
            return
        self._open(node, [_base_qs(model, True)])

    def _model_loader_arg(self, node: ast.Constant) -> bool:
        """A string a relation field or ``get_model`` reads, by position or keyword."""
        parent = self._parent(node)
        if isinstance(parent, ast.keyword):
            parent = self._parent(parent)
        if not isinstance(parent, ast.Call):
            return False
        name = _callee_name(parent)
        return name in _RELATION_CTORS or name == "get_model"


def _lookup_call(call: ast.Call) -> ast.Call:
    """*call* without ``defaults``/``create_defaults``: the lookups of a ``get_or_create``."""
    keywords = [k for k in call.keywords if k.arg not in ("defaults", "create_defaults")]
    return ast.Call(func=call.func, args=call.args, keywords=keywords)


def _evaluation_line(node: ast.expr, parent: ast.AST | None) -> int:
    """The line a QuerySet is sent on: its parent's (a call, a loop), or its
    own in a comprehension."""
    if isinstance(parent, ast.comprehension):
        return node.lineno
    return getattr(
        parent if isinstance(parent, ast.AST) and hasattr(parent, "lineno") else node, "lineno", 0
    )


def _harmless_call(node: ast.AST, call: ast.Call) -> bool:
    """A model class called (``M(...)``: an instance, its save a write) or
    handed to a call that sends nothing for it."""
    if call.func is node:
        return True
    name = _callee_name(call)
    return name in _HARMLESS_CALLS | _RELATION_CTORS or (
        name in _SHORTCUTS and call.args[:1] == [node]
    )


def _type_check(call: ast.AST | None) -> bool:
    """``isinstance(x, (M, ...))``, ``issubclass(...)``."""
    return (
        isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id in ("isinstance", "issubclass")
    )


def _start(node: ast.AST) -> tuple[int, int]:
    return (getattr(node, "lineno", 0), getattr(node, "col_offset", 0))


def _end(node: ast.AST) -> tuple[int, int]:
    return (getattr(node, "end_lineno", 0) or 0, getattr(node, "end_col_offset", 0) or 0)


def _position(node: ast.AST) -> tuple[int, int]:
    """Where a binding sits (a comprehension by its target)."""
    at = node.target if isinstance(node, ast.comprehension) else node
    return (getattr(at, "lineno", 0), getattr(at, "col_offset", 0))


def _callee_name(call: ast.Call) -> str | None:
    if isinstance(call.func, ast.Name):
        return call.func.id
    return call.func.attr if isinstance(call.func, ast.Attribute) else None


def _last_base(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _literal_strings(node: ast.expr | None) -> list[str] | None:
    """A tuple or list of string literals; None for anything else."""
    if not isinstance(node, (ast.Tuple, ast.List)):
        return None
    out = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return out if len(out) == len(node.elts) else None


#: ``ModelAdmin`` methods that change what its pages select.
_ADMIN_QUERY_METHODS = frozenset({"get_queryset", "get_search_results", "get_list_filter"})


#: Methods an admin's ``get_queryset`` may chain without changing what its ``WHERE`` tests.
_SAME_WHERE = frozenset(
    {"get_queryset", "annotate", "alias", "select_related", "prefetch_related", "only",
     "defer", "order_by", "distinct", "using"}
)  # fmt: skip
#: Expressions an ``annotate`` may build without a statement of their own.
_EXPRESSIONS = frozenset(
    {"F", "Count", "Sum", "Max", "Min", "Avg", "Lower", "Upper", "Coalesce", "Value", "Cast",
     "Concat", "super"}
)  # fmt: skip


#: Annotations whose SQL is a call (``COUNT(...)``), so the select list holds an expression.
_CALL_EXPRESSIONS = frozenset(
    {"Count", "Sum", "Max", "Min", "Avg", "Lower", "Upper", "Coalesce", "Cast", "Concat",
     "Subquery", "Exists", "Length", "Trunc", "TruncDate", "TruncDay", "ExtractYear"}
)  # fmt: skip


def _expressions(call: ast.Call) -> bool:
    """Whether every annotation of ``annotate(...)`` is a call Django renders as one."""
    values = [*call.args, *(k.value for k in call.keywords)]
    return (
        bool(values)
        and not any(k.arg is None for k in call.keywords)
        and all(isinstance(v, ast.Call) and _callee_name(v) in _CALL_EXPRESSIONS for v in values)
    )


def _field_column(
    model: DjangoModel,
    key: str,
    hop: Callable[[DjangoModel, str], DjangoModel | None] | None = None,
) -> tuple[str | None, bool]:
    """The column a lookup (``status``, ``project__id``, ``created__gte``, one
    relation away with *hop*: ``flip__created``) tests, and whether its SQL
    names it first (``t.col = $1``, ``IN``, ``IS NULL``); ``(None, False)``
    further through relations or for anything not read."""
    parts = key.split("__")
    lookup = "exact"
    if len(parts) > 1 and parts[-1] in _LOOKUPS:
        lookup = parts.pop()
    column, parts = _lookup_column(model, parts, hop)
    if column is None or len(parts) != 1:
        return None, False
    return column, lookup in _PLAIN_LOOKUPS


def _lookup_column(
    model: DjangoModel,
    parts: list[str],
    hop: Callable[[DjangoModel, str], DjangoModel | None] | None,
) -> tuple[str | None, list[str]]:
    """The column a lookup's field parts (its lookup taken off) name, and the
    parts it ends on (more than one: a path through relations)."""
    column = _attr_column(model, parts[0])
    if len(parts) == 2 and parts[1] in ("id", "pk") and column and column.endswith("_id"):
        return column, parts[:1]  # ``project__id``: the key column itself
    if len(parts) == 2 and hop is not None:
        other = hop(model, parts[0])
        if other is not None:
            column = other.pk if parts[1] in ("pk", other.pk) else other.attrs.get(parts[1])
            # Ceiling: a statement's filter columns carry no table, so this
            # column also agrees with a select of this model's own column of
            # that name; upgrade path: read the joined table into the shape.
            return column, parts[1:]
    return column, parts


def _lookup_columns(model: DjangoModel, key: str) -> set[str] | None:
    """The filter columns a lookup on *model* adds (``?`` too when its SQL
    tests an expression); None when it is not read."""
    column, plain = _field_column(model, key)
    if column is None:
        return None
    return {column} if plain else {column, UNREAD_FILTER}


def _attr_column(model: DjangoModel, name: str) -> str | None:
    """The column of a field named by attribute (``project``), attname
    (``project_id``) or ``pk``."""
    if name in ("pk", model.pk):
        return model.pk
    column = model.attrs.get(name)
    if column is None and name.endswith("_id"):
        key = model.attrs.get(name[:-3])
        column = key if key is not None and name[:-3] in model.keys else None
    return column


def _root(node: ast.expr) -> ast.expr:
    """The receiver a call chain starts from (``qs`` in ``qs.filter(...).order_by(...)``)."""
    while True:
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, (ast.Attribute, ast.Subscript)):
            node = node.value
        else:
            return node


def _admin_queryset_filters(model: DjangoModel, fn: ast.AST) -> set[str] | None:
    """The filter columns an admin's ``get_queryset`` or a list filter's
    ``queryset`` adds: each ``filter`` / ``exclude`` keyword on a field of the
    model (``?`` for one whose SQL tests an expression); None when its
    QuerySet (a parameter, ``super().get_queryset(...)``) goes through
    anything else, or it builds a query of its own."""
    assert isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
    params = {a.arg for a in [*fn.args.posonlyargs, *fn.args.args][1:]} - {"request", "r"}
    added: set[str] = set()
    for node in ast.walk(fn):
        found = _queryset_node_filters(model, node, params)
        if found is None:
            return None
        added |= found
    return added


def _queryset_node_filters(model: DjangoModel, node: ast.AST, params: set[str]) -> set[str] | None:
    """The filter columns one node of an admin's queryset method adds (none
    for most); None when it reads the model's manager, builds a subquery or
    calls a method on the QuerySet that may change its ``WHERE``."""
    if isinstance(node, ast.Attribute) and node.attr in {"objects", "_default_manager"}:
        return None
    if not isinstance(node, ast.Call):
        return set()
    if isinstance(node.func, ast.Name) and node.func.id in _SUBQUERY:
        return None
    if not isinstance(node.func, ast.Attribute) or not _on_queryset(node.func.value, params):
        return set()
    if node.func.attr in {"filter", "exclude"}:
        return _keyword_filters(model, node)
    return set() if node.func.attr in _SAME_WHERE else None


def _on_queryset(receiver: ast.expr, params: set[str]) -> bool:
    """A call chain on a parameter (the QuerySet handed in) or on ``super()``."""
    root = _root(receiver)
    return isinstance(root, ast.Name) and (root.id in params or root.id == "super")


def _keyword_filters(model: DjangoModel, call: ast.Call) -> set[str] | None:
    """The filter columns a ``filter``/``exclude`` call's keywords add; None
    when it has a positional ``Q`` or ``**kwargs``, or a lookup is not read."""
    if call.args or any(k.arg is None for k in call.keywords):
        return None
    out: set[str] = set()
    for kw in call.keywords:
        found = _lookup_columns(model, kw.arg or "")
        if found is None:
            return None
        out |= found
    return out


def _list_filter(
    model: DjangoModel, value: ast.expr, classes: dict[str, ast.ClassDef]
) -> set[str] | None:
    """The columns an admin's ``list_filter`` may test: each field named, and
    what each ``SimpleListFilter`` class of the module filters in its ``queryset``."""
    if not isinstance(value, (ast.Tuple, ast.List)):
        return None
    out: set[str] = set()
    for item in value.elts:
        found = _list_filter_item(model, item, classes)
        if found is None:
            return None
        out |= found
    return out


def _list_filter_item(
    model: DjangoModel, item: ast.expr, classes: dict[str, ast.ClassDef]
) -> set[str] | None:
    """The columns one ``list_filter`` entry may test: a field's lookup, or a
    ``SimpleListFilter`` class's ``queryset``; None when not read."""
    if isinstance(item, ast.Constant) and isinstance(item.value, str):
        return _lookup_columns(model, item.value)
    cls = classes.get(item.id) if isinstance(item, ast.Name) else None
    method = next(
        (f for f in cls.body if isinstance(f, ast.FunctionDef) and f.name == "queryset"), None
    ) if cls is not None else None  # fmt: skip
    return _admin_queryset_filters(model, method) if method is not None else None


def _admin_filters(
    model: DjangoModel, admin: ast.ClassDef | None, filters: dict[str, ast.ClassDef] | None = None
) -> Columns | None:
    """The filter columns an admin's change list may send for *model*: its
    ``list_filter`` and ``date_hierarchy`` fields, ``search_fields`` (a
    ``LIKE`` on an expression: unread), the primary key (actions, the change
    page). None when the admin says something this does not read."""
    optional = {model.pk}
    for stmt in admin.body if admin is not None else ():
        found = _admin_statement_filters(model, stmt, filters or {})
        if found is None:
            return None
        optional |= found
    return Columns(frozenset(), frozenset(optional), True)


def _admin_statement_filters(
    model: DjangoModel, stmt: ast.stmt, classes: dict[str, ast.ClassDef]
) -> set[str] | None:
    """The filter columns one statement of an admin class adds; None when it
    says something this does not read."""
    if (
        isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef))
        and stmt.name in _ADMIN_QUERY_METHODS
    ):
        return _admin_queryset_filters(model, stmt) if stmt.name == "get_queryset" else None
    if (
        isinstance(stmt, ast.Assign)
        and len(stmt.targets) == 1
        and isinstance(stmt.targets[0], ast.Name)
    ):
        return _admin_setting_filters(model, stmt.targets[0].id, stmt.value, classes)
    return set()


def _admin_setting_filters(
    model: DjangoModel, name: str, value: ast.expr, classes: dict[str, ast.ClassDef]
) -> set[str] | None:
    """The filter columns an admin setting (``name = value``) adds."""
    if name == "search_fields":
        return {UNREAD_FILTER}
    if name == "list_filter":
        return _list_filter(model, value, classes)
    if name == "date_hierarchy":
        column = model.attrs.get(value.value) if isinstance(value, ast.Constant) else None
        return {column} if column is not None else None
    return set()


def _custom_default(model: DjangoModel) -> bool:
    """Whether the model's default (first) manager may change its statements."""
    first = next(iter(model.managers), None)
    return bool(first and model.managers[first])


def _site(path: str, line: int, qs: _QS, kind: str, call: ast.Call | None) -> StatementSite:
    """The site one evaluation of *qs* gives (``kind``: rows, count, exists, ...)."""
    table = qs.model.table
    assert table is not None
    filters = Columns(qs.required, qs.optional, qs.closed)
    answer = _answer_clauses(kind, call)
    if answer is not None:
        return StatementSite(
            path, line, "sql", "table", table, "select", "model", filters=filters, clauses=answer,
        )  # fmt: skip
    columns = None
    if qs.columns is not None:
        columns = Columns(qs.columns, frozenset(), qs.columns_closed)
    exact = qs.computed is False and qs.columns_closed and qs.columns is not None
    # Django lists each column once: as many items as columns (never a count's one).
    return StatementSite(
        path, line, "sql", "table", table, "select", "model", columns=columns, filters=filters,
        clauses=Clauses(
            derived=False, computed=False if exact else None,
            width=len(qs.columns) if exact and qs.columns else None,
        ),
    )  # fmt: skip


def _answer_clauses(kind: str, call: ast.Call | None) -> Clauses | None:
    """The column list of a ``count``, ``exists`` or ``aggregate`` (one
    computed item, a constant, one item per aggregate); None for rows."""
    if kind in _COUNT:
        return Clauses(derived=False, computed=True, width=1)
    if kind in _EXISTS:
        return Clauses(derived=False, width=1)
    if kind not in _AGGREGATE:
        return None
    width = None
    if call is not None and not any(k.arg is None for k in call.keywords):
        width = len(call.args) + len(call.keywords)
    return Clauses(derived=False, computed=True, width=width)


def read_django_sites(repo: _Repo) -> tuple[list[StatementSite], list[str]]:
    """What the Django QuerySets of *repo*'s Python files send, and the words
    a file must hold for this read to find something in it (none: no models)."""
    from repowise.core.analysis.health.perf.orm_models import read_django_models

    models = read_django_models(repo.texts)
    if not any(m.table for m in models.models.values()):
        return [], []
    reader = _Reader(repo, models)
    return reader.read(), reader.names()


__all__ = ["read_django_sites"]
