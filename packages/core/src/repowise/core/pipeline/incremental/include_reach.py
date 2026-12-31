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
- A class's bases bind through its file's includes; an inherited-member call in
  any file walks them. Refused when this file's ``extends``/``implements`` edges
  changed or one of them lands in a file entering or leaving the reach.
- A site elsewhere that resolved to a symbol of this file can read this
  file's context for what comes next: the type a function returns is looked up
  with this file's includes. The type is read before the overload is chosen,
  so a site whose edge went to another symbol of the same
  ``(parent, name)`` counts too. Those sites' files are
  named in :attr:`ReachVerdict.widen`, and the caller patches again with
  them in scope, so they are re-resolved against the new includes.

A header also reads what every translation unit including it reaches
(``CallResolver._cpp_include_closure``), so a unit whose includes moved can
move the context of the headers it reaches. Such a header's own sites, the
files that reach it (they read its context for a receiver declared there)
and its symbols' users are named in :attr:`ReachVerdict.widen`; a base of its
classes that can be followed differently is refused, as for the file itself.

The type engine of C++ also reads the reach of a file that declares what a call
goes through, wherever it is. It logs that (``("reach", path)``), and the files
whose answers rest on a reach that moved are named in :attr:`ReachVerdict.widen`.
Where it asked what is included together with a file (``("with", path)``), any includer
of that file whose reach moved counts.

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
from functools import cached_property
from typing import Any

from repowise.core.ingestion.cpp_namespace_bodies import declared_keys
from repowise.core.ingestion.models import CONTAINMENT_EDGE_TYPES
from repowise.core.ingestion.type_engine.stored_reads import Rows, readers, unpack_rows

_C_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})
_FUNCTION_KINDS = frozenset({"function", "method"})


@dataclass(frozen=True)
class ReachVerdict:
    """What a moved include reach asks of the patch.

    ``refusal`` names why only a full build is safe; otherwise ``widen`` are
    the files to re-resolve beside the patch's scope (empty: keep the patch) and
    ``moved`` those whose own reach moved.
    """

    refusal: str | None = None
    widen: frozenset[str] = frozenset()
    moved: frozenset[str] = frozenset()


@dataclass
class _Uses:
    """One graph's heritage edges, and symbol uses across files."""

    bases: dict[str, set[tuple[str, str, str]]]
    users: dict[str, set[str]]
    key_users: dict[tuple[str | None, str | None], set[str]]


@dataclass
class _Scan:
    """One graph's reach edges, and its uses, read when a moved reach first asks for them."""

    reach: dict[str, set[str]]
    #: The part of :attr:`reach` that is written as an ``#include``.
    written: dict[str, set[str]]
    read_uses: Callable[[], _Uses]

    @cached_property
    def uses(self) -> _Uses:
        return self.read_uses()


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


def _derived_edge_types() -> frozenset[str]:
    """Edge types a pass reads off the graph, never by resolving a site."""
    from repowise.core.ingestion.graph._passes import GO_INTERFACES, OVERRIDE_DISPATCH

    return GO_INTERFACES.edge_types | OVERRIDE_DISPATCH.edge_types


def _file_of(node: str) -> str:
    return node.partition("::")[0]


def _scan(
    edges: Collection[tuple[str, str, Mapping[str, Any]]],
    attrs_of: Callable[[str], Mapping[str, Any]],
) -> _Scan:
    scan = _Scan({}, {}, lambda: _uses(edges, attrs_of))
    reach_types = _reach_edge_types()
    for source, target, attrs in edges:
        edge_type = attrs.get("edge_type")
        if edge_type in reach_types and source != target and _carries_reach(attrs):
            scan.reach.setdefault(source, set()).add(target)
            if edge_type != "type_use":
                scan.written.setdefault(source, set()).add(target)
    return scan


def _uses(
    edges: Collection[tuple[str, str, Mapping[str, Any]]],
    attrs_of: Callable[[str], Mapping[str, Any]],
) -> _Uses:
    found = _Uses({}, {}, {})
    reach_types = _reach_edge_types()
    derived_types = _derived_edge_types()
    for source, target, attrs in edges:
        edge_type = attrs.get("edge_type")
        if edge_type in CONTAINMENT_EDGE_TYPES or "::" not in target:
            continue
        if edge_type in reach_types and source != target and _carries_reach(attrs):
            continue
        owner, user = _file_of(target), _file_of(source)
        if edge_type in _HERITAGE_EDGE_TYPES:
            found.bases.setdefault(user, set()).add((source, target, edge_type))
        if owner != user and edge_type not in derived_types:
            found.users.setdefault(owner, set()).add(user)
            node = attrs_of(target)
            key = (node.get("parent_name"), node.get("name"))
            found.key_users.setdefault(key, set()).add(user)
    return found


def _was_a_file(node: str) -> bool:
    """A repository file node, not a symbol or an external module."""
    return "::" not in node and not node.startswith("external:")


def _reach(start: str, adjacency: Mapping[str, set[str]]) -> set[str]:
    return _reach_of([start], adjacency)


