"""Where an app, blueprint, ``Api`` or restx ``Namespace`` bound in one file serves.

A Flask route is often registered on an object another module binds:

- ``from CTFd.admin import admin`` then ``@admin.route("/admin/x")``;
- flask-restx: ``ns = Namespace("challenges")`` in one file, ``@ns.route("")``
  on a ``Resource`` there or in a file importing ``ns``, and
  ``api.add_namespace(ns, "/challenges")`` in a third, on an
  ``api = Api(bp)`` whose blueprint carries ``url_prefix="/api/v1"``;
- flask-restful: an ``Api`` imported from the module binding it, or handed to
  a registering helper (``def initialize_routes(api): api.add_resource(...)``,
  called as ``initialize_routes(api)`` where ``api = Api(app)``).

:func:`collect` reads, per file, what each module-level binding is and how
the file mounts others: one entry per fact, keyed by the binding's identity
(``file:variable``, the key FastAPI's router mounts use), not by a bare name
two modules may share. The one exception: a blueprint no resolvable
``register_blueprint`` call names falls back to the in-file reading's
name-keyed registration, as a blueprint used in its own file always has.
:class:`Bindings` resolves a name a file uses to
the prefix its routes are served at, from those facts.

Served paths follow the frameworks: a restx route is the blueprint's
``url_prefix`` (or the ``register_blueprint`` one that replaces it), then the
``Api``'s ``prefix=``, then the namespace path (``add_namespace``'s ``path``,
else the namespace's own, ``"/" + name`` by default), then the route.

Precision over recall, every refusal stated:

- a fact two files state differently (a namespace added to two ``Api``
  objects, a helper handed two of them) or a value this cannot read (a
  ``prefix=`` or ``path=`` naming a constant) names no prefix;
- a namespace no ``add_namespace`` mounts is served nowhere this can see;
- an ``Api`` built from a class the repo defines counts only when that class
  derives from flask-restful's or flask-restx's ``Api`` and overrides none of
  the methods that place a route (checked against the index at extraction);
- an ``Api`` built without an app (``Api()`` then ``init_app``) is read as
  serving at the app root, as the in-file reading always has.

Ceilings: only module-level bindings are read, and a helper is followed one
call deep from the file binding the ``Api``.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.pyparse import parse_python

from .mounts import add_mounts, declare_mount, declared_mount

if TYPE_CHECKING:
    from ..base import ScanContext

#: Tokens a file must hold before it is parsed for bindings.
#: ``add_namespace`` is its own token: a file may mount an imported namespace on
#: an imported ``api`` and name neither class.
COLLECT_TOKENS = (
    "Blueprint",
    "Flask(",
    "Api",
    "API",
    "Namespace",
    "register_blueprint",
    "add_namespace",
)
_REST_MODULES = ("flask_restful", "flask_restx")
_KINDS = ("app", "bp", "api", "ns")
_MAX_DEPTH = 8
#: The mount key prefix every fact here is filed under.
_NS = "flask-"


class Served(NamedTuple):
    """What a name holds and the prefix its routes are served at."""

    kind: str
    prefix: str


def _key(fact: str, ident: str) -> str:
    return f"{_NS}{fact}:{ident}"


def _dotted(node: ast.AST | None) -> str | None:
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


def _keyword(call: ast.Call, name: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg == name), None)


def _literal(node: ast.AST | None, default: str) -> str | None:
    """A keyword's string value; *default* when absent, None when unreadable."""
    return default if node is None else _string(node)


class _Imports:
    """The file's imports, read once, and a name's ``file:variable`` identity."""

    def __init__(self, ctx: ScanContext) -> None:
        # Here, not at the top: the FastAPI dialect imports the Flask one.
        from .fastapi import _python_imports

        self._ctx = ctx
        self.table = _python_imports(ctx.content)

    def identity(self, expr: str) -> str | None:
        from .fastapi import _router_identity

        return _router_identity(self._ctx, expr, self.table)

    def target(self, name: str) -> str | None:
        """The dotted name *name* is imported as (``flask_restx.Namespace``)."""
        found = self.table.get(name)
        if found is None:
            return None
        module, imported = found
        return f"{module}.{imported}" if imported else module


def _ctor(call: ast.Call, imports: _Imports) -> tuple[str, str | None] | None:
    """``(kind, verify)`` for a constructor call; *verify* is the class
    expression an ``Api`` subclass must be checked through, else None."""
    expr = _dotted(call.func)
    if expr is None:
        return None
    head, _, rest = expr.partition(".")
    target = imports.target(head)
    dotted = (f"{target}.{rest}" if rest else target) if target else expr
    kind = _FRAMEWORK_CTORS.get((dotted.split(".")[0], dotted.rsplit(".", 1)[-1]))
    if kind is not None:
        return kind, None
    # A repo class deriving from Api, checked against the index on use.
    # Ceiling: only a class whose name says so is recorded.
    last = dotted.rsplit(".", 1)[-1]
    return ("api", expr) if "Api" in last or "API" in last else None


