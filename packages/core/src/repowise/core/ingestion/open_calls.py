"""The calls that may run code of the repo where nothing says which: one record, one reader.

A call ends as one of three things: an edge nobody doubts, a call known to leave the repo,
or an :class:`OpenCall`. A guessed edge (``resolution_basis.GUESSED_ORIGINS``) has one too,
as a proven call between the same two symbols hides the guess on their one edge.

A row is a reason to hold back, never a sign of use. It cannot speak for a name that is not
written (``getattr(x, name)``), for code the parser gives no call sites (macro bodies,
templates), for a function called as a value under another name, or for a library that runs
an override of ours.

The rows of a file stand on its node, packed, with the version of the record. A file without them is unread, which is not
the same as one without open calls.
"""

from __future__ import annotations

import json
import zlib
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from .languages.families import called_groups, groups_of

#: Bump when what is recorded changes: a file with another version counts as unread.
OPEN_CALLS_VERSION = 1
#: The attribute of a file's node, ``(version, packed rows)``. Only this module reads it.
OPEN_CALLS_ATTR = "open_calls"

#: Languages that call a name in any case. The names of others that do (Pascal, Apex,
#: COBOL) are brought to one case when they are parsed.
_IGNORES_CASE = frozenset({"php", "vbnet"})
#: Constructors that are called by the name of their class.
_CONSTRUCTORS = frozenset({"__init__", "__new__", "__construct", "constructor"})


class Undecided(NamedTuple):
    """Why a call has no answer, and what it may run."""

    reason: str
    #: Symbol ids.
    candidates: tuple[str, ...] = ()
    #: Whether it runs no code of the repo but :attr:`candidates` and their overrides.
    closed: bool = False


class OpenCall(NamedTuple):
    """The calls of one name in one symbol that ended the same way."""

    #: As its declaration has it, where the file imports it under another name.
    name: str
    #: A symbol id, the module symbol for code outside every function.
    caller: str
    #: The first of their lines, to quote. The others would double the record.
    line: int
    reason: str
    candidates: tuple[str, ...] = ()
    closed: bool = False


class OpenCallLog:
    """The open calls of one file, while they are resolved."""

    def __init__(self) -> None:
        self._lines: dict[tuple[str, str, Undecided], int] = {}

    def add(self, name: str, caller: str, line: int, why: Undecided) -> None:
        key = (name, caller, why)
        self._lines[key] = min(line, self._lines.get(key, line))

    def rows(self) -> tuple[OpenCall, ...]:
        return tuple(
            OpenCall(name, caller, line, *why)
            for (name, caller, why), line in sorted(self._lines.items())
        )


def stamp_open_calls(graph: Any, path: str, rows: Iterable[OpenCall]) -> None:
    """Record that the calls of the file *path* were read, and which stayed open."""
    by_caller: dict[str, list[tuple[Any, ...]]] = {}
    for name, caller, line, reason, candidates, closed in rows:
        rest = (candidates, closed) if candidates or closed else ()
        # A caller is in the file, so its id starts with the path.
        by_caller.setdefault(caller.removeprefix(path), []).append((name, line, reason, *rest))
    text = json.dumps(by_caller, separators=(",", ":")) if by_caller else ""
    graph.nodes[path][OPEN_CALLS_ATTR] = (OPEN_CALLS_VERSION, zlib.compress(text.encode(), 9))


def add_open_references(graph: Any, path: str, rows: Iterable[OpenCall]) -> None:
    """Add the functions the file *path* hands over by a name nothing settles. Its calls
    are stamped before, and a file whose calls were not read stays unread."""
    calls = recorded(path, graph.nodes[path])
    # An engine keeps no answer for a name that stands for a plain value.
    handed = [row for row in rows if row.reason != "too_large"]
    if calls is not None and handed:
        stamp_open_calls(graph, path, dict.fromkeys((*calls, *handed)))


def recorded(path: str, node: Mapping[str, Any]) -> tuple[OpenCall, ...] | None:
    """The open calls on the *node* of the file *path*, or None where its calls were not read."""
    version, packed = node.get(OPEN_CALLS_ATTR) or (None, b"")
    if version != OPEN_CALLS_VERSION:
        return None
    return tuple(
        OpenCall(name, path + caller, line, reason, *_known(*rest))
        for caller, calls in json.loads(zlib.decompress(packed) or b"{}").items()
        for name, line, reason, *rest in calls
    )


def _known(candidates: Iterable[str] = (), closed: bool = False) -> tuple[tuple[str, ...], bool]:
    return tuple(candidates), closed


def unread(attrs: Mapping[str, Any]) -> dict[str, Any]:
    """The attributes of a node kept from an earlier graph for a file that did not parse."""
    return {key: value for key, value in attrs.items() if key != OPEN_CALLS_ATTR}


class OpenCalls:
    """Which open calls of *graph* could run a symbol."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph
        self._named: dict[tuple[str, str], list[OpenCall]] = {}
        #: Those written in a language that ignores case, whatever the callee's own does.
        self._named_any_case: dict[tuple[str, str], list[OpenCall]] = {}
        self._naming: dict[str, list[OpenCall]] = {}
        unread: set[str] = set()
        for path, node in graph.nodes(data=True):
            if node.get("node_type") != "file":
                continue
            language = node.get("language") or ""
            rows = recorded(path, node)
            if (rows is None or node.get("has_error")) and _has_calls(language):
                unread.add(path)
            for row in rows or ():
                self._add(language, row)
        #: Files whose calls nobody read, or only in part. One that is not in the graph
        #: at all (too large, no grammar) is for the caller to know.
        self.unread_files = frozenset(unread)

    def _add(self, language: str, call: OpenCall) -> None:
        for candidate in call.candidates:
            self._naming.setdefault(candidate, []).append(call)
        if not call.closed:
            named, name = self._named, call.name
            if language in _IGNORES_CASE:
                named, name = self._named_any_case, name.lower()
            for group in called_groups(language):
                named.setdefault((group, name), []).append(call)

    def naming(self, symbol_id: str) -> tuple[OpenCall, ...]:
        """The open calls with *symbol_id* among their candidates."""
        return tuple(self._naming.get(symbol_id, ()))

    def reaching(self, symbol_id: str) -> tuple[OpenCall, ...]:
        """The open calls that could run *symbol_id*: those that name it or a member it
        overrides, and those that call its name and may run anything."""
        found = [call for base in self._overridden(symbol_id) for call in self.naming(base)]
        node = self._graph.nodes.get(symbol_id, {})
        language, name = node.get("language") or "", node.get("name") or ""
        names = {name}
        if name in _CONSTRUCTORS and node.get("parent_name"):
            names.add(node["parent_name"].rpartition("::")[2])
        for written in sorted(names):
            for group in groups_of(language):
                found += self._named.get((group, written), ())
                found += self._named_any_case.get((group, written.lower()), ())
        return tuple(dict.fromkeys(found))

    def _overridden(self, symbol_id: str) -> list[str]:
        """*symbol_id* and every member a call of which may run it."""
        found = [symbol_id]
        for member in found:
            if member in self._graph:
                found += [
                    base
                    for base in self._graph.predecessors(member)
                    if self._graph[base][member].get("edge_type") == "dispatches_to"
                    and base not in found
                ]
        return found


def _has_calls(language: str) -> bool:
    from .languages.registry import REGISTRY

    return bool(language) and language not in REGISTRY.unparseable_or_unknown_languages()
