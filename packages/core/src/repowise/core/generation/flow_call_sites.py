"""How and when a call runs inside its caller, read from the caller's text.

The graph stores the lines of a call but not the block around them, so this
reads the source: the indentation and keyword of the blocks above the line
(:func:`call_site`), where on the line the call ends (:func:`call_end`), and
what a method's own body does (:func:`body_of`).

Ceiling: a condition inside an expression (``ok && save()``, a ternary, Ruby's
trailing ``if``) and the body of a callback (``on("open", () => save())``) read
as always, and an argument after a callback (``on(() => a(), b())``) is listed
after what the callback calls. Both need the syntax tree, which is gone when
pages are planned.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Literal

from repowise.core.ingestion.languages.families import calling_family

#: How a call runs, the most direct first: the order one of several calls is picked by.
CONTEXTS = ("always", "loop", "conditional", "handler", "cleanup", "early_exit", "with")

_BLOCK_OF = {
    **dict.fromkeys(("if", "elif", "elsif", "elseif", "else", "unless", "guard"), "branch"),
    **dict.fromkeys(("match", "case", "switch", "when", "select", "default"), "arm"),
    **dict.fromkeys(("for", "foreach", "while", "loop", "until"), "loop"),
    **dict.fromkeys(("except", "catch", "rescue"), "handler"),
    **dict.fromkeys(("finally", "ensure", "defer"), "cleanup"),
}
# ``select(User)`` and ``default = {`` only look like the head of a block.
_NOT_A_HEAD = re.compile(r"\s*=(?![=>])|[.,)]")
_CONDITION_GOES_ON = re.compile(r"\W|(?:and|or|is|in|not|instanceof|as)\b")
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
# A Rust arm or block for the error: ``Err(e) => ..``, ``if let Err(e) = run() {``.
_ERR_ARM = re.compile(r"Err\(.*?=>")
_IF_ERR = re.compile(r"if\s+let\s+Err\(")
_EACH = (".forEach(", ".ForEach(", ".for_each(", ".each(", "->each(")
_EACH_BLOCK = re.compile(r"\.each(?:_\w+)?\s*(?:\([^()]*\)\s*)?(?:do\b|\{)")
_BLOCK_END = re.compile(r"\}|(?<![.:])\bend\b(?!\s*[,)|=])")
_ELSE_IF = re.compile(r"(?:else\s+if|elif|elsif|elseif)\b")
_ELSE_ON_LINE = re.compile(r"[;}]\s*else\b")
_RETURN = re.compile(r"return\s")
_GUARD_RETURN = re.compile(r"(?:if|elif|else|unless)\b[^#]*[:)]\s*\{?\s*return\s")
_COMMENT = ("#", "//", "/*", "*")

# A function handed over as an argument runs after the call that takes it has begun.
_CLOSURE = re.compile(
    r"=>|\bfunction\b|\blambda\b|\bfunc\s*\(|\s->\s|->\s*\{|(?<=[(,])\s*(?:move\s*)?\|"
)
# Java's ``x->work(x)`` (elsewhere ``->`` without spaces reads a member), Swift's ``({ .. })``.
_FIRST_CLOSURE = re.compile(r"\(\s*(?:(?:\w+|\([^()]*\))->|\{)")
_CALLED = re.compile(r"\w+\s*(?:<[^()]*>)?\s*\(")
_MAX_CALL_LINES = 60
# A quoted string on one line; not a Rust lifetime (``&'a str``).
_STRING = re.compile(r"\"(?:\\.|[^\"\\])*\"|(?<![&<\w])'(?:\\.|[^'\\])*'")
_TEMPLATE = re.compile(r"(?<!\\)`(?:\\.|[^`\\])*`")
_INTERPOLATION = re.compile(r"(\$\{[^{}]*\})")
_LINE_COMMENT = re.compile(r"(?<!\\)//.*|(?:^|(?<=\s))#\s.*")
_MULTILINE_QUOTES = ('"""', "'''", "`")
# What can hold a quote mark that opens nothing: strings, comments, a regex literal.
_TOKEN = re.compile(
    rf"\"\"\"|'''|{_STRING.pattern}|`|/\*.*?\*/|^\s*\*.*|(?:^|(?<=[\s;]))(?://|#).*"
    r"|(?:(?<=[(,=])|(?<=\breturn))\s*/(?![/*])(?:\\.|[^/\\])+/"
)
# ``super().save()``, ``base.Save()``: the method of the base itself, never an override.
_ON_BASE = re.compile(r"\b(?:super(?:\([^()]*\))?\s*(?:\.|::)|base\.|parent::)\s*$")


