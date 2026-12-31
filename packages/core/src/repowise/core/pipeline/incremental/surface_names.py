"""What an edit that changes other files' view of the repo changed, by name.

A resolver binds a site in one file to a definition in another by the names
the site spells: an imported name, a called function, a base class, a type.
So when an edit adds, removes or changes what a file declares, the only
unchanged files that can resolve differently are those that spell one of the
identifiers the edit touched, plus the files whose imports now land elsewhere
(found by re-resolving them, see :mod:`.affected`). The calls of a language in
``READS_KEPT`` are the exception: they are reached by what they were read
from; and most of these languages' bases and type references are followed
through their own lookups (:mod:`.moved_types`). This module turns the before/after parses of the edited files into those
identifiers.

It also refuses path-set changes that re-key every file at once (a new
language, a flipped resolver switch, a moved Python package root), which no
scope smaller than the whole repo can absorb.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from repowise.core.analysis.public_api import forwards
from repowise.core.ingestion.call_receiver_typing._shared import _TYPE_KINDS
from repowise.core.ingestion.nested_identity import declaring_types
from repowise.core.ingestion.type_engine.stored_reads import READS_KEPT

from .written_imports import switched_bindings

_WORD = re.compile(r"[\w$]+")

# Members no call site spells: constructors run through the class name. A
# change to one is a change to its class, so the class name stands for it.
_CONSTRUCTOR_NAMES = frozenset({"__init__", "__new__", "__post_init__"})
_JS_CONSTRUCTOR_LANGUAGES = frozenset({"typescript", "javascript"})

_INCLUDE_LANGUAGES = frozenset({"c", "cpp"})
#: The languages whose headers Swift can be handed.
_HEADER_LANGUAGES = _INCLUDE_LANGUAGES | {"objectivec"}
_HEADERS = (".h", ".hh", ".hpp")

_DECLARED_TYPE_KINDS = _TYPE_KINDS | {"type_alias"}

#: What holds functions of its own without being a type: an object, a function.
_VALUE_KINDS = frozenset({"constant", "variable", "function", "method"})

#: How the class-member expansion follows ``extends`` chains, at most.
_MAX_ANCESTOR_DEPTH = 32


@dataclass(frozen=True)
class SurfaceKeys:
    """The identifiers an edit touched, as :class:`~.surface.PatchPlan` carries them."""

    names: frozenset[str]
    stems: frozenset[str]
    importers_of: tuple[str, ...]
    module_imports_changed: tuple[str, ...] = ()
    include_only: frozenset[str] = frozenset()
    site_names: frozenset[str] = frozenset()
    cross_names: frozenset[str] = frozenset()
    import_names: tuple[tuple[str, frozenset[str]], ...] = ()
    switched: tuple[tuple[str, tuple[tuple, tuple]], ...] = ()
    without_engine: frozenset[str] = frozenset()
    retyped: frozenset[str] = frozenset()
    value_members: frozenset[str] = frozenset()
    languages: frozenset[str] = frozenset()
    counted_names: frozenset[str] = frozenset()
    counted_types: frozenset[str] = frozenset()


def _words(*values: Any) -> Iterator[str]:
    for value in values:
        if isinstance(value, str) and value:
            yield from (word for word in _WORD.findall(value) if not word.isdigit())


def _name_facts(parsed: Any) -> set[tuple]:
    """Everything another file can bind to by name in *parsed*, one hashable fact each.
    What :func:`_value_members` gives is not bound to by name."""
    from .surface import _symbol_key

    owners = declaring_types(parsed.symbols)
    held = _value_members(parsed)
    facts: set[tuple] = {
        ("symbol", sym.name, sym.parent_name, sym.language, (_symbol_key(sym), owners.get(sym.id)))
        for sym in parsed.symbols
        if (sym.name, sym.parent_name) not in held
    }
    facts.update(("export", name) for name in parsed.exports)
    facts.update(("alias", key, value) for key, value in parsed.export_aliases.items())
    facts.update(("registrar", name) for name in parsed.registrars)
    facts.update(("celery", *fact) for fact in parsed.celery_names)
    facts.update(("heritage", rel.child_name, rel.parent_name) for rel in parsed.heritage)
    facts.update(("module", parsed.module_name) for _ in (0,) if parsed.module_name)
    for imp in parsed.imports:
        facts.add(
            (
                "import",
                imp.module_path,
                tuple(imp.imported_names),
                tuple((b.local_name, b.exported_name) for b in imp.bindings),
                forwards(imp, parsed),
            )
        )
    return facts


def _unspelled(name: str, language: str | None = None) -> bool:
    """A member no call site names: a constructor or another dunder."""
    if name == "constructor":
        return language in _JS_CONSTRUCTOR_LANGUAGES
    if language == "swift" and name in ("init", "deinit"):
        return True
    return name in _CONSTRUCTOR_NAMES or (name.startswith("__") and name.endswith("__"))


def _value_members(parsed: Any | None) -> set[tuple[str, str]]:
    """``(name, owner)`` of the functions an object or a function of *parsed* holds.

    An owner that is no symbol is a local object. No class passes these on, so a file
    whose typed reads are kept is reached through its reads. The names (``default``,
    ``get``) stand in most files.
    """
    # The class of a C++ function defined outside it is in another file, and no such object.
    if parsed is None or parsed.file_info.language not in READS_KEPT - _INCLUDE_LANGUAGES:
        return set()
    kinds: dict[str, set[str]] = defaultdict(set)
    for sym in parsed.symbols:
        kinds[sym.name].add(str(sym.kind))
    return {
        (sym.name, sym.parent_name)
        for sym in parsed.symbols
        if sym.parent_name and kinds[sym.parent_name.rsplit(".", 1)[-1]] <= _VALUE_KINDS
    }


def _fact_names(fact: tuple) -> tuple[set[str], bool]:
    """``(identifiers, reached_through_importers)`` for one changed fact.

    A constructor change is spelled by its class's name. A default export is
    spelled by no one: it is reached only through an import of its file, so
    the file's importers stand in for it (the name ``default`` itself is then
    left out). A module-level dunder may be reached either way.
    """
    kind = fact[0]
    if kind == "symbol":
        _, name, parent, language, _key = fact
        if parent and _unspelled(name, language):
            return set(_words(parent)), False
        # A shell function may be called ``..``: no word, so the whole name is looked for.
        return set(_words(name, parent)) or {name}, _unspelled(name, language)
    if kind == "import":
        names = set(_words(*fact[2]))
        for local, exported in fact[3]:
            names.update(_words(local, exported))
        return names, False
    names = set(_words(*fact[1:]))
    return names - {"default"}, "default" in names


def _class_index(parses: Iterable[Any]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    """``({class name: member names}, {class name: base-class words})`` over *parses*."""
    members: dict[str, set[str]] = defaultdict(set)
    bases: dict[str, set[str]] = defaultdict(set)
    for parsed in parses:
        held = _value_members(parsed)
        for sym in parsed.symbols:
            if (sym.name, sym.parent_name) in held:
                continue
            if sym.parent_name and not _unspelled(sym.name, sym.language):
                members[sym.parent_name.rsplit(".", 1)[-1]].add(sym.name)
        for rel in parsed.heritage:
            bases[rel.child_name.rsplit(".", 1)[-1]].update(_words(rel.parent_name))
    return members, bases


def _with_inherited_members(names: set[str], parses: Iterable[Any]) -> set[str]:
    """*names* plus the members of every class they name and of its ancestors.

    A call ``obj.m()`` on an instance whose class gained, lost or re-parented
    an ancestor spells ``m``, not the class: so a touched class name brings in
    every member name its old and new hierarchy can supply.
    """
    members, bases = _class_index(parses)
    out = set(names)
    for cls in _hierarchy((name for name in names if name in members or name in bases), bases):
        out.update(members.get(cls, ()))
    return out


def _hierarchy(classes: Iterable[str], bases: Mapping[str, set[str]]) -> set[str]:
    """*classes* and every ancestor *bases* gives them."""
    frontier = list(classes)
    seen: set[str] = set()
    depth = 0
    while frontier and depth < _MAX_ANCESTOR_DEPTH:
        depth += 1
        nxt: list[str] = []
        for cls in frontier:
            if cls in seen:
                continue
            seen.add(cls)
            nxt.extend(base for base in bases.get(cls, ()) if base not in seen)
        frontier = nxt
    return seen


def _stem_words(path: str) -> set[str]:
    """Lowercased words of *path*'s file name, plus the package a dunder-init names."""
    p = PurePosixPath(path)
    words = {part.lower() for part in p.stem.split(".") if part}
    if p.stem in ("__init__", "index"):
        words.add(p.parent.name.lower())
    return {w for w in words if w}


