"""Axum routes registered with ``routes!`` of utoipa-axum.

The path and the verbs stand in the ``#[utoipa::path(...)]`` above the handler, and
``OpenApiRouter::new().routes(routes!(list, create))`` serves it. The attribute alone is
documentation, also put on handlers that Actix, Rocket or a plain ``.route(...)`` serve, so
only a function that a ``routes!`` names is a route.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import RouteMatch
from repowise.core.rust_test_code import rust_code

from .rust_attributes import FUNCTION_RE, attribute_args, attributed, literal
from .rust_mounts import _ROUTES_RE, _close

if TYPE_CHECKING:
    from collections.abc import Iterator

    from .rust_mounts import Routers

# Rocket has a `routes!` of its own.
_CRATE_RE = re.compile(r"\b(?:utoipa_axum|OpenApiRouter)\b")
_PATH_ATTR_RE = re.compile(r"#\s*(?P<open>\[)\s*utoipa\s*::\s*path\s*(?P<paren>\()")
_HANDLER_RE = re.compile(r"(?P<path>\w+(?:\s*::\s*\w+)*)\s*(?:,|$)")
_VERBS = ("get", "post", "put", "delete", "options", "head", "patch", "trace")


def utoipa_routes(content: str, routers: Routers) -> Iterator[RouteMatch]:
    """Each handler a ``routes!`` in *content* names, once per verb of its attribute.

    A path that is not a literal is None. A handler of another file is not followed, and
    one with two attributes that differ (a function written once per feature) is left out.
    """
    code = rust_code(content)
    if "routes!" not in code or not _CRATE_RE.search(code):
        return
    documented = _documented(content, code)
    for handler, offset, opened in _registered(code):
        starts = routers.functions(handler, offset)
        found = {documented[start] for start in starts if start in documented}
        path, verbs = found.pop() if len(found) == 1 else (None, ())
        for verb in verbs:
            yield RouteMatch(
                verb=verb.upper(),
                path=path,
                receiver=None,
                handler=handler.removeprefix("self::"),
                offset=offset,
                paren_offset=opened,
            )


def _registered(code: str) -> Iterator[tuple[str, int, int]]:
    """Each handler a ``routes!`` names, where it does, and where the macro's bracket is."""
    for macro in _ROUTES_RE.finditer(code):
        opened = macro.start("open")
        for named in _HANDLER_RE.finditer(code, macro.end(), _close(code, opened)):
            yield "".join(named["path"].split()), named.start(), opened


def _documented(content: str, code: str) -> dict[int, tuple[str | None, tuple[str, ...]]]:
    """The path and verbs of each function with a ``#[utoipa::path(...)]``, by its offset."""
    out: dict[int, tuple[str | None, tuple[str, ...]]] = {}
    for attr in _PATH_ATTR_RE.finditer(code):
        function = attributed(content, attr.start("open"), FUNCTION_RE)
        if function is not None:
            args = dict(attribute_args(content, attr.start("paren")))
            out[function.start("fn")] = _path(args), _verbs(args)
    return out


def _path(args: dict[str, str]) -> str | None:
    """The path the attribute gives, None when part of it is not a literal."""
    path, context = literal(args.get("path")), literal(args.get("context_path", '""'))
    return None if path is None or context is None else (context + path or "/")


def _verbs(args: dict[str, str]) -> tuple[str, ...]:
    written = re.findall(r"\w+", args["method"]) if "method" in args else args
    return tuple(verb for verb in _VERBS if verb in written)
