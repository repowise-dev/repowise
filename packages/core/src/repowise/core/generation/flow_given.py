"""Where a function hands another function over as a value, read from its text.

The graph links the two (``references``) but keeps neither the line nor the
position, and a name also stands in a comparison, a type or an assignment. Only
an argument of a call counts here: ``pool.submit(work)``, ``Depends(session)``,
``Command{Run: serve}``, ``items.map(toRow)``.
"""

from __future__ import annotations

import re

from .flow_call_sites import _INTERPOLATION, _STRING, _TEMPLATE, CallSite, call_context, code_only

# What a name is read off: ``self.``, ``Error::``, ``&``.
_RECEIVER = re.compile(r"[\w$.&@?*]")
_AFTER = re.compile(r"\s*(?:\.bind\(|as\s|[,)\]}]|$)")
# ``Run:`` in a literal, ``key=`` in an argument list; never ``==`` or ``::``.
_KEY = re.compile(r"(?:\w\s*(?<![=!<>])=|[\w\"']\s*(?<!:):)$")
# ``submit``, ``useMemo<Row>``, ``handlers[kind]``, ``this.on?.``
_CALLEE = re.compile(r"(?:[\w$!\]]|\?\.|(?:\w|::)<[^()=]*>)$")
_BLOCK = re.compile(r"(?:\)|=>|->)$")  # the ``{`` after it opens code, not a value
_INITIALIZER = re.compile(r"\bnew\s+[\w.<>]+$")  # C#'s ``new Command { Run = Serve }``
_LINE_REACH = 300  # how much of a long line is read before a bracket
_NO_CALL = re.compile(
    r"(?<![.\w])(?:if|elif|while|for|switch|match|case|return|yield|await|async|and|or|not|in|is"
    r"|let|const|var|import|def|fn|func|function|catch|typeof)$"
)
# ``def run``, ``function run<T>``, ``func (s *Server) run``: a parameter list follows.
_DEFINED = re.compile(
    r"(?<![.\w])(?:def|fn|func|fun|function\*?)\s+(?:\([^()]*\)\s*)?[\w$.]+\s*(?:<[^()]*>|\[[^()]*\])?$"
)
_ACCESSOR = re.compile(r"\s*(?:(?:public|private|protected|static|override)\s+)*(?:get|set)\s+\w")
_PROPERTY = re.compile(r"\s*@(?:\w+\.)*(?:cached_)?property\b")
# Text that runs over lines, after what can hold its marks without opening one.
_BLOCK_TEXT = re.compile(
    rf"(?P<block>(\"\"\"|''')[\s\S]*?\2|/\*[\s\S]*?\*/)|{_STRING.pattern}|{_TEMPLATE.pattern}"
    r"|(?<!\\)//[^\n]*|(?<!\S)#\s[^\n]*"
)
_REACH = 60


def is_read(lines: list[str], start: int | None) -> bool:
    """Whether the method at *start* is a property: naming it reads a value."""
    if not start or start > len(lines):
        return False
    above = start - 1
    while above and lines[above - 1].lstrip().startswith("@"):
        above -= 1
    for text in lines[above:]:  # its decorators, then the method itself
        if not text.lstrip().startswith("@"):
            return bool(_ACCESSOR.match(text))
        if _PROPERTY.match(text):
            return True
    return False


def body_code(lines: list[str], start: int | None, end: int | None) -> list[str]:
    """The lines of the function at *start*..*end* without their strings and comments."""

    def blank(found: re.Match[str]) -> str:
        text = found.group()
        if text[0] == "`" and "\n" in text:
            parts = _INTERPOLATION.split(text)
        elif found.group("block"):
            parts = [text]
        else:
            return text
        return "".join(p if i % 2 else re.sub(r"[^\n]", " ", p) for i, p in enumerate(parts))

    if not start:
        return []
    text = "\n".join(lines[start - 1 : max(end or start, start)])
    return [code_only(t) for t in _BLOCK_TEXT.sub(blank, text).split("\n")]


def _receiver_start(text: str, col: int) -> int:
    """Where the expression that ends in the name at *col* starts: ``self.jobs.work``."""
    while col and (_RECEIVER.match(text[col - 1]) or text[max(col - 2, 0) : col] == "::"):
        col -= 1 if _RECEIVER.match(text[col - 1]) else 2
    return col


def _bracket(text: str, at: int, key: str, opens: bool) -> bool | None:
    """Whether the bracket at *at* takes arguments; ``None`` for a plain literal around the value.

    *key* is the ``:`` or ``=`` before the value, if any. *opens* says that *text* is
    the line the function around it starts on.
    """
    before = text[max(at - _LINE_REACH, 0) : at].rstrip()
    named = bool(_CALLEE.search(before)) and not _NO_CALL.search(before)
    if text[at] == "(":
        own = opens and not re.search(r"[=(@]", text[:at])  # ``public Task run(``
        return named and not own and not _DEFINED.search(before)
    if text[at] == "{" and (named or key == "=" or _BLOCK.search(before)):
        # Go's ``Command{Run: serve}``; an assignment in a block hands nothing over.
        return bool(_INITIALIZER.search(before)) if key == "=" else named and key == ":"
    if text[at] == "[" and (named or _NO_CALL.search(before)):
        return False  # ``table[name]``, ``x in [a, b]``
    return None


def _argument(code: list[str], row: int, col: int) -> bool:
    """Whether the value at *col* of *row* sits in the brackets of a call or a typed literal."""
    depth, key = 0, None
    for number in range(row, max(-1, row - _REACH - 1), -1):
        text = code[number][:col] if number == row else code[number]
        if key is None and text.strip():
            key = text.rstrip()[-1]
            if key not in "(,[{" and not _KEY.search(text.rstrip()):
                return False
        for at in range(len(text) - 1, -1, -1):
            if text[at] in ")]}":
                depth += 1
            elif text[at] in "([{" and depth:
                depth -= 1
            elif text[at] in "([{":
                takes = _bracket(text, at, key or "", number == 0)
                if takes is not None:
                    return takes
    return False


def given_site(lines: list[str], code: list[str], start: int, name: str) -> CallSite | None:
    """Where the function at *start* first hands *name* to a call; ``None`` when it does not.

    *code* is its text from :func:`body_code`.
    """
    if not name:
        return None
    word = re.compile(rf"(?<![\w$]){re.escape(name)}(?!\w)")
    for row, text in enumerate(code):
        for found in word.finditer(text):
            col = _receiver_start(text, found.start())
            after = text[found.end() :]
            if not after.strip() and row + 1 < len(code):
                after = code[row + 1]
            if after.strip() and _AFTER.match(after) and _argument(code, row, col):
                line = start + row
                context = call_context(lines, line, start, found.start())
                return CallSite(line, context, (0, line, found.end()), relation="passes_to")
    return None
