"""Flask routes registered by call rather than by decorator, and their handlers.

Three spellings register a route without ``@app.route`` on a function:

- ``bp.add_url_rule("/x", view_func=...)``, where the view is a function or a
  class-based view (``Items.as_view("items")``, directly or through a name the
  file binds it to);
- flask-restful and flask-restx: ``api.add_resource(Items, "/x", "/y")`` on an
  ``Api`` the file binds;
- flask-smorest: ``@blp.route("/x")`` on a ``MethodView`` class.

A class-based view answers through ``dispatch_request``. ``MethodView`` (and
the ``Resource`` classes built on it) calls the method named after the request
verb; a class that overrides ``dispatch_request`` itself routes however it
likes, so that override is what serves every verb. :class:`ClassViews` walks a
view's bases in Python's own order (C3) through the repository's symbols and
names the method Flask runs: the first ``dispatch_request`` the repo defines
above the framework base, else the first ``get``/``post``/... Without
``methods=``, the verbs are the ones the class defines, as Flask computes them.

Precision over recall, every refusal stated:

- a base the repo does not define and that is not one of Flask's view bases
  (a third-party mixin) may define a verb or ``dispatch_request``, so the view
  names nothing and its routes are left out;
- a class name that resolves to more than one class, an import re-exported
  through a package, or a ``methods=`` list or class ``methods`` attribute this
  cannot read leave the route out rather than publish a guess;
- a view wrapped in a call (``login_required(V.as_view("v"))``) is left out;
- a name the file rebinds (an assignment, a parameter) may not hold the class
  or function it imports or defines at the registration, so it names nothing;
- a verb or ``dispatch_request`` a class binds by assignment (``get = serve``)
  is a function this does not follow, and a verb the class never binds
  (``methods=["POST"]`` on a view with only ``get``) fails in Flask itself:
  either verb's route is left out.
"""

from __future__ import annotations

import ast
import posixpath
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.ingestion.framework_routes import HTTP_METHODS, flask_path, flask_routes
from repowise.core.pyparse import parse_python

from ..base import line_at
from .dialect import build_provider_contract
from .mounts import compose_prefix

if TYPE_CHECKING:
    from pathlib import Path

    from repowise.core.workspace.contracts import Contract
    from repowise.core.workspace.repo_index import IndexedSymbol, RepoIndex

    from ..base import ScanContext

#: Flask's view bases by the dotted name a module imports them under, and how
#: each dispatches: by verb method, or through the subclass's own
#: ``dispatch_request``. ``flask.MethodView`` is not exported, so only the
#: ``views`` module spelling counts.
_FRAMEWORK_BASES = {
    "flask.views.MethodView": "verb",
    "flask.views.View": "dispatch",
    "flask_restful.Resource": "verb",
    "flask_restx.Resource": "verb",
    "flask_restx.resource.Resource": "verb",
}
_OBJECT = "object"
#: Order a view's verbs are published in.
_VERB_ORDER = ("GET", "POST", "PUT", "PATCH", "DELETE")
_API_MODULES = ("flask_restful", "flask_restx")
_MAX_DEPTH = 16


class Registration(NamedTuple):
    """One route registered by a call: where, which verbs, which view."""

    receiver: str
    path: str
    line: int
    #: The view class (or, with ``function``, the view function) as written.
    view: str
    #: ``methods=`` as written; None when the call names none.
    methods: tuple[str, ...] | None
    function: bool = False
    #: Where an ``Api``'s routes are served (its mount and ``prefix=``); None
    #: for a route on an app or blueprint, which the receiver's mount places.
    api_prefix: str | None = None


class Handler(NamedTuple):
    """The symbol serving one verb, and the expression a route row names it by."""

    symbol_id: str
    expression: str


# ---------------------------------------------------------------------------
# Reading the registering file
# ---------------------------------------------------------------------------


def parse(content: str) -> ast.Module | None:
    try:
        return parse_python(content)
    except (SyntaxError, ValueError):
        return None


