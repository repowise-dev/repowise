"""Barrel re-export forwarding mixed into ``CallResolver``.

Records, for each file that re-exports names it does not declare, the file
that declares each one, following chains of barrels to their origin. In a
TypeScript or JavaScript barrel, a name exported by a clause
(``export { x } from "./real"``) beats the same name of an ``export *``, as in ES.

Ceilings: the star wins over a clause that renames, a default or namespace clause, a clause
of a package or through a path alias of ``tsconfig.json``, a clause whose file exports another
binding under the name, and ``export { x }`` of an imported ``x``. A file that imports ``x`` for
its own use and exports another binding as ``x`` forwards the import. Through
``export { z as x } from "./m"``, a call of ``x`` can go to the file that the ``x`` of ``m``
comes from.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from functools import cache

from ..analysis.public_api import forwards, import_reexports
from .models import TS_JS_LANGUAGES, Import, NamedBinding, ParsedFile


def _flattened_wildcard_source(imp: Import) -> str | None:
    """The repository file whose every name *imp* forwards, or None.

    Two shapes qualify: Rust ``pub use foo::*`` (``is_reexport``) and
    Python/JS ``from foo import *`` (a "*" imported name).
    """
    is_wildcard = imp.is_reexport or "*" in imp.imported_names
    if not is_wildcard or not imp.resolved_file:
        return None
    if imp.resolved_file.startswith("external:"):
        return None
    # ``export * as ns from "x"`` forwards the module under ``ns``,
    # so x's names are reachable as ``ns.name`` and are NOT this
    # file's own exports. Flattening them makes a bare ``name``
    # resolve into a nested namespace it was never in.
    if any(b.local_name == "*" and b.exported_name for b in imp.bindings):
        return None
    return imp.resolved_file


def _clause_origins(parsed: ParsedFile, parsed_files: dict[str, ParsedFile]) -> dict[str, str]:
    # A clause changes an answer only where a star of the same barrel gives the name too.
    if parsed.file_info.language not in TS_JS_LANGUAGES or not any(
        _flattened_wildcard_source(imp) for imp in parsed.imports
    ):
        return {}
    return {
        name: source
        for imp in parsed.imports
        if not imp.type_only
        for name, in_source, source in import_reexports(imp, parsed, parsed_files)
        if name == in_source
    }


def _renames_on_the_way(binding: NamedBinding | None, name: str) -> bool:
    return binding is not None and (binding.exported_name or name) != name


def _value_imports(
    parsed: ParsedFile, parsed_files: dict[str, ParsedFile]
) -> Iterator[tuple[NamedBinding, str]]:
    for imp in parsed.imports:
        source = imp.resolved_file
        if source is None or source not in parsed_files or imp.type_only or imp.deferred:
            continue
        if forwards(imp, parsed):
            continue
        yield from ((b, source) for b in imp.bindings if not b.type_only)


def _value_reexports(
    parsed: ParsedFile, parsed_files: dict[str, ParsedFile]
) -> Iterator[tuple[str | None, str | None, str]]:
    for imp in parsed.imports:
        if imp.type_only or not forwards(imp, parsed):
            continue
        types = {b.local_name for b in imp.bindings if b.type_only}
        for public, wanted, source in import_reexports(imp, parsed, parsed_files):
            if public not in types:
                yield public, wanted, source
    if parsed.local_export_bindings:
        yield from _local_reexports(parsed, parsed_files)


def _local_reexports(
    parsed: ParsedFile, parsed_files: dict[str, ParsedFile]
) -> Iterator[tuple[str, str | None, str]]:
    imports = {b.local_name: (b, source) for b, source in _value_imports(parsed, parsed_files)}
    for public, local in parsed.local_export_bindings.items():
        if local in imports:
            binding, source = imports[local]
            if binding.is_module_alias or binding.exported_name:
                yield public, binding.exported_name, source


class _NamespaceExports:
    def __init__(self, parsed_files: dict[str, ParsedFile]) -> None:
        self._files = parsed_files
        self._named: dict[tuple[str, str], tuple[str, str | None]] = {}
        self._stars: dict[str, list[str]] = defaultdict(list)
        for path, parsed in parsed_files.items():
            if parsed.file_info.language not in TS_JS_LANGUAGES:
                continue
            for public, wanted, source in _value_reexports(parsed, parsed_files):
                if public is None:
                    self._stars[path].append(source)
                else:
                    self._named[path, public] = source, wanted

    def resolve(self, path: str, name: str) -> tuple[str, str | None] | None:
        pending = [(path, name)]
        seen: set[tuple[str, str]] = set()
        targets: set[tuple[str, str | None]] = set()
        while pending:
            key = pending.pop()
            if key in seen:
                continue
            seen.add(key)
            path, name = key
            if key in self._named:
                source, wanted = self._named[key]
                if wanted is None:
                    targets.add((source, None))
                else:
                    pending.append((source, wanted))
            elif local := self._files[path].local_export_bindings.get(name):
                targets.add((path, local))
            elif name != "default":
                pending.extend((source, name) for source in self._stars.get(path, ()))
        return targets.pop() if len(targets) == 1 else None

    def _namespace(self, source: str, name: str) -> str | None:
        target = self.resolve(source, name)
        return target[0] if target and target[1] is None else None

    def imports(self) -> dict[tuple[str, str], str]:
        aliases: dict[tuple[str, str], str] = {}
        if not any(wanted is None for _, wanted in self._named.values()):
            return aliases
        names = {public for _, public in self._named}
        namespace = cache(self._namespace)
        for path, parsed in self._files.items():
            if parsed.file_info.language not in TS_JS_LANGUAGES:
                continue
            for binding, source in _value_imports(parsed, self._files):
                name = binding.exported_name
                if name in names and (target := namespace(source, name)):
                    aliases[path, binding.local_name] = target
        return aliases


class BarrelForwardingMixin:
    """Barrel origin maps, built once at construction."""

    def _follow_barrel_exports(self) -> None:
        """Detect barrel/re-export files and record origin mappings.

        A barrel file imports a name and re-exports it without defining it
        locally (e.g., ``__init__.py`` with ``from .calculator import Calculator``).
        When downstream code imports from the barrel, we follow chains to
        find the actual defining file.
        """
        self._namespace_exports = _NamespaceExports(self._parsed_files)
        self._namespace_imports = self._namespace_exports.imports()
        self._barrel_clauses = {
            path: clauses
            for path, parsed in self._parsed_files.items()
            if (clauses := _clause_origins(parsed, self._parsed_files))
        }
        while True:
            self._barrel_origins.clear()
            self._record_direct_barrel_origins()
            wildcard_sources = self._record_wildcard_barrel_origins()
            self._forward_barrels_over_barrels(wildcard_sources)
            self._deepen_barrel_chains()
            # Barrels over this one read its origins in the same passes, so a clause whose
            # file does not give the name is dropped and all is built again.
            kept = {
                path: {name: file for name, file in clauses.items() if self._gives_name(file, name)}
                for path, clauses in self._barrel_clauses.items()
            }
            if kept == self._barrel_clauses:
                break
            self._barrel_clauses = kept

    def _record_direct_barrel_origins(self) -> None:
        for path, name_to_file in self._import_names.items():
            file_syms = self._file_symbols.get(path, {})
            for name, source_file in {**name_to_file, **self._barrel_clauses.get(path, {})}.items():
                # An origin outside the repo names no file a reader of this
                # map can look up; the wildcard pass refuses one too.
                if name not in file_syms and not source_file.startswith("external:"):
                    self._barrel_origins[path][name] = source_file

    def _gives_name(self, path: str, name: str) -> bool:
        parsed = self._parsed_files.get(path)
        # ``export { other as name }``: a symbol or an origin under ``name`` is of another binding.
        if parsed and name in parsed.export_aliases:
            return False
        origins = self._barrel_origins.get(path, {})
        return name in self._file_symbols.get(path, {}) or name in origins

    def _record_wildcard_barrel_origins(self) -> dict[str, list[str]]:
        """Forward every name a wildcard import publishes; return each file's sources.

        This is how package ``__init__.py`` barrels commonly re-export a
        subpackage. ``build_import_name_maps`` skips the "*" name (it is not a
        binding), so without this pass the barrel chain dead-ends one hop short
        of the real definition and a call through the barrel resolves to nothing.
        """
        wildcard_sources: dict[str, list[str]] = defaultdict(list)
        for path, parsed in self._parsed_files.items():
            file_syms = self._file_symbols.get(path, {})
            for imp in parsed.imports:
                resolved = _flattened_wildcard_source(imp)
                if resolved is None:
                    continue
                if resolved != path:
                    wildcard_sources[path].append(resolved)
                self._forward_published_names(path, resolved, file_syms)
        return wildcard_sources

    def _forward_published_names(self, path: str, resolved: str, file_syms: dict[str, str]) -> None:
        source_syms = self._file_symbols.get(resolved, {})
        source_parsed = self._parsed_files.get(resolved)
        # ``export * from`` re-exports every name except ``default``.
        published = (
            (*source_syms, *(a for a in source_parsed.export_aliases if a != "default"))
            if source_parsed
            else tuple(source_syms)
        )
        for sym_name in published:
            if sym_name not in file_syms and sym_name not in self._barrel_clauses.get(path, {}):
                self._barrel_origins[path][sym_name] = resolved

    def _forward_barrels_over_barrels(self, wildcard_sources: dict[str, list[str]]) -> None:
        """Forward what each wildcard source re-exports too, to a fixpoint.

        The wildcard pass forwards only what the source file DECLARES, so a
        barrel over a barrel forwards nothing and the chain breaks at its
        first link rather than its last. The multi-hop pass cannot do this
        job: it deepens entries that exist, and here none do.

        Sorted so that a name two of this file's barrels both forward lands on
        the same origin whatever order the repository was walked in.
        """
        for _ in range(4):
            changed = False
            for path, sources in sorted(wildcard_sources.items()):
                if self._forward_source_origins(path, sources):
                    changed = True
            if not changed:
                break

    def _forward_source_origins(self, path: str, sources: list[str]) -> bool:
        file_syms = self._file_symbols.get(path, {})
        origins = self._barrel_origins[path]
        changed = False
        for source in sorted(sources):
            source_bindings = self._import_bindings.get(source, {})
            for name, declaring in sorted(self._barrel_origins.get(source, {}).items()):
                if name in file_syms or name in origins or declaring == path:
                    continue
                # The map records only the declaring file, not the name the
                # symbol has there, so a renaming hop could forward a key that
                # means something else at the far end. Refuse it.
                if _renames_on_the_way(source_bindings.get(name), name):
                    continue
                origins[name] = declaring
                changed = True
        return changed

    def _deepen_barrel_chains(self) -> None:
        """Multi-hop: follow chains up to 5 hops."""
        for _ in range(4):
            changed = False
            for _path, origins in list(self._barrel_origins.items()):
                if self._deepen_origins(origins):
                    changed = True
            if not changed:
                break

    def _deepen_origins(self, origins: dict[str, str]) -> bool:
        changed = False
        for name, source in list(origins.items()):
            deeper = self._barrel_origins.get(source, {}).get(name)
            if deeper and deeper != source:
                origins[name] = deeper
                changed = True
        return changed
