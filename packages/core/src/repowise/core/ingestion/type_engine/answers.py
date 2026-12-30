"""Answers computed once and kept, the same whoever asks first.

An answer can need itself: a base named through the type that inherits it, a return
worked out from a function that calls back. Every answer on such a cycle is unknown.
Keeping what the first asker happened to see would make edges depend on file order,
so the groups of answers that need each other are found while they are computed
(Tarjan's strongly connected components), and inside a group every member is unknown.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from .reads import Key, ReadLog

T = TypeVar("T")


class _Frame:
    """One answer being computed."""

    __slots__ = ("cyclic", "index", "low")

    def __init__(self, index: int) -> None:
        self.index = self.low = index
        self.cyclic = False


class Answers:
    def __init__(self, log: ReadLog) -> None:
        self._log = log
        #: Every answer that is known for good.
        self.settled: dict[Key, Any] = {}
        #: Computed or being computed, and in a group whose first member is not done.
        self._open: dict[Key, int] = {}
        self._group: list[Key] = []
        self._frames: list[_Frame] = []
        #: What the finished members of an open group will be.
        self._pending: dict[Key, Any] = {}
        #: Settled as unknown on a cycle.
        self._cyclic: set[Key] = set()
        self._count = 0

    def held(self, key: Key) -> Any:
        """The answer called *key* where it is settled, else None. Spares the caller
        building what :meth:`get` needs."""
        value = self.settled.get(key)
        if value is not None:
            self._log.ask(key)
        return value

    def drop(self, key: Key) -> None:
        """Forget the settled answer called *key*. It is worked out again if asked. One of
        a cycle stays: alone, with the others settled, it would come out as a value."""
        if key not in self._cyclic:
            self.settled.pop(key, None)

    def get(self, key: Key, compute: Callable[[], T], unknown: T) -> T:
        """The answer called *key*. *unknown* is what it is on a cycle."""
        self._log.ask(key)
        if key in self.settled:
            known: T = self.settled[key]
            return known
        index = self._open.get(key)
        if index is not None:
            asking = self._frames[-1]
            asking.low = min(asking.low, index)
            asking.cyclic = True
            return unknown
        frame = _Frame(self._count)
        self._count += 1
        self._open[key] = frame.index
        self._group.append(key)
        self._frames.append(frame)
        self._log.enter(key)
        try:
            value = compute()
        except BaseException:
            self._abandon(key)
            raise
        finally:
            self._log.leave()
        self._frames.pop()
        if frame.low < frame.index:
            # Part of an outer answer's group. *unknown* stands until that one closes it.
            above = self._frames[-1]
            above.low = min(above.low, frame.low)
            above.cyclic = True
            self._pending[key] = unknown
            return unknown
        if frame.cyclic:
            self._cyclic.add(key)
            value = unknown
        return self._close(key, value)

    def _close(self, key: Key, value: T) -> T:
        """Settle *key* and everything of its group."""
        while (member := self._group.pop()) != key:
            del self._open[member]
            self.settled[member] = self._pending.pop(member)
            self._cyclic.add(member)
        del self._open[key]
        self.settled[key] = value
        return value

    def _abandon(self, key: Key) -> None:
        """Forget *key* and what was opened under it: its computation failed."""
        self._frames.pop()
        while self._group:
            member = self._group.pop()
            self._open.pop(member, None)
            self._pending.pop(member, None)
            if member == key:
                return
