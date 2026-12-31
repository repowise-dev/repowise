"""The models a class's instances hold: ``self.model`` set from the constructor.

A generic repository (``RepositoryGeneric(session, "id", Recipe, RecipeOut)``)
keeps the model it is built with on ``self`` and builds its queries on it
(``select(self.model)``). When every construction of the class, and of every
subclass that may run its methods, passes a literal model class, ``self.<attr>``
in its methods is one of those models: :mod:`.orm_queries` reads such a method
once per model. Anything this cannot see leaves the attribute unread, as before.

Ceiling: a store through a computed name (``setattr(obj, key, value)``,
``vars(obj)[key] = value``) is not followed, as nowhere else in the reader;
upgrade path: refuse when such a store may reach an instance of the family.
"""

from __future__ import annotations

import ast
import re
import weakref
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .sqlalchemy_models import Models
    from .statement_sites import _Function, _Module, _Repo

#: The most models one method is read with (every combination of its
#: attributes), and the most classes a family may hold.
_MAX_MODELS = 64
#: Bases outside the repo that add no ``__init__`` and no attribute.
_INERT_BASES = frozenset({"object", "Generic", "ABC", "Protocol"})
#: What changes reading or storing an attribute.
_HOOKS = ("__setattr__", "__getattribute__", "__getattr__", "__slots__", "__new__")

_Class = tuple["_Module", str]
_DOTTED_RE = re.compile(r"\.\s*([A-Za-z_]\w*)")
_BY_NAME_RE = re.compile(r"\b(?:setattr|delattr)\b")
#: A construction that passes ``None``: the attribute holds no model (that read
#: leaves it unread, as before).
_NONE = ""


@dataclass(frozen=True)
class _Flow:
    """Where a family class's construction gets the model: the argument for
    *param* of *init* (its effective ``__init__``), or a *model* it passes itself."""

    init: _Function | None = None
    param: str | None = None
    model: str | None = None


