"""SQLAlchemy queries as statement sites: what a select sends, and the function that sends it.

Read by :mod:`.statement_sites` for Python files. A query is often built in
one place and sent in another: ``select(Offer).join(...)`` in a shared helper,
``stmt.with_only_columns(...)`` in a caller, ``db.scalars(stmt)`` in a third.
This module follows a query value without running anything:

* inside a function, through names (``stmt = stmt.where(...)``), branches
  (each branch a variant of the value) and the tuples a helper returns;
* into a repo function it is passed to: the callee is read again with that
  value bound to its parameter, up to :data:`_MAX_DEPTH` calls deep;
* out of a repo function that returns one: its callers read the value.

Each send (``execute``, ``scalar``, ``scalars``, ``stream``, ``exec``, a
``Query``'s ``all`` / ``first`` / ``count`` / ..., or a loop over a
``Query``) is one site in the function holding the call, with what the
statement will say: its first ``FROM`` table, whether that is a subquery (a
derived table), and its selected column names (a model's mapped columns,
``Model.col``, ``.label()`` of a column, ``with_only_columns``,
``add_columns``, ``load_only``, a subquery's ``.c.name``, ``select(*COLUMNS)``
over a module-level tuple or list). A join starts from the table its onclause
or relationship names, never from the first column's. A send also says which
columns its ``WHERE`` tests (``.where`` / ``.filter`` / ``.filter_by``): a
condition that renders a mapped column first names it, anything else leaves
the list open, and a condition in one branch only is optional.

Precision first. Whatever the reader cannot read is unknown, never a guess:
an option that changes the columns in a way it does not model, a model with
an unread base class or mixin, inheritance, a union or CTE, a query stored on
an object or handed to code outside the repo, a helper whose callers are not
all placed, or more than :data:`_MAX_DEPTH` calls. Then the builder keeps its
open site (its table, nothing else), so the statement stays ambiguous.

SQLAlchemy also sends statements no code line shows: a relationship's own
load (lazy, ``selectin``), an expired instance's refresh after a commit, a
deferred column's load on first access. Each adds a site with no function
(``via="lazy"``): per relationship on its target, per mapped model its
columns by primary key, per deferred column that column by primary key. A
statement one of them could send is never named for a function. A
relationship's site sits where it is declared and, when its load is a plain
lazy load by one foreign key, says that load whole (the target's columns, the
key filter), so the join can name the relationship itself
(``issuer="relationship"``), with the code lines that read the attribute when
its name is that relationship's alone.

A send whose first ``FROM`` the reader cannot place keeps open sites at the
send on every table its function names; a send or ``get`` named like a
production function of the repo (a wrapper that may forward) on an object
is not read as a send. Ceilings: module-level queries keep their open site;
``db.select`` and other spellings not imported from ``sqlalchemy`` /
``sqlmodel`` are read as before (table only). Upgrade path: a type for the
session's ``select``.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from repowise.core.evidence.statement_join import (
    Clauses,
    Columns,
    SiteRelationship,
    StatementSite,
)
from repowise.core.pyparse import parse_python

if TYPE_CHECKING:
    from .statement_sites import _Calls, _Function, _Module, _Repo

#: How many repo calls deep a query value is followed (each a function read again).
_MAX_DEPTH = 6
#: Rounds of reading the files that call a helper returning a query.
_MAX_ROUNDS = 3
#: Variants of one value kept apart before its columns read as unknown.
_MAX_VARIANTS = 8
_SA_ROOTS = frozenset({"sqlalchemy", "sqlmodel"})
#: Session and connection methods that send the statement they are given.
_SEND = frozenset({"execute", "scalar", "scalars", "stream", "stream_scalars", "exec"})
#: Flask-SQLAlchemy ``db.paginate(select)`` and ``Query.paginate()``: a count, then the page.
_PAGINATE = "paginate"
#: Builder methods that change neither the first FROM nor the selected columns.
_KEEP = frozenset(
    {
        "where", "filter", "filter_by", "having", "order_by", "group_by", "limit",
        "offset", "fetch", "slice", "distinct", "execution_options", "params",
        "correlate", "correlate_except", "with_for_update", "prefix_with",
        "suffix_with", "with_hint", "with_statement_hint", "set_label_style",
        "enable_eagerloads", "populate_existing", "autoflush", "yield_per",
        "enable_assertions", "with_parent", "unique",
    }
)  # fmt: skip
_JOINS = frozenset({"join", "outerjoin"})
#: Python comparisons a column renders first (``t.col = $1``).
_COMPARE = (ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE)
#: Column operators that render the column first (``t.col IN (...)``, ``t.col IS NULL``).
_COLUMN_OPS = frozenset(
    {
        "in_", "not_in", "notin_", "is_", "is_not", "isnot", "like", "ilike", "not_like",
        "notlike", "not_ilike", "notilike", "between", "startswith", "endswith",
    }
)  # fmt: skip
#: Spellings that let a repo add a ``WHERE`` to statements no query shows
#: (global criteria, a custom ``Query`` class, a soft-delete library that
#: installs such a hook): every filter set stays open. Ceiling: a dependency
#: that installs a hook while nothing in the repo's text names it is not seen;
#: upgrade path: read the dependency manifest for known ones.
_CRITERIA_RE = re.compile(
    r"\b(?:with_loader_criteria|do_orm_execute|before_compile|query_class|query_cls"
    r"|sqlalchemy_easy_softdelete|sqlalchemy_softdelete)\b"
)
#: Builder methods that reshape a query (its columns, FROM, or into a subquery).
_SHAPING = frozenset(
    {
        "with_only_columns", "with_entities", "add_columns", "add_entity", "select_from",
        "options", "subquery", "alias", "cte", "scalar_subquery", "as_scalar", "exists", "label",
    }
)  # fmt: skip
#: A ``Query``'s methods that run it.
_QUERY_RUN = frozenset(
    {
        "all",
        "first",
        "one",
        "one_or_none",
        "scalar",
        "get",
        "first_or_404",
        "one_or_404",
        "get_or_404",
    }
)
#: Loader options that load in a statement of their own and leave the main one alone.
_SEPARATE_LOADS = frozenset(
    {
        "selectinload",
        "subqueryload",
        "lazyload",
        "noload",
        "raiseload",
        "immediateload",
        "defaultload",
    }
)
#: Loader options that add a related model's columns to the main statement.
_JOINED_LOADS = frozenset({"joinedload", "contains_eager"})
#: Relationship ``lazy=`` values that join into the parent's statement.
_JOINED_LAZY = frozenset({"joined", False})
#: Bases that bring no columns: the libraries' declarative bases and mixins.
_EMPTY_BASES = frozenset(
    {
        "DeclarativeBase", "DeclarativeBaseNoMeta", "MappedAsDataclass", "AsyncAttrs",
        "SQLModel", "object", "Generic",
    }
)  # fmt: skip
_COLUMN_CALLS = frozenset({"mapped_column", "Column"})
_RELATIONSHIP_CALLS = frozenset({"relationship", "relation"})
#: Class attributes that map no column.
_NOT_COLUMNS = frozenset(
    {
        "synonym", "hybrid_property", "association_proxy", "property", "staticmethod",
        "classmethod", "validates", "ConfigDict", "Index", "UniqueConstraint",
        "CheckConstraint", "PrimaryKeyConstraint", "ForeignKeyConstraint",
    }
)  # fmt: skip
#: Class-body names a declarative base or model sets that are not columns.
_SETTINGS = frozenset({"metadata", "type_annotation_map", "registry", "query_class"})
_COLLECTIONS = frozenset({"list", "List", "set", "Set", "Optional", "Union", "None", "Mapped"})


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Relationship:
    attr: str
    target: str | None
    lazy: object
    #: The module that names the target (its imports say which class it is).
    path: str = ""
    #: Loads one row (``Mapped[B]``, ``uselist=False``), never a collection.
    scalar: bool = False
    #: Where it is declared: the ``relationship(...)`` call, or a backref's
    #: name inside the other model's ``relationship(...)``.
    at: tuple[str, int] = ("", 0)
    #: Its join is the foreign key alone: no ``secondary=``, ``primaryjoin=``,
    #: ``foreign_keys=`` or ``remote_side=`` on either side.
    plain: bool = False


@dataclass
class _Model:
    """What a mapped class or a ``Table`` says about the statements on it."""

    name: str
    table: str
    #: attribute -> column name.
    columns: dict[str, str] = field(default_factory=dict)
    pk: set[str] = field(default_factory=set)
    #: Every column is read, so an entity select sends exactly these.
    complete: bool = True
    #: An entity select may send more (a joined relationship, a column_property).
    adds: bool = False
    #: A subclass of another mapped class: its FROM is not its own table alone.
    inherits: bool = False
    #: Declares ``__mapper_args__`` (polymorphic loading may add a ``WHERE``).
    mapper_args: bool = False
    #: Columns left out of an entity select, each loaded on access (``deferred``).
    deferred: set[str] = field(default_factory=set)
    #: A mapped class (a ``Table`` maps none: nothing loads or refreshes it on its own).
    mapped: bool = True
    #: column name -> the table its ``ForeignKey("table.col")`` references.
    fks: dict[str, str] = field(default_factory=dict)
    #: A foreign key the reader did not read (``ForeignKeyConstraint``, a
    #: ``ForeignKey`` not spelled as a ``"table.column"`` string).
    fk_unread: bool = False
    #: Every relationship and foreign key the class may declare was read: none
    #: can sit in a ``declared_attr``, a call the reader does not know, an
    #: unresolved or mapped base, ``__table__`` or ``__mapper_args__``. A
    #: library's base (outside the repo) may add columns, never a relationship
    #: onto the repo's own tables.
    whole: bool = True
    relationships: dict[str, _Relationship] = field(default_factory=dict)
    path: str = ""
    line: int = 0

    @property
    def key(self) -> str:
        return f"{self.path}::{self.name}"

    def entity(self) -> list[_Item]:
        """The columns ``select(Model)`` sends; one unknown item when unread."""
        if self.inherits:
            return [_Item(self.key, None, None, None, single=False)]
        source = (self.table, False)
        known = [_Item(self.key, c, c, source) for c in self.loaded()]
        if not self.complete:
            # Its own columns at least; a base or member the reader cannot read may add more.
            return [*known, _Item(self.key, None, None, source, single=False, more=True)]
        return known

    def loaded(self) -> list[str]:
        """The column names an entity select sends that the reader read (not the deferred ones)."""
        return sorted(set(self.columns.values()) - self.deferred)


class _Models:
    """Every mapped class and ``Table`` of the parsed modules, found the way
    Python finds a name: defined in the module, imported, or the one of its name."""

    def __init__(self, repo: _Repo) -> None:
        self.repo = repo
        self.by_key: dict[str, _Model] = {}
        self.by_name: dict[str, _Model | None] = {}
        self.classes: dict[str, list[tuple[_Module, ast.ClassDef]]] = {}
        for mod in list(repo.modules.values()):
            for cls in mod.classes:
                self.classes.setdefault(cls.name, []).append((mod, cls))
        backrefs: list[tuple[str | None, _Relationship]] = []
        for mod in list(repo.modules.values()):
            self._read_module(mod, backrefs)
        for owner, rel in backrefs:
            for model in self.targets(rel.path, owner):
                model.relationships.setdefault(rel.attr, replace(rel, path=model.path))
                if rel.lazy in _JOINED_LAZY or rel.lazy == "?":
                    model.adds = True  # the backref joins into the target's own select

    def _read_module(self, mod: _Module, backrefs: list[tuple[str | None, _Relationship]]) -> None:
        """The mapped classes of *mod*, then the ``Table`` objects it assigns to a name."""
        for cls in mod.classes:
            table = _tablename(cls)
            if table is not None:
                self._add(self._read_class(mod, cls, table, backrefs))
        for node in mod.nodes:
            model = _table_assign(mod, node)
            if model is not None:
                self._add(model)

    def _add(self, model: _Model) -> None:
        self.by_key[model.key] = model
        known = self.by_name.get(model.name, model)
        # Two models of one name: only an import says which.
        self.by_name[model.name] = model if known is model else None

    def get(self, key: str | None) -> _Model | None:
        return self.by_key.get(key) if key else None

    def named(
        self, mod: _Module, name: str, depth: int = 0, at: ast.AST | None = None
    ) -> _Model | None:
        """The model *name* is in *mod* (at node *at*): its own, imported (at the
        top, in the function, through re-exports), or the one model of that name."""
        from .statement_sites import _import_of

        own = self.by_key.get(f"{mod.path}::{name}")
        if own is not None:
            return own
        source = _import_of(mod, at, name) if at is not None else mod.imports.get(name)
        if source is not None:
            other = self.repo.module_named(source[0])
            if other is None or other is mod or depth > 3:
                return None
            return self.named(other, source[1], depth + 1)
        if any(c.name == name for c in mod.classes):
            return None  # a class of its own that maps no table
        return self.by_name.get(name)

    def targets(self, path: str, name: str | None) -> list[_Model]:
        """The models a relationship's target names, read from the module at *path*."""
        if not name:
            return []
        mod = self.repo.modules.get(path)
        found = self.named(mod, name) if mod is not None else None
        if found is not None:
            return [found]
        return [m for m in self.by_key.values() if m.name == name]

    def of(self, expr: ast.expr, fn: _Function | None = None) -> _Model | None:
        """The model *expr* spells: ``Offer``, ``models.Offer``, or ``cls`` in a model's method."""
        mod = fn.module if fn is not None else None
        if isinstance(expr, ast.Name):
            return self._of_name(expr, fn)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and mod is not None:
            return self._of_module(mod, expr, expr.value.id)
        return None

    def _of_name(self, expr: ast.Name, fn: _Function | None) -> _Model | None:
        """The model a bare name spells: ``cls`` in a model's method, else the name's model."""
        if expr.id == "cls" and fn is not None and fn.in_class:
            return self.get(f"{fn.module.path}::{fn.qualname.rsplit('.', 1)[0].rsplit('.', 1)[-1]}")
        if fn is None:
            return self.by_name.get(expr.id)
        return self.named(fn.module, expr.id, at=expr)

    def _of_module(self, mod: _Module, expr: ast.Attribute, alias_name: str) -> _Model | None:
        """``models.Offer``: the model of that name in the repo module the alias stands for."""
        alias = _module_of(mod, expr, alias_name)
        other = self.repo.module_named(alias) if alias else None
        if other is not None:
            return self.named(other, expr.attr)
        return None

    def relationships(self) -> Iterator[tuple[_Model, _Relationship]]:
        for model in self.by_key.values():
            for rel in model.relationships.values():
                yield model, rel

    # --- reading a class ---------------------------------------------------

    def _read_class(
        self,
        mod: _Module,
        cls: ast.ClassDef,
        table: str,
        backrefs: list[tuple[str | None, _Relationship]],
    ) -> _Model:
        model = _Model(cls.name, table.lower(), path=mod.path, line=cls.lineno)
        self._read_body(cls, model, backrefs)
        for base in cls.bases:
            self._read_base(mod, base, model, backrefs, depth=0)
        return model

    def _read_base(
        self,
        mod: _Module,
        base: ast.expr,
        model: _Model,
        backrefs: list[tuple[str | None, _Relationship]],
        depth: int,
    ) -> None:
        name = _last(base)
        if name is None or depth > 4:
            model.complete = model.whole = False
            return
        if isinstance(base, ast.Attribute) and name == "Model":
            return  # Flask-SQLAlchemy's ``db.Model``
        found = self._resolve_class(mod, base, name)
        if found is None:
            # Two classes of that name, and no import says which.
            model.complete = model.whole = False
            return
        if not found:
            if _outside_base(mod, name):
                model.complete = False  # a base outside the repo may carry columns
            return
        self._read_repo_base(found[0], model, backrefs, depth)

    def _read_repo_base(
        self,
        found: tuple[_Module, ast.ClassDef],
        model: _Model,
        backrefs: list[tuple[str | None, _Relationship]],
        depth: int,
    ) -> None:
        """A base class of the repo: a mapped one is inheritance, a mixin adds its members."""
        base_mod, base_cls = found
        if _tablename(base_cls) is not None:
            model.inherits = True
            model.complete = model.whole = False
            return
        self._read_body(base_cls, model, backrefs)
        for inner in base_cls.bases:
            self._read_base(base_mod, inner, model, backrefs, depth + 1)

    def _resolve_class(
        self, mod: _Module, base: ast.expr, name: str
    ) -> list[tuple[_Module, ast.ClassDef]] | None:
        """The repo class a base expression names: defined in *mod*, imported
        from a repo module, or the one class of that name; [] when none, None
        when the name is ambiguous."""
        own = [(mod, c) for c in mod.classes if c.name == name]
        if isinstance(base, ast.Name) and own:
            return own[:1]
        source = mod.imports.get(name) if isinstance(base, ast.Name) else None
        if source is not None:
            return self._imported_class(source)
        found = self.classes.get(name, [])
        return found if len(found) <= 1 else None

    def _imported_class(self, source: tuple[str, str]) -> list[tuple[_Module, ast.ClassDef]]:
        """The class an import names, when its module is in the repo."""
        other = self.repo.module_named(source[0])
        if other is not None:
            return [(other, c) for c in other.classes if c.name == source[1]][:1]
        return []

    def _read_body(
        self, cls: ast.ClassDef, model: _Model, backrefs: list[tuple[str | None, _Relationship]]
    ) -> None:
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_last(d) == "declared_attr" for d in stmt.decorator_list):
                    # A column or relationship built per class.
                    model.complete = model.whole = False
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                self._read_member(model, stmt.target.id, stmt.value, stmt.annotation, backrefs)
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        self._read_member(model, target.id, stmt.value, None, backrefs)

    def _read_member(
        self,
        model: _Model,
        attr: str,
        value: ast.expr | None,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, _Relationship]],
    ) -> None:
        if attr.startswith("__") or attr in _SETTINGS:
            if attr in ("__table__", "__mapper_args__"):
                model.complete = model.whole = False
                model.mapper_args = model.mapper_args or attr == "__mapper_args__"
            if attr == "__table_args__" and value is not None:
                model.fk_unread |= any(
                    _callee(n) == "ForeignKeyConstraint" for n in ast.walk(value)
                )
            return
        if isinstance(value, ast.Call):
            self._read_called(model, attr, value, annotation, backrefs)
        elif value is None and annotation is not None:
            self._read_annotated(model, attr, annotation)

    def _read_annotated(self, model: _Model, attr: str, annotation: ast.expr) -> None:
        """``x: Mapped[int]``: a column named by the attribute (2.0 declarative)."""
        if not _mapped(annotation):
            return
        if self._names_model(annotation):
            model.complete = model.whole = False
        else:
            model.columns[attr] = attr.lower()

    def _read_called(
        self,
        model: _Model,
        attr: str,
        value: ast.Call,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, _Relationship]],
    ) -> None:
        """A class attribute set by a call: a column, a relationship, or one that may add columns."""
        called = _callee(value)
        if called in _COLUMN_CALLS:
            _read_column(model, attr, value)
        elif (
            called == "deferred" and _callee(value.args[0] if value.args else None) in _COLUMN_CALLS
        ):
            _read_column(model, attr, value.args[0])  # ``deferred(Column(...))``
            model.deferred.add(model.columns[attr])
            model.complete = False
        elif called in _RELATIONSHIP_CALLS:
            self._read_relationship(model, attr, value, annotation, backrefs)
        elif called in ("column_property", "query_expression"):
            model.adds = True
        elif called not in _NOT_COLUMNS:
            # deferred(), composite(), or a call that may make a column (or a relationship).
            model.complete = model.whole = False

    def _names_model(self, annotation: ast.expr) -> bool:
        for node in ast.walk(annotation):
            name = node.id if isinstance(node, ast.Name) else None
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                name = node.value
            if name and self.classes.get(name.split(".")[-1].strip()):
                return True
        return False

    def _read_relationship(
        self,
        model: _Model,
        attr: str,
        call: ast.Call,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, _Relationship]],
    ) -> None:
        lazy = _lazy(_keyword(call, "lazy"))
        if lazy in _JOINED_LAZY or lazy == "?":
            model.adds = True
        target = _relationship_target(call, annotation)
        backref = _keyword(call, "backref")
        plain = _plain_join(call) and (not isinstance(backref, ast.Call) or _plain_join(backref))
        model.relationships[attr] = _Relationship(
            attr, target, lazy, model.path, _scalar(call, annotation),
            at=(model.path, call.lineno), plain=plain,
        )  # fmt: skip
        if backref is None:
            return
        name, back_lazy = _backref(backref)
        # The reverse side is an attribute of the target that loads this model.
        back = _Relationship(
            name or "?", model.name, back_lazy, model.path,
            at=(model.path, backref.lineno), plain=plain,
        )  # fmt: skip
        backrefs.append((target, back))


