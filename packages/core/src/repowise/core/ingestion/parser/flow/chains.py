"""Reads a long chain of calls (``b.a().a()...``) without nesting once per call.

A lowering reads a call by reading what it is called on, so generated builders and query
chains would run into :data:`~...type_engine.limits.MAX_NESTING`. A longer chain is read
in parts here, its start first, and each part is read on what the one before it gives::

    ("steps", exprs)     the last of *exprs*, each read with ``("last",)`` as the one before
"""

from __future__ import annotations

from typing import Any, ClassVar

from ...type_engine.facts import Expr
from .definitions import Unit, ref

#: Calls of one part. A shorter chain is lowered as it always was.
PART = 24
#: The fewest bytes a call adds to a chain: ``.a()``.
_SHORTEST = 4


class ChainReader:
    """The part of a reader of expressions that its calls go through."""

    #: The kind of node that is a call, and all kinds that hold what they are on first.
    CALL: ClassVar[str]
    LINKS: ClassVar[frozenset[str]]

    #: Where the chain starts whose calls are being read.
    _chain = -1
    #: The call that was read already, by its id, and what stands for it.
    _before: tuple[int, Expr] = (0, None)

    def one_call(self, node: Any) -> Expr:
        """The call *node*, what it is called on read first."""
        raise NotImplementedError

    def chained(self, node: Any) -> Expr:
        """The call *node*, which may end a chain of any length."""
        start = node.start_byte
        if self._chain == start:
            return self._before[1] if self._before[0] == node.id else self.one_call(node)
        ends = self._ends(node) if node.end_byte - start >= PART * _SHORTEST else []
        if ends:
            self._read_parts(ends)
        self._chain = start
        made = self.one_call(node)
        self._chain, self._before = -1, (0, None)
        return made

    def _ends(self, node: Any) -> list[Any]:
        """The calls that end a part of the chain *node*, the first one first."""
        ends: list[Any] = []
        count, on = 0, node.child(0)
        after = self.CALL
        while on is not None and (kind := on.type) in self.LINKS:
            # What is called itself may be read as one with the call around it.
            if kind == self.CALL and after != kind:
                count += 1
                if count % PART == 0:
                    ends.append(on)
            on, after = on.child(0), kind
        return ends[::-1]

    def _read_parts(self, ends: list[Any]) -> None:
        parts: list[Expr] = []
        for end in ends:
            parts.append(self._part(end))
            self._before = (end.id, ("last",))
        self._before = (ends[-1].id, ("steps", tuple(parts)))

    def _part(self, end: Any) -> Expr:
        # The arguments of the part before may have chains of their own.
        self._chain = end.start_byte
        return self.one_call(end)


class DefinedChainReader(ChainReader):
    """One whose body keeps a table of definitions: each part becomes one of them."""

    unit: Unit

    def _read_parts(self, ends: list[Any]) -> None:
        for end in ends:
            self._before = (end.id, ref((self.unit.define(self._part(end)),)))
