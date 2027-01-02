"""Widen a refreshing patch to every file its edit can make resolve differently.

:func:`~.surface.plan_patch` hands over the edited files plus what they
changed by name. An unchanged file can only resolve differently when

* one of its edges lands on a node the edit removes (a deleted file, or a
  symbol an edited file no longer declares);
* one of its imports now resolves to different files: found exactly, by
  re-resolving every unchanged file's imports against the new file set and
  comparing with what the last build recorded;
* it spells an identifier the edit touched, or one a re-export renames it to,
  or a file-name word of an added or removed file (type references look
  files up by stem). In a language whose typed reads are kept, its bases and
  type references are compared with those names, not its text; in Python,
  TypeScript and JavaScript they are followed (:mod:`.moved_types`);
* it imports a file whose default export changed;
* its typed calls follow an import into a file no type engine reads (a component) whose
  names changed;
* its typed calls rest on a declaration the edit changed, or on one it now adds
  where a name was looked for in vain: the last build saved what each file read
  (:mod:`repowise.core.ingestion.type_engine.stored_reads`).

Every such file is re-resolved. A file outside the patchable languages that
would need re-resolving, or a scope too large to save time, sends the update
to the full rebuild with the reason recorded.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any

from repowise.core.ingestion.models import (
    CONTAINMENT_EDGE_TYPES,
    TEMPORAL_EDGE_TYPES,
    TS_JS_LANGUAGES,
)

from ._common import logger

# Above this share of the repository's resolvable files the update rebuilds the graph.
# Not measured for every language, and a C or C++ patch can run twice, so it is low.
MAX_SCOPE_SHARE = 0.2
# The share where every file to redo is in one of these languages, measured on repositories
# of each: a patch of half the files takes 60 to 75% of the time of a full build.
_MAX_MEASURED_SCOPE_SHARE = 0.5
_MEASURED_LANGUAGES = frozenset({"python", "typescript", "javascript", "go"})
# A scope of a few files is always cheap, whatever the repository's size.
SCOPE_FLOOR = 8

# Edges that are not one file resolving another: containment, and git history.
_NON_RESOLUTION_EDGES = CONTAINMENT_EDGE_TYPES | TEMPORAL_EDGE_TYPES

# Files that read a C/C++ declaration through includes and source text, not
# only by a site's name.
_C_LANGUAGES = frozenset({"c", "cpp", "objectivec"})
_C_EXTENSIONS = frozenset(
    {".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp", ".tcc"}
)

#: How many ``*`` re-export hops a re-routed import's names are followed through.
_MAX_STAR_DEPTH = 16


def changed_field_names(
    parsed_files: dict[str, Any],
    source_map: dict[str, bytes],
    paths: Iterable[str],
    resolutions: dict[str, tuple],
) -> set[str] | None:
    """Names of the class fields whose declared type the edit to *paths* changed.

    Compares each file's fields now with the record the last build saved. A
    file with no record to compare, or no source, makes the answer unknown
    (``None``), and so does a Go named container type whose container changed
    (``type methodTrees []methodTree``): a range over it reads the declaration
    through fields, parameters and return types no name of the edit spells.
    Added and removed files count every field they declare. A Go file whose build
    constraint changed counts every name it declares. A
    C/C++ file's other source-read facts are compared the same way
    (:mod:`repowise.core.ingestion.cpp_cross_file_facts`), adding the names
    that reach a fact that changed.
    """
    from .resolution_cache import GO_BUILD_CONSTRAINT, GO_CONTAINER_FIELD, field_types
    from .surface import is_inert

    names: set[str] = set()
    for path in paths:
        parsed = parsed_files.get(path)
        if parsed is not None and is_inert(parsed):
            continue
        entry = resolutions.get(path)
        before = entry[2] if entry is not None else {}
        after = field_types(parsed, source_map.get(path)) if parsed is not None else {}
        if before is None or after is None:
            return None
        changed = _changed_fields(before, after)
        if GO_CONTAINER_FIELD in changed:
            return None
        if GO_BUILD_CONSTRAINT in changed:
            changed.remove(GO_BUILD_CONSTRAINT)
            changed.update(sym.name for sym in (parsed.symbols if parsed is not None else ()))
        names |= changed
        fact_names = _changed_fact_names(path, parsed, entry, source_map)
        if fact_names is None:
            return None
        names |= fact_names
    return names


def _changed_fields(before: dict[str, dict], after: dict[str, dict]) -> set[str]:
    """The fields some class of the file gained, lost or declares with another type."""
    changed: set[str] = set()
    for class_id in set(before) | set(after):
        old, new = before.get(class_id, {}), after.get(class_id, {})
        changed |= {f for f in set(old) | set(new) if old.get(f, 0) != new.get(f, 0)}
    return changed


def _changed_fact_names(
    path: str, parsed: Any | None, entry: tuple | None, source_map: dict[str, bytes]
) -> set[str] | None:
    """Names reaching a C/C++ source-read fact the edit changed; ``None`` when unknown."""
    from .resolution_cache import cpp_facts

    before = entry[3] if entry is not None else frozenset()
    after = cpp_facts(parsed, source_map.get(path)) if parsed is not None else frozenset()
    # A removed file has no parse: its extension says whether it had facts.
    if parsed is not None:
        c_family = parsed.file_info.language in ("c", "cpp")
    else:
        c_family = PurePosixPath(path).suffix.lower() in _C_EXTENSIONS
    if c_family and (before is None or after is None):
        return None
    return {name for name, _fact in (before or frozenset()) ^ (after or frozenset())}


def _fields_of(resolutions: dict[str, tuple], types: Collection[str]) -> set[str]:
    """Every field the saved records give a Go type of one of these names."""
    if not types:
        return set()
    return {
        name
        for path, entry in resolutions.items()
        if path.endswith(".go")
        for type_id, declared in (entry[2] or {}).items()
        if type_id.rpartition("::")[2] in types
        for name in declared
    }


def _resolvable(parsed: Any) -> bool:
    """Whether a build has anything of *parsed* to resolve against other files."""
    return any(
        (
            parsed.imports,
            parsed.calls,
            parsed.heritage,
            parsed.type_refs,
            parsed.type_mentions,
            parsed.references,
            parsed.registrars,
            parsed.celery_names,
            parsed.schema_refs,
        )
    )


def _node_owners(seed_nodes: Iterable[tuple[str, Any]], parsed: Collection[str]) -> dict[str, str]:
    """``{node id: the parsed file that declares it}`` for the seeded nodes."""
    owners: dict[str, str] = {}
    for node_id, attrs in seed_nodes:
        owner = attrs.get("file_path") or node_id
        if owner in parsed:
            owners[node_id] = owner
    return owners


def _dependents_of_vanishing_nodes(
    seed: dict[str, Any],
    owners: dict[str, str],
    graph: Any,
    removed: Collection[str],
    scope: Collection[str],
) -> set[str]:
    """Files with an edge into a node the patch removes."""
    gone = set(removed)
    rescoped = set(scope)
    vanishing = {
        node_id
        for node_id, attrs in seed.get("nodes", ())
        if node_id in gone
        or attrs.get("file_path") in gone
        or (attrs.get("file_path") in rescoped and node_id not in graph)
    }
    if not vanishing:
        return set()
    return {
        owners[source]
        for source, target, attrs in seed.get("edges", ())
        if target in vanishing
        and source in owners
        and attrs.get("edge_type") not in _NON_RESOLUTION_EDGES
    }


_Importers = Callable[[Iterable[str]], set[str]]


def _importer_lookup(seed: dict[str, Any], owners: dict[str, str]) -> _Importers:
    """The files with an ``imports`` edge into one of the files it is asked for.

    The edges are read once, at the first question: a walk along the imports asks for
    thousands of files, and a repository can have millions of edges.
    """
    importers: dict[str, set[str]] | None = None

    def importers_of(files: Iterable[str]) -> set[str]:
        nonlocal importers
        wanted = set(files)
        if not wanted:
            return set()
        if importers is None:
            importers = defaultdict(set)
            for source, target, attrs in seed.get("edges", ()):
                if source in owners and attrs.get("edge_type") == "imports":
                    importers[target].add(owners[source])
        return set().union(*(importers.get(path, ()) for path in wanted))

    return importers_of


def _imported_names_seen(
    importers_of: _Importers, import_names: Iterable[tuple[str, Collection[str]]]
) -> set[str]:
    """The names an edited file's own imports touched, when another file imports it.

    A file nobody imports passes on none of its imports.
    """
    names: set[str] = set()
    for path, touched in import_names:
        if importers_of([path]):
            names |= set(touched)
    return names


def _rebound_by(
    plan: Any,
    parsed_files: dict[str, Any],
    resolutions: dict[str, tuple],
    targets_of: Callable[[str], list[tuple[str, ...]]],
) -> dict[str, set[str]]:
    """``{edited file: the names its imports now bind to something else}``."""
    from .written_imports import rebound_names

    return {
        path: rebound_names(
            bindings,
            ([found for _r, _s, found in resolutions[path][1]], targets_of(path)),
            lambda target: target in parsed_files or target in resolutions,
            lambda targets: _star_closure_names(parsed_files, targets_of, targets),
        )
        for path, bindings in plan.switched
    }


def _names_typed_through(
    importers_of: _Importers,
    graph_builder: Any,
    edited: Collection[str],
    resolutions: dict[str, tuple],
    rebound: dict[str, set[str]],
) -> set[str] | None:
    """What any file declares through a name in *rebound*, however many imports away.

    ``pt: Item`` is unedited when ``Item`` is imported from elsewhere, and a
    file calling ``holder.pt.run()`` spells only ``pt``. A file that imports
    ``Item`` from the edited one declares through it too, and passes it on.
    ``None`` when a file it passes through has no field record.
    """
    from .resolution_cache import field_types
    from .written_imports import declared_through

    parsed_files, source_map = graph_builder._parsed_files, graph_builder._source_map

    def fields_of(path: str) -> dict[str, dict[str, str | None]] | None:
        if path in edited:
            return field_types(parsed_files[path], source_map.get(path))
        return resolutions[path][2]

    names: set[str] = set()
    followed: dict[str, set[str]] = defaultdict(set)
    pending = list(rebound.items())
    while pending:
        path, found = pending.pop()
        local = found - followed[path]
        if not local:
            continue
        followed[path] |= local
        fields = fields_of(path)
        if fields is None:
            return None
        names |= declared_through(local, (), parsed_files[path], fields)
        for importer in importers_of([path]):
            bindings = [b for imp in parsed_files[importer].imports for b in imp.bindings]
            theirs = {b.local_name for b in bindings if b.exported_name in local}
            if any(b.local_name == "*" for b in bindings):
                theirs |= local
            fields = fields_of(importer)
            if fields is None:
                return None
            names |= declared_through((), local, parsed_files[importer], fields)
            pending.append((importer, theirs))
    return names


def _resolve_unchanged_imports(path: str, parsed: Any, ctx: Any) -> list[tuple[str, ...]]:
    """Re-resolve *parsed*'s imports without leaving a trace on it."""
    from repowise.core.ingestion.graph._import_targets import resolve_import_targets

    language = parsed.file_info.language
    kept = [(imp.resolved_file, [b.source_file for b in imp.bindings]) for imp in parsed.imports]
    try:
        return [resolve_import_targets(imp, path, language, ctx) for imp in parsed.imports]
    finally:
        for imp, (resolved, sources) in zip(parsed.imports, kept, strict=True):
            imp.resolved_file = resolved
            for binding, source in zip(imp.bindings, sources, strict=True):
                binding.source_file = source


