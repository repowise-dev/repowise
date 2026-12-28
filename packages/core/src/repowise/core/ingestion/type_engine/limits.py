"""How deep code may nest before an expression in it is left unread."""

from __future__ import annotations

import sys

#: Levels of nested syntax a lowering keeps. What is deeper reads as unknown.
MAX_NESTING = 200
#: Python frames that reading so many levels may take, with room to spare.
_FRAMES = 4_000


def make_room() -> None:
    """Let :data:`MAX_NESTING` levels be read however deep the caller already is."""
    depth, frame = 0, sys._getframe()
    while frame.f_back is not None:
        depth, frame = depth + 1, frame.f_back
    if sys.getrecursionlimit() < depth + _FRAMES:
        sys.setrecursionlimit(depth + _FRAMES)
