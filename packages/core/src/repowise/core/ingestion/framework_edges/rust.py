"""Axum / Actix / Rocket (Rust) router convention edges.

The regexes find where a router is given a function by name. The engine that answers
Rust calls says which function that is. The axum ``.route(...)`` recogniser lives in
``ingestion.framework_routes``, shared with the contract extractor that reads the same
call for its path. The builder regex here also reads
``web::resource("/x").route(web::get().to(h))``, which holds no path in the ``.route``
call.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from ..call_receiver_typing.rust_scope import rust_call_engine
from ..framework_routes import axum_routes
from ..resolution_containment import resolve_contained
from ..resolvers import ResolverContext
from ..resolvers.rust_workspace import get_or_build_cargo_workspace_index
from ..source_text import source_bytes
from .base import (
    DetectionContext,
    FrameworkHandler,
    _add_edge_if_new,
)

if TYPE_CHECKING:
    import networkx as nx


_RUST_ACTIX_TO_RE = re.compile(
    r"web::\s*(?:get|post|put|delete|patch|head)\(\)\s*\.\s*to\s*\(\s*([\w:]+)\s*\)"
)
_RUST_ACTIX_SERVICE_RE = re.compile(r"\.\s*service\s*\(\s*([\w:]+)\s*\)")
_RUST_SCOPE_CONFIGURE_RE = re.compile(r"\.\s*configure\s*\(\s*([\w:]+)\s*\)")
_RUST_NEST_RE = re.compile(r"\.\s*nest\s*\(\s*[\"'][^\"']*[\"']\s*,\s*([\w:]+)\s*\)")
_RUST_LAYER_RE = re.compile(
    r"\.\s*layer\s*\(\s*(?:axum::middleware::from_fn\s*\(\s*)?([\w:]+)\s*\)"
)
_RUST_FALLBACK_RE = re.compile(r"\.\s*fallback\s*\(\s*([\w:]+)\s*\)")
_RUST_WITH_STATE_RE = re.compile(r"\.\s*with_state\s*\(\s*([\w:]+)\s*\)")
_RUST_ROCKET_MOUNT_RE = re.compile(
    r"\.\s*mount\s*\(\s*[\"'][^\"']*[\"']\s*,\s*routes!\s*\[([^\]]+)\]"
)
_HANDLER_RES = (
    _RUST_ACTIX_TO_RE,
    _RUST_ACTIX_SERVICE_RE,
    _RUST_SCOPE_CONFIGURE_RE,
    _RUST_NEST_RE,
    _RUST_LAYER_RE,
    _RUST_FALLBACK_RE,
    _RUST_WITH_STATE_RE,
)
_RUST_PATH_RE = re.compile(r"\w+(?:::\w+)*")


def _has_rust_router_imports(parsed_files: dict[str, Any]) -> bool:
    for parsed in parsed_files.values():
        if parsed.file_info.language != "rust":
            continue
        for imp in parsed.imports:
            mp = imp.module_path
            if mp.startswith(("axum", "actix_web", "actix-web", "rocket")):
                return True
    return False


def _handler_offsets(text: str) -> set[int]:
    """Where the name of each function that *text* gives to a router starts."""
    handlers = [
        (route.handler_offset, route.handler)
        for route in axum_routes(text)
        if route.handler and route.handler_offset is not None
    ]
    handlers += [(m.start(1), m[1]) for regex in _HANDLER_RES for m in regex.finditer(text)]
    # Rocket's routes![] lists several handlers.
    handlers += [
        (mount.start(1) + m.start(), m[0])
        for mount in _RUST_ROCKET_MOUNT_RE.finditer(text)
        for m in _RUST_PATH_RE.finditer(mount[1])
    ]
    return {offset + path.rfind(":") + 1 for offset, path in handlers}


def _add_rust_router_edges(
    graph: nx.DiGraph,
    parsed_files: dict[str, Any],
    ctx: ResolverContext,
    path_set: set[str],
) -> int:
    sites: dict[str, set[int]] = {}
    for path, parsed in parsed_files.items():
        if parsed.file_info.language == "rust":
            source = source_bytes(path, parsed.file_info.abs_path, ctx.source_map)
            text = source.decode("utf-8", "surrogateescape")
            offsets = _handler_offsets(text)
            if offsets:
                # The engine keys by byte.
                sites[path] = {len(text[:at].encode("utf-8", "surrogateescape")) for at in offsets}
    if not sites:
        return 0

    crates = get_or_build_cargo_workspace_index(ctx)
    engine = rust_call_engine(
        parsed_files, lambda name, path: crates.lookup(name, path) if crates else None
    )
    named: dict[str, set[str]] = {}
    try:
        for path, offsets in sites.items():
            # Only logged: this pass has no list of failures to add to.
            answers = resolve_contained([], "framework", path, engine.answers, path) or {}
            named[path] = {
                symbol
                for offset in offsets & answers.keys()
                for symbol in answers[offset].symbols
            }
    finally:
        engine.close()
    functions = {
        sym.id: path
        for path, parsed in parsed_files.items()
        for sym in parsed.symbols
        if sym.kind in ("function", "method")
    }
    count = 0
    for path, symbols in named.items():
        for target in sorted({functions[s] for s in symbols if s in functions}):
            if target in path_set and _add_edge_if_new(graph, path, target):
                count += 1
    return count


class _RustRouterHandler:
    def detect(self, dctx: DetectionContext) -> bool:
        return _has_rust_router_imports(dctx.parsed_files)

    def add_edges(
        self,
        graph: nx.DiGraph,
        parsed_files: dict[str, Any],
        ctx: ResolverContext,
        path_set: set[str],
    ) -> int:
        return _add_rust_router_edges(graph, parsed_files, ctx, path_set)


HANDLERS: list[FrameworkHandler] = [_RustRouterHandler()]