def _rerouted_names(
    parsed_files: dict[str, Any],
    targets_of: Callable[[str], list[tuple[str, ...]]],
    imp: Any,
    targets: Iterable[str],
) -> set[str]:
    """What a re-routed import can re-export: its own names, or for ``*`` its targets' names."""
    from .surface_names import _words

    names = set(_words(*imp.imported_names))
    for binding in imp.bindings:
        names.update(_words(binding.local_name, binding.exported_name))
    if names - {"*"} and "*" not in imp.imported_names:
        return names
    return names | _star_closure_names(parsed_files, targets_of, targets)


def _star_closure_names(
    parsed_files: dict[str, Any],
    targets_of: Callable[[str], list[tuple[str, ...]]],
    targets: Iterable[str],
) -> set[str]:
    """Every name a whole-module import of *targets* can bind, through ``*`` re-exports.

    A target that no longer exists has no parse; every file its last-saved
    imports reached is followed instead, which can only over-collect.
    """
    names: set[str] = set()
    seen: set[str] = set()
    frontier = list(targets)
    for _depth in range(_MAX_STAR_DEPTH):
        if not frontier:
            break
        nxt: list[str] = []
        for path in frontier:
            if path in seen:
                continue
            seen.add(path)
            module_names, onward = _module_names(parsed_files.get(path), targets_of(path))
            names |= module_names
            nxt.extend(onward)
        frontier = nxt
    return names


