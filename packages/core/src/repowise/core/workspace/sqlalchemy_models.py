"""The one SQLAlchemy model reader: mapped classes and ``Table`` objects of a repo.

Each model is keyed by where it is declared (``path::Class``) and found the
way Python finds a name: defined in the module, imported (through re-exports),
or the one model of that name. What a model says: its table, columns, primary
key, foreign keys, deferred columns, and its relationships with their target,
``lazy=`` mode and join shape, its mixins' members read into it.

Read by the statement sites (:mod:`.orm_queries`, :mod:`.statement_sites`)
and by the static N+1 and table-scale checks
(:mod:`repowise.core.analysis.health.perf.orm_models`). Precision first:
whatever the reader cannot read leaves the model not whole (:attr:`Model.whole`)
or the relationship unsure (:attr:`Relationship.unsure`), never a guess.

Ceiling: a mapped class with no ``__tablename__`` (Flask-SQLAlchemy's derived
table name, a single-table subclass) is not read. Upgrade path: derive
Flask-SQLAlchemy's name, and read a single-table subclass as its base's table.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from repowise.core.pyparse import child_nodes, parse_python

if TYPE_CHECKING:
    from .statement_sites import _Function, _Module, _Repo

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
#: ``__mapper_args__`` keys that change neither a select's columns, its FROM nor
#: its ``WHERE``: optimistic versioning (only a flush's ``UPDATE`` adds the
#: version), when server defaults are fetched, flush-time checks.
_NEUTRAL_MAPPER_ARGS = frozenset(
    {
        "version_id_col", "version_id_generator", "eager_defaults", "confirm_deleted_rows",
        "batch", "passive_deletes", "passive_updates",
    }
)  # fmt: skip

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Relationship:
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
    #: A backref whose owner the declaring module does not resolve: put on
    #: every model of that name, so it may belong to none of them.
    unsure: bool = False
    #: Its join goes through this association table (``secondary=``: the
    #: ``Table``'s Python name, or its table name as a string) and nothing
    #: else says how: no ``primaryjoin`` / ``secondaryjoin`` / ``foreign_keys``
    #: / ``remote_side`` on either side.
    secondary: str | None = None
    #: ``secondary=`` is a string: SQLAlchemy reads it as a table name.
    secondary_table: bool = False
    #: Its join is the one foreign key column ``foreign_keys=`` names
    #: (``(class, attribute)``; class ``""``: the declaring class) and nothing
    #: else, on either side.
    foreign_key: tuple[str, str] | None = None
    #: Its ``order_by=``, each item ``(class, attribute, descending)`` in order
    #: (:func:`_order_by`): empty when it has none, None when one is written
    #: that the reader cannot read (a ``Table``'s ``c``, a call, a variable).
    order_by: tuple[tuple[str, str, bool], ...] | None = ()


@dataclass
class Model:
    """What a mapped class or a ``Table`` says about the statements on it."""

    name: str
    table: str
    #: attribute -> column name.
    columns: dict[str, str] = field(default_factory=dict)
    pk: set[str] = field(default_factory=set)
    #: A primary key the reader may not have read whole (``primary_key=`` not a
    #: literal, a ``PrimaryKeyConstraint``).
    pk_unread: bool = False
    #: Every column is read, so an entity select sends exactly these.
    complete: bool = True
    #: An entity select may send more (a joined relationship, a column_property).
    adds: bool = False
    #: Of those, more than a joined relationship's ``LEFT OUTER JOIN`` (a
    #: ``column_property``, a ``lazy=`` the reader cannot read).
    extra: bool = False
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
    #: can sit in a ``declared_attr`` other than one ``return`` of a column or
    #: relationship call, a call the reader does not know, an
    #: unresolved or mapped base, ``__table__`` or ``__mapper_args__``. A
    #: library's base (outside the repo) may add columns, never a relationship
    #: onto the repo's own tables.
    whole: bool = True
    relationships: dict[str, Relationship] = field(default_factory=dict)
    path: str = ""
    line: int = 0
    #: The mapped repo classes it inherits from (keys): an instance has their relationships.
    mapped_bases: list[str] = field(default_factory=list)
    #: Every ``ForeignKey`` target as spelled, lower-cased: a table
    #: (``"users.id"``) or a class (``User.id``), whether :attr:`fks` read it or not.
    fk_refs: set[str] = field(default_factory=set)

    @property
    def key(self) -> str:
        return f"{self.path}::{self.name}"

    def loaded(self) -> list[str]:
        """The column names an entity select sends that the reader read (not the deferred ones)."""
        return sorted(set(self.columns.values()) - self.deferred)


class Models:
    """Every mapped class and ``Table`` of the parsed modules, found the way
    Python finds a name: defined in the module, imported, or the one of its name."""

    def __init__(self, repo: _Repo) -> None:
        self.repo = repo
        self.by_key: dict[str, Model] = {}
        self.by_name: dict[str, Model | None] = {}
        self.classes: dict[str, list[tuple[_Module, ast.ClassDef]]] = {}
        for mod in list(repo.modules.values()):
            for cls in mod.classes:
                self.classes.setdefault(cls.name, []).append((mod, cls))
        backrefs: list[tuple[str | None, Relationship]] = []
        for mod in list(repo.modules.values()):
            self._read_module(mod, backrefs)
        for owner, rel in backrefs:
            found = self.targets(rel.path, owner)
            # Unsure unless the declaring module names one model: its own,
            # imported from the repo, or the one model of that name.
            unsure = len(found) > 1 or self.resolved(rel.path, owner) is None
            for model in found:
                back = replace(rel, path=model.path, unsure=unsure)
                model.relationships.setdefault(rel.attr, back)
                if rel.lazy in _JOINED_LAZY or rel.lazy == "?":
                    model.adds = True  # the backref joins into the target's own select
                    model.extra = model.extra or rel.lazy == "?"
        #: Per relationship name, the production lines reading it (see :meth:`reads_of`).
        self._reads: dict[str, tuple[tuple[str, int], ...]] | None = None

    def _read_module(self, mod: _Module, backrefs: list[tuple[str | None, Relationship]]) -> None:
        """The mapped classes of *mod*, then the ``Table`` objects it assigns to a name."""
        for cls in mod.classes:
            table = tablename(cls)
            if table is not None:
                self._add(self._read_class(mod, cls, table, backrefs))
        for node in mod.nodes:
            model = _table_assign(mod, node)
            if model is not None:
                self._add(model)

    def _add(self, model: Model) -> None:
        self.by_key[model.key] = model
        known = self.by_name.get(model.name, model)
        # Two models of one name: only an import says which.
        self.by_name[model.name] = model if known is model else None

    def get(self, key: str | None) -> Model | None:
        return self.by_key.get(key) if key else None

    def named(
        self, mod: _Module, name: str, depth: int = 0, at: ast.AST | None = None
    ) -> Model | None:
        """The model *name* is in *mod* (at node *at*): its own, imported (at the
        top, in the function, through re-exports), or the one model of that name."""
        from .statement_sites import _import_of

        own = self.by_key.get(f"{mod.path}::{name}")
        if own is not None:
            return own
        source = _import_of(mod, at, name) if at is not None else mod.imports.get(name)
        if source is not None:
            return self._imported(mod.path, source, depth)
        if any(c.name == name for c in mod.classes):
            return None  # a class of its own that maps no table
        return self.by_name.get(name)

    def _imported(self, importer: str, source: Sequence[str], depth: int) -> Model | None:
        other = self.repo.module_named(source[0], importer, source[1])
        if other is None or other.path == importer or depth > 3:
            return None
        return self.named(other, source[1], depth + 1)

    def leads(self, path: str, name: str) -> list[str] | str:
        """The first step of :meth:`named` from the file at *path*, for :meth:`led_to`: the
        import *name* comes from, ``own`` (also when the file does not parse) or ``any``."""
        mod = self.repo.module(path)
        if mod is None or f"{path}::{name}" in self.by_key:
            return "own"
        if (source := mod.imports.get(name)) is not None:
            return list(source)
        return "own" if any(c.name == name for c in mod.classes) else "any"

    def led_to(self, path: str, name: str, leads: Sequence[str]) -> Model | None:
        """What :meth:`named` gives for the *leads* of an unchanged file, which is not parsed."""
        if leads == "own":
            return self.by_key.get(f"{path}::{name}")
        return self.by_name.get(name) if leads == "any" else self._imported(path, leads, 0)

    def resolved(self, path: str, name: str | None) -> Model | None:
        """The one model *name* is in the module at *path* (see :meth:`named`)."""
        mod = self.repo.modules.get(path) if name else None
        return self.named(mod, name) if mod is not None and name else None

    def targets(self, path: str, name: str | None) -> list[Model]:
        """The models a relationship's target names, read from the module at
        *path*: the one it resolves to, else every model of that name."""
        if not name:
            return []
        found = self.resolved(path, name)
        if found is not None:
            return [found]
        return [m for m in self.by_key.values() if m.name == name]

    def of(self, expr: ast.expr, fn: _Function | None = None) -> Model | None:
        """The model *expr* spells: ``Offer``, ``models.Offer``, or ``cls`` in a model's method."""
        mod = fn.module if fn is not None else None
        if isinstance(expr, ast.Name):
            return self._of_name(expr, fn)
        if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and mod is not None:
            return self._of_module(mod, expr, expr.value.id)
        return None

    def _of_name(self, expr: ast.Name, fn: _Function | None) -> Model | None:
        """The model a bare name spells: ``cls`` in a model's method, else the name's model."""
        if expr.id == "cls" and fn is not None and fn.in_class:
            return self.get(f"{fn.module.path}::{fn.qualname.rsplit('.', 1)[0].rsplit('.', 1)[-1]}")
        if fn is None:
            return self.by_name.get(expr.id)
        return self.named(fn.module, expr.id, at=expr)

    def _of_module(self, mod: _Module, expr: ast.Attribute, alias_name: str) -> Model | None:
        """``models.Offer``: the model of that name in the repo module the alias stands for."""
        alias = _module_of(mod, expr, alias_name)
        other = self.repo.module_named(alias, mod.path, expr.attr) if alias else None
        if other is not None:
            return self.named(other, expr.attr)
        return None

    def secondary(self, rel: Relationship) -> Model | None:
        """The ``Table`` a relationship's ``secondary=`` names: a Python name as
        the declaring module resolves it; a string, as SQLAlchemy reads it, the
        one ``Table`` of that table name."""
        if rel.secondary is None:
            return None
        found = None if rel.secondary_table else self.resolved(rel.at[0], rel.secondary)
        if rel.secondary_table:
            spelled = rel.secondary.lower()
            tables = [m for m in self.by_key.values() if not m.mapped and m.table == spelled]
            found = tables[0] if len(tables) == 1 else None
        return found if found is not None and not found.mapped else None

    def relationships(self) -> Iterator[tuple[Model, Relationship]]:
        for model in self.by_key.values():
            for rel in model.relationships.values():
                yield model, rel

    def lineage(self, key: str) -> list[Model]:
        """The model at *key*, then the mapped repo classes it inherits from,
        nearest first (its mixins are read into each already)."""
        out: list[Model] = []
        pending = [key]
        while pending:
            model = self.by_key.get(pending.pop(0))
            if model is not None and all(m is not model for m in out):
                out.append(model)
                pending.extend(model.mapped_bases)
        return out

    def relationships_of(self, key: str) -> dict[str, Relationship]:
        """The relationships an instance of the model at *key* has: its own,
        its mixins' and its mapped bases', the nearest first. An unsure backref
        (:attr:`Relationship.unsure`) is left out."""
        out: dict[str, Relationship] = {}
        for model in self.lineage(key):
            for attr, rel in model.relationships.items():
                if not rel.unsure and attr != "?":
                    out.setdefault(attr, rel)
        return out

    # --- who reads a relationship ----------------------------------------

    def reads_of(self, rel: Relationship) -> tuple[tuple[str, int], ...] | None:
        """Every production code line (file, line) reading ``obj.<rel.attr>``,
        when that name is one mapped model's relationship alone (no other
        relationship or column is called that, and no other class declares
        it: a field, a property, ``self.name = ...``): the attribute is then
        that relationship whoever reads it. A read off a class or module
        (``Project.versions`` in ``selectinload(...)``) loads nothing and is
        left out. Every Python file is read, not only the parsed ones. None
        for a name used elsewhere (unknown).

        Ceiling: the graph has no Python attribute-read edges, so a read is
        found by its name. Upgrade path: a graph ``reads`` edge for Python."""
        if self._reads is None:
            self._reads = self._relationship_reads()
        return self._reads.get(rel.attr)

    def _relationship_reads(self) -> dict[str, tuple[tuple[str, int], ...]]:
        names = self._own_relationship_names()
        if not names:
            return {}
        found: dict[str, list[tuple[str, int]]] = {a: [] for a in names}
        shared: set[str] = set()
        pattern = _attribute_re(names)
        for path, text in self.repo.texts.items():
            tree = self._tree(path, text) if pattern.search(text) else None
            if tree is None:
                continue
            declared, reads = _attribute_uses(tree, names)
            shared |= declared
            for attr in declared:
                self.repo.facts.rests_on(path, "declares", f"{names[attr]}.{attr}")
            if self.repo.origin(path) == "production":
                for attr, line in reads:
                    found[attr].append((path, line))
        return {a: tuple(sorted(set(lines))) for a, lines in found.items() if a not in shared}

    def _own_relationship_names(self) -> dict[str, str]:
        """Each relationship name one mapped model alone uses (no column of
        any model is called that), with that model's class name."""
        owners: dict[str, list[str]] = {}
        taken: set[str] = set()
        for model in self.by_key.values():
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

    # --- reading a class ---------------------------------------------------

    def _read_class(
        self,
        mod: _Module,
        cls: ast.ClassDef,
        table: str,
        backrefs: list[tuple[str | None, Relationship]],
    ) -> Model:
        model = Model(cls.name, table.lower(), path=mod.path, line=cls.lineno)
        self._read_body(cls, model, backrefs)
        for base in cls.bases:
            self._read_base(mod, base, model, backrefs, depth=0)
        return model

    def _read_base(
        self,
        mod: _Module,
        base: ast.expr,
        model: Model,
        backrefs: list[tuple[str | None, Relationship]],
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
        model: Model,
        backrefs: list[tuple[str | None, Relationship]],
        depth: int,
    ) -> None:
        """A base class of the repo: a mapped one is inheritance, a mixin adds its members."""
        base_mod, base_cls = found
        if tablename(base_cls) is not None:
            model.inherits = True
            model.complete = model.whole = False
            model.mapped_bases.append(f"{base_mod.path}::{base_cls.name}")
            return
        own, own_columns = dict(model.relationships), dict(model.columns)
        self._read_body(base_cls, model, backrefs)
        model.relationships.update(own)  # the class's own declaration (or a nearer base's) wins
        if any(model.columns[a] != c for a, c in own_columns.items()):
            # A mixin column the class shadows under another column name: its
            # key may be read onto the wrong column.
            model.whole = False
        model.columns.update(own_columns)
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
            return self._imported_class(source, mod.path)
        found = self.classes.get(name, [])
        return found if len(found) <= 1 else None

    def _imported_class(
        self, source: tuple[str, str], importer: str
    ) -> list[tuple[_Module, ast.ClassDef]]:
        """The class an import names (in the file at *importer*), when its module is in the repo."""
        other = self.repo.module_named(source[0], importer, source[1])
        if other is not None:
            return [(other, c) for c in other.classes if c.name == source[1]][:1]
        return []

    def _read_body(
        self, cls: ast.ClassDef, model: Model, backrefs: list[tuple[str | None, Relationship]]
    ) -> None:
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # A ``__tablename__`` built per class: the reader read the class's own.
                declared = any(_declared_attr(d) for d in stmt.decorator_list)
                if declared and stmt.name != "__tablename__":
                    self._read_declared_attr(model, stmt, backrefs)
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                self._read_member(model, stmt.target.id, stmt.value, stmt.annotation, backrefs)
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        self._read_member(model, target.id, stmt.value, None, backrefs)

    def _read_declared_attr(
        self,
        model: Model,
        fn: ast.FunctionDef | ast.AsyncFunctionDef,
        backrefs: list[tuple[str | None, Relationship]],
    ) -> None:
        """A column or relationship built per class: read when the body is one
        ``return Column(...)`` / ``mapped_column(...)`` / ``relationship(...)``,
        as the same call in the class body; anything else (a branch, a helper,
        a ``__table_args__``) leaves the model not whole."""
        call = _returned_call(fn)
        called = _callee(call)
        if call is not None and called in _COLUMN_CALLS:
            _read_column(model, fn.name, call)
        elif call is not None and called in _RELATIONSHIP_CALLS:
            self._read_relationship(model, fn.name, call, fn.returns, backrefs)
        else:
            model.complete = model.whole = False

    def _read_member(
        self,
        model: Model,
        attr: str,
        value: ast.expr | None,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, Relationship]],
    ) -> None:
        if attr.startswith("__") or attr in _SETTINGS:
            if attr == "__mapper_args__" and _neutral_mapper_args(value):
                return
            if attr in ("__table__", "__mapper_args__"):
                model.complete = model.whole = False
                model.mapper_args = model.mapper_args or attr == "__mapper_args__"
            if attr == "__table_args__" and value is not None:
                model.fk_unread |= any(
                    _callee(n) == "ForeignKeyConstraint" for n in ast.walk(value)
                )
                model.pk_unread |= any(
                    _callee(n) == "PrimaryKeyConstraint" for n in ast.walk(value)
                )
            return
        if isinstance(value, ast.Call):
            self._read_called(model, attr, value, annotation, backrefs)
        elif value is None and annotation is not None:
            self._read_annotated(model, attr, annotation)

    def _read_annotated(self, model: Model, attr: str, annotation: ast.expr) -> None:
        """``x: Mapped[int]``: a column named by the attribute (2.0 declarative)."""
        if not _mapped(annotation):
            return
        if self._names_model(annotation):
            model.complete = model.whole = False
        else:
            model.columns[attr] = attr.lower()

    def _read_called(
        self,
        model: Model,
        attr: str,
        value: ast.Call,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, Relationship]],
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
            model.adds = model.extra = True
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
        model: Model,
        attr: str,
        call: ast.Call,
        annotation: ast.expr | None,
        backrefs: list[tuple[str | None, Relationship]],
    ) -> None:
        lazy = _lazy(_keyword(call, "lazy"))
        if lazy in _JOINED_LAZY or lazy == "?":
            model.adds = True
            model.extra = model.extra or lazy == "?"
        target = _relationship_target(call, annotation)
        backref = _keyword(call, "backref")
        plain, secondary, secondary_table, foreign_key = _join_of(call, backref, model)
        model.relationships[attr] = Relationship(
            attr, target, lazy, model.path, _scalar(call, annotation),
            at=(model.path, call.lineno), plain=plain, secondary=secondary,
            secondary_table=secondary_table, foreign_key=foreign_key,
            order_by=_order_by(call),
        )  # fmt: skip
        if backref is None:
            return
        name, back_lazy = _backref(backref)
        # The reverse side is an attribute of the target that loads this model.
        back = Relationship(
            name or "?", model.name, back_lazy, model.path,
            at=(model.path, backref.lineno), plain=plain, secondary=secondary,
            secondary_table=secondary_table, foreign_key=foreign_key,
            order_by=_order_by(backref) if isinstance(backref, ast.Call) else (),
        )  # fmt: skip
        backrefs.append((target, back))


