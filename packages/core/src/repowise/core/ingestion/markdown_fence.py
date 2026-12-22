"""Fenced code blocks in Markdown, read one line at a time.

The one reader for callers that must know whether a line sits in a fence:
document sections (a ``#`` line in a fence is not a heading) and doc drift (a
path or anchor in a fence is an example, not a reference).

It follows CommonMark's fence rules as far as a line reader can: a run of 3+
backticks or tildes opens, a closer is a run of the same character at least as
long with nothing after it, a backtick opener's info string holds no backtick
(so ```x``` is inline code), and an opener may follow list markers
(``- ```` inside a list item). Ceiling: containers are not tracked. A fence
inside a block quote (``> ````) is not seen, and a fence whose list item ends
without a closer runs on to the next closer. markdown-it (already a
dependency) models containers; switch to its token line maps here if those
shapes show up in real documents.
"""

from __future__ import annotations

import re

_FENCE_OPEN_RE = re.compile(r"^(`{3,}|~{3,})(.*)$")
# One or more list markers before an opener: ``- ````, ``1. ````, ``- 1) ~~~``.
_LIST_MARKERS_RE = re.compile(r"^(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)+")


def fence_after(line: str, fence: str) -> str:
    """The fence open after *line*: ``""`` outside one, else its opening run.

    *fence* is what this returned for the previous line (``""`` before the
    first). A line belongs to a fence when either value is non-empty, which
    covers the opener, the content and the closer.
    """
    stripped = line.strip()
    if fence:
        if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
            return ""
        return fence
    m = _FENCE_OPEN_RE.match(_LIST_MARKERS_RE.sub("", stripped, count=1))
    if m is None or (m.group(1)[0] == "`" and "`" in m.group(2)):
        return ""
    return m.group(1)
