from __future__ import annotations

from .framework_routes import match_paren, scan_code


def call_arg_spans(content: str, paren: int) -> list[tuple[int, int]] | None:
    """``(start, end)`` of each top-level argument of the call opened at *paren*."""
    close = match_paren(content, paren)
    if close < 0:
        return None
    spans: list[tuple[int, int]] = []
    nest, at = 0, paren + 1
    for i, c, _depth in scan_code(content, paren + 1):
        if i >= close:
            break
        if c in "([{":
            nest += 1
        elif c in ")]}":
            nest -= 1
        elif c == "," and nest == 0:
            spans.append((at, i))
            at = i + 1
    if content[at:close].strip():
        spans.append((at, close))
    return spans