def _is_module_import(fact: tuple) -> bool:
    """An import fact that binds a whole module (``*``, or no names at all)."""
    return fact[0] == "import" and (not fact[2] or "*" in fact[2])


def _go_retyped(before: Any | None, after: Any | None) -> set[str]:
    """The types a Go edit declares, drops or embeds differently.

    A selector chain ``a.mid.item.run()`` passes through each hop's type and
    spells only its fields. A hop holds while its type is declared once in its
    package and one embedding depth has the field.
    """
    def entries(parsed: Any | None) -> set[tuple]:
        if parsed is None:
            return set()
        types = [s for s in parsed.symbols if s.kind in _DECLARED_TYPE_KINDS]
        declared = {(parsed.module_name, s.name, str(s.kind), s.signature) for s in types}
        return declared | {
            (rel.child_name, rel.child_name, rel.parent_name) for rel in parsed.heritage
        }

    return {entry[1] for entry in entries(before) ^ entries(after)}


def _go_clauses_beside(path: str, parses: Collection[Any]) -> set[str | None]:
    """The package names the other Go files of *path*'s directory declare."""
    folder = PurePosixPath(path).parent
    return {
        pf.module_name
        for pf in parses
        if pf.file_info.language == "go"
        and pf.file_info.path != path
        and PurePosixPath(pf.file_info.path).parent == folder
    }


