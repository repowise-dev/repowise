"""The names a route's handler argument hands to its wrappers: ``adminOnly(hasID(a.List))``.

Which one serves the route is for the repository's symbols to say
(:mod:`repowise.core.workspace.route_handlers`); this only reads them.
"""

from __future__ import annotations

import re

from ..strings import match_paren, split_top_level

_NAME = r"[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*"
_NAME_RE = re.compile(_NAME)
_CALL_RE = re.compile(rf"({_NAME})\s*(?:<[^()]*>\s*)?\(")
_FUNCTION_RE = re.compile(r"\bfunc(?:tion)?\b|=>")
_LITERALS = frozenset({"true", "false", "null", "nil", "undefined", "this"})
#: ``this.list.bind(this)`` is ``this.list`` itself.
_BIND = ".bind"


def wrapped_names(code: str) -> tuple[str, ...]:
    """Every name passed to the call *code* or to a call inside it.

    *code* has its comments and strings blanked. Empty when it is not one call, or when
    a function written in it does the work.
    """
    if _FUNCTION_RE.search(code):
        return ()
    names: list[str] = []
    calls = [code.strip()]
    while calls:
        code = calls.pop()
        call = _CALL_RE.match(code)
        if call is None or match_paren(code, call.end() - 1) != len(code) - 1:
            return ()  # `wrap(h).then(...)`: what is called last is not read
        called = _plain(call[1])
        if called.endswith(_BIND):
            names.append(called.removesuffix(_BIND))
            continue
        for argument in split_top_level(code[call.end() : -1], ","):
            argument = argument.strip()
            if _CALL_RE.match(argument):
                calls.append(argument)
            elif _NAME_RE.fullmatch(argument) and argument not in _LITERALS:
                names.append(_plain(argument))
    return tuple(dict.fromkeys(names))


def _plain(name: str) -> str:
    return re.sub(r"\s+", "", name)