def _module_names(
    parsed: Any | None, import_targets: list[tuple[str, ...]]
) -> tuple[set[str], list[str]]:
    """A module's bindable names, and the files its ``*`` imports re-export from.

    *import_targets* holds each import's targets; for a deleted module (no
    *parsed*) every one is followed.
    """
    from .surface_names import _words

    if parsed is None:
        return set(), [t for found in import_targets for t in found]
    names = {sym.name for sym in parsed.symbols} | set(parsed.exports)
    onward: list[str] = []
    for imp, found in zip(parsed.imports, import_targets, strict=True):
        names.update(_words(*imp.imported_names))
        names.update(_words(*(binding.local_name for binding in imp.bindings)))
        if not imp.imported_names or "*" in imp.imported_names:
            onward.extend(found)
    return names, onward


def _import_lookup(
    graph_builder: Any, resolutions: dict[str, tuple]
) -> Callable[[str], list[tuple[str, ...]]]:
    """``targets_of(path)``: each import's targets now, or as last saved for a deleted file.

    Resolves against a graph of its own, after the warmup a build runs for
    the file's language, so nothing here touches the graph the build will
    patch. Resolvers only add external nodes to that graph and warmups only
    stamp the nodes it holds, so an empty one gives the same answers as a
    copy. Both are made on first need: a patch that re-resolves no import
    pays for neither.
    """
    import networkx as nx

    from repowise.core.ingestion.graph_warmups import run_warmups

    parsed_files = graph_builder._parsed_files
    contexts: list[Any] = []
    warmed: set[str] = set()
    fresh: dict[str, list[tuple[str, ...]]] = {}

    def targets_of(path: str) -> list[tuple[str, ...]]:
        parsed = parsed_files.get(path)
        if parsed is None:
            return [found for _r, _s, found in resolutions.get(path, (None, []))[1]]
        if path not in fresh:
            if not contexts:
                contexts.append(graph_builder.resolver_context(nx.DiGraph()))
            language = parsed.file_info.language
            if language not in warmed:
                warmed.add(language)
                run_warmups({path: parsed}, contexts[0])
            fresh[path] = _resolve_unchanged_imports(path, parsed, contexts[0])
        return fresh[path]

    return targets_of


def _passed_on_names(
    parsed_files: dict[str, Any],
    resolutions: dict[str, tuple],
    targets_of: Callable[[str], list[tuple[str, ...]]],
    paths: Iterable[str],
) -> set[str]:
    """Names edited files pass on through whole-module imports, before and after.

    The old imports are known only by where they resolved, so every file they
    reached is followed, which can only over-collect.
    """
    reached: list[str] = []
    for path in paths:
        parsed = parsed_files.get(path)
        if parsed is not None:
            reached.extend(_module_names(parsed, targets_of(path))[1])
        reached.extend(t for _r, _s, found in resolutions.get(path, (None, []))[1] for t in found)
    return _star_closure_names(parsed_files, targets_of, reached)


def _may_reroute(
    parsed: Any, moved_stems: set[str | None], only_c_moved: bool, edited_languages: set[str]
) -> bool:
    """Whether an unedited file's imports can land elsewhere (see :func:`_rerouted_files`)."""
    if parsed.file_info.language in ("c", "cpp"):
        return any(PurePosixPath(i.module_path).stem.lower() in moved_stems for i in parsed.imports)
    if not only_c_moved or _family(parsed) in edited_languages:
        return True
    return any(stem and stem in i.module_path.lower() for i in parsed.imports for stem in moved_stems)


def _family(parsed: Any) -> str:
    """The language whose resolver reads *parsed*'s imports; JS, TS and components share one."""
    language = parsed.file_info.language
    return "typescript" if language in TS_JS_LANGUAGES else language


