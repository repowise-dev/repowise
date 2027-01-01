"""One answer to "can anything reach this file?".

The dead-code analyzer asks it to report a file nobody imports as
``unreachable_file``. The state it needs is passed in
(:class:`ReachabilityRescues`), so another pass can ask the same question and
get the same answer instead of keeping a copy of the rules.

Leaf in its own imports: the three per-language reachability helpers,
:mod:`constants` for the never-flag globs, and :mod:`repowise.core.ids`.
It does not reach the analyzer.
"""

from __future__ import annotations

from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from repowise.core.entry_candidacy import is_reachability_root
from repowise.core.ids import ASSET_NODE_TYPE, SYMBOL_SEP, file_path_of, is_external

from ...ingestion.barrels import BARREL_FILENAMES
from ...ingestion.cohesion import is_written_import, records_no_use
from ...ingestion.models import NON_CODE_EDGE_TYPES
from .constants import never_flag_path
from .cpp_reachability import build_cpp_package_files, is_cpp_file_reachable, is_cpp_path
from .go_reachability import build_go_package_files, is_go_file_reachable
from .jvm_reachability import build_jvm_package_files, is_jvm_file_reachable

#: Edge types that record association rather than dependency. A co-change edge
#: says two files were committed together and a doc link says prose names a
#: file; neither is a path any code can take, so neither answers "does anything import this".
_NON_DEPENDENCY_EDGES: frozenset[str] = NON_CODE_EDGE_TYPES

_JVM_SUFFIXES: tuple[str, ...] = (".java", ".kt")

CSHARP_SUFFIX = ".cs"

_SWIFT_SUFFIX = ".swift"

#: Objective-C implementation files, which no source ever imports.
_OBJC_SOURCE_SUFFIXES: tuple[str, ...] = (".m", ".mm")


@dataclass(frozen=True)
class PackageFileMap:
    """Package-directory → member-file maps for the package-granular languages.

    Built from the graph alone (see the ``build_*_package_files`` helpers), so
    any caller holding a graph can supply it. One object rather than three
    arguments because the predicate needs whichever map matches the path and a
    caller has no reason to supply a subset.
    """

    go: dict[str, list[str]] = field(default_factory=dict)
    jvm: dict[str, list[str]] = field(default_factory=dict)
    cpp: dict[str, list[str]] = field(default_factory=dict)


def build_package_file_map(graph: Any) -> PackageFileMap:
    """Build all three package maps in one call.

    Each builder is one pass over the node ids testing a filename suffix, so
    building all three on a repo that uses none of the languages costs three
    scans and yields three empty dicts. Callers cache the result rather than
    building per candidate.
    """
    return PackageFileMap(
        go=build_go_package_files(graph),
        jvm=build_jvm_package_files(graph),
        cpp=build_cpp_package_files(graph),
    )


@dataclass(frozen=True)
class ReachabilityRescues:
    """Evidence, built by the caller, that rescues a file with no importer.

    ``package_files`` is the one field whose absence changes the answer rather
    than narrowing it. Go, JVM and C/C++ imports name a *package*, so most
    files in a live package carry no file-level in-edge at all; a caller
    without the map would call an entire language unreachable. ``None`` means
    "not checked", and the predicate resolves an unchecked package-granular
    file to reachable, the forgiving direction. The analyzer supplies the map,
    so that default is a safety net for a caller that cannot.

    ``whitelist`` is the path-exact exemption list from ``analyze()``'s config
    argument. It is here so the analyzer's unreachable-files pass has *no*
    reachability limb left of its own; no CLI path populates it today, so it is
    empty in every shipped run.

    ``bundler_alias_targets`` is a narrow allowlist — a handful of shim paths
    per repo — and defaults to empty. A caller that omits it is stricter than
    the analyzer for exactly those paths, and no wider.

    Ceiling, deliberate: ``bundler_alias_targets`` is still caller-supplied
    because finding it needs a source scan of the bundler configs, which this
    module has no business doing. The never-flag glob set used to be listed
    here too; it is a pure function of a path, so it moved into
    :mod:`constants` and the predicate now applies it to every caller. What
    must *not* happen is widening the defaults into a blanket rescue: that
    would answer "reachable" for every unimported TS/JS file and stop this
    being a predicate.
    """

    bundler_alias_targets: AbstractSet[str] = frozenset()
    whitelist: AbstractSet[str] = frozenset()
    package_files: PackageFileMap | None = None
    #: C# files with no importer that another file of a project able to see
    #: them names by type (see :mod:`csharp_reachability`). Needs source text,
    #: so ``None`` is "not checked" and, like ``package_files``, resolves a
    #: ``.cs`` file to reachable.
    csharp_named_files: AbstractSet[str] | None = None
    #: Swift files with no importer that a use edge, a type name or an extended
    #: type reaches (see :mod:`swift_reachability`). ``None`` is "not checked"
    #: and resolves a ``.swift`` file to reachable, as for C#.
    swift_named_files: AbstractSet[str] | None = None
    #: Apex files a root or a live file reaches (see :mod:`apex_reachability`).
    #: ``None`` is "not checked" and resolves an Apex file to reachable.
    apex_live_files: AbstractSet[str] | None = None
    #: Files declaring a type the repository's own meta-annotation registers
    #: (``@UseCase`` carrying ``@Service``), read from source by the analyzer.
    meta_registered_files: AbstractSet[str] = frozenset()
    #: Checkout used to distinguish licensed libraries from first-party C/C++ code.
    repo_root: Path | None = None


