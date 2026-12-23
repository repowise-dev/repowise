"""Class bodies of a Java file read off its text.

The parsed file has no symbol for a local class or for an anonymous one that
declares no method, so the braces around a call say which supertypes it sees.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_COMMENT_OR_LITERAL = re.compile(
    r'//[^\n]*|/\*.*?(?:\*/|\Z)|"""(?:\\.|[^\\])*?(?:"""|\Z)|"(?:\\.|[^"\\\n])*"|'
    r"'(?:\\.|[^'\\\n])*'",
    re.S,
)
_PUNCTUATION = re.compile(r"[(){};]")
# What stands before the argument list of ``new @A p.Base<T>(..) {``.
_CONSTRUCTED = re.compile(r"\bnew\s+(?:@[\w.]+\s+)*([\w$.\s]+?)\s*(?:<[^;{}()]*>)?\s*$")
# How far back from the arguments the ``new`` is looked for.
_LONGEST_TYPE = 300
_CLASS_HEADING = re.compile(
    r"\b(?:class|record|enum|interface)\s+[\w$]+[^;{}]*?\b(?:extends|implements)\b(.*)", re.S
)
_SUPERTYPE = re.compile(r"[A-Za-z_$][\w$]*(?:\s*\.\s*[A-Za-z_$][\w$]*)*")
_CLAUSE_WORDS = frozenset({"extends", "implements", "permits"})


class TextBody(NamedTuple):
    """The 1-based lines of one class body and the supertypes its heading writes."""

    start: int
    end: int
    supertypes: tuple[str, ...]


def class_bodies(text: str) -> list[TextBody]:
    """The bodies in *text* of the classes that name a supertype."""
    code = _COMMENT_OR_LITERAL.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)
    found: list[TextBody] = []
    braces: list[tuple[int, tuple[str, ...]]] = []
    parens: list[int] = []
    boundary, closed, last = 0, None, 0  # *closed*: the ``(`` of the ``)`` just read
    line, counted = 1, 0
    for match in _PUNCTUATION.finditer(code):
        mark, at = match.group(), match.start()
        line += code.count("\n", counted, at)
        counted = at
        if mark == "(":
            parens.append(at)
        elif mark == ")":
            closed = parens.pop() if parens else None
        elif mark == "{":
            adjacent = closed if closed is not None and not code[last:at].strip() else None
            braces.append((line, _supertypes(code, boundary, at, adjacent)))
        elif mark == "}" and braces:
            start, supertypes = braces.pop()
            if supertypes:
                found.append(TextBody(start, line, supertypes))
        if mark in "{};":
            boundary = at + 1
        if mark != ")":
            closed = None
        last = at + 1
    return found


def _supertypes(code: str, start: int, brace: int, arguments: int | None) -> tuple[str, ...]:
    """What the class whose body opens at *brace* extends; empty for any other block."""
    if arguments is not None:
        made = _CONSTRUCTED.search(code, max(0, arguments - _LONGEST_TYPE), arguments)
        if made:
            return ("".join(made.group(1).split()),)
    heading = _CLASS_HEADING.search(code, start, brace)
    if heading is None:
        return ()
    clause, previous = heading.group(1), ""
    while clause != previous:  # innermost type arguments first
        previous, clause = clause, re.sub(r"<[^<>]*>", "", clause)
    names = ("".join(name.split()) for name in _SUPERTYPE.findall(clause))
    return tuple(name for name in names if name not in _CLAUSE_WORDS)