def _rerouted_files(
    parsed_files: dict[str, Any],
    targets_of: Callable[[str], list[tuple[str, ...]]],
    edited: Collection[str],
    resolutions: dict[str, tuple],
    unindexed_moved: bool,
) -> tuple[set[str], set[str]]:
    """Unedited files whose imports now land elsewhere, and the names they carry.

    A C/C++ include resolves from the file set and the build configuration
    alone, and only ever to a file of its own stem: it reroutes only when a
    file of that stem was added or removed. Another language's import reaches
    a C/C++ file only by spelling its path or stem, so when only C/C++ files
    moved, an import that spells none of their stems cannot reroute. A file
    outside the index that came or went (*unindexed_moved*) may be any language's.
    """
    from repowise.core.ingestion.graph._stem import stem_key

    moved = {p for p in parsed_files if p not in resolutions} | {p for p in resolutions if p not in parsed_files}
    moved_stems = {stem_key(p) for p in moved}
    only_c_moved = (
        bool(moved)
        and not unindexed_moved
        and all(PurePosixPath(p).suffix.lower() in _C_EXTENSIONS for p in moved)
    )
    # An import can also bind differently because a file of its own language
    # changed what it declares, whatever moved.
    edited_languages = {_family(parsed_files[p]) for p in edited if p in parsed_files}
    rerouted: set[str] = set()
    names: set[str] = set()
    for path, parsed in parsed_files.items():
        if path in edited or not parsed.imports:
            continue
        if not _may_reroute(parsed, moved_stems, only_c_moved, edited_languages):
            continue
        saved = resolutions[path][1]
        for imp, now, (_resolved, _sources, before) in zip(
            parsed.imports, targets_of(path), saved, strict=True
        ):
            if now != before:
                rerouted.add(path)
                names |= _rerouted_names(parsed_files, targets_of, imp, (*now, *before))
    return rerouted, names


def _variables_typed_by(resolutions: dict[str, tuple]) -> list[tuple[str, str]]:
    """``(word, variable)`` for each word a recorded Go package variable is typed from.

    ``var second = root``: a file calling through ``second`` spells no ``root``.
    """
    from .resolution_cache import GO_PACKAGE_VARIABLES
    from .surface_names import _words

    return [
        (word, name)
        for entry in resolutions.values()
        for name, typed_from in (entry[2] or {}).get(GO_PACKAGE_VARIABLES, {}).items()
        for word in _words(typed_from)
    ]


def _with_aliases(
    names: set[str], parsed_files: dict[str, Any], resolutions: dict[str, tuple]
) -> set[str]:
    """*names* plus every name an alias or a variable's initialiser gives one of them."""
    out = set(names)
    pairs = _variables_typed_by(resolutions)
    for parsed in parsed_files.values():
        pairs.extend((local, exported) for exported, local in parsed.export_aliases.items())
        for imp in parsed.imports:
            pairs.extend(
                (b.exported_name, b.local_name)
                for b in imp.bindings
                if b.exported_name and b.local_name and b.exported_name != b.local_name
            )
    changed = True
    while changed:
        changed = False
        for source, alias in pairs:
            if source in out and alias not in out:
                out.add(alias)
                changed = True
    return out


_MOCKED_LANGUAGES = frozenset({"typescript", "javascript"})

_NAME_WORD = re.compile(r"[\w$]+")

#: Languages whose files are resolved from their parse: a word of the markup or a comment
#: binds nothing. The text only tells whether a function calls itself.
_READ_BY_SITES = frozenset({"svelte", "astro"})

# What may stand on either side of a spelled word for it to be the whole word.
_WORD_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_$")


#: Reached files read to name the word that widened a refused edit most.
_WIDEST_WORD_SAMPLE = 200


def _word_pattern(words: Iterable[str], *, fold: bool = False) -> re.Pattern[bytes] | None:
    """Any of *words*, ending a word; *fold* matches them in lower-cased text.

    The start of the word is checked by :func:`_spells`, not here: a pattern
    that opens on a lookbehind or folds case gets no first-byte skip from the
    regex engine, and these run over every file's source.
    """
    encoded = sorted({(w.lower() if fold else w).encode() for w in words if w}, key=len, reverse=True)
    if not encoded:
        return None
    alternation = b"|".join(map(re.escape, encoded))
    return re.compile(rb"(?:" + alternation + rb")(?![\w$])")


def _files_spelling(
    parsed_files: dict[str, Any],
    source_map: dict[str, bytes],
    names: set[str],
    stems: Collection[str],
    skip: set[str],
) -> set[str]:
    """Files whose source spells one of *names*, or one of *stems* in any case."""
    exact = _word_pattern(names)
    folded = _word_pattern(stems, fold=True)
    if exact is None and folded is None:
        return set()
    return {
        path
        for path, parsed in parsed_files.items()
        if path not in skip
        and _resolvable(parsed)
        and _spells(source_map.get(path), exact, folded)
    }


def _parsed_words(parsed: Any) -> Iterator[str]:
    """The words of every name *parsed* can look up. An import's path is not one: it is resolved again."""
    yield from _site_words(parsed)
    # What a file declares it does not look up: every ``+page.svelte`` is a component ``page``.
    others = [*parsed.export_aliases, *parsed.export_aliases.values()]
    for site in (*parsed.calls, *parsed.references, *parsed.task_uses):
        others += [site.namespace, *(site.argument_types or ()), *(site.argument_names or ()), *(site.supplied_props or ())]
    others += [sym.signature.replace(sym.name, " ", 1) for sym in parsed.symbols if sym.signature]
    others += [rel.written for rel in parsed.heritage] + [ref.qualifier for ref in parsed.type_refs]
    for imp in parsed.imports:
        others += [*imp.imported_names, *(name for b in imp.bindings for name in (b.local_name, b.exported_name))]
    yield from (word for name in others if name for word in _NAME_WORD.findall(name))


def _files_with_sites_of(parsed_files: dict[str, Any], names: Collection[str]) -> set[str]:
    """Files whose parse holds one of *names*."""
    return {path for path, pf in parsed_files.items() if not names.isdisjoint(_parsed_words(pf))}


def _files_naming(parsed_files: dict[str, Any], names: Collection[str]) -> set[str]:
    """Files whose parsed sites (calls, their qualifiers, bases, types) name one of *names*."""
    if not names:
        return set()
    wanted = set(names)
    found: set[str] = set()
    for path, parsed in parsed_files.items():
        spelled = {c.target_name for c in parsed.calls} | {c.scope_name for c in parsed.calls}
        spelled |= {r.parent_name for r in parsed.heritage} | {t.type_name for t in parsed.type_refs}
        if any(word in wanted for value in spelled if value for word in _NAME_WORD.findall(value)):
            found.add(path)
    return found


