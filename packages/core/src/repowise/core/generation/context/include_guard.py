"""The include guard of a C, C++ or Objective-C header, read from its source.

The parser keeps every ``#define`` as a symbol, guard included, which is right:
macro expansion reads them. But a guard is not something the header offers, so
the file page should not list it as API (issue #6620). Telling a guard from a
macro the header does offer needs the source around the ``#define``, which the
page context does not carry, so the assembler finds the guard here and marks
its symbol for :func:`repowise.core.generation.public_api.is_public_api`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

# The languages whose parse turns ``#define`` into a symbol.
_GUARDED_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_COMMENT_RE = re.compile(r"/\*.*?\*/|//[^\n]*", re.DOTALL)
_IFNDEF_RE = re.compile(r"#\s*ifndef\s+(\w+)$")
# An object-like macro with no value: ``#define NAME`` and nothing after it.
_EMPTY_DEFINE_RE = re.compile(r"#\s*define\s+(\w+)$")
_OPEN_RE = re.compile(r"#\s*if(?:n?def)?\b")
_BRANCH_RE = re.compile(r"#\s*(?:else|elif|elifdef|elifndef)\b")
_ENDIF_RE = re.compile(r"#\s*endif\b")


def include_guard(language: str | None, source: str) -> tuple[str, int] | None:
    """The guard's name and the 1-based line of its ``#define``, or None.

    A guard is an object-like macro with no value, defined directly after a
    ``#ifndef`` of the same name that opens the file, whose ``#endif`` is the
    file's last line of code. A valued macro, or a ``#ifndef`` default that
    closes before the end of the file, is not a guard.
    """
    if language not in _GUARDED_LANGUAGES:
        return None
    code = _code_lines(source)
    if len(code) < 3:
        return None
    opening = _IFNDEF_RE.match(code[0][1])
    define = _EMPTY_DEFINE_RE.match(code[1][1])
    if not opening or not define or define.group(1) != opening.group(1):
        return None
    if _closing_line(code) != len(code) - 1:
        return None
    return opening.group(1), code[1][0]


def _code_lines(source: str) -> list[tuple[int, str]]:
    """The non-blank lines outside comments, each with its 1-based number."""
    # Blank comments but keep their newlines, so line numbers stay the parser's.
    text = _COMMENT_RE.sub(lambda m: "\n" * m.group().count("\n"), source)
    numbered = enumerate(text.splitlines(), start=1)
    return [(number, line.strip()) for number, line in numbered if line.strip()]


def _closing_line(code: list[tuple[int, str]]) -> int | None:
    """Index in *code* of the ``#endif`` closing the conditional on its first line.

    None when it never closes, or has an ``#else`` / ``#elif`` of its own,
    which makes it a conditional rather than a plain guard.
    """
    depth = 0
    for index, (_, line) in enumerate(code):
        if _OPEN_RE.match(line):
            depth += 1
        elif depth == 1 and _BRANCH_RE.match(line):
            return None
        elif _ENDIF_RE.match(line):
            depth -= 1
            if depth == 0:
                return index
    return None


def mark_include_guard(
    symbols: Iterable[dict[str, Any]], language: str | None, source: str
) -> None:
    """Flag the guard's symbol in *symbols* with ``include_guard: True``.

    The symbol stays in the list; only the API listings leave it out.
    """
    guard = include_guard(language, source)
    if guard is None:
        return
    name, line = guard
    for symbol in symbols:
        if symbol.get("name") == name and symbol.get("start_line") == line:
            symbol["include_guard"] = True