#: Keywords that make a relationship's join something other than its one foreign key.
_JOIN_KEYWORDS = ("secondary", "primaryjoin", "secondaryjoin", "foreign_keys", "remote_side")


def _plain_join(call: ast.Call) -> bool:
    """Whether a ``relationship(...)`` or ``backref(...)`` joins by its foreign key alone."""
    return all(_keyword(call, k) is None for k in _JOIN_KEYWORDS) and not any(
        kw.arg is None for kw in call.keywords
    )


def _scalar(call: ast.Call, annotation: ast.expr | None) -> bool:
    """Whether a relationship loads one row: ``uselist=False``, or annotated
    ``Mapped[B]`` / ``Mapped[B | None]`` / ``Mapped[Optional[B]]`` (no collection)."""
    uselist = _keyword(call, "uselist")
    if uselist is not None:
        return isinstance(uselist, ast.Constant) and uselist.value is False
    if not isinstance(annotation, ast.Subscript) or not _mapped(annotation):
        return False
    names = {n.id for n in ast.walk(annotation.slice) if isinstance(n, ast.Name)}
    texts = [n.value for n in ast.walk(annotation.slice) if isinstance(n, ast.Constant)]
    collection = {"list", "List", "set", "Set", "dict", "Dict", "Sequence", "tuple", "Tuple"}
    return not names & collection and not any(
        isinstance(t, str) and t.split("[")[0].strip() in collection for t in texts
    )


def _lazy(node: ast.expr | None) -> object:
    if node is None:
        return "select"
    return node.value if isinstance(node, ast.Constant) else "?"


def _backref(backref: ast.expr) -> tuple[str | None, object]:
    """The name and ``lazy=`` of the reverse side ``backref=`` declares."""
    if isinstance(backref, ast.Constant) and isinstance(backref.value, str):
        return backref.value, "select"
    if isinstance(backref, ast.Call) and backref.args:
        return _string(backref.args[0]), _lazy(_keyword(backref, "lazy"))
    return None, "select"


def _string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_true(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _outside_base(mod: _Module, name: str) -> bool:
    """Whether a base no repo class defines may carry columns (not a library's empty base)."""
    return name not in _EMPTY_BASES and not _declarative_assign(mod, name)


def _table_assign(mod: _Module, node: ast.AST) -> _Model | None:
    """``users = Table(...)`` at module level: the table, named by the name it is assigned to."""
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
        return None
    target = node.targets[0]
    if not isinstance(target, ast.Name):
        return None
    model = _read_table(mod, node.value)
    if model is not None:
        model.name = target.id
    return model


def _tablename(cls: ast.ClassDef) -> str | None:
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__tablename__" for t in stmt.targets
        ):
            value = stmt.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            return None
    return None


def _last(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _callee(node: ast.expr | None) -> str | None:
    return _last(node.func) if isinstance(node, ast.Call) else None


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _declarative_assign(mod: _Module, name: str) -> bool:
    """``Base = declarative_base()``: a base with no columns of its own."""
    return any(
        isinstance(stmt, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)
        and _callee(stmt.value) == "declarative_base"
        for stmt in mod.tree.body
    )


def _mapped(annotation: ast.expr) -> bool:
    head = annotation.value if isinstance(annotation, ast.Subscript) else annotation
    return _last(head) == "Mapped"


def _read_column(model: _Model, attr: str, call: ast.Call) -> None:
    named = _string(call.args[0] if call.args else _keyword(call, "name"))
    column = (named if named is not None else attr).lower()
    if any(kw.arg is None for kw in call.keywords):
        model.complete = False  # keywords not read
    if _defers(call):
        model.deferred.add(column)  # left out of an entity select, loaded on access
        model.complete = False
    model.columns[attr] = column
    if _is_true(_keyword(call, "primary_key")):
        model.pk.add(column)
    for arg in [*call.args, *(kw.value for kw in call.keywords)]:
        if _callee(arg) == "ForeignKey":
            _read_foreign_key(model, column, arg)


def _read_foreign_key(model: _Model, column: str, call: ast.Call) -> None:
    """``ForeignKey("table.col")`` (or ``"schema.table.col"``) on *column*."""
    spelled = _string(call.args[0] if call.args else _keyword(call, "column"))
    parts = spelled.split(".") if spelled else []
    if len(parts) < 2 or column in model.fks:
        model.fk_unread = True
        return
    model.fks[column] = parts[-2].lower()


def _defers(call: ast.Call) -> bool:
    """Whether a column says ``deferred=``, ``deferred_raiseload=`` (anything but
    ``False``) or ``deferred_group=``: deferred either way."""
    found = [_keyword(call, k) for k in ("deferred", "deferred_raiseload", "deferred_group")]
    return any(
        node is not None and not (isinstance(node, ast.Constant) and node.value in (False, None))
        for node in found
    )


def _relationship_target(call: ast.Call, annotation: ast.expr | None) -> str | None:
    first = call.args[0] if call.args else _keyword(call, "argument")
    named = _string(first)
    if named is not None:
        return named.split(".")[-1].strip()
    if isinstance(first, ast.Name):
        return first.id
    if first is not None or not isinstance(annotation, ast.Subscript):
        return None
    return _annotation_target(annotation)


def _annotation_target(annotation: ast.Subscript) -> str | None:
    """``Mapped[list["B"]]``, ``Mapped[B | None]``, ``Mapped[Optional[B]]``: the one class named."""
    names = set()
    for node in ast.walk(annotation.slice):
        if isinstance(node, ast.Name) and node.id not in _COLLECTIONS:
            names.add(node.id)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value.split(".")[-1].strip())
    return names.pop() if len(names) == 1 else None


def _read_table(mod: _Module, value: ast.expr) -> _Model | None:
    """``users = Table("users", metadata, Column("id", ...), ...)``."""
    if not (isinstance(value, ast.Call) and _last(value.func) == "Table" and value.args):
        return None
    name = _string(value.args[0])
    if name is None:
        return None
    model = _Model("", name.lower(), path=mod.path, line=value.lineno, mapped=False)
    for arg in value.args[1:]:
        _read_table_arg(model, arg)
    if any(kw.arg is None for kw in value.keywords):
        model.complete = False
    return model


def _read_table_arg(model: _Model, arg: ast.expr) -> None:
    """One argument of ``Table(...)`` after its name: a column, a constraint or
    index, the metadata, or anything else (then the columns are not all read)."""
    if isinstance(arg, ast.Call) and _read_table_column(model, arg):
        return
    called = _callee(arg)
    if called is not None and (called.endswith("Constraint") or called == "Index"):
        return
    if not _metadata(arg):
        model.complete = False


def _read_table_column(model: _Model, arg: ast.Call) -> bool:
    """``Column("id", ...)``: its column (and key) on *model*, False when *arg* is not one."""
    column = _string(arg.args[0] if arg.args else _keyword(arg, "name"))
    if _callee(arg) != "Column" or column is None:
        return False
    model.columns[column] = column.lower()
    if _is_true(_keyword(arg, "primary_key")):
        model.pk.add(column.lower())
    return True


