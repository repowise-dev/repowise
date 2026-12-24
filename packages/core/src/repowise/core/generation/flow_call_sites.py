"""How and when a call runs inside its caller, read from the caller's text.

The graph stores the lines of a call but not the block around them, so this
reads the source: the indentation and keyword of the blocks above the line
(:func:`call_site`), where on the line the call ends (:func:`call_end`), and
what a method's own body does (:func:`body_of`).

Ceiling: a condition inside an expression (``ok && save()``, a ternary) reads
as always, and an argument after a callback (``on(() => a(), b())``) is listed
after what the callback calls. Both need the syntax tree, which is gone when
pages are planned.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Literal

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
# ``match m { A => work(), .. }`` on one line, up to a call inside it.
_INLINE_ARM = re.compile(r"\b(?:match|switch)\b[^{}]*\{[^}]*(?:=>|->|:)[^}]*$")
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
# A quoted string on one line; not a Rust lifetime (``&'a str``).
_STRING = re.compile(r"\"(?:\\.|[^\"\\])*\"|(?<![&<\w])'(?:\\.|[^'\\])*'")
_MULTILINE_QUOTES = ('\"\"\"', "'''", "`")
# What can hold a quote mark that opens nothing: strings, comments, a regex literal.
_TOKEN = re.compile(
    rf"\"\"\"|'''|{_STRING.pattern}|`|/\*.*?\*/|^\s*\*.*|(?:^|(?<=\s))(?://|#).*"
    r"|(?<=[(,=])\s*/(?![/*])(?:\\.|[^/\\])+/"
)
# ``super().save()``, ``base.Save()``: the method of the base itself, never an override.
_ON_BASE = re.compile(r"\b(?:super(?:\([^()]*\))?\s*(?:\.|::)|base\.|parent::)\s*$")


@dataclass(frozen=True)
class CallSite:
    """One call: where it is, how it runs, and what orders it among its siblings."""

    line: int | None
    context: str = "always"
    order: tuple[int, int, int] = (0, 0, 0)
    # The call names the base class's own method, so no override answers it.
    on_base: bool = False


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
    if _INLINE_ARM.search(before):
        return "arm"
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
    opened = rest.lstrip()
    past = opened.startswith("(") and 0 < _signature_end(opened)
    return kind if past or "{" in rest or re.search(r":\s", rest) else None


def _without_strings(text: str) -> str:
    """*text* with its quoted strings blanked, every column kept."""
    return _STRING.sub(lambda m: " " * len(m.group()), text)


def _find_call(text: str, names: Collection[str]) -> re.Match[str] | None:
    """Where *text* calls one of *names*; a string counts only when the code does not."""
    code = _without_strings(text)
    for name in names:
        word = rf"(?<!\w){re.escape(name)}"
        call = re.compile(rf"{word}\s*(?:(?:::)?<[^()]*>)?\s*\(")
        found = call.search(code) or call.search(text) or re.search(rf"{word}(?!\w)", code)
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


def _string_start(lines: list[str], line: int, def_line: int) -> tuple[int, int] | None:
    """Line and column where the string around *line* opens: words of a query are not blocks."""
    quote, opened = "", (0, 0)
    for number in range(def_line, line):
        text, at = lines[number - 1], 0
        if not any(mark in text for mark in _MULTILINE_QUOTES):
            continue
        while True:
            if quote:
                close = text.find(quote, at)
                if close < 0:
                    break
                quote, at = "", close + len(quote)
            token = _TOKEN.search(text, at)
            if token is None:
                break
            at = token.end()
            if token.group() in _MULTILINE_QUOTES:
                quote, opened = token.group(), (number, token.start())
    return opened if quote else None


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
        text = _without_strings(lines[number - 1])
        if number == line and text[col] != "(":  # the call is itself inside a string
            text = lines[number - 1]
        closure = _CLOSURE.search(text, col)
        while col < len(text):
            if closure and col >= closure.start():
                return number, col
            depth += (text[col] == "(") - (text[col] == ")")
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
        line, col = opened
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


def _is_deferred(lines: list[str], line: int, def_line: int, end: tuple[int, int]) -> bool:
    """Whether the call that ends at *end* waits for its caller to return (``defer``).

    ``defer a().Save(b())`` holds back ``Save`` alone: Go runs the receiver and
    the arguments at once.
    """
    if re.match(r"\s*defer\s+(?!func\b|\{)", lines[line - 1]):
        return lines[end[0] - 1][end[1] :].strip() in ("", ";")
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
        end = call_end(lines, at, start)
        order = (0, *end)
        if context == "cleanup" and _is_deferred(lines, line, def_line or 1, end):
            order = (1, -line, 0)  # deferred calls run last, in reverse
        elif context == "cleanup" and re.match(r"\s*defer\b", lines[line - 1]):
            eager = re.sub(r"defer\s+", "", lines[line - 1], count=1)
            context = call_context([*lines[: line - 1], eager], line, def_line)
        on_base = bool(start and _ON_BASE.search(lines[at - 1][: start.start()]))
        sites.append(CallSite(line, context, order, on_base))
    return min(sites, key=lambda s: CONTEXTS.index(s.context), default=UNPLACED)


# Languages whose bodies need no brace: Ruby ``def``, Pascal ``procedure``.
_KEYWORD_BODY = re.compile(
    r"(?:class\s+)?(?:def|procedure|function|constructor|destructor)\b", re.IGNORECASE
)
_BODY_FRAME = re.compile(r"(?:begin|end)?[;.]?", re.IGNORECASE)
_COLON_BODY = re.compile(r"(?:static\s+|async\s+)*(?:def|func)\b")
_TYPE = re.compile(r"\s*[A-Z][\w.\[\], ]*")
_NO_ANSWER = re.compile(
    r"(?:\.\.\.|raise NotImplementedError\b.*|throw new \w*NotImplemented\w*\b.*"
    r"|(?:unimplemented|todo)!\(.*\);?)"
)
#: What a method's own body does. ``none``: it only names an operation another
#: method answers. ``empty``: it answers by doing nothing.
Body = Literal["none", "empty", "work"]
_DOCSTRING = re.compile(r"[rRbBuU]*(\"\"\"|''').*?\1", re.DOTALL)


def _outside_brackets(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", text)
    return text


def body_of(lines: list[str], start: int | None, end: int | None) -> Body:
    """What the method at *start*..*end* does itself, read from its text."""
    if not start or start > len(lines):
        return "work"
    span = [t.strip() for t in lines[start - 1 : max(end or start, start)]]
    text = "\n".join(t for t in span if t and not t.startswith(("//", "#", "*", "/*", "@")))
    flat = _outside_brackets(text)
    colon = text.find(":", _signature_end(text))
    brace = text.find("{")
    if _COLON_BODY.match(text) and colon >= 0 and not 0 <= brace < colon:
        body = text[colon + 1 :]
        if _TYPE.fullmatch(body):  # Scala ``def x(): Int``
            return "none"
    elif "{" in flat:
        body = text[text.index("{") + 1 :].rstrip("} \n")
    elif _KEYWORD_BODY.match(flat):
        body = "\n".join(t for t in flat.splitlines()[1:] if not _BODY_FRAME.fullmatch(t.strip()))
    else:
        return "work" if "=" in flat else "none"  # ``fun x() = y``; a bare signature
    found = [s for s in map(str.strip, _DOCSTRING.sub("", body).splitlines()) if s]
    if any(s != "pass" and not _NO_ANSWER.fullmatch(s) for s in found):
        return "work"
    keyword = _KEYWORD_BODY.match(flat) and not _COLON_BODY.match(text)
    if any(map(_NO_ANSWER.fullmatch, found)) or (keyword and "\n" not in flat):
        return "none"
    return "empty"


def _signature_end(text: str) -> int:
    """Index just past the parameter list, so its ``:`` annotations are not the body's."""
    depth = 0
    for i, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if char == ")" and depth == 0:
            return i
    return 0
