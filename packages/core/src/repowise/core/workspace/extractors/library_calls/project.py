"""The repo as value reading sees it: its source files, and the calls stored for it.

A file is lowered when first asked for. Which call reaches which function, and
which one leaves the repo, comes from the stored graph (``calls`` edges and
``external_call_sites``), never from matching names here.
"""

from __future__ import annotations

import json
import logging
import posixpath
import re
from collections import defaultdict
from collections.abc import Collection, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cached_property
from typing import TYPE_CHECKING, NamedTuple

from .budget import Budget
from .expressions import Call, Expr, Function, Member, Module, Name, This, Unread
from .java_reader import read_java
from .python_reader import read_python

if TYPE_CHECKING:
    from repowise.core.workspace.repo_index import RepoIndex

#: The languages that are read, by the end of a file's name.
_READERS = {".py": read_python, ".java": read_java}
_log = logging.getLogger("repowise.workspace.library_calls")


class LibrarySite(NamedTuple):
    """A stored reference into a library: ``requests.get`` on *line*."""

    line: int
    symbol: str


#: Symbol id -> the symbols at the other end of its calls, with the lines of the calls.
#: None for a function that is named without a call, as one handed to a thread is.
_Calls = dict[str, list[tuple[str, frozenset[int] | None]]]


@dataclass
class StoredCalls:
    """The stored rows value reading joins, of files in :data:`_READERS`' languages."""

    sites: dict[str, list[LibrarySite]] = field(default_factory=lambda: defaultdict(list))
    callees: _Calls = field(default_factory=lambda: defaultdict(list))
    callers: _Calls = field(default_factory=lambda: defaultdict(list))
    #: File -> the files with a class that extends one of its classes.
    heirs: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))


async def load_stored_calls(index: RepoIndex, packages: Collection[str]) -> StoredCalls | None:
    """The stored calls of *index*'s repo into *packages*, and between its functions.

    None when the index holds no complete ``external_call_sites``, or no row of *packages*.
    """
    from sqlalchemy import or_, select
    from sqlalchemy.exc import SQLAlchemyError

    from repowise.core.persistence.crud.external_call_sites import external_call_sites_complete
    from repowise.core.persistence.models import ExternalCallSiteRow, GraphEdge

    session, stored = index.session, StoredCalls()
    if session is None:
        return None
    row, edge = ExternalCallSiteRow, GraphEdge
    try:
        if not await external_call_sites_complete(session, index.repo_id):
            return None
        sites = await session.execute(
            select(row.file_path, row.line, row.module, row.symbol_path).where(
                row.repository_id == index.repo_id,
                row.package.in_(sorted(packages)),
                row.symbol_path != "",
            )
        )
        for path, line, module, symbol in sites:
            if _suffix(path) in _READERS:
                stored.sites[path].append(LibrarySite(line, f"{module}.{symbol}"))
        if not stored.sites:
            return None
        ends = sorted({_suffix(path) for path in stored.sites})
        edges = await session.execute(
            select(
                edge.source_node_id, edge.target_node_id, edge.edge_type, edge.call_lines_json
            ).where(
                edge.repository_id == index.repo_id,
                edge.edge_type.in_(("calls", "extends", "implements", "references")),
                or_(*(edge.target_node_id.like(f"%{end}::%") for end in ends)),
            )
        )
    except (SQLAlchemyError, AttributeError, TypeError):
        return None  # a stand-in session, or an index without these tables
    for source, target, kind, lines in edges:
        if kind in ("extends", "implements"):
            stored.heirs[target.partition("::")[0]].add(source.partition("::")[0])
            continue
        at = None if kind == "references" else frozenset(json.loads(lines or "[]"))
        stored.callees[source].append((target, at))
        stored.callers[target].append((source, at))
    # Rows come in the order they were written, which an update changes.
    for ends in (*stored.callees.values(), *stored.callers.values()):
        ends.sort(key=lambda end: (end[0], sorted(end[1] or ())))
    return stored


def _suffix(path: str) -> str:
    return posixpath.splitext(path)[1]


def _read(path: str, source: str) -> Module | None:
    """The file at *path*, or None: one that fails costs its own calls only."""
    try:
        return _READERS[_suffix(path)](path, source)
    except Exception:
        _log.warning(
            "Reading the library calls of %s failed; skipped that file", path, exc_info=True
        )
        return None


def _on(call: Call, lines: Collection[int] | None) -> bool:
    return lines is not None and any(n in lines for n in range(call.lines[0], call.lines[1] + 1))


