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
``("exporting", name)``             the files that declare that name outside any type
``("alias", path, name)``          what an alias of the file stands for, an answer
``("bases", type key)``            the type's written bases, and the answer made of them
``("bounds", owner, name)``        the bounds of one of its type parameters
``("member", type key, name)``     the members of that name the type itself declares
``("names", type key)``             the names of all members the type itself declares
``("declaring", name)``             the types of the repo that declare a member of that name
``("callable", name)``              whether the repo has a function or type of that name
``PAIRED``                         a symbol of the same name in another file, see below
``("sig", member id)``             a member's resolved signature, an answer
``("param", member id, position)`` one parameter's type, an answer
``("written", member id)``         its written return type, an answer
``("supers", type)``               a type with its ancestors, an answer
``("members", type, name)``        the members of a type and its ancestors, an answer
``("ext", name)``                  the extension members of that name
``("import", path, module)``       where that import of the file leads
``("imports", path)``              where any import of the file leads
``("reach", path)``                the files the includes of that file lead to
``("with", path)``                 the files that include that one, and what else they lead to
``("file", path)``                 whether the repo has that file, or a folder (``a/b/``)
``("file", "*/" + tail)``          the files whose path ends so
``("loader", member id)``          how a function loads by name what it gives, an answer
=================================  ======================================================
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .frontend import LIBRARY

#: Asked by an answer that rests on symbols beside the headers: the like of a symbol in the
#: file another build reads, the body of a function that is only declared. What it is
#: depends on the symbols and imports of all files, so any edit that others see changes it.
PAIRED = ("paired", "")

Key = tuple[Any, ...]

#: The kinds of key that are a declaration and no answer.
_DECLARED = frozenset(
    ["type", "scope", "impl", "derived", "ns", "project", "export", "exporting", "member", "names", "declaring", "callable", "ext", "import", "imports", "reach", "with", "file"]
)

#: A file's path, or the key of a cached answer.
Reader = str | Key


def _of_library(key: Key) -> bool:
    return key[0] in _DECLARED and key[1].startswith(LIBRARY)


class ReadLog:
    def __init__(self) -> None:
        # Kept as tuples: a set takes three times the memory of one, or more.
        self.reads: dict[Reader, tuple[Key, ...]] = {}
        self._reader: Reader = ""
        self._reading: set[Key] = set()
        #: Each key once, for the rows that share it.
        self._shared: dict[Key, Key] = {}
        self._outer: list[tuple[Reader, set[Key]]] = []

    def ask(self, key: Key) -> None:
        self._reading.add(key)

    def enter(self, reader: Reader) -> None:
        """What is asked from here on, *reader* asks; what it asked before is kept."""
        self._outer.append((self._reader, self._reading))
        self._reader, self._reading = reader, set()

    def leave(self) -> None:
        """Keep what the reader asked, without the declarations of the library: they only
        change with the engine."""
        # A reader that is asked again while it reads has left some already.
        self._reading.update(self.reads.get(self._reader, ()))
        one = self._shared
        self.reads[self._reader] = tuple(
            [one.setdefault(key, key) for key in self._reading if not _of_library(key)]
        )
        self._reader, self._reading = self._outer.pop()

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

    def leaves(self, file: str) -> tuple[Key, ...]:
        """The declarations the answers of *file* rest on, each once, through every cached
        answer."""
        # Answers can need each other in a circle, so each file follows them afresh.
        seen: set[Key] = set()
        found: list[Key] = []
        pending: list[Reader] = [file]
        while pending:
            for key in self.reads.get(pending.pop(), ()):
                if key in seen:
                    continue
                seen.add(key)
                if key in self.reads:
                    pending.append(key)
                else:
                    found.append(key)
        return tuple(found)


class NoLog(ReadLog):
    """For a build that nobody asks what it read: the log is a tenth of its memory."""

    def ask(self, key: Key) -> None:
        pass

    def enter(self, reader: Reader) -> None:
        pass

    def leave(self) -> None:
        pass
