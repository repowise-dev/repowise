"""Next.js HTTP provider dialect: App Router ``app/**/route.ts`` and Pages Router
``pages/api/**``.

Unique among the dialects here in reading no route call at all: Next.js takes
the path from the file's own location. The App Router takes the verb from the
name of each exported handler; a Pages Router handler serves the verbs it
compares ``req.method`` against, or every verb (``*``) when it compares none.
Both conventions are derived in ``ingestion``, shared with the graph-edge
builder that uses the same convention test to find files loaded without an
import.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import (
    HTTP_METHODS,
    next_listed_handlers,
    next_route_path,
    next_route_verbs,
)
from repowise.core.ingestion.framework_routes_js import js_imports
from repowise.core.ingestion.framework_routes_next_pages import (
    next_pages_api_path,
    next_pages_api_verbs,
)

from ..base import line_at
from ..langs import JS_TS
from .dialect import build_provider_contract

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_ANY_VERB = HTTP_METHODS | {"*"}


class NextAppDialect:
    name = "next-app"
    extensions = JS_TS
    # `module.exports =` serves a Pages Router handler from plain JS.
    requires = ("export", "module.exports")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        path = next_route_path(ctx.rel_path)
        framework = "next-app"
        if path is not None:
            verbs = next_route_verbs(ctx.content)
        else:
            path = next_pages_api_path(ctx.rel_path)
            framework = "next-pages"
            verbs = (next_pages_api_verbs(ctx.content) or []) if path is not None else []
        # A verb exported under another name (``export { handler as GET }``) says
        # which; one exported as itself is found by its line.
        listed = _listed_handlers(ctx) if framework == "next-app" else {}
        out: list[Contract] = []
        for verb, offset in verbs:
            if verb not in _ANY_VERB:
                continue
            line = line_at(ctx.content, offset)
            c = build_provider_contract(
                ctx,
                method=verb,
                path_raw=path,
                framework=framework,
                line=line,
                handler=listed.get((verb, line)),
            )
            if c is not None:
                out.append(c)
        return out


def _listed_handlers(ctx: ScanContext) -> dict[tuple[str, int], str]:
    """``(verb, line) -> local name`` of each verb an export list or alias exports.

    Without a verb a line exports twice, or a local another module declares:
    a function of the same name here is not it.
    """
    found: dict[tuple[str, int], set[str]] = {}
    for verb, local, offset in next_listed_handlers(ctx.content):
        found.setdefault((verb, line_at(ctx.content, offset)), set()).add(local)
    if not found:
        return {}
    imported = js_imports(ctx.content)
    return {
        key: local
        for key, (local, *others) in found.items()
        if not others and local not in imported
    }
