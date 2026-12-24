"""Where a function hands another function over as a value, read from its text.

The graph links the two (``references``) but keeps neither the line nor the
position, and a name also stands in a comparison, a type or an assignment. Only
an argument of a call counts here: ``pool.submit(work)``, ``Depends(session)``,
``Command{Run: serve}``, ``items.map(toRow)``.
"""

from __future__ import annotations

import re

from .flow_call_sites import CallSite, call_context, code_only

# What a name is read off: ``self.``, ``Error::``, ``&``.
_RECEIVER = re.compile(r"(?:[\w$.&@?*]|::)*$")
_AFTER = re.compile(r"\s*(?:\.bind\(|[,)\]}]|$)")
# ``Run:`` in a literal, ``key=`` in an argument list; never ``==`` or ``::``.
_KEY = re.compile(r"(?:\w\s*(?<![=!<>])=|[\w\"']\s*(?<!:):)$")
_NO_CALL = re.compile(
    r"(?<![.\w])(?:if|elif|while|for|switch|match|return|and|or|not|in|is|def|fn|func|function|catch|typeof)$"
)
_ACCESSOR = re.compile(r"\s*(?:(?:public|private|protected|static|override)\s+)*(?:get|set)\s+\w")
_PROPERTY = re.compile(r"\s*@(?:\w+\.)*(?:cached_)?property\b")
_REACH = 60


def is_read(lines: list[str], start: int | None) -> bool:
    """Whether the method at *start* is a property: naming it reads a value."""
    if not start or start > len(lines):
        return False
    if _ACCESSOR.match(lines[start - 1]):
        return True
    for text in reversed(lines[max(start - 4, 0) : start]):
        if _PROPERTY.match(text):
            return True
        if text.strip() and not text.lstrip().startswith(("@", "def ", "async def ")):
            return False
    return False


def _bracket(text: str, at: int, keyed: bool) -> bool | None:
    """Whether the bracket at *at* takes arguments; ``None`` for a plain literal around the value."""
    before = text[:at].rstrip()
    named = bool(re.search(r"[\w$>!]$", before)) and not _NO_CALL.search(before)
    if text[at] == "(":
        return named
    if text[at] == "{" and named:
        return keyed  # Go's ``Command{Run: serve}``
    if text[at] == "[" and (named or _NO_CALL.search(before)):
        return False  # ``table[name]``, ``x in [a, b]``
    return None


def _argument(lines: list[str], line: int, col: int, first: int) -> bool:
    """Whether the value at *col* of *line* sits in the brackets of a call or a typed literal."""
    depth, keyed = 0, None
    for number in range(line, max(first, line - _REACH) - 1, -1):
        text = lines[number - 1][:col] if number == line else lines[number - 1]
        if keyed is None and text.strip():
            keyed = _KEY.search(text.rstrip())
            if not keyed and text.rstrip()[-1] not in "(,[{":
                return False
        for at in range(len(text) - 1, -1, -1):
            if text[at] in ")]}":
                depth += 1
            elif text[at] in "([{" and depth:
                depth -= 1
            elif text[at] in "([{":
                takes = _bracket(text, at, bool(keyed))
                if takes is not None:
                    return takes
    return False


def given_site(
    lines: list[str], start: int | None, end: int | None, name: str
) -> CallSite | None:
    """Where the function at *start*..*end* first hands *name* to a call; ``None`` when it does not."""
    if not start or not name or start > len(lines):
        return None
    word = re.compile(rf"(?<![\w$]){re.escape(name)}(?!\w)")
    code: list[str] | None = None
    last = min(end or start, len(lines))
    for number in range(start, last + 1):
        if name not in lines[number - 1]:
            continue
        code = code or [*lines[: start - 1], *map(code_only, lines[start - 1 : last])]
        text = code[number - 1]
        for found in word.finditer(text):
            col = found.start() - len(_RECEIVER.search(text[: found.start()]).group())
            after = text[found.end() :]
            if not after.strip() and number < last:
                after = code[number]
            if after.strip() and _AFTER.match(after) and _argument(code, number, col, start):
                context = call_context(lines, number, start, found.start())
                return CallSite(number, context, (0, number, found.end()), relation="passes_to")
    return None
