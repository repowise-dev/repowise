"""A function's normalized body: what tells a moved or renamed function from new code,
and an unchanged body from an edited one.

The body is the function's code between its first and last line with comments
and whitespace dropped: each leaf token as its source text, any other text a
node holds between its children (a string's words around an escape or an
interpolation) as its own part, the function's own name blanked, and each part
tagged with its depth in the syntax tree. So a reindent, a comment edit or a
rename leaves it unchanged, while any edit to what runs changes it: imports
inside the function count, and a statement dedented out of a block (which
moves no token in Python) changes its depth. Depth is counted from the span's
shallowest part, so a function nested one level deeper reads the same.
Line-bounded: code sharing a line with the function joins its body.

The digest is an unkeyed BLAKE2b of that stream. Unlike the builtin ``hash`` it
does not change between processes, so it can be stored and compared with a
later run's.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from .health.duplication.limits import DuplicationLimits
from .health.duplication.tokenizer import _COMMENT_KINDS, _IDENTIFIER_KINDS, parse_source

if TYPE_CHECKING:
    from tree_sitter import Node

#: One part of a body: (start_line, start_byte, end_byte, identifier name or "", tree depth).
BodyRow = tuple[int, int, int, str, int]

_NAME_MARK = b"\x00"
_DEPTH_MARK = b"\x1e"
_SEPARATOR = b"\x1f"
_NEWLINE = re.compile(rb"\n")
#: Layout that parses as a node: a backslash line continuation (Python).
_LAYOUT_KINDS = frozenset({"line_continuation"})


def body_rows(root: Node, source: bytes) -> list[BodyRow]:
    """One :data:`BodyRow` per leaf token and per stretch of text a node holds
    between its children, in source order; comments, parse-error leaves and
    layout dropped.

    Ceiling: a part records its depth, not its parent's kind, so an edit that
    regroups the same leaves at the same depths reads the same (``return`` then
    a newline then ``x;`` in TypeScript, split by semicolon insertion). Upgrade
    path: tag each part with its parent's kind if such edits show up in history.

    A cursor walk, like ``tokenizer.token_rows``: the health walk stamps every
    function of every file. Text between two kept leaves that no leaf covers
    (whitespace aside) is a node's own text, such as a string's content around
    an escape sequence.
    """
    out: list[BodyRow] = []
    newlines = [m.start() for m in _NEWLINE.finditer(source)]
    cursor = root.walk()
    depth = 0
    covered = root.start_byte
    while True:
        node = cursor.node
        child_count = node.child_count
        dropped = _dropped(node, child_count)
        if dropped or child_count == 0:
            _gap_row(out, source, newlines, covered, node.start_byte, depth)
            if not dropped:
                _leaf_row(out, node, source, newlines, depth)
            covered = max(covered, node.end_byte)
        elif cursor.goto_first_child():
            depth += 1
            continue
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return out
            depth -= 1


def _dropped(node: Node, child_count: int) -> bool:
    """A comment, layout that parses as a node, or a parse-error leaf."""
    ntype = node.type
    return (
        ntype in _COMMENT_KINDS or ntype in _LAYOUT_KINDS or (child_count == 0 and node.has_error)
    )


def _gap_row(
    out: list[BodyRow], source: bytes, newlines: list[int], covered: int, start: int, depth: int
) -> None:
    """The text no leaf covers before *start*, when it holds any. Kept whole:
    inside a string, its spaces are content."""
    text = source[covered:start].lstrip()
    if text:
        out.append((bisect_left(newlines, start - len(text)) + 1, covered, start, "", depth))


def _leaf_row(
    out: list[BodyRow], node: Node, source: bytes, newlines: list[int], depth: int
) -> None:
    start, end = node.start_byte, node.end_byte
    text = source[start:end]
    # A named leaf of spaces on one line is a string's text (``" "``), one that
    # spans lines is layout (JSX text between elements on their own lines).
    if text.strip() or (text and node.is_named and b"\n" not in text):
        name = text.decode("utf-8", errors="replace") if node.type in _IDENTIFIER_KINDS else ""
        out.append((bisect_left(newlines, start) + 1, start, end, name, depth))


def file_body_rows(language: str, raw: bytes, path: str | None = None) -> list[BodyRow]:
    """Parse *raw* and return its :func:`body_rows`; empty when it cannot be parsed."""
    parsed = parse_source(language, raw, path)
    return [] if parsed is None else body_rows(*parsed)


def rows_between(
    rows: Sequence[BodyRow], starts: Sequence[int], start_line: int, end_line: int
) -> Sequence[BodyRow]:
    """The rows starting on lines *start_line* to *end_line*; *starts* is each row's start line."""
    return rows[bisect_left(starts, start_line) : bisect_right(starts, end_line)]


def crowded_long_lines(raw: bytes, start_lines: Iterable[int]) -> frozenset[int]:
    """The lines of *start_lines* named more than once and longer than the minified-line limit.

    Bodies are read by line, so each function starting on such a line would take
    the tokens of the whole bundle: one wrong body, copied once per function.
    """
    crowded = {line for line, count in Counter(start_lines).items() if count > 1}
    if not crowded:
        return frozenset()
    limit = DuplicationLimits().minified_max_line_bytes
    lines = raw.split(b"\n")
    return frozenset(
        line for line in crowded if 0 < line <= len(lines) and len(lines[line - 1]) > limit
    )


def body_parts(rows: Sequence[BodyRow], raw: bytes, name: str) -> list[bytes]:
    """Each row's source text from *raw* (identifiers spelled *name* blanked),
    tagged with its depth below the shallowest row."""
    if not rows:
        return []
    top = min(row[4] for row in rows)
    return [
        b"%d%s%s"
        % (row[4] - top, _DEPTH_MARK, _NAME_MARK if row[3] == name else raw[row[1] : row[2]])
        for row in rows
    ]


def body_digest(parts: Sequence[bytes]) -> str:
    """The 32-hex digest of a normalized body (:func:`body_parts`)."""
    return hashlib.blake2b(_SEPARATOR.join(parts), digest_size=16).hexdigest()


__all__ = [
    "BodyRow",
    "body_digest",
    "body_parts",
    "body_rows",
    "crowded_long_lines",
    "file_body_rows",
    "rows_between",
]