class InstanceModels:
    """Per class, the models each ``self.<attr>`` may hold (see the module docstring)."""

    def __init__(self, repo: _Repo, models: Models) -> None:
        self.repo = repo
        self.models = models
        self._held: dict[tuple[str, str], dict[str, tuple[str, ...]]] = {}
        self._subclasses: dict[tuple[str, str], list[_Class] | None] = {}
        self._families: dict[tuple[str, str], list[_Class] | None] = {}
        self._mros: dict[tuple[str, str], list[_Class] | None] = {}
        self._store_counts: dict[str, int | None] = {}
        #: Per attribute name, the files that say ``.name``; "" holds those
        #: that call ``setattr`` / ``delattr``.
        self._dotted: dict[str, list[str]] | None = None
        self._per_file: dict[str, tuple[Counter[str], set[str]] | None] = {}
        self._own: dict[tuple[int, str], _Function | None] = {}
        self._unbound_seen: dict[tuple[str, str], bool] = {}

    def bindings(self, fn: _Function) -> list[dict[str, str]] | None:
        """For a method *fn* that reads ``self``, one ``{"self.<attr>": model key}``
        per combination of the models its class's attributes hold; None when
        none is known (it is read as before)."""
        cls = _class_of(fn)
        if cls is None or fn.name == "__init__" or not _reads_self(fn):
            return None
        held = self.held(cls)
        # One attribute only: two read independently would pair models no
        # construction passes together. Ceiling: upgrade path, read the pairs.
        if len(held) != 1:
            return None
        ((attr, keys),) = held.items()
        return [{f"self.{attr}": key} if key != _NONE else {} for key in keys]

    def held(self, cls: _Class) -> dict[str, tuple[str, ...]]:
        key = (cls[0].path, cls[1])
        if key not in self._held:
            self._held[key] = self._read(cls)
        return self._held[key]

    def _read(self, cls: _Class) -> dict[str, tuple[str, ...]]:
        """The models *cls*'s instances hold, per attribute: the attribute is
        stored by the first ``__init__`` in its MRO that stores it (the root),
        and read from the constructions of *cls* and its subclasses."""
        mro = self.mro(cls)
        out: dict[str, tuple[str, ...]] = {}
        for root in mro or []:
            init = _method(root, "__init__")
            stores = _param_stores(init) if init is not None else {}
            for attr, param in stores.items():
                # Only an attribute the root builds a query on is worth reading:
                # the rest stays unread at no cost.
                if attr in out or not _builds_on(self.repo, root, attr):
                    continue
                found = self._held_by(cls, root, mro, attr, _Flow(init, param))  # type: ignore[arg-type]
                if found and len(found) <= _MAX_MODELS:
                    out[attr] = tuple(sorted(found))
        return out

    def _held_by(
        self, cls: _Class, root: _Class, mro: list[_Class], attr: str, at_root: _Flow
    ) -> set[str]:
        everyone = self.family(root)
        below = self.family(cls)
        if not everyone or not below:
            return set()
        # Nothing in the way of the attribute: no property or hook of that
        # name in any class an instance's MRO holds, nor a store anywhere else.
        mros = [self.mro(member) for member in everyone]
        if any(m is None for m in mros):
            return set()
        if any(_defines(c, (attr, *_HOOKS)) for m in mros for c in m):  # type: ignore[union-attr]
            return set()
        if self._stored_elsewhere(attr):
            return set()
        return self._constructed_with(everyone, below, root, at_root)

    def mro(self, cls: _Class, depth: int = 0) -> list[_Class] | None:
        """*cls*'s method resolution order over repo classes (C3); None when a
        base outside the repo may add attributes (only ``object``, ``Generic``,
        ``ABC``, ``Protocol`` do not) or a metaclass is set."""
        key = (cls[0].path, cls[1])
        if key in self._mros:
            return self._mros[key]
        self._mros[key] = None  # a cycle reads as unknown
        from .statement_sites import _named_class

        node = _class_node(cls)
        if node is None or node.keywords or node.decorator_list or depth >= 16:
            return None  # a metaclass or a class decorator may change any of it
        parents: list[list[_Class]] = []
        heads: list[_Class] = []
        for base in node.bases:
            expr = _unsubscript(base)
            through = _named_class(self.repo, cls[0], expr, expr)
            if through is None:
                last = expr.id if isinstance(expr, ast.Name) else getattr(expr, "attr", None)
                if last in _INERT_BASES:
                    continue
                return None  # a base this cannot read
            above = self.mro(through, depth + 1)
            if above is None:
                return None
            parents.append(above)
            heads.append(through)
        found = _c3([cls], [*parents, heads])
        self._mros[key] = found
        return found

    def family(self, root: _Class) -> list[_Class] | None:
        key = (root[0].path, root[1])
        if key not in self._families:
            self._families[key] = self._family(root)
        return self._families[key]

    # --- the family: the class and every repo subclass ----------------------

    def _family(self, root: _Class, builds: bool = True) -> list[_Class] | None:
        """*root* and every class that inherits it; None when a class that may
        inherit one cannot be read, or (*builds*) the family builds instances of
        itself (``cls(...)``, ``type(self)(...)``)."""
        family: list[_Class] = [root]
        queue = [root]
        while queue:
            children = self._children(queue.pop())
            if children is None or len(family) + len(children) > _MAX_MODELS:
                return None
            for child in children:
                if not any(_same(c, child) for c in family):
                    family.append(child)
                    queue.append(child)
        if builds and any(_builds_itself(c) for c in family):
            return None
        return family

    def _children(self, parent: _Class) -> list[_Class] | None:
        """The repo classes that name *parent* as a base; None when one may and
        this cannot tell, or one is nested in another body."""
        self.repo.consulted.add(parent[1])
        mods = self.repo.naming(parent[1])
        if mods is None or any(_renames(m, parent[1]) for m in mods):
            return None  # ``import Repo as R``: a subclass may name it otherwise
        out: list[_Class] = []
        for mod in mods:
            for node in mod.classes:
                hits = [self._is(mod, _unsubscript(b), node, parent) for b in node.bases]
                if not any(h is not False for h in hits):
                    continue
                if None in hits or node not in mod.tree.body:
                    return None  # an unread base, or a nested subclass
                out.append((mod, node.name))
        return out

    def _is(self, mod: _Module, expr: ast.expr, at: ast.AST, cls: _Class) -> bool | None:
        """Whether *expr* at *at* names the class *cls*: True, False, or None
        when this cannot tell (a re-export, a star import, an attribute)."""
        from .statement_sites import _bound_locally, _import_of, _named_class

        last = expr.id if isinstance(expr, ast.Name) else getattr(expr, "attr", None)
        if last != cls[1]:
            return False
        through = _named_class(self.repo, mod, expr, at)
        if through is not None:
            return _same(through, cls)
        if isinstance(expr, ast.Name):
            if _bound_locally(mod, at, expr.id) or expr.id in mod.bound:
                return False  # a local or a module variable of that name
            source = _import_of(mod, at, expr.id)
            if source is None:
                return None if _has_star(mod) else False
            return None if source[0].split(".")[0] in self.repo.top_packages else False
        return None  # ``pkg.mod.Name``, ``obj.Name``: not read

    # --- stores of the attribute ------------------------------------------

    def _stored_elsewhere(self, attr: str) -> bool:
        """Whether the repo stores or deletes ``<x>.<attr>`` anywhere but the one
        ``self.<attr> = param`` of the class's ``__init__``, or sets it by name."""
        return self._stores(attr) != 1

    def stores(self, attr: str) -> int | None:
        """How many times the repo stores or deletes ``<x>.<attr>``; None when it
        sets it by name or a file that may cannot be parsed."""
        return self._stores(attr)

    def _stores(self, attr: str) -> int | None:
        if attr not in self._store_counts:
            self.repo.consulted.add(attr)
            self._store_counts[attr] = self._count_stores(attr)
        return self._store_counts[attr]

    def _count_stores(self, attr: str) -> int | None:
        dotted = self._dotted_index()
        stores = 0
        for path in dict.fromkeys([*dotted.get(attr, []), *dotted.get("", [])]):
            found = self._file_stores(path)
            if found is None or attr in found[1]:
                return None  # a file this cannot parse, or one that sets it by name
            stores += found[0][attr]
        return stores

    def _file_stores(self, path: str) -> tuple[Counter[str], set[str]] | None:
        """*path*'s attribute stores and deletes by name, and the names it sets
        through ``setattr`` / ``delattr``; read once. None when it cannot be parsed."""
        if path not in self._per_file:
            mod = self.repo.module(path)
            self._per_file[path] = _stores_in(mod) if mod is not None else None
        return self._per_file[path]

    def _dotted_index(self) -> dict[str, list[str]]:
        if self._dotted is None:
            self._dotted = {}
            for path, text in self.repo.texts.items():
                if not path.endswith(".py"):
                    continue
                for name in set(_DOTTED_RE.findall(text)):
                    self._dotted.setdefault(name, []).append(path)
                if "attr" in text and _BY_NAME_RE.search(text):
                    self._dotted.setdefault("", []).append(path)
        return self._dotted

    def own_method(self, fn: _Function, name: str) -> _Function | None:
        """The method ``self.<name>(...)`` in *fn* calls, when every instance
        runs that one: for *fn*'s class and each repo subclass, the first class
        of its MRO that binds *name* is the same plain method; nothing hooks
        attribute access, and no code stores ``<x>.<name>``."""
        key = (id(fn.node), name)
        if key not in self._own:
            self._own[key] = self._own_method(fn, name)
        return self._own[key]

    def _own_method(self, fn: _Function, name: str) -> _Function | None:
        cls = _class_of(fn)
        # The cheap refusals first: a class that binds no such name, a store
        # of it, ``self`` rebound; only then every subclass.
        if cls is None or self._owner(cls, name) is None or self._stores(name) != 0:
            return None
        if _rebinds_self(fn):
            return None
        key = (cls[0].path, cls[1])
        if key not in self._subclasses:
            self._subclasses[key] = self._family(cls, builds=False)
        family = self._subclasses[key]
        if family is None:
            return None
        owners = {self._owner(member, name) for member in family}
        if len(owners) != 1 or None in owners or any(self._unbound(m) for m in family):
            return None
        path, owner_name = owners.pop()  # type: ignore[misc]
        target = _method((self.repo.modules[path], owner_name), name)
        return target if target is not None and _plain_method(target) else None

    def instance_methods(self, cls: _Class) -> set[str]:
        """The plain methods (no ``classmethod`` / ``staticmethod``) of *cls*'s MRO."""
        out: set[str] = set()
        for c in self.mro(cls) or [cls]:
            node = _class_node(c)
            for stmt in node.body if node is not None else []:
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and not any(
                    isinstance(d, ast.Name) and d.id in ("classmethod", "staticmethod")
                    for d in stmt.decorator_list
                ):
                    out.add(stmt.name)
        return out

    def _unbound(self, cls: _Class) -> bool:
        """Whether code may run *cls*'s methods on another object
        (``Repo.m(obj)``), or names the class where this cannot tell."""
        key = (cls[0].path, cls[1])
        if key not in self._unbound_seen:
            self._unbound_seen[key] = self._scan_unbound(cls)
        return self._unbound_seen[key]

    def _scan_unbound(self, cls: _Class) -> bool:
        mods = self.repo.naming(cls[1])
        if mods is None:
            return True
        methods = self.instance_methods(cls)
        for mod in mods:
            for node in mod.nodes:
                if not isinstance(node, (ast.Name, ast.Attribute)) or not _reference(node, cls[1]):
                    continue
                named = self._is(mod, node, node, cls)
                parent = mod.parents.get(node)
                if named is None or (
                    named
                    and isinstance(parent, ast.Attribute)
                    and parent.value is node
                    and parent.attr in methods
                ):
                    return True
        return False

    def _owner(self, cls: _Class, name: str) -> tuple[str, str] | None:
        """The class of *cls*'s MRO that binds *name* first; None when none
        does, the MRO is unread or a class hooks attribute access."""
        mro = self.mro(cls)
        if mro is None or any(_defines(c, _HOOKS) for c in mro):
            return None
        owner = next((c for c in mro if _defines(c, (name,))), None)
        if owner is None or not _one_def(owner, name):
            return None  # bound twice in its class (``_base = other``): which one is unread
        return owner[0].path, owner[1]

    # --- constructions ------------------------------------------------------

    def _constructed_with(
        self, family: list[_Class], below: list[_Class], root: _Class, at_root: _Flow
    ) -> set[str]:
        """The models every construction of the classes *below* passes for the
        root's parameter; empty when one passes anything else, or one of them
        is handed around (it may then be constructed anywhere)."""
        flows: dict[tuple[str, str], _Flow | None] = {}
        found: set[str] = set()
        for cls in below:
            flow = self._flow(cls, family, root, at_root, flows)
            mods = self.repo.naming(cls[1])
            if flow is None or mods is None or any(_renames(m, cls[1]) for m in mods):
                return set()
            for mod in mods:
                models = self._models_in(mod, cls, flow)
                if models is None:
                    return set()
                found |= models
        return found

    def _models_in(self, mod: _Module, cls: _Class, flow: _Flow) -> set[str] | None:
        """The models *mod*'s constructions of *cls* pass; None when one passes
        anything else or *mod* hands the class around."""
        found: set[str] = set()
        for node in mod.nodes:
            if not isinstance(node, (ast.Name, ast.Attribute)) or not _reference(node, cls[1]):
                continue
            named = self._is(mod, node, node, cls)
            if named is None:
                return None
            use = _context(mod, node, self.instance_methods(cls)) if named else None
            if use is False:
                return None  # handed around
            if isinstance(use, ast.Call):
                model = flow.model or self._argument_model(mod, use, flow)
                if model is None:
                    return None
                found.add(model)
        return found

    def _argument_model(self, mod: _Module, call: ast.Call, flow: _Flow) -> str | None:
        from .statement_sites import _argument

        if _spread(call) or flow.init is None or flow.param is None:
            return None
        arg = _argument(call, flow.init, flow.param, bound=True)
        return self._model_key(mod, arg) if arg is not None else None

    def _model_key(self, mod: _Module, expr: ast.expr) -> str | None:
        """The mapped model a literal class name (``Recipe``, ``models.Recipe``)
        is, or :data:`_NONE` for ``None``."""
        from .statement_sites import _bound_locally

        if isinstance(expr, ast.Constant) and expr.value is None:
            return _NONE
        if isinstance(expr, ast.Name):
            if _bound_locally(mod, expr, expr.id) or expr.id in mod.bound:
                return None  # ``Shop = Offer``: assigned, not the class itself
            model = self.models.named(mod, expr.id, at=expr)
            if model is None:
                return self._through_stars(mod, expr)
        elif isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
            model = self.models._of_module(mod, expr, expr.value.id)
        else:
            return None
        if model is None or self._rebound_model(model):
            return None
        return model.key

    def _rebound_model(self, model: Any) -> bool:
        """``Shop = Offer`` in the module that defines ``Shop``."""
        home = self.repo.modules.get(model.path)
        return home is None or model.name in home.bound or model.name in home.rebound

    def _through_stars(self, mod: _Module, expr: ast.Name) -> str | None:
        """``from app.models.group import Group`` where ``group/__init__.py`` only
        star-imports its modules: the model, when exactly one of them defines
        and exports it and every other binds nothing of that name (or imports
        that very class)."""
        from .statement_sites import _import_of

        source = _import_of(mod, expr, expr.id)
        package = self.repo.module_named(source[0], mod.path, source[1]) if source else None
        if source is None or package is None or source[1] in package.bound | package.imports.keys():
            return None
        name = source[1]
        others = self._star_modules(package) or []
        definers = [o for o in others if self.models.get(f"{o.path}::{name}") is not None]
        if len(definers) != 1 or not _exports(definers[0], name):
            return None
        definer = definers[0]
        passed = all(o is definer or self._passes_on(o, definer, name) for o in others)
        return f"{definer.path}::{name}" if passed else None

    def _star_modules(self, package: _Module) -> list[_Module] | None:
        """The modules *package*'s top-level ``from .x import *`` read; None when
        one is nested in a block or cannot be read."""
        from .statement_sites import _import_source

        stars = [
            s for s in package.import_statements if isinstance(s, ast.ImportFrom) and _is_star(s)
        ]
        if not stars or any(s not in package.tree.body for s in stars):
            return None
        found = [self.repo.module_named(_import_source(package, s), package.path) for s in stars]
        return None if any(m is None for m in found) else found  # type: ignore[return-value]

    def _passes_on(self, other: _Module, definer: _Module, name: str) -> bool:
        """Whether a star import of *other* binds no *name* but *definer*'s own."""
        if not _may_bind(other, name):
            return True
        imported = other.imports.get(name)
        return (
            imported is not None
            and imported[1] == name
            and name not in other.bound
            and not _defines_top(other, name)
            and not _has_star(other)
            and self.repo.module_named(imported[0], other.path, name) is definer
        )

    # --- each family class's ``__init__`` -----------------------------------

    def _flow(
        self,
        cls: _Class,
        family: list[_Class],
        root: _Class,
        at_root: _Flow,
        flows: dict[tuple[str, str], _Flow | None],
    ) -> _Flow | None:
        """How a construction of *cls* reaches the root's ``__init__`` parameter."""
        if _same(cls, root):
            return at_root
        key = (cls[0].path, cls[1])
        if key not in flows:
            flows[key] = None  # a cycle reads as unknown
            flows[key] = self._own_flow(cls, family, root, at_root, flows)
        return flows[key]

    def _own_flow(
        self,
        cls: _Class,
        family: list[_Class],
        root: _Class,
        at_root: _Flow,
        flows: dict[tuple[str, str], _Flow | None],
    ) -> _Flow | None:
        mod, _name = cls
        node = _class_node(cls)
        assert node is not None
        parents = [
            p for p in family if any(self._is(mod, _unsubscript(b), node, p) for b in node.bases)
        ]
        if len(parents) != 1:
            return None
        others = [b for b in node.bases if not self._is(mod, _unsubscript(b), node, parents[0])]
        if not all(self._inert(mod, b, ("__init__",)) for b in others):
            return None  # a mixin's ``__init__`` may come first in the MRO
        above = self._flow(parents[0], family, root, at_root, flows)
        init = _method(cls, "__init__")
        return above if init is None or above is None else self._forwarded(mod, init, above)

    def _forwarded(self, mod: _Module, init: _Function, above: _Flow) -> _Flow | None:
        """``super().__init__(..., sql_model, ...)`` once in *init*: its own
        parameter (or a literal model) in the place the parent reads."""
        from .statement_sites import _argument, _assigned

        if above.model is not None:
            return above
        call = _one_super_init(init)
        if call is None or above.init is None or above.param is None:
            return None
        arg = _argument(call, above.init, above.param, bound=True)
        if isinstance(arg, ast.Name) and arg.id in _all_params(init):
            return None if _assigned(init, arg.id) else _Flow(init, arg.id)
        model = self._model_key(mod, arg) if arg is not None else None
        return _Flow(model=model) if model is not None else None

    def _inert(self, mod: _Module, base: ast.expr, names: tuple[str, ...], depth: int = 0) -> bool:
        """Whether *base* binds none of *names*: an inert outside base
        (``Generic[...]``, ``object``), or a repo class whose bases are inert too."""
        from .statement_sites import _named_class

        expr = _unsubscript(base)
        through = _named_class(self.repo, mod, expr, expr)
        if through is None:
            last = expr.id if isinstance(expr, ast.Name) else getattr(expr, "attr", None)
            return last in _INERT_BASES
        if depth > 8 or _defines(through, names):
            return False
        return all(self._inert(through[0], b, names, depth + 1) for b in _bases(through))


