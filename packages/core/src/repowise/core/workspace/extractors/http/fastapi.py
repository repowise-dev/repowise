"""FastAPI / Python HTTP provider dialect — ``@app.get('/path')``.

Resolves the real route path by stitching three segments where present:
a cross-file ``include_router(prefix=...)`` (or sub-application ``mount(path, app)``)
mount, the in-file ``APIRouter(prefix=...)`` binding, and the decorator path itself.
"""

from __future__ import annotations

import ast
import posixpath
import re
import textwrap
from collections import Counter
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ....ingestion.framework_routes import HTTP_METHODS
from ....ingestion.source_mask import mask_source
from ....pyparse import parse_python
from ..base import line_at
from ..calls import FileStrings, code_matches
from ..langs import PYTHON
from ..strings import PYTHON_SYNTAX, match_paren
from .dialect import METHODS, build_provider_contract
from .flask import flask_file
from .mounts import add_mounts, balanced_args, compose_prefix, declare_module_mount, module_prefix

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from pathlib import Path

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# @<var>.get('/path') / @<var>.post('/path'). The variable is captured so its
# router prefix can be resolved; only known routers (those bound to APIRouter /
# FastAPI in-file, plus the conventional ``app`` / ``router`` names) are kept, so
# an unrelated ``@cache.get(...)`` decorator is not mistaken for a route.
_FASTAPI_RE = re.compile(rf"@(\w+)\.({METHODS})\s*\(", re.IGNORECASE)
# A complete, unescaped first argument is independent of the syntax that follows.
_LITERAL_PATH = re.compile(r"""\(\s*(?P<q>['"])(?P<path>[^'"\\\r\n]*)(?P=q)\s*(?=[,)])""")

# @<var>.api_route("/path", methods=["GET", "POST"]): one route, several verbs.
# The call often spans lines with `methods=` after the path, so only its opening
# is matched here and the arguments are read whole by `_api_route`.
_API_ROUTE_RE = re.compile(r"@(\w+)\.api_route\s*\(")

# <receiver>.include_router(...): a router mounted on an app or a parent router.
_INCLUDE_ROUTER_RE = re.compile(r"""\b(?:(\w+)\s*\.\s*)?include_router\s*\(""")
# <receiver>.mount("/path", sub_app): a sub-application served under a path.
# Only a name is followed; `StaticFiles(...)` and other inline apps are not.
_MOUNT_RE = re.compile(r"""(\w+)\s*\.\s*mount\s*\(""")
_MOUNT_ARGS_RE = re.compile(
    r"""\s*(?:path\s*=\s*)?['"](?P<path>[^'"]*)['"]\s*,\s*(?:app\s*=\s*)?(?P<app>[\w.]+)\s*(?:,|$)"""
)
# The same call with the keywords the other way round: `mount(app=sub, path="/v2")`.
_MOUNT_KW_REVERSED_RE = re.compile(
    r"""\s*app\s*=\s*(?P<app>[\w.]+)\s*,\s*path\s*=\s*['"](?P<path>[^'"]*)['"]\s*(?:,|$)"""
)

_DEFAULT_ROUTER_NAMES = frozenset({"app", "router"})

# A binding may follow a semicolon, a one-line suite's colon or another target.
# In `else: router = ...` the colon does not introduce a type annotation.
_ROUTER_CTOR_RE = re.compile(
    r"(?:^|[;:=])[ \t]*(?!(?:try|except|else|finally)\b)(\w+)\s*(?::[^=\n]+)?=\s*"
    r"((?:\w+\.)*(?:\w*Router|FastAPI|Flask|Blueprint))\s*\(",
    re.MULTILINE,
)
_ROUTER_BASES = frozenset(
    {
        "fastapi.APIRouter",
        "fastapi.routing.APIRouter",
        "fastapi_utils.inferring_router.InferringRouter",
    }
)
# A subclass overriding one of these places routes where this cannot read.
_ROUTE_PLACING = frozenset(
    {"add_api_route", "api_route", "include_router", "get", "post", "put", "patch", "delete"}
)