def _go_clause_names(path: str, before: Any | None, after: Any | None, parses: Collection[Any]) -> set[str]:
    """Names another Go file can stop or start seeing because a package clause changed.

    Files of one directory see each other only under one clause, so an edited
    clause touches every name its file declares. An import's name is believed
    only when every file of the directory declares it, so the clauses count when
    the set of them changes. A directory's only file needs none when it is added
    or removed: its importers land elsewhere.
    """
    beside = _go_clauses_beside(path, parses)
    own = {parsed.module_name for parsed in (before, after) if parsed is not None}
    moved = before is None or after is None
    if not moved and len(own) == 1:
        return set()
    names = set() if moved else {sym.name for parsed in (before, after) for sym in parsed.symbols}
    if not own <= beside and (beside or not moved):
        names.update(name for name in own | beside if name)
    return names


def _reordered(before: Any, after: Any) -> set[str]:
    """The keys of :func:`~.surface.lookup_orders` whose entries on both sides changed places.

    An entry that comes or goes is a changed fact of its own.
    """
    from .surface import lookup_orders

    old, new = lookup_orders(before), lookup_orders(after)
    moved: set[str] = set()
    for key in old.keys() & new.keys():
        both = set(old[key]) & set(new[key])
        # The last of an entry's places counts, so an overload more is no new order.
        was, now = ([e for e in dict.fromkeys(reversed(side[key])) if e in both] for side in (old, new))
        if was != now:
            moved.add(key)
    return moved


def _overtaken(before: Any, after: Any) -> set[str]:
    """The module-level names a lookup by file and name now ends at another symbol for.

    A member of the same name can take the place: a constructor that comes is no name an
    edit is followed by, while an exported function called ``constructor`` is.
    """
    last = [{sym.name: sym.id for sym in parsed.symbols} for parsed in (before, after)]
    outside = {sym.name for parsed in (before, after) for sym in parsed.symbols if not sym.parent_name}
    return {name for name in outside if last[0].get(name) != last[1].get(name)}