def _files_typed_by_name(
    parsed_files: dict[str, Any], names: Collection[str], stems: Collection[str]
) -> set[str]:
    """Files that write one of *names*, or of *stems* in any case, as a base or a type reference."""
    found: set[str] = set()
    for path, parsed in parsed_files.items():
        written = (*(r.parent_name for r in parsed.heritage), *(t.type_name for t in parsed.type_refs))
        # The name whole too: an alias may be a raw identifier of Rust (``r#default``).
        words = {word for name in written for word in (name, *_NAME_WORD.findall(name))}
        if not words.isdisjoint(names) or any(word.lower() in stems for word in words):
            found.add(path)
    return found


def _edited_targets(
    seed: dict[str, Any], resolutions: dict[str, tuple], edited: Collection[str]
) -> dict[str, set[str]]:
    """``{file: the files of *edited* among its import targets}``, as resolution reads those.

    Its own imports are saved; a type reference or an import a framework writes for it
    widens them, and only the edges of the last build tell.
    """
    from repowise.core.ingestion.graph._scoped import is_import_target_edge

    found: dict[str, set[str]] = defaultdict(set)
    if not edited:
        return found
    for path, (_hash, imports, *_rest) in resolutions.items():
        for _resolved, sources, targets in imports:
            if led := {t for t in (*sources, *targets) if t in edited}:
                found[path] |= led
    for source, target, attrs in seed.get("edges", ()):
        if target in edited and is_import_target_edge(attrs):
            found[source].add(target)
    return found


def _files_under_moved_mocks(
    parsed_files: dict[str, Any], plan: Any, known: Collection[str]
) -> set[str]:
    """The JavaScript and TypeScript tests, when the edit adds or removes a manual mock.

    A test keeps no package call on a mocked module. The value it calls can come from
    another file, so no name in the test tells. *known* are the files of the last build.
    """
    from repowise.core.code_origin import path_origin
    from repowise.core.ingestion.call_external import manual_mocks

    if not manual_mocks({*(p for p in plan.scope if p not in known), *plan.removed}):
        return set()
    return {
        path
        for path, parsed in parsed_files.items()
        if parsed.file_info.language in _MOCKED_LANGUAGES and path_origin(path) == "test"
    }


def _site_words(parsed: Any) -> Iterator[str]:
    """The words of everything *parsed* looks up by name: calls, value references, bases, types."""
    for site in (*parsed.calls, *parsed.references, *parsed.task_uses):
        while site is not None:
            # The name whole too: ``save!`` is counted as it stands.
            yield site.target_name
            for value in (site.target_name, site.receiver_name, getattr(site, "scope_name", None)):
                yield from _NAME_WORD.findall(value or "")
            site = getattr(site, "receiver_call", None)
    for name in (*(r.parent_name for r in parsed.heritage), *(t.type_name for t in parsed.type_refs)):
        yield from _NAME_WORD.findall(name)


def _reached_abroad(parsed: Any, text: bytes | None, plan: Any, types: re.Pattern[bytes] | None) -> bool:
    """Whether an edit reaches *parsed*, in a language that can call none of the edited ones.

    Such a file meets a declaration only where names are counted over the whole
    repository: a second ``Foo`` makes a lookup of ``Foo`` ambiguous whatever its
    language, and a second ``foo.*`` file a lookup of the type by file name. A type
    is counted wherever the source spells it, everything else at a parsed site.
    """
    return (
        _spells(text, types, None)
        or not plan.counted_names.isdisjoint(_site_words(parsed))
        or any(w.lower() in plan.stems for t in parsed.type_refs for w in _NAME_WORD.findall(t.type_name))
    )


def _without_other_languages(
    found: set[str], plan: Any, edited: Collection[str], parsed_files: dict[str, Any], source_map: dict[str, bytes]
) -> set[str]:
    """*found* without the files that only spell a name another language's edit touched."""
    from repowise.core.ingestion.languages.families import can_call

    languages = plan.languages | {parsed_files[p].file_info.language for p in edited if p in parsed_files}
    types = _word_pattern(plan.counted_types)
    return {
        path
        for path in found
        if any(can_call(parsed_files[path].file_info.language, language) for language in languages)
        or _reached_abroad(parsed_files[path], source_map.get(path), plan, types)
    }


def _spells(
    text: bytes | None, exact: re.Pattern[bytes] | None, folded: re.Pattern[bytes] | None
) -> bool:
    """Whether *text* spells a word of *exact*, or of *folded* in any case.

    A file with no text is assumed to.
    """
    if text is None:
        return True
    if exact is not None and _spells_word(exact, text):
        return True
    return folded is not None and _spells_word(folded, _lowered(text))


def _lowered(text: bytes) -> bytes:
    """*text* in lower case; ``bytes.lower`` alone folds ASCII only."""
    return text.lower() if text.isascii() else text.decode("utf-8", "replace").lower().encode()


def _spells_word(pattern: re.Pattern[bytes], text: bytes) -> bool:
    """Whether *pattern* matches *text* at a position no word byte precedes."""
    return next(_words_spelled(pattern, text), None) is not None


def _words_spelled(pattern: re.Pattern[bytes], text: bytes) -> Iterator[bytes]:
    """The words of *pattern* in *text*, each where no word byte precedes it."""
    match = pattern.search(text)
    while match is not None:
        start = match.start()
        if start == 0 or text[start - 1] not in _WORD_BYTES:
            yield match.group()
        match = pattern.search(text, start + 1)


