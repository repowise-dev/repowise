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
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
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
    from .flask_bindings import Bindings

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
#: flask-restful's and flask-restx's ``Api``, which a repo class may extend.
_API_BASES = frozenset({"flask_restful.Api", "flask_restx.Api", "flask_restx.api.Api"})
#: Every outside class a Flask view or ``Api`` may extend, none with bases the
#: walk reads.
_FLASK_LIBRARY: dict[str, tuple[str, ...]] = dict.fromkeys((*_FRAMEWORK_BASES, *_API_BASES), ())
#: ``Api`` methods that place a route: a subclass overriding one serves its
#: routes where this cannot read, so it is no ``Api`` here.
_API_PLACING = frozenset(
    {"add_resource", "add_namespace", "ns_urls", "_complete_url", "_register_view", "url_for"}
)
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


def add_url_rules(
    tree: ast.Module,
    receivers: Callable[[str], bool],
    bindings: dict[str, list[ast.AST]] | None = None,
) -> Iterator[Registration]:
    """``receiver.add_url_rule(rule, endpoint, view_func, methods=...)`` calls."""
    bindings = _bindings(tree) if bindings is None else bindings
    loops = _loop_values(tree)
    for call, receiver in _method_calls(tree, "add_url_rule", receivers):
        yield from _url_rule(call, receiver, bindings, loops.get(id(call)))


#: A ``for`` loop's variable and the strings it takes, in order.
_Loop = tuple[str, tuple[str, ...]]


def _loop_values(tree: ast.Module) -> dict[int, _Loop]:
    """Each call inside a ``for name in <strings>:`` loop -> the loop.

    The strings are a literal list or tuple, or, for a loop at module level, a
    name the module binds once to one (``data = ["rated", "hot"]``). The
    innermost such loop wins.
    """
    module_level = {id(n) for n in tree.body}
    top = _module_values(tree)
    out: dict[int, _Loop] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.For) and isinstance(node.target, ast.Name):
            strings = _loop_strings(node, top if id(node) in module_level else {})
            # The loop's own body: its `else` runs once, with the last value.
            body = [n for stmt in node.body for n in ast.walk(stmt)] if strings else []
            calls = [n for n in body if isinstance(n, ast.Call)]
            out.update((id(call), (node.target.id, strings or ())) for call in calls)
    return out


def _module_values(tree: ast.Module) -> dict[str, list[ast.AST]]:
    """Every value a module-level assignment binds to each plain name."""
    top: dict[str, list[ast.AST]] = {}
    for stmt in [s for s in tree.body if isinstance(s, ast.Assign)]:
        for name in _assigned_names(stmt):
            top.setdefault(name, []).append(stmt.value)
    return top


def _loop_strings(loop: ast.For, top: dict[str, list[ast.AST]]) -> tuple[str, ...] | None:
    """The strings *loop* walks: its literal, or the one value *top* binds its name to."""
    source: ast.AST | None = loop.iter
    if isinstance(source, ast.Name):
        values = top.get(source.id, [])
        source = values[0] if len(values) == 1 else None
    return _strings(source)


def _strings(node: ast.AST | None) -> tuple[str, ...] | None:
    if not isinstance(node, ast.List | ast.Tuple):
        return None
    out = [s for s in map(_string, node.elts) if s is not None]
    return tuple(out) if out and len(out) == len(node.elts) else None