# Mount keys are ``fastapi:<file>:<router variable>``.
_NAMESPACE = "fastapi"


def _scope_at(scopes: Iterable[tuple[int, int]], line: int) -> tuple[int, int] | None:
    """The enclosing body with the latest start is the innermost one."""
    return max((span for span in scopes if span[0] <= line <= span[1]), default=None)


@dataclass
class RouterBindings:
    """Keep same-named routers in different scopes separate, including their mounts."""

    prefixes: dict[str, str] = field(default_factory=dict)
    scopes: dict[str, set[tuple[int, int]]] = field(default_factory=dict)

    def key(self, name: str, line: int) -> str:
        """Innermost enclosing binding, falling back to the module."""
        scope = _scope_at(self.scopes[name], line) if name in self.scopes else None
        return f"{name}@{scope[0]}" if scope else name

    def prefix_at(self, name: str, line: int) -> str | None:
        return self.prefixes.get(self.key(name, line))


def _factory_exports(tree: ast.Module) -> set[tuple[str, int]]:
    """Match module-level router = make() to a single direct return of router."""
    factories = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    names = Counter(fn.name for fn in factories)
    returned = {}
    for fn in factories:
        last = fn.body[-1]
        if names[fn.name] != 1 or not isinstance(last, ast.Return):
            continue
        if isinstance(last.value, ast.Name) and not any(
            isinstance(child, ast.Return)
            for stmt in fn.body[:-1]
            if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            for child in ast.walk(stmt)
        ):
            returned[fn.name] = (last.value.id, fn.body[0].lineno)
    exports = set()
    counts: Counter[str] = Counter()
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign) or len(stmt.targets) != 1:
            continue
        target, call = stmt.targets[0], stmt.value
        if not isinstance(target, ast.Name):
            continue
        counts[target.id] += 1
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name):
            continue
        pair = returned.get(call.func.id)
        if pair and target.id == pair[0]:
            exports.add(pair)
    return {pair for pair in exports if counts[pair[0]] == 1}


def _local_scopes(tree: ast.Module) -> list[tuple[int, int]]:
    """Only function and class bodies introduce a scope, unlike if and try suites."""
    return [
        (node.body[0].lineno, node.end_lineno)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        and node.end_lineno is not None
    ]


def _scoped_bindings(content: str, sites: list[tuple[str, int, str | None]]) -> RouterBindings:
    """Disambiguate reused receivers. A unique name keeps its file-wide mount key,
    including a router returned from a factory and mounted under the same name.
    """
    counts = Counter(name for name, _, _ in sites)
    if len(counts) == len(sites):
        return RouterBindings({name: prefix for name, _, prefix in sites if prefix is not None})

    try:
        tree = parse_python(textwrap.dedent(content))
    except (SyntaxError, ValueError):
        return RouterBindings({name: prefix for name, _, prefix in sites if prefix is not None})
    scopes = _local_scopes(tree)
    exports = _factory_exports(tree)
    out = RouterBindings()
    for name, offset, prefix in sites:
        line = line_at(content, offset)
        if (
            counts[name] > 1
            and (scope := _scope_at(scopes, line))
            and (name, scope[0]) not in exports
        ):
            out.scopes.setdefault(name, set()).add(scope)
        if prefix is not None:
            out.prefixes[out.key(name, line)] = prefix
    return out