def _metadata(arg: ast.expr) -> bool:
    return _last(arg) == "metadata" or (
        isinstance(arg, ast.Name) and arg.id.lower().endswith("metadata")
    )


# ---------------------------------------------------------------------------
# Query values
# ---------------------------------------------------------------------------

#: A FROM source: (table, through a subquery).
#: (table, through a subquery[, the subquery's column names when through one]).
_Source = tuple[Any, ...]


@dataclass(frozen=True)
class _Item:
    """One selected column: its model (for ``load_only``), the column name the
    statement shows, the name a subquery exposes it as, and the FROM it reads."""

    model: str | None
    column: str | None
    out: str | None
    source: _Source | None
    #: An expression's tables (``func.count(Offer.id)``), when its source is not one; None: unread.
    tables: frozenset[str] | None = None
    #: Rendered as a call (``count(...)``, ``CASE WHEN (...)``), never a plain column name.
    computed: bool = False
    #: Exactly one item of the statement's column list (an entity's placeholder is not).
    single: bool = True
    #: Stands for columns the reader cannot name (a model's unread base): more may follow.
    more: bool = False


#: A select with no ``WHERE`` yet: it tests no column, and nothing else.
_NO_WHERE = Columns()


@dataclass(frozen=True)
class _Variant:
    """One way a select may look when sent (branches give several)."""

    #: None: the columns are not read.
    items: tuple[_Item, ...] | None
    chain_left: _Source | None = None
    #: Tables of an explicit join chain; ``"?"`` in it: a join the reader cannot place.
    chain: frozenset[str] = frozenset()
    explicit: _Source | None = None
    #: An entity's joined load may add columns (and wrap a limited query in a subquery).
    adds: bool = False
    #: Sent as ``SELECT count(*) FROM (...)`` (``Query.count``, a paginate's count).
    counted: bool = False
    #: The columns its ``WHERE`` tests (``required`` in every branch, ``optional``
    #: in some; not ``closed`` when a condition is unread); None: no claim at all
    #: (SQLAlchemy adds a condition of its own, ``session.get``, ``with_parent``).
    filters: Columns | None = _NO_WHERE


@dataclass(frozen=True)
class _Value:
    """What an expression holds for the reader: a ``select``, a ``Query``, a
    subquery (``sub``), an expression embedding one (``embedded``), a tuple a
    helper returns, a parameter not known yet (``hole``), or one it cannot read
    (``opaque``); with the builder calls it holds (``origins``) and the
    parameters it depends on (``holes``, as (function node id, name))."""

    kind: str
    variants: frozenset[_Variant] = frozenset()
    origins: frozenset[ast.AST] = frozenset()
    holes: frozenset[tuple[int, str]] = frozenset()
    elements: tuple[_Value | None, ...] = ()
    #: ``kind == "model"``: the key of the model a caller passed (``run(db, Offer)``).
    model: str | None = None

    def absorb(self, acc: _Acc) -> _Value:
        if not acc.origins and not acc.holes:
            return self
        return replace(self, origins=self.origins | acc.origins, holes=self.holes | acc.holes)

    def every_origin(self) -> frozenset[ast.AST]:
        out = set(self.origins)
        for element in self.elements:
            if element is not None:
                out |= element.every_origin()
        return frozenset(out)

    def every_hole(self) -> frozenset[tuple[int, str]]:
        out = set(self.holes)
        for element in self.elements:
            if element is not None:
                out |= element.every_hole()
        return frozenset(out)


@dataclass
class _Acc:
    """Builders and parameters an argument embeds (a subquery in a filter)."""

    origins: set[ast.AST] = field(default_factory=set)
    holes: set[tuple[int, str]] = field(default_factory=set)

    def add(self, value: _Value, structural: bool = False) -> None:
        """*value*'s builders; its parameters only when it shapes the statement
        (a FROM, a column), never as a value in a filter."""
        self.origins |= value.every_origin()
        if structural:
            self.holes |= value.every_hole()


def _merge(a: _Value | None, b: _Value | None) -> _Value | None:
    if a is None or b is None:
        return a or b
    if a == b:
        return a
    return _merge_values(a, b)


def _merge_values(a: _Value, b: _Value) -> _Value:
    """Two different values: tuples of one length element by element, values of
    two kinds (or two opaque ones) opaque, else every variant of both."""
    if a.kind == b.kind == "tuple" and len(a.elements) == len(b.elements):
        return _Value("tuple", elements=tuple(map(_merge, a.elements, b.elements)))
    if a.kind != b.kind or a.kind in ("tuple", "opaque"):
        return _Value(
            "opaque",
            origins=a.every_origin() | b.every_origin(),
            holes=a.every_hole() | b.every_hole(),
        )
    variants = _collapse(a.variants | b.variants)
    if len(variants) > _MAX_VARIANTS:
        variants = frozenset(replace(v, items=None) for v in variants)
    return _Value(a.kind, variants, a.origins | b.origins, a.holes | b.holes)


def _collapse(variants: frozenset[_Variant]) -> frozenset[_Variant]:
    """Variants that differ only in what their ``WHERE`` tests, as one: the
    columns every one tests are required, the ones some test optional."""
    groups: dict[_Variant, list[Columns | None]] = {}
    for v in variants:
        groups.setdefault(replace(v, filters=None), []).append(v.filters)
    return frozenset(replace(v, filters=_either(found)) for v, found in groups.items())


def _either(found: list[Columns | None]) -> Columns | None:
    known = [f for f in found if f is not None]
    if len(known) != len(found):
        return None
    required = frozenset.intersection(*(f.required for f in known))
    every = frozenset().union(*(f.required | f.optional for f in known))
    return Columns(required, every - required, all(f.closed for f in known))


#: The columns a ``WHERE`` condition tests, and whether it tests nothing else.
_Tested = tuple[frozenset[str], bool]
_UNREAD: _Tested = (frozenset(), False)


def _whole(tested: _Tested) -> _Tested:
    """*tested* when every part of it was read, else nothing: a part left unread
    may be a constant SQLAlchemy folds the rest into."""
    return tested if tested[1] else _UNREAD


def _filtered(v: _Variant, tested: _Tested) -> _Variant:
    """*v* with one more ``WHERE`` condition: its columns are tested, and one
    it does not read whole leaves room for more."""
    f = v.filters
    if f is None:
        return v
    columns, whole = tested
    return replace(
        v, filters=Columns(f.required | columns, f.optional - columns, f.closed and whole)
    )


def _expression(values: Iterable[_Value | None]) -> _Value | None:
    """An expression built over query values: it carries their builders."""
    acc = _Acc()
    for value in values:
        if value is not None:
            acc.add(value)
    if not acc.origins and not acc.holes:
        return None
    return _Value("embedded", origins=frozenset(acc.origins), holes=frozenset(acc.holes))


def _map(value: _Value, kind: str, fn: Any) -> _Value:
    return replace(value, kind=kind, variants=frozenset(fn(v) for v in value.variants))


def _first(v: _Variant) -> _Source | None:
    """The statement's first FROM, as far as the variant says."""
    if v.explicit is not None:
        return v.explicit
    item = v.items[0] if v.items else None
    if item is None:
        return None
    if item.source is None:
        return _expression_first(v, item.tables)
    if v.chain:
        return _chain_first(v, item.source)
    return item.source


def _expression_first(v: _Variant, tables: frozenset[str] | None) -> _Source | None:
    """An expression over joined tables reads from the join; over one table, from it."""
    if tables is None:
        return None
    if v.chain:
        return v.chain_left if tables <= v.chain else None
    return (next(iter(tables)), False) if len(tables) == 1 else None


def _chain_first(v: _Variant, lead: _Source) -> _Source | None:
    """A column's FROM under a join chain: the chain's left table when the column joins it."""
    joined = lead == v.chain_left or (not lead[1] and lead[0] in v.chain)
    return v.chain_left if joined else None


def _width(v: _Variant) -> int | None:
    if v.counted:
        return 1
    if v.items is None or v.adds or not all(i.single for i in v.items):
        return None
    return len(v.items)


def _common_form(value: _Value) -> Clauses | None:
    """The column-list form every variant of an unplaced send shares (its FROM unread)."""
    forms = {(_computed(v), _width(v)) if not v.adds else (None, None) for v in value.variants}
    computed, width = forms.pop() if len(forms) == 1 else (None, None)
    if computed is None and width is None:
        return None
    return Clauses(computed=computed, width=width)


def _computed(v: _Variant) -> bool | None:
    """Whether the select list holds a call (True), only columns (False), or the reader cannot say."""
    if v.counted or (v.items is not None and any(i.computed for i in v.items)):
        return True
    if v.items is not None and all(i.column is not None for i in v.items):
        return False
    return None  # an entity's unread members may be a ``column_property`` (a call)


def _unread_model(v: _Variant) -> bool:
    """Whether a model in the select list is not read completely (its FROM may be a select too)."""
    return v.items is not None and any(i.more for i in v.items)


def _columns(v: _Variant) -> Columns | None:
    if v.items is None or any(i.column is None and not i.more for i in v.items):
        return None
    named = frozenset(i.column for i in v.items if i.column)
    return Columns(named, frozenset(), not any(i.more for i in v.items))


def _join(v: _Variant, target: _Source | None, named: frozenset[str] | None) -> _Variant:
    """*v* joined to *target*. *named*: the tables besides the target the join
    says it starts from (the onclause's, a relationship's owner), None when it
    says none (SQLAlchemy then infers the left side from foreign keys)."""
    left, explicit = _join_left(v, target, named)
    chain = set(v.chain) | {left[0] if left else "?", target[0] if target else "?"}
    return replace(v, chain_left=left, chain=frozenset(chain), explicit=explicit)


def _join_left(
    v: _Variant, target: _Source | None, named: frozenset[str] | None
) -> tuple[_Source | None, _Source | None]:
    """The join's left side (None: unread) and the ``select_from`` left standing."""
    if v.chain:
        # A join onto the chain, unless it names a table the chain does not hold.
        known = v.chain | {target[0] if target else "?"}
        return (v.chain_left if named is None or named <= known else None), v.explicit
    if v.explicit is not None:
        kept = not named or v.explicit[0] in named
        return (v.explicit, v.explicit) if kept else (None, None)
    # Never the first column's table: the join's left is what it names.
    return ((next(iter(named)), False) if named and len(named) == 1 else None), None


def _replace_columns(v: _Variant, items: tuple[_Item, ...] | None, maintain: bool) -> _Variant:
    if maintain and not v.chain and v.explicit is None:
        # The old columns' FROM stays first (``maintain_column_froms=True``).
        old = _first(v)
        return replace(v, items=items if old else None, explicit=old, adds=False)
    return replace(v, items=items, adds=False)


def _add_columns(v: _Variant, items: tuple[_Item, ...] | None, adds: bool) -> _Variant:
    if v.items is None or items is None:
        return replace(v, items=None)
    return replace(v, items=v.items + items, adds=v.adds or adds)


def _load_only(v: _Variant, model: _Model | None, columns: list[str] | None) -> _Variant:
    """``load_only(M.a, M.b)``: the entity ``M`` sends those and its primary key."""
    if v.items is None or model is None or columns is None or not model.pk:
        return replace(v, items=None)
    if not any(i.model == model.key for i in v.items):
        return replace(v, items=None)
    return replace(v, items=_kept(v.items, model.key, set(columns) | model.pk))


def _kept(items: tuple[_Item, ...], key: str, keep: set[str]) -> tuple[_Item, ...] | None:
    """The items left when the entity *key* sends only the *keep* columns, None when one is unread."""
    kept: list[_Item] = []
    for item in items:
        if item.model != key:
            kept.append(item)
        elif item.column is None:
            return None
        elif item.column in keep:
            kept.append(item)
    return tuple(kept)


def _sub_source(value: _Value) -> _Source | None:
    """The FROM a subquery gives a select over it: its table, through it, with its columns."""
    firsts = {_first(v) for v in value.variants}
    first = firsts.pop() if len(firsts) == 1 else None
    if first is None:
        return None
    columns = {_columns(v) for v in value.variants}
    known = columns.pop() if len(columns) == 1 else None
    exact = known is not None and known.closed
    return (first[0], True, tuple(sorted(known.required)) if exact else None)


def _option_names(opt: ast.Call) -> list[str] | None:
    """The loader names of an option chain, outermost last (``selectinload(A.b).joinedload(B.c)``)."""
    names: list[str] = []
    node: ast.expr = opt
    while isinstance(node, ast.Call):
        name = _last(node.func)
        if name is None:
            return None
        names.append(name)
        node = node.func.value if isinstance(node.func, ast.Attribute) else ast.Constant(None)
    return names


def _module_of(mod: _Module, at: ast.AST, name: str) -> str | None:
    """The dotted name *name* stands for where *at* reads it: ``from x import name``
    (at the top or in the function) gives ``x.name``; ``import x as name`` gives ``x``."""
    from .statement_sites import _import_of

    source = _import_of(mod, at, name)
    if source is not None:
        return ".".join(p for p in source if p)
    return mod.module_aliases.get(name)


def _root(node: ast.expr) -> ast.Name | None:
    """The name an attribute chain starts from (``sub`` of ``sub.c.id``)."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return node if isinstance(node, ast.Name) else None


def _listed(repo: _Repo, mod: _Module, name: ast.Name) -> tuple[_Module, list[ast.expr]] | None:
    """The elements of the module-level tuple or list *name* reads (defined in
    *mod* or imported from a repo module), with the module that holds them.
    None when it is bound more than once, grown (``+=``, ``.append``), or not a literal.
    Ceiling: a list grown from another module is not seen; upgrade path: a
    repo-wide scan of the name's attribute calls."""
    from .statement_sites import _import_of

    holder, wanted = mod, name.id
    source = _import_of(mod, name, name.id)
    if source is not None:
        other = repo.module_named(source[0])
        if other is None:
            return None
        holder, wanted = other, source[1]
    assigned = [
        stmt.value
        for stmt in holder.tree.body
        if isinstance(stmt, ast.Assign | ast.AnnAssign) and _assigns(stmt, wanted)
    ]
    if len(assigned) != 1 or not isinstance(assigned[0], ast.Tuple | ast.List):
        return None
    if wanted in holder.rebound or _grown(holder, wanted) or _grown(mod, name.id):
        return None
    return holder, list(assigned[0].elts)


