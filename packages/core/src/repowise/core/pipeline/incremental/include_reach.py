"""Check a patched C/C++ graph against the include reach the last build saw.

C/C++ resolution reads every file a translation unit reaches through its
includes, transitively: a declaration pairs with the definition whose file
includes its header, a class's base must be reachable from it, a bare call may
land on a free function anywhere in the reach. The file-to-file edges that
carry this reach (includes, and the type uses the resolver counts as imports)
are only known once the patched files are re-resolved, so the patch is checked
after the build.

A file whose includes changed was re-resolved by the patch, so its own sites
are right. Another file's sites read its includes in these ways:

- Another file reaches it: that file's reach moves too, and every resolver
  tier reads the reach of the file being resolved. Refused.
- Declaration/definition pairing (``CallResolver._link_declarations``) takes
  the definition whose file includes the declaring header, directly
  (``_defining_set``) or not (``_signature_candidates``), and a call to the
  declaration from any file that includes the header lands on that
  definition. A file entering or leaving the includes that declares a
  ``(parent, name)`` this file defines is refused.
- A class's bases bind through its file's includes and are filtered by its
  reach (``_cpp_followed_parents``); an inherited-member call in any file
  walks them. Refused when this file's ``extends``/``implements`` edges
  changed or one of them lands in a file entering or leaving the reach.
- A site elsewhere that resolved to a symbol of this file can read this
  file's context for what comes next: the return type of a definition, for
  ``auto x = f()`` and chained calls (``_written_returned_class``), read
  with this file's includes and its class scope. The type is read before
  overload selection settles the edge, so a site whose edge went to another
  symbol of the same ``(parent, name)`` counts too. Those sites' files are
  named in :attr:`ReachVerdict.widen`, and the caller patches again with
  them in scope, so they are re-resolved against the new includes.

A header also reads what every translation unit including it reaches
(``CallResolver._cpp_include_closure``), so a unit whose includes moved can
move the context of the headers it reaches. Such a header's own sites, the
files that reach it (they read its context for a receiver declared there)
and its symbols' users are named in :attr:`ReachVerdict.widen`; a base of its
classes that can be followed differently is refused, as for the file itself.

Every other reader (receiver typing, alias chains and free-function rivals
from the caller, the import-merged name views) is keyed by the file being
resolved or a file it reaches. Ceiling: the narrowing is only as complete as
this list; a resolver step that reads the context of a file the caller
neither reaches nor resolved a symbol into must add its test here.

A file the update added has no earlier reach; it is re-resolved in full, and a
file that starts to include it shows up as a changed reach of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from repowise.core.ingestion.models import CONTAINMENT_EDGE_TYPES

_C_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})
# Drawn by the whole-graph dispatch pass from heritage, never by resolving a site.
_DERIVED_EDGE_TYPES = frozenset({"dispatches_to", "method_implements"})
_FUNCTION_KINDS = frozenset({"function", "method"})


@dataclass(frozen=True)
class ReachVerdict:
    """What a moved include reach asks of the patch.

    ``refusal`` names why only a full build is safe; otherwise ``widen`` are
    the files to re-resolve beside the patch's scope (empty: keep the patch).
    """

    refusal: str | None = None
    widen: frozenset[str] = frozenset()


@dataclass
class _Scan:
    """One graph's reach edges, heritage edges, and symbol uses across files."""

    reach: dict[str, set[str]]
    bases: dict[str, set[tuple[str, str, str]]]
    users: dict[str, set[str]]
    key_users: dict[tuple[str | None, str | None], set[str]]


def _carries_reach(attrs: Mapping[str, Any]) -> bool:
    """An edge the resolver walks as an include (see ``GraphBuilder.build``)."""
    from repowise.core.ingestion.graph._scoped import is_import_target_edge

    return is_import_target_edge({"edge_type": "imports", **attrs})


def _reach_edge_types() -> frozenset[str | None]:
    """The edge types :func:`_carries_reach` can accept; ``None`` reads as ``imports``.

    A cheap first test over the graph's every edge, most of which are calls.
    """
    from repowise.core.ingestion.graph._scoped import IMPORT_TARGET_EDGE_TYPES

    return IMPORT_TARGET_EDGE_TYPES | {None}