class FastApiDialect:
    name = "fastapi"
    extensions = PYTHON
    # A route's receiver is `app`, `router` or a name bound to one of the two
    # classes; a mount is an `include_router`.
    requires = ("@app.", "@router.", "Router", "FastAPI", "include_router")
    # A file that only mounts a sub-application it imports names none of those.
    mount_requires = (*requires, ".mount(")

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        """Find ``include_router(target, prefix=...)`` mounts declared in the file.

        Keyed by the mounted router's identity, the file that defines it and
        its variable (``routers/users.py:router``), never by the name alone:
        most FastAPI modules call their router ``router``, so a name key put
        one module's mount prefix on all of them. A router mounted on another
        router is recorded under that parent, so nested prefixes compose. A
        target whose defining file cannot be found is left unmounted.
        """
        if flask_file(ctx.content):
            return {}
        imports: dict[str, tuple[str, str | None]] | None = None
        own = RouterBindings()
        out: dict[str, str] = {}
        code = mask_source(ctx.content, ".py", strings=True)
        strings = FileStrings(ctx.content, PYTHON_SYNTAX, code)
        for m, call, router in _included_routers(ctx.content, code):
            if imports is None:
                imports = _python_imports(ctx.content)
                own = router_bindings(ctx, imports, "APIRouter")
            line = line_at(code, m.start())
            target = _router_identity(ctx, own.key(router, line), imports)
            if target is None:
                continue
            prefix = _prefix(call, strings, code)
            receiver = own.key(m.group(1) or "", line)
            parent = _mount_parent(ctx, receiver, own, imports)
            if receiver in own.prefixes:
                prefix = compose_prefix(own.prefixes[receiver], prefix)
            add_mounts(out, declare_module_mount(_NAMESPACE, target, prefix, parent))
        _add_app_mounts(ctx, code, imports, out)
        return out

    def extract(self, ctx: ScanContext) -> list[Contract]:
        # Flask uses the same conventional `@app.get` spelling.
        if flask_file(ctx.content):
            return []
        prefixes = route_prefixes(ctx)

        out: list[Contract] = []
        for start, var, methods, path_raw in _decorated_routes(ctx):
            line = line_at(ctx.content, start)
            prefix = prefixes.prefix_at(var, line)
            if prefix is None:
                continue
            path = compose_prefix(prefix, path_raw)
            for method in methods:
                c = build_provider_contract(
                    ctx,
                    method=method,
                    path_raw=path,
                    framework="fastapi",
                    line=line,
                )
                if c is not None:
                    out.append(c)
        return out


def _included_routers(
    content: str, code: str
) -> Iterator[tuple[re.Match[str], ast.Call, str]]:
    for match, call in _router_calls(content, code, _INCLUDE_ROUTER_RE):
        router = call.args[0] if call.args else _keyword(call, "router")
        if isinstance(router, (ast.Name, ast.Attribute)):
            yield match, call, ast.unparse(router)


def _mount_parent(
    ctx: ScanContext,
    receiver: str,
    bindings: RouterBindings,
    imports: dict[str, tuple[str, str | None]],
) -> str:
    """Local bindings take priority over imports, including inside factories."""
    if receiver in bindings.prefixes:
        return _router_key(ctx.rel_path, receiver)
    if receiver in imports:
        return _router_identity(ctx, receiver, imports) or ""
    return ""


def _add_app_mounts(
    ctx: ScanContext,
    code: str,
    imports: dict[str, tuple[str, str | None]] | None,
    out: dict[str, str],
) -> None:
    # A sub-application mounts on an app as well as on a router, so the
    # in-file parents here include `FastAPI()` bindings.
    apps: RouterBindings | None = None
    for m in code_matches(ctx, _MOUNT_RE):
        args = balanced_args(ctx.content, m.end() - 1)
        args_m = _MOUNT_ARGS_RE.match(args) or _MOUNT_KW_REVERSED_RE.match(args)
        if not args_m:
            continue
        if imports is None:
            imports = _python_imports(ctx.content)
        if apps is None:
            apps = router_bindings(ctx, imports, "APIRouter|FastAPI")
        line = line_at(code, m.start())
        target = _router_identity(ctx, apps.key(args_m.group("app"), line), imports)
        if target is None:
            continue
        receiver = apps.key(m.group(1), line)
        parent = _mount_parent(ctx, receiver, apps, imports)
        add_mounts(out, declare_module_mount(_NAMESPACE, target, args_m.group("path"), parent))