class Project:
    """Lookups over *sources* (path -> text) and the *stored* rows of one repo."""

    def __init__(self, sources: Mapping[str, str], index: RepoIndex, stored: StoredCalls) -> None:
        self.sources = {p: text for p, text in sources.items() if _suffix(p) in _READERS}
        self.stored = stored
        self.budget = Budget()
        self._index = index
        self._modules: dict[str, Module | None] = {}
        self._ids: dict[Function, str] = {}
        self._functions: dict[str, Function] = {}
        self._callees: dict[Call, list[Function]] = {}
        self._sites: dict[str, dict[int, list[LibrarySite]]] = {}
        self._config: dict[str, list[tuple[Function, Expr]]] = {}
        self._named_on: dict[tuple[Function, str], set[str]] = {}

    # -- Files and functions -----------------------------------------------

    def module(self, path: str) -> Module | None:
        if path not in self._modules:
            source = self.sources.get(path)
            module = self._modules[path] = _read(path, source) if source else None
            symbols = {
                (s.name, s.end_line): s.symbol_id for s in self._index.symbols_for_file(path)
            }
            for fn in module.functions if module else ():
                if symbol_id := symbols.get((fn.name, fn.end)):
                    self._ids[fn] = symbol_id
                    self._functions[symbol_id] = fn
        return self._modules[path]

    def symbol_id(self, fn: Function) -> str | None:
        return self._ids.get(fn)

    def _function(self, symbol_id: str) -> Function | None:
        self.module(symbol_id.partition("::")[0])
        return self._functions.get(symbol_id)

    # -- Calls -------------------------------------------------------------

    def callees(self, fn: Function, call: Call) -> list[Function]:
        """The repo functions *call*, written in *fn*, reaches."""
        if call not in self._callees:
            ends = self.stored.callees.get(self._ids.get(fn, ""), ())
            found = [self._function(t) for t, lines in ends if call.handed or _on(call, lines)]
            reached = [g for g in dict.fromkeys(found) if g is not None and g.name == call.name]
            if call.handed and not self._is_the_only(reached, fn, call):
                reached = []
            self._callees[call] = reached
        return self._callees[call]

    def _is_the_only(self, reached: list[Function], fn: Function, call: Call) -> bool:
        """Whether *call*, a name that *fn* hands over, can mean nothing but the one in *reached*.

        The index has no line for such a name: another ``x.load`` anywhere in *fn* may be the
        one it stands for.
        """
        if len(reached) != 1:
            return False
        of = call.callee.of if isinstance(call.callee, Member) else None
        if of is None:
            return self._is_named(reached[0], fn, call.name)
        if isinstance(of, Unread) or len(self._receivers(fn, call.name)) != 1:
            return False
        if reached[0].owner is None:  # `module.load`
            return isinstance(of, Name) and self.taken(fn, of.name) is not None
        if not isinstance(of, Name):
            return True
        return len(fn.assigned.get(of.name, ())) + (of.name in fn.params) < 2

    def _is_named(self, reached: Function, fn: Function, name: str) -> bool:
        """Whether a plain *name* in *fn* is a function of the repo, as *reached* is."""
        at: Function | None = fn
        while at is not None:
            if name in at.params or name in at.assigned:
                return False
            at = at.outer
        if reached.owner is not None and reached.owner.methods.get(name) is reached:
            return False  # a method, which has no plain name
        if taken := self.taken(fn, name):
            return self.imported(fn.path, taken[0]) is not None
        return reached.path == fn.path

    def _receivers(self, fn: Function, name: str) -> set[str]:
        """What stands in front of ``.name`` in the text of *fn*."""
        if (fn, name) not in self._named_on:
            lines = self.sources[fn.path].split("\n")[max(fn.start - 1, 0) : fn.end or None]
            text = "\n".join(lines)
            self._named_on[fn, name] = {
                re.split(r"[^\w.]", text[max(m.start() - 100, 0) : m.start()].rstrip())[-1]
                for m in re.finditer(rf"\.\s*{re.escape(name)}\b", text)
            }
        return self._named_on[fn, name]

    def callers(self, fn: Function) -> Iterator[tuple[Function, Call]]:
        """Each call that reaches *fn*, with the function it is written in."""
        names, targets = {fn.name}, [self._ids.get(fn, "")]
        if fn.constructs and fn.owner is not None:
            names.add(fn.owner.name)
            targets.append(targets[0].rpartition("::")[0])
        seen: set[Call] = set()
        for g, call in self._delegating(fn) if fn.constructs else ():
            seen.add(call)
            yield g, call
        for source, lines in [end for t in targets for end in self.stored.callers.get(t, ())]:
            caller = self._function(source)
            self.budget.spend(len(caller.calls) // 16 if caller is not None else 0)
            for call in caller.calls if caller is not None and caller is not fn else ():
                if call.name not in names or call in seen:
                    continue
                if fn in self.callees(caller, call) if call.handed else _on(call, lines):
                    seen.add(call)
                    yield caller, call

    def above(self, paths: Collection[str]) -> set[str]:
        """The symbols with a call that leads into one of the files *paths*, however far down."""
        waiting = [t for t in self.stored.callers if t.partition("::")[0] in paths]
        found: set[str] = set()
        while waiting:
            for source, _ in self.stored.callers.get(waiting.pop(), ()):
                if source not in found:
                    found.add(source)
                    waiting.append(source)
        return found

    def sites_on(self, path: str, lines: tuple[int, int]) -> list[LibrarySite]:
        """The library calls stored for *lines* of the file at *path*."""
        if path not in self._sites:
            by_line = self._sites[path] = defaultdict(list)
            for site in self.stored.sites.get(path, ()):
                by_line[site.line].append(site)
        known = self._sites[path]
        return [s for n in range(lines[0], lines[1] + 1) for s in known.get(n, ())]

    def _delegating(self, fn: Function) -> Iterator[tuple[Function, Call]]:
        """The ``this(...)`` and ``super(...)`` that Java starts the constructor *fn* with.

        The index stores no call for them. The class and the number of arguments say which it is.
        """
        if fn.owner is None or _suffix(fn.path) != ".java":
            return
        for path in sorted({fn.path, *self.stored.heirs.get(fn.path, ())}):
            module = self.module(path)
            for g in module.functions if module is not None else ():
                first = next(iter(g.calls), None) if g.constructs and g.owner is not None else None
                if first is None or len(first.args) != fn.positional or g is fn:
                    continue
                above = isinstance(first.callee, Member) and first.callee.of == This(above=True)
                if first.name == fn.owner.name and (above or g.owner is fn.owner):
                    yield g, first

    # -- Names --------------------------------------------

    def taken(self, fn: Function, name: str) -> tuple[str, str | None] | None:
        """The import that gives *name* in *fn*: its own, or one of the code around it."""
        while fn.name:
            if name in fn.imports:
                return fn.imports[name]
            if fn.outer is None:
                break
            fn = fn.outer
        module = self.module(fn.path)
        return module.top.imports.get(name) if module is not None else None

    @cached_property
    def _by_name(self) -> dict[str, list[str]]:
        """Module paths by the last part of the name they are imported as."""
        out: dict[str, list[str]] = defaultdict(list)
        for path in self.sources:
            named = path.removesuffix("/__init__.py").removesuffix(_suffix(path))
            out[posixpath.basename(named)].append(path)
        return out

    def imported(self, importer: str, dotted: str) -> Module | None:
        """The repo file that *dotted* is in the file *importer*, or None when it is a library's.

        The import root is a folder *importer* is under; the nearest one wins.
        """
        tail, suffix = dotted.replace(".", "/"), _suffix(importer)
        root, found, elsewhere = "", None, []
        for path in self._by_name.get(posixpath.basename(tail), ()):
            end = f"{tail}/__init__.py" if path.endswith("/__init__.py") else f"{tail}{suffix}"
            at = path.removesuffix(end)
            if at == path or (at and not at.endswith("/")):
                continue
            elsewhere.append(path)
            inside = importer.startswith(at)
            if inside and (found is None or len(at) > len(root)):
                root, found = at, path
        if found is None and suffix == ".java" and len(elsewhere) == 1:
            found = elsewhere[0]  # another module of the build
        return self.module(found) if found is not None else None

    def config_values(self, key: str) -> list[tuple[Function, Expr]]:
        """What the repo stores as ``app.config["<key>"]``, in whatever file sets it."""
        if key not in self._config:
            stores = re.compile(rf"\.config\[\s*['\"]{re.escape(key)}['\"]\s*\]\s*=(?!=)")
            paths = [p for p, text in self.sources.items() if key in text and stores.search(text)]
            modules = [m for p in paths if (m := self.module(p)) is not None]
            self._config[key] = [found for m in modules for found in m.config.get(key, ())]
        return self._config[key]
