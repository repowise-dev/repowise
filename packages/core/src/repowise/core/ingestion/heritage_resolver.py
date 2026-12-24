"""Heritage (inheritance/implementation) resolution engine.

Resolves HeritageRelation objects (extracted from AST class definitions) to
concrete symbol node IDs in the graph, producing EXTENDS, IMPLEMENTS, and
TRAIT_IMPL edges with confidence scores.

Resolution tiers (checked in order, first match wins):

    A Java parent known by its full name (confidence 0.95 in the child's file, else 0.90)
        Written with its package, or named by a single-type import of a type
        outside the repository that no member type of a class around the child
        hides. The one type of the repository that the JVM index gives for the
        full name, or no edge: the tiers below do not run. Ceilings: a lowercase
        type in scope (``a.B``) reads as a package; a member type nested two
        deep or inherited, a full name two files declare, and a child its file
        declares twice get no edge; a name or an import with an annotation or a
        comment inside reads by its simple name, and so does a parent that a
        static import, a lowercase import or such a member type names. The
        classes around the child are read by line, and an anonymous class by the
        simple name of its type, so a member type of another type of that name, a
        private one, or one of a type on the heading's line counts too, as does
        one of any type of a parent's name that nothing in scope declares; one
        that a class outside the repository hands down, or a parent with an
        annotation or a comment inside its qualified name, does not. A graph built
        with no repository path has an empty JVM index, so no such parent gets an
        edge.

    Tier 1 — Same-file exact match (confidence 0.95)
        The parent name matches a class/interface/trait in the same file.

    Tier 2a — Named import (confidence 0.90)
        The file imports the parent name, and that file declares it.

    Tier 2b — Any imported file (confidence 0.85)
        Some imported file declares the name; sorted-path order, first wins.

    Tier 3 — Global unique match (confidence 0.50)
        The parent name matches exactly one class/interface/trait globally.

Each resolved relation produces a (child_id, parent_id, edge_type, confidence)
tuple that the GraphBuilder converts into graph edges.

Chain-walking a resolved relation is :func:`heritage_ancestors`.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

import structlog

from ..symbol_spans import symbols_overlapping
from .external_calls import BoundType
from .lang_helpers.anonymous_classes import is_anonymous_member
from .lang_helpers.python import is_local_definition, parameter_names
from .languages.godot_project import CLASS_NAME, GodotProjects
from .models import HeritageRelation, ParsedFile, Symbol, symbol_id_language
from .nested_identity import declaring_type
from .resolvers.java import (
    JavaImports,
    _is_static,
    bind_java_type_name,
    java_imports,
    java_package_of,
)
from .resolvers.jvm_workspace import JAVA_LANG_IMPLICIT_TYPES
from .symbol_identity import file_of_symbol, make_symbol_id, outer_scope
from .type_names import bare_type_name, dotted_type_segments

log = structlog.get_logger(__name__)

_Anchor = TypeVar("_Anchor")


def heritage_ancestors(
    root: _Anchor,
    parents_of: Callable[[_Anchor], Iterable[_Anchor]],
    *,
    max_expand_depth: int,
) -> set[_Anchor]:
    """Every anchor reachable from *root* by following *parents_of*, plus *root*.

    **The anchor must identify a declaration, never a bare type name.** A
    name-keyed walk unions the parents of every same-named type in the repo and
    mints edges between unrelated classes, which is precisely the error this
    exists to make unavailable: pass a symbol id, or a key that is already
    scoped to one declaration.

    *max_expand_depth* bounds expansion, not reach: an anchor found deeper is
    returned but not followed. So reach is ``max_expand_depth + 1`` — for
    ancestors within distance N, pass ``N - 1``.

    An anchor is expanded at most once, which ends cycles but also means a long
    path reaching it first can truncate what a later short path would have
    expanded.
    """
    reached: set[_Anchor] = set()
    expanded: set[_Anchor] = set()

    def visit(anchor: _Anchor, depth: int) -> None:
        reached.add(anchor)
        if anchor in expanded or depth > max_expand_depth:
            return
        expanded.add(anchor)
        for parent in parents_of(anchor):
            visit(parent, depth + 1)

    visit(root, 0)
    return reached


# Symbol kinds that can be parents in heritage relationships
_PARENT_KINDS = frozenset(
    {
        "class",
        "interface",
        "trait",
        "struct",
        "enum",
        "type_alias",
        "impl",
    }
)


@dataclass(frozen=True, slots=True)
class ResolvedHeritage:
    """A heritage relation resolved to concrete symbol IDs."""

    child_id: str  # symbol node ID of the child class/struct
    parent_id: str  # symbol node ID of the parent class/interface/trait
    edge_type: str  # "extends", "implements", or "trait_impl"
    confidence: float  # 0.0–1.0
    line: int  # line of the class definition (for diagnostics)


class _LocalTypes(NamedTuple):
    """The classes that the functions of one Python file define."""

    #: By name, in source order.
    named: dict[str, list[Symbol]]
    #: The id of each by the scope around it and its name.
    scoped: dict[tuple[str, str], str]
    #: Each as the scope of what it holds.
    owners: frozenset[str]
    #: What each function's parameters bind, by the function's scope.
    parameters: dict[str, frozenset[str]]

    @classmethod
    def of(cls, symbols: list[Symbol], functions: list[Symbol]) -> _LocalTypes:
        named: dict[str, list[Symbol]] = {}
        for sym in sorted(symbols, key=lambda s: s.start_line):
            named.setdefault(sym.name, []).append(sym)
        return cls(
            named,
            {(sym.parent_name or "", sym.name): sym.id for sym in symbols},
            frozenset(f"{sym.parent_name}::{sym.name}" for sym in symbols),
            {
                f"{sym.parent_name}::{sym.name}" if sym.parent_name else sym.name: names
                for sym in functions
                if (names := parameter_names(sym))
            },
        )


class HeritageResolver:
    """Resolve raw HeritageRelations to symbol-level edges.

    Constructed once per ``GraphBuilder.build()`` call with the full set
    of parsed files and import edges. Follows the same architecture as
    CallResolver for consistency.
    """

    def __init__(
        self,
        parsed_files: dict[str, ParsedFile],
        import_targets: dict[str, set[str]],
        *,
        import_maps: Any | None = None,
        jvm_index: Any | None = None,
    ) -> None:
        # Per-file class/interface/trait index: {file: {name: symbol_id}}
        self._file_types: dict[str, dict[str, str]] = {}

        # Type ids each file declares, for files carrying heritage relations.
        # Used only to tell whether a composed child id already names a type.
        self._file_type_ids: dict[str, set[str]] = {}

        # Type names a file declares more than once, in whatever scopes.
        self._file_ambiguous_types: dict[str, set[str]] = {}

        # Classes a Python function defines, which only that function can name.
        self._local_types: dict[str, _LocalTypes] = {}

        # Global class/interface/trait index: {name: [symbol_ids]}
        self._global_types: dict[str, list[str]] = defaultdict(list)

        # Import graph
        self._import_targets = import_targets

        # Import name mapping — shared with CallResolver (built once per
        # GraphBuilder.build() and injected; standalone construction builds
        # it locally).
        if import_maps is None:
            from .import_index import build_import_name_maps

            import_maps = build_import_name_maps(parsed_files)
        self._import_names: dict[str, dict[str, str]] = import_maps.import_names
        self._import_maps = import_maps

        # Lazy per-file merged view of imported files' type tables —
        # Tier-2b lookup; sorted-path merge order, first-wins (see
        # CallResolver for rationale).
        self._merged_import_types: dict[str, dict[str, str]] = {}

        self._jvm_index = jvm_index
        # Built on the first GDScript relation.
        self._godot_projects: GodotProjects | None = None

        # Keep reference for cross-language checks in Tier 3
        self._parsed_files = parsed_files
        # Built on the first Apex relation (see ``_apex_namespaces_index``).
        self._apex_namespaces: Any = None
        # The one Apex file whose heritage clauses are being read.
        self._apex_texts: dict[str, str] = {}
        # The one Java file whose heritage clauses are being read.
        self._java_imports: dict[str, JavaImports] = {}
        # Member types by name and owner, and what each type's heading names.
        self._java_members: dict[str, dict[str, str]] = {}
        self._java_supertype_ids: dict[str, set[str]] = {}

        self._build_indices(parsed_files)

    def _build_indices(self, parsed_files: dict[str, ParsedFile]) -> None:
        """Build type-level lookup indices from parsed file data."""
        for path, parsed in parsed_files.items():
            file_types: dict[str, str] = {}
            ambiguous: set[str] = set()
            local: list[Symbol] = []

            for sym in parsed.symbols:
                if sym.kind in _PARENT_KINDS and is_local_definition(sym):
                    local.append(sym)
                elif sym.kind in _PARENT_KINDS:
                    # Distinct ids, not repeat sightings: a type and the `impl`
                    # block on it are two symbols under one name and one id.
                    prior = file_types.get(sym.name)
                    if prior is not None and prior != sym.id:
                        ambiguous.add(sym.name)
                    file_types[sym.name] = sym.id
                    self._global_types[sym.name].append(sym.id)

            self._file_types[path] = file_types
            if local:
                self._local_types[path] = _LocalTypes.of(
                    local, [sym for sym in parsed.symbols if sym.kind in ("function", "method")]
                )
            # Only the file that owns a relation asks these two, so a file
            # declaring no heritage never needs them. _file_types stays global:
            # tiers 2a, 2b and 3 read it for OTHER files.
            if parsed.heritage:
                self._file_type_ids[path] = set(file_types.values())
                self._file_ambiguous_types[path] = ambiguous

    def _merged_types_for(self, file_path: str) -> dict[str, str]:
        """Merged ``{type_name → symbol_id}`` across every imported file."""
        merged = self._merged_import_types.get(file_path)
        if merged is None:
            merged = {}
            for imported_file in sorted(self._import_targets.get(file_path, ())):
                if imported_file.startswith("external:"):
                    continue
                for name, sym_id in self._file_types.get(imported_file, {}).items():
                    merged.setdefault(name, sym_id)
            self._merged_import_types[file_path] = merged
        return merged

    def resolve_file(
        self, file_path: str, relations: list[HeritageRelation]
    ) -> list[ResolvedHeritage]:
        """Resolve all heritage relations in a single file."""
        results: list[ResolvedHeritage] = []

        for rel in relations:
            resolved = self._resolve_one(file_path, rel)
            if resolved:
                results.append(resolved)

        return results

    def _resolve_one(self, file_path: str, rel: HeritageRelation) -> ResolvedHeritage | None:
        """Resolve a single HeritageRelation through three-tier fallback."""
        child = self._local_type_at(file_path, rel)
        if child is not None:
            child_id = child.id
            settled, parent_id = self._local_parent(file_path, rel, child)
        else:
            child_id = self._child_id(file_path, rel)
            settled, parent_id = self._language_parent(file_path, rel)
        if settled:
            confidence = 0.95 if (parent_id or "").startswith(f"{file_path}::") else 0.90
            found = (parent_id, confidence)
        else:
            found = self._parent_by_name(file_path, rel, child_id)
        if not found[0]:
            return None
        return ResolvedHeritage(
            child_id=child_id,
            parent_id=found[0],
            edge_type=_heritage_kind_to_edge_type(rel.kind),
            confidence=found[1],
            line=rel.line,
        )

    def _child_id(self, file_path: str, rel: HeritageRelation) -> str:
        """The symbol id of the type *rel* is written on."""
        # The declaring file already knows what the child's symbol id is, and
        # it is not always two segments: a type declared inside a `mod` carries
        # the module in its id, so composing one from the file and the bare
        # name anchors the edge to a node that was never emitted.
        #
        # A composed id that already names a real symbol is kept, and so is a
        # name the file declares more than once. The type table is keyed by
        # bare name and is last-wins, so for an ambiguous name it answers with
        # whichever declaration came last: an associated `type X = ...` in an
        # unrelated impl, or a same-named type from a different `mod`. That
        # would swap an anchor that dangles for one that points confidently at
        # the wrong node, which is the worse of the two. A child the table
        # does not carry at all, such as a `where` bound whose child is a
        # function, also keeps the composed form.
        #
        # The first test asks for a TYPE of that id, not any symbol: a file
        # whose top-level function shares a nested type's bare name would
        # otherwise capture the anchor and wire the edge to the function.
        #
        # Ceiling: it proves the composed id is not dangling, not that it is
        # the right symbol. A file declaring `Speaker` at top level and another
        # inside a `mod` anchors the mod's impl to the top-level one, as it did
        # before this change. Telling those apart needs the relation to carry
        # the scope it was declared in, which it does not.
        composed = make_symbol_id(file_path, rel.child_name)
        if (
            composed in self._file_type_ids.get(file_path, ())
            or rel.child_name in self._file_ambiguous_types.get(file_path, ())
        ):
            return composed
        return self._file_types.get(file_path, {}).get(rel.child_name) or composed

    def _language_parent(self, file_path: str, rel: HeritageRelation) -> tuple[bool, str | None]:
        """The parent a language's own rules name, as ``(settled, id)``: a settled None is none."""
        if self._is_apex(file_path):
            return True, self._apex_parent(file_path, rel)
        if self._is_java(file_path):
            named = self._java_full_name(file_path, rel)
            if named is not None:
                return True, self._java_parent(file_path, rel, named)
        if self._parsed_files[file_path].file_info.language == "gdscript":
            return True, self._gdscript_parent(file_path, rel)
        return False, None

    def _gdscript_parent(self, file_path: str, rel: HeritageRelation) -> str | None:
        """The class the script's Godot project knows by the name or path it extends."""
        if self._godot_projects is None:
            self._godot_projects = GodotProjects(self._parsed_files)
        child = next(
            (
                symbol
                for symbol in self._parsed_files[file_path].symbols
                if symbol.name == rel.child_name
                and symbol.start_line == rel.line
                and CLASS_NAME not in symbol.modifiers
            ),
            None,
        )
        return self._godot_projects.parent_symbol(file_path, rel.written, child)

    def _apex_parent(self, file_path: str, rel: HeritageRelation) -> str | None:
        """Apex has no imports: the parent is a type its project reaches, or none."""
        file_types = self._file_types.get(file_path, {})
        parent_name = rel.parent_name
        index = self._apex_namespaces_index()
        # Two parents may share a last segment (``Database.Batchable`` and
        # ``Plugin.Batchable``); the one the repository declares is the edge.
        found = {
            file_types[parent_name]
            if "." not in written and parent_name in file_types
            else index.type_path(file_path, written)
            for written in self._apex_written_parents(file_path, rel)
        } - {None}
        return found.pop() if len(found) == 1 else None

    def _java_full_name(self, file_path: str, rel: HeritageRelation) -> BoundType | None:
        if file_path not in self._java_imports:
            self._java_imports = {file_path: java_imports(self._parsed_files[file_path].imports)}
        imports = self._java_imports[file_path]
        named = bind_java_type_name(rel.written, imports)
        if named is None or named.binding == "qualified":
            return named
        head = dotted_type_segments(rel.written)[0]
        # A member type of a class around the child hides an import (JLS 6.4.1).
        if head not in imports.types or self._java_member_type_around(file_path, rel, head):
            return None
        return named

    def _java_member_type_around(
        self, file_path: str, rel: HeritageRelation, name: str
    ) -> set[str]:
        # The child's own members are out of scope in its heading (JLS 6.3). An anonymous
        # class has no symbol: the scope of its members stands for it.
        if not self._java_members_named(name):
            return set()
        symbols = self._parsed_files[file_path].symbols
        around = symbols_overlapping(reversed(symbols), [(rel.line, rel.line)])
        for symbol in sorted(around, key=lambda s: (-s.start_line, s.end_line)):
            found: set[str] = set()
            if symbol.kind in _PARENT_KINDS and symbol.name != rel.child_name:
                found = self._java_member_type({symbol.id}, name)
            if not found and is_anonymous_member(symbol):
                found = self._java_member_type({outer_scope(symbol.id)}, name)
            if found:
                return found
        return set()

    def _java_member_type(self, owners: set[str], name: str) -> set[str]:
        """The member type *name* that *owners* declare, else the nearest they inherit."""
        members = self._java_members_named(name)
        seen: set[str] = set()
        while owners and members:
            found = {members[owner] for owner in owners if owner in members}
            if found:
                return found
            seen |= owners
            owners = {up for owner in owners for up in self._java_supertypes(owner)} - seen
        return set()

    def _java_members_named(self, name: str) -> dict[str, str]:
        if name not in self._java_members:
            self._java_members[name] = {
                owner: member.id
                for path in {file_of_symbol(t) for t in self._global_types.get(name, ())}
                for member in self._parsed_files[path].symbols
                if member.name == name and member.kind in _PARENT_KINDS
                if (owner := self._java_holder(path, member))
            }
        return self._java_members[name]

    def _java_holder(self, file_path: str, member: Symbol) -> str | None:
        if is_anonymous_member(member):
            return outer_scope(member.id)
        symbols = self._parsed_files[file_path].symbols
        named = [s for s in symbols if s.kind in _PARENT_KINDS and s.name == member.parent_name]
        owner = declaring_type(member, named)
        return owner.id if owner is not None else None

    def _java_supertypes(self, type_id: str) -> set[str]:
        """The repository types that the heading of *type_id* names, before their edges exist."""
        if type_id not in self._java_supertype_ids:
            from .call_java_scope import _ANONYMOUS_ORDINAL

            self._java_supertype_ids[type_id] = set()  # ends a cycle of headings
            file_path = file_of_symbol(type_id)
            parsed = self._parsed_files[file_path]
            own = next((s for s in parsed.symbols if s.id == type_id), None)
            if own is None:
                # The scope of an anonymous class does not say which type of the name it is.
                name = _ANONYMOUS_ORDINAL.sub("", bare_type_name(type_id))
                found = set(self._global_types.get(name, ()))
            else:
                found = {
                    parent
                    for rel in parsed.heritage
                    if rel.child_name == own.name and own.start_line <= rel.line <= own.end_line
                    for parent in self._java_types_meant(file_path, rel)
                }
            self._java_supertype_ids[type_id] = found
        return self._java_supertype_ids[type_id]

    def _java_types_meant(self, file_path: str, rel: HeritageRelation) -> set[str]:
        """The type *rel* names as its parent; every type of the name where nothing in scope is."""
        written = rel.written or rel.parent_name
        if java_package_of(written) in ("", written):
            first, *rest = dotted_type_segments(written)
            found = self._java_member_type_around(file_path, rel, first)
            imported = [
                imp.module_path
                for imp in self._parsed_files[file_path].imports
                if imp.module_path.endswith(f".{first}") and not _is_static(imp)
            ]
            if found or not imported:
                return self._java_member_path(found or self._java_in_scope(file_path, first), rest)
            written = ".".join((imported[0], *rest))
        package = java_package_of(written)
        first, *rest = dotted_type_segments(written.removeprefix(f"{package}."))
        return self._java_member_path(self._java_top_level(first, self._java_files(package)), rest)

    def _java_member_path(self, found: set[str], names: list[str]) -> set[str]:
        for name in names:
            found = self._java_member_type(found, name)
        return found

    def _java_in_scope(self, file_path: str, name: str) -> set[str]:
        own = self._jvm_index.package_for_file(file_path) if self._jvm_index is not None else None
        for files in ((file_path,), self._java_files(own), self._import_targets.get(file_path, ())):
            found = self._java_top_level(name, files)
            if found:
                return found
        return set() if name in JAVA_LANG_IMPLICIT_TYPES else set(self._global_types.get(name, ()))

    def _java_files(self, package: str | None) -> Iterable[str]:
        index = self._jvm_index
        return index.files_for_package(package) if index is not None and package else ()

    def _java_top_level(self, name: str, files: Iterable[str]) -> set[str]:
        return {t for t in self._global_types.get(name, ()) if outer_scope(t) in files}

    def _java_parent(self, file_path: str, rel: HeritageRelation, named: BoundType) -> str | None:
        """A Java parent known by its full name is that type of the repository, or none:
        never a type of its simple name, which may be the child."""
        index = self._jvm_index
        # A file that declares the child's name twice cannot tell which one the
        # relation belongs to, and a member type's parent would go to the other.
        if index is None or rel.child_name in self._file_ambiguous_types.get(file_path, ()):
            return None
        path = dotted_type_segments(named.fqn.removeprefix(f"{named.package}."))
        return index.type_id_in_package(named.package, *path)

    def _parent_by_name(
        self, file_path: str, rel: HeritageRelation, child_id: str
    ) -> tuple[str | None, float]:
        """The type *rel*'s parent name reaches, and the confidence of the tier that found it."""
        parent_name = rel.parent_name
        # Imported inside functions only: a guess where no such function is around.
        local = self._import_maps.local_binding(file_path, parent_name, rel.line)

        # Tier 1: same-file, unless the function around the child imports the name.
        own = self._same_file_parent(file_path, rel)
        if own is not None and (local is None or local[1]):
            return own, 0.95

        # Tier 2a: specific imported name. One only another function imports
        # binds nothing here, so that import is read as a guess.
        source_file = self._import_maps.source_at(file_path, parent_name, rel.line)
        imported = self._file_types.get(source_file or "", {}).get(parent_name)
        if imported is not None:
            return imported, 0.50 if local is not None and local[1] else 0.90

        # Tier 2b: all imported files (pre-merged lookup)
        merged = self._merged_types_for(file_path).get(parent_name)
        if merged is not None:
            return merged, 0.85

        # Tier 3: global unique match — only within the same language
        candidates = self._global_types.get(parent_name, [])
        if len(candidates) != 1:
            return None, 0.0
        caller_lang = symbol_id_language(self._parsed_files, child_id)
        callee_lang = symbol_id_language(self._parsed_files, candidates[0])
        if caller_lang and callee_lang and caller_lang != callee_lang:
            return None, 0.0  # reject cross-language Tier 3 match
        return candidates[0], 0.50

    def _same_file_parent(self, file_path: str, rel: HeritageRelation) -> str | None:
        """The type *file_path* declares as *rel*'s parent; in Java not one in the child's body.

        A class's members are not in scope in its own heading (JLS 6.3). Read off the
        lines: a nested type's id holds only the type right around it.
        """
        own_id = self._file_types.get(file_path, {}).get(rel.parent_name)
        if own_id is None or not self._is_java(file_path):
            return own_id
        symbols = self._parsed_files[file_path].symbols
        own = next(s for s in symbols if s.id == own_id)
        inside = any(
            s.name == rel.child_name
            and s.start_line <= rel.line <= own.start_line
            and own.end_line <= s.end_line
            for s in symbols
            if s.kind in _PARENT_KINDS and s.id != own_id
        )
        return None if inside else own_id

    def _is_java(self, file_path: str) -> bool:
        parsed = self._parsed_files.get(file_path)
        return parsed is not None and parsed.file_info.language == "java"

    def _local_type_at(self, file_path: str, rel: HeritageRelation) -> Symbol | None:
        """The local class *rel* is written on: the innermost of its name at that line."""
        local = self._local_types.get(file_path)
        held = local.named.get(rel.child_name, ()) if local is not None else ()
        first = bisect_right(held, rel.line, key=lambda sym: sym.start_line)
        return next((s for s in reversed(held[:first]) if rel.line <= s.end_line), None)

    def _local_parent(
        self, file_path: str, rel: HeritageRelation, child: Symbol
    ) -> tuple[bool, str | None]:
        """What the functions around *child* bind *rel*'s parent name to, as ``(settled, id)``.

        A local class, innermost first. A parameter settles it too, as a class nobody read.
        """
        if "." in rel.written:
            return False, None  # a member of something else
        local = self._local_types[file_path]
        owner = around = child.parent_name or ""
        while owner:
            # Only the scope the class stands in may be a class: the names of one
            # further out are not seen from inside its methods.
            if owner == around or owner not in local.owners:
                found = local.scoped.get((owner, rel.parent_name))
                if found is not None and found != child.id:
                    return True, found
            if rel.parent_name in local.parameters.get(owner, ()):
                return True, None
            owner = outer_scope(owner)
        return False, None

    def _is_apex(self, file_path: str) -> bool:
        parsed = self._parsed_files.get(file_path)
        return parsed is not None and parsed.file_info.language == "apex"

    def _apex_written_parents(self, file_path: str, rel: HeritageRelation) -> list[str]:
        """The parent's paths as the Apex clause writes them (``Outer.Inner``)."""
        from .languages.apex_namespace import written_parents

        text = self._apex_texts.get(file_path)
        if text is None:
            abs_path = self._parsed_files[file_path].file_info.abs_path
            try:
                text = Path(abs_path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""
            self._apex_texts = {file_path: text}
        return written_parents(text, rel.line, rel.parent_name)

    def _apex_namespaces_index(self) -> Any:
        if self._apex_namespaces is None:
            from .languages.apex_namespace import build_apex_namespaces

            self._apex_namespaces = build_apex_namespaces(self._parsed_files)
        return self._apex_namespaces


def _heritage_kind_to_edge_type(kind: str) -> str:
    """Map HeritageKind to graph edge_type string.

    ``derive`` is named rather than left to the default: ``#[derive(Clone)]``
    really does implement the trait, and falling through would call it
    inheritance.
    """
    if kind == "implements":
        return "implements"
    if kind == "trait_impl":
        return "implements"
    if kind == "derive":
        return "implements"
    # extends, mixin → extends
    return "extends"
