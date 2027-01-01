"""Barrel re-export forwarding mixed into ``CallResolver``.

Records, for each file that re-exports names it does not declare, the file
that declares each one, following chains of barrels to their origin. In a
TypeScript or JavaScript barrel, a name exported by a clause
(``export { x } from "./real"``) or by the barrel's own alias (``export { loc as x }``)
beats the same name of an ``export *``, as in ES.

Ceilings: the star wins over a clause that renames, a default or namespace clause, a clause
of a package or through a path alias of ``tsconfig.json``, and ``export { x }`` or
``export { h as x }`` of an import, in the barrel or in the file of a clause. A file that
imports ``x`` for its own use and exports another binding as ``x`` forwards the import. Through
``export { z as x } from "./m"``, a call of ``x`` can go to the file that the ``x`` of ``m``
comes from.
"""

from __future__ import annotations

from collections import defaultdict

from ..analysis.public_api import _Resolver, forwards, import_reexports
from .extractors.synthetic_symbols.sfc_component import component_name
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


def _own_exports(parsed: ParsedFile, parsed_files: dict[str, ParsedFile]) -> list[str]:
    # An own export changes an answer only where a star of the same barrel gives the name too.
    if parsed.file_info.language not in TS_JS_LANGUAGES or not any(
        _flattened_wildcard_source(imp) for imp in parsed.imports
    ):
        return []
    return [
        *(
            name
            for imp in parsed.imports
            if not imp.type_only
            for name, in_source, _source in import_reexports(imp, parsed, parsed_files)
            if name == in_source
        ),
        *(a for a, local in parsed.export_aliases.items() if a not in (local, "default")),
    ]


def _renames_on_the_way(binding: NamedBinding | None, name: str) -> bool:
    return binding is not None and (binding.exported_name or name) != name


def _explicit_binding(parsed: ParsedFile, binding: NamedBinding) -> bool:
    return any(b is binding for imp in parsed.imports for b in imp.bindings)


class BarrelForwardingMixin:
    """Barrel origin maps, built once at construction."""

    def _follow_barrel_exports(self) -> None:
        """Detect barrel/re-export files and record origin mappings.

        A barrel file imports a name and re-exports it without defining it
        locally (e.g., ``__init__.py`` with ``from .calculator import Calculator``).
        When downstream code imports from the barrel, we follow chains to
        find the actual defining file.
        """
        # An engine without use for the map answers every call its language makes.
        self._barrel_files = frozenset(
            path for path in self._parsed_files if self._strategies_for(path).follows_barrels
        )
        self._sfc_reexports: dict[str, dict[str, tuple[str, str, bool]]] = {}
        self._record_direct_barrel_origins()
        self._record_own_exports()
        wildcard_sources = self._record_wildcard_barrel_origins()
        self._forward_barrels_over_barrels(wildcard_sources)
        self._deepen_barrel_chains()

    def _sfc_reexport(self, path: str, name: str) -> tuple[str, str, bool] | None:
        if path not in self._sfc_reexports:
            parsed = self._parsed_files[path]
            self._sfc_reexports[path] = {
                binding.local_name: (
                    binding.source_file,
                    binding.exported_name,
                    imp.type_only or binding.type_only,
                )
                for imp in parsed.imports
                if forwards(imp, parsed)
                for binding in imp.bindings
                if binding.source_file and binding.exported_name and binding.local_name != "*"
            }
        return self._sfc_reexports[path].get(name)

    def _sfc_import_target(self, caller: str, binding: NamedBinding) -> tuple[bool, str | None]:
        path, name = binding.source_file, binding.exported_name
        seen: set[tuple[str, str]] = set()
        while path and name and (path, name) not in seen:
            seen.add((path, name))
            language = self._language_of(path)
            if language in ("svelte", "vue"):
                return True, self._sfc_export(caller, binding, path, name, language)
            if language not in ("typescript", "javascript"):
                break
            forwarded = self._sfc_reexport(path, name)
            if not forwarded:
                break
            path, name, type_only = forwarded
            if type_only:
                return True, None
        return False, None

    def _sfc_export(
        self, caller: str, binding: NamedBinding, path: str, name: str, language: str
    ) -> str | None:
        component = component_name(path, language)
        wanted = component if name == "default" else name
        target = self._published(path, wanted, top_level=True) if wanted else None
        if not target:
            return None
        symbol = self._symbols_by_id[target]
        synthetic = symbol.kind == "class" and symbol.signature == f"<{component} />"
        if name == "default":
            return target if synthetic else None
        if synthetic and _explicit_binding(self._parsed_files[caller], binding):
            return None
        return target

    def _record_own_exports(self) -> None:
        resolver: _Resolver | None = None
        self._barrel_own = {}
        for path, parsed in self._parsed_files.items():
            if names := _own_exports(parsed, self._parsed_files):
                if resolver is None:
                    resolver = _Resolver(self._parsed_files, values=True)
                # ES: own exports hide the stars. The map holds a file, not the name the symbol
                # has there: a name counts where its symbol's file publishes it under that name.
                own = self._barrel_own[path] = {
                    name: hit[1]
                    for name in names
                    if (hit := resolver.resolve(path, name))
                    and getattr(hit[0], "name", None)
                    == self._parsed_files[hit[1]].export_aliases.get(name, name)
                }
                clauses = {n: f for n, f in own.items() if n not in parsed.export_aliases}
                self._barrel_origins[path].update(clauses)

    def _record_direct_barrel_origins(self) -> None:
        for path, name_to_file in self._import_names.items():
            if path not in self._barrel_files:
                continue
            file_syms = self._file_symbols.get(path, {})
            for name, source_file in name_to_file.items():
                # An origin outside the repo names no file a reader of this
                # map can look up; the wildcard pass refuses one too.
                if name not in file_syms and not source_file.startswith("external:"):
                    self._barrel_origins[path][name] = source_file

    def _record_wildcard_barrel_origins(self) -> dict[str, list[str]]:
        """Forward every name a wildcard import publishes; return each file's sources.

        This is how package ``__init__.py`` barrels commonly re-export a
        subpackage. ``build_import_name_maps`` skips the "*" name (it is not a
        binding), so without this pass the barrel chain dead-ends one hop short
        of the real definition and a call through the barrel resolves to nothing.
        """
        wildcard_sources: dict[str, list[str]] = defaultdict(list)
        for path, parsed in self._parsed_files.items():
            if path not in self._barrel_files:
                continue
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
            if sym_name not in file_syms and sym_name not in self._barrel_own.get(path, ()):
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
        own = self._barrel_own.get(path, ())
        origins = self._barrel_origins[path]
        changed = False
        for source in sorted(sources):
            source_bindings = self._import_bindings.get(source, {})
            for name, declaring in sorted(self._barrel_origins.get(source, {}).items()):
                if name in file_syms or name in own or name in origins or declaring == path:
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