# --- small readers ------------------------------------------------------------


def _c3(head: list[_Class], seqs: list[list[_Class]]) -> list[_Class] | None:
    """C3 linearization: *head* then the merge of *seqs*; None when it has no order."""
    out = list(head)
    seqs = [list(s) for s in seqs if s]
    while seqs:
        for seq in seqs:
            first = seq[0]
            if not any(any(_same(first, c) for c in s[1:]) for s in seqs):
                break
        else:
            return None
        out.append(first)
        seqs = [[c for c in s if not _same(c, first)] for s in seqs]
        seqs = [s for s in seqs if s]
    return out


def _same(a: _Class | None, b: _Class | None) -> bool:
    return a is not None and b is not None and a[0].path == b[0].path and a[1] == b[1]


def _unsubscript(expr: ast.expr) -> ast.expr:
    """``Repo[Schema, Model]`` -> ``Repo``."""
    return expr.value if isinstance(expr, ast.Subscript) else expr


def _spread(call: ast.Call) -> bool:
    return any(isinstance(a, ast.Starred) for a in call.args) or any(
        kw.arg is None for kw in call.keywords
    )


def _class_of(fn: _Function) -> _Class | None:
    """The top-level class *fn* is a plain method of (``self`` first), or None."""
    head, _, rest = fn.qualname.partition(".")
    a = fn.node.args
    first = [*a.posonlyargs, *a.args][:1]
    if not fn.in_class or rest != fn.name or not first or first[0].arg != "self":
        return None
    if any(
        isinstance(d, ast.Name) and d.id in ("classmethod", "staticmethod")
        for d in fn.node.decorator_list
    ):
        return None
    return (fn.module, head) if _class_node((fn.module, head)) is not None else None


