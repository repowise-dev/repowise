"""The handler a Node router call takes: ``app.get('/x', auth, handler)``.

The last argument answers the request, after any middleware. It names a function
(``listUsers``, ``users.list``) or is one written there, which has no symbol of
its own, so its lines are what a reader joins calls on. A call holding both a
written function and a named last one does not say which is the handler.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, NamedTuple

from ..base import line_at
from ..strings import match_paren, split_top_level
from .wrapped import wrapped_names

if TYPE_CHECKING:
    from ..base import ScanContext

_NAME_RE = re.compile(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*")
_FUNCTION_RE = re.compile(r"(?:async\b\s*)?(?:function\b|[\w$]+\s*=>)")
_TYPE_ARGUMENTS = r"(?:<[^()]*>\s*)?"
_PARAMETERS_RE = re.compile(rf"(?:async\b\s*)?{_TYPE_ARGUMENTS}\(")
_ARROW_RE = re.compile(r"\s*(?::[^;]*?)?=>")
_WRAPPER_RE = re.compile(rf"[\w$.]+\s*{_TYPE_ARGUMENTS}\(")


class WrittenHandler(NamedTuple):
    """What a route call says of its handler: the *name*, the first and last of its *lines*,
    or the names a wrapper around it *wraps*."""

    name: str | None = None
    lines: tuple[int, int] | None = None
    wraps: tuple[str, ...] = ()


def _is_function(code: str) -> bool:
    """Whether *code* opens with a function: ``(req, res) => ...``, ``async function (...) {...}``, or
    either one as the first or last argument of a wrapper (``validated(schema, (req, res) => {...})``)."""
    pending = [code]
    while pending:
        code = pending.pop()
        if _FUNCTION_RE.match(code):
            return True
        params = _PARAMETERS_RE.match(code)
        if params is not None:
            close = match_paren(code, params.end() - 1)
            if close > 0 and _ARROW_RE.match(code, close + 1):
                return True
            continue
        wrapper = _WRAPPER_RE.match(code)
        close = match_paren(code, wrapper.end() - 1) if wrapper else -1
        if wrapper is None or close < 0:
            continue
        arguments = code[wrapper.end() : close].strip().removesuffix(",")
        pending.append(arguments)
        last = split_top_level(arguments, ",")[-1].strip()
        if last != arguments:
            pending.append(last)
    return False


def written_handler(ctx: ScanContext, paren: int) -> WrittenHandler:
    """The handler of the route call opening at *paren*; empty for any other last argument."""
    # Read with comments and strings blanked, so neither splits or ends the call.
    code = ctx._mask(strings=True) or ctx.content
    close = match_paren(code, paren)
    if close < 0:
        return WrittenHandler()
    inner = code[paren + 1 : close].rstrip().removesuffix(",").rstrip()
    *before, last = split_top_level(inner, ",")
    end = paren + 1 + len(inner)
    start = end - len(last.lstrip())
    last = last.strip()
    if not _is_function(last):
        # ``get('/x', async (req, res, next) => {...}, respond)``: a function written in
        # the call may do the work and the named one only send it, or the other way round.
        if any(_is_function(argument.strip()) for argument in before):
            return WrittenHandler()
        if _NAME_RE.fullmatch(last):
            return WrittenHandler(name=last)
        return WrittenHandler(wraps=wrapped_names(last))
    return WrittenHandler(lines=(line_at(ctx.content, start), line_at(ctx.content, end - 1)))
