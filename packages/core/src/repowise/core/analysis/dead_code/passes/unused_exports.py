"""The unused-export pass: public symbols no importer, edge or framework reaches."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ....entry_candidacy import is_reachability_root
from ....ingestion.models import REACHABILITY_USE_EDGE_TYPES
from ..constants import (
    _CONTAINER_USE_LANGUAGES,
    _DEAD_CODE_EXEMPT_LANGUAGES,
    _PREPROCESSED_LANGUAGES,
    _WEAK_RESOLVER_LANGUAGES,
    JVM_NESTED_TYPE_REGISTRARS,
    _is_fixture_path,
)
from ..contract_methods import is_com_method_implementation, is_contract_method
from ..decorator_rules import (
    _declared_deliberately_unused,
    _is_framework_registered,
    _is_symbol_deprecated,
)
from ..finding_helpers import _is_synthetic_node, _symbol_span, no_importers
from ..jvm_reachability import (
    annotation_names,
    defines_main,
    is_framework_handler,
    is_named_bean,
)
from ..mentions import searchable_token, words
from ..models import DeadCodeFindingData, DeadCodeKind
from ..risk_factors import (
    Doubt,
    path_risk_factors,
    risk_evidence,
)
from ..symbol_rules import (
    _ENTRY_POINT_SYMBOL_NAMES,
    _SFC_LANGUAGES,
    _TYPE_DECLARATION_KINDS,
    _is_compiler_invoked,
    _is_declaration_only,
    _nested_class_used,
    _non_importable_kinds,
)
from ..type_members import TypeMembers
from ..vbnet_modules import vbnet_module_names

if TYPE_CHECKING:
    from ..analyzer import DeadCodeAnalyzer


@dataclass
class _ExportFile:
    """One file's facts, shared by every public symbol the export pass judges in it."""

    node: Any
    node_data: dict
    symbol_pairs: list[tuple[str, dict]]
    # An importer names a symbol this file defines, so a name missing from
    # every importer means something. A C ``#include`` names nothing and a C#
    # ``using`` names a namespace, so neither says anything about a symbol.
    importers_name_symbols: bool
    # Classes holding C# extension methods, called as ``x.Method()`` without
    # naming the class, and VB.NET Modules, whose members are in scope
    # unqualified: no importer would name either.
    extension_containers: frozenset[str]
    imported_as_namespace: bool
    # Python: identifiers the namespace importers write, where ``from pkg
    # import mod`` then ``mod.attr`` names every attribute it uses. ``None``
    # elsewhere, or when an importer is unread or reads attributes by a
    # computed name: then every public symbol counts as reachable.
    namespace_tokens: frozenset[bytes] | None
    enclosing_ranges: list[tuple[int, int]]


# A module's attributes read by a computed name (``getattr(mod, "cmd_" + k)``,
# ``vars(mod)``, ``mod.__dict__``): the importer never writes the names it uses.
_COMPUTED_ATTRIBUTE_RE = re.compile(rb"\b(?:getattr|vars|dir|getmembers)\s*\(|__dict__")

# Module-level bindings (``const``/``let``), whose same-file reads are references.
_MODULE_BINDING_KINDS = frozenset({"variable", "constant"})