def _edit_names(before: Any | None, after: Any | None) -> tuple[set[str], bool, bool, set[str]]:
    """``(identifiers, via_importers, module_import_changed, import names)`` for one file's edit.

    *import names* are the identifiers only the file's own imports touched:
    another file sees them only by importing this one (``affected``).

    *via_importers*: the file's importers stand in for some names.
    *module_import_changed*: a whole-module import changed, so what the file
    passes on is the name set of the modules it reaches (``affected``).
    """
    old = _name_facts(before) if before is not None else set()
    new = _name_facts(after) if after is not None else set()
    moved = before is None or after is None
    # An include binds no name: what it passes on is the files it reaches,
    # which the build checks itself (``include_reach``).
    language = (after or before).file_info.language
    includes = language in _INCLUDE_LANGUAGES
    names: set[str] = set()
    import_names: set[str] = set()
    via_importers = False
    module_import_changed = False
    for fact in old ^ new:
        if (moved or includes) and fact[0] == "import":
            # Another file sees an added or removed file's imports only by
            # importing that file, and that import re-routes (``affected``).
            continue
        if fact[0] in ("module", "import") and language == "go":
            # A clause is read off the whole directory (:func:`_go_clause_names`),
            # and an import is seen from outside only in a declaration's type
            # (``switched``).
            continue
        module_import_changed = module_import_changed or _is_module_import(fact)
        fact_names, through_importers = _fact_names(fact)
        (import_names if fact[0] == "import" else names).update(fact_names)
        via_importers = via_importers or through_importers
    if not moved:
        reordered = _reordered(before, after)
        module_import_changed = module_import_changed or "*" in reordered
        names |= (reordered | _overtaken(before, after)) - {"*", "default"}
    return names, via_importers, module_import_changed, import_names - names


def surface_keys(
    surface_edits: dict[str, tuple[Any | None, Any | None]], parsed_files: Collection[Any]
) -> SurfaceKeys:
    """The identifiers, file-name words and importer sets an edit touched.

    *surface_edits* maps each added, removed or surface-changed path to its
    ``(before, after)`` parse, ``None`` where the file did not exist.
    """
    names: set[str] = set()
    include_names: set[str] = set()
    site_names: set[str] = set()
    cross_names: set[str] = set()
    stems: set[str] = set()
    importers_of: set[str] = set()
    module_imports_changed: set[str] = set()
    import_names: dict[str, frozenset[str]] = {}
    switched: dict[str, tuple[tuple, tuple]] = {}
    without_engine: set[str] = set()
    retyped: set[str] = set()
    value_members: set[str] = set()
    counted: set[str] = set()
    counted_types: set[str] = set()
    for path, (before, after) in surface_edits.items():
        edit_names, via_importers, module_import_changed, imported = _edit_names(before, after)
        if (after or before).file_info.language == "go":
            edit_names |= _go_clause_names(path, before, after, parsed_files)
            retyped |= _go_retyped(before, after)
        if (after or before).file_info.language not in READS_KEPT and (edit_names or via_importers):
            without_engine.add(path)
        if imported:
            import_names[path] = frozenset(imported)
        if before is not None and after is not None and any(bindings := switched_bindings(before, after)):
            switched[path] = bindings
        if (after or before).file_info.language in _INCLUDE_LANGUAGES:
            by_site = _site_bound_names(before, after) & edit_names
            site_names |= by_site
            include_names |= edit_names - by_site
            cross_names |= _declared_names(before, after) - by_site
        else:
            names |= edit_names
        value_members |= {name for name, _ in _value_members(before) ^ _value_members(after)}
        declared = _declared_names(before, after)
        counted |= declared
        counted_types |= declared & _type_names(before, after)
        if via_importers:
            importers_of.add(path)
        if module_import_changed:
            module_imports_changed.add(path)
        if before is None or after is None:
            stems.update(_stem_words(path))
    parses = [*parsed_files, *(before for before, _ in surface_edits.values() if before)]
    names = _with_inherited_members(names, parses)
    counted |= _with_inherited_members(counted_types, parses)
    # A member of a touched class is reached through the calls naming it.
    site_names |= _with_inherited_members(include_names, parses) - include_names
    return SurfaceKeys(
        names=frozenset(names | include_names),
        stems=frozenset(stems),
        importers_of=tuple(sorted(importers_of)),
        module_imports_changed=tuple(sorted(module_imports_changed)),
        include_only=frozenset(include_names - names),
        site_names=frozenset(site_names - names - include_names),
        cross_names=frozenset(cross_names - names),
        import_names=tuple(sorted(import_names.items())),
        switched=tuple(switched.items()),
        without_engine=frozenset(without_engine),
        retyped=frozenset(_hierarchy(retyped, _class_index(parses)[1]) if retyped else ()),
        value_members=frozenset(value_members),
        languages=frozenset(
            (after or before).file_info.language for before, after in surface_edits.values()
        ),
        counted_names=frozenset(counted),
        counted_types=frozenset(counted_types),
    )


