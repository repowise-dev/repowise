"""Blank comments, and optionally string bodies, out of Python and JS-family source.

Offsets are preserved, so a match in the masked text indexes the original.
Shared by the HTTP client extractors, convention mining and dead-code
analysis, none of which should read a name written in a comment as code.
"""

from __future__ import annotations

import re

__all__ = ["can_mask", "drop_bracketed", "drop_jvm_comments", "mask_source", "split_jvm_comments"]

_JS_LIKE = frozenset({".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cts", ".cjs"})

# A ``/`` opens a regex literal (rather than dividing) when the previous
# significant character cannot end an expression. The standard heuristic, and
# enough to stop a ``/\\)/`` corrupting a parenthesis scan.
_REGEX_PRECEDERS = frozenset("(,=:[!&|?{};+-*%~^<>")

# ``return!/x/`` is the minified form of ``return !/x/``: unary NOT, not a
# TypeScript non-null assertion. Other keywords that introduce an expression
# read the same way; a name that can end an expression (``x!``, ``this!``) does not.
_UNARY_BANG_KEYWORDS = frozenset(
    {
        "await",
        "case",
        "delete",
        "do",
        "else",
        "in",
        "instanceof",
        "new",
        "return",
        "throw",
        "typeof",
        "void",
        "yield",
    }
)

# A statement body may start with unary ``!`` after the condition's ``)``.
_CONTROL_CONDITION_KEYWORDS = frozenset({"if", "while", "for", "with"})

# ``$`` / ``_`` and ECMAScript IdentifierPart ZWNJ / ZWJ, which ``str.isalnum()`` rejects.
_JS_IDENT_CONT = "$_\u200c\u200d"

# A ``<`` after one of these opens a JSX tag, where a tag name follows it: the characters of
# ``_REGEX_PRECEDERS`` that no comparison follows.
_TAG_PRECEDERS = frozenset("(,=:[!&|?{};>}")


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
    k = j - len("return")
    if text[max(k, 0) : j] != "return":
        return False
    if k and (text[k - 1].isalnum() or text[k - 1] in "_$"):
        return False
    # ``this.return < max`` names a member, also across spaces and a line break.
    while k and text[k - 1].isspace():
        k -= 1
    return not (k and text[k - 1] == ".")


def _ident_part(ch: str) -> bool:
    """Whether *ch* can continue a JS/TS identifier, including ZWNJ / ZWJ."""
    return ch.isalnum() or ch in _JS_IDENT_CONT


def _skip_js_trivia(text: str, j: int) -> int:
    """Move *j* back past whitespace and JS comments immediately before it."""
    while j:
        if text[j - 1].isspace():
            j -= 1
            continue
        if j >= 2 and text[j - 2 : j] == "*/":
            start = text.rfind("/*", 0, j - 2)
            if start < 0:
                break
            j = start
            continue
        line_start = text.rfind("\n", 0, j) + 1
        comment = text.find("//", line_start, j)
        if comment >= 0:
            j = comment
            continue
        break
    return j


def _matching_open_paren(text: str, close: int) -> int:
    """Index of the ``(`` matching the ``)`` at *close*, or -1."""
    depth = 1
    i = close
    while i:
        i -= 1
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if not depth:
                return i
    return -1


def _closes_control_condition(text: str, close: int) -> bool:
    """Whether the ``)`` at *close* ends an ``if`` / ``while`` / ``for`` / ``with`` condition.

    ``if (ok)!/x/`` is unary. ``(x)!``, ``fn()!`` and ``obj.if()!`` stay postfix:
    the token before ``(`` is not a bare control keyword.
    """
    open_i = _matching_open_paren(text, close)
    if open_i < 0:
        return False
    end = _skip_js_trivia(text, open_i)
    start = end
    while start and _ident_part(text[start - 1]):
        start -= 1
    if text[start:end] not in _CONTROL_CONDITION_KEYWORDS:
        return False
    start = _skip_js_trivia(text, start)
    return not (start and text[start - 1] in ".#")


