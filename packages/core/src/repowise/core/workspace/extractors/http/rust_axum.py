"""Rust HTTP provider dialect.

Covers the route-declaration shapes used by the common Rust web frameworks:

* **Axum** — ``.route("/path", get(handler))``, including method routers that
  chain several verbs (``get(h).post(h2)``). Recognised by
  ``ingestion.framework_routes``, shared with the graph-edge builder that reads
  the same call for its handler argument;
* **utoipa-axum** — ``.routes(routes!(handler))``, with the path and the verb in the
  handler's ``#[utoipa::path(get, path = "/path")]`` (:mod:`.rust_utoipa`);
* **Actix-web** — ``.route("/path", web::get().to(handler))`` and
  ``web::resource("/path").route(web::get().to(handler))``;
* **Actix-web / Rocket** — attribute-macro routes (``#[get("/path")]``). Both write
  the same macro, so the file's own mention of a crate says which one it is.

Warp's filter-combinator routing (``warp::path!(...)``) has no stable literal
path to anchor on and is intentionally not modelled here.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import actix_routes, axum_routes
from repowise.core.rust_test_code import rust_test_line_ranges

from ..base import line_at
from ..calls import code_matches, outside_comments
from ..langs import RUST
from .dialect import build_provider_contract
from .rust_mounts import MOUNT_TOKENS, Routers, collect
from .rust_utoipa import utoipa_routes

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

# Actix-web / Rocket attribute macros: #[get("/path")], #[rocket::post("/path", ...)].
_RUST_ATTR_ROUTE_RE = re.compile(
    r"""#\[\s*(?:(?:actix_web|rocket)::)?(get|post|put|delete|patch|head|options)\s*\(\s*["']([^"']*)["']""",
    re.IGNORECASE,
)


# Rocket's path parameters: ``<id>`` and ``<path..>``.
_ROCKET_PARAM_RE = re.compile(r"<(\w+)(?:\.\.)?>")

# A crate the file names, as in ``use actix_web::get`` or ``#[macro_use] extern crate rocket``.
_MACRO_CRATE_RE = re.compile(r"\b(actix_web|rocket)\b")
_MACRO_FRAMEWORKS = {"actix_web": "actix", "rocket": "rocket"}


def _macro_framework(ctx: ScanContext) -> str:
    """Whose ``#[get]`` *ctx* writes; ``rust-attr`` when it names neither crate, or both."""
    named = {m.group(1) for m in code_matches(ctx, _MACRO_CRATE_RE)}
    return _MACRO_FRAMEWORKS[named.pop()] if len(named) == 1 else "rust-attr"


class RustAxumDialect:
    name = "rust-axum"
    extensions = RUST
    requires = ("route", "#[")
    mount_requires = MOUNT_TOKENS

    def collect_mounts(self, ctx: ScanContext) -> dict[str, str]:
        """The routers, scopes and handlers the file puts under a prefix."""
        return collect(ctx)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        content = ctx.content
        out: list[Contract] = []
        routers = Routers(ctx)
        left_out: list[int] = []  # located, under a prefix nobody can read

        # One call site yields a match per verb, so collapse repeats of a verb.
        seen: set[tuple[int, str]] = set()
        for framework, routes in (
            ("axum", axum_routes(content)),
            ("actix", actix_routes(content)),
            ("axum", utoipa_routes(content, routers)),
        ):
            for route in outside_comments(ctx, routes):
                # `on(MethodFilter::GET, h)` names no literal verb.
                if route.verb == "ON" or (route.offset, route.verb) in seen:
                    continue
                seen.add((route.offset, route.verb))
                path = routers.served(route.offset, route.path)
                if path is None:
                    left_out.append(route.offset)
                    continue
                c = build_provider_contract(
                    ctx,
                    method=route.verb,
                    path_raw=path,
                    framework=framework,
                    line=line_at(content, route.offset),
                    handler=route.handler,
                )
                if c is not None:
                    out.append(c)

        # Actix-web / Rocket attribute macros.
        macros = list(code_matches(ctx, _RUST_ATTR_ROUTE_RE))
        framework = _macro_framework(ctx) if macros else ""
        for m in macros:
            path = routers.served_macro(m.start(), _ROCKET_PARAM_RE.sub(r"{\1}", m.group(2)))
            if path is None:
                left_out.append(m.start())
                continue
            c = build_provider_contract(
                ctx,
                method=m.group(1).upper(),
                path_raw=path,
                framework=framework,
                line=line_at(content, m.start()),
            )
            if c is not None:
                out.append(c)

        tests = rust_test_line_ranges(content) if left_out else []
        for offset in left_out:
            line = line_at(content, offset)
            if not any(first <= line <= last for first, last in tests):
                ctx.note_unresolved(offset)
        return out