#: Keywords that make a relationship's join something other than its one foreign key.
_JOIN_KEYWORDS = ("secondary", "primaryjoin", "secondaryjoin", "foreign_keys", "remote_side")


def _plain_join(call: ast.Call) -> bool:
    """Whether a ``relationship(...)`` or ``backref(...)`` joins by its foreign key alone."""
    return all(_keyword(call, k) is None for k in _JOIN_KEYWORDS) and not any(
        kw.arg is None for kw in call.keywords
    )


#: How a relationship joins: (plain, secondary, secondary_table, foreign_key),
#: see :class:`Relationship`.
_Join = tuple[bool, str | None, bool, tuple[str, str] | None]
_UNREAD_JOIN: _Join = (False, None, False, None)


def _join_of(call: ast.Call, backref: ast.expr | None, model: Model) -> _Join:
    """How a relationship (and its backref) joins: by its foreign key alone
    (``plain``), through one association table (``secondary``), or by the one
    column ``foreign_keys=`` names. Each only when no other join keyword, and
    no ``**kwargs``, is on either call."""
    if isinstance(backref, ast.Call) and not _plain_join(backref):
        return _UNREAD_JOIN
    if any(kw.arg is None for kw in call.keywords) or len(call.args) > 1:
        return _UNREAD_JOIN  # ``**kwargs``, or a positional ``secondary`` / ``primaryjoin``
    given = {k for k in _JOIN_KEYWORDS if _keyword(call, k) is not None}
    if not given:
        return True, None, False, None
    if given == {"secondary"}:
        secondary = _keyword(call, "secondary")
        if isinstance(secondary, ast.Name):
            return False, secondary.id, False, None
        return False, _string(secondary), True, None
    if given == {"foreign_keys"}:
        return False, None, False, _foreign_key_column(_keyword(call, "foreign_keys"), model)
    return _UNREAD_JOIN