def _dotted(node: ast.AST) -> str | None:
    """``a.b.C`` for a name or attribute chain, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _string(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def read_methods(node: ast.AST | None) -> tuple[str, ...] | None:
    """The verbs a ``methods=`` value spells: strings or ``HTTPMethod.X``.

    Empty when any element is something else (a constant from another
    module): the route then serves verbs this cannot read, and none is
    published rather than some of them.
    """
    if not isinstance(node, ast.List | ast.Tuple | ast.Set):
        return ()
    verbs: list[str] = []
    for element in node.elts:
        text = _string(element)
        if text is None and isinstance(element, ast.Attribute):
            owner = _dotted(element.value)
            text = element.attr if owner and owner.split(".")[-1] == "HTTPMethod" else None
        if text is None:
            return ()
        verbs.append(text.upper())
    return tuple(verbs)


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _as_view_class(node: ast.AST | None) -> str | None:
    """``Items`` for ``Items.as_view("items")``, else None."""
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "as_view"
    ):
        return _dotted(node.func.value)
    return None


def _bindings(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """Every value assigned to each plain name anywhere in the file."""
    out: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for name in _assigned_names(node):
                out.setdefault(name, []).append(node.value)
    return out


def _assigned_names(node: ast.Assign) -> list[str]:
    return [t.id for t in node.targets if isinstance(t, ast.Name)]


def _view_of(node: ast.AST | None, bindings: dict[str, list[ast.AST]]) -> tuple[str, bool] | None:
    """``(expression, is_function)`` for a ``view_func`` value, or None.

    A name the file binds to ``X.as_view(...)`` is class ``X``, when every
    binding of that name says so; an unbound name or attribute chain is a view
    function. A call (a wrapped view) is no answer.
    """
    direct = _as_view_class(node)
    if direct is not None:
        return direct, False
    expr = _dotted(node) if node is not None else None
    if expr is None:
        return None
    values = bindings.get(expr, []) if "." not in expr else []
    if not values:
        return expr, True
    classes = {_as_view_class(v) for v in values}
    only = classes.pop() if len(classes) == 1 else None
    return (only, False) if only is not None else None


def add_url_rules(tree: ast.Module, receivers: Callable[[str], bool]) -> Iterator[Registration]:
    """``receiver.add_url_rule(rule, endpoint, view_func, methods=...)`` calls."""
    bindings = _bindings(tree)
    for call, receiver in _method_calls(tree, "add_url_rule", receivers):
        reg = _url_rule(call, receiver, bindings)
        if reg is not None:
            yield reg


def _url_rule(
    call: ast.Call, receiver: str, bindings: dict[str, list[ast.AST]]
) -> Registration | None:
    args = call.args
    path = _string(args[0] if args else _keyword(call, "rule"))
    view = _view_of(args[2] if len(args) > 2 else _keyword(call, "view_func"), bindings)
    if path is None or view is None:
        return None
    methods_node = _keyword(call, "methods")
    return Registration(
        receiver=receiver,
        path=path,
        line=call.lineno,
        view=view[0],
        methods=None if methods_node is None else read_methods(methods_node),
        function=view[1],
    )


def _method_calls(
    tree: ast.Module, method: str, receivers: Callable[[str], bool]
) -> Iterator[tuple[ast.Call, str]]:
    """``(call, receiver)`` for each ``receiver.method(...)`` on a *receivers* name."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        if node.func.attr == method and isinstance(owner, ast.Name) and receivers(owner.id):
            yield node, owner.id


def restful_apis(
    tree: ast.Module, imports: dict[str, str | None], mount: Callable[[str], str | None]
) -> dict[str, str]:
    """``api -> prefix`` for each ``api = Api(app_or_bp, prefix=...)`` binding.

    *mount* gives the prefix an app or blueprint name serves its routes at, or
    None when the name is not one or its mount is unknown; such an ``Api`` is
    left out, as is one whose ``prefix=`` this cannot read or that the file
    binds more than once.
    """
    out: dict[str, str] = {}
    seen: set[str] = set()
    for name, values in _bindings(tree).items():
        for value in values:
            if not isinstance(value, ast.Call) or not _is_api_call(value, imports):
                continue
            prefix = _api_prefix(value, mount)
            if name in seen or prefix is None:
                out.pop(name, None)
            else:
                out[name] = prefix
            seen.add(name)
    return out


def _is_api_call(node: ast.Call, imports: dict[str, str | None]) -> bool:
    expr = _dotted(node.func)
    if expr is None or expr.split(".")[-1] != "Api":
        return False
    head = expr.partition(".")[0]
    target = imports.get(head)
    return target is not None and target.split(".")[0] in _API_MODULES