def _file_of(node: str) -> str:
    return node.partition("::")[0]


def _scan(
    edges: Iterable[tuple[str, str, Mapping[str, Any]]],
    attrs_of: Callable[[str], Mapping[str, Any]],
) -> _Scan:
    scan = _Scan({}, {}, {}, {})
    reach_types = _reach_edge_types()
    for source, target, attrs in edges:
        edge_type = attrs.get("edge_type")
        if edge_type in reach_types and source != target and _carries_reach(attrs):
            scan.reach.setdefault(source, set()).add(target)
            continue
        if edge_type in CONTAINMENT_EDGE_TYPES or "::" not in target:
            continue
        owner, user = _file_of(target), _file_of(source)
        if edge_type in _HERITAGE_EDGE_TYPES:
            scan.bases.setdefault(user, set()).add((source, target, edge_type))
        if owner != user and edge_type not in _DERIVED_EDGE_TYPES:
            scan.users.setdefault(owner, set()).add(user)
            node = attrs_of(target)
            key = (node.get("parent_name"), node.get("name"))
            scan.key_users.setdefault(key, set()).add(user)
    return scan


def _was_a_file(node: str) -> bool:
    """A repository file node, not a symbol or an external module."""
    return "::" not in node and not node.startswith("external:")


def _reach(start: str, adjacency: Mapping[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    pending = [start]
    while pending:
        fresh = adjacency.get(pending.pop(), set()) - seen
        seen |= fresh
        pending.extend(fresh)
    return seen


def _reached_by_another(path: str, adjacencies: Iterable[Mapping[str, set[str]]]) -> bool:
    return any(
        path in targets and _file_of(source) != path
        for adjacency in adjacencies
        for source, targets in adjacency.items()
    )


def _pairing_moves(parsed: Any, moved: Collection[str], parsed_files: Mapping[str, Any]) -> bool:
    """Does a file in *moved* declare a ``(parent, name)`` that *parsed* defines?"""
    defined = {(s.parent_name, s.name) for s in parsed.symbols if not s.is_declaration}
    return bool(defined) and any(
        s.is_declaration and (s.parent_name, s.name) in defined
        for path in moved
        for s in parsed_files[path].symbols
    )


def _bases_move(path: str, moved: Collection[str], before: _Scan, after: _Scan) -> bool:
    old, new = before.bases.get(path, set()), after.bases.get(path, set())
    return old != new or any(_file_of(target) in moved for _source, target, _kind in old)


def _verdict_for(
    path: str, parsed_files: Mapping[str, Any], before: _Scan, after: _Scan
) -> ReachVerdict:
    """What *path*'s changed includes ask of the patch."""
    direct_before, direct_after = before.reach.get(path, set()), after.reach.get(path, set())
    if direct_before == direct_after:
        return ReachVerdict()
    moved = (_reach(path, before.reach) ^ _reach(path, after.reach)) | (
        direct_before ^ direct_after
    )
    # A deleted file counts as moved too: what this file resolved through it is gone.
    moved = {m for m in moved - {path} if m in parsed_files or _was_a_file(m)}
    if not moved:
        return ReachVerdict()
    if _reached_by_another(path, (before.reach, after.reach)):
        return ReachVerdict(f"{path}: the files its includes reach changed")
    if _pairing_moves(parsed_files[path], moved & parsed_files.keys(), parsed_files):
        return ReachVerdict(f"{path}: a file its includes reach declares what it defines")
    if _bases_move(path, moved, before, after):
        return ReachVerdict(f"{path}: a base of its classes can bind or be followed differently")
    users = _users_of(path, parsed_files, before, after)
    return ReachVerdict(widen=frozenset(users & (parsed_files.keys() - {path})))


def _users_of(path: str, parsed_files: Mapping[str, Any], before: _Scan, after: _Scan) -> set[str]:
    """Files with an edge into *path*'s symbols, or into a ``(parent, name)`` it defines."""
    users = before.users.get(path, set()) | after.users.get(path, set())
    for symbol in parsed_files[path].symbols:
        if symbol.kind in _FUNCTION_KINDS and not symbol.is_declaration:
            key = (symbol.parent_name, symbol.name)
            users |= before.key_users.get(key, set()) | after.key_users.get(key, set())
    return users


def _reversed(adjacency: Mapping[str, set[str]]) -> dict[str, set[str]]:
    flipped: dict[str, set[str]] = {}
    for source, targets in adjacency.items():
        for target in targets:
            flipped.setdefault(target, set()).add(_file_of(source))
    return flipped


def _unit_context(
    header: str, scan: _Scan, includers: Mapping[str, set[str]], reached: dict[str, set[str]]
) -> set[str]:
    """What *header* reaches with its units' shared reach, as ``_cpp_include_closure`` reads it."""
    from repowise.core.ingestion.call_resolver import including_units

    shared: set[str] | None = None
    for unit in including_units(header, includers):
        if unit not in reached:
            reached[unit] = {unit} | _reach(unit, scan.reach)
        shared = set(reached[unit]) if shared is None else shared & reached[unit]
    context = {header} | _reach(header, scan.reach) | (shared or set())
    return {node for node in context if _was_a_file(node)}


def _context_verdict(parsed_files: Mapping[str, Any], before: _Scan, after: _Scan) -> ReachVerdict:
    """What moved includes ask for the headers whose units' context they change."""
    from repowise.core.ingestion.call_resolver import is_cpp_header

    moved = {
        source
        for source in before.reach.keys() | after.reach.keys()
        if before.reach.get(source, set()) != after.reach.get(source, set())
    }
    if not moved:
        return ReachVerdict()
    includers_before, includers_after = _reversed(before.reach), _reversed(after.reach)
    # A unit's reach moves when it reaches a moved file; the headers it reaches may follow.
    units = set(moved)
    for path in moved:
        units |= _reach(path, includers_before) | _reach(path, includers_after)
    headers = {
        header
        for unit in units
        for header in _reach(unit, before.reach) | _reach(unit, after.reach)
        if header in parsed_files and is_cpp_header(header, parsed_files[header].file_info.language)
    }
    reached_before: dict[str, set[str]] = {}
    reached_after: dict[str, set[str]] = {}
    widen: set[str] = set()
    for header in sorted(headers):
        old = _unit_context(header, before, includers_before, reached_before)
        new = _unit_context(header, after, includers_after, reached_after)
        if old == new:
            continue
        if _bases_move(header, old ^ new, before, after):
            return ReachVerdict(f"{header}: a base of its classes can be followed differently")
        reaching = _reach(header, includers_before) | _reach(header, includers_after)
        widen |= {header} | reaching | _users_of(header, parsed_files, before, after)
    return ReachVerdict(widen=frozenset(widen & parsed_files.keys()))


def include_reach_verdict(
    graph: Any,
    seed: Mapping[str, Any],
    parsed_files: Mapping[str, Any],
    scope: Collection[str] = (),
) -> ReachVerdict:
    """What the patched *graph* needs to equal a full build.

    *seed* is the snapshot the patch started from and *scope* the files the
    patch re-resolved; ``widen`` holds only files outside it. Only C, C++ and
    Objective-C files are compared: no other resolver follows includes
    transitively (an Objective-C++ definition pairs with a header it reaches). A reach is
    compared over repository files, a deleted one included. A file whose includes moved
    only directly, its reach the same, still counts: pairing and the context
    reads above take the direct includes.
    """
    c_files = {
        path for path, parsed in parsed_files.items() if parsed.file_info.language in _C_LANGUAGES
    }
    if not c_files:
        return ReachVerdict()
    seed_nodes = dict(seed.get("nodes", ()))
    before = _scan(seed.get("edges", ()), lambda node: seed_nodes.get(node, {}))
    after = _scan(graph.edges(data=True), lambda node: graph.nodes[node])
    known = seed_nodes.keys()
    widen: set[str] = set()
    for path in sorted(c_files & known):
        verdict = _verdict_for(path, parsed_files, before, after)
        if verdict.refusal is not None:
            return verdict
        widen |= verdict.widen
    verdict = _context_verdict(parsed_files, before, after)
    if verdict.refusal is not None:
        return verdict
    return ReachVerdict(widen=frozenset((widen | verdict.widen) - set(scope)))