@dataclass(frozen=True)
class CallSite:
    """One call: where it is, how it runs, and what orders it among its siblings."""

    line: int | None
    context: str = "always"
    order: tuple[int, ...] = (0, 0, 0)
    # The call names the base class's own method, so no override answers it.
    on_base: bool = False
    # The interface or base method the code names, when its implementation runs.
    named: str | None = None
    # How the caller reaches the function: see ``flow_trace.RELATIONS``.
    relation: str = "calls"


#: A callee with no recorded line comes after every call whose place is known.
UNPLACED = CallSite(None, order=(2, 0, 0))


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _open_brackets(text: str) -> int:
    return text.count("(") - text.count(")")


def _open_block(text: str) -> bool:
    """Whether *text* ends inside a brace block; braces between brackets hold a value."""
    depth = blocks = 0
    for char in text:
        depth += (char == "(") - (char == ")")
        if depth == 0:
            blocks = max(0, blocks + (char == "{") - (char == "}"))
    return blocks > 0


def _hands_closure(text: str, opener: str, called: bool, below: Iterable[str] = ()) -> bool:
    """Whether *text* ends inside a function handed to the last *opener*, or right at one.

    ``run().catch(handler())`` calls ``handler`` itself at once, so what follows
    *text* counts only when it is not *called*: ``each(this::save)``. *below* are
    the lines from *text* up to the call, where the function can start.
    """
    at = text.rfind(opener)
    if at < 0 or _open_brackets(text[at:]) <= 0:
        return False
    if not called:
        return True
    given = "\n".join((text[at + len(opener) - 1 :], *map(code_only, below)))
    return bool(_CLOSURE.search(given) or _FIRST_CLOSURE.match(given))


def _taken_by(text: str, called: bool = False, below: Iterable[str] = ()) -> str | None:
    """The block of a function handed to a call that *text* leaves open, or a Rust error arm.

    *text* is blanked by :func:`code_only`.
    """
    if _ERR_ARM.match(text) or (_IF_ERR.match(text) and _open_block(text)):
        return "handler"
    if _hands_closure(text, ".catch(", called, below):
        return "handler"
    if any(_hands_closure(text, each, called, below) for each in _EACH):
        return "loop"
    blocks = list(_EACH_BLOCK.finditer(text))
    return "loop" if blocks and not _BLOCK_END.search(text, blocks[-1].end()) else None


def _keyword(text: str) -> tuple[re.Match[str], str] | None:
    """The block keyword *text* starts with, and the kind of block it opens."""
    head = _HEAD.match(text)
    kind = _BLOCK_OF.get(head.group(1)) if head else None
    if head is None or kind is None or _NOT_A_HEAD.match(text, head.end()):
        return None
    if head.group(1) == "select" and text[head.end() :].lstrip()[:1] == "(":
        return None
    return head, kind


def _block_of(text: str, called: bool, below: Iterable[str]) -> str | None:
    """The kind of block a line opens, when its call sits deeper, after the lines *below*."""
    if taken := _taken_by(code_only(text), called, below):
        return taken
    if found := _keyword(text):
        return found[1]
    if _EXPRESSION_ARMS.search(text):
        return "arm"
    return "branch" if _EXPRESSION_IF.search(text) else None


def _in_condition(head: str, until: list[str]) -> bool:
    """Whether the condition *head* opens is still open after the lines *until* the call."""
    keyword = _ELSE_IF.match(head) or _HEAD.match(head)
    rest = code_only(head)[keyword.end() :].lstrip() if keyword else ""
    if rest.startswith("(") and (close := _signature_end(rest)):
        after = rest[close + 1 :].lstrip()
        if after and not _CONDITION_GOES_ON.match(after):
            return False  # ``if (!ok) return report(``: the open bracket is the body's
    depth = _open_brackets(rest)
    for text in until:
        if depth <= 0:
            return False
        depth += _open_brackets(code_only(text))
    return depth > 0


def _enclosing(lines: list[str], line: int, def_line: int, col: int) -> list[str]:
    """Kinds of the blocks around the call at *line*, *col*, innermost first, up to the definition."""
    kinds: list[str] = []
    limit = _indent(lines[line - 1])
    called = bool(_CALLED.match(lines[line - 1], col))
    before = code_only(lines[line - 1])[:col]
    for number in range(line - 1, max(def_line, 1) - 1, -1):
        if limit == 0:
            break
        text = lines[number - 1]
        indent = _indent(text)
        # ``} catch (e) {`` opens a block like any other head.
        stripped = text.strip().lstrip("}").strip()
        if not stripped or indent >= limit or stripped.startswith(_COMMENT):
            continue
        if stripped == "{":  # the head is above, at the brace's own indent
            limit = indent + 1
            continue
        if stripped.startswith((")", "]")) and not _taken_by(code_only(stripped)):
            continue
        if _SCOPE.match(stripped):
            break
        limit = indent
        below = [*lines[number : line - 1], before]
        kind = _block_of(stripped, called, below)
        if kind == "branch" and _in_condition(stripped, below):
            kind = "test" if _ELSE_IF.match(stripped) else None
        if kind:
            kinds.append(kind)
    return kinds


