"""aiohttp server HTTP provider dialect: ``web.get``, ``@routes.get`` and ``router.add_get``.

Three spellings register a route with a literal path:

* ``web.get("/users", handler)`` inside ``app.add_routes([...])``, and
  ``web.route("GET", "/users", handler)``;
* ``@routes.get("/users")`` and ``@routes.route("GET", "/users")`` on a
  ``web.RouteTableDef()`` binding;
* ``app.router.add_get("/users", handler)`` and ``add_route("GET", ...)``.

``web.view``, ``@routes.view`` and ``add_view`` name no method and are recorded as
``*``. An explicit ``"VIEW"`` is a literal HTTP method.

Ceilings: ``add_subapp("/api", sub)`` mounts are not followed, so a sub-application's
routes are published without their prefix; ``add_resource("/x").add_route(...)``
and a path held in a variable are not read.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from ..base import line_at
from ..calls import outside_comments
from ..langs import PYTHON
from .dialect import METHODS, build_provider_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_VERBS = rf"{METHODS}|head|options"
_PATH = r"""\s*(?:r|u)?(?P<q>['"])(?P<path>[^'"]*)(?P=q)"""
_ROUTE_ARGS = r"""\s*\(\s*(?P<vq>['"])(?P<method>\w+|\*)(?P=vq)\s*,""" + _PATH

# ``web.get("/p", h)`` and ``web.view("/p", h)``.
_WEB_VERB_RE = re.compile(
    rf"(?<![\w.])web\s*\.\s*(?P<verb>{_VERBS}|view)\s*\({_PATH}", re.IGNORECASE
)
# ``web.route("GET", "/p", h)`` and ``router.add_route("GET", "/p", h)``.
_ROUTE_RE = re.compile(r"(?:(?<![\w.])web\s*\.\s*route|\.\s*add_route)" + _ROUTE_ARGS)
# ``app.router.add_get("/p", h)`` and ``router.add_view("/p", h)``.
_ADD_RE = re.compile(rf"\.\s*add_(?P<verb>{_VERBS}|view)\s*\({_PATH}", re.IGNORECASE)
# ``routes = web.RouteTableDef()``, then ``@routes.get("/p")``.
_TABLE_RE = re.compile(
    r"^[ \t]*(?P<var>[A-Za-z_]\w*)\s*=\s*web\s*\.\s*RouteTableDef\s*\(", re.MULTILINE
)


class _Route(NamedTuple):
    method: str
    path: str
    offset: int


def _method(match: re.Match[str]) -> str:
    if "method" in match.re.groupindex:
        return match.group("method").upper()
    verb = match.group("verb").upper()
    return "*" if verb == "VIEW" else verb


def _routes(content: str) -> list[_Route]:
    patterns = [_WEB_VERB_RE, _ROUTE_RE, _ADD_RE]
    # Each pattern scans the whole file, even when separate functions reuse a name.
    for name in dict.fromkeys(_TABLE_RE.findall(content)):
        prefix = rf"@\s*{re.escape(name)}\s*\.\s*"
        patterns.append(re.compile(prefix + rf"(?i:(?P<verb>{_VERBS}|view)\s*\({_PATH})"))
        patterns.append(re.compile(prefix + "route" + _ROUTE_ARGS + r"(?=\s*[,)])"))
    return [
        _Route(_method(m), m.group("path"), m.start())
        for regex in patterns
        for m in regex.finditer(content)
    ]


class AiohttpWebDialect:
    name = "aiohttp"
    extensions = PYTHON
    requires = ("aiohttp",)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        out: list[Contract] = []
        for route in outside_comments(ctx, _routes(ctx.content)):
            c = build_provider_contract(
                ctx,
                method=route.method,
                path_raw=route.path,
                framework="aiohttp",
                line=line_at(ctx.content, route.offset),
            )
            if c is not None:
                out.append(c)
        return out