def _foreign_key_column(node: ast.expr | None, model: Model) -> tuple[str, str] | None:
    """The one column ``foreign_keys=`` names, as ``(class, attribute)``:
    ``[B.col]``, ``B.col``, ``"B.col"``, ``"[B.col]"``, or the declaring class's
    own ``col`` / ``cls.col``. None for anything else (several, a ``Table``'s ``c``)."""
    if isinstance(node, ast.List | ast.Tuple | ast.Set):
        node = node.elts[0] if len(node.elts) == 1 else None
    spelled = _string(node)
    if spelled is not None:
        parts = spelled.strip().strip("[]").strip().split(".")
        return (parts[0], parts[1]) if len(parts) == 2 and all(parts) else None
    if isinstance(node, ast.Name):
        return (model.name, node.id)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        owner = node.value.id
        return (model.name if owner == "cls" else owner, node.attr)
    return None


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


def _order_by(call: ast.Call) -> tuple[tuple[str, str, bool], ...] | None:
    """A ``relationship(...)`` or ``backref(...)``'s ``order_by=``, each item
    ``(class, attribute, descending)``: ``B.col``, ``B.col.desc()`` /
    ``.asc()``, ``desc(B.col)`` / ``asc(...)`` (any module's), a list or
    tuple of those, the same as a string (SQLAlchemy evaluates it) or a
    lambda returning it. Empty with none (or ``order_by=False`` / ``None``);
    None for anything else, so a load whose order is unread is never named."""
    node = _keyword(call, "order_by")
    if node is None or (isinstance(node, ast.Constant) and node.value in (False, None)):
        return ()
    node = _order_expression(node)
    if node is None:
        return None
    items = node.elts if isinstance(node, ast.List | ast.Tuple) else [node]
    out = [_order_item(item) for item in items]
    return tuple(i for i in out if i is not None) if None not in out else None