def _is_name(node: ast.AST | None, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _rule_paths(node: ast.AST | None, loop: _Loop | None) -> tuple[str, ...]:
    """The paths a rule argument spells: a literal, or, in a loop, a template
    over the loop variable (``'/{}/x'.format(d)``, ``f"/{d}/x"``)."""
    text = _string(node)
    if text is not None:
        return (text,)
    if loop is None:
        return ()
    var, values = loop
    template = _loop_template(node, var)
    return tuple(template.replace("\0", v) for v in values) if template is not None else ()


def _loop_template(node: ast.AST | None, var: str) -> str | None:
    """*node* as text with ``\\0`` where the loop variable goes, or None."""
    if isinstance(node, ast.JoinedStr):
        parts = [_fstring_part(value, var) for value in node.values]
        return None if any(p is None for p in parts) else "".join(p or "" for p in parts)
    fmt = _format_string(node, var)
    if fmt is None or fmt.count("{") != 1 or fmt.count("}") != 1 or "{}" not in fmt:
        return None
    return fmt.replace("{}", "\0")


def _format_string(node: ast.AST | None, var: str) -> str | None:
    """``"..."`` of ``"...".format(var)``, else None."""
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return None
    one_arg = len(node.args) == 1 and not node.keywords and _is_name(node.args[0], var)
    return _string(node.func.value) if node.func.attr == "format" and one_arg else None


def _fstring_part(value: ast.AST, var: str) -> str | None:
    """One f-string piece: its text, ``\\0`` for a bare ``{var}``, else None."""
    text = _string(value)
    if text is not None:
        return text
    if isinstance(value, ast.FormattedValue) and _is_name(value.value, var):
        return "\0" if value.conversion == -1 and value.format_spec is None else None
    return None


def _url_rule(
    call: ast.Call,
    receiver: str,
    bindings: dict[str, list[ast.AST]],
    loop: _Loop | None = None,
) -> Iterator[Registration]:
    args = call.args
    paths = _rule_paths(args[0] if args else _keyword(call, "rule"), loop)
    view = _view_of(args[2] if len(args) > 2 else _keyword(call, "view_func"), bindings)
    if view is None:
        return
    methods_node = _keyword(call, "methods")
    for path in paths:
        yield Registration(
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
    tree: ast.Module,
    imports: dict[str, str | None],
    mount: Callable[[str], str | None],
    is_api: Callable[[str], bool] | None = None,
    bindings: dict[str, list[ast.AST]] | None = None,
) -> dict[str, str]:
    """``api -> prefix`` for each ``api = Api(app_or_bp, prefix=...)`` binding.

    *mount* gives the prefix an app or blueprint name serves its routes at, or
    None when the name is not one or its mount is unknown; such an ``Api`` is
    left out, as is one whose ``prefix=`` this cannot read or that the file
    binds more than once. *is_api* says whether another constructor, as
    written, builds an ``Api`` (a repo subclass).
    """
    out: dict[str, str] = {}
    seen: set[str] = set()
    for name, values in (_bindings(tree) if bindings is None else bindings).items():
        for value in values:
            if not isinstance(value, ast.Call) or not (
                _is_api_call(value, imports) or _builds_api(value, is_api)
            ):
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


def _builds_api(node: ast.Call, is_api: Callable[[str], bool] | None) -> bool:
    """Whether *node* builds an ``Api`` from a repo class. Only a constructor
    named like one is followed (the ceiling :mod:`.flask_bindings` states)."""
    expr = _dotted(node.func)
    last = expr.rsplit(".", 1)[-1] if expr is not None else ""
    return is_api is not None and ("Api" in last or "API" in last) and is_api(expr or "")


def api_ctors(bindings: dict[str, list[ast.AST]]) -> dict[str, str]:
    """``name -> constructor`` for each name the file binds once, to a call."""
    out: dict[str, str] = {}
    for name, values in bindings.items():
        expr = _dotted(values[0].func) if isinstance(values[0], ast.Call) else None
        if len(values) == 1 and expr is not None:
            out[name] = expr
    return out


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


_Function = ast.FunctionDef | ast.AsyncFunctionDef
#: Where an ``Api`` or restx namespace receiver serves its routes, given the
#: function the call sits in (None at module level); None when it is neither.
ApiBase = Callable[[str, "_Function | None"], "str | None"]
#: The rewrites a forwarding method on an ``Api`` applies to each URL (a
#: prefix put before it), or None when the method is not one this reads.
Forwards = Callable[[str, str], "tuple[str, ...] | None"]


def add_resources(
    tree: ast.Module, apis: dict[str, str] | ApiBase, forwards: Forwards | None = None
) -> Iterator[Registration]:
    """``api.add_resource(View, "/a", "/b")``: one registration per URL.

    A method of the ``Api``'s own class that hands its arguments on to
    ``add_resource`` (*forwards*) registers the same way, each URL rewritten
    as the method does.
    """
    base = (lambda name, _fn: apis.get(name)) if isinstance(apis, dict) else apis
    for call, receiver, method, fn in _scoped_calls(tree):
        if method == "add_resource":
            rewrites: tuple[str, ...] | None = ("",)
        else:
            rewrites = forwards(receiver, method) if forwards is not None else None
        prefix = base(receiver, fn) if rewrites is not None else None
        if prefix is not None:
            yield from _resource_registrations(call, receiver, prefix, rewrites or ())


def _resource_registrations(
    call: ast.Call, receiver: str, prefix: str, rewrites: tuple[str, ...]
) -> Iterator[Registration]:
    """One registration per URL of an ``add_resource``-shaped call, per rewrite."""
    view = _dotted(call.args[0]) if call.args else None
    if view is None:
        return
    # Extra keywords reach Flask's add_url_rule, `methods=` among them.
    methods_node = _keyword(call, "methods")
    methods = None if methods_node is None else read_methods(methods_node)
    for path in filter(None, map(_string, call.args[1:])):
        for rewrite in rewrites:
            yield Registration(
                receiver=receiver,
                path=rewrite + path,
                line=call.lineno,
                view=view,
                methods=methods,
                api_prefix=prefix,
            )


def _scoped_calls(
    node: ast.AST, fn: _Function | None = None
) -> Iterator[tuple[ast.Call, str, str, _Function | None]]:
    """``(call, receiver, method, enclosing function)`` for each ``name.method(...)``."""
    for child in ast.iter_child_nodes(node):
        inner = child if isinstance(child, _Function) else fn
        if (
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and isinstance(child.func.value, ast.Name)
        ):
            yield child, child.func.value.id, child.func.attr, fn
        yield from _scoped_calls(child, inner)


def params(fn: _Function) -> list[str]:
    """*fn*'s parameter names, positional first."""
    a = fn.args
    named = [*a.posonlyargs, *a.args, *a.kwonlyargs]
    rest = [x for x in (a.vararg, a.kwarg) if x is not None]
    return [p.arg for p in (*named, *rest)]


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
    #: Module-level functions, for the URL rewrite a forwarding ``Api`` method calls.
    functions: dict[str, _Function] = field(default_factory=dict)
    #: Names the module's own statements bind (an assignment, a loop
    #: variable): such a name may not be its import or its ``def``.
    assigned: frozenset[str] = frozenset()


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


# One pass reads every view and Api file, and each imports the same few base
# modules: parsed once per text, not once per importing file. Keyed by the text
# itself, so an edited file is parsed again; the bound keeps a large repo's
# busiest bases, not every file it ever read.
@lru_cache(maxsize=128)
def _module_of(file_path: str, text: str) -> _Module | None:
    tree = parse(text)
    if tree is None:
        return None
    classes = {n.name: n for n in tree.body if isinstance(n, ast.ClassDef)}
    functions = {n.name: n for n in tree.body if isinstance(n, _Function)}
    assigned = _module_assigned(tree)
    return _Module(classes, imports_of(tree, file_path), _rebound(tree), functions, assigned)


def _module_assigned(tree: ast.Module) -> frozenset[str]:
    """Names the module's own statements store, under ``if`` or ``try`` too,
    with a ``def`` or ``class`` there (not inside a function or class body)."""
    out: set[str] = set()
    top = set(map(id, tree.body))
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            if id(node) not in top:
                out.add(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            out.add(node.id)
        stack.extend(ast.iter_child_nodes(node))
    return frozenset(out)


@dataclass
class ClassViews:
    """Class-based views resolved through *index*, files read under *root*.

    One per extraction pass: modules and walks are cached.
    """

    index: RepoIndex
    root: Path | None
    current: tuple[str, str] = ("", "")
    #: Classes outside the repository a view may extend, by the dotted name a
    #: module imports them under, with their own bases (the same names, in
    #: order); any other outside class ends the walk. *aliases* maps another
    #: importable spelling of one onto it.
    library: Mapping[str, tuple[str, ...]] = field(default_factory=lambda: _FLASK_LIBRARY)
    aliases: Mapping[str, str] = field(default_factory=dict)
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
        cls = self.class_symbol(node)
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
        return _module_of(file_path, text) if text is not None else None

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
        dotted = self.aliases.get(dotted, dotted)
        if dotted in self.library:
            return ("base", dotted)
        return self._repo_class(dotted)

    def resolve(self, file_path: str, expr: str) -> tuple[_Node, list[_Node]] | None:
        """The class *expr* names from *file_path* (a repo class or a
        :attr:`library` one) and its method resolution order, or None when
        either cannot be read."""
        node = self._resolve(file_path, expr)
        mro = self._mro(node, 0) if node is not None else None
        return (node, mro) if node is not None and mro is not None else None

    # -- Api classes ----------------------------------------------------------

    def api_class(self, file_path: str, expr: str) -> list[_Node] | None:
        """The repo classes an ``Api`` built as *expr* in *file_path* runs through
        (``[]`` for flask-restful's or flask-restx's own), or None when *expr*
        builds no ``Api`` this reads: one placing routes itself is refused."""
        node = self._resolve(file_path, expr)
        if node is None:
            return None
        if node[0] == "base":
            return [] if node[1] in _API_BASES else None
        mro = self._mro(node, 0)
        if mro is None or not any(n[0] == "base" and n[1] in _API_BASES for n in mro):
            return None
        repo = [n for n in mro if n[0] == "repo"]
        if any(self.binding(n, m) for n in repo for m in _API_PLACING):
            return None
        # A constructor that fixes its own prefix serves where the call site
        # does not say.
        inits = [self.method_def(n, m) for n in repo for m in ("__init__", "init_app")]
        if any(fn is not None and _sets_prefix(fn) for fn in inits):
            return None
        return repo

    def forwards(self, classes: list[_Node], method: str) -> tuple[str, ...] | None:
        """The prefixes *method* of an ``Api`` class puts before each URL it hands
        on to ``add_resource``, or None when it is not such a method.

        Read: ``def m(self, resource, *urls, **kwargs)`` whose body is, at most,
        ``urls = [rule(url) for url in urls]`` then
        ``return self.add_resource(resource, *urls, **kwargs)``, where ``rule`` is
        a repo function every branch of which returns its argument with a
        constant before it. Each such constant is one prefix: a rule that
        prefixes by configuration (``if MULTI_ORG: return "/<org>" + rule``)
        serves either path, and both are published.
        """
        node = next((n for n in classes if self.binding(n, method)), None)
        fn = self.method_def(node, method) if node is not None else None
        shape = _forwarder(fn) if fn is not None else None
        if node is None or shape is None:
            return None
        return ("",) if shape == "" else self._rule_prefixes(node[1], shape)

    def method_def(self, node: _Node, name: str) -> _Function | None:
        """The class's own ``def name``, when its body binds *name* last that way."""
        if self.binding(node, name) != "def":
            return None
        module = self.module(node[1])
        cls = module.classes.get(node[2]) if module is not None else None
        body = cls.body if cls is not None else []
        return next(
            (s for s in reversed(body) if isinstance(s, _Function) and s.name == name), None
        )

    def _rule_prefixes(self, file_path: str, rule: str) -> tuple[str, ...] | None:
        module = self.module(file_path)
        if module is None or rule in module.rebound:
            return None
        fn: _Function | None = module.functions.get(rule)
        if fn is None and rule in module.imports:
            fn = self._imported_def(file_path, rule)
        return _prefixes(fn) if fn is not None else None

    def _imported_def(self, file_path: str, name: str) -> _Function | None:
        sym = self.function(file_path, name)
        other = self.module(sym.file_path) if sym is not None else None
        return other.functions.get(sym.name) if other is not None and sym is not None else None

    def _repo_class(self, dotted: str) -> _Node | None:
        name = dotted.rsplit(".", 1)[-1]
        candidates = [s for s in self.index.symbols_named(name) if s.kind == "class"]
        found = [s for s in candidates if _same_name(s.qualified_name, dotted)]
        if not found:
            # A package's own module only when nothing matches as written.
            found = [s for s in candidates if _same_name(_package_name(s.qualified_name), dotted)]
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

    def class_symbol(self, node: _Node) -> IndexedSymbol | None:
        return self._member(node[1], node[2], None)

    def member(self, node: _Node, name: str) -> IndexedSymbol | None:
        """The indexed method *name* of repo class *node*, or None."""
        return self._member(node[1], node[2], name)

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
            bases = [("base", b) for b in self.library.get(node[1], ())]
            if not bases or depth > _MAX_DEPTH:
                return [node]
            seqs = [self._mro(b, depth + 1) for b in bases]
            known = [s for s in seqs if s is not None]
            merged = _c3([*known, bases]) if len(known) == len(seqs) else None
            return None if merged is None else [node, *merged]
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
            # `ModelViewSet[Tag]`: a generic alias is its class.
            expr = _dotted(base.value if isinstance(base, ast.Subscript) else base)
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

    def delegates(self, node: _Node, name: str) -> bool:
        """Whether the class's own *name* calls ``super().<name>(...)``
        (or ``super(Cls, self).<name>(...)``)."""
        fn = self.method_def(node, name)
        return fn is not None and _only_hands_on(fn, name)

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


def _body(fn: _Function) -> list[ast.stmt]:
    """*fn*'s statements without its docstring."""
    body = list(fn.body)
    if body and isinstance(body[0], ast.Expr) and _string(body[0].value) is not None:
        body = body[1:]
    return body


def _super_call(node: ast.AST, name: str) -> bool:
    """Whether *node* is ``super().<name>(...)`` or ``super(Cls, self).<name>(...)``."""
    func = node.func if isinstance(node, ast.Call) else None
    return (
        isinstance(func, ast.Attribute)
        and func.attr == name
        and isinstance(func.value, ast.Call)
        and _is_name(func.value.func, "super")
    )


def _sets_prefix(fn: _Function) -> bool:
    """Whether *fn* passes a ``prefix=`` other than its own ``prefix`` parameter,
    or assigns ``self.prefix``."""
    for node in ast.walk(fn):
        keyword = node if isinstance(node, ast.keyword) and node.arg == "prefix" else None
        if keyword is not None and not _is_name(keyword.value, "prefix"):
            return True
        targets = node.targets if isinstance(node, ast.Assign) else []
        if any(isinstance(t, ast.Attribute) and t.attr == "prefix" for t in targets):
            return True
    return False


def _only_hands_on(fn: _Function, name: str) -> bool:
    """Whether every way *fn* answers, outside an ``except`` handler, is
    ``return super().<name>(...)``: it adjusts arguments or translates errors,
    and the base serves the request. A nested function is not *fn*'s answer."""
    returns: list[ast.Return] = []
    pending: list[ast.AST] = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, _Function | ast.Lambda | ast.ClassDef | ast.ExceptHandler):
            continue
        if isinstance(node, ast.Return):
            returns.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return bool(returns) and all(_super_call(r.value, name) for r in returns)


def _forwarder(fn: _Function) -> str | None:
    """How a method hands its URLs to ``add_resource``: ``""`` unchanged, the
    name of the function each passes through, or None when it is not that shape."""
    a = fn.args
    if not _resource_signature(a) or a.vararg is None or a.kwarg is None:
        return None
    urls = a.vararg.arg
    body = _body(fn)
    rule = ""
    if len(body) == 2:
        mapped = _mapped_urls(body[0], urls)
        if mapped is None:
            return None
        rule, urls = mapped
        body = body[1:]
    names = (a.args[0].arg, a.args[1].arg, urls, a.kwarg.arg)
    ok = (
        len(body) == 1
        and isinstance(body[0], ast.Return | ast.Expr)
        and _hands_on(body[0].value, *names)
    )
    return rule if ok else None


def _resource_signature(a: ast.arguments) -> bool:
    """``(self, resource, *urls, **kwargs)``: nothing else."""
    plain = len(a.args) == 2 and not a.kwonlyargs and not a.posonlyargs
    return plain and a.vararg is not None and a.kwarg is not None


def _hands_on(call: ast.AST | None, self_: str, resource: str, urls: str, kwargs: str) -> bool:
    """Whether *call* is ``self.add_resource(resource, *urls, **kwargs)``."""
    if not isinstance(call, ast.Call) or _dotted(call.func) != f"{self_}.add_resource":
        return False
    args, kws = call.args, call.keywords
    return (
        len(args) == 2
        and _is_name(args[0], resource)
        and isinstance(args[1], ast.Starred)
        and _is_name(args[1].value, urls)
        and len(kws) == 1
        and kws[0].arg is None
        and _is_name(kws[0].value, kwargs)
    )


def _mapped_urls(stmt: ast.stmt, urls: str) -> tuple[str, str] | None:
    """``(rule, name)`` for ``name = [rule(u) for u in urls]``, else None."""
    if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
        return None
    target, comp = stmt.targets[0], stmt.value
    if not isinstance(target, ast.Name) or not isinstance(comp, ast.ListComp | ast.GeneratorExp):
        return None
    rule = _mapped_rule(comp, urls)
    return (rule, target.id) if rule is not None else None


def _mapped_rule(comp: ast.ListComp | ast.GeneratorExp, urls: str) -> str | None:
    """``rule`` for ``[rule(u) for u in urls]`` (one plain generator), else None."""
    if len(comp.generators) != 1:
        return None
    gen, elt = comp.generators[0], comp.elt
    plain = not gen.ifs and not gen.is_async and _is_name(gen.iter, urls)
    if not plain or not isinstance(gen.target, ast.Name):
        return None
    return _one_arg_call(elt, gen.target.id)


def _one_arg_call(node: ast.AST, arg: str) -> str | None:
    """``f`` for ``f(arg)``, else None."""
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.keywords:
        return None
    return node.func.id if len(node.args) == 1 and _is_name(node.args[0], arg) else None


def _prefixes(fn: _Function) -> tuple[str, ...] | None:
    """The constants a one-argument rewrite puts before its argument on each
    branch (``""`` where it returns the argument), or None when any branch
    does something else or the function can end without a return."""
    a = fn.args
    if len(a.args) != 1 or a.vararg or a.kwarg or a.kwonlyargs or a.posonlyargs:
        return None
    found: list[str] = []
    if not _branches(_body(fn), a.args[0].arg, found):
        return None
    return tuple(dict.fromkeys(found))


def _branches(body: list[ast.stmt], arg: str, found: list[str]) -> bool:
    """Read *body*'s returns into *found*; True when every path returns one.

    Only ``if`` and ``return`` are read: any other statement (an assignment
    that rewrites the argument before a later return) refuses the function.
    """
    return _ends(body, arg, found) is True


def _ends(body: list[ast.stmt], arg: str, found: list[str]) -> bool | None:
    """True: *body* always returns; False: it can fall through; None: unreadable."""
    for stmt in body:
        if isinstance(stmt, ast.Return):
            prefix = _prefixed(stmt.value, arg)
            if prefix is None:
                return None
            found.append(prefix)
            return True
        if not isinstance(stmt, ast.If):
            return None
        # The test is configuration this does not evaluate: both branches count.
        ends = _ends(stmt.body, arg, found)
        other = _ends(stmt.orelse, arg, found) if stmt.orelse else False
        if ends is None or other is None:
            return None
        if ends and other:
            return True
    return False


def _prefixed(node: ast.AST | None, arg: str) -> str | None:
    """The constant before *arg* in *node* (``arg``, ``"c" + arg``,
    ``"c{}".format(arg)``, ``f"c{arg}"``), or None."""
    if _is_name(node, arg):
        return ""
    if isinstance(node, ast.BinOp):
        added = isinstance(node.op, ast.Add) and _is_name(node.right, arg)
        return _string(node.left) if added else None
    template = _loop_template(node, arg)
    one_tail = template is not None and template.endswith("\0") and template.count("\0") == 1
    return template[:-1] if one_tail and template is not None else None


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


def _package_name(qualified: str) -> str:
    """``pkg.C`` for a class stored as ``pkg.__init__.C``: how it is imported."""
    return qualified.replace(".__init__.", ".")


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
            # An override that hands the request on to `super().dispatch_request`
            # (to drop a URL argument, to translate errors) dispatches by verb
            # through the bases, so the verb's method still serves it.
            if how == "def" and stop_at_base and self.views.delegates(node, name):
                continue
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

    _TOKENS = ("add_url_rule", "add_resource", "MethodView", "Resource", "View", "Api")

    def __init__(
        self,
        ctx: ScanContext,
        mount: Callable[[str], str | None],
        bindings: Bindings | None = None,
    ) -> None:
        self._ctx = ctx
        self._mount = mount
        self._tree = parse(ctx.content) if ctx.has_any(self._TOKENS) else None
        self._decorated = decorated_classes(self._tree) if self._tree is not None else {}
        self._views = (
            ClassViews(ctx.index, ctx.repo_root, (ctx.rel_path, ctx.content))
            if ctx.index is not None and self._tree is not None
            else None
        )
        self._bindings = bindings
        if bindings is not None and self._views is not None:
            views = self._views
            bindings.set_api_check(lambda rel, ctor: views.api_class(rel, ctor) is not None)
        self._apis: dict[str, str] = {}
        self._ctors: dict[str, str] = {}
        self._assigned: dict[str, list[ast.AST]] = {}
        if self._tree is not None:
            imports = imports_of(self._tree, ctx.rel_path)
            self._assigned = _bindings(self._tree)
            self._apis = restful_apis(
                self._tree, imports, mount, self._is_local_api, self._assigned
            )
            self._ctors = api_ctors(self._assigned)
        # By node, not name: a method or nested function sharing a module
        # function's name is not the helper its callers hand an Api to.
        self._module_functions = {
            id(n)
            for n in (self._tree.body if self._tree is not None else ())
            if isinstance(n, _Function)
        }

    def _is_local_api(self, expr: str) -> bool:
        views = self._views
        return views is not None and views.api_class(self._ctx.rel_path, expr) is not None

    def _api_base(self, name: str, fn: _Function | None = None) -> str | None:
        """Where the ``Api`` or restx namespace *name* serves, as seen from *fn*."""
        if fn is not None and name in params(fn):
            return self._handed_base(name, fn)
        if name in self._apis:
            return self._apis[name]
        served = self._bindings.name(name) if self._bindings is not None else None
        return served.prefix if served is not None and served.kind in ("api", "ns") else None

    def _handed_base(self, name: str, fn: _Function) -> str | None:
        """A helper's parameter *name*: where every call handing it an Api says."""
        if self._bindings is None or id(fn) not in self._module_functions:
            return None
        positional = [p.arg for p in (*fn.args.posonlyargs, *fn.args.args)]
        slot = str(positional.index(name)) if name in positional else name
        served = self._bindings.handed(fn.name, slot, name)
        return served.prefix if served is not None else None

    def _forwards(self, receiver: str, method: str) -> tuple[str, ...] | None:
        ctor = self._ctors.get(receiver) if receiver in self._apis else None
        views = self._views
        classes = views.api_class(self._ctx.rel_path, ctor) if views and ctor else None
        return views.forwards(classes, method) if views and classes else None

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
        yield from add_url_rules(tree, lambda name: self._mount(name) is not None, self._assigned)
        yield from add_resources(tree, self._api_base, self._forwards)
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
                        # A restx Api or Namespace places the route itself.
                        api_prefix=self._api_base(route.receiver),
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