def _reach_of(starts: Iterable[str], adjacency: Mapping[str, set[str]]) -> set[str]:
    """What any of *starts* leads to, in one walk: a header that all of them share is read once."""
    seen: set[str] = set()
    pending = list(starts)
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
    defined = {key for s in parsed.symbols if not s.is_declaration for key in declared_keys(s)}
    return bool(defined) and any(
        s.is_declaration and (s.parent_name, s.name) in defined
        for path in moved
        for s in parsed_files[path].symbols
    )


def _bases_move(path: str, moved: Collection[str], before: _Scan, after: _Scan) -> bool:
    old, new = before.uses.bases.get(path, set()), after.uses.bases.get(path, set())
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
    return ReachVerdict(widen=frozenset(users & (parsed_files.keys() - {path})), moved=frozenset({path}))


def _users_of(path: str, parsed_files: Mapping[str, Any], before: _Scan, after: _Scan) -> set[str]:
    """Files with an edge into *path*'s symbols, or into a ``(parent, name)`` it defines."""
    old, new = before.uses, after.uses
    users = old.users.get(path, set()) | new.users.get(path, set())
    for symbol in parsed_files[path].symbols:
        if symbol.kind in _FUNCTION_KINDS and not symbol.is_declaration:
            for key in declared_keys(symbol):
                users |= old.key_users.get(key, set()) | new.key_users.get(key, set())
    return users


def _changed_sources(before: _Scan, after: _Scan) -> set[str]:
    """The files that lead to other ones now, or that include one they only used a type of."""
    return {
        source
        for old, new in ((before.reach, after.reach), (before.written, after.written))
        for source in old.keys() | new.keys()
        if old.get(source, set()) != new.get(source, set())
    }


def _reversed(adjacency: Mapping[str, set[str]]) -> dict[str, set[str]]:
    flipped: dict[str, set[str]] = {}
    for source, targets in adjacency.items():
        for target in targets:
            flipped.setdefault(target, set()).add(_file_of(source))
    return flipped


@dataclass
class _Contexts:
    """One graph's reach read the way the resolver reads a header's units' context."""

    scan: _Scan
    includers: dict[str, set[str]]
    written_includers: dict[str, set[str]]
    is_test: Callable[[str], bool]
    reached: dict[str, set[str]]

    def units(self, header: str) -> list[str]:
        from repowise.core.ingestion.call_resolver import including_units

        return including_units(header, self.written_includers, self.is_test)


def _unit_context(header: str, contexts: _Contexts) -> set[str]:
    """What *header* reaches with its units' shared reach, as ``_cpp_include_closure`` reads it."""
    scan, reached = contexts.scan, contexts.reached
    shared: set[str] | None = None
    for unit in contexts.units(header):
        if unit not in reached:
            reached[unit] = _reach(unit, scan.reach) - {unit}
        shared = set(reached[unit]) if shared is None else shared & reached[unit]
    context = {header} | _reach(header, scan.reach) | (shared or set())
    return {node for node in context if _was_a_file(node)}


def _context_verdict(parsed_files: Mapping[str, Any], before: _Scan, after: _Scan) -> ReachVerdict:
    """What moved includes ask for the headers whose units' context they change."""
    from repowise.core.ingestion.call_resolver import is_test_code

    moved = _changed_sources(before, after)
    gone = _deleted_units(moved, parsed_files)
    if gone:
        # Whether the unit was test code, which lends no context, is no longer known.
        return ReachVerdict(f"{gone[0]}: a deleted unit may have lent a header its context")

    def is_test(path: str) -> bool:
        return is_test_code(path, parsed_files.get(path))

    graphs = (
        _Contexts(before, _reversed(before.reach), _reversed(before.written), is_test, {}),
        _Contexts(after, _reversed(after.reach), _reversed(after.written), is_test, {}),
    )
    widen: set[str] = set()
    changed: set[str] = set()
    for header in _context_candidates(moved, parsed_files, graphs):
        old, new = _unit_context(header, graphs[0]), _unit_context(header, graphs[1])
        if old == new:
            continue
        changed.add(header)
        if _bases_move(header, old ^ new, before, after):
            return ReachVerdict(f"{header}: a base of its classes can be followed differently")
        found = _context_readers(header, parsed_files, graphs)
        if found is None:
            return ReachVerdict(f"{header}: the files that can read its context are too many")
        widen |= found
    return ReachVerdict(widen=frozenset(widen & parsed_files.keys()), moved=frozenset(changed))


def _deleted_units(moved: Collection[str], parsed_files: Mapping[str, Any]) -> list[str]:
    from repowise.core.ingestion.resolvers.cpp import _SOURCE_TU_EXTS

    return sorted(
        path
        for path in moved
        if path not in parsed_files and _was_a_file(path) and path.lower().endswith(_SOURCE_TU_EXTS)
    )


