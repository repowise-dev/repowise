"""Sinatra (Ruby) HTTP provider dialect — ``get '/path' do ... end``.

Recognises Sinatra routes declared top-level or within ``Sinatra::Base`` /
``Sinatra::Application`` classes.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ..base import line_at
from ..calls import code_matches
from ..langs import RUBY
from .dialect import build_provider_contract
from .mounts import compose_prefix

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_SINATRA_ROUTE_RE = re.compile(
    r"\b(?P<verb>get|post|put|patch|delete|options|head)\s*"
    r"(?:\(\s*)?"
    r"(?:[\"'](?P<path>[^\"']+)[\"']|:(?P<sym>\w+))"
    r"(?:\s*,\s*[^do{\n]+)?"
    r"\s*\)?"
    r"\s*(?:do|\{)"
)

# sinatra-contrib's ``namespace '/api' do``, closed by the ``end`` at its own indent.
_NAMESPACE_RE = re.compile(
    r"^(?P<indent>[ \t]*)namespace\s*\(?\s*[\"'](?P<path>[^\"']+)[\"'][^\n]*\bdo\b", re.MULTILINE
)


def _namespaces(ctx: ScanContext) -> list[tuple[int, int, str]]:
    """``(start, end, path)`` of each namespace block, outermost first."""
    out: list[tuple[int, int, str]] = []
    for m in code_matches(ctx, _NAMESPACE_RE):
        end = re.compile(rf"^{m['indent']}end\b", re.MULTILINE).search(ctx.content, m.end())
        out.append((m.start(), end.start() if end else len(ctx.content), m["path"]))
    return out


class SinatraDialect:
    name = "sinatra"
    extensions = RUBY
    requires = ("sinatra", "Sinatra::")

    def extract(self, ctx: ScanContext) -> list[Contract]:
        namespaces = _namespaces(ctx)
        out: list[Contract] = []
        for m in code_matches(ctx, _SINATRA_ROUTE_RE):
            verb = m.group("verb").upper()
            path = m.group("path") or f"/{m.group('sym')}"
            for start, end, prefix in reversed(namespaces):
                if start < m.start() < end:
                    path = compose_prefix(prefix, path)
            c = build_provider_contract(
                ctx,
                method=verb,
                path_raw=path,
                framework="sinatra",
                line=line_at(ctx.content, m.start()),
            )
            if c is not None:
                out.append(c)
        return out