def _order_expression(node: ast.expr) -> ast.expr | None:
    """The expression an ``order_by=`` evaluates to: a string's (SQLAlchemy
    evaluates it), a lambda's body; None for a string that does not parse."""
    spelled = _string(node)
    if spelled is not None:
        try:
            node = parse_python(spelled.strip(), mode="eval").body
        except SyntaxError:
            return None
    if isinstance(node, ast.Lambda) and not node.args.args:
        return node.body
    return node


def _order_item(node: ast.expr) -> tuple[str, str, bool] | None:
    """One ``order_by`` item as ``(class, attribute, descending)``; None when unread."""
    descending = False
    if isinstance(node, ast.Call) and not node.keywords:
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name not in ("asc", "desc"):
            return None
        if isinstance(func, ast.Attribute) and not node.args:
            node = func.value  # ``B.col.desc()``
        elif len(node.args) == 1:
            node = node.args[0]  # ``desc(B.col)``
        else:
            return None
        descending = name == "desc"
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return (node.value.id, node.attr, descending)
    return None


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


def _table_assign(mod: _Module, node: ast.AST) -> Model | None:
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


def tablename(cls: ast.ClassDef) -> str | None:
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__tablename__" for t in stmt.targets
        ):
            value = stmt.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
            return None
    return None


