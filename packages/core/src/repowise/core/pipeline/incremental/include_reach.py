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
- A C++ class's bases are filtered by its own file's reach
  (``_cpp_followed_parents``); an inherited-member call in any file walks
  them. So a class here whose resolved base lives in such a file refuses.
- A name this file spells for others is resolved in this file's context: the
  return type of a function it defines, read for ``auto x = f()`` and chained
  calls anywhere (``_written_returned_class``), and a field or base type of a
  class it defines, read by chain hops and heritage. That lookup reads the
  file's direct includes (alias sites, chain ends) and its reach. So such a
  name declared by a file entering or leaving the reach, or bound as an alias
  here, in a file it includes directly or in one that moved, refuses.

Every other reader (receiver typing at the caller, alias chains from the
caller, free-function rivals, the import-merged name views) is keyed by the
file being resolved or a file it reaches. Ceiling: the narrowing is only as
complete as this list; a resolver step that reads the context of a file the
caller does not reach must add its test here.

A file the update added has no earlier reach; it is re-resolved in full, and a
file that starts to include it shows up as a changed reach of its own.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any

_C_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})
_FUNCTION_KINDS = frozenset({"function", "method"})
# Type symbols whose body (fields, bases, alias targets) other files' chain
# hops and heritage read in the declaring file's context.
_CONTEXT_TYPE_KINDS = frozenset({"class", "struct", "union", "enum", "interface", "type_alias"})
# Words that never name a repository type, kept out of the name test.
_BUILTIN_WORDS = frozenset(
    [
        "auto",
        "bool",
        "char",
        "char8_t",
        "char16_t",
        "char32_t",
        "const",
        "constexpr",
        "double",
        "enum",
        "explicit",
        "float",
        "inline",
        "int",
        "long",
        "mutable",
        "noexcept",
        "operator",
        "override",
        "private",
        "protected",
        "public",
        "return",
        "short",
        "signed",
        "static",
        "struct",
        "template",
        "typename",
        "union",
        "unsigned",
        "virtual",
        "void",
        "volatile",
        "wchar_t",
        "class",
        "final",
    ]
)
_IDENTIFIER = re.compile(r"[A-Za-z_]\w*")
_USING_ALIAS = re.compile(r"\busing\s+([A-Za-z_]\w*)\s*=")
# A ``typedef`` up to its semicolon, one level of braces deep; every word in it
# counts, since the alias may sit after a struct body or inside ``(*name)``.
_TYPEDEF = re.compile(r"\btypedef\b(?:[^;{}]|\{[^{}]*\})*;")

TextOf = Callable[[str], "str | None"]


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


def _context_names(parsed: Any, text: str | None) -> set[str] | None:
    """The names other files' sites may resolve in *parsed*'s own context.

    ``None`` when they cannot be told: an ``auto`` return reads the trailing
    type off the text, and a class body needs the text at all.
    """
    from repowise.core.ingestion.return_types import declared_return_type
    from repowise.core.ingestion.type_names import bare_type_name

    names = {bare_type_name(r.parent_name) for r in parsed.heritage}
    lines = None if text is None else text.splitlines()
    for symbol in parsed.symbols:
        if symbol.is_declaration:
            continue
        if symbol.kind in _FUNCTION_KINDS:
            written = declared_return_type(symbol.signature or "") or ""
            if written == "auto":
                return None
            names.add(written)
        elif symbol.kind in _CONTEXT_TYPE_KINDS:
            if lines is None:
                return None
            names.update(
                _IDENTIFIER.findall("\n".join(lines[symbol.start_line - 1 : symbol.end_line]))
            )
    return {name for name in names if name.isidentifier() and name not in _BUILTIN_WORDS}


def _aliases_in(text: str) -> set[str]:
    """Every word a ``using X =`` or ``typedef`` in *text* may bind, generously."""
    found = set(_USING_ALIAS.findall(text))
    for statement in _TYPEDEF.findall(text):
        found.update(_IDENTIFIER.findall(statement))
    return found


def _context_moves(
    path: str,
    moved: Collection[str],
    alias_files: Collection[str],
    parsed_files: Mapping[str, Any],
    text_of: TextOf,
) -> bool:
    """Can a name *path* resolves for other files mean something else now?

    *alias_files* are the files an alias chain from *path* starts in: itself,
    its direct includes before and after, and the moved files.
    """
    names = _context_names(parsed_files[path], text_of(path))
    if names is None:
        return True
    if not names:
        return False
    if any(s.name in names for other in moved for s in parsed_files[other].symbols):
        return True
    for other in alias_files:
        text = text_of(other)
        if text is None or not names.isdisjoint(_aliases_in(text)):
            return True
    return False


def _refusal_for(
    path: str,
    parsed_files: Mapping[str, Any],
    scans: tuple[tuple[dict[str, set[str]], dict[str, set[str]]], ...],
    text_of: TextOf,
) -> str | None:
    """Why *path*'s changed includes may move another file's resolution, or ``None``."""
    (before, bases_before), (after, bases_after) = scans
    direct_before, direct_after = before.get(path, set()), after.get(path, set())
    if direct_before == direct_after:
        return None
    files = parsed_files.keys() - {path}
    moved = ((_reach(path, before) ^ _reach(path, after)) | (direct_before ^ direct_after)) & files
    if not moved:
        return None
    if _reached_by_another(path, (before, after)):
        return f"{path}: the files its includes reach changed"
    parsed = parsed_files[path]
    if _pairing_moves(parsed, moved, parsed_files):
        return f"{path}: a file its includes reach declares what it defines"
    resolved = bases_before.get(path, set()) | bases_after.get(path, set())
    if parsed.heritage and any(_file_of(base) in moved for base in resolved):
        return f"{path}: a file its includes reach can move a base of its classes"
    alias_files = {path, *moved, *((direct_before | direct_after) & files)}
    if _context_moves(path, moved, alias_files, parsed_files, text_of):
        return f"{path}: a file its includes reach can change a type it names for other files"
    return None


def include_reach_refusal(
    graph: Any,
    seed: Mapping[str, Any],
    parsed_files: Mapping[str, Any],
    text_of: TextOf,
) -> str | None:
    """Why the patched *graph* may differ from a full build, or ``None``.

    *seed* is the snapshot the patch started from; *text_of* gives a file's
    source, ``None`` when unreadable (which refuses). Only C, C++ and
    Objective-C files are compared: no other resolver follows includes
    transitively (an Objective-C++ definition pairs with a header it reaches). A reach is
    compared over the files that exist now: a deleted file leaves every
    reach, and what it declared is gone by name. A file whose includes moved
    only directly, its reach the same, still counts: pairing and alias chains
    read the direct includes.
    """
    c_files = {
        path for path, parsed in parsed_files.items() if parsed.file_info.language in _C_LANGUAGES
    }
    if not c_files:
        return None
    scans = (_scan(seed.get("edges", ())), _scan(graph.edges(data=True)))
    known = {node for node, _attrs in seed.get("nodes", ())}
    for path in sorted(c_files & known):
        refusal = _refusal_for(path, parsed_files, scans, text_of)
        if refusal is not None:
            return refusal
    return None