def _context_candidates(
    moved: Collection[str], parsed_files: Mapping[str, Any], graphs: tuple[_Contexts, _Contexts]
) -> list[str]:
    """The headers reached by a unit whose reach moved: a unit reaching a moved file, or one itself."""
    from repowise.core.ingestion.call_resolver import is_cpp_header

    units = set(moved).union(*(_reach_of(moved, contexts.includers) for contexts in graphs))
    # One walk for all: a moved import can have most of the repository above it.
    return sorted(
        {
            header
            for contexts in graphs
            for header in _reach_of(units, contexts.scan.reach)
            if header in parsed_files
            and is_cpp_header(header, parsed_files[header].file_info.language)
        }
    )


def _context_readers(
    header: str, parsed_files: Mapping[str, Any], graphs: tuple[_Contexts, _Contexts]
) -> set[str] | None:
    """Every file whose resolution can read *header*'s context, or None past the patch's limit.

    A file reaching it reads it for a receiver declared there, a file whose
    sites resolved into it reads it for a return type, and a header whose
    every unit reaches it reads it through its own context, for an alias
    followed there; and the same for each of those in turn.
    """
    from .affected import MAX_SCOPE_SHARE, SCOPE_FLOOR

    limit = max(SCOPE_FLOOR, MAX_SCOPE_SHARE * len(parsed_files))
    readers, pending = {header}, [header]
    while pending:
        node = pending.pop()
        found: set[str] = set()
        for contexts in graphs:
            reaching = _reach(node, contexts.includers)
            found |= reaching | _sharing_headers(node, reaching, contexts, parsed_files)
        if node in parsed_files:
            found |= _users_of(node, parsed_files, graphs[0].scan, graphs[1].scan)
        fresh = found - readers
        readers |= fresh
        pending.extend(fresh)
        if len(readers & parsed_files.keys()) > limit:
            return None
    return readers


def _sharing_headers(
    node: str, reaching: set[str], contexts: _Contexts, parsed_files: Mapping[str, Any]
) -> set[str]:
    """The headers whose every unit reaches *node*, so whose context holds it."""
    from repowise.core.ingestion.call_resolver import is_cpp_header

    candidates = {
        header
        for header in _reach_of(reaching, contexts.scan.reach)
        if header != node
        and header in parsed_files
        and is_cpp_header(header, parsed_files[header].file_info.language)
    }
    return {
        header
        for header in candidates
        if (units := contexts.units(header)) and set(units) <= reaching
    }


def _included_anew(rows: Rows, before: _Scan, after: _Scan) -> set[str]:
    """The files that an answer asked the includers of, and that a file whose includes moved
    leads to."""
    asked = {key[1] for row in rows.values() for key in row if key[0] == "with"}
    if not asked:
        return set()
    direct = _changed_sources(before, after)
    found: set[str] = set()
    for scan in (before, after):
        units = direct | _reach_of(direct, _reversed(scan.reach))
        found |= units | _reach_of(units, scan.reach)
    return asked & found


def _stand_ins_moved(seed_nodes: Mapping[str, Any], c_files: Collection[str]) -> list[str]:
    """The files that a file added or removed made a mock by their name, or no longer one."""
    from repowise.core.ingestion.call_receiver_typing.cpp_types import stand_ins

    known = {p for p, node in seed_nodes.items() if _was_a_file(p) and node.get("language") in _C_LANGUAGES}
    if known == c_files:
        return []
    return sorted((stand_ins(known) ^ stand_ins(c_files)) & known & set(c_files))


def include_reach_verdict(
    graph: Any,
    seed: Mapping[str, Any],
    parsed_files: Mapping[str, Any],
    scope: Collection[str] = (),
    engine_reads: bytes | None = None,
) -> ReachVerdict:
    """What the patched *graph* needs to equal a full build.

    *seed* is the snapshot the patch started from, *scope* the files the
    patch re-resolved and *engine_reads* what the last build saved of the
    typed calls; ``widen`` holds only files outside the scope. Only C, C++ and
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
    if renamed := _stand_ins_moved(seed_nodes, c_files):
        return ReachVerdict(f"{renamed[0]}: it became a mock of another file, or is none now")
    before = _scan(seed.get("edges", ()), lambda node: seed_nodes.get(node, {}))
    after = _scan(graph.edges(data=True), lambda node: graph.nodes[node])
    known = seed_nodes.keys()
    widen: set[str] = set()
    moved: set[str] = set()
    for path in sorted(c_files & known):
        verdict = _verdict_for(path, parsed_files, before, after)
        if verdict.refusal is not None:
            return verdict
        widen |= verdict.widen
        moved |= verdict.moved
    verdict = _context_verdict(parsed_files, before, after)
    if verdict.refusal is not None:
        return verdict
    moved |= verdict.moved
    if engine_reads:
        rows = unpack_rows(engine_reads)
        asked = {("reach", path) for path in moved}
        asked |= {("with", path) for path in _included_anew(rows, before, after)}
        widen |= readers(rows, asked) & parsed_files.keys()
    return ReachVerdict(widen=frozenset((widen | verdict.widen) - set(scope)))