def _reads_self(fn: _Function) -> bool:
    reading, rebinding = _self_uses(fn.module)
    return fn.node in reading and fn.node not in rebinding


def _rebinds_self(fn: _Function) -> bool:
    """``self = ...`` (or ``del self``) in *fn*: ``self`` is then another object."""
    return fn.node in _self_uses(fn.module)[1]


def _self_uses(mod: _Module) -> tuple[set[ast.AST], set[ast.AST]]:
    """The functions of *mod* that take an attribute of ``self``, and those that rebind it."""
    from .statement_sites import _owners

    if mod.self_uses is None:
        reading: set[ast.AST] = set()
        rebinding: set[ast.AST] = set()
        for node in mod.nodes:
            if not isinstance(node, ast.Name) or node.id != "self":
                continue
            if not isinstance(node.ctx, ast.Load):
                rebinding.update(_owners(mod, node))
            elif isinstance(holder := mod.parents[node], ast.Attribute):
                reading.update(_owners(mod, holder))
        mod.self_uses = reading, rebinding
    return mod.self_uses


def _builds_on(repo: _Repo, cls: _Class, attr: str) -> bool:
    """Whether the class's source builds a query on ``self.<attr>``:
    ``select(self.model``, ``query(self.model``, ``self.model.query``."""
    node = _class_node(cls)
    text = repo.texts.get(cls[0].path, "")
    if node is None or not text:
        return False
    lines = text.splitlines()[node.lineno - 1 : node.end_lineno]
    word = re.escape(attr)
    pattern = rf"\b(?:select|query)\(\s*self\.{word}\b|\bself\.{word}\.query\b"
    return re.search(pattern, "\n".join(lines)) is not None