def _grown(mod: _Module, name: str) -> bool:
    """Whether *mod* reads an attribute of *name* (``COLUMNS.append``) or stores into it."""
    return any(
        (isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == name)
        or (isinstance(n, ast.Subscript) and isinstance(n.value, ast.Name) and n.value.id == name)
        for n in ast.walk(mod.tree)
    )


def _constant_item(
    models: _Models, mod: _Module, expr: ast.expr, label: str | None
) -> list[_Item] | None:
    """A model (``Offer``) or a model's column (``Offer.id``) a module-level list holds."""
    if isinstance(expr, ast.Name) and label is None:
        model = models.named(mod, expr.id)
        return model.entity() if model is not None else None
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        owner = models.named(mod, expr.value.id)
        if owner is None or owner.inherits or expr.attr not in owner.columns:
            return None
        column = owner.columns[expr.attr]
        return [_Item(owner.key, column, label or column, (owner.table, False))]
    return None


def _plain_target(stmt: ast.Assign | ast.AnnAssign, node: ast.Name) -> bool:
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return any(t is node for t in targets)


def _label(expr: ast.expr) -> str | None:
    """The name ``.label("x")`` gives an expression (what a subquery exposes it as)."""
    return _unlabelled(expr)[0]


def _unlabelled(expr: ast.expr) -> tuple[str | None, ast.expr]:
    """``x.label("name")`` as ("name", x), any other expression as (None, itself)."""
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "label"
        and len(expr.args) == 1
    ):
        label = _string(expr.args[0])
        if label is not None:
            return label, expr.func.value
    return None, expr


def _unwrapped(expr: ast.expr) -> ast.expr:
    """*expr* under any ``.label()`` or window ``.over()``."""
    while (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr in ("label", "over")
    ):
        expr = expr.func.value
    return expr


def _assigns(stmt: ast.Assign | ast.AnnAssign, name: str) -> bool:
    """Whether *stmt* assigns *name* as one of its plain targets."""
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
    return any(isinstance(t, ast.Name) and t.id == name for t in targets)


def _sent_by(node: ast.Call, name: str) -> bool | None:
    """How a session method sends its first argument: counted then plain
    (``paginate``, True), plain (``execute`` and the like, False), or not at all (None)."""
    if not node.args:
        return None
    if name in _SEND:
        return False
    if name == _PAGINATE:
        return True
    return None


def _implicit_where(model: _Model) -> bool:
    """Whether SQLAlchemy may add a condition to *model*'s selects (polymorphic loading)."""
    return model.inherits or model.mapper_args


def _lazy_site(
    model: _Model,
    rel: _Relationship,
    target: _Model,
    reads: tuple[tuple[str, int], ...] | None = None,
    *,
    keyed: bool = True,
) -> StatementSite:
    """The site with no function a relationship's own load gives on its target,
    where the relationship is declared. Its relationship carries the key
    filter of a plain lazy load by one foreign key (:func:`_key_filter`), so
    the join can name the relationship; the site itself says no more than
    before (a candidate for the same statements)."""
    columns = None
    if target.complete and not target.adds and rel.lazy not in ("dynamic", "write_only"):
        # At least the target's columns; a selectin load adds the key it groups by.
        columns = Columns(frozenset(target.columns.values()), frozenset(), False)
    # A lazy, selectin or immediate load selects from the target itself.
    plain = rel.lazy in ("select", True, "selectin", "immediate") and target.complete
    path, line = rel.at if rel.at[0] else (model.path, model.line)
    relationship = None
    if rel.attr != "?" and model.name:
        relationship = SiteRelationship(
            f"{model.path}::{model.name}::{rel.attr}",
            reads,
            key_filter=_key_filter(model, rel, target) if keyed else None,
            loads=frozenset(target.loaded()),
        )
    return StatementSite(
        path, line, "sql", "table", target.table, "select", "lazy",
        columns=columns, clauses=Clauses(derived=False) if plain else None,
        relationship=relationship,
    )  # fmt: skip


def _read_whole(owner: _Model, rel: _Relationship, target: _Model) -> bool:
    """Whether *rel*'s join is a plain lazy load between two models the reader
    read whole (see :func:`_key_filter`)."""
    plain = rel.plain and rel.lazy in ("select", True) and owner is not target
    read = owner.whole and target.whole and not (owner.fk_unread or target.fk_unread)
    return plain and read and not target.adds and owner.table != target.table


def _key_filter(owner: _Model, rel: _Relationship, target: _Model) -> Columns | None:
    """The filter column of a plain lazy load of *rel* (owner -> target):
    ``WHERE $1 = target.fk`` when exactly one target column references the
    owner's table and none of the owner's the target's (one-to-many). None whenever the
    join is anything else or the reader did not read it whole: another
    ``lazy=``, a ``secondary`` / ``primaryjoin`` / ``foreign_keys`` /
    ``remote_side``, a self-reference, keys both ways or several, an unread
    foreign key, a ``declared_attr``, a repo base or mixin the reader could
    not resolve, or inheritance (:attr:`_Model.whole`). A plain relationship
    has exactly one foreign-key path between its two tables (SQLAlchemy
    refuses to map it otherwise), so the key read is the key."""
    if not _read_whole(owner, rel, target):
        return None
    to_owner = [c for c, t in target.fks.items() if t == owner.table]
    to_target = [c for c, t in owner.fks.items() if t == target.table]
    # Many-to-one (the key on the owner) loads by the target's primary key: the
    # text of the target's own refresh, so it could never name the relationship.
    return Columns(frozenset(to_owner)) if len(to_owner) == 1 and not to_target else None


def _send_site(path: str, line: int, v: _Variant, criteria: bool) -> StatementSite:
    """The site one variant of a described send gives; *criteria*: the repo may
    add conditions of its own to any statement, so its filters stay open."""
    first = _first(v)
    assert first is not None
    columns, clauses = _send_shape(v, first)
    filters = _send_filters(v, first)
    if filters is not None and criteria:
        filters = replace(filters, closed=False)
    return StatementSite(
        path, line, "sql", "table", first[0], "select", "model",
        columns=columns, filters=filters, clauses=clauses,
    )  # fmt: skip


def _unplaced_filters(value: _Value) -> Columns | None:
    """What an unplaced send's ``WHERE`` tests (its FROM is unread, its
    conditions are not), when every variant reads only plain tables: a
    subquery in its FROM would make the statement test that subquery's."""
    found: list[Columns | None] = []
    for v in value.variants:
        sources = [i.source for i in v.items or ()]
        plain = v.items is not None and all(s is not None and not s[1] for s in sources)
        if v.explicit is not None and v.explicit[1]:
            plain = False
        found.append(v.filters if plain and not v.adds else None)
    return _either(found) if found else None


def _send_filters(v: _Variant, first: _Source) -> Columns | None:
    """What a send of *v* says its ``WHERE`` tests (a count's: its subquery's).
    A joined load may move it into a subquery, and a select over a subquery
    reads as that subquery's filters when it has none of its own: neither says."""
    if v.adds or first[1]:
        return None
    return v.filters


def _send_shape(v: _Variant, first: _Source) -> tuple[Columns | None, Clauses | None]:
    """The columns and clauses a send of *v* says, from its first FROM."""
    if v.counted:
        # ``SELECT count(*) FROM (...)``; a joined load leaves the inner list unread.
        own = _columns(replace(v, counted=False)) if not v.adds else None
        inner = tuple(sorted(own.required)) if own is not None and own.closed else None
        return None, Clauses(derived=True, computed=True, width=1, inner=inner)
    if v.adds:
        # A joined load may wrap a limited query in a subquery, and adds columns.
        return None, None
    derived = None if _unread_model(v) else first[1]
    inner = first[2] if first[1] and len(first) > 2 else None
    return _columns(v), Clauses(
        derived=derived, computed=_computed(v), width=_width(v), inner=inner
    )


def _params(fn: _Function) -> list[str]:
    a = fn.node.args
    return [p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs]]


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


