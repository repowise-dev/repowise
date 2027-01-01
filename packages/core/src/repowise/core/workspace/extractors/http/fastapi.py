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
from typing import TYPE_CHECKING

from ....ingestion.framework_routes import HTTP_METHODS
from ....pyparse import parse_python
from ..base import line_at
from ..calls import code_matches, file_strings
from ..langs import PYTHON
from .dialect import METHODS, build_provider_contract
from .flask import flask_file
from .mounts import (
    add_mounts,
    balanced_args,
    compose_prefix,
    declare_module_mount,
    module_prefix,
    router_prefixes,
)

if TYPE_CHECKING:
    from pathlib import Path

    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext
    from ..calls import FileStrings

# @<var>.get('/path') / @<var>.post('/path'). The variable is captured so its
# router prefix can be resolved; only known routers (those bound to APIRouter /
# FastAPI in-file, plus the conventional ``app`` / ``router`` names) are kept, so
# an unrelated ``@cache.get(...)`` decorator is not mistaken for a route.
# The path is ``*`` not ``+``: ``@router.post("")`` on a prefixed router is the
# idiomatic way to serve the collection root, and requiring one character made
# those routes invisible entirely. The empty path contributes nothing on its own,
# so ``build_provider_contract`` still drops it when no prefix stitches on.
_FASTAPI_RE = re.compile(
    rf"""@(\w+)\.({METHODS})\s*\(\s*(?:path\s*=\s*)?['"]([^'"]*)['"]""",
    re.IGNORECASE,
)

# @<var>.api_route("/path", methods=["GET", "POST"]): one route, several verbs.
# The call often spans lines with `methods=` after the path, so only its opening
# is matched here and the arguments are read whole by `_api_route`.
_API_ROUTE_RE = re.compile(r"@(\w+)\.api_route\s*\(")

# <receiver>.include_router(...): a router mounted on an app or a parent router.
_INCLUDE_ROUTER_RE = re.compile(r"""(?:(\w+)\s*\.\s*)?include_router\s*\(""")
_FIRST_ARG_RE = re.compile(r"""\s*([\w.]+)""")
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
_PREFIX_KW_RE = re.compile(r"""prefix\s*=\s*['"]([^'"]+)['"]""")

_DEFAULT_ROUTER_NAMES = frozenset({"app", "router"})

# `prefix=NAME`: a constant the file binds.
_PREFIX_NAME_RE = re.compile(r"""\bprefix\s*=\s*([A-Za-z_]\w*)\s*(?:[,)]|$)""")
# `var = Ctor(`, for a router built from a repo subclass. Only a constructor
# named like a router is followed (ceiling: `Routes(APIRouter)` is not).
_ROUTER_CTOR_RE = re.compile(
    r"""^[ \t]*(\w+)\s*(?::[^=\n]+)?=\s*([A-Za-z_][\w.]*Router)\s*\(""", re.MULTILINE
)
_ROUTER_CTORS = frozenset({"APIRouter", "FastAPI", "InferringRouter"})
_KEYWORD_FIRST_RE = re.compile(r"\s*\w+\s*=(?!=)")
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