def route_prefixes(ctx: ScanContext) -> RouterBindings:
    """Public prefix of each known receiver in a FastAPI file, including its mount."""
    bindings = router_bindings(ctx, None, "APIRouter|FastAPI")
    for var in bindings.prefixes.keys() | _DEFAULT_ROUTER_NAMES:
        bindings.prefixes[var] = compose_prefix(mount_prefix(ctx, var), bindings.prefixes.get(var, ""))
    return bindings


def _decorated_routes(ctx: ScanContext) -> list[tuple[int, str, list[str], str]]:
    """``(offset, router variable, verbs, path)`` of every route decorator, in file order."""
    code = mask_source(ctx.content, ".py", strings=False)
    routes = []
    for m in _FASTAPI_RE.finditer(code):
        path = route_literal(ctx.content, m.end() - 1, code)
        if path is not None:
            routes.append((m.start(), m.group(1), [m.group(2).upper()], path))
    for m in code_matches(ctx, _API_ROUTE_RE):
        route = _api_route(balanced_args(ctx.content, m.end() - 1))
        if route is not None:
            routes.append((m.start(), m.group(1), route[1], route[0]))
    return sorted(routes, key=lambda r: r[0])


def _api_route(args: str) -> tuple[str, list[str]] | None:
    """The path and verbs of an ``api_route(...)`` call, from its argument text.

    None when the path or ``methods=`` is anything but string literals (a
    variable, a call, ``**kwargs``): the route is then served at a path, or
    answers verbs, this file does not spell, and guessing would publish a wrong
    endpoint.
    """
    try:
        call = parse_python(f"_({args})", mode="eval").body
    except (SyntaxError, ValueError):
        return None
    if not isinstance(call, ast.Call) or any(k.arg is None for k in call.keywords):
        return None
    keywords = {k.arg: k.value for k in call.keywords}
    path = _str_value(call.args[0] if call.args else keywords.get("path"))
    verbs = _literal_verbs(keywords.get("methods"))
    return None if path is None or verbs is None else (path, verbs)


def _literal_verbs(listed: ast.expr | None) -> list[str] | None:
    """The verbs a ``methods=`` value names, upper-cased and deduplicated.

    GET when there is no ``methods=`` or it is ``None``, as in FastAPI; None
    unless it is a list, tuple or set of string literals. Verbs outside ``HTTP_METHODS`` (HEAD,
    OPTIONS) are dropped, as for every other dialect.
    """
    if listed is None or (isinstance(listed, ast.Constant) and listed.value is None):
        return ["GET"]
    if not isinstance(listed, (ast.List, ast.Tuple, ast.Set)):
        return None
    verbs = [_str_value(e) for e in listed.elts]
    if None in verbs:
        return None
    upper = dict.fromkeys(v.upper() for v in verbs if v is not None)
    return [v for v in upper if v in HTTP_METHODS]


def _str_value(node: ast.expr | None) -> str | None:
    """*node*'s text when it is a string literal, else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _router_key(rel_path: str, var: str) -> str:
    return f"{rel_path}:{var}"


def _call_at(content: str, start: int, code: str) -> ast.Call | None:
    """Parse just the call so incomplete code elsewhere cannot hide a valid route."""
    end = match_paren(code, start)
    if end < 0:
        return None
    try:
        statement = parse_python("call" + content[start : end + 1]).body[0]
    except (SyntaxError, ValueError):
        return None
    value = statement.value if isinstance(statement, ast.Expr) else None
    return value if isinstance(value, ast.Call) else None


def route_literal(content: str, open_paren: int, code: str | None = None) -> str | None:
    """Read a complete literal path, including the empty string for a collection root."""
    if match := _LITERAL_PATH.match(content, open_paren):
        return match["path"]
    # Python joins adjacent literals, but a computed expression has no known path.
    # Whole-file scans share a mask. Single decorators only need one on this path.
    if code is None:
        code = mask_source(content, ".py", strings=True)
    call = _call_at(content, open_paren, code)
    if call is None or not call.args:
        return None
    arg = call.args[0]
    return arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str) else None


def _router_calls(
    content: str, code: str, pattern: re.Pattern[str],
) -> Iterator[tuple[re.Match[str], ast.Call]]:
    """Match call heads outside comments and strings, reading arguments from the source."""
    for match in pattern.finditer(code):
        call = _call_at(content, match.end() - 1, code)
        if call is not None:
            yield match, call


def _keyword(call: ast.Call, name: str) -> ast.expr | None:
    return next((kw.value for kw in call.keywords if kw.arg == name), None)


def _prefix(
    call: ast.Call, strings: FileStrings | None = None, code: str = "", *, keyword: str = "prefix"
) -> str:
    """A literal prefix keyword, or a mount's module constant when readable."""
    value = _keyword(call, keyword)
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return value.value
    if isinstance(value, ast.Name) and strings is not None:
        return _constant_prefix(code, strings, value.id)
    return ""