def _past_condition(rest: str) -> bool:
    """Whether *rest*, the text from a block's condition up to a call, has entered the block.

    *rest* is blanked by :func:`code_only`.
    """
    if _open_block(rest):
        return True
    if other := _ELSE_ON_LINE.search(rest):
        body = rest[other.end() :]
        return not re.search(r"[{;]", body)
    rest = rest.lstrip()
    if re.match(r"[^{]*:\s", rest) and not rest.startswith("("):
        return True  # ``if ok: call()``
    if rest.startswith("("):  # ``if (x) call();``, ``if (x) { call();``
        close = _signature_end(rest)
        after = rest[close + 1 :].lstrip()
        if not close or not after.startswith("{"):
            return bool(close) and ";" not in after
    return False


def _same_line(text: str, col: int) -> str | None:
    """The block a call at *col* of its own line sits in: ``if (x) call();``."""
    before = code_only(text)[:col].lstrip().lstrip("}").lstrip()
    if taken := _taken_by(before, called=bool(_CALLED.match(text, col))):
        return taken
    if _INLINE_ARM.search(before):
        return "arm"
    found = _keyword(before)
    if found is None:
        return None
    head, kind = found
    if kind == "cleanup":
        return kind
    if other := _ELSE_IF.match(before):
        # Its condition is itself reached only sometimes.
        return kind if _past_condition(before[other.end() :]) else "test"
    rest = before[head.end() :]
    if head.group(1) in ("else", "default"):
        return kind
    if kind == "arm" and re.search(r":\s|->|=>", rest):
        return kind
    return kind if _past_condition(rest) else None


# Where ``//`` is an operator.
_SLASHES_COMPUTE = frozenset({"python", "perl", "julia", "lua", "luau"})


_ESCAPED = re.compile(r"\\[\\`]")


def source_lines(language: str | None, lines: list[str]) -> list[str]:
    """*lines* as the readers here take them: ``//`` always starts a comment, a backtick is a mark."""
    # Only here does a backslash keep a backtick inside its string: Go's raw strings end there.
    if language and calling_family(language) == "typescript":
        return [_ESCAPED.sub("  ", t) for t in lines]
    return [t.replace("//", "/ ") for t in lines] if language in _SLASHES_COMPUTE else lines


def code_only(text: str) -> str:
    """*text* with its quoted strings and comments blanked, every column kept."""

    def blank(found: re.Match[str]) -> str:
        return " " * len(found.group())

    def template(found: re.Match[str]) -> str:
        parts = _INTERPOLATION.split(found.group())
        return "".join(p if i % 2 else " " * len(p) for i, p in enumerate(parts))

    return _LINE_COMMENT.sub(blank, _TEMPLATE.sub(template, _STRING.sub(blank, text)))


def _find_call(text: str, names: Collection[str]) -> re.Match[str] | None:
    """Where *text* calls one of *names*; a string counts only when the code does not."""
    code = code_only(text)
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


def _folded(
    lines: list[str], line: int, def_line: int
) -> tuple[list[str], tuple[int, int] | None]:
    """*lines* with each multi-line string above *line* folded into the line it opens on,
    and the line and column where the one around *line* opens.

    The text of a string has an indent of its own, and its words are not blocks. A line
    as deep as the opening one stays: it ends no block, and the mark may open no string.
    """
    if not any(mark in t for t in lines[def_line - 1 : line - 1] for mark in _MULTILINE_QUOTES):
        return lines, None
    out, quote, home, column = list(lines), "", 0, 0
    for number in range(def_line, line):
        text, at = lines[number - 1], 0
        if quote:
            close = text.find(quote)
            if close >= 0 or _indent(text) < _indent(lines[home - 1]):
                out[number - 1] = ""
            if close < 0:
                continue
            at = len(out[home - 1])
            out[home - 1] += text[close + len(quote) :]
        else:
            home = number
        quote = ""
        while token := _TOKEN.search(out[home - 1], at):
            at = token.end()
            if token.group() not in _MULTILINE_QUOTES:
                continue
            close = out[home - 1].find(token.group(), at)
            if close < 0:
                quote, column = token.group(), token.start()
                out[home - 1] = out[home - 1][:column] + '""'
                break
            at = close + len(token.group())
    return out, (home, column) if quote else None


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
        text = code_only(lines[number - 1])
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
    lines, opened = _folded(lines, line, def_line or 1)
    if opened:
        line, col = opened
    text = lines[line - 1]
    if _WITH.match(text):
        return "with"
    here = _same_line(text, col)
    kinds = ([here] if here else []) + _enclosing(lines, line, def_line or 1, col)
    return _context_of(kinds, text.strip(), here == "branch" or not col)


