"""Django REST framework HTTP provider dialect: ``router.register(r"users", UserViewSet)``.

A router publishes a list route (``users/``), a detail route (``users/{pk}/``)
and one route per ``@action`` of the viewset. With the repo's index, each verb
is its own row naming the method that answers it (:mod:`.django_views`): ``GET
users/`` is ``list``, ``PATCH users/{pk}/`` is ``partial_update``, only for the
actions the viewset has. A viewset or router class the index cannot read
publishes nothing. Without an index the list and detail routes are recorded as
``*``, as :class:`.django.DjangoDialect` records a ``path()`` entry.

The real path is the registration's prefix under where the router's ``urls``
reach a URLconf in the same file: ``path("api/", include(router.urls))``,
``urlpatterns += router.urls`` or ``urlpatterns = [...] + router.urls`` (no
prefix), or ``*router.urls`` inside ``urlpatterns`` or inside an
``include([...])`` list, under the prefixes of the lists around it; then the
cross-file ``include("app.urls")`` mount the Django dialect collects for the
module. A router whose ``urls`` the file uses nowhere this reads is served
where this cannot see, and publishes nothing.

Ceilings: a router imported from another module and included there publishes
nothing; format suffixes, the API root view and nested routers add paths this
does not publish; a registration whose prefix is a regex matching many paths,
or that is not a literal (a loop over names), is left out.
"""

from __future__ import annotations

import ast
import re
from typing import TYPE_CHECKING, NamedTuple

from repowise.core.ingestion.framework_routes import (
    django_include_sites,
    django_inert,
    django_nestings,
    django_prefix,
    django_url_lists,
    match_paren,
)

from ..base import line_at
from ..calls import outside_comments
from ..langs import PYTHON
from .dialect import build_provider_contract
from .django import file_mount, join_prefixes
from .django_views import DjangoViews, RouteVerb
from .flask_views import _dotted, _string, parse

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# ``router = DefaultRouter()``, ``r = routers.SimpleRouter(trailing_slash=False)``.
_ROUTER_RE = re.compile(
    r"^[ \t]*(?P<var>[A-Za-z_]\w*)\s*=\s*(?:\w+\.)?\w*(?:Default|Simple)Router\s*\(",
    re.MULTILINE,
)

# ``router.register(r"users", UserViewSet)``: the registration's prefix literal.
_REGISTER_RE = re.compile(
    r"""(?<![\w.])(?P<var>[A-Za-z_]\w*)\s*\.\s*register\s*\(\s*(?:r|u)?(?P<q>['"])(?P<prefix>[^'"]*)(?P=q)"""
)

# ``urlpatterns += router.urls`` and ``urlpatterns = router.urls``: no prefix.
_BARE_URLS_RE = re.compile(
    r"^urlpatterns[ \t]*(?:\+)?=[ \t]*(?P<var>[A-Za-z_]\w*)\.urls\b", re.MULTILINE
)
# ``api_urls = router.urls`` at module level: a list another entry includes.
_URLS_ALIAS_RE = re.compile(
    r"^(?P<name>[A-Za-z_]\w*)[ \t]*=[ \t]*(?P<var>[A-Za-z_]\w*)\.urls[ \t]*(?:#.*)?$", re.MULTILINE
)
# ``urlpatterns = [...] + router.urls``: the router's urls joined onto the
# root list, so served with no prefix. A subscripted term (``router.urls[:1]``)
# serves only some of the router's routes, so it is not read as a mount.
_JOINED_URLS_RE = re.compile(r"\s*\+\s*(?P<var>[A-Za-z_]\w*)\s*\.\s*urls\b(?!\s*\[)")
# ``*router.urls`` spread into a URL list.
_SPREAD_URLS_RE = re.compile(r"\*\s*(?P<var>[A-Za-z_]\w*)\s*\.\s*urls\b")
# ``urlpatterns = [`` at module level: the root URL list of the file.
_URLPATTERNS_LIST_RE = re.compile(r"^urlpatterns[ \t]*(?::[^=\n]*)?\+?=[ \t]*\[", re.MULTILINE)


class _Registration(NamedTuple):
    var: str
    prefix: str
    offset: int
    #: The viewset as written (``views.UserViewSet``); None when not a name.
    viewset: str | None = None


def _routers(content: str) -> set[str]:
    return {m.group("var") for m in _ROUTER_RE.finditer(content)}


def _registrations(content: str, routers: set[str]) -> list[_Registration]:
    return [
        _Registration(m.group("var"), m.group("prefix").strip("^$/"), m.start())
        for m in _REGISTER_RE.finditer(content)
        if m.group("var") in routers
    ]


