"""Which symbol of a file the code at a place belongs to."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Sequence
from typing import Any

from ..lang_helpers.python import is_local_definition
from ..models import TS_JS_LANGUAGES, Symbol
from ..parser_helpers import _innermost_by_line

#: ``(symbol, start byte, end byte)`` of each symbol read from a definition node. A symbol
#: keeps only its lines, so these last for one parse.
Places = Sequence[tuple[Symbol, int, int]]


class Enclosing:
    """The innermost symbol around a node, by lines and, on a line that several
    symbols share, by bytes."""

    def __init__(self, symbols: Iterable[Symbol], places: Places) -> None:
        # The body of a class in a function runs as part of that function.
        held = [
            s
            for s in symbols
            if not is_local_definition(s)
            or (s.kind != "class" and s.language not in TS_JS_LANGUAGES)
        ]
        #: ``(first line, last line, id)`` of each symbol, by start and the longest first.
        self.lines = sorted(
            [(s.start_line, s.end_line, s.id) for s in held], key=lambda r: (r[0], -r[1])
        )
        self._by_line = _innermost_by_line(self.lines)
        kept = {id(s) for s in held}
        spans = [(start, end, s.id) for s, start, end in places if id(s) in kept]
        #: The symbols whose bytes are known. Of any other, its lines have to do.
        self._placed = {span[2] for span in spans}
        self._starts, self._owners = _innermost_by_byte(spans)

    def around(self, node: Any) -> str | None:
        """The innermost symbol that *node* starts in, None outside of all."""
        line = node.start_point[0] + 1
        found = self._by_line[line] if line < len(self._by_line) else None
        if found not in self._placed:
            return found
        return self._owners[bisect_right(self._starts, node.start_byte)]


def _innermost_by_byte(
    spans: list[tuple[int, int, str]],
) -> tuple[list[int], list[str | None]]:
    """Where the innermost of *spans* changes, and which it is before the first of these
    places and from each one on. Two spans are apart or one is in the other."""
    starts: list[int] = []
    owners: list[str | None] = [None]
    open_: list[tuple[int, str]] = []

    def close(until: float) -> None:
        while open_ and open_[-1][0] <= until:
            starts.append(open_.pop()[0])
            owners.append(open_[-1][1] if open_ else None)

    for start, end, symbol_id in sorted(spans, key=lambda s: (s[0], -s[1])):
        close(start)
        end = min(end, open_[-1][0]) if open_ else end
        # Of two with the same bytes the first counts, as it does by lines.
        if open_ and starts[-1] == start and open_[-1][0] == end:
            continue
        starts.append(start)
        owners.append(symbol_id)
        open_.append((end, symbol_id))
    close(float("inf"))
    return starts, owners
