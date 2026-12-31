"""The edges a reach walk reads, held in memory, and the loop that feeds them to it.

A walk (:mod:`.walk`) never reads edges itself. It yields a :class:`Need` - "the
reliable callers of these symbols", "the importers of these files" - and is sent
the rows back. :func:`run` answers from a :class:`WalkMaps` built from a graph
held in memory; the database adapter answers the same needs with one query per
level. Both drive the one walk, so the two cannot disagree about a row.
"""

from __future__ import annotations

from collections.abc import Collection, Generator, Mapping
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal, NamedTuple, TypeVar

from repowise.core.ingestion.models import EXECUTION_EDGE_TYPES, FILE_DEPENDENCY_EDGE_TYPES
from repowise.core.test_paths import is_test_related_path, is_test_support_module

from .hubs import call_hub_files
from .model import UNRELIABLE_CALL_ORIGINS

NeedKind = Literal["declared", "callers", "importers", "known", "chained"]


class Need(NamedTuple):
    """What a walk asks for next.

    ``declared``: ``(file, symbol)`` for each symbol the files define.
    ``callers``: ``(caller, callee)`` along reliable execution edges into the nodes.
    ``importers``: ``(dependent, dependency)`` along file-dependency edges into the files.
    ``known``: the subset of the paths the index holds a node for.
    ``chained``: the subset of the files some chain of imports leads to from a test.
    """

    kind: NeedKind
    keys: tuple[str, ...]


_T = TypeVar("_T")
Walk = Generator[Need, Any, _T]

# The conftest -> test hint older indexes stored made a conftest read as each
# test's importer; the test -> conftest edge already records the relation.
# Upgrade path: drop this once such indexes are rebuilt.
LEGACY_CONFTEST_HINT = "pytest_conftest"


def is_legacy_conftest_hint(edge_type: str | None, hint_source: str | None) -> bool:
    return edge_type == "dynamic_uses" and hint_source == LEGACY_CONFTEST_HINT


#: Sources whose ``type_only`` imports never run: a Python import under
#: ``if TYPE_CHECKING:``, or any import in a stub. A TypeScript ``import type``
#: stays, since a type-checking runner (ts-jest) compiles it with the test.
NEVER_RUN_SUFFIXES = (".py", ".pyi")


def never_runs(source: str, type_only: Any) -> bool:
    """Whether the dependency edge from *source* is never executed, so no test reaches
    through it. On a package ``__init__.py`` such an edge would otherwise reach every
    module under the package (:meth:`ImportGraph.with_package_inits`)."""
    return bool(type_only) and source.endswith(NEVER_RUN_SUFFIXES)


@dataclass(frozen=True)
class ImportGraph:
    """Every file-dependency edge, reversed (``{file: files depending on it}``), read once.

    The import walk is unbounded on the selection path, so on a hub it runs
    dozens of levels; one bulk read replaces a query per level. Either source
    gives the same answer: the walk reaches a fixpoint, so edge order does not
    matter. Kept per index state (``cached_import_graphs``), so a reader never
    changes it.
    """

    importers: Mapping[str, tuple[str, ...]]

    def edges_into(self, targets: Collection[str]) -> list[tuple[str, str]]:
        """``(dependent, dependency)`` pairs, as a ``importers`` :class:`Need` is answered."""
        return [(src, t) for t in targets for src in self.importers.get(t, ())]

    def hops(self, sources: Collection[str]) -> dict[str, int]:
        """``{file: fewest dependency hops from any of *sources*}``, sources at 0.

        One multi-source breadth-first pass through every file, tests
        included, so a test importing a reached helper is one hop past it.
        """
        best = dict.fromkeys(sources, 0)
        frontier = list(best)
        depth = 0
        while frontier:
            depth += 1
            fresh = [
                d for node in frontier for d in self.importers.get(node, ()) if d not in best
            ]
            fresh = list(dict.fromkeys(fresh))
            best.update(dict.fromkeys(fresh, depth))
            frontier = fresh
        return best

    def loaded_by(self, tests: Collection[str]) -> frozenset[str]:
        """The files any chain of imports leads to from one of *tests*, one pass over
        the graph. A chain ends at another test, as the reverse walk's does."""
        imports: dict[str, list[str]] = {}
        for dependency, dependents in self.importers.items():
            for dependent in dependents:
                imports.setdefault(dependent, []).append(dependency)
        found: set[str] = set()
        frontier = list(tests)
        while frontier:
            for dependency in imports.get(frontier.pop(), ()):
                if dependency not in found:
                    found.add(dependency)
                    if dependency not in tests:
                        frontier.append(dependency)
        return frozenset(found)

    def with_package_inits(self) -> ImportGraph:
        """This graph plus the edge every Python import adds: a module depends on each
        production ``__init__.py`` above it.

        Importing ``pkg.a.b`` runs ``pkg/__init__.py`` and ``pkg/a/__init__.py``
        first, so whatever those import reaches every test importing anything
        under ``pkg``. No import statement records that, so the graph holds no
        such edge. Every ancestor counts, whether or not the directories between
        are regular packages (a namespace subpackage still runs the regular
        package above it): over-selection, never a missed test. A test
        package's ``__init__.py`` is left out; selection already stands it for
        every test under its directory.
        """
        files = set(self.importers) | {s for srcs in self.importers.values() for s in srcs}
        inits = {
            f for f in files
            if f.rpartition("/")[2] == "__init__.py" and not is_test_related_path(f)
        }  # fmt: skip
        if not inits:
            return self

        @cache
        def above(directory: str) -> tuple[str, ...]:
            """The inits in *directory* and the directories over it."""
            init = f"{directory}/__init__.py" if directory else "__init__.py"
            here = (init,) if init in inits else ()
            return here + (above(directory.rpartition("/")[0]) if directory else ())

        out = {t: list(s) for t, s in self.importers.items()}
        for f in files:
            if not f.endswith(".py"):
                continue
            directory = f.rpartition("/")[0]
            for init in above(directory):
                if init != f:
                    out.setdefault(init, []).append(f)
        return ImportGraph({t: tuple(sorted(set(s))) for t, s in out.items()})