def _type_names(before: Any | None, after: Any | None) -> set[str]:
    """Names of the types either side of an edit declares."""
    return {
        sym.name
        for parsed in (before, after)
        for sym in (parsed.symbols if parsed is not None else ())
        if str(sym.kind) in _DECLARED_TYPE_KINDS
    }


def _declared_names(before: Any | None, after: Any | None) -> set[str]:
    """Names of the symbols an edit added, removed or re-filed: another kind or owner, or
    whatever else the name tiers leave a symbol out for (a property's setter, an alias,
    a value that holds no function).

    A language that cannot call the edited one meets its declaration only in the
    repo-wide name tiers, which count the symbols of a name before keeping one of
    its own language: an edit reaches it only by changing that count.
    """
    def entries(parsed: Any | None) -> set[tuple]:
        symbols = parsed.symbols if parsed is not None else ()
        return {
            (
                s.name,
                s.id,
                str(s.kind),
                s.parent_name,
                s.is_declaration,
                s.alias_of,
                s.visibility,
                tuple(s.decorators),
                None if str(s.kind) in ("function", "method") else s.signature,
            )
            for s in symbols
        }

    return {entry[0] for entry in entries(before) ^ entries(after)}


# C/C++ symbols another file reaches only through a parsed site that names
# them: a call (its target or qualifier) for functions, methods and
# function-like macros; a namespace is matched as a qualifier or not at all.
# Types, fields, aliases and object-like macros are also read off source
# text (receiver typing), so their names reach every C/C++ file spelling them.
_SITE_BOUND_KINDS = frozenset({"function", "method", "module"})


def _site_bound_names(before: Any | None, after: Any | None) -> set[str]:
    """Names whose every symbol on either side of a C/C++ edit is site-bound."""
    kinds: dict[str, set[str]] = defaultdict(set)
    for parsed in (before, after):
        for sym in parsed.symbols if parsed is not None else ():
            kinds[sym.name].add(str(sym.kind))
    return {name for name, found in kinds.items() if found <= _SITE_BOUND_KINDS}


def path_set_reason(
    previous_paths: Collection[str],
    parsed_files: Collection[Any],
    surface_edits: dict[str, tuple[Any | None, Any | None]],
) -> str | None:
    """Why adding or removing these files re-keys files no name points at, or ``None``.

    The resolver context switches on whole-repo facts (which languages are
    present, whether single-file components or platform-suffixed files
    exist), and Python symbols are qualified by a module path that depends on
    which ``__init__.py`` files exist. Any of those moving changes files the
    edit never names.
    """
    current = frozenset(pf.file_info.path for pf in parsed_files)
    previous = frozenset(previous_paths)
    if current == previous:
        return None
    added = {path for path, (before, _) in surface_edits.items() if before is None}
    return (
        _resolver_switch_reason(current, previous)
        or _language_set_reason(parsed_files, surface_edits, added)
        or _python_module_reason(parsed_files, added, current, previous)
    )