def _widest_word(
    names: Collection[str], stems: Collection[str], files: Collection[str], source_map: dict[str, bytes]
) -> str | None:
    """The word of *names* or *stems* that most of *files* spell, judged on a sample."""
    exact, folded = _word_pattern(names), _word_pattern(stems, fold=True)
    counts: Counter[bytes] = Counter()
    for path in sorted(files)[:_WIDEST_WORD_SAMPLE]:
        text = source_map.get(path) or b""
        # A word that is both a name and a stem counts once in a file.
        spelled = set(_words_spelled(exact, text)) if exact else set()
        counts.update(spelled.union(_words_spelled(folded, _lowered(text))) if folded else spelled)
    if not counts:
        return None
    return min(counts, key=lambda word: (-counts[word], word)).decode()


#: The kinds of keys a typed call is read by, in words for the stored reason.
_READ_KINDS = {
    "callable": "called name",
    "declaring": "declared name",
    "export": "exported name",
    "exporting": "exported name",
    "import": "import",
    "imports": "import",
    "member": "type member",
    "names": "type member",
    "type": "type name",
}


def _widest_kind(
    reached: dict[str, Collection[str]],
    packed: bytes | None,
    changed: Collection[tuple],
    scope: Collection[str],
) -> str:
    """What brought in most of *scope*, by its kind and files: the reason names nothing from the code.

    Of two kinds with one count, the first by alphabet.
    """
    from repowise.core.ingestion.type_engine.stored_reads import unpack_rows

    rows = unpack_rows(packed) if packed and changed else {}
    counts = Counter({kind: len(set(files).intersection(scope)) for kind, files in reached.items()})
    for path in scope:
        read = set(changed).intersection(rows.get(path, ()))
        counts.update({_READ_KINDS.get(key[0], "other lookup") for key in read})
    kind = min(counts, key=lambda kind: (-counts[kind], kind))
    return f", widest: {kind}, {counts[kind]}"


def _scope_refusal(
    scope: set[str], parsed_files: dict[str, Any], widest: Callable[[], str] = str
) -> str | None:
    """Why re-resolving *scope* cannot stand in for the full build, or ``None``.

    *widest* is asked only for a refusal by size.
    """
    from .surface import PATCHABLE_LANGUAGES, is_inert

    for path in sorted(scope):
        parsed = parsed_files.get(path)
        if parsed is None or is_inert(parsed):
            continue
        language = parsed.file_info.language
        if language not in PATCHABLE_LANGUAGES and _resolvable(parsed):
            return f"{path}: a {language} file the edit affects is not patched"
    resolvable = sum(1 for parsed in parsed_files.values() if _resolvable(parsed))
    languages = {
        parsed_files[p].file_info.language
        for p in scope
        if p in parsed_files and _resolvable(parsed_files[p])
    }
    share = _MAX_MEASURED_SCOPE_SHARE if languages <= _MEASURED_LANGUAGES else MAX_SCOPE_SHARE
    if len(scope) > max(SCOPE_FLOOR, share * resolvable):
        return f"the edit reaches {len(scope)} of {resolvable} files{widest()}"
    return None


def _files_with_reads(parsed_files: dict[str, Any], skip: Collection[str]) -> set[str]:
    """The files outside *skip* a build saves the reads of."""
    from repowise.core.ingestion.type_engine.stored_reads import READS_KEPT

    return {
        path
        for path, parsed in parsed_files.items()
        if path not in skip and parsed.file_info.language in READS_KEPT
    }


def _files_resting_on(
    parsed_files: dict[str, Any], packed: bytes | None, changed: Collection[tuple], skip: Collection[str]
) -> set[str] | None:
    """Files outside *skip* whose typed calls rest on a declaration in *changed*, or
    ``None`` when the last build did not save what one of them read."""
    from repowise.core.ingestion.type_engine.stored_reads import readers, unpack_rows

    asked = _files_with_reads(parsed_files, skip)
    if not changed or not asked:
        return set()
    rows = unpack_rows(packed) if packed else {}
    return readers(rows, changed) & asked if asked <= rows.keys() else None


def _moved_imports(
    plan: Any,
    rerouted: Collection[str],
    targets_of: Callable[[str], list[tuple[str, ...]]],
    resolutions: dict[str, tuple],
    parsed_files: dict[str, Any],
) -> set[tuple[str, ...]]:
    """The keys of the imports that lead elsewhere though their text is the same."""
    moved = {
        ("import", path, imp.module_path)
        for path in rerouted
        for imp, now, saved in zip(
            parsed_files[path].imports, targets_of(path), resolutions[path][1], strict=True
        )
        if now != saved[2]
    }
    # An edited file's saved imports cannot be told apart by their text, only the files
    # they led to. One of them moves to a file that came, or away from one that went.
    removed = set(plan.removed)
    came = any(path not in resolutions for path in plan.scope)
    for path in plan.scope if came or removed else ():
        if path not in parsed_files:
            continue
        led = {t for saved in resolutions[path][1] for t in saved[2]} if path in resolutions else None
        for imp, now in zip(parsed_files[path].imports, targets_of(path), strict=True):
            if led is None or led & removed or not led.issuperset(now):
                moved.add(("import", path, imp.module_path))
    return moved | {("imports", path) for _, path, _ in moved}


def _imports_without_engine(
    plan: Any,
    targets_of: Callable[[str], list[tuple[str, ...]]],
    resolutions: dict[str, tuple],
    parsed_files: dict[str, Any],
) -> set[tuple[str, ...]]:
    """The keys of the imports that lead to a file of ``plan.without_engine``, in any file
    whose typed calls are kept.

    A typed call asks such a file for a name, not for a declaration an engine keeps, and
    may ask through the import of a file that passes the name on.
    """
    if not plan.without_engine:
        return set()
    edited = set(plan.scope)
    keys: set[tuple[str, ...]] = set()
    for path in _files_with_reads(parsed_files, ()):
        found = targets_of(path) if path in edited else [saved[2] for saved in resolutions[path][1]]
        for imp, targets in zip(parsed_files[path].imports, found, strict=True):
            if not plan.without_engine.isdisjoint(targets):
                keys.add(("import", path, imp.module_path))
    return keys


