"""Routes of poem-openapi: ``#[oai(path = "/pets", method = "get")]`` on a method of an
``impl`` block marked ``#[OpenApi]``.

The block may put a ``prefix_path`` before all of them. ``#[oai(...)]`` also describes
responses, fields and parameters, so only one with a path and a method, on a function of
such a block, is a route.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import RouteMatch
from repowise.core.rust_test_code import rust_code, rust_item_end

from .mounts import compose_prefix
from .rust_attributes import FUNCTION_RE, attribute_args, attributed, literal

if TYPE_CHECKING:
    from collections.abc import Iterator

_BLOCK_RE = re.compile(
    r"#\s*(?P<open>\[)\s*(?:poem_openapi\s*::\s*)?OpenApi\s*(?:(?P<paren>\()|\])"
)
_IMPL_RE = re.compile(r"\s*(?:unsafe\s+)?impl\b")
_ROUTE_RE = re.compile(r"#\s*(?P<open>\[)\s*oai\s*(?P<paren>\()")
_VERBS = frozenset({"get", "post", "put", "delete", "head", "options", "patch", "trace"})


def poem_routes(content: str) -> Iterator[RouteMatch]:
    """Each route of the ``#[OpenApi]`` blocks in *content*, once per ``method``.

    The path is None when it, or the ``prefix_path`` of its block, cannot be read.
    """
    code = rust_code(content)
    for start, end, prefix in _blocks(content, code):
        for route in _ROUTE_RE.finditer(code, start, end):
            method = attributed(content, route.start("open"), FUNCTION_RE)
            args = attribute_args(content, route.start("paren"))
            written = dict(args)
            if method is None or "path" not in written:
                continue
            path = literal(written["path"])
            served = None if prefix is None or path is None else compose_prefix(prefix, path)
            for verb in _verbs(args):
                yield RouteMatch(
                    verb=verb.upper(),
                    path=served,
                    receiver=None,
                    handler=method["name"],
                    offset=route.start(),
                    paren_offset=route.start("paren"),
                )


def _blocks(content: str, code: str) -> Iterator[tuple[int, int, str | None]]:
    """Where each ``#[OpenApi]`` block starts and ends, and its prefix, None when that is
    not a literal."""
    for block in _BLOCK_RE.finditer(code):
        body = attributed(content, block.start("open"), _IMPL_RE)
        if body is not None:
            args = attribute_args(content, block.start("paren")) if block["paren"] else ()
            prefix = literal(dict(args).get("prefix_path", '""'))
            yield body.end(), rust_item_end(code, body.end()), prefix


def _verbs(args: list[tuple[str, str]]) -> list[str]:
    """The verbs of an ``#[oai(...)]``, which may have more than one ``method``."""
    written = [literal(value) for name, value in args if name == "method"]
    return [verb for verb in written if verb in _VERBS]