class FastApiDialect:
    name = "fastapi"
    extensions = PYTHON
    # A route's receiver is `app`, `router` or a name bound to one of the two
    # classes; a mount is an `include_router`.
    requires = ("@app.", "@router.", "APIRouter", "FastAPI", "include_router")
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
        own: dict[str, str] = {}
        out: dict[str, str] = {}
        strings: FileStrings | None = None
        for m in code_matches(ctx, _INCLUDE_ROUTER_RE):
            args = balanced_args(ctx.content, m.end() - 1)  # m.end()-1 is the '('
            var_m = _FIRST_ARG_RE.match(args)
            if not var_m:
                continue
            if imports is None:
                imports = _python_imports(ctx.content)
                own = router_bindings(ctx, imports, "APIRouter")
                strings = file_strings(ctx)
            target = _router_identity(ctx, var_m.group(1), imports)
            if target is None:
                continue
            prefix = _mount_prefix(args, strings)
            receiver = m.group(1)
            parent = ""
            if receiver in own:
                # Mounted on an in-file APIRouter: that router's own prefix
                # comes first, then wherever the router itself is mounted.
                prefix = compose_prefix(own[receiver], prefix)
                parent = _router_key(ctx.rel_path, receiver)
            elif receiver and receiver in imports:
                # Ceiling: an imported parent router's own APIRouter(prefix=)
                # lives in its file and is not composed here.
                parent = _router_identity(ctx, receiver, imports) or ""
            add_mounts(out, declare_module_mount(_NAMESPACE, target, prefix, parent))
        # A sub-application mounts on an app as well as on a router, so the
        # in-file parents here include `FastAPI()` bindings.
        apps: dict[str, str] | None = None
        for m in code_matches(ctx, _MOUNT_RE):
            args = balanced_args(ctx.content, m.end() - 1)
            args_m = _MOUNT_ARGS_RE.match(args) or _MOUNT_KW_REVERSED_RE.match(args)
            if not args_m:
                continue
            if imports is None:
                imports = _python_imports(ctx.content)
            if apps is None:
                apps = router_bindings(ctx, imports, "APIRouter|FastAPI")
            target = _router_identity(ctx, args_m.group("app"), imports)
            if target is None:
                continue
            receiver = m.group(1)
            if receiver in apps:
                parent = _router_key(ctx.rel_path, receiver)
            elif receiver in imports:
                # Mounted on an app another module defines: that app's own
                # mount comes first, as for an imported include_router parent.
                parent = _router_identity(ctx, receiver, imports) or ""
            else:
                parent = ""
            add_mounts(out, declare_module_mount(_NAMESPACE, target, args_m.group("path"), parent))
        return out

    def extract(self, ctx: ScanContext) -> list[Contract]:
        # `@app.get` is spelled the same in both frameworks and `app` is a
        # conventional name in both, so a Flask file read here would publish
        # every one of its routes a second time, labelled FastAPI.
        if flask_file(ctx.content):
            return []
        prefixes = router_bindings(ctx, None, "APIRouter|FastAPI")
        known = set(prefixes) | _DEFAULT_ROUTER_NAMES

        out: list[Contract] = []
        for start, var, methods, path_raw in _decorated_routes(ctx):
            if var not in known:
                continue
            # In-file APIRouter(prefix=...) then any cross-file mount of this var.
            path = compose_prefix(prefixes.get(var, ""), path_raw)
            path = compose_prefix(mount_prefix(ctx, var), path)
            line = line_at(ctx.content, start)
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


def _decorated_routes(ctx: ScanContext) -> list[tuple[int, str, list[str], str]]:
    """``(offset, router variable, verbs, path)`` of every route decorator, in file order."""
    routes = [
        (m.start(), m.group(1), [m.group(2).upper()], m.group(3))
        for m in code_matches(ctx, _FASTAPI_RE)
    ]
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


def _mount_prefix(args: str, strings: FileStrings | None) -> str:
    """An ``include_router`` call's ``prefix=``: a literal, or a module constant
    (``prefix=PREFIX``); "" when it names none or one this cannot read."""
    pm = _PREFIX_KW_RE.search(args)
    if pm:
        return pm.group(1)
    nm = _PREFIX_NAME_RE.search(args)
    if nm is None or strings is None or not _module_constant(strings.content, nm.group(1)):
        return ""
    text = strings.text(nm.group(1))
    return text if text and "${" not in text else ""


def _module_constant(content: str, name: str) -> bool:
    """Whether *name* is bound at module level and nowhere indented, so a
    ``prefix=name`` anywhere in the file means that binding.

    Ceiling: a function parameter of the same name is not seen."""
    binding = rf"{re.escape(name)}\s*(?::[^=\n]+)?=(?!=)"
    top = re.search(rf"^{binding}", content, re.MULTILINE)
    nested = re.search(rf"^[ \t]+{binding}", content, re.MULTILINE)
    return top is not None and nested is None


def router_bindings(
    ctx: ScanContext,
    imports: dict[str, tuple[str, str | None]] | None,
    ctors: str,
) -> dict[str, str]:
    """``var -> prefix`` for the file's router bindings.

    The *ctors* themselves and fastapi-utils' ``InferringRouter``, plus a
    router built from a repo class that derives from ``APIRouter``
    (``router = UserAPIRouter(prefix="/recipes")``) and hands ``prefix`` on to
    it unchanged (see :func:`_router_subclass`).
    """
    out = router_prefixes(ctx.content, f"{ctors}|InferringRouter")
    for m in _ROUTER_CTOR_RE.finditer(ctx.content):
        var, ctor = m.group(1), m.group(2)
        if var in out or ctor.rsplit(".", 1)[-1] in _ROUTER_CTORS:
            continue
        if imports is None:
            imports = _python_imports(ctx.content)
        args = balanced_args(ctx.content, m.end() - 1)
        # A positional argument may be the prefix itself: not read.
        if args.strip() and not _KEYWORD_FIRST_RE.match(args):
            continue
        if not _router_subclass(ctx, ctor, imports):
            continue
        pm = _PREFIX_KW_RE.search(args)
        out[var] = pm.group(1) if pm else ""
    return out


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