def expand_scope(
    graph_builder: Any,
    plan: Any,
    *,
    seed: dict[str, Any],
    resolutions: dict[str, tuple],
    engine_reads: bytes | None = None,
) -> Any:
    """The refreshing *plan* with its scope widened to every file the edit reaches.

    Returns a refusing plan instead when that set includes a file the patch
    cannot re-resolve exactly or is too large to be worth patching.
    *resolutions* must cover every file outside ``plan.scope``. *engine_reads*
    is what the same build saved of its typed calls.
    """
    from repowise.core.ingestion.type_engine.stored_reads import READS_KEPT

    from .moved_types import EXACT_TYPE_LANGUAGES, files_led_elsewhere
    from .resolution_cache import GO_CONTAINER_FIELD
    from .surface import PatchPlan
    from .surface_names import _class_index, _hierarchy, _with_inherited_members

    parsed_files = graph_builder._parsed_files
    scope = set(plan.scope)
    owners = _node_owners(seed.get("nodes", ()), parsed_files)
    scope |= _dependents_of_vanishing_nodes(
        seed, owners, graph_builder._graph, plan.removed, plan.scope
    )
    importers_of = _importer_lookup(seed, owners)
    importers = importers_of(plan.importers_of)
    scope |= importers
    targets_of = _import_lookup(graph_builder, resolutions)
    rerouted, carried = _rerouted_files(
        parsed_files, targets_of, set(plan.scope), resolutions, plan.unindexed_moved
    )
    scope |= rerouted
    # What a file passes on through its imports reaches only its importers.
    passing = [p for p in plan.module_imports_changed if importers_of([p])]
    carried |= _passed_on_names(parsed_files, resolutions, targets_of, passing)
    rebound = _rebound_by(plan, parsed_files, resolutions, targets_of)
    typed = _names_typed_through(importers_of, graph_builder, set(plan.scope), resolutions, rebound)
    if typed is None:
        return PatchPlan(False, reason="a file a switched import passes through has no field record")
    if GO_CONTAINER_FIELD in typed:
        return PatchPlan(False, reason="an import a named container type goes through changed")
    embedded = _hierarchy(typed, _class_index(parsed_files.values())[1]) if typed else set()
    carried |= _fields_of(resolutions, plan.retyped | embedded)
    carried |= _with_inherited_members(typed, parsed_files.values()) if typed else typed
    names = set(plan.names) | carried | _imported_names_seen(importers_of, plan.import_names)
    # A changed default export travels under whatever name a re-export gives
    # it; ``default`` itself is spelled by syntax, not by the code reaching it.
    seeds = names | {"default"} if plan.importers_of else names
    names |= _with_aliases(seeds, parsed_files, resolutions) - {"default"}
    # A C/C++ declaration reaches another language only through the repo-wide
    # name tiers, which key on what a site names and count a name's symbols:
    # such a file is reached when its parsed sites name a symbol the edit
    # added or removed, not when its text spells a name anywhere.
    include_only = (set(plan.include_only) - carried) & names
    c_files = {p: pf for p, pf in parsed_files.items() if pf.file_info.language in _C_LANGUAGES}
    others = {p: pf for p, pf in parsed_files.items() if p not in c_files}
    source_map = graph_builder._source_map
    # The calls of a file whose reads are kept (Python, TypeScript, JavaScript, Rust) are
    # reached through those reads (`_files_resting_on` below), on an annotated value too.
    # Those of C++ are as well, but a declaration is paired with its body by name.
    unread = {
        p: pf
        for p, pf in parsed_files.items()
        if pf.file_info.language not in READS_KEPT or pf.file_info.language in _C_LANGUAGES
    }
    kept = {p: pf for p, pf in parsed_files.items() if p not in unread}
    read_by_text = {p: pf for p, pf in unread.items() if pf.file_info.language not in _READ_BY_SITES}
    spelling = _files_spelling(read_by_text, source_map, names - include_only, plan.stems, scope)
    at_sites = {p: pf for p, pf in unread.items() if p not in read_by_text}
    spelling |= _files_with_sites_of(at_sites, names - include_only)
    # Only a type is ever looked up by a file's name.
    spelling |= _files_typed_by_name(at_sites, (), plan.stems)
    edited = {*plan.scope, *rerouted}
    scope |= _without_other_languages(spelling, plan, edited, parsed_files, source_map)
    exact = {p: pf for p, pf in kept.items() if pf.file_info.language in EXACT_TYPE_LANGUAGES}
    targets = _edited_targets(
        seed, resolutions, {*plan.moved_types.by_file, *plan.moved_types.renamed}
    )
    scope |= files_led_elsewhere(exact, plan.moved_types, plan.stems, targets)
    by_name = {p: pf for p, pf in kept.items() if p not in exact}
    scope |= _files_typed_by_name(by_name, names, plan.stems)
    scope |= _files_under_moved_mocks(kept, plan, resolutions)
    scope |= _files_spelling(c_files, source_map, include_only, (), scope)
    scope |= _files_naming(others, include_only & plan.cross_names)
    scope |= _files_naming(parsed_files, plan.site_names)
    scope |= _files_naming(unread, plan.value_members)
    changed = plan.declarations | _moved_imports(plan, rerouted, targets_of, resolutions, parsed_files)
    changed |= _imports_without_engine(plan, targets_of, resolutions, parsed_files)
    resting = _files_resting_on(parsed_files, engine_reads, changed, scope)
    if resting is None:
        return PatchPlan(False, reason="no record of what typed calls were read from")
    scope |= resting
    # An unedited file that resolves nothing has no edges to redo.
    scope = {path for path in scope if path in plan.scope or _resolvable(parsed_files[path])}

    def widest_kind() -> str:
        reached = {
            "edited": plan.scope,
            "importers": importers,
            "import led elsewhere": rerouted,
            "spelled names": spelling,
        }
        reached["other"] = scope.difference(resting, *reached.values())
        return _widest_kind(reached, engine_reads, changed, scope)

    reason = _scope_refusal(scope, parsed_files, widest_kind)
    logger.info(
        "graph_patch_scope",
        edited=len(plan.scope),
        rerouted=len(rerouted),
        scope=len(scope),
        refused=reason,
    )
    if reason is not None:
        widest = _widest_word(names, plan.stems, scope - set(plan.scope), source_map)
        return PatchPlan(False, reason=reason, widest_name=widest)
    return replace(plan, scope=tuple(sorted(scope)), refresh=True)