def _constant_prefix(code: str, strings: FileStrings, name: str) -> str:
    """Resolve a mount constant only if it is bound at module level and nowhere indented.

    Ceiling: a function parameter of the same name is not seen."""
    binding = rf"{re.escape(name)}\s*(?::[^=\n]+)?=(?!=)"
    top = re.search(rf"^{binding}", code, re.MULTILINE)
    nested = re.search(rf"^[ \t]+{binding}", code, re.MULTILINE)
    if top is None or nested is not None:
        return ""
    text = strings.text(name)
    return text if text and "${" not in text else ""


def _router_constructor(name: str) -> tuple[str, str]:
    """Normalize known qualified names and select the constructor's prefix keyword."""
    if name in _ROUTER_BASES or name == "fastapi.FastAPI":
        name = name.rsplit(".", 1)[-1]
    return name, "url_prefix" if name == "Blueprint" else "prefix"


def router_bindings(
    ctx: ScanContext,
    imports: dict[str, tuple[str, str | None]] | None,
    ctors: str,
) -> RouterBindings:
    """``var -> prefix`` for the file's router bindings.

    The *ctors* themselves and fastapi-utils' ``InferringRouter``, plus a
    router built from a repo class that derives from ``APIRouter``
    (``router = UserAPIRouter(prefix="/recipes")``) and hands ``prefix`` on to
    it unchanged (see :func:`_router_subclass`).
    """
    known = {*ctors.split("|"), "InferringRouter"}
    sites: list[tuple[str, int, str | None]] = []
    code = mask_source(ctx.content, ".py", strings=True)
    for m, call in _router_calls(ctx.content, code, _ROUTER_CTOR_RE):
        var = m.group(1)
        ctor, keyword = _router_constructor(m.group(2))
        if ctor in known:
            prefix = _prefix(call, keyword=keyword)
            sites.append((var, m.start(1), prefix))
            continue
        if ctor == "FastAPI":
            # During mount collection an app can shadow a router, but is not its parent.
            sites.append((var, m.start(1), None))
            continue
        # A positional argument may be the prefix itself: not read.
        if call.args or not ctor.endswith("Router"):
            continue
        if imports is None:
            imports = _python_imports(ctx.content)
        if _router_subclass(ctx, ctor, imports):
            sites.append((var, m.start(1), _prefix(call)))
    return _scoped_bindings(ctx.content, sites)


