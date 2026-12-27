"""Spring functional routes, Java and Kotlin: ``RouterFunctions.route()``.

``route().GET("/orders", h::list).path("/api", b -> b.POST("/x", h::add)).build()``
registers routes on a builder, for Spring MVC and WebFlux alike. Read here are
the chain after ``route()`` and, by lambda scope, the chains on the builder that
``path`` and ``nest`` hand to a lambda.

A path that is not a literal or a constant of the file is skipped, and so is
every route below a prefix that cannot be read. ``GET(handler)``, with no path,
serves the enclosing ``path``.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import HTTP_METHODS

from ..base import line_at
from ..calls import code_matches, file_strings
from ..langs import JAVA, KOTLIN
from ..strings import call_arguments, match_paren
from .dialect import build_provider_contract
from .lambda_routes import PrefixScope, block_end, enclosing_prefix, trailing_block
from .mounts import compose_prefix

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext
    from ..calls import FileStrings

_ROUTE_RE = re.compile(r"(?<![\w.$])(?:RouterFunctions\s*\.\s*)?route\s*\(\s*\)")
# A link of the builder's chain, past any comment before it: `.GET(`, `.path(`.
_LINK_RE = re.compile(r"(?:\s|//[^\n]*|/\*.*?\*/)*\.\s*([A-Za-z_]\w*)\s*(?=[({])", re.DOTALL)
# `nest(` in a chain and the static `RouterFunctions.nest(` prefix the same way.
_NEST_RE = re.compile(r"(?<![\w$])nest\s*\(")
_LAMBDA_PARAM_RE = re.compile(r"([A-Za-z_]\w*)\s*\)?\s*->")
_PATH_PREDICATE_RE = re.compile(r"(?:RequestPredicates\s*\.\s*)?path\s*\((.*)\)", re.DOTALL)
# Predicates that say nothing of the path.
_PATHLESS_PREDICATE_RE = re.compile(
    r"(?:RequestPredicates\s*\.\s*)?(?:accept|contentType|headers|param|queryParam)\s*\([^()]*\)"
)
# A method of the file that returns the nested routes: `this::orders`, `() -> orders()`.
_NAMED_ROUTES_RE = re.compile(r"(?:\(\s*\)\s*->\s*|this\s*::\s*)?([A-Za-z_]\w*)\s*(?:\(\s*\))?")


class _Reader:
    """The routes one file registers, by the offset of their verb."""

    def __init__(self, ctx: ScanContext, strings: FileStrings) -> None:
        self.ctx = ctx
        self.content = ctx.content
        self.strings = strings
        self.scopes: list[PrefixScope] = []
        self.routes: dict[int, tuple[str, str]] = {}

    def _literal(self, expr: str) -> str | None:
        text = self.strings.text(expr)
        return None if text is None or "${" in text else text

    def _call(self, opener: int) -> tuple[list[str], int, int] | None:
        """Arguments, trailing-block offset (or -1) and last index of a call."""
        content = self.content
        args: list[str] = []
        close = opener - 1
        if content[opener] == "(":
            close = match_paren(content, opener)
            if close < 0:
                return None
            args = call_arguments(content, opener, close) or []
        block = trailing_block(content, close + 1)
        end = block_end(content, block) if block >= 0 else close
        return None if end < 0 else (args, block, end)

    def follow(self, pos: int) -> None:
        """Read the builder calls chained from *pos* on."""
        while (link := _LINK_RE.match(self.content, pos)) is not None:
            call = self._call(link.end())
            if call is None:
                return
            args, block, end = call
            name = link.group(1)
            if name in HTTP_METHODS:
                self._read_verb(link.start(1), name, args, block >= 0)
            elif name in ("path", "nest"):
                if name == "path":
                    prefix = self._literal(args[0]) if args else None
                    self._add_scope(link.end(), end, prefix, args[1:])
                self._read_lambda(link.end(), end, block)
            pos = end + 1

    def _read_verb(self, offset: int, verb: str, args: list[str], has_block: bool) -> None:
        # The handler comes last; a predicate may stand before it.
        path = "" if len(args) + has_block == 1 else self._literal(args[0]) if args else None
        if path is not None and not self.ctx.in_comment(offset):
            self.routes[offset] = (verb, path)

    def _read_lambda(self, start: int, end: int, block: int) -> None:
        """Follow each chain on the builder the lambda in *start*..*end* takes."""
        param = _LAMBDA_PARAM_RE.search(self.content, start, end)
        if param is None and block < 0:
            return
        name = param.group(1) if param is not None else "it"
        body = param.end() if param is not None else block
        for m in re.compile(rf"(?<![\w.$]){name}(?=\s*\.)").finditer(self.content, body, end):
            self.follow(m.end())

    def _add_scope(self, start: int, end: int, prefix: str | None, routes: list[str]) -> None:
        self.scopes.append(PrefixScope(start, end, prefix))
        # Routes a method of this file builds are served under this prefix, not
        # at the path written on them.
        for arg in routes:
            named = _NAMED_ROUTES_RE.fullmatch(arg)
            if named is None:
                continue
            for m in re.finditer(rf"[\w>?]\s+{named.group(1)}\s*(?=\()", self.content):
                close = match_paren(self.content, m.end())
                body = self.content.find("{", close) if close >= 0 else -1
                if body >= 0 and ";" not in self.content[close:body]:
                    self.scopes.append(PrefixScope(body, block_end(self.content, body), None))

    def read_nests(self) -> None:
        for m in code_matches(self.ctx, _NEST_RE):
            call = self._call(m.end() - 1)
            if call is None or not call[0]:
                continue
            args, _, end = call
            prefix = None
            if _PATHLESS_PREDICATE_RE.fullmatch(args[0]):
                prefix = ""
            elif path := _PATH_PREDICATE_RE.fullmatch(args[0]):
                prefix = self._literal(path.group(1))
            self._add_scope(m.end() - 1, end, prefix, args[1:])

    def contracts(self) -> list[Contract]:
        for m in code_matches(self.ctx, _ROUTE_RE):
            self.follow(m.end())
        self.read_nests()
        out: list[Contract] = []
        for offset, (verb, path) in sorted(self.routes.items()):
            prefix = enclosing_prefix(self.scopes, offset)
            # Neither path nor prefix: the route answers every path.
            if prefix is None or not (prefix or path):
                continue
            c = build_provider_contract(
                self.ctx,
                method=verb,
                path_raw=compose_prefix(prefix, path),
                framework="spring",
                line=line_at(self.content, offset),
            )
            if c is not None:
                out.append(c)
        return out


class SpringFunctionalDialect:
    name = "spring_functional"
    extensions = JAVA | KOTLIN
    requires = ("web.servlet.function", "web.reactive.function.server")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        strings = file_strings(ctx)
        return _Reader(ctx, strings).contracts() if strings is not None else []