#: Prefix of an :class:`repowise.core.ids.ExternalId`, matched textually rather
#: than through ``ids.parse``. Every in-edge of every candidate goes through
#: the tests below, and ``parse`` allocates a dataclass per call: on a 175k-node
#: graph that one construction was most of a 13x slowdown against the
#: ``in_degree`` read this replaced. Rendered form is pinned by
#: ``tests/unit/test_ids.py``, and ``analyzer._is_synthetic_node`` already
#: matches the same two prefixes textually.
_EXTERNAL_PREFIX = "external:"


def _is_external_package(node: str) -> bool:
    """Third-party code we merely name, as opposed to a framework anchor."""
    return node.startswith(_EXTERNAL_PREFIX)


def is_foreign_edge(node: str, path: str) -> bool:
    """Whether a graph neighbour is another file rather than *path* itself.

    Graph node ids are either a file path or ``<file path>::<symbol>``. Both
    spellings of "this file" are dropped so a dependency list only ever names
    other files.
    """
    if is_external(node):
        return False
    return node != path and file_path_of(node) != path


def _is_structural_edge(neighbor: str, path: str, edge_data: Mapping[str, Any], graph: Any) -> bool:
    """Whether a graph edge between *neighbor* and *path* is a code dependency.

    Its own function because "which edges count" is exactly what the two
    callers disagreed on, and the disagreement is invisible when it is spelled
    inline at each site. Symbol containment (``defines``) is out because the
    neighbour is not a file; co-change is out because it is history, not code.
    """
    # Cheapest test first, and ordered so the two string tests below run only
    # on edges that survive it. This runs once per in-edge of every candidate.
    if edge_data.get("edge_type", "imports") in _NON_DEPENDENCY_EDGES:
        return False
    if neighbor == path:
        return False
    if graph.nodes.get(neighbor, {}).get("node_type", "file") not in ("file", ASSET_NODE_TYPE):
        return False
    # A symbol id is ``<file path>::<symbol>``, so only an id carrying the
    # separator can be another spelling of this file. Guarding the call keeps
    # ``ids.parse`` off the hot path for ordinary file-to-file edges.
    #
    # Load-bearing assumption: no knowledge-graph id ever enters this graph.
    # ``file_path_of`` also resolves a ``KgFileId`` (``file:a.py``) to a path,
    # and that spelling carries no ``::``, so it would slip through here. The
    # graph builder only ever adds a bare path, ``path::Name``, ``external:``
    # or ``framework:`` (``ingestion/graph/builder.py``), and no node id in the
    # 41-repo corpus carries a ``file:`` prefix.
    return not (SYMBOL_SEP in neighbor and file_path_of(neighbor) == path)


def file_dependency_neighbors(
    graph: Any, path: str, *, incoming: bool, uses_only: bool = False, imports_only: bool = False
) -> list[str]:
    """Structural file neighbours of *path* in the requested direction.

    Every file-to-file edge except co-change counts, which keeps import,
    type-use, framework and future structural edge types while excluding
    symbol containment and historical association. Code we do not own is
    excluded outright: this list names files, and a reader following it wants
    somewhere in the repository to go. ``uses_only`` also drops edges that
    record no use (a Go package sibling, the reverse of a header pair):
    reachability needs them, a count of the files that use *path* does not.
    ``imports_only`` keeps the uses the source writes as an import, for text
    that says so: a type used from the same package or a name a framework
    registers is a use, not an import.
    """
    if path not in graph:
        return []

    edges = graph.in_edges(path, data=True) if incoming else graph.out_edges(path, data=True)
    neighbors = []
    for source, target, edge_data in edges:
        neighbor = source if incoming else target
        if is_external(neighbor) or graph.nodes.get(neighbor, {}).get("language") == "external":
            continue
        if uses_only and records_no_use(edge_data, source, target):
            continue
        if imports_only and not is_written_import(
            edge_data.get("edge_type", "imports"), edge_data.get("hint_source")
        ):
            continue
        if _is_structural_edge(neighbor, path, edge_data, graph):
            neighbors.append(neighbor)
    return neighbors