def _api_prefix(call: ast.Call, mount: Callable[[str], str | None]) -> str | None:
    prefix_node = _keyword(call, "prefix")
    own = "" if prefix_node is None else _string(prefix_node)
    # `url_part_order` reorders blueprint, prefix and path; only the default is read.
    if own is None or _keyword(call, "url_part_order") is not None:
        return None
    app = call.args[0] if call.args else _keyword(call, "app")
    if app is None:
        return own
    name = _dotted(app)
    base = mount(name) if name and "." not in name else None
    return None if base is None else _join(base, own)


def _join(prefix: str, path: str) -> str:
    if not prefix:
        return path
    return "/" + prefix.strip("/") + "/" + path.lstrip("/")


def add_resources(tree: ast.Module, apis: dict[str, str]) -> Iterator[Registration]:
    """``api.add_resource(View, "/a", "/b")``: one registration per URL."""
    for call, receiver in _method_calls(tree, "add_resource", apis.__contains__):
        view = _dotted(call.args[0]) if call.args else None
        if view is None:
            continue
        # Extra keywords reach Flask's add_url_rule, `methods=` among them.
        methods_node = _keyword(call, "methods")
        methods = None if methods_node is None else read_methods(methods_node)
        for path in filter(None, map(_string, call.args[1:])):
            yield Registration(
                receiver=receiver,
                path=path,
                line=call.lineno,
                view=view,
                methods=methods,
                api_prefix=apis[receiver],
            )


