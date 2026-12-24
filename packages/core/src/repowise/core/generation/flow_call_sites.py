"""How and when a call runs inside its caller, read from the caller's text.

The graph stores the lines of a call but not the block around them, so this
reads the source: the indentation and keyword of the blocks above the line
(:func:`call_site`), where on the line the call ends (:func:`call_end`), and
whether a method has a body at all (:func:`has_body`).

Ceiling: a condition inside an expression (``ok && save()``, a ternary) reads
as always. That needs the syntax tree, which is gone when pages are planned.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass

#: How a call runs, the most direct first: the order one of several calls is picked by.
CONTEXTS = ("always", "loop", "conditional", "handler", "cleanup", "early_exit", "with")

_BLOCK_OF = {
    **dict.fromkeys(("if", "elif", "elsif", "elseif", "else", "unless", "guard"), "branch"),
    **dict.fromkeys(("match", "case", "switch", "when", "select", "default"), "arm"),
    **dict.fromkeys(("for", "foreach", "while", "loop", "until"), "loop"),
    **dict.fromkeys(("except", "catch", "rescue"), "handler"),
    **dict.fromkeys(("finally", "ensure", "defer"), "cleanup"),
}
_WITH = re.compile(r"\s*(async\s+)?with\b")
_HEAD = re.compile(r"(?:(?:async|await)\s+|'?\w+:\s+(?=for\b|while\b|loop\b))?([A-Za-z_]+)")
_SCOPE = re.compile(
    r"(?:(?:export|default|pub(?:\([^)]*\))?|async|static|public|private|protected|internal"
    r"|override|final|unsafe|local)\s+)*(?:def|function|class|func\s+\w|func\s*\(\w+\s|fn|fun)\b"
)
# ``let x = match y {``, ``return switch (y) {``, ``x switch {``: a block opened mid-line.
_EXPRESSION_ARMS = re.compile(
    r"(?:[=(,:>]|\breturn|\byield|\bawait)\s*(?:match|when|switch)\b.*\{$|\bswitch\s*\{?$"
)
_EXPRESSION_IF = re.compile(r"(?:=|\breturn)\s*if\b.*\{$")
_CAUGHT = re.compile(r"\.catch\(.*(?:=>|\bfunction\b|\{$)|^(?:if\s+let\s+)?Err\(")
_RETURN = re.compile(r"return\s")
_GUARD_RETURN = re.compile(r"(?:if|elif|else|unless)\b[^#]*[:)]\s*\{?\s*return\s")
_COMMENT = ("#", "//", "/*", "*")

# A function handed over as an argument runs after the call that takes it has begun.
_CLOSURE = re.compile(
    r"=>|\bfunction\b|\blambda\b|\bfunc\s*\(|\s->\s|->\s*\{|(?<=[(,])\s*(?:move\s*)?\|"
)
_MAX_CALL_LINES = 60
_MULTILINE_QUOTE = re.compile(r"(?<!\\)`|\"\"\"|'''")


@dataclass(frozen=True)
class CallSite:
    """One call: where it is, how it runs, and what orders it among its siblings."""

    line: int | None
    context: str = "always"
    order: tuple[int, int, int] = (0, 0, 0)


#: A callee with no recorded line comes after every call whose place is known.
UNPLACED = CallSite(None, order=(2, 0, 0))


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _block_of(text: str) -> str | None:
    """The kind of block a line opens, when its call sits deeper than the line."""
    head = _HEAD.match(text)
    kind = _BLOCK_OF.get(head.group(1)) if head else None
    if kind:
        return kind
    if _CAUGHT.search(text):
        return "handler"
    if _EXPRESSION_ARMS.search(text):
        return "arm"
    return "branch" if _EXPRESSION_IF.search(text) else None


def _enclosing(lines: list[str], line: int, def_line: int) -> list[str]:
    """Kinds of the blocks around *line*, innermost first, up to the definition."""
    kinds: list[str] = []
    limit = _indent(lines[line - 1])
    for text in reversed(lines[max(def_line - 1, 0) : line - 1]):
        if limit == 0:
            break
        indent = _indent(text)
        # ``} catch (e) {`` opens a block like any other head.
        stripped = text.strip().lstrip("}").strip()
        if not stripped or indent >= limit or stripped.startswith(_COMMENT):
            continue
        if stripped == "{":  # the head is above, at the brace's own indent
            limit = indent + 1
            continue
        if stripped.startswith((")", "]")) and not _CAUGHT.search(stripped):
            continue
        if _SCOPE.match(stripped):
            break
        limit = indent
        kind = _block_of(stripped)
        if kind:
            kinds.append(kind)
    return kinds


def _same_line(text: str, col: int) -> str | None:
    """The block a call at *col* of its own line sits in: ``if (x) call();``."""
    before = text[:col].lstrip().lstrip("}").lstrip()
    if _CAUGHT.search(before):
        return "handler"
    head = _HEAD.match(before)
    kind = _BLOCK_OF.get(head.group(1)) if head else None
    if kind is None or kind == "cleanup":
        return kind
    if re.match(r"(?:else\s+if|elif|elsif|elseif)\b", before):
        return kind  # its condition is itself reached only sometimes
    rest = before[head.end() :]
    if head.group(1) in ("else", "default"):
        return kind
    if kind == "arm" and re.search(r":\s|->|=>", rest):
        return kind
    # Past the condition: a closed bracket, a brace or a Python colon.
    opened = rest.lstrip().startswith("(") and rest.count("(") == rest.count(")")
    return kind if opened or "{" in rest or re.search(r":\s", rest) else None


def _find_call(text: str, names: Iterable[str]) -> re.Match[str] | None:
    for name in names:
        call = re.search(rf"(?<!\w){re.escape(name)}\s*(?:(?:::)?<[^()]*>)?\s*\(", text)
        found = call or re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text)
        if found:
            return found
    return None


def _place_call(
    lines: list[str], line: int, names: Collection[str]
) -> tuple[int, re.Match[str] | None]:
    """The line and text of the call recorded at *line*.

    The graph records a chained call (``store.query()`` then ``.where()`` on the
    next line) where its statement starts, so the rest of the statement is read.
    """
    for number in range(line, min(len(lines), line + _MAX_CALL_LINES) + 1):
        if start := _find_call(lines[number - 1], names):
            return number, start
        following = lines[number].lstrip() if number < len(lines) else ""
        if not (
            lines[number - 1].rstrip().endswith((".", "(", ",", "[", "{"))
            or following.startswith((".", "?.", "->", "::"))
        ):
            break
    return line, None


def _string_start(lines: list[str], line: int, def_line: int) -> int | None:
    """Line where the string around *line* opens: words of a query are not blocks."""
    quote, opened = None, None
    for number in range(def_line, line):
        for mark in _MULTILINE_QUOTE.findall(lines[number - 1]):
            if quote is None:
                quote, opened = mark, number
            elif mark == quote:
                quote, opened = None, None
    return opened


def call_end(lines: list[str], line: int, start: re.Match[str] | None) -> tuple[int, int]:
    """Where the call that *start* opens on *line* is done, or hands over to a closure.

    Ordering calls by it puts an argument and a receiver before the call that
    uses them, on one line or over several.
    """
    if start is None:
        return line, 0
    if not start.group().endswith("("):
        return line, start.end()
    depth, col = 0, start.end() - 1
    for number in range(line, min(len(lines), line + _MAX_CALL_LINES) + 1):
        text = lines[number - 1]
        closure = _CLOSURE.search(text, col)
        while col < len(text):
            if closure and col >= closure.start():
                return number, col
            char = text[col]
            if char in "\"'`":  # skip a string that closes on this line
                close = text.find(char, col + 1)
                col = close if close > 0 else col
            depth += (char == "(") - (char == ")")
            col += 1
            if depth == 0:
                return number, col
        col = 0
    return line, start.end()


def call_context(lines: list[str], line: int | None, def_line: int | None, col: int = 0) -> str:
    """How the call on *line* runs: one of :data:`CONTEXTS`."""
    if not line or line > len(lines):
        return "always"
    if opened := _string_start(lines, line, def_line or 1):
        line, col = opened, 0
    text = lines[line - 1]
    if _WITH.match(text):
        return "with"
    here = _same_line(text, col)
    kinds = ([here] if here else []) + _enclosing(lines, line, def_line or 1)
    for kind in ("handler", "cleanup", "loop"):
        if kind in kinds:
            return kind
    stripped = text.strip()
    inner = next((k for k in kinds if k in ("branch", "arm")), None)
    # A return in a ``case`` is that case's answer, not a way out of the function.
    if _GUARD_RETURN.match(stripped) or (inner == "branch" and _RETURN.match(stripped)):
        return "early_exit"
    return "conditional" if inner else "always"


def _is_deferred(lines: list[str], line: int, def_line: int) -> bool:
    """Whether the call waits for its caller to return (Go and Swift ``defer``)."""
    limit = _indent(lines[line - 1]) + 1
    for text in reversed(lines[max(def_line - 1, 0) : line]):
        if text.strip() and _indent(text) < limit:
            if re.match(r"\s*defer\b", text):
                return True
            limit = _indent(text)
    return False


def call_site(
    lines: list[str], call_lines: Iterable[int], def_line: int | None, names: Collection[str]
) -> CallSite:
    """The call that tells the story among *call_lines*: the most direct one, then the first."""
    sites: list[CallSite] = []
    for line in sorted(call_lines):
        if line > len(lines):
            sites.append(CallSite(line, order=(0, line, 0)))
            continue
        at, start = _place_call(lines, line, names)
        col = start.start() if start and at == line else 0
        context = call_context(lines, line, def_line, col)
        if context == "cleanup" and _is_deferred(lines, line, def_line or 1):
            order = (1, -line, 0)  # deferred calls run last, in reverse
        else:
            order = (0, *call_end(lines, at, start))
        sites.append(CallSite(line, context, order))
    return min(sites, key=lambda s: CONTEXTS.index(s.context), default=UNPLACED)


_EMPTY_BODY = re.compile(
    r"(?:pass|\.\.\.|raise NotImplementedError\b.*|throw new \w*NotImplemented\w*\b.*"
    r"|(?:unimplemented|todo)!\(.*\);?)?"
)
_DOCSTRING = re.compile(r"[rRbBuU]*(\"\"\"|''').*?\1", re.DOTALL)


def _outside_brackets(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text)
    return text


def has_body(lines: list[str], start: int | None, end: int | None) -> bool:
    """Whether the method at *start*..*end* does anything itself.

    False for an interface or abstract method, and for a base method that only
    says a subclass must answer (``pass``, ``raise NotImplementedError``).
    """
    if not start or start > len(lines):
        return True
    span = [t.strip() for t in lines[start - 1 : max(end or start, start)]]
    text = "\n".join(t for t in span if t and not t.startswith(("//", "#", "*", "/*", "@")))
    flat = _outside_brackets(text)
    if re.match(r"(?:static\s+|async\s+)*(?:def|func)\b.*:", flat, re.DOTALL) and "{" not in flat:
        body = text[text.index(":", _signature_end(text)) + 1 :]
    elif "{" in flat:
        body = text[text.index("{") + 1 :].rstrip("} \n")
    else:
        return "=" in flat  # ``fun x() = y``; a bare signature has no body
    statements = (s.strip() for s in _DOCSTRING.sub("", body).splitlines())
    return any(s and not _EMPTY_BODY.fullmatch(s) for s in statements)


def _signature_end(text: str) -> int:
    """Index just past the parameter list, so its ``:`` annotations are not the body's."""
    depth = 0
    for i, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if char == ")" and depth == 0:
            return i
    return 0