def _postfix_update(text: str, i: int, sign: str) -> bool:
    """Whether the ``/`` at *i* follows postfix ``++`` or ``--`` (*sign* is that character).

    ``i++ / 2`` divides. ``a + /x/`` and ``a+ +/x/`` stay regexes: the two signs of a
    postfix update are consecutive, and a value (an identifier, ``)`` or ``]``) stands
    immediately before them. Prefix ``++ /x/`` keeps the existing regex reading.
    Comments (``i++ /* gap */ / 2``) separate tokens like whitespace; ZWNJ / ZWJ
    may end the preceding name.
    """
    j = _skip_js_trivia(text, i)
    if j < 2 or text[j - 1] != sign or text[j - 2] != sign:
        return False
    k = _skip_js_trivia(text, j - 2)
    return bool(k) and (_ident_part(text[k - 1]) or text[k - 1] in ")]")


def _postfix_bang(text: str, i: int) -> bool:
    """Whether the ``/`` at *i* follows TypeScript's postfix non-null ``!``.

    ``x! / 2``, ``arr[0]! / 2`` and ``fn()! / 2`` divide. ``!/x/`` and ``return!/x/``
    do not: that ``!`` is unary NOT, including the minified form with no space
    after ``return``. ``this.return!`` and ``this.#return!`` name a member, so they
    are postfix. ``if (ok) !/x/`` is unary: the ``)`` closes a control-statement
    condition, not a grouped value.
    """
    j = _skip_js_trivia(text, i)
    if not j or text[j - 1] != "!":
        return False
    k = _skip_js_trivia(text, j - 1)
    if not k:
        return False
    prev = text[k - 1]
    if prev == ")":
        return not _closes_control_condition(text, k - 1)
    if prev == "]":
        return True
    if not _ident_part(prev):
        return False
    start = k - 1
    while start and _ident_part(text[start - 1]):
        start -= 1
    word = text[start:k]
    if word not in _UNARY_BANG_KEYWORDS:
        return True
    start = _skip_js_trivia(text, start)
    return bool(start) and text[start - 1] in ".#"


def _opens_regex(text: str, i: int, prev_sig: str, in_tag: bool) -> bool:
    """Whether the ``/`` at *i* opens a regex literal.

    A ``/`` of a JSX tag does not: ``</`` closes a tag, and ``/>`` ends a self-closing tag after a
    braced attribute (``<A b={x} />``). Both follow a character that precedes a regex. *in_tag* is
    true where the scan is inside a tag, outside the braces of its attributes; without it a
    ``}`` before ``/>`` is a block or an object that ends a line, and the ``/`` opens a regex.

    Postfix ``++`` / ``--`` and TypeScript's non-null ``!`` end an expression, so a ``/``
    after them divides (``i++ / 2``, ``x! / 2``). A unary ``!`` still opens a regex
    (``!/x/``, ``return !/x/``, ``return!/x/``).
    """
    if i and text[i - 1] == "<":
        return False
    if in_tag and prev_sig == "}" and text[i + 1 : i + 2] == ">":
        return False
    if prev_sig in "+-" and _postfix_update(text, i, prev_sig):
        return False
    if prev_sig == "!" and _postfix_bang(text, i):
        return False
    return prev_sig in _REGEX_PRECEDERS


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
            prev_sig = run.group().rstrip()[-1:] or prev_sig
            i = run.end()
            continue
        ch = text[i]
        if ch == "/" and i + 1 < n and text[i + 1] in "/*":
            line = text[i + 1] == "/"
            end = _find(text, "\n", i) if line else min(_find(text, "*/", i) + 2, n)
            spans.append((i, end))
            i = end
            continue
        if ch == "/" and _opens_regex(text, i, prev_sig, in_tag and not tag_braces):
            end = _JS_REGEX_REST.match(text, i + 1).end()
            spans.append((i + 1, end))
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