def has_dependency_importer(graph: Any, path: str) -> bool:
    """Whether anything in the graph depends on *path*.

    Replaces a raw ``graph.in_degree(path) > 0``, which counted a co-change
    edge — "these two files were committed together" — as an import, and
    counted a file's own symbols and a self-import as importers of it.

    A ``framework:`` anchor counts and an ``external:`` one does not, the same
    split the zombie-package pass already makes: a framework anchor records
    that a runtime loads this file (a TYPO3 ``ext_localconf.php`` has no
    source-level importer and is not dead), whereas an ``external:`` node is a
    third-party package we merely name.
    """
    if path not in graph:
        return False
    return any(
        not _is_external_package(source) and _is_structural_edge(source, path, edge_data, graph)
        for source, _target, edge_data in graph.in_edges(path, data=True)
    )


def _is_exempt(path: str, node_data: Mapping[str, Any], rescues: ReachabilityRescues) -> bool:
    """Whether *path* is never judged for what it is, which does not say that anything uses it."""
    return (
        # Workspace-driven never-flag, set by language warmups that read the build
        # manifest (Gradle non-``main`` source sets, Cargo ``[[example]]`` targets).
        bool(node_data.get("is_never_flag"))
        # Convention globs: shell scripts invoked by name, framework file-system
        # routes, migration scripts. Reached from outside the import graph the same
        # way an entry point is, so this belongs to the question, not to the
        # analyzer that used to own the matcher.
        or never_flag_path(path, rescues.repo_root)
        or path in rescues.whitelist
        # BARREL_FILENAMES entries are strictly lowercase matching standard file-system
        # conventions (e.g. index.ts, __init__.py, mod.rs).
        or PurePosixPath(path).name in BARREL_FILENAMES
    )


def _is_root(node_data: Mapping[str, Any]) -> bool:
    """Whether a file is an entry point, framework-instantiated or a published API contract."""
    return is_reachability_root(node_data) or bool(node_data.get("is_api_contract"))


def is_only_exempt(path: str, graph: Any, rescues: ReachabilityRescues) -> bool:
    """Whether :func:`is_file_reachable` answers for *path* without any sign that it is used."""
    data = graph.nodes[path]
    return (
        not _is_root(data)
        and not has_dependency_importer(graph, path)
        and _is_exempt(path, data, rescues)
    )


def is_file_reachable(
    path: str,
    graph: Any,
    rescues: ReachabilityRescues | None = None,
) -> bool:
    """Whether anything in the repository can reach *path*.

    ``False`` means "no importer and no rescue applies" — the condition the
    dead-code analyzer reports as ``unreachable_file``.

    *path* must be a file node id; a caller holding a symbol id resolves it
    first. An id that is not in the graph answers ``True``, because an
    unresolvable node is unchecked rather than unreachable.
    """
    if path not in graph:
        return True

    rescues = rescues or ReachabilityRescues()
    node_data = graph.nodes.get(path, {})

    # Conventional entry points, framework-instantiated files and published
    # API contracts are reached from outside the graph. Nothing imports
    # ``main.py`` either.
    if _is_root(node_data) or _is_exempt(path, node_data, rescues):
        return True
    if path in rescues.meta_registered_files:
        return True
    # Bundler ``resolve.alias`` targets are reached through the aliased package
    # name; only the config names them by path.
    if path in rescues.bundler_alias_targets:
        return True

    # Nothing ever ``#import``s an Objective-C ``.m``: the header declares the
    # interface and the implementation is joined to it by target membership in
    # the Xcode project, which is not source. ``in_degree=0`` on a ``.m`` is
    # therefore a property of the language rather than evidence of deadness,
    # and left alone it reported every implementation file in a library as
    # unreachable. The header answers for it. Recursion is one level deep: a
    # ``.h`` never re-enters this branch.
    if path.endswith(_OBJC_SOURCE_SUFFIXES) and node_data.get("language") == "objectivec":
        header = f"{path.rsplit('.', 1)[0]}.h"
        if header in graph and is_file_reachable(header, graph, rescues):
            return True

    packages = rescues.package_files
    if path.endswith((".go", ".templ")):
        return True if packages is None else is_go_file_reachable(path, graph, packages.go)
    if path.endswith(_JVM_SUFFIXES):
        return True if packages is None else is_jvm_file_reachable(path, graph, packages.jvm)
    if is_cpp_path(path):
        return True if packages is None else is_cpp_file_reachable(path, graph, packages.cpp)
    if _named_rescue(path, node_data, rescues):
        return True

    return has_dependency_importer(graph, path)


def _named_rescue(path: str, node_data: Mapping[str, Any], rescues: ReachabilityRescues) -> bool:
    """Whether *path*'s name-granular rescue (C#, Swift, Apex) reaches it; unchecked reaches."""
    if path.endswith(CSHARP_SUFFIX):
        named = rescues.csharp_named_files
    elif path.endswith(_SWIFT_SUFFIX):
        named = rescues.swift_named_files
    elif node_data.get("language") == "apex":
        named = rescues.apex_live_files
    else:
        return False
    return named is None or path in named
