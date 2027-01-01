"""The graph symbols of one file, by where their declaration starts."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...models import CallSite, Symbol
from ..enclosing import Enclosing


class SymbolIds:
    """Which symbol a declaration node became, and which nodes became none on purpose."""

    def __init__(
        self,
        symbols: Iterable[Symbol],
        dropped: Iterable[Symbol],
        called: Iterable[CallSite] = (),
        enclosing: Enclosing | None = None,
        written: bytes = b"",
    ) -> None:
        self._ids: dict[tuple[int, str], list[str]] = {}
        self._symbols = list(symbols)
        #: The text of the file, with what the grammar was not shown.
        self.written = written
        #: The calls of the file, from a lowering that reads them too.
        self.calls: list[CallSite] = []
        #: The calls that a query found, by the place of the name.
        self.called = {call.start_byte: call for call in called}
        for symbol in self._symbols:
            self._ids.setdefault((symbol.start_line, symbol.name), []).append(symbol.id)
        #: The symbol that a node is in, None outside of all.
        self.around = (enclosing or Enclosing((), ())).around
        self._dropped = [(s.start_line, s.end_line) for s in dropped]

    def at(self, node: Any, name: str) -> str | None:
        """The symbol *node* declares as *name*. Ask once per declaration, in source
        order: two of one name can share a line."""
        ids = self._ids.get((node.start_point[0] + 1, name))
        if not ids:
            return None
        return ids.pop(0) if len(ids) > 1 else ids[0]

    def synthesized(self) -> list[Symbol]:
        """The symbols no source declares: those of an annotation processor or compiler."""
        return [symbol for symbol in self._symbols if symbol.is_synthesized]

    def keeps(self, node: Any) -> bool:
        """Whether *node* lies outside every declaration the parser left out."""
        line = node.start_point[0] + 1
        return not any(start <= line <= end for start, end in self._dropped)

    def on(self, line: int, name: str) -> str | None:
        """The symbol *name* declared on *line*, for a node of a part parsed on its own."""
        ids = self._ids.get((line, name))
        return ids[0] if ids else None