@dataclass(frozen=True)
class WalkMaps:
    """The adjacency a reach walk reads, from :func:`build_walk_maps`.

    ``declares`` maps a file to the symbols it defines, ``callers`` a node to the
    nodes with a reliable execution edge into it, ``imports`` a file to the
    files depending on it. ``files`` are the file nodes and ``test_files`` the
    ones ingestion stored ``is_test`` on.
    """

    declares: Mapping[str, tuple[str, ...]]
    callers: Mapping[str, tuple[str, ...]]
    imports: ImportGraph
    files: frozenset[str]
    test_files: frozenset[str]

    def hubs(self) -> frozenset[str]:
        """:func:`~.hubs.call_hub_files` by these maps' call fan-in."""
        return call_hub_files({n: len(c) for n, c in self.callers.items()}, self.test_files)

    def answer(self, need: Need) -> Any:
        if need.kind == "declared":
            return [(f, s) for f in need.keys for s in self.declares.get(f, ())]
        if need.kind == "callers":
            return [(c, n) for n in need.keys for c in self.callers.get(n, ())]
        if need.kind == "importers":
            return self.imports.edges_into(need.keys)
        if need.kind == "chained":
            return self.imports.loaded_by(self.test_files).intersection(need.keys)
        return {path for path in need.keys if path in self.files}


def run(walk: Walk[_T], maps: WalkMaps) -> _T:
    """Drive *walk* to its answer from *maps*."""
    try:
        need = next(walk)
        while True:
            need = walk.send(maps.answer(need))
    except StopIteration as done:
        return done.value


def build_walk_maps(graph: Any) -> WalkMaps:
    """:class:`WalkMaps` from a NetworkX graph, or the node-link dict it serialises to.

    Nodes carry ``node_type`` and ``is_test``; edges carry ``edge_type`` and,
    for calls, ``resolution_origin``. Edges are kept the way the stored graph's
    reader keeps them: calls resolved by a name guess
    (:data:`UNRELIABLE_CALL_ORIGINS`) are dropped. ``None`` gives empty maps.
    """
    if isinstance(graph, Mapping):
        import networkx as nx

        key = "edges" if "edges" in graph else "links"
        graph = nx.node_link_graph(graph, edges=key)
    files: set[str] = set()
    tests: set[str] = set()
    declares: dict[str, set[str]] = {}
    callers: dict[str, set[str]] = {}
    importers: dict[str, set[str]] = {}
    if graph is not None:
        for node, attrs in graph.nodes(data=True):
            if attrs.get("node_type") == "file":
                files.add(node)
                if attrs.get("is_test") and not is_test_support_module(node):
                    tests.add(node)
        for source, target, attrs in graph.edges(data=True):
            edge_type = attrs.get("edge_type")
            if edge_type == "defines":
                declares.setdefault(source, set()).add(target)
            if (
                edge_type in EXECUTION_EDGE_TYPES
                and attrs.get("resolution_origin") not in UNRELIABLE_CALL_ORIGINS
            ):
                callers.setdefault(target, set()).add(source)
            if (
                edge_type in FILE_DEPENDENCY_EDGE_TYPES
                and not is_legacy_conftest_hint(edge_type, attrs.get("hint_source"))
                and not never_runs(source, attrs.get("type_only"))
            ):
                importers.setdefault(target, set()).add(source)
    # Sorted, so a bounded walk does not depend on the order edges were added in.
    return WalkMaps(
        declares={k: tuple(sorted(v)) for k, v in declares.items()},
        callers={k: tuple(sorted(v)) for k, v in callers.items()},
        imports=ImportGraph({k: tuple(sorted(v)) for k, v in importers.items()}),
        files=frozenset(files),
        test_files=frozenset(tests),
    )
