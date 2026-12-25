"""Which names of a file its package lets a consumer import.

A declaration can be public in its own file and still have no public path: a
name in ``pkg/_client.py`` no public module imports, an ``export`` in
``src/utils/env.ts`` that ``src/index.ts`` never re-exports. Removing it breaks
nobody outside. This follows the imports that publish a name, from where a
consumer may import (Python: any public module, JavaScript and TypeScript: the
entry files of ``package.json``) to the file that declares it, and on to what a
published declaration hands out: its base classes and the types it names. How
each language passes a name on is read by :mod:`.published_python` and
:mod:`.published_npm`; this module holds what they share.

Only a package read to the end hides a name: one file, import or entry that
cannot be read leaves every name published (in Python, one that can lead to the
declaring file). Read at one commit, from git.

Ceilings: what a function returns without naming a type is not followed, a
module Python imports by a name put together while it runs is not seen, and a
package that lists no ``exports`` can also be imported by a path into its build,
which counts only where the build is the source itself; so does ``"./*": "./*"``.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: Files read to follow one language's imports; past it every name reads as published.
MAX_READ = 3000

#: Every name of a file.
ALL = "*"

#: A module object, which has every name whatever its star import takes.
WHOLE = "**"

#: The name here of something handed on in a way not read: any name may be it.
ANY = ""

#: The file of an import that leads somewhere this cannot read.
UNREAD = ""

#: ``(file imported from, the name there, the name here)``; :data:`ALL` for a
#: star import, :data:`WHOLE` (or :data:`ALL`, where a star import takes all
#: there is) for the module object itself.
Edge = tuple[str, str, str]

#: ``{path: the names published from it}``; ``None`` is every name.
Published = dict[str, frozenset[str] | None]


class UnreadError(Exception):
    """What the names lead through could not all be read."""


class NameFiles:
    """Files that pass names on, read when first asked for."""

    def load(self, paths: Iterable[str]) -> None:
        """Make :meth:`edges` ready for *paths*; :class:`UnreadError` when one cannot be read."""

    def edges(self, path: str) -> Iterable[Edge]:
        raise NotImplementedError

    def listed(self, path: str) -> Iterable[str] | None:
        """What a star import of *path* takes, when the file says."""


def follow(starts: Iterable[Edge], files: NameFiles) -> dict[str, set[str] | None]:
    """Every name *starts* publish, through the files that pass names on."""
    out: dict[str, set[str] | None] = {}
    seen: set[tuple[str, str]] = set()
    by_name: dict[str, dict[str, list[Edge]]] = {}
    todo = list(starts)
    while todo:
        files.load({file for file, _there, _here in todo})
        batch, todo = todo, []
        for file, name, _here in batch:
            if (file, name) in seen:
                continue
            seen.add((file, name))
            if name == ALL and (names := files.listed(file)) is not None:
                todo += [(file, n, n) for n in names]
                continue
            had = out.setdefault(file, set())
            if had is None:
                continue
            if name in (ALL, WHOLE):
                out[file] = None
                todo += files.edges(file)
                continue
            had.add(name)
            if file not in by_name:
                by_name[file] = _by_name(files.edges(file))
            edges = by_name[file]
            todo += [*edges.get(name, ()), *edges.get(ANY, ())]
            todo += [(target, name, name) for target, _there, _all in edges.get(ALL, ())]
    return out


def _by_name(edges: Iterable[Edge]) -> dict[str, list[Edge]]:
    out: dict[str, list[Edge]] = defaultdict(list)
    for edge in edges:
        out[edge[2]].append(edge)
    return out


def frozen(names: set[str] | None) -> frozenset[str] | None:
    return None if names is None else frozenset(names)


_NAME = re.compile(r"[^\W\d][\w$]*")
#: A name written as types are, or the module one is read from (``_a.Client``).
_TYPE_NAME = re.compile(r"\b(?:[A-Z][\w$]*|\w+(?=\.[A-Z]))")
#: More than one statement on a line.
_STATEMENT_AFTER = re.compile(r"[;}]\s*\w")


def handed_out(
    path: str, parsed: Any, code: str, imported: Mapping[str, Sequence[tuple[str, str]]]
) -> Iterable[Edge]:
    """What a published name of *path* gives a consumer beside itself: every
    name in its signature or in a class body outside its methods, and every type
    named anywhere in it (a base class, an object it creates), declared here or *imported* (``{name here:
    [(file, the name there)]}``). What stands outside any function or class
    (``export default { a }``, ``b = _a.b``) belongs to every name.

    *code* is the file without its imports and comments, line for line.
    """
    here = {s.name for s in parsed.symbols or () if s.parent_name is None}
    for name, words in _named_by(parsed, code).items():
        for word in words - {name}:
            if word in here:
                yield path, word, name
            for target, there in imported.get(word, ()):
                yield target, there, name


def _named_by(parsed: Any, code: str) -> dict[str, set[str]]:
    """``{top-level name: the words it names}``, what stands outside them under :data:`ANY`."""
    from repowise.core.changes.structure import _CALLABLES, _CONTAINERS

    named = _signed(parsed)
    lines = code.split("\n")
    top = [s for s in parsed.symbols or () if s.parent_name is None]
    for s in (s for s in top if s.kind in _CALLABLES | _CONTAINERS):
        span = slice(s.start_line - 1, s.end_line)
        named[s.name] |= set(_TYPE_NAME.findall("\n".join(lines[span])))
        if s.kind in _CONTAINERS:
            fields = _fields(s, parsed.symbols, lines)
            named[s.name] |= set(_NAME.findall("\n".join(fields)))
        if s.end_line > s.start_line or not _STATEMENT_AFTER.search("".join(lines[span])):
            lines[span] = [""] * len(lines[span])
    named[ANY] |= set(_NAME.findall("\n".join(lines)))
    return named


def _signed(parsed: Any) -> dict[str, set[str]]:
    """``{top-level name: the words of its signature, its members' and its bases}``."""
    named: dict[str, set[str]] = defaultdict(set)
    for s in parsed.symbols or ():
        if s.parent_name is None or s.visibility != "private":
            named[s.parent_name or s.name] |= set(_NAME.findall(s.signature or ""))
    for h in parsed.heritage or ():
        named[h.child_name] |= set(_NAME.findall(h.parent_name))
    return named


def _fields(cls: Any, symbols: Iterable[Any], lines: list[str]) -> list[str]:
    """The lines of *cls* that stand in none of its methods."""
    from repowise.core.changes.structure import _CALLABLES

    inner = {
        n
        for s in symbols
        if s.parent_name == cls.name and s.kind in _CALLABLES
        for n in range(s.start_line, s.end_line + 1)
    }
    return [lines[n - 1] for n in range(cls.start_line, cls.end_line + 1) if n not in inner]


def without(text: str, statements: Iterable[str]) -> str:
    """*text* with each of *statements* blanked, line for line."""
    for statement in statements:
        text = text.replace(statement, "\n" * statement.count("\n"))
    return text


def blank(m: re.Match[str]) -> str:
    """The match's own line breaks, so what follows keeps its line."""
    return "\n" * m[0].count("\n")
