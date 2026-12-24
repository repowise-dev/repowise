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
_LITERAL_RE = re.compile(r"""(?:true|false|null|nil|undefined|this|[\d.]+|(['"`])[^'"`]*\1)?""")
_COLLECTION_RE = re.compile(r"\{.*\}|\[.*\]", re.S)
#: ``{ handler: list }``, ``{ list }`` and ``[auth, list]``, like one with a call in it: a collection that may hold the handler.
_HOLDS_NAME_RE = re.compile(rf"[:\[{{,]\s*(?!(?:true|false|null|undefined)\b){_NAME}\s*[,}}\]]")
#: Ends the name of a call that makes the handler, given nothing to wrap.
MADE = "()"
#: ``this.list.bind(this)`` is ``this.list`` itself.
_BIND = ".bind"


def wrapped_names(code: str) -> tuple[str, ...]:
    """Every name passed to the call *code* or to a call inside it; a call given no
    name stands for itself, as ``login()``.

    *code* has its comments and strings blanked. Empty when it is not one call, when a
    function written in it does the work, or when an argument is not read
    (``wrap(controllers['x'].list)``), since that may be the handler.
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
        given = _given(split_top_level(code[call.end() : -1], ","))
        if given is None:
            return ()
        if not given:  # ``login()`` and ``serve("admin.css")`` make the handler
            names.append(called + MADE)
        for argument in given:
            if _NAME_RE.fullmatch(argument):
                names.append(_plain(argument))
            else:
                calls.append(argument)  # read as a call, or not at all
    return tuple(dict.fromkeys(names))


def _given(arguments: list[str]) -> list[str] | None:
    """The *arguments* that are neither a literal nor a collection of options; None when a
    collection may hold the handler, or is all there is."""
    given = [a for a in map(str.strip, arguments) if not _LITERAL_RE.fullmatch(a)]
    collections = [a for a in given if _COLLECTION_RE.fullmatch(a)]
    if any("(" in c or _HOLDS_NAME_RE.search(c) for c in collections):
        return None
    rest = [a for a in given if a not in collections]
    return rest if rest or not collections else None


def _plain(name: str) -> str:
    return re.sub(r"\s+", "", name)