def _plain_method(fn: _Function) -> bool:
    """A method whose call binds as written: no decorator but ``classmethod`` /
    ``staticmethod`` (a ``property`` is no call, a wrapper may take anything)."""
    return all(
        isinstance(d, ast.Name) and d.id in ("classmethod", "staticmethod")
        for d in fn.node.decorator_list
    )


def _class_node(cls: _Class) -> ast.ClassDef | None:
    mod, name = cls
    found = [c for c in mod.tree.body if isinstance(c, ast.ClassDef) and c.name == name]
    if len(found) != 1 or name in mod.bound or name in mod.imports:
        return None  # ``Repo = Other``: the name holds something else too
    return found[0]


def _bases(cls: _Class) -> list[ast.expr]:
    node = _class_node(cls)
    return list(node.bases) if node is not None else []


def _method(cls: _Class, name: str) -> _Function | None:
    mod, owner = cls
    found = [f for f in mod.functions if f.qualname == f"{owner}.{name}"]
    return found[0] if len(found) == 1 else None


def _all_params(fn: _Function) -> set[str]:
    a = fn.node.args
    return {p.arg for p in [*a.posonlyargs, *a.args, *a.kwonlyargs]}


def _self_attribute(node: ast.AST) -> str | None:
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _param_stores(init: _Function) -> dict[str, str]:
    """``self.<attr> = <param>`` in *init*'s own body, the attribute stored once
    there and the parameter never rebound: attr -> param."""
    from .statement_sites import _assigned, _own_nodes

    a = init.node.args
    first = [*a.posonlyargs, *a.args][:1]
    if not first or first[0].arg != "self" or _rebinds_self(init):
        return {}
    nodes = list(_own_nodes(init))
    stores = Counter(_stored_self_attribute(node) for node in nodes)
    params = _all_params(init) - {"self"}
    out: dict[str, str] = {}
    for node in nodes:
        pair = _attribute_from_name(node)
        if pair is None or stores[pair[0]] != 1:
            continue
        if pair[1] in params and not _assigned(init, pair[1]):
            out[pair[0]] = pair[1]
    return out