def declared_tables(mod: _Module) -> Iterator[tuple[str, str]]:
    """``(name, table)`` for each class of *mod* with a ``__tablename__`` and
    each ``name = Table("table", ...)`` it assigns: what a bare name maps to
    before imports are read (:mod:`.statement_sites`' model names). Every
    literal ``__tablename__`` of a class and every name an assignment binds
    counts, spelled as written."""
    for cls in mod.classes:
        for stmt in cls.body:
            table = _string(getattr(stmt, "value", None)) if _binds(stmt, "__tablename__") else None
            if table is not None:
                yield cls.name, table
    for node in mod.nodes:
        if isinstance(node, ast.Assign) and (table := _table_name(node.value)) is not None:
            yield from ((t.id, table) for t in node.targets if isinstance(t, ast.Name))


def _table_name(value: ast.expr) -> str | None:
    """``Table("users", ...)``: ``users``, as written."""
    if not isinstance(value, ast.Call) or _last(value.func) != "Table" or not value.args:
        return None
    return _string(value.args[0])


def _binds(stmt: ast.AST, name: str) -> bool:
    if not isinstance(stmt, ast.Assign):
        return False
    return any(isinstance(t, ast.Name) and t.id == name for t in stmt.targets)


#: One of these words is in every match of :data:`DECLARES_RE`, and looking for a
#: word is far cheaper.
DECLARES_WORDS = ("__tablename__", "Table")
#: A Python source that may declare a model: only such files are parsed up front.
DECLARES_RE = re.compile(r"__tablename__|\bTable\s*\(")