#: ``(top-level module, class)`` -> the kind of object it builds.
_FRAMEWORK_CTORS = {
    ("flask", "Flask"): "app",
    ("flask", "Blueprint"): "bp",
    ("flask_smorest", "Blueprint"): "bp",
    **{(m, "Api"): "api" for m in _REST_MODULES},
    **{(m, "Namespace"): "ns" for m in _REST_MODULES},
}


def collect(ctx: ScanContext) -> dict[str, str]:
    """The binding and mount facts *ctx*'s file states (see the module doc)."""
    if not ctx.has_any(COLLECT_TOKENS):
        return {}
    try:
        tree = parse_python(ctx.content)
    except (SyntaxError, ValueError):
        return {}
    imports = _Imports(ctx)
    out: dict[str, str] = {}
    apis: set[str] = set()
    for var, call in _module_calls(tree):
        if _bind(out, ctx.rel_path, var, call, imports) == "api":
            apis.add(var)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            _mount_call(out, node, imports, apis)
    return out


def _module_calls(tree: ast.Module) -> list[tuple[str, ast.Call]]:
    """``(name, call)`` for each module-level ``name = Call(...)``."""
    return [
        (target.id, stmt.value)
        for stmt in tree.body
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call)
        for target in stmt.targets
        if isinstance(target, ast.Name)
    ]


def _bind(out: dict[str, str], rel: str, var: str, call: ast.Call, imports: _Imports) -> str | None:
    found = _ctor(call, imports)
    if found is None:
        return None
    kind, verify = found
    ident = f"{rel}:{var}"
    entries: dict[str, str] = {}
    if kind == "bp":
        entries = declare_mount(_key("bp", ident), _literal(_keyword(call, "url_prefix"), ""))
    elif kind == "app":
        entries = declare_mount(_key("app", ident), "")
    elif kind == "ns":
        entries = declare_mount(_key("ns", ident), _namespace_path(call))
    else:
        entries = _api_entries(call, ident, verify, imports)
    add_mounts(out, entries)
    return kind


def _namespace_path(call: ast.Call) -> str | None:
    """restx's ``(path or "/" + name).rstrip("/")``; None when unreadable."""
    name = _string(call.args[0]) if call.args else _string(_keyword(call, "name"))
    path_node = _keyword(call, "path")
    own = _string(path_node) if path_node is not None else ""
    if own is None or (not own and name is None):
        return None
    return (own or "/" + str(name)).rstrip("/")


def _api_entries(
    call: ast.Call, ident: str, verify: str | None, imports: _Imports
) -> dict[str, str]:
    prefix = _literal(_keyword(call, "prefix"), "")
    # `url_part_order` reorders blueprint, prefix and path; only the default is read.
    if _keyword(call, "url_part_order") is not None:
        prefix = None
    app = call.args[0] if call.args else _keyword(call, "app")
    parent: str | None = ""
    if app is not None:
        expr = _dotted(app)
        parent = imports.identity(expr) if expr else None
    return {
        **declare_mount(_key("api", ident), prefix),
        **declare_mount(_key("api-in", ident), parent),
        **declare_mount(_key("api-ctor", ident), verify or ""),
    }


def _mount_call(out: dict[str, str], call: ast.Call, imports: _Imports, apis: set[str]) -> None:
    """``add_namespace``, ``register_blueprint`` and an ``Api`` handed to a helper."""
    func = call.func
    if isinstance(func, ast.Attribute) and func.attr in ("add_namespace", "register_blueprint"):
        first = _dotted(call.args[0]) if call.args else None
        ident = imports.identity(first) if first else None
        if ident is not None and func.attr == "register_blueprint":
            # Every resolvable registration is recorded, "" for one naming no
            # prefix: a blueprint mounted two ways is then refused, not read
            # through another module's same-named blueprint.
            node = _keyword(call, "url_prefix")
            add_mounts(out, declare_mount(_key("reg", ident), _literal(node, "")))
        elif ident is not None:
            _namespace_mount(out, call, func, ident, imports)
    elif apis:
        _handed_apis(out, call, imports, apis)


def _namespace_mount(
    out: dict[str, str], call: ast.Call, func: ast.Attribute, ns: str, imports: _Imports
) -> None:
    """``api.add_namespace(ns, path)``: which Api mounts *ns*, and at what path."""
    owner = _dotted(func.value)
    api = imports.identity(owner) if owner else None
    path = _literal(call.args[1] if len(call.args) > 1 else _keyword(call, "path"), "")
    add_mounts(out, declare_mount(_key("ns-in", ns), api))
    add_mounts(out, declare_mount(_key("ns-at", ns), path))


def _handed_apis(out: dict[str, str], call: ast.Call, imports: _Imports, apis: set[str]) -> None:
    """``helper(api)`` with an Api this file binds: the Api, by the helper's slot."""
    callee = _dotted(call.func)
    if callee is None:
        return
    passed = [(str(i), a) for i, a in enumerate(call.args)]
    passed += [(k.arg, k.value) for k in call.keywords if k.arg]
    handed = [(slot, a.id) for slot, a in passed if isinstance(a, ast.Name) and a.id in apis]
    if not handed:
        return
    fn = imports.identity(callee)
    for slot, name in handed:
        api = imports.identity(name)
        if fn is not None and api is not None:
            add_mounts(out, declare_mount(_key("arg", f"{fn}:{slot}"), api))


