"""Text without its bracketed parts."""

from __future__ import annotations

import re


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
