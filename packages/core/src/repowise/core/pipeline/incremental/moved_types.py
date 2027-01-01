"""Which unedited files' bases and type references an edit leads elsewhere.

Read off the lookups themselves, not off who spells a changed name:

* a base (``HeritageResolver._parent_by_name``) is a type its own file declares, one
  that a file it imports declares (tiers 2a and 2b read that file's own types and follow
  no re-export), or the only type of its name in the repository (tier 3). Where an import
  renames it, it is the one type of its real name there, if its kind fits and that file
  does not import the name too (:mod:`repowise.core.ingestion.heritage_imports`);
* a type reference of TypeScript or JavaScript (``_resolve_ts_type_refs``) goes to the
  file its import resolves to, whatever that file declares, else to the only ambient
  declaration of the name, else to the only file named after it. Python has none.

Another language looks types up in more ways and keeps the wider rule by name
(``affected._files_typed_by_name``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from repowise.core.ingestion.graph._stem import stem_key
from repowise.core.ingestion.heritage_resolver import is_shared_type
from repowise.core.ingestion.models import TS_JS_LANGUAGES
from repowise.core.ingestion.ts_declarations import is_declaration_file

#: The languages whose every lookup of a base or a type reference is named above.
EXACT_TYPE_LANGUAGES = frozenset({"python"}) | TS_JS_LANGUAGES


@dataclass(frozen=True)
class MovedTypes:
    """What an edit changed for the lookups of bases and type references."""

    #: Per edited file, the names it declares another type under now.
    by_file: Mapping[str, frozenset[str]] = field(default_factory=dict)
    #: Names whose only type in the repository is another one now, or was the only one.
    lone: frozenset[str] = frozenset()
    #: Names a type reference finds by file name or among the ambient declarations.
    by_file_name: frozenset[str] = frozenset()
    #: Per edited file, the names a base imported from it under another name finds differently.
    renamed: Mapping[str, frozenset[str]] = field(default_factory=dict)


def _types(parsed: Any | None) -> dict[str, list[str]]:
    """The ids of the types *parsed* declares, by name; a repeated id counts twice."""
    found: dict[str, list[str]] = defaultdict(list)
    for sym in parsed.symbols if parsed is not None else ():
        if is_shared_type(sym):
            found[sym.name].append(sym.id)
    return found


def _for_renames(parsed: Any | None) -> dict[str, tuple[Any, ...]]:
    """What a base imported from *parsed* under another name depends on, per type it declares."""
    if parsed is None:
        return {}
    imported = {b.local_name for imp in parsed.imports for b in imp.bindings}
    kinds: dict[str, list[str]] = defaultdict(list)
    for sym in parsed.symbols:
        if is_shared_type(sym):
            kinds[sym.name] += (sym.id, sym.kind)
    return {
        name: (*held, name in imported, parsed.export_aliases.get(name, name))
        for name, held in kinds.items()
    }


def _found_by_renames(before: Any | None, after: Any | None) -> frozenset[str]:
    old, new = _for_renames(before), _for_renames(after)
    return frozenset(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))


def _named_by_file(path: str, before: Any | None, after: Any | None) -> set[str]:
    """Names whose lookup by file name, or among ambient declarations, this edit changes."""
    old, new = ({(s.name, s.id) for s in p.symbols} if p is not None else set() for p in (before, after))
    if is_declaration_file(path):
        # One import or export more makes a module of it, and none of its names ambient.
        return {name for name, _ in old | new}
    stem = stem_key(path)
    return {name for name, _ in old ^ new if name.lower() == stem}


def moved_types(
    surface_edits: Mapping[str, tuple[Any | None, Any | None]], parsed_files: Iterable[Any]
) -> MovedTypes:
    """Compare the types of *surface_edits*, ``{path: (before, after)}``, in the repository
    of *parsed_files*, which holds the files as they are now."""
    types = {path: (_types(before), _types(after)) for path, (before, after) in surface_edits.items()}
    by_file = {
        path: frozenset(name for name in was.keys() | now.keys() if was.get(name) != now.get(name))
        for path, (was, now) in types.items()
    }
    touched = frozenset().union(*by_file.values())
    elsewhere: dict[str, list[str]] = defaultdict(list)
    for parsed in parsed_files if touched else ():
        if parsed.file_info.path in surface_edits:
            continue
        for sym in parsed.symbols:
            if sym.name in touched and is_shared_type(sym):
                elsewhere[sym.name].append(sym.id)

    def only(name: str, side: int) -> str | None:
        ids = elsewhere.get(name, []) + [i for pair in types.values() for i in pair[side].get(name, ())]
        return ids[0] if len(ids) == 1 else None

    return MovedTypes(
        {path: names for path, names in by_file.items() if names},
        frozenset(name for name in touched if only(name, 0) != only(name, 1)),
        frozenset().union(*(_named_by_file(path, *pair) for path, pair in surface_edits.items())),
        {path: names for path, pair in surface_edits.items() if (names := _found_by_renames(*pair))},
    )


def files_led_elsewhere(
    parsed_files: Mapping[str, Any],
    moved: MovedTypes,
    stems: Collection[str],
    targets_of: Mapping[str, Collection[str]],
) -> set[str]:
    """The files of *parsed_files*, all in :data:`EXACT_TYPE_LANGUAGES`, with a base or a
    type reference that *moved* can lead elsewhere. *stems* are the file-name words of added
    and removed files; *targets_of* holds, per file, the edited files it imports."""
    found: set[str] = set()
    for path, parsed in parsed_files.items():
        bases = {rel.parent_name for rel in parsed.heritage}
        targets = targets_of.get(path, ())
        in_reach = moved.lone.union(*(moved.by_file.get(t, ()) for t in targets))
        renamed = frozenset().union(*(moved.renamed.get(t, ()) for t in targets))
        refs = parsed.type_refs if parsed.file_info.language in TS_JS_LANGUAGES else ()
        if not bases.isdisjoint(in_reach) or any(
            b.exported_name in renamed and b.local_name in bases
            for imp in (parsed.imports if renamed else ())
            for b in imp.bindings
        ) or any(
            ref.type_name in moved.by_file_name or ref.type_name.lower() in stems
            for ref in refs
            if ref.type_name
        ):
            found.add(path)
    return found
