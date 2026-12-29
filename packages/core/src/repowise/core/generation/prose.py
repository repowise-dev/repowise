"""Prose extraction for generated markdown pages.

Several checks care about what a page *says* rather than what it *quotes*: a
loop counter named ``I`` inside a C snippet is not the model addressing the
reader, and a JSON payload is not prose the reader has to wade through.  This
module isolates that distinction in one place so every check draws the line
the same way.

Fenced blocks are tracked line by line rather than matched with a regex so an
unterminated fence — a truncated response — still removes everything after it
instead of leaking the whole tail back into the prose.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import groupby

# Single-backtick spans: inline code, symbol names, paths.
_INLINE_CODE_RE = re.compile(r"`+[^`\n]*`+")

_FENCE_PREFIXES = ("```", "~~~")

# A token counts as a word only if it carries a letter or a digit, so bullet
# dashes, em dashes and stray pipes do not inflate the count.
_WORDISH = re.compile(r"[^\W_]")


def prose_text(content: str) -> str:
    """``content`` with fenced code blocks and inline code spans removed.

    Everything else is kept verbatim, including headings, list markers and
    table pipes, so line structure survives for callers that need it.
    """
    lines = content.splitlines()
    kept = [line for line, fenced in zip(lines, _fenced(lines), strict=True) if not fenced]
    return _INLINE_CODE_RE.sub(" ", "\n".join(kept))


def _fenced(lines: list[str]) -> list[bool]:
    """Per line, whether it belongs to a fenced block (its fence lines included)."""
    flags: list[bool] = []
    fence: str | None = None
    for line in lines:
        stripped = line.lstrip()
        if fence is None:
            fence = next((f for f in _FENCE_PREFIXES if stripped.startswith(f)), None)
            flags.append(fence is not None)
        else:
            flags.append(True)
            if stripped.startswith(fence):
                fence = None
    return flags


# An inline link to a relative target: not an image, not a web URL.
_MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[([^\]\n]+)\]\((?!https?://)[^)\n]+\)")


# reStructuredText roles (:meth:`x`, :class:`~pkg.X`) and the double-backtick
# literal. Our docstrings are predominantly Sphinx flavoured, and markdown
# renders none of it: ``:meth:`foo``` shows the role name as body text and the
# double backticks come out as a stray empty code span.
# Allow-listed rather than ``:[a-z:]+:`` so ordinary prose is left alone. A
# permissive pattern eats any "word:word:" that happens to precede a backtick,
# which turns "O(n:m:`k`)" into "O(n`k`)".
_REST_ROLE_RE = re.compile(
    r":(?:py:)?(?:(?:meth|class|func|attr|mod|data|exc|obj|const):`[~!]?\.?|(?:ref|term|doc|file|envvar):`~?)"
    r"([^`]+?)(?:\s+<[^<>`]*>)?`"
)
# Not preceded or followed by a third backtick, so a ``` fence is left intact.
_DOUBLE_TICK_RE = re.compile(r"(?<!`)``([^`\n]+)``(?!`)")


def rest_inline(text: str) -> str:
    """A docstring's Sphinx roles and double-backtick literals as Markdown code.

    ``:meth:`Store.get``` keeps the reference visible as code rather than dropping it.
    """
    return _DOUBLE_TICK_RE.sub(r"`\1`", _REST_ROLE_RE.sub(r"`\1`", text))


# In a ``.rst`` document every ``:name:`x``` is a role, whatever extension
# defines it, so the names need no list. One pattern, so none reads inside another.
_DOCUMENT_INLINE_RE = re.compile(
    r"(?<!`)``(?P<literal>\S(?:[^\n]|\n(?![ \t]*\n))*?)``(?!`)"
    r"|(?<![\w:`]):(?P<name>[a-zA-Z][\w:+.-]*):`(?P<role>[^`]+)`"
    r"|(?<![\w:`])`(?P<link>[^`]+)`__?(?!\w)"
)
# Roles whose text is code as typed: a ``<branch>`` in it is no target.
_LITERAL_ROLES = frozenset({"code", "command", "file", "kbd", "program", "samp"})
_DIRECTIVE_RE = re.compile(r"\.\. ([\w-]+)::")
_CODE_DIRECTIVES = frozenset(
    {"code", "code-block", "sourcecode", "parsed-literal", "prompt", "testcode", "highlight"}
)
_LIST_MARKERS_RE = re.compile(r"\s*(?:(?:[-*+]|\d+\.|#\.)\s+)*")


def rest_document(text: str) -> str:
    """A ``.rst`` document's roles, links and literals as Markdown, code blocks left as they are.

    A role or link with a title shows the title. The number of lines stays the
    same, so a citation of the text still counts the file's own lines.
    """
    lines = text.split("\n")
    return "\n".join(
        "\n".join(line for line, _ in group)
        if literal
        else _DOCUMENT_INLINE_RE.sub(_shown, "\n".join(line for line, _ in group))
        for literal, group in groupby(zip(lines, _literal(lines), strict=True), lambda pair: pair[1])
    )


def _shown(match: re.Match[str]) -> str:
    if literal := match["literal"]:
        # Markdown writes a literal that holds a backtick the same way.
        return match[0] if "`" in literal else f"`{literal}`"
    name, said = match["name"], match["role"] or match["link"]
    if name in _LITERAL_ROLES:
        return f"`{said}`"
    title, _, target = said.rpartition("<")
    if not (target.endswith(">") and title.strip() and title[-1].isspace()):
        return f"`{said.lstrip('~!')}`" if name else said
    shown, target = title.rstrip(), target[:-1]
    if not name and target.startswith(("http://", "https://")):
        shown = f"[{shown}]({target})"
    return shown + "\n" * (said.count("\n") - shown.count("\n"))


def _literal(lines: list[str]) -> Iterator[bool]:
    """Whether each line of a ``.rst`` document stands in a literal, code or doctest block."""
    margin: int | None = None
    doctest = False
    for line in map(str.expandtabs, lines):
        text = line.lstrip()
        doctest = bool(text) and (doctest or text.startswith(">>> "))
        if doctest or (margin is not None and (not text or len(line) - len(text) > margin)):
            yield True
            continue
        yield False
        start = _LIST_MARKERS_RE.match(line)[0]
        directive = _DIRECTIVE_RE.match(line, len(start))
        opens = directive[1] in _CODE_DIRECTIVES if directive else text.rstrip().endswith("::")
        margin = len(start) if opens else None


def unwrap_markdown_links(content: str) -> str:
    """*content* with each inline link outside code fences replaced by its text.

    For pages whose template has the wiki do the linking: a model-written link
    carries a relative href that resolves only by accident, while the text
    (usually a backticked path) is what the interlinking pass turns into a
    working link.
    """
    lines = content.splitlines(keepends=True)
    return "".join(
        line if fenced else _unwrap_line(line)
        for line, fenced in zip(lines, _fenced(lines), strict=True)
    )


def _unwrap_line(line: str) -> str:
    """One line's links unwrapped, except a match that starts inside inline
    code: ``handlers[name](event)`` is a call, not a link."""
    code = [span.span() for span in _INLINE_CODE_RE.finditer(line)]

    def text_unless_code(link: re.Match[str]) -> str:
        inside = any(start < link.start() < end for start, end in code)
        return link.group(0) if inside else link.group(1)

    return _MARKDOWN_LINK_RE.sub(text_unless_code, line)


def prose_word_count(content: str) -> int:
    """How many words of prose a page asks the reader to read.

    Code, inline code and table rows are excluded: they are looked up rather
    than read, and counting them would let a page of tables look as expensive
    as a page of argument.  Headings and list text are counted, because the
    reader does read those.
    """
    total = 0
    for line in prose_text(content).splitlines():
        if line.lstrip().startswith("|"):
            continue
        total += sum(1 for token in line.split() if _WORDISH.search(token))
    return total
