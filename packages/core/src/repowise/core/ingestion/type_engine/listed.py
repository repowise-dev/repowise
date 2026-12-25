"""A table with one value under most keys and several under some."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, Generic, TypeVar

K = TypeVar("K")
V = TypeVar("V")


class Listed(dict[K, Any], Generic[K, V]):
    """The values of each key, in the order they came. One alone is held bare: a list
    around each would take as much memory as the table. No value is a list itself."""

    __slots__ = ()

    def add(self, key: K, value: V) -> None:
        if key not in self:
            self[key] = value
            return
        held = self[key]
        if type(held) is list:
            held.append(value)
        else:
            self[key] = [held, value]

    def of(self, key: K) -> Sequence[V]:
        held = self.get(key)
        if held is None:
            return ()
        return held if type(held) is list else (held,)

    def each(self) -> Iterator[tuple[K, Sequence[V]]]:
        for key in self:
            yield key, self.of(key)