def _router_mounts(content: str, routers: set[str]) -> dict[str, list[str]]:
    """``{router variable: [prefix, ...]}``: where this file's URLconf serves
    ``<router>.urls``, every place it does (see the module docstring)."""
    lists = django_url_lists(content)
    roots = _root_lists(content)
    mounts: dict[str, list[str]] = {}

    def add(var: str, chains: list[list[str]], own: str | None = "") -> None:
        if var in routers and own is not None:
            for nesting in chains:
                mounts.setdefault(var, []).append(join_prefixes(*nesting, own))

    for m in _BARE_URLS_RE.finditer(content):
        if not django_inert(content, m.start()):
            add(m.group("var"), [[]])
    for _, close in roots:
        pos = close + 1
        while joined := _JOINED_URLS_RE.match(content, pos):
            add(joined.group("var"), [[]])
            pos = joined.end()

    def served(offset: int) -> list[list[str]]:
        """The prefixes around *offset*, once per way a URL list the file
        serves holds it (a list included under several prefixes); none when
        no served list holds it."""
        chains = django_nestings(lists, offset) or []
        if chains == [[]] and not any(s < offset < e for s, e in roots):
            return []
        return chains

    aliases = _urls_aliases(content)
    for site in django_include_sites(content):
        var, _, attribute = site.module.rpartition(".")
        if django_inert(content, site.offset):
            continue
        if attribute == "urls" or site.module in aliases:
            add(aliases.get(site.module, var), served(site.offset), site.prefix)
    for m in _SPREAD_URLS_RE.finditer(content):
        if not django_inert(content, m.start()):
            add(m.group("var"), served(m.start()))
    return {var: list(dict.fromkeys(found)) for var, found in mounts.items()}


def _urls_aliases(content: str) -> dict[str, str]:
    """``{name: router}`` for each module-level name bound once, to ``<router>.urls``."""
    found = [(m.group("name"), m.group("var")) for m in _URLS_ALIAS_RE.finditer(content)]
    names = [n for n, _ in found]
    return {n: v for n, v in found if n != "urlpatterns" and names.count(n) == 1}


def _served_registrations(content: str, regs: list[_Registration]) -> list[_Registration]:
    """The registrations a router's ``urls`` holds: DRF builds them once, on
    the first read of ``urls``, so a later ``register`` adds nothing; and one
    prefix registered twice is served by the first only (Django takes the first
    pattern that matches)."""
    first_read: dict[str, int] = {}
    seen: set[tuple[str, str]] = set()
    out = []
    for reg in sorted(regs, key=lambda r: r.offset):
        if reg.var not in first_read:
            m = re.search(rf"(?<![\w.]){re.escape(reg.var)}\s*\.\s*urls\b", content)
            first_read[reg.var] = m.start() if m else len(content)
        if reg.offset < first_read[reg.var] and (reg.var, reg.prefix) not in seen:
            seen.add((reg.var, reg.prefix))
            out.append(reg)
    return out


def _root_lists(content: str) -> list[tuple[int, int]]:
    """Spans of the file's module-level ``urlpatterns = [...]`` lists."""
    out = []
    for m in _URLPATTERNS_LIST_RE.finditer(content):
        close = match_paren(content, m.end() - 1, quotes="'\"", hash_comments=True)
        if close != -1:
            out.append((m.end() - 1, close))
    return out


class DrfDialect:
    name = "drf"
    extensions = PYTHON
    # A repo router subclass is imported from the repo, not from DRF; the
    # index tells whether it is one, so the text gate only asks for a
    # registration.
    requires = ("rest_framework", "register")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        views = DjangoViews.of(ctx)
        if views is None:
            return _unindexed(ctx)
        tree = parse(ctx.content) if ctx.has_any((".register",)) else None
        routers = _indexed_routers(tree, views) if tree is not None else {}
        if not routers:
            return []
        mounts = _router_mounts(ctx.content, set(routers))
        out: list[Contract] = []
        regs = _registered(ctx.content, tree, set(mounts)) if tree is not None else []
        for reg in _served_registrations(ctx.content, regs):
            view = views.view(reg.viewset) if reg.viewset else None
            routes = view.routes(routers[reg.var]) if view is not None else None
            if routes:
                out.extend(_registration_contracts(ctx, reg, mounts[reg.var], routes))
        return out