def _router_subclass(
    ctx: ScanContext, expr: str, imports: dict[str, tuple[str, str | None]]
) -> bool:
    """Whether *expr* names a repo class whose one base is FastAPI's
    ``APIRouter``, that places no route itself and, when it defines
    ``__init__``, passes its ``prefix`` parameter to ``super().__init__`` as is.

    Ceiling: one level of subclassing; a subclass of such a class reads as none.
    """
    ident = _router_identity(ctx, expr, imports)
    if ident is None or ctx.repo_root is None:
        return False
    rel, name = ident.rsplit(":", 1)
    content = ctx.content if rel == ctx.rel_path else _read(ctx.repo_root / rel)
    cls = _module_class(content, name)
    if cls is None or not _router_base(cls, content or ""):
        return False
    methods = {
        n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    init = methods.get("__init__")
    return not _ROUTE_PLACING & methods.keys() and (init is None or _passes_prefix(init))


def _router_base(cls: ast.ClassDef, content: str) -> bool:
    """Whether *cls*'s one base, read through its module's imports, is ``APIRouter``."""
    if len(cls.bases) != 1 or cls.keywords:
        return False
    head, _, rest = ast.unparse(cls.bases[0]).partition(".")
    module, imported = _python_imports(content).get(head, ("", None))
    return ".".join(p for p in (module, imported, rest) if p) in _ROUTER_BASES


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _module_class(content: str | None, name: str) -> ast.ClassDef | None:
    """The module-level class *name* in *content*, or None."""
    try:
        tree = parse_python(content) if content is not None else None
    except (SyntaxError, ValueError):
        return None
    body = tree.body if tree is not None else []
    return next((n for n in body if isinstance(n, ast.ClassDef) and n.name == name), None)


def _passes_prefix(init: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether *init* takes ``prefix`` and hands it to ``super().__init__`` unchanged."""
    if _prefix_default(init.args) != "":
        # No `prefix` parameter, or `prefix="/v1"`: a call naming none is
        # served somewhere other than "".
        return False
    call = next((n for n in ast.walk(init) if _super_init(n)), None)
    keywords = call.keywords if isinstance(call, ast.Call) else []
    return any(
        k.arg == "prefix" and isinstance(k.value, ast.Name) and k.value.id == "prefix"
        for k in keywords
    )


def _prefix_default(a: ast.arguments) -> str | None:
    """The ``prefix`` parameter's default: ``""`` absent or empty, None when
    there is no such parameter, ``"?"`` for anything else."""
    positional = [*a.posonlyargs, *a.args]
    defaults: dict[str, ast.expr | None] = {p.arg: None for p in positional}
    with_default = [p.arg for p in positional[len(positional) - len(a.defaults) :]]
    defaults.update(zip(with_default, a.defaults, strict=True))
    defaults.update((p.arg, d) for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True))
    if "prefix" not in defaults:
        return None
    node = defaults["prefix"]
    if node is None:
        return ""
    return "" if isinstance(node, ast.Constant) and node.value == "" else "?"


def _super_init(node: ast.AST) -> bool:
    """Whether *node* is ``super().__init__(...)``."""
    func = node.func if isinstance(node, ast.Call) else None
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "__init__"
        and isinstance(func.value, ast.Call)
        and isinstance(func.value.func, ast.Name)
        and func.value.func.id == "super"
    )


def mount_prefix(ctx: ScanContext, var: str) -> str:
    """Where the router *var* defined in *ctx*'s file is mounted, "" if nowhere.

    A router mounted at two different prefixes reads as unmounted, as an
    ambiguous mount always has: its routes keep their in-file path.
    """
    _mounted, prefix = module_prefix(ctx.mounts, _NAMESPACE, _router_key(ctx.rel_path, var))
    return prefix or ""


def _python_imports(content: str) -> dict[str, tuple[str, str | None]]:
    """``{local name: (module, imported name or None)}`` for the file's imports.

    A relative module keeps its leading dots. Module-level imports win,
    including those inside ``try`` and ``if`` blocks; an import inside a
    function or class binds a name only when the module does not. A file
    Python cannot parse yields no imports. The text is dedented first so an
    indented snippet reads as the module it would be.

    Ceiling: one table per file, not per scope, so a function that rebinds a
    module-level name to another module reads as the module-level one.
    """
    try:
        tree = parse_python(textwrap.dedent(content))
    except (SyntaxError, ValueError):
        return {}
    nested: list[ast.AST] = []
    out: dict[str, tuple[str, str | None]] = {}
    # Depth first in source order, so a later module-level import rebinds an
    # earlier one as it does at run time.
    pending: list[ast.AST] = list(reversed(tree.body))
    while pending:
        node = pending.pop()
        # A function's imports, and an `except` fallback the `try` import
        # normally wins over, bind only names the module leaves free.
        if isinstance(
            node,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda, ast.ExceptHandler),
        ):
            nested.append(node)
            continue
        _bind_import(node, out, overwrite=True)
        pending.extend(reversed(list(ast.iter_child_nodes(node))))
    for scope in nested:
        for node in ast.walk(scope):
            _bind_import(node, out, overwrite=False)
    return out


def _bind_import(node: ast.AST, out: dict[str, tuple[str, str | None]], *, overwrite: bool) -> None:
    bound: list[tuple[str, tuple[str, str | None]]] = []
    if isinstance(node, ast.Import):
        for a in node.names:
            # `import a.b` binds `a`; `import a.b as c` binds `c` to `a.b`.
            name = a.asname or a.name.split(".", 1)[0]
            bound.append((name, (a.name if a.asname else name, None)))
    elif isinstance(node, ast.ImportFrom):
        module = "." * node.level + (node.module or "")
        bound.extend((a.asname or a.name, (module, a.name)) for a in node.names if a.name != "*")
    for name, value in bound:
        if overwrite or name not in out:
            out[name] = value


def _router_identity(
    ctx: ScanContext, expr: str, imports: dict[str, tuple[str, str | None]]
) -> str | None:
    """The ``file:variable`` key of the router *expr* names in *ctx*'s file.

    ``users.router`` after ``from routers import users`` is
    ``<dir>/routers/users.py:router``; a bare name bound by
    ``from .users import router as users_router`` is ``<dir>/users.py:router``;
    a bare name the file does not import is the file's own variable.
    """
    head, *rest = expr.split(".")
    if head not in imports:
        return None if rest else _router_key(ctx.rel_path, head)
    root = ctx.repo_root
    if root is None:
        return None
    module, name = imports[head]
    if not rest:
        if name is None:
            return None
        target, var = module, name
    else:
        parts = [*([name] if name else []), *rest[:-1]]
        joiner = "" if module.endswith(".") else "."
        target, var = (module + joiner + ".".join(parts) if parts else module), rest[-1]
    rel = _resolve_module(root, ctx.rel_path, target)
    return _router_key(*_defined_at(root, rel, var)) if rel else None


def _defined_at(root: Path, rel: str, var: str) -> tuple[str, str]:
    """Where *var*, as module *rel* exposes it, is defined.

    A package ``__init__.py`` that re-exports a router (``from .users import
    router``) is followed one hop to the defining file. Ceiling: one hop; a
    longer re-export chain keys the router at the second file.
    """
    try:
        content = (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return rel, var
    if re.search(rf"^[ \t]*{re.escape(var)}\s*(?::[^=\n]+)?=(?!=)", content, re.MULTILINE):
        return rel, var
    module, name = _python_imports(content).get(var, ("", None))
    if name is None:
        return rel, var
    source = _resolve_module(root, rel, module)
    return (source, name) if source else (rel, var)


def _resolve_module(root: Path, from_path: str, dotted: str) -> str | None:
    """The repo-relative file a Python module name resolves to from *from_path*.

    A relative name resolves against that file's package. An absolute name is
    tried under each directory from the file's own up to the repo root, since
    the import root is often a subdirectory (``backend/``) and not the repo root.
    """
    level = len(dotted) - len(dotted.lstrip("."))
    parts = [p for p in dotted[level:].split(".") if p]
    here = posixpath.dirname(from_path)
    if level:
        base = here
        for _ in range(level - 1):
            base = posixpath.dirname(base)
        bases = [base]
    else:
        bases = [here]
        while bases[-1]:
            bases.append(posixpath.dirname(bases[-1]))
    for base in bases:
        stem = posixpath.join(base, *parts)
        if not stem:
            continue
        for candidate in (f"{stem}.py", f"{stem}/__init__.py"):
            if (root / candidate).is_file():
                return candidate
    return None