class _Reader:
    """Every function's queries, followed across the repo (see the module docstring)."""

    def __init__(self, repo: _Repo, calls: _Calls) -> None:
        self.repo = repo
        self.calls = calls
        self.models = _Models(repo)
        self.sites: set[StatementSite] = set()
        #: Builder nodes the reader read, with the module holding each.
        self.built: dict[ast.AST, tuple[_Module, _Value]] = {}
        #: Builders whose value went where the reader does not follow, each with
        #: the first-FROM tables the value had when it went.
        self.escaped: dict[ast.AST, set[str]] = {}
        #: Builders some described send carries.
        self.sent: set[ast.AST] = set()
        #: Values a function returns to its callers: (function node id, value).
        self.returned: list[tuple[int, _Value]] = []
        #: Sends that wait on a caller's value: (the function whose callers decide, value).
        self.waiting: list[tuple[int, _Value]] = []
        #: Repo calls a read went through.
        self.visited: set[ast.AST] = set()
        #: Functions some read gave up on (too deep, recursive).
        self.cut: set[int] = set()
        self.functions: dict[int, _Function] = {}
        #: Each read: (returned value, depth budget it had, whether it gave up below).
        self._memo: dict[tuple[Any, ...], tuple[_Value | None, int, bool]] = {}
        self._cuts = 0
        #: Sends whose first FROM the reader cannot place: (function, line, value).
        self.unplaced: list[tuple[_Function, int, _Value]] = []
        self._running: list[_Function] = []
        self._stack: list[int] = []
        self._mentioned: dict[tuple[str, int], frozenset[str]] = {}
        #: The send names a production function of the repo defines, with its widest arity.
        self._defined: dict[str, int] | None = None
        self.criteria = _global_criteria(repo.texts)

    def read(self, mods: Iterable[_Module]) -> None:
        pending = list(mods)
        done: set[str] = set()
        for _round in range(_MAX_ROUNDS):
            for mod in pending:
                self._read_module(mod)
                done.add(mod.path)
            pending = self._caller_files(done)
            if not pending:
                break
        # A builder counts only when a described send carries it and nothing
        # else sees it; one it returns, or sends with a caller's value, needs
        # every caller placed and read.
        for node in set(self.built) - self.sent:
            self.escaped.setdefault(node, set())
        for fid, value in [*self.returned, *self.waiting]:
            if value.every_origin() and not self._callers_read(fid):
                self.escape(value, self.functions.get(fid))

    def _caller_files(self, done: set[str]) -> list[_Module]:
        """A helper that returns a query, or sends one with its caller's value:
        its callers' files decide its fate, even when nothing in them names
        SQLAlchemy. The ones not read yet."""
        pending: list[_Module] = []
        for fid in {fid for fid, value in [*self.returned, *self.waiting] if value.every_origin()}:
            fn = self.functions.get(fid)
            if fn is not None:
                self._add_callers(fn, done, pending)
        return pending

    def _add_callers(self, fn: _Function, done: set[str], pending: list[_Module]) -> None:
        for mod, _call in self.calls.of(self.repo, fn)[0]:
            if mod.path not in done and all(m is not mod for m in pending):
                pending.append(mod)

    def _read_module(self, mod: _Module) -> None:
        for fn in mod.functions:
            self.functions[id(fn.node)] = fn
        for fn in mod.functions:
            holes = {p: _Value("hole", holes=frozenset({(id(fn.node), p)})) for p in _params(fn)}
            returned = self.run(fn, holes, depth=0)
            if returned is not None:
                self.returned.append((id(fn.node), returned))

    def _callers_read(self, fid: int) -> bool:
        """Whether every call of the function is placed and was read in a function."""
        fn = self.functions.get(fid)
        if fn is None or fid in self.cut:
            return False
        found, complete = self.calls.of(self.repo, fn)
        return complete and all(
            call in self.visited and mod.enclosing(call) is not None for mod, call in found
        )

    def run(self, fn: _Function, binding: Mapping[str, _Value | None], depth: int) -> _Value | None:
        """Read *fn* with its parameters bound; its returned value.

        Each read is kept with the depth budget it had, and reused when nothing
        below it gave up or when it had at least the budget asked for now."""
        fid = id(fn.node)
        key = (fid, tuple(sorted((k, v) for k, v in binding.items() if v is not None)))
        budget = _MAX_DEPTH - depth
        cached = self._memo.get(key)
        if cached is not None and (not cached[2] or cached[1] >= budget):
            return cached[0]
        if depth > _MAX_DEPTH or fid in self._stack:
            self.cut.add(fid)
            self._cuts += 1
            for value in binding.values():
                self.escape(value)
            return None
        cuts = self._cuts
        self._stack.append(fid)
        self._running.append(fn)
        try:
            walker = _Walker(self, fn, dict(binding), depth)
            walker.body(fn.node.body)
        finally:
            self._stack.pop()
            self._running.pop()
        self._memo[key] = (walker.returns, budget, self._cuts != cuts)
        return walker.returns

    def escape(self, value: _Value | None, fn: _Function | None = None) -> None:
        """*value*'s builders go where the reader does not follow (from *fn*, else
        the function being read): each keeps an open site on the FROM it had,
        and on every table the two functions name when that FROM is unread."""
        if value is None:
            return
        origins = value.every_origin()
        if not origins:
            return
        tables = _from_tables(value)
        if tables is None:
            holder = fn if fn is not None else (self._running[-1] if self._running else None)
            tables = set(self.mentions(holder.module, holder)) if holder is not None else set()
            for node in origins:
                built = self.built.get(node)
                if built is not None:
                    tables |= self.mentions(built[0], built[0].enclosing(node))
        for node in origins:
            self.escaped.setdefault(node, set()).update(tables)

    def wait(self, value: _Value) -> None:
        """A send built (in part) from a caller's value: each caller's read sends
        it whole, so it counts only when every caller is read (see :meth:`read`)."""
        if value.every_origin():
            for fid in {fid for fid, _name in value.every_hole()}:
                self.waiting.append((fid, value))

    def send(self, mod: _Module, line: int, value: _Value) -> None:
        """A statement sent at *line*: one site per variant."""
        if value.every_hole():
            self.wait(value)
            return
        if value.kind not in ("select", "query"):
            self.escape(value)
            return
        if any(_first(v) is None for v in value.variants):
            # No table to place it on: open sites at the send (``unplaced_sites``).
            if self._running:
                self.unplaced.append((self._running[-1], line, value))
                self.sent |= value.every_origin()
            else:
                self.escape(value)
            return
        self.sent |= value.every_origin()
        for v in value.variants:
            self.sites.add(_send_site(mod.path, line, v, self.criteria))

    def shadowed(self, name: str) -> bool:
        """Whether a repo function of the send's name may be the one called (a
        wrapper that forwards); for ``get``, only one taking two arguments or more."""
        if self._defined is None:
            self._defined = _wrappers(self.repo.texts)
        width = self._defined.get(name)
        return width is not None and (name != "get" or width >= 2)

    def open_tables(self) -> dict[ast.AST, tuple[_Module, frozenset[str]]]:
        """Each escaped builder, its module and the tables its open sites name."""
        out: dict[ast.AST, tuple[_Module, frozenset[str]]] = {}
        for node, tables in self.escaped.items():
            if node not in self.built:
                continue
            mod, value = self.built[node]
            own = {first[0] for v in value.variants if (first := _first(v)) is not None}
            out[node] = (mod, frozenset(tables | own))
        return out

    def unplaced_sites(self) -> list[StatementSite]:
        """A send whose first FROM is unread: an open site at the send on every
        table its function and its builders' functions name, so a statement it
        may send is never named for another function, nor for this one alone."""
        out = []
        for fn, line, value in self.unplaced:
            mod = fn.module
            tables = set(self.mentions(mod, fn))
            for node in value.every_origin():
                built = self.built.get(node)
                if built is not None:
                    tables |= self.mentions(built[0], built[0].enclosing(node))
            form = _common_form(value)
            filters = _unplaced_filters(value)
            if filters is not None and self.criteria:
                filters = replace(filters, closed=False)
            for table in sorted(tables):
                out.append(
                    StatementSite(
                        mod.path, line, "sql", "table", table, "select", "open",
                        filters=filters, clauses=form,
                    )
                )  # fmt: skip
        return out

    def mentions(self, mod: _Module, fn: _Function | None) -> frozenset[str]:
        """The tables of the models *fn* names anywhere (the module's, at module level)."""
        key = (mod.path, id(fn.node) if fn is not None else 0)
        found = self._mentioned.get(key)
        if found is None:
            nodes = ast.walk(fn.node) if fn is not None else iter(mod.nodes)
            found = frozenset(
                model.table
                for node in nodes
                if isinstance(node, ast.Name)
                and (model := self.models.named(mod, node.id, at=node)) is not None
            )
            self._mentioned[key] = found
        return found

    def lazy_sites(self) -> list[StatementSite]:
        """The sites with no function: each relationship (whatever its ``lazy=``,
        a ``selectinload`` or ``lazyload`` option can load it on its own), and
        each mapped model's refresh and deferred-column loads."""
        out = []
        reads = self._relationship_reads()
        hidden = self._hidden_relationships()
        for model, rel in self.models.relationships():
            for target in self.models.targets(rel.path, rel.target):
                keyed = hidden is not None and not {model.name, target.name} & hidden
                out.append(_lazy_site(model, rel, target, reads.get(rel.attr), keyed=keyed))
        for model in self.models.by_key.values():
            if model.mapped:
                out.extend(_load_sites(model))
        return out

    def _hidden_relationships(self) -> set[str] | None:
        """The model class names a relationship the reader cannot place may
        load or belong to: a target it cannot resolve (``lambda: B``, a name of
        two classes), or ``Model.attr = relationship(...)`` assigned after the
        class. None when a class may be mapped where no model is read
        (``map_imperatively``, ``mapper(...)``, a ``__table__`` class): then any
        relationship may have a twin the reader never sees."""
        if any(_IMPERATIVE_RE.search(t) for p, t in self.repo.texts.items() if p.endswith(".py")):
            return None
        out: set[str] = set()
        for model, rel in self.models.relationships():
            if not self.models.targets(rel.path, rel.target):
                out.update(n for n in (model.name, rel.target) if n)
        for mod in self.repo.modules.values():
            for cls in mod.classes:
                if _tablename(cls) is None and _sets_table(cls):
                    return None
            out.update(_assigned_relationships(mod))
        return out

    def _relationship_reads(self) -> dict[str, tuple[tuple[str, int], ...]]:
        """Each relationship name with every production code line reading
        ``obj.name`` (file, line), for a name only one mapped model's
        relationship has (no other relationship or column is called that, and
        no other class declares it: a field, a property, ``self.name = ...``):
        the attribute is then that relationship whoever reads it. A read off a
        class or module (``Project.versions`` in ``selectinload(...)``) loads
        nothing and is left out. Every Python file is read, not only the
        parsed ones. A name used elsewhere is left out (unknown)."""
        from repowise.core.code_origin import path_origin

        names = self._own_relationship_names()
        if not names:
            return {}
        found: dict[str, list[tuple[str, int]]] = {a: [] for a in names}
        shared: set[str] = set()
        pattern = re.compile(rf"\.\s*({'|'.join(sorted(map(re.escape, names)))})\b")
        for path, text in self.repo.texts.items():
            tree = self._tree(path, text) if pattern.search(text) else None
            if tree is None:
                continue
            shared |= _declared_elsewhere(tree, names)
            if path_origin(path) == "production":
                _attribute_reads(tree, path, found)
        return {a: tuple(sorted(set(lines))) for a, lines in found.items() if a not in shared}

    def _own_relationship_names(self) -> dict[str, str]:
        """Each relationship name one mapped model alone uses (no column of
        any model is called that), with that model's class name."""
        owners: dict[str, list[str]] = {}
        taken: set[str] = set()
        for model in self.models.by_key.values():
            taken.update(model.columns)
            for attr in model.relationships:
                owners.setdefault(attr, []).append(model.name)
        return {a: o[0] for a, o in owners.items() if len(o) == 1 and a not in taken and a != "?"}

    def _tree(self, path: str, text: str) -> ast.AST | None:
        """A Python file's tree, parsed already or now; None when unread."""
        if not path.endswith(".py"):
            return None
        mod = self.repo.modules.get(path)
        try:
            return mod.tree if mod is not None else parse_python(text)
        except (SyntaxError, ValueError):
            return None  # unread: its reads stay unlisted


#: A class mapped without a declarative model the reader reads.
_IMPERATIVE_RE = re.compile(r"\bmap_imperatively\s*\(|\bmapper\s*\(")


def _sets_table(cls: ast.ClassDef) -> bool:
    """Whether a class body maps a ``__table__`` (no ``__tablename__`` to read)."""
    return any(
        isinstance(stmt, ast.Assign | ast.AnnAssign) and _assigns(stmt, "__table__")
        for stmt in cls.body
    )


def _assigned_relationships(mod: _Module) -> set[str]:
    """The class names ``Model.attr = relationship(...)`` adds a relationship to
    outside the class body, at a module's top level."""
    return {
        target.value.id
        for node in mod.nodes
        if isinstance(node, ast.Assign) and _callee(node.value) in _RELATIONSHIP_CALLS
        for target in node.targets
        if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
    }


def _attribute_reads(tree: ast.AST, path: str, found: dict[str, list[tuple[str, int]]]) -> None:
    """Add each line of *tree* that reads an attribute named in *found* off an
    object, not off a name the file imports or a class it defines."""
    named = _bound_names(tree)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Load)
            and node.attr in found
            and not (isinstance(node.value, ast.Name) and node.value.id in named)
        ):
            found[node.attr].append((path, node.lineno))


def _bound_names(tree: ast.AST) -> set[str]:
    """The names *tree* imports or binds to a class: a read off one is a
    class's or a module's attribute, not an instance's."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            out.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, ast.ClassDef):
            out.add(node.name)
    return out


def _declared_elsewhere(tree: ast.AST, owners: Mapping[str, str]) -> set[str]:
    """The names of *owners* (attribute -> its model's class name) that a class
    other than that model declares: a class-level field (a dataclass or
    Pydantic one), a method or property of that name, or ``self.name = ...``.
    Then ``obj.name`` may be that class's, not the relationship."""
    return {
        name
        for cls in ast.walk(tree)
        if isinstance(cls, ast.ClassDef)
        for name in _members(cls)
        if owners.get(name, cls.name) != cls.name
    }


def _members(cls: ast.ClassDef) -> Iterator[str]:
    """The attribute names *cls* declares: body fields and methods, and what
    its methods set on ``self``."""
    for stmt in cls.body:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            yield stmt.name
        elif isinstance(stmt, ast.AnnAssign):
            yield from _target_names(stmt.target)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                yield from _target_names(target)
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) and _is_self(node.value):
            yield node.attr


def _target_names(target: ast.expr) -> Iterator[str]:
    if isinstance(target, ast.Name):
        yield target.id