def _stored_self_attribute(node: ast.AST) -> str | None:
    """``self.<attr>`` stored or deleted at *node*: the attribute."""
    if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
        return _self_attribute(node)
    return None


def _attribute_from_name(node: ast.AST) -> tuple[str, str] | None:
    """``self.<attr> = <name>`` at *node*: (attr, name)."""
    if not (isinstance(node, ast.Assign) and len(node.targets) == 1):
        return None
    attr, value = _self_attribute(node.targets[0]), node.value
    return (attr, value.id) if attr is not None and isinstance(value, ast.Name) else None


def _one_def(cls: _Class, name: str) -> bool:
    """Whether the class body binds *name* exactly once, with a ``def``."""
    node = _class_node(cls)
    if node is None:
        return False
    defs = [
        s
        for s in node.body
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == name
    ]
    return len(defs) == 1 and not _defines_by_assignment(node, name)


def _defines_by_assignment(node: ast.ClassDef, name: str) -> bool:
    """Any other binding of *name* in the class body: a store (``_base, spare =
    other, None`` too) or a ``def`` / ``class`` under an ``if`` or ``try``. An
    ``if TYPE_CHECKING:`` block and an annotation with no value bind nothing at
    run time."""
    bound = _BOUND_BY_ASSIGNMENT.get(node)
    if bound is None:
        bound = _BOUND_BY_ASSIGNMENT[node] = _bound_by_assignment(node)
    return name in bound


