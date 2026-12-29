"""The routes an API contract page lists, from the ones the run holds.

A route's full path can move without its file: the prefix is often written where
the router is mounted. The page keeps a digest of its routes, so an update
renders it again when they changed, wherever the edit was.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from .models import compute_page_id

API_ROUTES_KEY = "routes_digest"

#: ``(METHOD /full/path, handler)``; the handler is empty when it is written inline.
ServedRoute = tuple[str, str]


def served_routes(graph_builder: Any) -> dict[str, list[ServedRoute]] | None:
    """The routes each file registers, in file order. None when the run holds none to ask."""
    held = getattr(graph_builder, "held_routes", None)
    if held is None:
        return None
    served: dict[str, dict[ServedRoute, None]] = {}
    for r in sorted(held.routes, key=lambda r: (r.file_path, r.line, r.method, r.path)):
        handler = r.handler or (r.handler_symbol_id or "").rpartition("::")[2]
        served.setdefault(r.file_path, {})[(f"{r.method} {r.path}", handler)] = None
    return {path: list(routes) for path, routes in served.items()}


def routes_digest(routes: Iterable[ServedRoute]) -> str:
    """Empty for no routes, as on a page written before routes were listed."""
    text = "\n".join("\t".join(route) for route in routes)
    return hashlib.sha256(text.encode()).hexdigest()[:16] if text else ""


def pages_with_moved_routes(
    graph_builder: Any, paths: Iterable[str], prior_pages: Mapping[str, Any]
) -> set[str]:
    """Ids of the stored API contract pages of *paths* that list other routes than the run holds."""
    served = served_routes(graph_builder)
    if served is None:
        return set()
    ids = {compute_page_id("api_contract", path): path for path in paths}
    return {
        page_id
        for page_id, path in ids.items()
        if page_id in prior_pages
        and prior_pages[page_id].metadata.get(API_ROUTES_KEY, "")
        != routes_digest(served.get(path, ()))
    }