def decorated_classes(tree: ast.Module) -> dict[int, ast.ClassDef]:
    """Each class's decorator lines -> the class, for a route decorator on a class."""
    out: dict[int, ast.ClassDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for deco in node.decorator_list:
                out[deco.lineno] = node
    return out


def decorator_methods(cls: ast.ClassDef, line: int) -> tuple[str, ...] | None:
    """``methods=`` of the route decorator on *line* above *cls*; None when absent."""
    for deco in cls.decorator_list:
        if deco.lineno == line and isinstance(deco, ast.Call):
            node = _keyword(deco, "methods")
            return None if node is None else read_methods(node)
    return None


def imports_of(tree: ast.Module, rel_path: str) -> dict[str, str | None]:
    """Local name -> the dotted name it imports; None for a name imported two ways."""
    package = posixpath.dirname(rel_path).split("/") if "/" in rel_path else []
    out: dict[str, str | None] = {}
    for node in ast.walk(tree):
        for local, dotted in _imported(node, package):
            out[local] = dotted if out.get(local, dotted) == dotted else None
    return out


def _imported(node: ast.AST, package: list[str]) -> Iterator[tuple[str, str]]:
    """``(local name, dotted target)`` for each name an import statement binds."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            head = alias.name.split(".")[0]
            yield (alias.asname, alias.name) if alias.asname else (head, head)
    elif isinstance(node, ast.ImportFrom):
        module = _absolute(node, package)
        for alias in node.names:
            if alias.name != "*":
                yield alias.asname or alias.name, f"{module}.{alias.name}" if module else alias.name


def _absolute(node: ast.ImportFrom, package: list[str]) -> str:
    if not node.level:
        return node.module or ""
    keep = len(package) - (node.level - 1)
    base = package[:keep] if keep >= 0 else []
    return ".".join([*base, *([node.module] if node.module else [])])


# ---------------------------------------------------------------------------
# Resolving a view class through the repository
# ---------------------------------------------------------------------------


@dataclass
class _Module:
    classes: dict[str, ast.ClassDef]
    imports: dict[str, str | None]
    #: Names an assignment or a parameter binds somewhere in the file: what
    #: such a name holds at the registration is not the import or the class.
    rebound: frozenset[str]


def _rebound(tree: ast.Module) -> frozenset[str]:
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            out.add(node.id)
        elif isinstance(node, ast.arg):
            out.add(node.arg)
    return frozenset(out)


#: A class in the walk: ``("repo", file, name)`` or ``("base", dotted)``.
_Node = tuple[str, ...]


@dataclass
class ClassViews:
    """Class-based views resolved through *index*, files read under *root*.

    One per extraction pass: modules and walks are cached.
    """

    index: RepoIndex
    root: Path | None
    current: tuple[str, str] = ("", "")
    _modules: dict[str, _Module | None] = field(default_factory=dict)
    _mros: dict[_Node, list[_Node] | None] = field(default_factory=dict)

    def handlers(self, file_path: str, expr: str) -> _View | None:
        """The view class *expr* names from *file_path*, or None."""
        node = self._resolve(file_path, expr)
        if node is None or node[0] != "repo":
            return None
        mro = self._mro(node, 0)
        if mro is None:
            return None
        kinds = [_FRAMEWORK_BASES.get(n[1]) for n in mro if n[0] == "base"]
        if "verb" in kinds:
            kind = "verb"
        elif "dispatch" in kinds:
            kind = "dispatch"
        else:
            return None
        cls = self._class_symbol(node)
        if cls is None:
            return None
        return _View(self, cls, mro, kind)

    # -- modules --------------------------------------------------------------

    def module(self, file_path: str) -> _Module | None:
        if file_path not in self._modules:
            self._modules[file_path] = self._read_module(file_path)
        return self._modules[file_path]

    def _read_module(self, file_path: str) -> _Module | None:
        if file_path == self.current[0]:
            text: str | None = self.current[1]
        elif self.root is not None:
            try:
                text = (self.root / file_path).read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = None
        else:
            text = None
        tree = parse(text) if text is not None else None
        if tree is None:
            return None
        classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
        return _Module(classes, imports_of(tree, file_path), _rebound(tree))

    # -- names ----------------------------------------------------------------

    def _resolve(self, file_path: str, expr: str) -> _Node | None:
        """The class *expr* names in *file_path*: in the file, imported, or a base."""
        module = self.module(file_path)
        if module is None:
            return None
        head, _, rest = expr.partition(".")
        if head in module.rebound:
            return None
        if not rest and head in module.classes:
            return ("repo", file_path, head)
        target = module.imports.get(head)
        if target is None:
            return ("base", _OBJECT) if expr == _OBJECT else None
        dotted = f"{target}.{rest}" if rest else target
        if dotted in _FRAMEWORK_BASES:
            return ("base", dotted)
        return self._repo_class(dotted)

    def _repo_class(self, dotted: str) -> _Node | None:
        name = dotted.rsplit(".", 1)[-1]
        found = [
            s
            for s in self.index.symbols_named(name)
            if s.kind == "class" and _same_name(s.qualified_name, dotted)
        ]
        if len(found) != 1:
            return None
        module = self.module(found[0].file_path)
        if module is None or name not in module.classes:
            return None
        return ("repo", found[0].file_path, name)

    def function(self, file_path: str, expr: str) -> IndexedSymbol | None:
        """The repo function a ``view_func`` name means: defined in the file, or
        imported from a module the index holds; None rather than a guess."""
        module = self.module(file_path)
        if module is None:
            return None
        head, _, rest = expr.partition(".")
        if head in module.rebound:
            return None
        target = module.imports.get(head)
        if target is not None:
            return self._imported_function(f"{target}.{rest}" if rest else target)
        local = (
            [] if rest else [s for s in self.index.symbols_for_file(file_path) if s.name == expr]
        )
        return local[0] if len(local) == 1 and local[0].kind == "function" else None

    def _imported_function(self, dotted: str) -> IndexedSymbol | None:
        found = [
            s
            for s in self.index.symbols_named(dotted.rsplit(".", 1)[-1])
            if s.kind == "function" and _same_name(s.qualified_name, dotted)
        ]
        return found[0] if len(found) == 1 else None

    def _class_symbol(self, node: _Node) -> IndexedSymbol | None:
        return self._member(node[1], node[2], None)

    def _member(self, file_path: str, cls: str, name: str | None) -> IndexedSymbol | None:
        """The indexed class *cls* (``name`` None) or its method *name*, or None."""
        tail = cls if name is None else f"{cls}.{name}"
        kinds = ("class",) if name is None else ("method", "function")
        found = [
            s
            for s in self.index.symbols_for_file(file_path)
            if s.name == (name or cls)
            and s.kind in kinds
            and (s.qualified_name == tail or s.qualified_name.endswith("." + tail))
        ]
        return found[0] if len(found) == 1 else None

    # -- method resolution order ---------------------------------------------

    def _mro(self, node: _Node, depth: int) -> list[_Node] | None:
        if node[0] == "base":
            return [node]
        if node in self._mros:
            return self._mros[node]
        self._mros[node] = None  # a cycle reads as unresolvable
        if depth > _MAX_DEPTH:
            return None
        bases = self._bases(node)
        seqs = [self._mro(b, depth + 1) for b in bases or ()]
        known = [s for s in seqs if s is not None]
        if bases is not None and len(known) == len(seqs):
            merged = _c3([*known, list(bases)])
            self._mros[node] = None if merged is None else [node, *merged]
        return self._mros[node]

    def _bases(self, node: _Node) -> list[_Node] | None:
        module = self.module(node[1])
        cls = module.classes.get(node[2]) if module is not None else None
        if cls is None:
            return None
        out: list[_Node] = []
        for base in cls.bases:
            expr = _dotted(base)
            resolved = self._resolve(node[1], expr) if expr else None
            if resolved is None:
                return None
            out.append(resolved)
        return out or [("base", _OBJECT)]

    def binding(self, node: _Node, name: str) -> str | None:
        """How the class body binds *name* last: ``def``, ``assign`` or None."""
        module = self.module(node[1])
        cls = module.classes.get(node[2]) if module is not None else None
        found: str | None = None
        for stmt in cls.body if cls is not None else ():
            if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef) and stmt.name == name:
                found = "def"
            elif name in _assigned(stmt):
                found = "assign"
        return found

    def methods_attr(self, node: _Node) -> tuple[str, ...] | None:
        """A class-level ``methods = [...]``: the verbs, ``()`` unreadable, None absent."""
        module = self.module(node[1])
        cls = module.classes.get(node[2]) if module is not None else None
        for stmt in cls.body if cls is not None else ():
            value: ast.expr | None
            if isinstance(stmt, ast.Assign):
                targets, value = stmt.targets, stmt.value
            elif isinstance(stmt, ast.AnnAssign):
                targets, value = [stmt.target], stmt.value
            else:
                continue
            if any(isinstance(t, ast.Name) and t.id == "methods" for t in targets):
                return read_methods(value)
        return None


def _assigned(stmt: ast.stmt) -> list[str]:
    if isinstance(stmt, ast.Assign):
        return [t.id for t in stmt.targets if isinstance(t, ast.Name)]
    if isinstance(stmt, ast.AnnAssign | ast.AugAssign) and isinstance(stmt.target, ast.Name):
        return [stmt.target.id]
    return []


def _same_name(qualified: str, dotted: str) -> bool:
    """Whether a stored qualified name and an import's dotted name are one class,
    allowing for a source root one of them leaves out (``src``)."""
    return (
        qualified == dotted or qualified.endswith("." + dotted) or dotted.endswith("." + qualified)
    )


def _c3(seqs: list[list[_Node]]) -> list[_Node] | None:
    """Python's C3 merge; None when the bases admit no consistent order."""
    seqs = [list(s) for s in seqs if s]
    out: list[_Node] = []
    while seqs:
        head = next((s[0] for s in seqs if not any(s[0] in other[1:] for other in seqs)), None)
        if head is None:
            return None
        out.append(head)
        seqs = [s[1:] if s[0] == head else s for s in seqs]
        seqs = [s for s in seqs if s]
    return out


@dataclass
class _View:
    views: ClassViews
    cls: IndexedSymbol
    order: list[_Node]
    #: ``verb``: MethodView-style; ``dispatch``: a plain ``View``.
    kind: str

    def verbs(self) -> tuple[str, ...]:
        """The verbs Flask serves the view at when the registration names none."""
        repo = [n for n in self.order if n[0] == "repo"]
        for node in repo:
            declared = self.views.methods_attr(node)
            if declared is not None:
                # The view's own attribute is exact; an inherited one is merged
                # by Flask with what subclasses define, which this does not redo.
                return declared if node == self.order[0] else ()
        if self.kind == "dispatch":
            return ("GET",)
        return tuple(v for v in _VERB_ORDER if any(self.views.binding(n, v.lower()) for n in repo))

    def handler(self, verb: str) -> Handler | None:
        """The method serving *verb*, or None when this cannot name it."""
        found = self._first("dispatch_request", stop_at_base=True)
        if found is None and self.kind == "verb" and verb in HTTP_METHODS:
            found = self._first(verb.lower(), stop_at_base=False)
        if found is None or found[1] != "def":
            return None
        node, _, name = found
        sym = self.views._member(node[1], node[2], name)
        return Handler(sym.symbol_id, f"{node[2]}.{name}") if sym is not None else None

    def _first(self, name: str, *, stop_at_base: bool) -> tuple[_Node, str, str] | None:
        """The first class in the order binding *name*, and how. With
        *stop_at_base*, a Flask view base ends the search: its own
        ``dispatch_request`` is the one that dispatches by verb."""
        for node in self.order:
            if node[0] == "base":
                if stop_at_base and _FRAMEWORK_BASES.get(node[1]):
                    return None
                continue
            how = self.views.binding(node, name)
            if how is not None:
                return node, how, name
        return None


# ---------------------------------------------------------------------------
# Contracts
# ---------------------------------------------------------------------------


class ClassViewRoutes:
    """One file's routes registered by call or on a class, as provider contracts.

    The file is parsed only when it holds one of the spellings. A class view's
    route binds the method :class:`ClassViews` names (the contract's symbol is
    set here, so no line lookup runs); a class it cannot resolve, without an
    index or through a refusal, publishes no route.
    """

    _TOKENS = ("add_url_rule", "add_resource", "MethodView", "Resource", "View")

    def __init__(self, ctx: ScanContext, mount: Callable[[str], str | None]) -> None:
        self._ctx = ctx
        self._mount = mount
        self._tree = parse(ctx.content) if ctx.has_any(self._TOKENS) else None
        self._decorated = decorated_classes(self._tree) if self._tree is not None else {}
        self._views = (
            ClassViews(ctx.index, ctx.repo_root, (ctx.rel_path, ctx.content))
            if ctx.index is not None and self._tree is not None
            else None
        )

    def on_class(self, line: int) -> bool:
        """Whether the route decorator on *line* sits on a view class this resolves.

        One it cannot resolve keeps the decorator's own reading, as before.
        """
        cls = self._decorated.get(line)
        if cls is None:
            return False
        view = self._view(cls.name)
        if view is None:
            return False
        methods = decorator_methods(cls, line)
        # A class this reads no verb for keeps the decorator's row too.
        return bool(methods if methods is not None else view.verbs())

    def contracts(self) -> list[Contract]:
        out: list[Contract] = []
        for reg in self._registrations():
            out.extend(self._route(reg))
        return out

    def _registrations(self) -> Iterator[Registration]:
        tree = self._tree
        if tree is None:
            return
        yield from add_url_rules(tree, lambda name: self._mount(name) is not None)
        imports = imports_of(tree, self._ctx.rel_path)
        yield from add_resources(tree, restful_apis(tree, imports, self._mount))
        if self._decorated:
            for route in flask_routes(self._ctx.content):
                line = line_at(self._ctx.content, route.offset)
                cls = self._decorated.get(line)
                if route.handler is None and cls is not None and self.on_class(line):
                    yield Registration(
                        receiver=route.receiver,
                        path=route.path or "",
                        line=line,
                        view=cls.name,
                        methods=decorator_methods(cls, line),
                    )

    def _view(self, expr: str) -> _View | None:
        return self._views.handlers(self._ctx.rel_path, expr) if self._views else None

    def _route(self, reg: Registration) -> list[Contract]:
        base = reg.api_prefix if reg.api_prefix is not None else self._mount(reg.receiver)
        if base is None:
            return []
        path = compose_prefix(base, flask_path(reg.path))
        if reg.function:
            # Resolved here, never by the line lookup, which would take the
            # function registering the route (or the next one down).
            fn = self._views.function(self._ctx.rel_path, reg.view) if self._views else None
            if fn is None:
                return []
            verbs = reg.methods if reg.methods is not None else ("GET",)
            handler = Handler(fn.symbol_id, fn.name)
            return self._build(reg, path, verbs, lambda _verb: handler)
        view = self._view(reg.view)
        if view is None:
            return []
        verbs = reg.methods if reg.methods is not None else view.verbs()
        return self._build(reg, path, verbs, view.handler)

    def _build(
        self,
        reg: Registration,
        path: str,
        verbs: tuple[str, ...],
        handler_of: Callable[[str], Handler | None],
    ) -> list[Contract]:
        out: list[Contract] = []
        for verb in dict.fromkeys(verbs):
            if verb not in HTTP_METHODS:
                continue
            handler = handler_of(verb)
            if handler is None:
                continue
            c = build_provider_contract(
                self._ctx,
                method=verb,
                path_raw=path,
                framework="flask",
                line=reg.line,
                handler=handler.expression,
            )
            if c is not None:
                c.symbol_id = handler.symbol_id or None
                out.append(c)
        return out


__all__ = [
    "ClassViewRoutes",
    "ClassViews",
    "Handler",
    "Registration",
    "add_resources",
    "add_url_rules",
    "decorated_classes",
    "decorator_methods",
    "imports_of",
    "parse",
    "read_methods",
    "restful_apis",
]