def _is_self(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "self"


_WRAPPER_RE = re.compile(rf"\bdef\s+({'|'.join(sorted(_SEND | {_PAGINATE, 'get'}))})\s*\(")


def _wrappers(texts: Mapping[str, str]) -> dict[str, int]:
    """Each send name (``execute``, ``get``, ...) a function of the repo's
    production code defines, with the most arguments one takes (besides
    ``self`` / ``cls``; ``*args`` counts two). Every Python file is read, not
    only the parsed ones: a wrapper's file need not name SQL. A test double
    never runs in production, so tests and doc examples are left out."""
    from repowise.core.code_origin import path_origin

    out: dict[str, int] = {}
    for path, text in texts.items():
        found = set(_WRAPPER_RE.findall(text)) if path.endswith(".py") else set()
        if not found or path_origin(path) in ("test", "docs_example"):
            continue
        try:
            tree = parse_python(text)
        except (SyntaxError, ValueError):
            out.update(dict.fromkeys(found, 99))  # unread: may take anything
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in found:
                out[node.name] = max(out.get(node.name, 0), _arity(node))
    return out


def _global_criteria(texts: Mapping[str, str]) -> bool:
    """Whether production code may add a condition to statements no query shows
    (``with_loader_criteria``, a ``do_orm_execute`` hook, a custom ``Query``)."""
    from repowise.core.code_origin import path_origin

    return any(
        path.endswith(".py")
        and path_origin(path) not in ("test", "docs_example")
        and _CRITERIA_RE.search(text) is not None
        for path, text in texts.items()
    )


def _arity(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    names = [p.arg for p in [*node.args.posonlyargs, *node.args.args]]
    if names and names[0] in ("self", "cls"):
        names = names[1:]
    return len(names) + (2 if node.args.vararg is not None else 0)


def _from_tables(value: _Value) -> set[str] | None:
    """The first-FROM tables a value's variants say; None when one is unread.
    An expression over a query (a scalar subquery) says none of its own."""
    if value.kind == "tuple":
        out: set[str] = set()
        for element in value.elements:
            tables = _from_tables(element) if element is not None else set()
            if tables is None:
                return None
            out |= tables
        return out
    if value.kind == "embedded" and not value.variants:
        return set()
    if value.kind not in ("select", "query", "sub", "embedded") or not value.variants:
        return None
    firsts = {_first(v) for v in value.variants}
    if None in firsts:
        return None
    return {first[0] for first in firsts if first is not None}


def _load_sites(model: _Model) -> list[StatementSite]:
    """What SQLAlchemy sends for *model* with no code line: an instance's refresh
    (after a commit expires it) or a many-to-one load, ``SELECT <columns> FROM t
    WHERE t.pk = $1``, and each deferred column's load on first access."""
    by_key = Columns(frozenset(model.pk)) if model.pk else None
    columns = None
    if model.complete and not model.adds:
        columns = Columns(frozenset(model.loaded()))
    refresh = StatementSite(
        model.path, model.line, "sql", "table", model.table, "select", "lazy",
        columns=columns, filters=by_key,
        clauses=Clauses(derived=False) if model.complete else None,
    )  # fmt: skip
    out = [refresh]
    for column in sorted(model.deferred):
        out.append(
            replace(
                refresh,
                columns=Columns(frozenset({column}), frozenset(), False),
                clauses=Clauses(derived=False),
            )
        )
    return out


class _Walker:
    """One read of one function body, statement by statement."""

    def __init__(
        self, reader: _Reader, fn: _Function, env: dict[str, _Value | None], depth: int
    ) -> None:
        self.r = reader
        self.fn = fn
        self.mod = fn.module
        self.env = env
        self.depth = depth
        self.returns: _Value | None = None

    # --- statements --------------------------------------------------------

    def body(self, stmts: list[ast.stmt]) -> None:
        for stmt in stmts:
            self.stmt(stmt)

    def stmt(self, s: ast.stmt) -> None:
        if isinstance(s, (ast.Assign, ast.AnnAssign)):
            value = self.value(s.value) if s.value is not None else None
            for target in s.targets if isinstance(s, ast.Assign) else [s.target]:
                self.bind(target, value)
        elif isinstance(s, ast.AugAssign):
            self.expr(s.value)
            if isinstance(s.target, ast.Name):
                self.r.escape(self.env.get(s.target.id))
                self.env[s.target.id] = None
            else:
                self.expr(s.target)
        elif isinstance(s, ast.Expr):
            self.value(s.value)  # a value built and dropped is never sent
        elif isinstance(s, ast.Return):
            if s.value is not None:
                self.returns = _merge(self.returns, self.value(s.value))
        elif isinstance(s, (ast.If, ast.While)):
            self.expr(s.test)
            self.branches([s.body, s.orelse])
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            self.iterate(s.iter)
            self.bind(s.target, None)
            self.branches([s.body, []])
            self.body(s.orelse)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self.expr(item.context_expr)
                if item.optional_vars is not None:
                    self.bind(item.optional_vars, None)
            self.body(s.body)
        elif isinstance(s, (ast.Try, ast.TryStar)):
            handlers = [h.body for h in s.handlers]
            self.branches([s.body, *handlers, s.orelse])
            self.body(s.finalbody)
        elif isinstance(s, ast.Match):
            self.expr(s.subject)
            self.branches([c.body for c in s.cases] + [[]])
        elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            self.captured(s)
        else:
            for child in ast.iter_child_nodes(s):
                if isinstance(child, ast.expr):
                    self.expr(child)

    def branches(self, bodies: list[list[ast.stmt]]) -> None:
        before = dict(self.env)
        merged: dict[str, _Value | None] | None = None
        for stmts in bodies:
            self.env = dict(before)
            self.body(stmts)
            if merged is None:
                merged = self.env
            else:
                merged = {k: _merge(merged.get(k), self.env.get(k)) for k in merged | self.env}
        self.env = merged if merged is not None else before

    def bind(self, target: ast.expr, value: _Value | None) -> None:
        if isinstance(target, ast.Name):
            self.env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            self.bind_elements(target, value)
        else:
            self.r.escape(value)  # stored on an object or in a container
            for child in ast.iter_child_nodes(target):
                if isinstance(child, ast.expr):
                    self.expr(child)

    def bind_elements(self, target: ast.Tuple | ast.List, value: _Value | None) -> None:
        """``a, b = helper()``: each name its element of a tuple of that length.
        Any other value escapes and every name is unknown."""
        elements = value.elements if value is not None and value.kind == "tuple" else None
        if value is not None and (elements is None or len(elements) != len(target.elts)):
            self.r.escape(value)
            elements = None
        for i, t in enumerate(target.elts):
            self.bind(t, elements[i] if elements is not None else None)

    def iterate(self, node: ast.expr) -> None:
        """``for x in query``: a ``Query`` runs when iterated."""
        value = self.value(node)
        if value is not None and value.kind == "query":
            self.r.send(self.mod, node.lineno, value)
        elif value is not None and value.every_hole():
            self.r.wait(value)
        elif value is not None:
            self.r.escape(value)

    def captured(self, node: ast.AST) -> None:
        """A nested function, class or lambda: a query it reads from here may be sent there."""
        for inner in ast.walk(node):
            if isinstance(inner, ast.Name) and isinstance(inner.ctx, ast.Load):
                self.r.escape(self.env.get(inner.id))

    # --- expressions -------------------------------------------------------

    def expr(self, node: ast.expr | None) -> None:
        """Read *node* where a query value it holds is used in a way the reader
        does not follow: its builders stay open."""
        if node is not None:
            self.r.escape(self.value(node))

    def value(self, node: ast.expr) -> _Value | None:
        """The query value *node* holds, else None."""
        if isinstance(node, ast.Name):
            return self.env.get(node.id) if isinstance(node.ctx, ast.Load) else None
        if isinstance(node, ast.Call):
            return self.call(node)
        if isinstance(node, (ast.Await, ast.Starred)):
            return self.value(node.value)
        if isinstance(node, ast.Attribute):
            return self.attribute(node)
        if isinstance(node, ast.IfExp):
            self.expr(node.test)
            return _merge(self.value(node.body), self.value(node.orelse))
        if isinstance(node, (ast.Tuple, ast.List)):
            elements = tuple(self.value(e) for e in node.elts)
            return _Value("tuple", elements=elements) if any(elements) else None
        if isinstance(node, ast.NamedExpr):
            value = self.value(node.value)
            self.bind(node.target, value)
            return value
        if isinstance(node, ast.Lambda):
            # A local SQL expression builder (``lambda c: func.max(case(...))``).
            names = [n.id for n in ast.walk(node.body) if isinstance(n, ast.Name)]
            return _expression([self.env.get(n) for n in names])
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            self.scope(node)
            return None
        if isinstance(node, ast.Subscript):
            base = self.value(node.value)
            self.expr(node.slice)
            if base is not None and base.kind == "query":
                self.r.send(self.mod, node.lineno, base)  # ``query[a:b]`` runs it
                return None
            return _expression([base])
        children = [self.value(c) for c in ast.iter_child_nodes(node) if isinstance(c, ast.expr)]
        if isinstance(node, (ast.Compare, ast.BoolOp, ast.BinOp, ast.UnaryOp)):
            return _expression(children)  # a SQL expression over the query's columns
        for child in children:
            self.r.escape(child)
        return None

    def scope(self, node: ast.expr) -> None:
        """A comprehension runs its first iterable here; the rest, and a lambda, elsewhere."""
        generators = getattr(node, "generators", [])
        if generators:
            self.iterate(generators[0].iter)
        for part in ast.iter_child_nodes(node):
            if not (generators and part is generators[0]):
                self.captured(part)
        self.captured_generators(generators)

    def captured_generators(self, generators: list[ast.comprehension]) -> None:
        """Each generator's target and conditions, and every iterable after the first, run elsewhere."""
        for gen in generators:
            self.captured(gen.target)
            for cond in gen.ifs:
                self.captured(cond)
        for gen in generators[1:]:
            self.captured(gen.iter)

    def attribute(self, node: ast.Attribute) -> _Value | None:
        if node.attr == "query":
            model = self.model_of(node.value)
            if model is not None:
                variant = _Variant(tuple(model.entity()), adds=model.adds)
                if _implicit_where(model):
                    variant = replace(variant, filters=None)
                return self.build(node, "query", variant)
        base = self.value(node.value)
        if base is None:
            return None
        if base.kind == "hole":
            # ``snapshot.id`` is a value; ``sub.c`` / ``query.statement`` may be a query.
            return base if node.attr in ("c", "columns", "statement") else None
        if base.kind == "query" and node.attr == "statement":
            return replace(base, kind="select")
        if base.kind == "tuple":
            self.r.escape(base)
            return None
        return _expression([base])  # ``sub.c.x``: an expression over it

    def model_of(self, expr: ast.expr) -> _Model | None:
        """The model *expr* spells, or a caller passed in the parameter it names."""
        value = self.env.get(expr.id) if isinstance(expr, ast.Name) and expr.id != "cls" else None
        if value is not None:
            # A local or a parameter: a model only when a caller passed one.
            return self.r.models.get(value.model) if value.kind == "model" else None
        return self.r.models.of(expr, self.fn)

    def build(self, node: ast.AST, kind: str, variant: _Variant, acc: _Acc | None = None) -> _Value:
        value = _Value(kind, frozenset({variant}), frozenset({node}))
        self.r.built[node] = (self.mod, value)
        return value.absorb(acc) if acc is not None else value

    # --- calls -------------------------------------------------------------

    def call(self, node: ast.Call) -> _Value | None:
        func = node.func
        if self.is_select(func):
            return self.select(node, "select")
        if isinstance(func, ast.Attribute):
            return self.attribute_call(node, func)
        return self.other_call(node)

    def attribute_call(self, node: ast.Call, func: ast.Attribute) -> _Value | None:
        """``x.name(...)``: ``session.query(Model)``, ``session.get(Model, pk)``, a
        method of a query value or a parameter, or a send of its first argument."""
        if self.model_query(node, func.attr):
            self.expr(func.value)
            return self.select(node, "query")
        receiver = self.value(func.value)
        if self.session_get(node, func.attr, receiver):
            # ``session.get(Model, pk)``; ``repo.get(Model, pk)`` on an object may
            # be a wrapper of the repo's own: then it keeps an open site.
            return self.get(node, sent=receiver is not None or not self.r.shadowed("get"))
        if receiver is not None and receiver.kind == "hole":
            return self.hole_call(node, receiver, func.attr)
        if receiver is not None:
            return self.method(node, receiver, func.attr)
        counted = _sent_by(node, func.attr)
        if counted is not None and not self.r.shadowed(func.attr):
            return self.send(node, counted=counted)
        return self.other_call(node)

    def model_query(self, node: ast.Call, name: str) -> bool:
        """``session.query(Model)`` or ``session.query(Model.col)``."""
        return name == "query" and bool(node.args) and self.reads_model(node.args[0])

    def session_get(self, node: ast.Call, name: str, receiver: _Value | None) -> bool:
        """``x.get(Model, ...)`` on a receiver that is no query value."""
        return (
            name == "get"
            and bool(node.args)
            and (receiver is None or receiver.kind == "hole")
            and self.model_of(node.args[0]) is not None
        )

    def hole_call(self, node: ast.Call, param: _Value, name: str) -> _Value | None:
        """A method of a parameter: a send makes it a session, a builder method a query."""
        counted = _sent_by(node, name)
        if counted is not None:
            return self.send(node, counted=counted)
        receiver = self.parameter_call(node, param, name)
        if receiver is None:
            return self.call_outside(node)
        return self.method(node, receiver, name)

    def other_call(self, node: ast.Call) -> _Value | None:
        """A repo function the helper-caller rule places, else code the reader does not follow."""
        target = self.target(node)
        if target is not None:
            return self.repo_call(node, target)
        return self.call_outside(node)

    def call_outside(self, node: ast.Call) -> _Value | None:
        """A call of code the reader does not follow: a SQL expression carries
        the queries it is given; anything else may send them."""
        func = node.func
        called = None if isinstance(func, ast.Attribute) else self.value(func)
        values = [
            called,
            *(self.value(a) for a in [*node.args, *(kw.value for kw in node.keywords)]),
        ]
        if self.sql_builder(func) or (called is not None and called.kind == "embedded"):
            return _expression(values)
        for value in values:
            self.r.escape(value)  # handed to code the reader does not follow
        return None

    def parameter_call(self, node: ast.Call, param: _Value, name: str) -> _Value | None:
        """A method of a parameter the reader does not know yet: a builder method
        keeps it a query from the caller; a send means it is a session (None)."""
        if name in _SEND or name == _PAGINATE:
            return None
        if (
            name in _KEEP
            or name in _JOINS
            or name in _SHAPING
            or name in _QUERY_RUN
            or name == "count"
        ):
            return param
        return None

    def sql_builder(self, func: ast.expr) -> bool:
        """A SQLAlchemy expression call (``func.max``, ``case``, ``and_``) or an
        operator of a model's column (``Offer.id.in_``): it sends nothing."""
        node = func
        while isinstance(node, (ast.Attribute, ast.Call)):
            node = node.value if isinstance(node, ast.Attribute) else node.func
        if not isinstance(node, ast.Name):
            return False
        if node is not func and self.model_of(node) is not None:
            return True
        return self.sql_name(node.id, node)

    def get(self, node: ast.Call, *, sent: bool) -> None:
        """``session.get(Model, pk)``: the model's columns, by its key (when not
        already loaded). ``options=`` may change them: then they are unread."""
        model = self.model_of(node.args[0])
        assert model is not None
        for arg in [*node.args[1:], *(kw.value for kw in node.keywords)]:
            self.expr(arg)
        items: tuple[_Item, ...] | None = tuple(model.entity())
        if any(kw.arg in ("options", None) for kw in node.keywords):
            items = None
        value = self.build(node, "select", _Variant(items, adds=model.adds, filters=None))
        if sent:
            self.r.send(self.mod, node.lineno, value)
        else:
            self.r.escape(value)
        return None

    def is_select(self, func: ast.expr) -> bool:
        """``select`` imported from ``sqlalchemy`` / ``sqlmodel``, or ``sa.select``."""
        if isinstance(func, ast.Name) and func.id == "select":
            return self.sql_name("select", func)
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "select"
            and isinstance(func.value, ast.Name)
        ):
            return self.sql_name(func.value.id, func)
        return False

    def reads_model(self, expr: ast.expr) -> bool:
        if self.model_of(expr) is not None:
            return True
        return isinstance(expr, ast.Attribute) and self.model_of(expr.value) is not None

    def select(self, node: ast.Call, kind: str) -> _Value:
        args: list[ast.expr] = list(node.args)
        if kind == "select" and len(args) == 1 and isinstance(args[0], (ast.List, ast.Tuple)):
            args = list(args[0].elts)  # 1.x ``select([a, b])``
        acc = _Acc()
        items = self.items(args, acc)
        for kw in node.keywords:
            self.embed(kw.value, acc)
        adds = any((m := self.model_of(a)) is not None and m.adds for a in args)
        variant = _Variant(items, adds=adds)
        if not self.where_known(args):
            variant = replace(variant, filters=None)
        return self.build(node, kind, variant, acc)

    def where_known(self, args: list[ast.expr]) -> bool:
        """Whether no model *args* select may get a ``WHERE`` from SQLAlchemy itself
        (an inheriting or polymorphic one)."""
        for arg in args:
            model = self.model_of(arg)
            if model is None and isinstance(arg, ast.Attribute):
                model = self.model_of(arg.value)
            if model is not None and _implicit_where(model):
                return False
        return True

    def items(self, args: list[ast.expr], acc: _Acc) -> tuple[_Item, ...] | None:
        out: list[_Item] = []
        for arg in args:
            read = self.item(arg, acc)
            if read is None:
                self.embed(arg, acc)
                self.parameters_in(arg, acc)
                out.append(
                    _Item(
                        None, None, _label(arg), None, self.tables_of(arg),
                        self.renders_call(arg), self.single_expr(arg),
                    )
                )  # fmt: skip
            else:
                out.extend(read)
        return tuple(out)

    def parameters_in(self, arg: ast.expr, acc: _Acc) -> None:
        """An unread select item over a parameter (``model.id`` of a model a caller
        passes): what it selects is the caller's, so the statement waits on it."""
        for node in ast.walk(arg):
            if isinstance(node, ast.Name):
                value = self.env.get(node.id)
                if value is not None and value.kind == "hole":
                    acc.add(value, structural=True)

    def item(self, arg: ast.expr, acc: _Acc) -> list[_Item] | None:
        """The columns one select argument adds, or None when it is not one the reader reads."""
        model = self.model_of(arg)
        if model is not None:
            return model.entity()
        if isinstance(arg, ast.Starred) and isinstance(arg.value, ast.Name):
            return self.listed_items(arg.value)
        label, arg = _unlabelled(arg)
        if isinstance(arg, ast.Attribute):
            return self.column_item(arg, label, acc)
        if label is None and isinstance(arg, ast.Name):
            return self.name_item(arg, acc)
        return None

    def listed_items(self, name: ast.Name) -> list[_Item] | None:
        """``select(*COLUMNS)``: a module-level tuple or list of models and their
        columns, in this module or imported from a repo module."""
        if self.env.get(name.id) is not None or self.assigned_here(name.id):
            return None
        found = _listed(self.r.repo, self.mod, name)
        if found is None:
            return None
        mod, elements = found
        out: list[_Item] = []
        for element in elements:
            label, expr = _unlabelled(element)
            read = _constant_item(self.r.models, mod, expr, label)
            if read is None:
                return None
            out.extend(read)
        return out

    def assigned_here(self, name: str) -> bool:
        """Whether this function binds *name* itself (a local, a parameter, ``global``)."""
        from .statement_sites import _own_nodes

        return name in _params(self.fn) or any(
            (isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load))
            or (isinstance(n, ast.Global) and name in n.names)
            for n in _own_nodes(self.fn)
        )

    def column_item(self, arg: ast.Attribute, label: str | None, acc: _Acc) -> list[_Item] | None:
        """``Model.col`` or a subquery's ``sub.c.name``, under the label it is given."""
        owner = self.model_of(arg.value)
        if owner is not None:
            if owner.inherits or arg.attr not in owner.columns:
                return None
            column = owner.columns[arg.attr]
            return [_Item(owner.key, column, label or column, (owner.table, False))]
        sub = self.sub_column(arg, acc)
        if sub is not None:
            return [replace(sub, out=label or sub.out)]
        return None

    def name_item(self, arg: ast.Name, acc: _Acc) -> list[_Item] | None:
        """A name holding a subquery, an expression over one, or a local column expression."""
        value = self.env.get(arg.id)
        if value is not None and value.kind == "sub":
            acc.add(value, structural=True)
            return self.sub_entity(value)
        if value is not None and value.kind == "embedded":
            acc.add(value)  # a scalar subquery or an expression over one: one column
            return [_Item(None, None, None, None)]
        if value is None and self.local_expression(arg.id):
            return [_Item(None, None, None, None, self.tables_of(arg), single=True)]
        return None

    def local_expression(self, name: str, depth: int = 0) -> bool:
        """Whether every value this function gives *name* is one SQL column
        expression (``fingerprint = func.coalesce(...)``, ``key = a if x else Offer.id``)."""
        values = self.plain_values(name)
        if not values or name in _params(self.fn):
            return False
        return all(self.one_column(v, depth) for v in values)

    def plain_values(self, name: str) -> list[ast.expr] | None:
        """Every value a plain ``name = ...`` of this function assigns, None when
        it binds *name* any other way (a loop, ``+=``, a tuple target): no one expression."""
        from .statement_sites import _own_nodes

        values: list[ast.expr] = []
        for node in _own_nodes(self.fn):
            if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
                if _assigns(node, name):
                    values.append(node.value)
            elif self.rebinds(node, name):
                return None
        return values

    def rebinds(self, node: ast.AST, name: str) -> bool:
        """Whether *node* stores *name* other than as a plain assignment's target."""
        if not (isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Store)):
            return False
        parent = self.mod.parents.get(node)
        return not (isinstance(parent, ast.Assign | ast.AnnAssign) and _plain_target(parent, node))

    def one_column(self, expr: ast.expr, depth: int) -> bool:
        if isinstance(expr, ast.IfExp):
            return self.one_column(expr.body, depth) and self.one_column(expr.orelse, depth)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            owner = self.model_of(expr.value)
            return owner is not None and expr.attr in owner.columns
        if isinstance(expr, ast.Name):
            return depth < 2 and self.local_expression(expr.id, depth + 1)
        return self.single_expr(expr)

    def tables_of(self, expr: ast.expr) -> frozenset[str] | None:
        """The tables an expression's columns come from (``func.count(Offer.id)``),
        None when it names anything else (a local, a subquery, a call result)."""
        tables: set[str] = set()
        for node in ast.walk(expr):
            if not self.add_table(node, tables):
                return None
        return frozenset(tables)

    def add_table(self, node: ast.AST, tables: set[str]) -> bool:
        """Add the table of the model whose column *node* names, False when *node*
        names something else the reader cannot place (an inherited model, a local)."""
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            owner = self.model_of(node.value)
            if owner is not None and owner.inherits:
                return False
            if owner is not None:
                tables.add(owner.table)
            return True
        if isinstance(node, ast.Name):
            return self.model_of(node) is not None or self.sql_name(node.id, node)
        return True

    def single_expr(self, expr: ast.expr) -> bool:
        """Whether an unread select item is one column of the statement: a
        labelled or operator expression, or a SQL call (not a ``Bundle``, a
        name holding a list, or a starred argument)."""
        if (
            isinstance(expr, ast.Call)
            and isinstance(expr.func, ast.Attribute)
            and expr.func.attr == "label"
        ):
            return True
        if isinstance(expr, (ast.BinOp, ast.Compare, ast.BoolOp, ast.UnaryOp, ast.Constant)):
            return True
        return self.renders_call(expr)

    def renders_call(self, expr: ast.expr) -> bool:
        """Whether a select item is certainly written as a call: ``func.x(...)``,
        ``case(...)``, ``cast(...)``, a window ``.over(...)``, under any ``.label()``."""
        expr = _unwrapped(expr)
        if not isinstance(expr, ast.Call):
            return False
        func = expr.func
        if isinstance(func, ast.Name):
            return func.id in ("case", "cast", "extract") and self.sql_name(func.id, func)
        return self.sql_chain_call(func)

    def sql_chain_call(self, func: ast.expr) -> bool:
        """``func.x``, ``sa.func.x``, ``sa.case``, ``sa.cast``: a callee from
        SQLAlchemy that renders as a call."""
        names = []
        node: ast.expr = func
        while isinstance(node, ast.Attribute):
            names.append(node.attr)
            node = node.value
        if not isinstance(node, ast.Name):
            return False
        if node.id == "func":
            return self.sql_name("func", node)
        return self.sql_name(node.id, node) and (
            names[-1] == "func" or names[0] in ("case", "cast")
        )

    def sql_name(self, name: str, at: ast.AST) -> bool:
        """Whether *name* comes from ``sqlalchemy`` / ``sqlmodel`` where *at* reads it."""
        source = _module_of(self.mod, at, name)
        return source is not None and source.split(".")[0] in _SA_ROOTS

    def sub_column(self, node: ast.Attribute, acc: _Acc) -> _Item | None:
        """``sub.c.name`` of a subquery value."""
        holder = node.value
        if not (isinstance(holder, ast.Attribute) and holder.attr in ("c", "columns")):
            return None
        if not isinstance(holder.value, ast.Name):
            return None
        value = self.env.get(holder.value.id)
        if value is not None and value.kind == "hole":
            acc.add(value, structural=True)  # a caller's subquery
            return _Item(None, node.attr.lower(), node.attr, None)
        if value is None or value.kind != "sub":
            return None
        acc.add(value, structural=True)
        return _Item(None, node.attr.lower(), node.attr, _sub_source(value))

    def sub_entity(self, value: _Value) -> list[_Item] | None:
        """``select(sub)``: every column the subquery exposes, by its names."""
        names = {
            tuple(i.out for i in v.items) if v.items is not None else None for v in value.variants
        }
        found = names.pop() if len(names) == 1 else None
        if not found or any(n is None for n in found):
            return [_Item(None, None, None, _sub_source(value), single=False)]  # its FROM only
        return [_Item(None, str(n).lower(), n, _sub_source(value)) for n in found]

    def embed(self, node: ast.expr, acc: _Acc) -> None:
        """Builders inside an argument (a subquery in a filter) are sent with the statement."""
        value = self.value(node)
        if value is not None:
            acc.add(value)

    def method(self, node: ast.Call, value: _Value, name: str) -> _Value | None:
        acc = _Acc()
        if value.kind == "query" and (name in _QUERY_RUN or name in ("count", _PAGINATE)):
            self.run_query(node, value, name, acc)
            return None
        if value.kind in ("select", "query"):
            out = self.transform(node, value, name, acc)
            if out is not None:
                return out.absorb(acc)
        elif value.kind in ("hole", "sub", "embedded"):
            return self.expression_method(node, value, name, acc)
        self.r.escape(value.absorb(acc))
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            self.expr(arg)
        return None

    def run_query(self, node: ast.Call, value: _Value, name: str, acc: _Acc) -> None:
        """``query.all()`` and the like send the query, ``count()`` sends it
        counted, ``paginate()`` counted and then plain."""
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            self.embed(arg, acc)
        sent = value.absorb(acc)
        if name in ("get", "get_or_404"):
            # ``Query.get(pk)`` adds the key's condition.
            sent = _map(sent, sent.kind, lambda v: replace(v, filters=None))
        if name in ("count", _PAGINATE):
            self.r.send(
                self.mod, node.lineno, _map(sent, "query", lambda v: replace(v, counted=True))
            )
        if name != "count":
            self.r.send(self.mod, node.lineno, sent)

    def expression_method(
        self, node: ast.Call, value: _Value, name: str, acc: _Acc
    ) -> _Value | None:
        """A method of a parameter, a subquery, or an expression over one."""
        if value.kind == "hole":
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                self.embed(arg, acc)
            sub = name in ("subquery", "alias", "cte")
            return replace(value, kind="sub" if sub else "hole").absorb(acc)
        if value.kind == "sub" and name == "alias":
            return value
        # ``sub.c.x.desc()``, ``expr.in_(...)``: still an expression over it.
        args = [*node.args, *(kw.value for kw in node.keywords)]
        return _expression([value, *(self.value(a) for a in args)])

    def transform(self, node: ast.Call, value: _Value, name: str, acc: _Acc) -> _Value | None:
        args = list(node.args)
        if name in _KEEP or name in _JOINS:
            rest = args[1:] if name in _JOINS else args
            for arg in [*rest, *(kw.value for kw in node.keywords)]:
                self.embed(arg, acc)
            if name in _JOINS and args:
                source, named = self.join_target(node, acc)
                return _map(value, value.kind, lambda v: _join(v, source, named))
            return self.condition(node, value, name)
        adding = ("with_only_columns", "with_entities", "add_columns", "add_entity")
        if name in adding and not self.where_known(args):
            value = _map(value, value.kind, lambda v: replace(v, filters=None))
        if name in ("with_only_columns", "with_entities"):
            items = self.items(args, acc)
            keep = _keyword(node, "maintain_column_froms")
            maintain = isinstance(keep, ast.Constant) and keep.value is True
            return _map(value, value.kind, lambda v: _replace_columns(v, items, maintain))
        if name in ("add_columns", "add_entity"):
            items = self.items(args, acc)
            adds = any((m := self.model_of(a)) is not None and m.adds for a in args)
            return _map(value, value.kind, lambda v: _add_columns(v, items, adds))
        if name == "select_from" and args:
            source = self.source(args[0], acc)
            unknown = frozenset({"?"})
            return _map(
                value,
                value.kind,
                lambda v: (
                    v
                    if v.explicit
                    else (
                        replace(v, explicit=source)
                        if source
                        else replace(v, chain=unknown, chain_left=None)
                    )
                ),
            )
        if name == "options":
            return _map(value, value.kind, lambda v: self.options(v, args))
        if name in ("subquery", "alias", "cte") and value.kind in ("select", "query"):
            # A CTE's statement starts ``WITH``, which no shape reads: read as a subquery.
            return replace(value, kind="sub")
        if name in ("scalar_subquery", "as_scalar", "exists", "label", "lateral", "in_"):
            return replace(value, kind="embedded")
        return None

    def condition(self, node: ast.Call, value: _Value, name: str) -> _Value:
        """``where`` / ``filter`` / ``filter_by`` / ``with_parent``: what the
        statement's ``WHERE`` tests from here on."""
        if name in ("where", "filter"):
            tested = self.conditions(node.args)
            return _map(value, value.kind, lambda v: _filtered(v, tested))
        if name == "filter_by":
            return _map(value, value.kind, lambda v: _filtered(v, self.filtered_by(v, node)))
        if name == "with_parent":
            return _map(value, value.kind, lambda v: _filtered(v, _UNREAD))
        return value

    def conditions(self, args: list[ast.expr]) -> _Tested:
        """The columns some ``WHERE`` conditions test, and whether each was read."""
        if any(isinstance(a, ast.Starred) for a in args):
            return _UNREAD
        columns: frozenset[str] = frozenset()
        whole = True
        for arg in args:
            found, read = self.tested(arg)
            columns |= found
            whole = whole and read
        return columns, whole

    def tested(self, cond: ast.expr) -> _Tested:
        """The columns one condition tests where its SQL starts with each of them
        (``t.col = $1``, ``t.col IN (...)``, ``and_`` / ``or_`` of those), and
        whether it holds nothing else (``lower(t.col)``, a bare boolean column,
        a local condition: unread).

        SQLAlchemy folds a constant away with what it decides (``or_(x, true())``
        is ``true``, ``and_(x, false())`` is ``false``): under ``or_`` and a
        negation a column counts only when every part is read; a top-level
        ``false`` leaves a ``WHERE`` of constants, which the statement side
        reads as saying nothing."""
        if isinstance(cond, ast.UnaryOp) and isinstance(cond.op, ast.Invert):
            return _whole(self.tested(cond.operand))
        if isinstance(cond, ast.Compare):
            single = len(cond.ops) == 1 and isinstance(cond.ops[0], _COMPARE)
            return self.column_test(cond.left if single else None)
        return self.call_test(cond) if isinstance(cond, ast.Call) else _UNREAD

    def call_test(self, cond: ast.Call) -> _Tested:
        """A column operator (``Model.col.in_(...)``) or ``and_`` / ``or_`` / ``not_``."""
        func = cond.func
        if isinstance(func, ast.Attribute) and func.attr in _COLUMN_OPS:
            # ``like(x, escape="\\")`` adds an ``ESCAPE`` after the column's test.
            plain = all(kw.arg == "escape" for kw in cond.keywords)
            return self.column_test(func.value if plain else None)
        name = _last(func)
        if not self.boolean_call(cond, name):
            return _UNREAD
        found = self.conditions(cond.args)
        return found if name == "and_" else _whole(found)

    def boolean_call(self, cond: ast.Call, name: str | None) -> bool:
        """``and_(...)`` / ``or_(...)`` / ``not_(x)`` from SQLAlchemy, plainly called."""
        if name not in ("and_", "or_", "not_") or cond.keywords or not cond.args:
            return False
        return self.sql_callee(cond.func) and (name != "not_" or len(cond.args) == 1)

    def column_test(self, expr: ast.expr | None) -> _Tested:
        column = self.filter_column(expr) if expr is not None else None
        return (frozenset({column}), True) if column else _UNREAD

    def sql_callee(self, func: ast.expr) -> bool:
        """``and_`` imported from SQLAlchemy, or ``sa.and_``."""
        if isinstance(func, ast.Name):
            return self.sql_name(func.id, func)
        return (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and self.sql_name(func.value.id, func)
        )

    def filter_column(self, expr: ast.expr) -> str | None:
        """The column ``Model.col`` names, for a model with no ``WHERE`` of its own."""
        if not isinstance(expr, ast.Attribute):
            return None
        owner = self.model_of(expr.value)
        if owner is None or _implicit_where(owner):
            return None
        return owner.columns.get(expr.attr)

    def filtered_by(self, v: _Variant, node: ast.Call) -> _Tested:
        """``filter_by(a=x)``: the primary entity's columns, with no join to
        make another entity the one it filters."""
        model = self.filtered_model(v, node)
        columns = [model.columns.get(kw.arg or "") for kw in node.keywords] if model else [None]
        if any(c is None for c in columns):
            return _UNREAD
        return frozenset(c for c in columns if c), True

    def filtered_model(self, v: _Variant, node: ast.Call) -> _Model | None:
        """The model ``filter_by`` reads its keywords against, when the reader knows it."""
        plain = not (v.chain or v.explicit is not None or node.args) and node.keywords
        model = self.r.models.get(v.items[0].model) if plain and v.items else None
        return None if model is None or _implicit_where(model) else model

    def join_target(
        self, node: ast.Call, acc: _Acc
    ) -> tuple[_Source | None, frozenset[str] | None]:
        """What ``join(target, onclause)`` joins and the tables it names besides
        the target (``"?"``: one the reader cannot place); ``join(Owner.rel)``
        names the owner. None: it names none (a join SQLAlchemy infers)."""
        target = node.args[0]
        rel = self.relationship(target)
        if rel is not None:
            owner, model = rel
            source = (model.table, False) if not model.inherits else None
            named: set[str] | None = {owner.table}
        else:
            source = self.source(target, acc)
            named = None
        onclause = node.args[1] if len(node.args) > 1 else _keyword(node, "onclause")
        if onclause is not None:
            named = (named or set()) | self.onclause_tables(onclause, target)
        if named is None:
            return source, None
        return source, frozenset(named - ({source[0]} if source else set()))

    def onclause_tables(self, onclause: ast.expr, target: ast.expr) -> set[str]:
        """The tables an onclause's columns come from, but the join target's;
        ``"?"`` for a column of something else (an alias, a subquery, an object)."""
        root_of_target = _root(target)
        out: set[str] = set()
        for node in ast.walk(onclause):
            if not isinstance(node, ast.Attribute):
                continue
            root = _root(node)
            if root is None or (root_of_target is not None and root.id == root_of_target.id):
                continue
            model = self.model_of(root)
            if model is not None:
                out.add(model.table if not model.inherits else "?")
            elif not self.sql_name(root.id, root):
                out.add("?")
        return out

    def source(self, expr: ast.expr, acc: _Acc) -> _Source | None:
        """The FROM a join target or ``select_from`` names."""
        model = self.model_of(expr)
        if model is not None:
            return None if model.inherits else (model.table, False)
        value = self.value(expr)
        if value is not None and value.kind == "sub":
            acc.add(value, structural=True)
            return _sub_source(value)
        if value is not None and value.kind == "hole":
            acc.add(value, structural=True)  # a caller's FROM
            return None
        self.r.escape(value)
        return None

    def options(self, v: _Variant, args: list[ast.expr]) -> _Variant:
        for opt in args:
            v = self.option(v, opt)
        return v

    def option(self, v: _Variant, opt: ast.expr) -> _Variant:
        if not isinstance(opt, ast.Call):
            return replace(v, items=None)
        names = _option_names(opt)
        if not names:
            return replace(v, items=None)
        if all(n in _SEPARATE_LOADS for n in names):
            return v  # each loads in a statement of its own
        if len(names) > 1 or v.items is None:
            return replace(v, items=None)
        if names[0] in _JOINED_LOADS:
            return self.joined_load(v, names[0], opt)
        if names[0] == "load_only":
            return self.load_only(v, opt)
        return replace(v, items=None)

    def joined_load(self, v: _Variant, name: str, opt: ast.Call) -> _Variant:
        """``contains_eager(A.b)`` reads ``b``'s columns from the query's own join;
        ``joinedload(A.b)`` of one row adds them through an aliased join. A
        joined collection may wrap a limited query in a subquery: unread."""
        found = self.relationship_load(opt.args[0]) if len(opt.args) == 1 else None
        if found is None:
            return replace(v, adds=True)
        rel, target = found
        whole = target.complete and not target.adds and not target.inherits and v.items is not None
        if not whole or (name == "joinedload" and not rel.scalar):
            return replace(v, adds=True)
        assert v.items is not None
        return replace(v, items=v.items + tuple(target.entity()))

    def relationship_load(self, expr: ast.expr) -> tuple[_Relationship, _Model] | None:
        """``Owner.rel``: the relationship and the one model it loads."""
        if not isinstance(expr, ast.Attribute):
            return None
        owner = self.model_of(expr.value)
        rel = owner.relationships.get(expr.attr) if owner is not None else None
        found = self.r.models.targets(rel.path, rel.target) if rel is not None else []
        return (rel, found[0]) if rel is not None and len(found) == 1 else None

    def load_only(self, v: _Variant, opt: ast.Call) -> _Variant:
        """``load_only(M.a, M.b)``: the columns of one model it names."""
        owners = {self.column_of(a) for a in opt.args}
        models = {o[0] for o in owners if o is not None}
        model = self.r.models.get(models.pop()) if len(models) == 1 and None not in owners else None
        columns = [o[1] for o in owners if o is not None] if model else None
        return _load_only(v, model, columns)

    def relationship(self, expr: ast.expr) -> tuple[_Model, _Model] | None:
        """``Owner.rel``: the owner model and the one model the relationship loads."""
        if not isinstance(expr, ast.Attribute):
            return None
        owner = self.model_of(expr.value)
        rel = owner.relationships.get(expr.attr) if owner is not None else None
        found = self.r.models.targets(rel.path, rel.target) if rel is not None else []
        return (owner, found[0]) if owner is not None and len(found) == 1 else None

    def column_of(self, expr: ast.expr) -> tuple[str, str] | None:
        if isinstance(expr, ast.Attribute):
            owner = self.model_of(expr.value)
            if owner is not None and expr.attr in owner.columns:
                return owner.key, owner.columns[expr.attr]
        return None

    def send(self, node: ast.Call, *, counted: bool) -> None:
        """``db.execute(stmt)`` and the like; ``db.paginate(stmt)`` sends a count and
        the page. The caller has read the receiver (``db``)."""
        value = self.value(node.args[0])
        for arg in [*node.args[1:], *(kw.value for kw in node.keywords)]:
            self.expr(arg)
        if value is None:
            return None
        if value.every_hole():
            self.r.wait(value)  # a caller's query: each caller's read sends it whole
            return None
        if value.kind != "select":
            self.not_select(node.args[0], value)
            return None
        if counted:
            self.r.send(
                self.mod, node.lineno, _map(value, "select", lambda v: replace(v, counted=True))
            )
        self.r.send(self.mod, node.lineno, value)
        return None

    def not_select(self, expr: ast.expr, value: _Value) -> None:
        """A query value sent as something other than a select."""
        if self.writes(expr):
            # ``update(M).where(M.id.in_(select(...)))``: the select is part of
            # that one statement, which the write's own site covers.
            self.r.sent |= value.every_origin()
        else:
            self.r.escape(value)

    def writes(self, expr: ast.expr) -> bool:
        """Whether *expr* is a SQLAlchemy ``update`` / ``delete`` / ``insert`` (and its chain)."""
        node: ast.expr = expr
        while isinstance(node, (ast.Call, ast.Attribute)):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name) and func.id in ("update", "delete", "insert"):
                    return self.sql_name(func.id, func)
                node = func
            else:
                node = node.value
        return False

    # --- repo calls --------------------------------------------------------

    def target(self, node: ast.Call) -> _Function | None:
        """The one repo function *node* calls, when the helper-caller rule places it."""
        from .statement_sites import _calls

        func = node.func
        name = _last(func)
        if name is None:
            return None
        candidates: list[_Function] = []
        if isinstance(func, ast.Name):
            candidates = self.named_functions(node, name)
        elif isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            candidates = self.member_functions(func, func.value.id, name)
        placed = [f for f in candidates if _calls(self.r.repo, self.mod, node, f)]
        if not candidates:
            # A package re-export: the stored code graph says where it goes.
            return self.r.repo.graph_target(self.mod, node)
        return placed[0] if len(placed) == 1 else None

    def named_functions(self, node: ast.Call, name: str) -> list[_Function]:
        """The functions a bare callee name may be: this module's, or the one it imports."""
        from .statement_sites import _import_of

        source = _import_of(self.mod, node, name)
        if source is None:
            return [f for f in self.mod.functions if f.qualname == name]
        other = self.r.repo.module_named(source[0])
        return [f for f in other.functions if f.qualname == source[1]] if other else []

    def member_functions(self, func: ast.Attribute, owner: str, name: str) -> list[_Function]:
        """The functions ``owner.name`` may be: a method of ``self`` / ``cls``, or a module's."""
        if owner in ("self", "cls"):
            return [f for f in self.mod.functions if f.in_class and f.name == name]
        alias = _module_of(self.mod, func, owner)
        other = self.r.repo.module_named(alias) if alias else None
        return [f for f in other.functions if f.qualname == name] if other else []

    def repo_call(self, node: ast.Call, target: _Function) -> _Value | None:
        """A repo function called with what it is passed; its returned value."""
        self.r.visited.add(node)
        read: dict[ast.AST, _Value | None] = {}
        for arg in [*node.args, *(kw.value for kw in node.keywords)]:
            inner = arg.value if isinstance(arg, ast.Starred) else arg
            read[inner] = self.value(inner)
            model = self.model_of(inner) if read[inner] is None else None
            if model is not None:
                read[inner] = _Value("model", model=model.key)  # ``run(db, Offer)``
        binding, placed = _bind_arguments(node, target, read)
        for arg, value in read.items():
            if value is not None and id(arg) not in placed:
                self.r.escape(value)  # handed to a parameter the reader cannot place
        return self.r.run(target, binding, self.depth + 1)