def read_models(texts: Mapping[str, str]) -> Models | None:
    """The models the Python files of *texts* (repo-relative path -> source)
    declare, or None when none does. A file is parsed when it may declare a
    model; the modules its bases and names come from are parsed as they are
    looked up (:meth:`Models.named` on any file)."""
    from .statement_sites import _Repo

    repo = _Repo(texts)
    for path in texts:
        text = texts.get(path) if path.endswith(".py") else None
        if text and any(w in text for w in DECLARES_WORDS) and DECLARES_RE.search(text):
            repo.module(path)
    models = Models(repo)
    return models if models.by_key else None


def _declared_attr(decorator: ast.expr) -> bool:
    """``@declared_attr``, ``@sa.orm.declared_attr``, ``@declared_attr.cascading``
    or ``.directive``: a member built per class."""
    if isinstance(decorator, ast.Attribute) and _last(decorator.value) == "declared_attr":
        return True
    return _last(decorator) == "declared_attr"


def _returned_call(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.Call | None:
    """The call a ``declared_attr`` method returns, when its body is that one
    ``return`` (a docstring aside): a branch or a helper may build something
    else per class, so then none is read."""
    body = fn.body[1:] if fn.body and _string(getattr(fn.body[0], "value", None)) else fn.body
    if len(body) == 1 and isinstance(body[0], ast.Return):
        value = body[0].value
        return value if isinstance(value, ast.Call) else None
    return None


def _module_of(mod: _Module, at: ast.AST, name: str) -> str | None:
    """The dotted name *name* stands for where *at* reads it: ``from x import name``
    (at the top or in the function) gives ``x.name``; ``import x as name`` gives ``x``."""
    from .statement_sites import _import_of

    source = _import_of(mod, at, name)
    if source is not None:
        return ".".join(p for p in source if p)
    return mod.module_aliases.get(name)


def _last(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _callee(node: ast.expr | None) -> str | None:
    return _last(node.func) if isinstance(node, ast.Call) else None


def _neutral_mapper_args(value: ast.expr | None) -> bool:
    """A literal ``__mapper_args__`` dict whose keys all leave selects as they
    are (:data:`_NEUTRAL_MAPPER_ARGS`); anything else (polymorphic loading, a
    ``properties`` map, a dict built at run time) may change them."""
    return (
        isinstance(value, ast.Dict)
        and bool(value.keys)
        and all(isinstance(k, ast.Constant) and k.value in _NEUTRAL_MAPPER_ARGS for k in value.keys)
    )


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


def _read_column(model: Model, attr: str, call: ast.Call) -> None:
    named = _string(call.args[0] if call.args else _keyword(call, "name"))
    column = (named if named is not None else attr).lower()
    if any(kw.arg is None for kw in call.keywords):
        model.complete = False  # keywords not read
    if _defers(call):
        model.deferred.add(column)  # left out of an entity select, loaded on access
        model.complete = False
    model.columns[attr] = column
    is_key = _keyword(call, "primary_key")
    if _is_true(is_key):
        model.pk.add(column)
    elif is_key is not None and not isinstance(is_key, ast.Constant):
        model.pk_unread = True
    for arg in [*call.args, *(kw.value for kw in call.keywords)]:
        if _callee(arg) == "ForeignKey":
            _read_foreign_key(model, column, arg)
    # Any ``ForeignKey`` in the column, however it is passed (``*[...]``, a helper's argument).
    model.fk_refs.update(ref for n in ast.walk(call) if (ref := _fk_ref(n)) is not None)


def _fk_ref(node: ast.AST) -> str | None:
    """What a ``ForeignKey(...)`` call references as written, lower-cased: the
    table of ``"table.col"``, the class of ``Model.col``; None for anything else."""
    if not isinstance(node, ast.Call) or _callee(node) != "ForeignKey":
        return None
    first = node.args[0] if node.args else _keyword(node, "column")
    written = _string(first) or (ast.unparse(first) if isinstance(first, ast.Attribute) else "")
    refs = written.split(".")
    return refs[-2].lower() if len(refs) >= 2 and refs[-2] else None


def _read_foreign_key(model: Model, column: str, call: ast.Call) -> None:
    """``ForeignKey("table.col")`` (or ``"schema.table.col"``) on *column*."""
    first = call.args[0] if call.args else _keyword(call, "column")
    spelled = _string(first)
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


def _read_table(mod: _Module, value: ast.expr) -> Model | None:
    """``users = Table("users", metadata, Column("id", ...), ...)``."""
    if not (isinstance(value, ast.Call) and _last(value.func) == "Table" and value.args):
        return None
    name = _string(value.args[0])
    if name is None:
        return None
    model = Model("", name.lower(), path=mod.path, line=value.lineno, mapped=False)
    for arg in value.args[1:]:
        _read_table_arg(model, arg)
    if any(kw.arg is None for kw in value.keywords):
        model.complete = False
    return model


def _read_table_arg(model: Model, arg: ast.expr) -> None:
    """One argument of ``Table(...)`` after its name: a column, a constraint or
    index, the metadata, or anything else (then the columns are not all read)."""
    if isinstance(arg, ast.Call) and _read_table_column(model, arg):
        return
    called = _callee(arg)
    if called is not None and (called.endswith("Constraint") or called == "Index"):
        return
    if not _metadata(arg):
        model.complete = False


def _read_table_column(model: Model, arg: ast.Call) -> bool:
    """``Column("id", ...)``: its column (and key) on *model*, False when *arg* is not one."""
    column = _string(arg.args[0] if arg.args else _keyword(arg, "name"))
    if _callee(arg) != "Column" or column is None:
        return False
    model.columns[column] = column.lower()
    if _is_true(_keyword(arg, "primary_key")):
        model.pk.add(column.lower())
    for key in [*arg.args, *(kw.value for kw in arg.keywords)]:
        if _callee(key) == "ForeignKey":
            _read_foreign_key(model, column.lower(), key)
    return True


def _metadata(arg: ast.expr) -> bool:
    return _last(arg) == "metadata" or (
        isinstance(arg, ast.Name) and arg.id.lower().endswith("metadata")
    )


# ---------------------------------------------------------------------------
# Attribute reads
# ---------------------------------------------------------------------------


def _attribute_uses(
    tree: ast.AST, owners: Mapping[str, str]
) -> tuple[set[str], list[tuple[str, int]]]:
    """What *tree* does with the names of *owners* (attribute -> its model's class name).

    The names a class other than that model declares: a class-level field (a
    dataclass or Pydantic one), a method or property of that name, or
    ``self.name = ...``. Then ``obj.name`` may be that class's, not the relationship.
    And each (name, line) read off an object, not off a name the file imports or a
    class it defines: that is a class's or a module's attribute, not an instance's.
    """
    declared: set[str] = set()
    named: set[str] = set()
    reads: list[tuple[str, int, str | None]] = []
    # Each node with the names of the classes around it.
    todo: list[tuple[ast.AST, tuple[str, ...]]] = [(tree, ())]
    while todo:
        node, classes = todo.pop()
        if isinstance(node, ast.Name | ast.Constant):
            continue
        if isinstance(node, ast.Attribute):
            if node.attr in owners:
                holder = node.value.id if isinstance(node.value, ast.Name) else None
                if isinstance(node.ctx, ast.Load):
                    reads.append((node.attr, node.lineno, holder))
                elif isinstance(node.ctx, ast.Store) and holder == "self":
                    declared.update(node.attr for c in classes if owners[node.attr] != c)
        elif isinstance(node, ast.ClassDef):
            named.add(node.name)
            classes = (*classes, node.name)
            declared.update(n for n in _members(node) if owners.get(n, node.name) != node.name)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            named.update((a.asname or a.name).split(".")[0] for a in node.names)
            continue
        todo += [(child, classes) for child in child_nodes(node)]
    return declared, [(attr, line) for attr, line, holder in reads if holder not in named]


def declares_attribute(text: str, name: str) -> bool:
    """Whether *text* takes ``Model.attribute`` *name* off an object, and a class of its own
    other than that model declares it."""
    model, _, attr = name.partition(".")
    if _attribute_re([attr]).search(text) is None:
        return False
    try:
        return bool(_attribute_uses(parse_python(text), {attr: model})[0])
    except (SyntaxError, ValueError):
        return False


def _attribute_re(names: Iterable[str]) -> re.Pattern[str]:
    """Any of *names* taken off an object."""
    return re.compile(rf"\.\s*({'|'.join(sorted(map(re.escape, names)))})\b")


def _members(cls: ast.ClassDef) -> Iterator[str]:
    """The names of *cls*'s body fields and methods."""
    for stmt in cls.body:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            yield stmt.name
        elif isinstance(stmt, ast.AnnAssign):
            yield from _target_names(stmt.target)
        elif isinstance(stmt, ast.Assign):
            for target in stmt.targets:
                yield from _target_names(target)


def _target_names(target: ast.expr) -> Iterator[str]:
    if isinstance(target, ast.Name):
        yield target.id


__all__ = ["Model", "Models", "Relationship", "declared_tables", "read_models", "tablename"]
