"""Who asked what: every question about another file, and every cached answer used.

A question is logged before it is answered, so one that found nothing is there too,
and adding the declaration it missed reaches the file that asked. A cached answer is
a reader like a file: whoever is served from the cache logs the answer's own key, and
:meth:`ReadLog.reach` follows those links back to the files.

=================================  ======================================================
``("type", simple name)``          a type of that name, wherever it could be declared
``("scope", path)``                that file's namespaces, usings, aliases or imports
``("impl", head)``                 the ``impl`` blocks for a type written with that name
``("target", type key)``           what an ``impl`` extends, an answer
``("derived", head)``              the types that write a base of that name
``("ns", name)``                   whether that namespace exists
``("project", home)``              the projects that project references
``("export", path, name)``         what that file declares as *name* outside any type
``("alias", path, name)``          what an alias of the file stands for, an answer
``("bases", type key)``            the type's written bases, and the answer made of them
``("bounds", owner, name)``        the bounds of one of its type parameters
``("member", type key, name)``     the members of that name the type itself declares
``("sig", member id)``             a member's resolved signature, an answer
``("param", member id, position)`` one parameter's type, an answer
``("written", member id)``         its written return type, an answer
``("supers", type)``               a type with its ancestors, an answer
``("members", type, name)``        the members of a type and its ancestors, an answer
``("ext", name)``                  the extension members of that name
=================================  ======================================================
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

Key = tuple[Any, ...]
#: A file's path, or the key of a cached answer.
Reader = str | Key


class ReadLog:
    def __init__(self) -> None:
        self.reads: dict[Reader, set[Key]] = {}
        self._reading: set[Key] = set()
        self._outer: list[set[Key]] = []

    def ask(self, key: Key) -> None:
        self._reading.add(key)

    def enter(self, reader: Reader) -> None:
        """What is asked from here on, *reader* asks; what it asked before is kept."""
        self._outer.append(self._reading)
        self._reading = self.reads.setdefault(reader, set())

    def leave(self) -> None:
        self._reading = self._outer.pop()

    def reach(self, changed: Iterable[Key]) -> set[str]:
        """The files whose answers may differ once *changed* did."""
        readers: dict[Key, list[Reader]] = {}
        for reader, keys in self.reads.items():
            for key in keys:
                readers.setdefault(key, []).append(reader)
        pending, seen = list(changed), set(changed)
        files: set[str] = set()
        while pending:
            for reader in readers.get(pending.pop(), ()):
                if isinstance(reader, str):
                    files.add(reader)
                elif reader not in seen:
                    seen.add(reader)
                    pending.append(reader)
        return files


class NoLog(ReadLog):
    """For a build that nobody asks what it read: the log is a tenth of its memory."""

    def ask(self, key: Key) -> None:
        pass

    def enter(self, reader: Reader) -> None:
        pass

    def leave(self) -> None:
        pass