# ---------------------------------------------------------------------------
# Resolving a name at extraction
# ---------------------------------------------------------------------------


class Bindings:
    """Names *ctx*'s file uses, resolved through the repo-wide facts.

    An ``Api`` built from a repo class names nothing until
    :meth:`set_api_check` says how to tell whether that class is one this
    reads (see :mod:`.flask_views`, which needs the index).
    """

    def __init__(self, ctx: ScanContext) -> None:
        self._ctx = ctx
        self._mounts: Mapping[str, str] = ctx.mounts
        self._is_api: Callable[[str, str], bool] | None = None
        self._imports: _Imports | None = None
        self._memo: dict[str, Served | None] = {}

    def set_api_check(self, is_api: Callable[[str, str], bool]) -> None:
        """*is_api(file, constructor)*: whether that constructor builds an ``Api``."""
        self._is_api = is_api
        self._memo.clear()

    def identity(self, expr: str) -> str | None:
        if self._imports is None:
            self._imports = _Imports(self._ctx)
        return self._imports.identity(expr)

    def bound(self, expr: str) -> bool:
        """Whether some module binds *expr* to an app, blueprint, Api or
        namespace, whether or not where it serves can be read."""
        ident = self.identity(expr)
        return ident is not None and any(self._fact(k, ident)[0] for k in _KINDS)

    def name(self, expr: str) -> Served | None:
        """What the module-level name *expr* holds in this file, or None."""
        ident = self.identity(expr)
        return None if ident is None else self.node(ident)

    def handed(self, function: str, slot: str, param: str) -> Served | None:
        """The ``Api`` the module-level *function* of this file is handed as its
        *slot* positional argument or *param* keyword; None unless every call
        that hands one agrees."""
        fn = f"{self._ctx.rel_path}:{function}"
        found = {declared_mount(self._mounts, _key("arg", f"{fn}:{s}")) for s in (slot, param)}
        found.discard((False, None))
        if len(found) != 1:
            return None
        ((_declared, api),) = found
        served = self.node(api) if api else None
        return served if served is not None and served.kind == "api" else None

    def node(self, ident: str, depth: int = 0) -> Served | None:
        if ident not in self._memo:
            self._memo[ident] = None  # a cycle names nothing
            if depth <= _MAX_DEPTH:
                self._memo[ident] = self._read(ident, depth)
        return self._memo[ident]

    def _fact(self, fact: str, ident: str) -> tuple[bool, str | None]:
        return declared_mount(self._mounts, _key(fact, ident))

    def _read(self, ident: str, depth: int) -> Served | None:
        kinds = [k for k in _KINDS if self._fact(k, ident)[0]]
        if len(kinds) != 1:
            return None
        kind = kinds[0]
        _declared, own = self._fact(kind, ident)
        if own is None:
            return None
        if kind == "app":
            return Served(kind, "")
        if kind == "bp":
            return self._blueprint(ident, own)
        if kind == "api":
            return self._api(ident, own, depth)
        return self._namespace(ident, own, depth)

    def _blueprint(self, ident: str, own: str) -> Served | None:
        registered, prefix = self._fact("reg", ident)
        if not registered:
            # The name-keyed registration the in-file reading uses.
            from .flask import registered_prefix

            found = registered_prefix(self._mounts, ident.rsplit(":", 1)[-1])
            if found is False:
                return None
            prefix = own if found is None else found
        elif prefix == "":
            prefix = own  # registered without a url_prefix: the blueprint's own
        return None if prefix is None else Served("bp", prefix)

    def _api(self, ident: str, own: str, depth: int) -> Served | None:
        _declared, ctor = self._fact("api-ctor", ident)
        if ctor is None:
            return None
        if ctor:
            rel = ident.rsplit(":", 1)[0]
            if self._is_api is None or not self._is_api(rel, ctor):
                return None
        _declared, parent = self._fact("api-in", ident)
        if parent is None:
            return None
        base = ""
        if parent:
            app = self.node(parent, depth + 1)
            if app is None or app.kind not in ("app", "bp"):
                return None
            base = app.prefix
        return Served("api", join(base, own))

    def _namespace(self, ident: str, own: str, depth: int) -> Served | None:
        mounted, parent = self._fact("ns-in", ident)
        _at_declared, at = self._fact("ns-at", ident)
        if not mounted or parent is None or at is None:
            return None
        api = self.node(parent, depth + 1)
        if api is None or api.kind != "api":
            return None
        # restx: `self._ns_paths.get(ns) or ns.path`, then `path + url`.
        return Served("ns", api.prefix.rstrip("/") + (at.rstrip("/") if at else own))


def join(prefix: str, path: str) -> str:
    """*path* under *prefix*, one slash between them."""
    if not prefix:
        return path
    return "/" + prefix.strip("/") + "/" + path.lstrip("/")


__all__ = ["COLLECT_TOKENS", "Bindings", "Served", "collect", "join"]