def _registration_contracts(
    ctx: ScanContext, reg: _Registration, mounts: list[str], routes: list[RouteVerb]
) -> list[Contract]:
    """One contract per verb of each route *reg* publishes, at each mount."""
    base = file_mount(ctx)
    if base is None:
        return []
    out: list[Contract] = []
    for rv in routes:
        for mount in mounts:
            path = join_prefixes(base, mount, reg.prefix)
            c = build_provider_contract(
                ctx,
                method=rv.verb,
                path_raw=join_prefixes(path, rv.tail) if rv.tail else path,
                framework="drf",
                line=line_at(ctx.content, reg.offset),
                handler=rv.handler.expression,
            )
            if c is not None:
                # Resolved here, never by the line lookup.
                c.symbol_id = rv.handler.symbol_id
                out.append(c)
    return out


def _unindexed(ctx: ScanContext) -> list[Contract]:
    """Every registration's list and detail routes as ``*``, naming no handler."""
    content = ctx.content
    routers = _routers(content) if "rest_framework" in content else set()
    if not routers:
        return []
    mounts = _router_mounts(content, routers)
    base = file_mount(ctx)
    if base is None:
        return []
    out: list[Contract] = []
    regs = list(outside_comments(ctx, _registrations(content, set(mounts))))
    for reg in _served_registrations(content, regs):
        for mount in mounts[reg.var]:
            path = join_prefixes(base, mount, reg.prefix)
            for tail in ("", "{pk}"):
                c = build_provider_contract(
                    ctx,
                    method="*",
                    path_raw=join_prefixes(path, tail) if tail else path,
                    framework="drf",
                    line=line_at(content, reg.offset),
                )
                if c is not None:
                    out.append(c)
    return out


def _indexed_routers(tree: ast.Module, views: DjangoViews) -> dict[str, dict[int, dict[str, str]]]:
    """``{variable: verbs its router class adds}`` per module-level name bound
    once, to a router class this reads."""
    out: dict[str, dict[int, dict[str, str]]] = {}
    for var, values in _module_bindings(tree).items():
        call = values[0] if len(values) == 1 else None
        ctor = _dotted(call.func) if isinstance(call, ast.Call) else None
        extra = views.router(ctor) if ctor else None
        if extra is not None and not _touched(tree, var):
            out[var] = extra
    return out


def _module_bindings(tree: ast.Module) -> dict[str, list[ast.expr]]:
    """Every value a module-level assignment binds to each plain name."""
    built: dict[str, list[ast.expr]] = {}
    for stmt in tree.body:
        if not isinstance(stmt, ast.Assign | ast.AnnAssign) or stmt.value is None:
            continue
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for t in targets:
            if isinstance(t, ast.Name):
                built.setdefault(t.id, []).append(stmt.value)
    return built


def _touched(tree: ast.Module, var: str) -> bool:
    """Whether the file reaches into the router's ``routes`` (``router.routes...``)."""
    return any(
        isinstance(n, ast.Attribute) and n.attr == "routes" and _dotted(n.value) == var
        for n in ast.walk(tree)
    )


def _registered(content: str, tree: ast.Module, routers: set[str]) -> list[_Registration]:
    """``var.register("prefix", ViewSet, ...)`` calls on *routers*, prefix and
    viewset read as written; a prefix that is no literal path is left out."""
    starts = _line_starts(content)
    found = (_registration(n, routers, starts) for n in _module_calls(tree))
    return sorted((r for r in found if r is not None), key=lambda r: r.offset)


def _module_calls(node: ast.AST) -> list[ast.Call]:
    """Calls the module runs on import: none inside a function, class or lambda,
    whose names (a local ``router``) may be other objects."""
    out: list[ast.Call] = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda):
            continue
        if isinstance(child, ast.Call):
            out.append(child)
        out.extend(_module_calls(child))
    return out


def _registration(node: ast.Call, routers: set[str], starts: list[int]) -> _Registration | None:
    func = node.func
    if not (isinstance(func, ast.Attribute) and func.attr == "register"):
        return None
    var = _dotted(func.value)
    raw = _string(node.args[0]) if node.args else None
    prefix = django_prefix(raw, "re_path") if raw is not None else None
    if var not in routers or prefix is None or len(node.args) < 2:
        return None
    # The line's start: `col_offset` counts bytes, not characters.
    return _Registration(var, prefix.strip("/"), starts[node.lineno - 1], _dotted(node.args[1]))


def _line_starts(content: str) -> list[int]:
    starts = [0]
    starts.extend(i + 1 for i, c in enumerate(content) if c == "\n")
    return starts


__all__ = ["DrfDialect"]