#: Each class body's names bound by assignment, kept while its tree lives: a
#: read asks about one class for many names, and each ask walked the body.
_BOUND_BY_ASSIGNMENT: weakref.WeakKeyDictionary[ast.ClassDef, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)


def _bound_by_assignment(node: ast.ClassDef) -> frozenset[str]:
    """Every name :func:`_defines_by_assignment` answers yes for."""
    names: set[str] = set()
    for stmt in node.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(stmt, ast.If) and _last_name_of(stmt.test) == "TYPE_CHECKING":
            stmt = ast.Module(body=stmt.orelse, type_ignores=[])
        names.update(_bound_in(stmt))
    return frozenset(names)


def _bound_in(stmt: ast.AST) -> Iterator[str]:
    """The names one class-body statement stores or defines; an annotation with no value binds none."""
    bare = {
        id(a.target) for a in ast.walk(stmt) if isinstance(a, ast.AnnAssign) and a.value is None
    }
    for n in ast.walk(stmt):
        if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load):
            if id(n) not in bare:
                yield n.id
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield n.name


def _last_name_of(expr: ast.expr) -> str | None:
    if isinstance(expr, ast.Name):
        return expr.id
    return expr.attr if isinstance(expr, ast.Attribute) else None


def _defines(cls: _Class, names: tuple[str, ...]) -> bool:
    """Whether the class body binds one of *names* (a method, a property, a
    class attribute); a class this cannot read may."""
    node = _class_node(cls)
    if node is None:
        return True
    defined = any(
        isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and stmt.name in names
        for stmt in node.body
    )
    return defined or any(_defines_by_assignment(node, name) for name in names)


def _builds_itself(cls: _Class) -> bool:
    """``cls(...)``, ``type(self)(...)`` or ``self.__class__(...)`` in the class:
    a construction no name shows."""
    node = _class_node(cls)
    return any(
        isinstance(inner, ast.Call) and _own_class(inner.func)
        for inner in (ast.walk(node) if node is not None else ())
    )


def _own_class(func: ast.expr) -> bool:
    """``cls``, ``type(x)`` or ``x.__class__``: the class of the instance at hand."""
    if isinstance(func, ast.Name):
        return func.id == "cls"
    if isinstance(func, ast.Call):
        return isinstance(func.func, ast.Name) and func.func.id == "type"
    return isinstance(func, ast.Attribute) and func.attr == "__class__"


def _stores_in(mod: _Module) -> tuple[Counter[str], set[str]]:
    """How many times *mod* stores or deletes each ``<x>.<attr>``, and the
    names it sets with ``setattr(x, "attr", v)`` / ``delattr(x, "attr")``."""
    stores: Counter[str] = Counter()
    by_name: set[str] = set()
    for node in mod.nodes:
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            stores[node.attr] += 1
        elif _by_name_call(node):
            by_name.add(node.args[1].value)  # type: ignore[attr-defined]
    return stores, by_name


def _by_name_call(node: ast.AST) -> bool:
    """``setattr(x, "attr", v)`` / ``delattr(x, "attr")`` with a literal name."""
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in ("setattr", "delattr")
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and isinstance(node.args[1].value, str)
    )


def _one_super_init(init: _Function) -> ast.Call | None:
    """The one ``super().__init__(...)`` *init* makes, with no spread; None
    when it makes none, several, or another ``__init__`` call."""
    from .statement_sites import _own_nodes

    calls = [
        n
        for n in _own_nodes(init)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "__init__"
    ]
    if len(calls) != 1 or not _super_init(calls[0]) or _spread(calls[0]):
        return None
    return calls[0]