def _bind_arguments(
    node: ast.Call, target: _Function, read: Mapping[ast.AST, _Value | None]
) -> tuple[dict[str, _Value | None], set[int]]:
    """Each parameter of *target* bound to the value of the argument *node*
    passes it (none when the call spreads ``*args`` / ``**kwargs``), and the
    ids of the arguments placed."""
    from .statement_sites import _argument

    spread = any(isinstance(a, ast.Starred) for a in node.args) or any(
        kw.arg is None for kw in node.keywords
    )
    bound = isinstance(node.func, ast.Attribute)
    binding: dict[str, _Value | None] = {}
    placed: set[int] = set()
    for param in _params(target):
        arg = None if spread else _argument(node, target, param, bound=bound)
        if arg is not None:
            binding[param] = read.get(arg)
            placed.add(id(arg))
    return binding, placed


def read_orm_sites(
    repo: _Repo, calls: _Calls, mods: Iterable[_Module]
) -> tuple[list[StatementSite], dict[ast.AST, tuple[_Module, frozenset[str]]], set[ast.AST]]:
    """What the SQLAlchemy queries of *mods* send.

    Returns the sites at their sends and the sites with no function (a
    relationship's load, a model's refresh, a deferred column's load), the
    builders whose value the reader did not follow (each with its module and
    the tables its open sites name), and every builder node it read (their
    old-style site is replaced by what this returns)."""
    reader = _Reader(repo, calls)
    reader.read(mods)
    sites = sorted(reader.sites, key=lambda s: (s.file_path, s.line, s.name or ""))
    sites += reader.unplaced_sites() + reader.lazy_sites()
    return sites, reader.open_tables(), set(reader.built)
