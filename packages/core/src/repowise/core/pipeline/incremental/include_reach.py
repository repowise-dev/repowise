"""Check a patched C/C++ graph against the include reach the last build saw.

C/C++ resolution reads every file a translation unit reaches through its
includes, transitively: a declaration pairs with the definition whose file
includes its header, a class's base must be reachable from it, a bare call may
land on a free function anywhere in the reach. The file-to-file edges that
carry this reach (includes, and the type uses the resolver counts as imports)
are only known once the patched files are re-resolved, so the patch is checked
after the build.

A file whose includes changed was re-resolved by the patch, so its own sites
are right. Its reach is read for another file's sites in only these places,
and the patch is refused when one of them could move:

- Another file reaches it: that file's reach moves too, and every resolver
  tier reads the reach of the file being resolved.
- Declaration/definition pairing (``CallResolver._link_declarations``) takes
  the definition whose file includes the declaring header, directly
  (``_defining_set``) or not (``_signature_candidates``), and a call anywhere
  to the declaration lands on that definition. So a file entering or leaving
  the reach that declares a ``(parent, name)`` this file defines refuses.
- A C++ class's bases bind through its own file's includes and are filtered
  by that file's reach (``_cpp_followed_parents``); an inherited-member call
  in any file walks them. So a class here whose base is named by a symbol of
  a file entering or leaving the reach, or resolved into such a file, refuses.

Every other reader (receiver typing, alias chains, free-function rivals, the
import-merged name views, heritage binding) is keyed by the file being
resolved or a file it reaches. Ceiling: the narrowing is only as complete as
this list; a resolver step that reads the reach of a file the caller does not
reach must add its test here.

A file the update added has no earlier reach; it is re-resolved in full, and a
file that starts to include it shows up as a changed reach of its own.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from typing import Any

_C_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})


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
) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """``({node: what it reaches in one step}, {file: its classes' resolved bases})``."""
    adjacency: dict[str, set[str]] = {}
    bases: dict[str, set[str]] = {}
    reach_types = _reach_edge_types()
    for source, target, attrs in edges:
        edge_type = attrs.get("edge_type")
        if edge_type in _HERITAGE_EDGE_TYPES:
            bases.setdefault(_file_of(source), set()).add(target)
        elif edge_type in reach_types and source != target and _carries_reach(attrs):
            adjacency.setdefault(source, set()).add(target)
    return adjacency, bases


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


def _bases_move(
    parsed: Any, moved: Collection[str], parsed_files: Mapping[str, Any], resolved: Collection[str]
) -> bool:
    """Can a base of a class in *parsed* bind or be followed differently through *moved*?

    *resolved* are the bases its classes resolved to, before and after.
    """
    if not parsed.heritage:
        return False
    if any(_file_of(base) in moved for base in resolved):
        return True
    from repowise.core.ingestion.type_names import bare_type_name

    named = {bare_type_name(r.parent_name) for r in parsed.heritage}
    return any(s.name in named for path in moved for s in parsed_files[path].symbols)


def _refusal_for(
    path: str,
    parsed_files: Mapping[str, Any],
    scans: tuple[tuple[dict[str, set[str]], dict[str, set[str]]], ...],
) -> str | None:
    """Why *path*'s changed includes may move another file's resolution, or ``None``."""
    (before, bases_before), (after, bases_after) = scans
    direct_before, direct_after = before.get(path, set()), after.get(path, set())
    if direct_before == direct_after:
        return None
    moved = (_reach(path, before) ^ _reach(path, after)) | (direct_before ^ direct_after)
    moved &= parsed_files.keys() - {path}
    if not moved:
        return None
    if _reached_by_another(path, (before, after)):
        return f"{path}: the files its includes reach changed"
    parsed = parsed_files[path]
    if _pairing_moves(parsed, moved, parsed_files):
        return f"{path}: a file its includes reach declares what it defines"
    resolved = bases_before.get(path, set()) | bases_after.get(path, set())
    if _bases_move(parsed, moved, parsed_files, resolved):
        return f"{path}: a file its includes reach can move a base of its classes"
    return None


def include_reach_refusal(
    graph: Any, seed: Mapping[str, Any], parsed_files: Mapping[str, Any]
) -> str | None:
    """Why the patched *graph* may differ from a full build, or ``None``.

    *seed* is the snapshot the patch started from. Only C, C++ and
    Objective-C files are compared: no other resolver follows includes
    transitively (an Objective-C++ definition pairs with a header it reaches). A reach is
    compared over the files that exist now: a deleted file leaves every
    reach, and what it declared is gone by name. A file whose includes moved
    only directly, its reach the same, still counts: pairing and heritage
    binding read the direct includes.
    """
    c_files = {path for path, parsed in parsed_files.items() if parsed.file_info.language in _C_LANGUAGES}
    if not c_files:
        return None
    scans = (_scan(seed.get("edges", ())), _scan(graph.edges(data=True)))
    known = {node for node, _attrs in seed.get("nodes", ())}
    for path in sorted(c_files & known):
        refusal = _refusal_for(path, parsed_files, scans)
        if refusal is not None:
            return refusal
    return None