def _super_init(call: ast.Call) -> bool:
    """``super().__init__(...)`` (no arguments to ``super``)."""
    owner = call.func.value if isinstance(call.func, ast.Attribute) else None
    return (
        isinstance(owner, ast.Call)
        and isinstance(owner.func, ast.Name)
        and owner.func.id == "super"
        and not owner.args
        and not owner.keywords
    )


def _renames(mod: _Module, name: str) -> bool:
    """``from x import Name as Other``: the class under another name."""
    return any(original == name for _alias, original in mod.import_aliases())


def _may_bind(mod: _Module, name: str) -> bool:
    """Whether *mod* may bind *name* at its top level: assigned, imported,
    defined as a class or function outside any function, or brought by a
    star import of its own."""
    return name in mod.bound or name in mod.imports or _defines_top(mod, name) or _has_star(mod)


def _has_star(mod: _Module) -> bool:
    return any(isinstance(s, ast.ImportFrom) and _is_star(s) for s in mod.import_statements)


def _defines_top(mod: _Module, name: str) -> bool:
    return any(
        isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        and n.name == name
        and mod.enclosing(n) is None
        for n in ast.walk(mod.tree)
    )


def _is_star(stmt: ast.ImportFrom) -> bool:
    return any(a.name == "*" for a in stmt.names)


def _exports(mod: _Module, name: str) -> bool:
    """Whether ``from mod import *`` binds *name*: listed in a literal
    ``__all__``, or public when the module has none."""
    listed = [
        s.value
        for s in mod.tree.body
        if isinstance(s, (ast.Assign, ast.AnnAssign))
        and any(
            isinstance(t, ast.Name) and t.id == "__all__"
            for t in getattr(s, "targets", [getattr(s, "target", None)])
        )
    ]
    if not listed:
        return "__all__" not in mod.bound and not name.startswith("_")
    if len(listed) != 1 or not isinstance(listed[0], (ast.List, ast.Tuple)):
        return False
    return any(isinstance(e, ast.Constant) and e.value == name for e in listed[0].elts)


def _reference(node: ast.AST, name: str) -> bool:
    """A load of *name* (``Name``) or ``x.Name``."""
    if isinstance(node, ast.Name):
        return node.id == name and isinstance(node.ctx, ast.Load)
    return isinstance(node, ast.Attribute) and node.attr == name and isinstance(node.ctx, ast.Load)


def _context(mod: _Module, node: ast.expr, methods: set[str]) -> ast.Call | bool | None:
    """How a reference to the class is used: constructed (the call); a base,
    a class attribute read, an annotation or an ``isinstance`` / ``issubclass``
    test (None); or anything else (False: it is handed around), ``Repo.m`` on
    one of its instance *methods* included (``Repo.m(obj)`` runs it on any object)."""
    parent = mod.parents.get(node)
    if isinstance(parent, ast.Attribute) and parent.value is node and parent.attr in methods:
        return False
    child: ast.AST = node
    parent = mod.parents.get(child)
    if isinstance(parent, ast.Subscript) and parent.value is child:
        child, parent = parent, mod.parents.get(parent)  # ``Repo[Schema, Model]``
    if isinstance(parent, ast.Call) and parent.func is child:
        return parent
    if _read_in_place(mod, child, parent) or _annotation(mod, child):
        return None
    return False


def _read_in_place(mod: _Module, child: ast.AST, parent: ast.AST | None) -> bool:
    """A class base, ``Repo.method``, or an ``isinstance`` / ``issubclass`` test."""
    if isinstance(parent, ast.ClassDef):
        return child in parent.bases
    if isinstance(parent, ast.Attribute):
        return parent.value is child
    test = mod.parents.get(parent) if isinstance(parent, ast.Tuple) else parent
    return (
        isinstance(test, ast.Call)
        and isinstance(test.func, ast.Name)
        and test.func.id in ("isinstance", "issubclass")
        and len(test.args) == 2
        and (test.args[1] is child or test.args[1] is parent)
    )


def _annotation(mod: _Module, node: ast.AST) -> bool:
    """Whether *node* sits in an annotation (a parameter's, a return's, a variable's)."""
    child, parent = node, mod.parents.get(node)
    while parent is not None and not isinstance(parent, ast.stmt):
        if isinstance(parent, ast.arg):
            return parent.annotation is child
        child, parent = parent, mod.parents.get(parent)
    if isinstance(parent, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return parent.returns is child
    return isinstance(parent, ast.AnnAssign) and parent.annotation is child
