"""Django HTTP provider dialect — ``urls.py`` URLconf entries.

The entry is recognised by ``ingestion.framework_routes``, shared with the
graph-edge builder that reads the same entry for its view expression.

A URLconf names no method, so a route is recorded as ``*`` (as the Go
dialect does for ``HandleFunc``) unless its view names its verbs: a class-based
view's verb methods, or a function view's ``@api_view([...])`` or
``@require_http_methods([...])``. Prefixes come from ``include(...)`` in another
URLconf, resolved through the orchestrator's repo-wide mount map.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import (
    DJANGO_UNSERVED,
    RouteMatch,
    django_include_sites,
    django_inert,
    django_nesting,
    django_nestings,
    django_routes,
    django_url_lists,
    is_literal_path,
    match_paren,
)

from ..base import line_at
from ..calls import outside_comments
from ..langs import PYTHON
from .dialect import build_provider_contract
from .django_views import DjangoViews, RouteVerb
from .fastapi import _python_imports
from .mounts import compose_prefix

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# Namespaced so a dotted module cannot collide with another dialect's router
# variable in the one mount map they share.
_MOUNT_PREFIX = "django:"

# `path`/`url`/`re_path` are ordinary names, so the file has to prove they are
# Django's before its calls become endpoints. Not a `urls.py` filename gate:
# `ModelAdmin.get_urls` builds a real URLconf from `options.py`, and Django's
# own admin publishes most of its surface that way.
_DJANGO_URLS_IMPORT = ("django.urls", "django.conf.urls")


def _module_suffixes(rel_path: str) -> list[str]:
    """Dotted modules ``rel_path`` could be imported as, longest first.

    ``include()`` names a module relative to whichever directory is on the path,
    which is not always the repo root, so the match is by suffix.
    """
    parts = rel_path.removesuffix(".py").split("/")
    return [".".join(parts[i:]) for i in range(len(parts))]


class DjangoDialect:
    name = "django"
    extensions = PYTHON
    requires = _DJANGO_URLS_IMPORT

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        """``include("api.urls")`` mounts declared in the file, keyed by module.

        An include inside another include's URL list is served under that
        list's prefix too; one under a prefix this cannot read mounts the
        module at :data:`DJANGO_UNSERVED`, which refuses its routes.
        """
        lists = django_url_lists(ctx.content)
        imports: dict[str, tuple[str, str | None]] | None = None
        out: dict[str, str] = {}
        for site in django_include_sites(ctx.content):
            if django_inert(ctx.content, site.offset):
                continue
            if imports is None:
                imports = _python_imports(ctx.content)
            module = _imported_module(ctx.rel_path, site.module, imports)
            nesting = django_nesting(lists, site.offset)
            if nesting is None or site.prefix is None:
                out[_MOUNT_PREFIX + module] = DJANGO_UNSERVED
            else:
                out[_MOUNT_PREFIX + module] = join_prefixes(*nesting, site.prefix)
        return out

    def extract(self, ctx: ScanContext) -> list[Contract]:
        mount = file_mount(ctx)
        if mount is None:
            return []
        lists = django_url_lists(ctx.content)
        views = DjangoViews.of(ctx)
        out: list[Contract] = []
        for route in outside_comments(ctx, django_routes(ctx.content)):
            # No chain under a regex prefix: no one path.
            for nesting in django_nestings(lists, route.offset) or ():
                path = join_prefixes(mount, *nesting, route.path or "") or "/"
                out.extend(_route_contracts(ctx, views, route, path))
        return out


def _route_contracts(
    ctx: ScanContext, views: DjangoViews | None, route: RouteMatch, path: str
) -> list[Contract]:
    """The rows one URLconf entry serves at *path*: one per verb its view
    names, else one ``*`` row."""
    line = line_at(ctx.content, route.offset)
    verbs = _class_view_verbs(ctx, views, route) or _function_view_verbs(views, route)
    if verbs is not None:
        return _verb_contracts(ctx, path, line, verbs)
    # Calls such as `login_required(view)` name the wrapper, not the view.
    handler = None if route.handler_call else route.handler
    sym = views.function(handler) if views is not None and handler else None
    if views is not None:
        # An unresolved import must not fall back to a same-named repo function.
        handler = sym.qualified_name if sym is not None else None
    c = build_provider_contract(
        ctx,
        method="*",
        path_raw=path,
        framework="django",
        line=line,
        handler=handler,
    )
    if c is not None and sym is not None:
        c.symbol_id = sym.symbol_id
    return [c] if c is not None else []


def _imported_module(rel_path: str, expr: str, imports: dict[str, tuple[str, str | None]]) -> str:
    """The dotted module *expr* names through the file's imports.

    ``include(shop_urls)`` after ``from shop import urls as shop_urls`` (or
    ``import shop.urls as shop_urls``) includes ``shop.urls``; a relative
    import is read against the file's own package. Anything not imported is
    returned as written.
    """
    head, _, rest = expr.partition(".")
    if head not in imports:
        return expr
    module, name = imports[head]
    dots = len(module) - len(module.lstrip("."))
    if dots:
        package = rel_path.split("/")[:-1]
        package = package[: len(package) - (dots - 1)] if dots > 1 else package
        module = ".".join([*package, module[dots:]] if module[dots:] else package)
    parts = [module, name, rest] if name else [module, rest]
    return ".".join(p for p in parts if p)


def file_mount(ctx: ScanContext) -> str | None:
    """Where another URLconf's ``include()`` of this module serves it, ``""``
    when none does, None when it is served under a prefix no path names."""
    mount = next(
        (
            p
            for m in _module_suffixes(ctx.rel_path)
            if (p := ctx.mounts.get(_MOUNT_PREFIX + m)) is not None
        ),
        "",
    )
    return None if mount == DJANGO_UNSERVED else mount


def join_prefixes(*parts: str) -> str:
    """*parts* stitched outermost first, as :func:`compose_prefix` stitches two."""
    path = ""
    for part in parts:
        path = compose_prefix(path, part)
    return path


def _class_view_verbs(
    ctx: ScanContext, views: DjangoViews | None, route: RouteMatch
) -> list[RouteVerb] | None:
    """``View.as_view()``'s verbs and the methods answering them, or None when
    the entry is no class-based view this reads (it keeps its ``*`` row).

    ``as_view()`` with arguments may set ``http_method_names`` or (a viewset)
    map verbs itself, so only a bare call is read.
    """
    handler = route.handler or ""
    if views is None or not route.handler_call or not handler.endswith(".as_view"):
        return None
    if not is_literal_path(route.path or ""):
        return None  # a pattern matching many paths keeps its one `*` row
    opened = ctx.content.find("(", ctx.content.find(handler, route.paren_offset) + len(handler))
    close = match_paren(ctx.content, opened, quotes="'\"", hash_comments=True)
    if close == -1 or ctx.content[opened + 1 : close].strip():
        return None
    view = views.view(handler.removesuffix(".as_view"))
    return view.verbs() if view is not None else None


def _function_view_verbs(views: DjangoViews | None, route: RouteMatch) -> list[RouteVerb] | None:
    """A function view's verbs from its ``@api_view([...])`` or
    ``@require_http_methods([...])``, or None (it keeps its ``*`` row)."""
    handler = route.handler
    if views is None or route.handler_call or not handler or handler.endswith(".as_view"):
        return None
    if not is_literal_path(route.path or ""):
        return None  # a pattern matching many paths keeps its one `*` row
    return views.function_verbs(handler)


def _verb_contracts(
    ctx: ScanContext, path: str, line: int, verbs: list[RouteVerb]
) -> list[Contract]:
    out: list[Contract] = []
    for rv in verbs:
        c = build_provider_contract(
            ctx,
            method=rv.verb,
            path_raw=compose_prefix(path, rv.tail) if rv.tail else path,
            framework="django",
            line=line,
            handler=rv.handler.expression,
        )
        if c is not None:
            # Resolved here, never by the line lookup.
            c.symbol_id = rv.handler.symbol_id
            out.append(c)
    return out