def swift_header_reason(
    surface_edits: Mapping[str, tuple[Any | None, Any | None]], parsed_files: Collection[Any]
) -> str | None:
    """Why an edit may change which headers the repo's Swift files are handed, or ``None``.

    A header shows Swift what it includes, however far, and no name in the edit says that.
    """
    for path, (before, after) in sorted(surface_edits.items()):
        if (after or before).file_info.language not in _HEADER_LANGUAGES or not path.endswith(_HEADERS):
            continue
        old, new = ({i.module_path for i in pf.imports} if pf is not None else None for pf in (before, after))
        if old != new and any(pf.file_info.language == "swift" for pf in parsed_files):
            return f"{path}: which headers Swift files see changed"
    return None


def rust_module_reason(surface_edits: Mapping[str, tuple[Any | None, Any | None]]) -> str | None:
    """Why an edit moves the modules of a Rust crate, or ``None``.

    A name in Rust means what the module around it says, and which file is which
    module is read off all files at once, so nothing says who asked. The modules of
    a file are few and seldom change.
    """
    for path, (before, after) in surface_edits.items():
        if (after or before).file_info.language != "rust":
            continue
        if before is None or after is None:
            return f"{path}: a Rust file was added or removed"
        if _rust_modules(before) != _rust_modules(after):
            return f"{path}: the modules it declares changed"
    return None


def _rust_modules(parsed: Any) -> Counter[tuple]:
    """The modules a Rust file declares, inline or in a file of their own, and in what."""
    from repowise.core.ingestion.call_receiver_typing.rust_scope import declared_module
    from repowise.core.ingestion.type_engine.facts import unpack_header

    held: Counter[tuple] = Counter(
        ("import", name, imp.module_path)
        for imp in parsed.imports
        if (name := declared_module(imp)) is not None
    )
    if parsed.flow is None:
        return held
    header = unpack_header(parsed.flow)

    def around(number: int | None) -> tuple[str, ...]:
        if number is None:
            return ()
        info = header.types[number]
        return (*around(info.outer), info.name)

    scopes = [((), header.members)]
    scopes += [(around(at), t.members) for at, t in enumerate(header.types)]
    held.update(
        (*names, member.name, member.mods)
        for names, members in scopes
        for member in members
        if member.kind in ("mod", "module")
    )
    return held


def _resolver_switch_reason(current: frozenset[str], previous: frozenset[str]) -> str | None:
    from repowise.core.ingestion.framework_facts.nuxt import NUXT_CONFIGS
    from repowise.core.ingestion.resolvers.typescript import detect_platform_files

    def nuxt_folders(paths: frozenset[str]) -> set[str]:
        # The two folders whose presence picks a Nuxt app's source folder.
        apps = [p.rpartition("/")[0] for p in paths if p.rpartition("/")[2] in NUXT_CONFIGS]
        folders = [f"{app}/{name}/".lstrip("/") for app in apps for name in ("app", "pages")]
        return {f for f in folders if any(p.startswith(f) for p in paths)}

    def has_sfc(paths: frozenset[str]) -> bool:
        return any(p.endswith((".vue", ".svelte", ".astro")) for p in paths)

    if has_sfc(current) != has_sfc(previous):
        return "a single-file component appeared or disappeared"
    if detect_platform_files(current) != detect_platform_files(previous):
        return "platform-specific files appeared or disappeared"
    if nuxt_folders(current) != nuxt_folders(previous):
        return "the source folder of a Nuxt app may have moved"
    return None


def _language_set_reason(
    parsed_files: Collection[Any],
    surface_edits: dict[str, tuple[Any | None, Any | None]],
    added: set[str],
) -> str | None:
    now = {pf.file_info.language for pf in parsed_files}
    then = {pf.file_info.language for pf in parsed_files if pf.file_info.path not in added}
    then.update(before.file_info.language for before, after in surface_edits.values() if after is None)
    return None if now == then else "a language appeared in or left the repository"


def _python_module_reason(
    parsed_files: Collection[Any], added: set[str], current: frozenset[str], previous: frozenset[str]
) -> str | None:
    from repowise.core.ingestion.languages.python_modules import dotted_module_for

    for pf in parsed_files:
        path = pf.file_info.path
        if pf.file_info.language != "python" or path in added:
            continue
        if dotted_module_for(path, current) != dotted_module_for(path, previous):
            return f"{path}: its Python module path changed"
    return None