class UnusedExportPass:
    """Judges every public top-level symbol of every eligible file."""

    def __init__(self, ctx: DeadCodeAnalyzer) -> None:
        self.ctx = ctx
        self.graph = ctx.graph
        self._members = TypeMembers(ctx)

    def run(
        self,
        dynamic_patterns: tuple[str, ...],
        whitelist: set[str],
    ) -> list[DeadCodeFindingData]:
        """Detect public symbols with no incoming edges."""
        findings = []

        for node in self.graph.nodes():
            file_ctx = self._export_file_context(node, whitelist)
            if file_ctx is None:
                continue
            for sym_id, sym in file_ctx.symbol_pairs:
                if sym.get("visibility") != "public":
                    continue
                if not self._is_export_candidate(file_ctx, sym, dynamic_patterns):
                    continue
                if self._framework_holds(file_ctx, sym_id, sym):
                    continue
                rescued, unsatisfied_guard = self._export_use_evidence(file_ctx, sym_id, sym)
                if rescued:
                    continue
                findings.append(self._make_unused_export_finding(file_ctx, sym, unsatisfied_guard))

        return findings

    def _used_beyond_own_reads(self, sym_id: str, sym: dict) -> bool:
        """Whether a use edge rescues this export, not counting its own file's reads of a binding.

        An exported ``const`` read only in its own file is used, and only its
        export is unneeded: that finding is kept and marked export-only by
        ``demote_used_in_own_file``, so a same-file ``references`` edge onto a
        module binding does not rescue it here.
        """
        if sym.get("kind") not in _MODULE_BINDING_KINDS or not self.graph.has_node(sym_id):
            return self.ctx._has_inbound_use(sym_id)
        own_file = sym.get("file_path")
        return any(
            data.get("edge_type") in REACHABILITY_USE_EDGE_TYPES
            and not (
                data.get("edge_type") == "references"
                and self.graph.nodes[pred].get("file_path") == own_file
            )
            for pred, _, data in self.graph.in_edges(sym_id, data=True)
        )

    def _member_is_used(self, sym_id: str, language: str | None) -> bool:
        """True when this container declares a method something else uses.

        Only a call from outside the container counts: the class's own
        methods calling each other prove nothing, and an ``implements`` edge
        says the member fits a contract, not that anyone reaches the class.
        """
        if language not in _CONTAINER_USE_LANGUAGES or not self.graph.has_node(sym_id):
            return False
        members = {
            method_id
            for _, method_id, data in self.graph.out_edges(sym_id, data=True)
            if data.get("edge_type") == "has_method"
        }
        within = members | {sym_id}
        return any(self.ctx._callers_of(method_id) - within for method_id in members)

    def _type_is_used(self, sym_id: str, sym: Any, path: str) -> bool:
        """Whether a call reaches a constructor or a static member of a nested type."""
        return (
            sym.get("language") in _CONTAINER_USE_LANGUAGES
            and sym.get("kind") in _TYPE_DECLARATION_KINDS
            and self._members.used(sym_id, path, sym.get("name", ""))
        )

    def _export_file_context(self, node: Any, whitelist: set[str]) -> _ExportFile | None:
        """The file-level facts the unused-export pass needs, or None to skip the file."""
        if _is_synthetic_node(str(node)):
            return None

        node_data = self.graph.nodes[node]
        # A symbol is the target of a ``defines`` edge, never its source, so it
        # has no symbols of its own to judge.
        if node_data.get("node_type") == "symbol":
            return None
        if node_data.get("language", "unknown") in _DEAD_CODE_EXEMPT_LANGUAGES:
            return None
        # Roots include framework-instantiated files the runtime constructs.
        # Not ``is_file_reachable``: its barrel rescue is scoped to files, and an
        # unused symbol defined in a barrel should still be flagged.
        # A JVM or C# ``main`` launches its file the same way.
        if is_reachability_root(node_data) or defines_main(self.graph, str(node)):
            return None
        if node_data.get("is_test", False):
            return None
        if _is_fixture_path(str(node)):
            return None
        if self.ctx._should_never_flag(str(node), whitelist):
            return None

        symbol_pairs = self.ctx._defined_symbols(node)
        if not symbol_pairs:
            return None

        if self._runtime_reaches_every_member(node):
            return None

        # A bundler ``resolve.alias`` target stands in for a whole package.
        if str(node) in self.ctx._bundler_alias_targets:
            return None

        symbols = [sym for _, sym in symbol_pairs]
        namespace_importers = self._namespace_importers(node, node_data)
        return _ExportFile(
            node=node,
            node_data=node_data,
            symbol_pairs=symbol_pairs,
            importers_name_symbols=self._importers_name_symbols(node, symbols),
            extension_containers=self._extension_containers(node, node_data, symbol_pairs),
            imported_as_namespace=bool(namespace_importers),
            namespace_tokens=self._identifiers_of(namespace_importers)
            if node_data.get("language") == "python"
            else None,
            # Function bodies, so nested defs (closures) can be skipped.
            enclosing_ranges=[
                (sym.get("start_line", 0), sym.get("end_line", 0))
                for sym in symbols
                if sym.get("kind") in ("function", "method", "async_function")
                and sym.get("end_line", 0) > sym.get("start_line", 0)
            ],
        )

    def _runtime_reaches_every_member(self, node: Any) -> bool:
        """Whether a whole-module dynamic-use or framework edge lands on *node*.

        Not ``dynamic_imports`` (a loaded module, which a plain import does not
        rescue either), nor a framework edge naming its exports (a Lambda
        handler), which the importer check rescues one name at a time.
        """
        return any(
            (
                edge.get("edge_type") in ("dynamic_uses", "framework")
                and not edge.get("imported_names")
            )
            or edge.get("dynamic_hint")
            for edge in (
                self.graph.get_edge_data(pred, node, {}) for pred in self.graph.predecessors(node)
            )
        )

    def _importers_name_symbols(self, node: Any, symbols: list[dict]) -> bool:
        """Whether any edge into *node* names a symbol the file defines."""
        defined = {sym.get("name") for sym in symbols}
        return any(
            not defined.isdisjoint(imported)
            for imported in self.ctx._imported_names_by_edge(node, edge_types=None)
        )

    def _extension_containers(
        self, node: Any, node_data: dict, symbol_pairs: list[tuple[str, dict]]
    ) -> frozenset[str]:
        """Containers here a use never names: C# extension holders, VB.NET Modules."""
        if node_data.get("language") not in _CONTAINER_USE_LANGUAGES:
            return frozenset()
        modules = vbnet_module_names(
            (sym for _, sym in symbol_pairs), self.ctx._source_map.get(str(node))
        )
        return modules | frozenset(
            sym.get("name", "")
            for sym_id, sym in symbol_pairs
            if self._declares_extension_method(sym_id)
        )

    def _namespace_importers(self, node: Any, node_data: dict) -> list[str]:
        """The files that import this one by its module name.

        Then any public symbol may be reached as ``mod.<attr>``. Not for Go,
        where every import names a package and package calls resolve precisely.
        """
        file_stem = Path(str(node)).stem
        if not file_stem or file_stem in ("__init__", "index") or node_data.get("language") == "go":
            return []
        importers = []
        for pred in self.graph.predecessors(node):
            edge = self.graph.get_edge_data(pred, node, {})
            if edge.get("edge_type") == "imports" and file_stem in edge.get("imported_names", []):
                importers.append(str(pred))
        return importers

    def _identifiers_of(self, paths: list[str]) -> frozenset[bytes] | None:
        """Every identifier *paths* write, or ``None`` when one is unread or reads names it never writes."""
        tokens: set[bytes] = set()
        for path in paths:
            blob = self.ctx._source_map.get(path)
            if blob is None or _COMPUTED_ATTRIBUTE_RE.search(blob):
                return None
            tokens |= words(blob, path).names
        return frozenset(tokens)

    def _is_export_candidate(
        self, file_ctx: _ExportFile, sym: dict, dynamic_patterns: tuple[str, ...]
    ) -> bool:
        """Whether a public symbol is the kind of thing the pass may report."""
        if not self._is_importable_by_name(file_ctx, sym):
            return False
        return not self._used_without_an_edge(file_ctx, sym, dynamic_patterns)

    def _is_importable_by_name(self, file_ctx: _ExportFile, sym: dict) -> bool:
        """False for symbols no importer can name: members, intrinsics, declarations."""
        node = file_ctx.node
        sym_name = sym.get("name", "")
        # Members are reached through their container, never imported by name.
        if sym.get("kind") in _non_importable_kinds(sym.get("language", "unknown")):
            return False
        # Types in a ``namespace JSX`` file are used implicitly by JSX expressions.
        if (
            sym.get("kind") in ("interface", "type_alias")
            and str(node) in self.ctx._jsx_namespace_files
        ):
            return False
        if sym_name.startswith("__") and sym_name.endswith("__"):
            return False
        if sym_name in _ENTRY_POINT_SYMBOL_NAMES:
            return False
        # VS Code calls ``activate``/``deactivate`` on the extension module.
        if sym_name in ("activate", "deactivate") and Path(str(node)).stem == "extension":
            return False
        if _is_compiler_invoked(sym, sym_name):
            return False
        # A COM interface method the runtime calls through the vtable.
        if is_com_method_implementation(sym.get("signature"), sym.get("language")):
            return False
        if _is_declaration_only(sym):
            return False
        # A generator's output (a Lombok builder, a MapStruct ``Impl``): no
        # source declares it, so there is nothing to delete.
        if sym.get("is_synthesized"):
            return False
        # Dotted names are namespace path fragments, not exports.
        if "." in sym_name:
            return False
        # A def nested in another function's body cannot be imported.
        sym_start = sym.get("start_line", 0)
        return not any(
            start < sym_start < end
            for start, end in file_ctx.enclosing_ranges
            if (start, end) != (sym_start, sym.get("end_line", 0))
        )

    def _used_without_an_edge(
        self, file_ctx: _ExportFile, sym: dict, dynamic_patterns: tuple[str, ...]
    ) -> bool:
        """Uses the graph cannot carry: framework registration, dynamic names, local refs."""
        node_data = file_ctx.node_data
        sym_name = sym.get("name", "")
        decorators = sym.get("decorators", [])

        meta = self.ctx._framework_meta_annotations(sym.get("file_path", ""))
        if _is_framework_registered(decorators, meta) or is_named_bean(sym):
            return True
        # A ``global`` nested Apex class is reached by subscribers and
        # ``Type.forName``, an Apex interface method through its interface.
        if self.ctx._apex().reached_by_runtime(sym):
            return True
        if _declared_deliberately_unused(decorators):
            return True

        if self.ctx._name_matches_dynamic(sym_name, dynamic_patterns):
            return True

        if _nested_class_used(node_data, sym, lambda: self._imported_packages(file_ctx.node)):
            return True

        # TS/JS: type names referenced in type positions of the same file.
        local_type_uses = node_data.get("local_type_uses")
        if local_type_uses and sym_name in local_type_uses:
            return True

        # Python: same-module references in non-call positions (callables passed
        # as values, annotations, decorators), see ``ingestion/python_local_refs.py``.
        local_refs = node_data.get("local_refs")
        return bool(local_refs and sym_name in local_refs)

    def _framework_holds(self, file_ctx: _ExportFile, sym_id: str, sym: dict) -> bool:
        """Whether a framework holds this type: it declares a method the framework
        dispatches to, or sits in a type that registers its nested types."""
        if sym.get("kind") == "class" and any(
            data.get("edge_type") == "has_method" and is_framework_handler(self.graph.nodes[member])
            for _, member, data in self.graph.out_edges(sym_id, data=True)
        ):
            return True
        parent = sym.get("parent_name")
        return bool(parent) and any(
            other.get("name") == parent
            and not JVM_NESTED_TYPE_REGISTRARS.isdisjoint(annotation_names(other))
            for _, other in file_ctx.symbol_pairs
        )

    def _imported_packages(self, node: Any) -> frozenset[str]:
        """Top-level packages *node* imports, from its ``external:`` edges."""
        prefix = "external:"
        return frozenset(
            str(target)[len(prefix) :].split(".", 1)[0]
            for target in self.graph.successors(node)
            if str(target).startswith(prefix)
        )

    def _export_use_evidence(
        self, file_ctx: _ExportFile, sym_id: str, sym: dict
    ) -> tuple[bool, tuple[str, str] | None]:
        """``(rescued, unsatisfied_guard)`` from importers and symbol-level edges.

        A symbol with importers is rescued unless every import renders it
        behind a JSX prop guard nobody supplies; that guard is returned so the
        finding can say so.
        """
        node = file_ctx.node
        sym_name = sym.get("name", "")
        # ``export { local as alias }`` publishes the symbol under the
        # alias; importers carry the alias in ``imported_names``.
        export_alias = self.ctx._ts_export_aliases.get(str(node), {}).get(sym_name)
        # A Pascal ``uses`` brings in the whole interface, so its ``*`` names
        # no symbol: a use is a call, type or name edge, or the name written in
        # an importer (``pascal_name_uses``).
        wildcard_rescues = file_ctx.node_data.get("language") != "pascal"
        has_importers = any(
            sym_name in imported_names
            or ("*" in imported_names and wildcard_rescues)
            or (export_alias is not None and export_alias in imported_names)
            for imported_names in (
                self.graph[pred][node].get("imported_names", [])
                for pred in self.graph.predecessors(node)
            )
        ) or self._a_component_imports_it_as_default(node, sym_name)

        unsatisfied_guard: tuple[str, str] | None = None
        if has_importers:
            if file_ctx.node_data.get("language", "") in ("typescript", "javascript"):
                unsatisfied_guard = self.ctx._get_unsatisfied_prop_guard(sym_id, sym_name)
            if unsatisfied_guard is None:
                return True, None

        # Namespace-import rescue: see ``_namespace_importers``. A public
        # symbol in a file pulled by module name is the dispatch target of
        # ``<modname>.<attr>(...)`` when an importer writes its name. One no
        # importer writes falls through to the repository-wide name checks,
        # which clamp it if any other file names it.
        if unsatisfied_guard is None and _namespace_rescues(file_ctx, sym_name):
            return True, None

        # Any symbol-level use edge counts even when ``imported_names`` missed
        # it; a use of one overload uses the set.
        if unsatisfied_guard is None and self._used_beyond_own_reads(sym_id, sym):
            return True, None

        if self._member_is_used(sym_id, sym.get("language")) or self._type_is_used(
            sym_id, sym, str(file_ctx.node)
        ):
            return True, None
        return False, unsatisfied_guard

    def _a_component_imports_it_as_default(self, node: Any, sym_name: str) -> bool:
        """Whether *sym_name* is the default export of *node* and a Vue, Svelte or Astro
        file imports that.

        It does so under a name of its own, and its script leaves no reference to the
        symbol, as a TypeScript module's does.
        """
        published = getattr(self.ctx._parsed_files.get(str(node)), "export_aliases", None) or {}
        if published.get("default") != sym_name:
            return False
        for pred in self.graph.predecessors(node):
            if self.graph.nodes[pred].get("language") not in _SFC_LANGUAGES:
                continue
            names = self.graph[pred][node].get("imported_names", ())
            parsed = self.ctx._parsed_files.get(str(pred))
            if any(
                binding.exported_name == "default" and binding.local_name in names
                for imported in getattr(parsed, "imports", ())
                if imported.resolved_file in (None, str(node))
                for binding in imported.bindings
            ):
                return True
        return False

    def _make_unused_export_finding(
        self,
        file_ctx: _ExportFile,
        sym: dict,
        unsatisfied_guard: tuple[str, str] | None,
    ) -> DeadCodeFindingData:
        node = file_ctx.node
        sym_name = sym.get("name", "")
        finding = DeadCodeFindingData(
            kind=DeadCodeKind.UNUSED_EXPORT,
            file_path=str(node),
            symbol_name=sym_name,
            symbol_kind=sym.get("kind"),
            confidence=1.0,
            reason=no_importers(sym_name),
            evidence=[],
            safe_to_delete=True,
            risk_factors=list(path_risk_factors(str(node))),
            **_symbol_span(sym),
            **self.ctx._git_fields(str(node)),
        )
        if unsatisfied_guard:
            guard_prop, caller_name = unsatisfied_guard
            finding.reason = f"Public symbol '{sym_name}' is rendered behind prop guard '{guard_prop}' which is never supplied"
            finding.evidence.append(
                f"Prop '{guard_prop}' is missing across all call sites of '{caller_name}'"
            )
            finding.doubt(
                Doubt.PROP_GUARD, "The prop may be passed in a way the source does not spell out"
            )
        else:
            finding.evidence.append(f"No file imports symbol '{sym_name}' from {Path(node).name}")
            self._doubt_unused_export(finding, file_ctx, sym)
        return finding

    @staticmethod
    def _import_absence_is_evidence(file_ctx: _ExportFile, sym: dict) -> bool:
        """Whether a use of *sym* would have shown up as an importer naming it.

        Not when no importer names this file's symbols; not where the
        preprocessor reaches a symbol through macros, typedef aliases and token
        pasting; not for a C# extension holder or a VB.NET Module.
        """
        return (
            file_ctx.importers_name_symbols
            and sym.get("language") not in _PREPROCESSED_LANGUAGES
            and sym.get("name") not in file_ctx.extension_containers
        )

    def _declares_extension_method(self, sym_id: str) -> bool:
        """Whether this container declares a C# extension method (``this T x``)."""
        return any(
            data.get("edge_type") == "has_method"
            and "(this " in (self.graph.nodes[method_id].get("signature") or "")
            for _, method_id, data in self.graph.out_edges(sym_id, data=True)
        )

    def _doubt_unused_export(
        self, finding: DeadCodeFindingData, file_ctx: _ExportFile, sym: dict
    ) -> None:
        """Raise each doubt about an export no importer reaches."""
        node = file_ctx.node
        sym_name = sym.get("name", "")
        if _is_symbol_deprecated(sym_name, sym.get("decorators") or []):
            finding.doubt(
                Doubt.DEPRECATED, "Its name or a mark on it says it is kept for older callers"
            )
        if not self._import_absence_is_evidence(file_ctx, sym):
            finding.doubt(
                Doubt.UNPROVEN_ABSENCE,
                "A use of it need not show as an import that names it"
                if file_ctx.importers_name_symbols
                else "No import names any symbol of its file, so its missing name says little",
            )

        if sym.get("kind") == "interface" and not self._file_has_implementors(node):
            finding.doubt(
                Doubt.NO_IMPLEMENTOR,
                "No class in the repository is seen to implement it, so one may be out of sight",
            )

        if is_contract_method(
            sym_name,
            sym.get("kind"),
            sym.get("language", "unknown"),
            modifiers=sym.get("modifiers"),
        ):
            finding.doubt(
                Doubt.CONTRACT_METHOD, "Its name is part of a contract a runtime calls by itself"
            )

        language = sym.get("language")
        if language in _WEAK_RESOLVER_LANGUAGES:
            finding.doubt(
                Doubt.WEAK_LANGUAGE,
                f"Some {language} references resolve to no declaration, "
                "so having no importer is weak evidence",
            )

        if finding.risk_factors:
            finding.doubt(Doubt.RUNTIME_PATH, risk_evidence(finding.risk_factors))

        if self.ctx._in_dynamic_package(str(node)):
            finding.doubt(
                Doubt.RUNTIME_FOLDER,
                "Package uses dynamic imports or runtime-resolved edges, "
                "so the absence of a static reference does not establish disuse",
            )

    def _file_has_implementors(self, file_node: Any) -> bool:
        """Whether an implements/extends edge lands on *file_node* or a symbol it defines.

        Implementor resolution varies by language, so an interface with none
        observed is capped as missing signal rather than read as dead.
        """
        implementor_edges = ("implements", "method_implements", "extends")
        # File-level incoming edges (XAML bindings, framework edges)
        for pred in self.graph.predecessors(file_node):
            if self.graph[pred][file_node].get("edge_type") in implementor_edges:
                return True
        # Interfaces usually receive ``implements`` on the type symbol.
        for succ in self.graph.successors(file_node):
            succ_data = self.graph.nodes.get(succ, {})
            if succ_data.get("node_type") != "symbol":
                continue
            for pred in self.graph.predecessors(succ):
                if self.graph[pred][succ].get("edge_type") in implementor_edges:
                    return True
        return False


def _namespace_rescues(file_ctx: _ExportFile, sym_name: str) -> bool:
    """Whether a namespace importer may reach *sym_name* as ``mod.<attr>``.

    A name the identifier scan cannot see (too short, non-ASCII) is never read
    as absent: it keeps the rescue.
    """
    if not file_ctx.imported_as_namespace:
        return False
    tokens = file_ctx.namespace_tokens
    token = searchable_token(sym_name, path=str(file_ctx.node))
    return tokens is None or not token or token in tokens
