"""Blank comments, and optionally string bodies, out of Python and JS-family source.

Offsets are preserved, so a match in the masked text indexes the original.
Shared by the HTTP client extractors, convention mining and dead-code
analysis, none of which should read a name written in a comment as code.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

__all__ = ["can_mask", "drop_bracketed", "drop_jvm_comments", "mask_source", "split_jvm_comments"]

_JS_LIKE = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cts", ".cjs"})

# A ``/`` opens a regex literal (rather than dividing) when the previous
# significant character cannot end an expression. The standard heuristic, and
# enough to stop a ``/\\)/`` corrupting a parenthesis scan.
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{};+-*%~^<>")

# A ``<`` after one of these opens a JSX tag, where a tag name follows it: the characters of
# ``_REGEX_PRECEDERS`` that no comparison follows.
_TAG_PRECEDERS = frozenset("(,=:[!&|?{};>}")


# ECMAScript line terminators.
_LINE_BREAKS = frozenset("\n\r\u2028\u2029")

# Keywords an expression follows: a ``!``, ``++`` or ``--`` after one is a prefix operator.
_PREFIX_KEYWORDS = frozenset(
    {
        "await",
        "case",
        "default",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }
)

# Runs of characters that change nothing about the scan, stepped over in one match: outside and
# inside a string, for Python and for the JS family. Braces and ``>`` count only inside a JSX
# tag or a template literal's ``${}``.
_PY_CODE_RUN = re.compile(r"[^#'\"]+")
_PY_STRING_RUN = re.compile(r"[^\\'\"]+")
_JS_CODE_RUN = re.compile(r"[^/'\"`<]+")
_JS_NESTED_RUN = re.compile(r"[^/'\"`<>{}]+")
_JS_STRING_RUN = re.compile(r"[^\\'\"`$\n]+")
# A regex literal after its opening ``/``: up to its end, or to the end of the line. A ``/``
# in a character class (``/[\\/]+$/``) does not end it.
_JS_REGEX_REST = re.compile(r"(?:[^\\/\[\n]+|\\[\s\S]?|\[(?:[^\\\]\n]+|\\.)*\]?)*/?")
_NOT_NEWLINE = re.compile(r"[^\n]")


# A string, a character or a comment of Java, Kotlin or Scala, whichever opens
# first. A Scala symbol (``'name``) is none of them.
# A nested comment (Kotlin, Scala) ends at its first ``*/``: what follows stays, as text.
_JVM_TOKEN = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\\n])*"|//[^\n]*|/\*[\s\S]*?\*/'
    r"|'(?:\\u+[0-9a-fA-F]{4}|\\[0-7]{1,3}|\\.|[^'\\\n])'"
)


def drop_jvm_comments(text: str) -> str:
    """Java, Kotlin or Scala *text* with a space for each comment; offsets move, strings stay."""
    return _JVM_TOKEN.sub(lambda m: " " if m[0][0] == "/" else m[0], text)


def split_jvm_comments(text: str) -> tuple[str, str]:
    """The code of a Java, Kotlin or Scala *text* and its comments, one below the other."""
    comments = [m[0] for m in _JVM_TOKEN.finditer(text) if m[0][0] == "/"]
    return drop_jvm_comments(text), "\n".join(comments)


def _blanked(text: str, spans: list[tuple[int, int]]) -> str:
    """*text* with a space for every character of *spans*, in order, but newlines."""
    parts: list[str] = []
    kept = 0
    for start, end in spans:
        parts.append(text[kept:start])
        parts.append(_NOT_NEWLINE.sub(" ", text[start:end]))
        kept = end
    parts.append(text[kept:])
    return "".join(parts)


def _find(text: str, what: str, start: int) -> int:
    """Where *what* next stands in *text*, or the end of it."""
    at = text.find(what, start)
    return len(text) if at < 0 else at


def _closes(quote: str, ch: str) -> bool:
    """Whether *ch* ends a JS string opened by *quote*.

    A quote or apostrophe string cannot run past its line: where one seems
    to, it is JSX text (``<p>Don't</p>``), not a string.
    """
    return ch == quote or (ch == "\n" and quote != "`")


def _opens_tag(text: str, i: int, prev_sig: str) -> bool:
    """Whether the ``<`` at *i* opens a JSX tag, not a comparison or a type argument list.

    What comes before ``<`` cannot end an expression: a character that precedes a regex, or the
    keyword ``return``, not a member of that name (``this.return``). A tag after any other keyword
    (``default``, ``case``) is not read as a tag, and no tag is read inside the ``${}`` of a
    template literal.
    """
    if prev_sig in _TAG_PRECEDERS:
        return True
    j = i
    while j and text[j - 1].isspace():
        j -= 1
    return _ends_in_keyword(text, j, frozenset({"return"}))


def _in_name(ch: str) -> bool:
    """Whether *ch* can stand inside a JS name: also a combining mark or a zero-width joiner."""
    return ch in "$\u200c\u200d" or f"_{ch}".isidentifier()


def _before_blanks(text: str, end: int, spans: Sequence[tuple[int, int]]) -> int:
    """Where the code before *end* ends, without blanks, line breaks and the comments in *spans*."""
    k = len(spans)
    while end:
        if text[end - 1].isspace():
            end -= 1
            continue
        while k and spans[k - 1][1] > end:
            k -= 1
        if not k or spans[k - 1][1] != end or not text.startswith(("/*", "//"), spans[k - 1][0]):
            break
        end = spans[k - 1][0]
    return end


def _ends_in_keyword(
    text: str, end: int, keywords: frozenset[str], spans: Sequence[tuple[int, int]] = ()
) -> bool:
    """Whether the code before *end* ends in one of *keywords*, not in a member of that name.

    *spans* are the masked spans so far: a comment in them may stand between the name and its dot.
    """
    k = end
    while k and (_in_name(text[k - 1]) or text[k - 1] == "#"):
        k -= 1
    if text[k:end] not in keywords:
        return False
    # ``this.return < max`` names a member, also across spaces and a line break.
    k = _before_blanks(text, k, spans)
    return text[max(k - 1, 0) : k] != "." or text[max(k - 3, 0) : k] == "..."


def _ends_in_loop_of(text: str, end: int, spans: Sequence[tuple[int, int]]) -> bool:
    """Whether the code before *end* ends in the ``of`` of a ``for`` loop, not in a name ``of``.

    The keyword follows the loop's target: a name, or a pattern or member that ends in a bracket.
    """
    if not _ends_in_keyword(text, end, frozenset({"of"}), spans):
        return False
    k = _before_blanks(text, end - 2, spans)
    if not k or _ends_in_keyword(text, k, _PREFIX_KEYWORDS, spans):
        return False
    return text[k - 1] in "]}" or _in_name(text[k - 1])


def _operand_end(text: str, end: int, spans: list[tuple[int, int]]) -> int:
    """Where the code before *end* ends, without blanks, comments and ``!``; 0 for a line break.

    *spans* are the masked spans so far, which hold the comments.
    """
    k = len(spans)
    while end and text[end - 1] not in _LINE_BREAKS:
        if text[end - 1] == "!" or text[end - 1].isspace():
            end -= 1
            continue
        while k and spans[k - 1][1] > end:
            k -= 1
        if not k or spans[k - 1][1] != end or not text.startswith("/*", spans[k - 1][0]):
            return end
        start = spans[k - 1][0]
        if not _LINE_BREAKS.isdisjoint(text[start:end]):
            return 0
        end = start
    return 0


def _ends_postfix(text: str, last: int, spans: list[tuple[int, int]]) -> bool:
    """Whether the ``+``, ``-`` or ``!`` at *last* ends a postfix ``++``, ``--`` or ``!``.

    A postfix operator follows an operand on its line. After a ``)`` the text alone cannot
    tell ``f(x)!/2`` from ``if (x)!/re/``: only ``f(x)! / 2``, as formatters write it, counts.
    """
    op = last
    if text[last] != "!":
        first = last
        while first and text[first - 1] == text[last]:
            first -= 1
        if (last - first) % 2 == 0:
            return False  # ``a+++/x/`` is ``a++ + /x/``.
        op = last - 1
    end = _operand_end(text, op, spans)
    operand = text[max(end - 1, 0) : end]
    if operand == ")":
        return text[end] in "+-!" and text[last + 1].isspace()
    if operand and operand in "]\"'`":
        return True
    if not operand or not _in_name(operand) or _ends_in_keyword(text, end, _PREFIX_KEYWORDS, spans):
        return False
    # Nothing can be counted up or down right after the ``of`` of a loop, so there it is a name.
    return text[last] != "!" or not _ends_in_loop_of(text, end, spans)


def _opens_regex(
    text: str, i: int, prev_sig: str, prev_at: int, in_tag: bool, spans: list[tuple[int, int]]
) -> bool:
    """Whether the ``/`` at *i* opens a regex literal.

    A ``/`` of a JSX tag does not: ``</`` closes a tag, and ``/>`` ends a self-closing tag after a
    braced attribute (``<A b={x} />``). Both follow a character that precedes a regex. *in_tag* is
    true where the scan is inside a tag, outside the braces of its attributes; without it a
    ``}`` before ``/>`` is a block or an object that ends a line, and the ``/`` opens a regex.
    *prev_at* is where *prev_sig* stands, -1 once a regex was read after it.
    """
    if i and text[i - 1] == "<":
        return False
    if in_tag and prev_sig == "}" and text[i + 1 : i + 2] == ">":
        return False
    if prev_sig not in _REGEX_PRECEDERS:
        return False
    return prev_at < 0 or prev_sig not in "+-!" or not _ends_postfix(text, prev_at, spans)


def can_mask(suffix: str) -> bool:
    """Whether :func:`mask_source` reads files with *suffix* (else returns them as-is)."""
    return suffix.lower() == ".py" or suffix.lower() in _JS_LIKE


def mask_source(text: str, suffix: str, *, strings: bool = False) -> str:
    """Blank out comments — and optionally string bodies — preserving offsets.

    Every masked character is replaced by a space and newlines are kept, so the
    result is the same length as *text* and indexes into it interchangeably.
    That is what lets the call scanner match against masked text while slicing
    arguments by the same offsets.

    Two callers, two needs. Sink detection masks strings as well, because a
    ``fetch(`` inside a comment or a string is not a call — without this, a
    symbol is confirmed an HTTP wrapper by a line like
    ``// used to fetch(path) directly``, which is the name-guessing failure
    reappearing through the back door. The call-site scanner masks comments
    only, since it still has to read the URL literal it is looking for.
    """
    if not can_mask(suffix):
        return text

    spans: list[tuple[int, int]] = []
    if suffix.lower() == ".py":
        # Python: ``#`` to end of line, plus string bodies when asked. The
        # triple-quoted delimiter is read, because getting it wrong
        # desynchronises the scan for the rest of the file: a docstring
        # containing a ``"`` would close early and leave real code masked. A
        # backslash keeps the next character from closing the string in raw
        # strings too: ``r"a\"b"`` is one string (the backslash stays in its
        # value), and a raw string cannot end in a lone backslash.
        i, n = 0, len(text)
        while i < n:
            if run := _PY_CODE_RUN.match(text, i):
                i = run.end()
                continue
            ch = text[i]
            if ch == "#":
                end = _find(text, "\n", i)
                spans.append((i, end))
                i = end
                continue
            delim = text[i : i + 3] if text[i : i + 3] in ("'''", '"""') else ch
            i += len(delim)
            start = i
            while i < n and not text.startswith(delim, i):
                run = _PY_STRING_RUN.match(text, i)
                i = run.end() if run else i + (2 if text[i] == "\\" else 1)
            i = min(i, n)
            if strings:
                spans.append((start, i))
            i += len(delim)
        return _blanked(text, spans)

    i, n = 0, len(text)
    # Stack of open template literals, so a nested `` `x` `` inside ``${...}``
    # is opened rather than read as closing the outer one.
    tmpl_depth: list[int] = []
    quote = ""
    prev_sig = ""
    prev_at = -1
    # Inside a JSX tag: from its ``<`` to its ``>``, with the braces of its attributes counted.
    in_tag = False
    tag_braces = 0
    while i < n:
        if quote:
            if run := _JS_STRING_RUN.match(text, i):
                if strings:
                    spans.append(run.span())
                i = run.end()
                continue
            ch = text[i]
            if ch == "\\":
                if strings:
                    spans.append((i, min(i + 2, n)))
                i += 2
                continue
            if quote == "`" and ch == "$" and i + 1 < n and text[i + 1] == "{":
                tmpl_depth.append(1)
                quote = ""
                i += 2
                continue
            if _closes(quote, ch):
                quote = ""
            elif strings:
                spans.append((i, i + 1))
            i += 1
            continue
        if run := (_JS_NESTED_RUN if in_tag or tmpl_depth else _JS_CODE_RUN).match(text, i):
            if code := run.group().rstrip():
                prev_sig = code[-1]
                prev_at = i + len(code) - 1
            i = run.end()
            continue
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] in "/*":
            line = text[i + 1] == "/"
            end = _find(text, "\n", i) if line else min(_find(text, "*/", i) + 2, n)
            spans.append((i, end))
            i = end
            continue
        if ch == "/" and _opens_regex(text, i, prev_sig, prev_at, in_tag and not tag_braces, spans):
            end = _JS_REGEX_REST.match(text, i + 1).end()
            spans.append((i + 1, end))
            prev_at = -1
            i = end
            continue
        if ch in "'\"`":
            quote = ch
        elif tmpl_depth and ch == "}":
            tmpl_depth[-1] -= 1
            if not tmpl_depth[-1]:
                tmpl_depth.pop()
                quote = "`"
        elif tmpl_depth and ch == "{":
            tmpl_depth[-1] += 1
        elif in_tag:
            if ch == "{":
                tag_braces += 1
            elif ch == "}":
                tag_braces -= 1
            elif ch == ">" and not tag_braces:
                in_tag = False
        elif ch == "<" and _opens_tag(text, i, prev_sig):
            in_tag = True
        prev_sig = ch
        prev_at = i
        i += 1
    return _blanked(text, spans)


def drop_bracketed(text: str, opening: str, closing: str) -> str:
    """*text* without its balanced *opening*..*closing* pairs and what they hold.

    A bracket without a partner stays. One pass, however deep the nesting.
    """
    kept: list[str] = []
    opened: list[int] = []  # where in *kept* each open bracket stands
    at = 0
    for bracket in re.finditer(f"[{re.escape(opening + closing)}]", text):
        kept.append(text[at : bracket.start()])
        at = bracket.end()
        if bracket.group() == closing and opened:
            del kept[opened.pop() :]
            continue
        if bracket.group() == opening:
            opened.append(len(kept))
        kept.append(bracket.group())
    kept.append(text[at:])
    return "".join(kept)