def files_calling_roots(
    parsed_files: dict[str, Any], resolutions: dict[str, tuple], roots: Collection[str], skip: Collection[str]
) -> set[str]:
    """Files outside *skip* that call through a package import rooted in one of *roots*.

    Their package calls are refused or kept by whether the package's first
    segment is a repo top-level name (``ExternalCallsMixin._names_repo_code``),
    so they resolve differently once *roots* appear or vanish. A call goes
    through a binding only when its receiver (or, bare, its name) starts with
    the binding's local name, so an import no call spells is passed over. The
    bindings' ``external:`` sources come from the saved resolutions.
    """
    from repowise.core.ingestion.call_external import TYPE_BINDERS
    from repowise.core.ingestion.external_calls import EXTERNAL_CALL_ECOSYSTEMS

    found: set[str] = set()
    for path, parsed in parsed_files.items():
        language = parsed.file_info.language
        ecosystem = EXTERNAL_CALL_ECOSYSTEMS.get(language)
        # A language of ``TYPE_BINDERS`` binds type names, never import roots: a
        # file spelling an added or removed type is re-resolved by its name.
        if ecosystem is None or language in TYPE_BINDERS or path in skip or not parsed.calls:
            continue
        if _calls_through_root(parsed, resolutions[path][1], ecosystem, roots):
            found.add(path)
    return found


def _files_typed_by_roots(
    parsed_files: dict[str, Any], packed: bytes | None, roots: Collection[str], skip: Collection[str]
) -> set[str] | None:
    """Files outside *skip* whose typed calls rest on an import, of any file, rooted in one
    of *roots*: a call on a value of a package's type is kept by the same rule, and
    another file may have imported the type. ``None`` as in :func:`_files_resting_on`."""
    from repowise.core.ingestion.call_external import module_root
    from repowise.core.ingestion.external_calls import EXTERNAL_CALL_ECOSYSTEMS
    from repowise.core.ingestion.type_engine.stored_reads import readers, unpack_rows

    asked = _files_with_reads(parsed_files, skip)
    if not asked:
        return set()
    rows = unpack_rows(packed) if packed else {}
    if not asked <= rows.keys():
        return None

    def is_rooted(key: tuple) -> bool:
        if (importer := parsed_files.get(key[1])) is None:
            return False
        ecosystem = EXTERNAL_CALL_ECOSYSTEMS.get(importer.file_info.language)
        if ecosystem is None:
            return False
        # A name behind an ``export *`` asked for every import of the file.
        modules = [key[2]] if key[0] == "import" else [i.module_path for i in importer.imports]
        return any(module_root(ecosystem, module) in roots for module in modules)

    # Each key once: thousands of files can read one barrel.
    held = {key for row in rows.values() for key in row if key[0] in ("import", "imports")}
    imports = {key for key in held if is_rooted(key)}
    return readers(rows, imports) & asked


def _calls_through_root(parsed: Any, saved: list[tuple], ecosystem: str, roots: Collection[str]) -> bool:
    """Whether a call of *parsed* can go through a package import rooted in *roots*."""
    from repowise.core.ingestion.call_external import module_root
    from repowise.core.ingestion.call_inheritance import _EXTERNAL_PREFIX

    heads = {(c.receiver_name or c.target_name).split(".", 1)[0] for c in parsed.calls}
    return any(
        source
        and source.startswith(_EXTERNAL_PREFIX)
        and binding.local_name.split(".", 1)[0] in heads
        and module_root(ecosystem, source[len(_EXTERNAL_PREFIX) :]) in roots
        for imp, (_, sources, _) in zip(parsed.imports, saved, strict=True)
        for binding, source in zip(imp.bindings, sources, strict=True)
    )


def with_root_changes(
    graph_builder: Any, plan: Any, resolutions: dict[str, tuple], engine_reads: bytes | None = None
) -> Any:
    """*plan* widened to the files whose package calls a top-level name change reaches.

    The widened plan refreshes: those files' git rows did not change, so their
    ``co_changes`` edges must be set aside and put back, not dropped with the
    rest of their edges.
    """
    from .surface import PatchPlan

    if not plan.eligible or not plan.roots_changed:
        return plan
    parsed_files = graph_builder._parsed_files
    widen = files_calling_roots(parsed_files, resolutions, plan.roots_changed, set(plan.scope))
    typed = _files_typed_by_roots(parsed_files, engine_reads, plan.roots_changed, set(plan.scope))
    if typed is None:
        return PatchPlan(False, reason="no record of what typed calls were read from")
    widen |= typed
    if not widen:
        return plan
    scope = set(plan.scope) | widen
    reached = {"package roots": widen, "other": plan.scope}
    reason = _scope_refusal(scope, parsed_files, lambda: _widest_kind(reached, None, (), scope))
    logger.info("graph_patch_roots_changed", roots=len(plan.roots_changed), widened=len(widen), refused=reason)
    if reason is not None:
        return PatchPlan(False, reason=reason)
    return replace(plan, scope=tuple(sorted(scope)), refresh=True)