def _context_of(kinds: list[str], stripped: str, in_body: bool) -> str:
    """The context that *kinds*, the blocks around a call from the inside out, amount to.

    *in_body* is false for a call in the condition that opens its own line, *stripped*.
    """
    for kind in ("handler", "cleanup", "loop"):
        if kind in kinds:
            return kind
    inner = next((k for k in kinds if k in ("branch", "arm", "test")), None)
    # A return in a ``case`` is that case's answer, not a way out of the function.
    if (in_body and _GUARD_RETURN.match(stripped)) or (inner == "branch" and _RETURN.match(stripped)):
        return "early_exit"
    return "conditional" if inner else "always"


def _deferred_by(
    lines: list[str], line: int, def_line: int, col: int, end: tuple[int, int]
) -> list[int]:
    """Lines of the ``defer`` s that hold back the call at *col*..*end*, innermost first.

    ``defer a().Save(b())`` holds back ``Save`` alone: Go runs the receiver and
    the arguments at once.
    """
    held: list[int] = []
    limit = _indent(lines[line - 1]) + 1
    if re.match(r"\s*defer\s+(?!func\b|\{)", lines[line - 1]):
        rest = code_only(lines[end[0] - 1])[end[1] :].strip()
        if rest not in ("", ";") and not rest.startswith("//"):
            return []
    elif re.match(r"\s*defer\b", lines[line - 1]):
        before = code_only(lines[line - 1])[:col]
        if "}" in before and before.count("{") == before.count("}"):
            return []  # ``defer func(v int) { .. }(build())``
    for number in range(line, max(def_line, 1) - 1, -1):
        text = lines[number - 1]
        if text.strip() and _indent(text) < limit:
            if re.match(r"\s*defer\b", text):
                held.append(number)
            limit = _indent(text)
    return held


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
        cleanup = context == "cleanup"
        above = _folded(lines, line, def_line or 1)[0] if cleanup else lines
        held = _deferred_by(above, line, def_line or 1, col, end) if cleanup else []
        # The last ``defer`` runs first, and its body in order.
        order = (*(part for defer in reversed(held) for part in (1, -defer)), 0, *end)
        if not held and context == "cleanup" and re.match(r"\s*defer\b", lines[line - 1]):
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
_RUBY_NAME = re.compile(r"def\s+[\w.?!]+\s*")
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


def _own_text(text: str, flat: str) -> str | None:
    """The body in a method's *text*, ``None`` when it is a bare signature.

    *flat* is the text without what its brackets hold.
    """
    colon, brace = text.find(":", _signature_end(text)), text.find("{")
    if _COLON_BODY.match(text) and colon >= 0 and not 0 <= brace < colon:
        body = text[colon + 1 :]
        return None if _TYPE.fullmatch(body) else body  # Scala ``def x(): Int``
    if "{" in flat:
        return text[brace + 1 :].rstrip("} \n")
    if _KEYWORD_BODY.match(flat):
        rest = flat.splitlines()[1:]
        if not rest and (name := _RUBY_NAME.match(flat)):
            # ``def noop; end``, ``def area() = width * height``
            one = flat[name.end() :].strip()
            if one.startswith("="):
                return one[1:]
            return one[:-3].strip("; ") if re.search(r"\bend$", one) else None
        return "\n".join(t for t in rest if not _BODY_FRAME.fullmatch(t.strip())) if rest else None
    return flat.partition("=")[2] or None  # ``fun x() = y``


def body_of(lines: list[str], start: int | None, end: int | None) -> Body:
    """What the method at *start*..*end* does itself, read from its text."""
    if not start or start > len(lines):
        return "work"
    span = [t.strip() for t in lines[start - 1 : max(end or start, start)]]
    text = "\n".join(t for t in span if t and not t.startswith(("//", "#", "*", "/*", "@")))
    body = _own_text(text, _outside_brackets(text))
    if body is None:
        return "none"
    found = [s for s in map(str.strip, _DOCSTRING.sub("", body).splitlines()) if s]
    if any(s != "pass" and not _NO_ANSWER.fullmatch(s) for s in found):
        return "work"
    return "none" if any(map(_NO_ANSWER.fullmatch, found)) else "empty"


def _signature_end(text: str) -> int:
    """Index just past the parameter list, so its ``:`` annotations are not the body's."""
    depth = 0
    for i, char in enumerate(text):
        depth += (char == "(") - (char == ")")
        if char == ")" and depth == 0:
            return i
    return 0
