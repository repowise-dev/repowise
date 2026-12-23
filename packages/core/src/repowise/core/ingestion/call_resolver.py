"""Scope-aware call resolution for the symbol-level dependency graph.

Resolves CallSite objects (extracted from AST) to concrete symbol node IDs
in the graph, producing CALLS edges with confidence scores.

Python lexical-function lookup precedes the headline tiers below. Names bound
by local scopes can refuse broader lookup rather than falling through to a
same-named symbol elsewhere.

Headline resolution tiers (checked in order, first match wins):

    Tier 1 — Same-file exact match (confidence 0.95)
        The call target matches a symbol defined in the same file.

    Tier 2 — Import-scoped match (confidence 0.90)
        The call target matches a symbol in a file that the caller imports,
        optionally scoped by the specific imported names.

    Tier 3 — Global unique match (confidence 0.50)
        The call target matches exactly one symbol across the entire codebase.
        Only fires when the match is unambiguous to avoid false edges.

Each resolved call produces a (source_id, target_id, confidence, origin) tuple
that the GraphBuilder converts into a CALLS edge. The tiers above are the
headline three; ``ResolutionOrigin`` in ``models`` is the full set, one name
per strategy, and it is what the edge carries.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import structlog

# Moved helpers stay importable from here.
from ..code_origin import path_origin
from .call_barrel_forwarding import (  # noqa: F401
    BarrelForwardingMixin,
    _flattened_wildcard_source,
    _renames_on_the_way,
)
from .call_cobol import CobolCallsMixin
from .call_cpp_class_scope import CppClassScopeMixin
from .call_cpp_constructions import CppConstructionMixin
from .call_cpp_overloads import CppOverloadTypesMixin
from .call_external import ExternalCallsMixin
from .call_go_build_variants import GoBuildVariantsMixin
from .call_inheritance import (  # noqa: F401
    _EXTERNAL_PREFIX,
    _MAX_ANCESTOR_EXPAND_DEPTH,
    InheritanceMixin,
    _c3_merge,
    _extract_class_id,
    _is_super_call,
)
from .call_java_scope import JavaClassScopeMixin, _FileTypes

# Re-exported: the strategy table is asserted on through this module.
from .call_language_strategies import _LANGUAGE_CALL_STRATEGIES as _LANGUAGE_CALL_STRATEGIES
from .call_language_strategies import LanguageStrategiesMixin
from .call_overload_selection import (  # noqa: F401
    _JAVA_BOXES,
    _JAVA_FINAL_PARAMETERS,
    _JAVA_JUDGED_PARAMETERS,
    _JAVA_LITERAL_LEVELS,
    _JAVA_PRIMITIVES,
    _JAVA_UNBOXED,
    _JAVA_WIDENING,
    _UNJUDGED_LEVEL,
    C_LINKAGE_LANGUAGES,
    OverloadSelectionMixin,
    _argument_fit,
    _ArgumentTypes,
    _array_fit,
    _closest_fit,
    _could_recurse,
    _java_method_refusing,
    _kotlin_function_refusing,
    _overload_phase,
    _parameter_at,
    _parameter_taking,
    _reference_fit,
    _takes,
    _unboxed_fit,
    _untyped_agree,
)
from .call_receiver_typing import (
    _FUNCTION_KINDS,
    _SOURCE_CACHE_FILES,
    _TYPE_KINDS,
    ReceiverTypingMixin,
    _Scope,
    _store_capped,
)
from .call_receiver_typing.python import _CLS_REBOUND
from .call_rust_paths import RustPathCallsMixin
from .decorator_names import decorator_base, is_property_accessor, property_mutator_role
from .external_calls import ExternalCallSite
from .lang_helpers.anonymous_classes import is_anonymous_member
from .lang_helpers.java_text_bodies import TextBody
from .lang_helpers.python import is_local_definition, parameter_names
from .language_data import (
    get_builtin_methods,
    get_builtin_types,
    get_external_receiver_types,
    get_external_return_types,
)
from .languages.receiver_types import _is_java_array, external_type_name, holds_function
from .models import (
    TS_JS_LANGUAGES,
    CallReceiver,
    CallSite,
    Import,
    NamedBinding,
    ParsedFile,
    Symbol,
    symbol_id_language,
)
from .resolved_call import ResolvedCall
from .resolvers.cpp import _HEADER_EXTS, _SOURCE_TU_EXTS
from .resolvers.jvm_workspace import classify_jvm_import
from .return_types import (
    declared_return_type,
    normalize_return_type,
    signature_parameter_count,
)
from .symbol_identity import (
    id_segment_name,
    module_symbol_id,
    outer_scope,
    same_parameters,
    symbols_by_id,
)
from .type_names import (
    bare_type_name,
    builtin_type_spelling,
    csharp_extension_receiver,
    is_csharp_extension,
    is_resolvable_type_name,
    strip_type_arguments,
)

log = structlog.get_logger(__name__)

# Languages with an implicit method receiver, where a bare ``foo()`` binds to
# the caller's instance. Go, Python, PHP and JS/TS spell the receiver out, so a
# bare call there is a free function and this tier would resolve it wrongly.
_IMPLICIT_RECEIVER_LANGUAGES = frozenset({"java", "csharp", "cpp", "kotlin", "apex", "pascal"})

# JS/TS (and the single-file components parsed as TypeScript): a member is only
# reachable as ``this.foo()`` or ``obj.foo()``, so a bare ``foo()`` inside a
# class method never means a member of that class, whatever the file declares.
_BARE_CALL_SKIPS_MEMBERS_LANGUAGES = TS_JS_LANGUAGES

# Python, Go and Rust share the shape: a bare ``foo()`` inside a method never
# means a member either (Python needs ``self.``, Go needs a receiver, Rust
# needs ``Self::`` or ``self.``), so a top-level symbol of the name beats a
# same-named member. Unlike the JS/TS set, this is top-level-*first*, not
# top-level-only: a name with no top-level hit still falls back to the flat
# table, because a class-scoped binding (notably a Python class-body alias,
# which the symbol query excludes from top-level indexing) is the only
# candidate there, and dropping it would lose the edge entirely.
_BARE_CALL_TOP_LEVEL_FIRST_LANGUAGES = frozenset({"python", "go", "rust"})

# Languages where a call the caller's own class cannot answer is looked for on
# its ancestors, for an explicit ``self``/``this`` receiver and an implicit one.
#
# C++ is absent because its heritage binds a qualified external parent to a
# same-named local type, putting unrelated siblings in one hierarchy.
#
# C# is present: the tier answers with a name's overload set, and
# ``resolve_file`` narrows it to the member the argument count names.
_INHERITED_LANGUAGES = frozenset(
    {"java", "kotlin", "python", "typescript", "swift", "csharp", "apex", "pascal"}
)

# ``TFooHelper = class helper(TBaseHelper) for TFoo``: the helper and the type it extends.
_PASCAL_HELPER = re.compile(
    r"\b([A-Za-z_]\w*)\s*=\s*(?:class|record)\s+helper\b(?:\s*\([^)]*\))?\s+for\s+"
    r"([A-Za-z_][\w.]*)",
    re.IGNORECASE,
)

# ``Name<T, TProperty>(``: a C# generic method's own type-parameter list.
_CSHARP_METHOD_TYPE_PARAMETERS = r"\b{name}\s*<(?P<params>[^<>()]*)>\s*\("

# VB.NET's own-instance receivers, lowercased: the language is case-insensitive.
_VBNET_SELF_RECEIVERS = frozenset({"me", "myclass"})
# ``def m(cls, ...)``: a Python method whose first parameter is ``cls``.
_PY_CLS_FIRST_PARAM = re.compile(r"\s*(?:async\s+)?def\s+\w+\s*(?:\[[^\]]*\])?\s*\(\s*cls\s*[,:)]")
# Where a metaclass's ``cls`` is the metaclass itself, not a class it makes.
_PY_METACLASS_OWN_CLS = frozenset({"__new__", "__prepare__"})
# One base naming a metaclass: ``type``, ``abc.ABCMeta``, ``EnumMeta``.
_PY_METACLASS_BASE = re.compile(r"(?:[\w.]*\.)?(?:type|\w*Meta(?:class)?)(?:\[.*)?")
# A class header's base list: ``class M[T](...)``.
_PY_CLASS_BASES = re.compile(r"\s*class\s+\w+\s*(?:\[[^\]]*\])?\s*\(([^)]*)\)")

# Languages where a bare name is scoped lexically: it can only mean the
# caller's own module, an explicit ``import`` or ``open``, or the prelude, so
# repo-wide uniqueness is no evidence and only wildcard imports may merge names.
# An Apex bare name is never another class's method, however unique.
_LEXICAL_BARE_NAME_LANGUAGES = frozenset({"elixir", "fsharp", "apex"})

# Origins shipped code never calls into: a production caller's repo-wide name
# match landing in one of these is a namesake, not the callee.
_NOT_CALLED_BY_SHIPPED_CODE = frozenset({"test", "tooling", "docs_example"})

# Languages whose imports name what they bring into scope, so only wildcard
# imports may merge an imported file's names: ``use a::{B, C}`` binds B and C,
# never the rest of ``a``. Rust is not lexical above: its receiver-less call
# sites are mostly chained method calls, which repo-wide uniqueness still serves.
_NAMED_IMPORT_SCOPE_LANGUAGES = _LEXICAL_BARE_NAME_LANGUAGES | {"rust"}

# Languages whose module-alias binding always names a module, so a call through
# it reaches only top-level declarations. C# is absent because ``using A = N.T;``
# may alias a type, whose members it does reach. C, C++ and Ruby are absent
# because their "alias" is an included file's stem, which a call can only match
# by coinciding with a variable's name.
_MODULE_ONLY_ALIAS_LANGUAGES = TS_JS_LANGUAGES | {"python", "dart", "go", "rust", "swift"}

# The sentinel an import that binds a whole module's public names carries.
_WILDCARD_IMPORTED_NAMES = ["*"]


# Kinds that can never be the callee of a call, so no resolution tier offers
# a data member or a module as a function.
#
# Deliberately NOT the complement of ``_FUNCTION_KINDS``: a ``class`` is a
# constructor, a ``variable`` may be a rust tuple enum variant or a typescript
# const holding a function, and a ``type_alias`` is a Go conversion.
# ``property`` is the only kind that means "data member" and nothing else (every
# other language spells its fields ``variable``, indistinguishable by kind), and
# ``module`` is a module or namespace declaration, never directly callable.
_NON_CALLABLE_KINDS = frozenset({"property", "module"})
# Languages whose ``variable`` is always a property (`val`/`var`/`let`): a data
# member. Calling one invokes the value it holds, which is not this symbol.
_PROPERTY_VARIABLE_LANGUAGES = frozenset({"kotlin", "swift"})
# Languages whose ``variable`` symbols are class/struct data members (fields,
# properties, events, enum members) rather than callable free functions. A C#
# member typed as a delegate holds a function, per ``_holds_function``.
_DATA_MEMBER_VARIABLE_LANGUAGES = frozenset({"csharp", "pascal", "vbnet"})


# Kotlin's call operator: ``f(x)`` on a value is ``f.invoke(x)`` when its type
# declares an ``operator fun invoke``.
_INVOKE_OPERATOR = "invoke"
_OPERATOR_MODIFIER = "operator"


def _imports_a_library(imp: Import) -> bool:
    """Does *imp* name a JVM library namespace the repository does not hold?"""
    if classify_jvm_import(imp.module_path, kotlin=True) is None:
        return False
    return not imp.resolved_file or imp.resolved_file.startswith(_EXTERNAL_PREFIX)


def _guessed(hit: ResolvedCall | None) -> ResolvedCall | None:
    """*hit* read through an import another function makes: a guess, not a binding."""
    if hit is None:
        return None
    return ResolvedCall(hit.caller_id, hit.callee_id, 0.50, hit.line, "import_elsewhere")


def _is_kotlin_alias(sym: Symbol | None) -> bool:
    return sym is not None and sym.kind == "type_alias" and sym.language == "kotlin"


def _is_data_member(sym: Symbol) -> bool:
    if sym.kind in _NON_CALLABLE_KINDS:
        return True
    if sym.kind == "variable":
        return (
            sym.language in _PROPERTY_VARIABLE_LANGUAGES
            or sym.language in _DATA_MEMBER_VARIABLE_LANGUAGES
        )
    return False


# A Rust ``impl`` or Swift ``extension`` block is named for the type it adds
# members to and declares nothing itself, so no bare name means it: ``Text(..)``
# constructs SwiftUI's ``Text``, not the repo's ``extension Text``. Kept out of
# the bare-name indices; its members still resolve through the method index.
_EXTENSION_KINDS = frozenset({"impl"})

# Languages admitted to the full return-type chain lane; each is admitted
# explicitly, once measured.
PRODUCTION_RETURN_TYPE_CHAIN_LANGUAGES: frozenset[str] = frozenset(
    {"apex", "cpp", "csharp", "dart", "go", "java", "kotlin", "python", "rust", "typescript"}
)

# Chain languages that type the inner call by the identity of the type it
# returns (``_returned_type_id``); the rest read its type name.
_RETURNED_TYPE_ID_LANGUAGES = frozenset({"dart", "go", "kotlin", "python", "rust"})

# Chain lanes that need a file or import/re-export identity for the head type:
# a repository-global simple type name is not a language binding.
# Links of one chain typed at once; a longer chain stops there rather than exhaust the stack.
_CHAIN_DEPTH = 32

_BOUND_CHAIN_LANGUAGES = frozenset({"java", "csharp", "typescript", "go", "apex"})


def _overload_return_types(
    parsed_files: dict[str, ParsedFile],
) -> dict[tuple[str, str | None, str | None, str, int | None], set[str]]:
    """``{(path, parent, extension receiver, name, parameter count): normalised return types}``."""
    found: dict[tuple[str, str | None, str | None, str, int | None], set[str]] = defaultdict(set)
    for path, parsed in parsed_files.items():
        for symbol in parsed.symbols:
            raw_return = declared_return_type(symbol.signature or "")
            normalized = normalize_return_type(raw_return, symbol.language) if raw_return else None
            if normalized is None:
                continue
            if symbol.language == "java" and raw_return.endswith("[]"):
                normalized += "[]"  # ``Item[] pick(String)`` is no ``Item pick(int)``
            key = (
                path,
                symbol.parent_name,
                symbol.extension_receiver,
                symbol.name,
                signature_parameter_count(symbol.signature or ""),
            )
            found[key].add(normalized)
    return found


def _admitted_cpp_chain(type_name: str, method_name: str) -> bool:
    return type_name == "future" and method_name == "get"


def _has_internal_linkage(path: str, sym: Symbol) -> bool:
    """Is *sym* a C/C++ free symbol only its own translation unit can name?

    The parser records ``static`` and anonymous-namespace linkage as
    ``private``. A header's copy is compiled into every file that includes it,
    so only a source file keeps the symbol to itself.
    """
    return (
        sym.language in C_LINKAGE_LANGUAGES
        and sym.parent_name is None
        and sym.visibility == "private"
        and path.lower().endswith(_SOURCE_TU_EXTS)
    )


# (parent, name) -> [(file, index id, symbol)], and [(file, symbol, index id)].
_Definitions = dict[tuple[str | None, str], list[tuple[str, str, Symbol]]]
_Declarations = list[tuple[str, Symbol, str]]


def _same_translation_unit(decl_file: str, def_file: str) -> bool:
    """Are these two paths the same C++ translation unit?

    Compared on the base name, because a public header rarely sits beside its
    implementation (``include/pkg/thing.h`` against ``src/thing.cc``). The
    include relation would be the better test, but a C++ include binds to the
    path as written and usually is not a file key.
    """
    return decl_file == def_file or PurePosixPath(decl_file).stem == PurePosixPath(def_file).stem


def _generator_template(path: str, parsed_files: Mapping[str, object]) -> bool:
    """Is *path* a ``name.in.cc`` a generator writes ``name.cc`` from, with that file present?

    The template is never compiled: the generated file holds the definitions.
    """
    file = PurePosixPath(path)
    stem = PurePosixPath(file.stem)
    return stem.suffix == ".in" and str(file.with_name(stem.stem + file.suffix)) in parsed_files


def is_cpp_header(path: str, language: str | None) -> bool:
    """Is *path* a C/C++ header, compiled only inside the translation units that include it?"""
    return language in C_LINKAGE_LANGUAGES and path.lower().endswith(_HEADER_EXTS)


# A header's context is read off at most this many of its units, spread evenly
# over them in path order. Ceiling: a widely included header's shared reach is
# taken from the sample, since intersecting every unit's closure for every
# header grows with units times headers squared.
_CONTEXT_UNITS = 16


def is_test_code(path: str, parsed: ParsedFile | None) -> bool:
    """Is *path* test code, by its origin or as the traverser read it?"""
    return path_origin(path) == "test" or bool(parsed and parsed.file_info.is_test)


def including_units(
    header: str, includers: Mapping[str, Iterable[str]], is_test: Callable[[str], bool]
) -> list[str]:
    """The C/C++ translation units a header's context is read from, in path order.

    Units that include *header* directly or through other headers, sampled to
    ``_CONTEXT_UNITS``. Test code is left out, and so is what reaches the
    header only through it: a test's includes are no context production code
    is compiled in.
    """
    units: set[str] = set()
    seen, pending = {header}, [header]
    while pending:
        for includer in includers.get(pending.pop(), ()):
            if includer in seen:
                continue
            seen.add(includer)
            lowered = includer.lower()
            if is_test(includer) or not lowered.endswith(_HEADER_EXTS + _SOURCE_TU_EXTS):
                continue
            if lowered.endswith(_HEADER_EXTS):
                pending.append(includer)
            else:
                units.add(includer)
    ordered = sorted(units)
    step = max(len(ordered) / _CONTEXT_UNITS, 1)
    return [ordered[int(i * step)] for i in range(min(len(ordered), _CONTEXT_UNITS))]


class CallResolver(
    CobolCallsMixin,
    LanguageStrategiesMixin,
    GoBuildVariantsMixin,
    ReceiverTypingMixin,
    OverloadSelectionMixin,
    CppOverloadTypesMixin,
    BarrelForwardingMixin,
    InheritanceMixin,
    CppClassScopeMixin,
    CppConstructionMixin,
    JavaClassScopeMixin,
    RustPathCallsMixin,
    ExternalCallsMixin,
):
    """Resolve raw CallSites to symbol-level edges.

    Constructed once per ``GraphBuilder.build()`` call with the full set of
    parsed files and import edges, then driven one file at a time.

    ``resolve_file()`` is **not** safe to call concurrently. Several lazy
    caches are filled during resolution, and the capped ones evict wholesale.
    Every cached value is a pure function of state fixed at construction, so a
    race would cost recomputation rather than a wrong answer, but the eviction
    makes concurrent use pointless as well as unsupported.
    """

    def __init__(
        self,
        parsed_files: dict[str, ParsedFile],
        import_targets: dict[str, set[str]],
        *,
        repo_path: str | None = None,
        import_maps: Any | None = None,
        heritage_parents: dict[str, set[str]] | None = None,
        return_type_chain_languages: frozenset[str] | None = None,
        partial_fragments: dict[tuple[str, str], tuple[str, ...]] | None = None,
        csharp_project_usings: dict[str, frozenset[str]] | None = None,
        dotnet_index: Any | None = None,
        cpp_index: Any | None = None,
        rails_index: Any | None = None,
        jvm_index: Any | None = None,
        source_map: dict[str, bytes] | None = None,
    ) -> None:
        # {repo path: bytes} of the revision under analysis, when it is not the
        # working tree; a file it lacks is read from disk.
        self._source_map = source_map
        # Calls whose package-call check raised (see ``resolve_file``).
        self.external_call_failures = 0
        # {type symbol id: parent type symbol ids}, from the caller's already
        # resolved heritage. Absent when the resolver is built standalone, in
        # which case the inherited tier simply never fires.
        self._heritage_parents: dict[str, set[str]] = heritage_parents or {}
        # {(file, partial type name): files declaring a fragment of it}, from
        # the builder's C#/VB.NET partial pass. Empty in every other language.
        self._partial_fragments = partial_fragments or {}
        # {C# file: the namespaces its project's global usings and MSBuild
        # ``<Using>`` items bring in}, from the builder's .NET project index.
        self._csharp_project_usings = csharp_project_usings or {}
        # The builder's ``DotNetProjectIndex``; without one no C# name is
        # bound to a type outside the repo (``CSharpTypeVisibility``).
        self._dotnet_index = dotnet_index
        self._return_type_chain_languages = (
            PRODUCTION_RETURN_TYPE_CHAIN_LANGUAGES
            if return_type_chain_languages is None
            else return_type_chain_languages
        )
        self._ancestors: dict[str, tuple[str, ...]] = {}
        # Java: each file's type bodies, read off its symbols and off its text, and each
        # type's ancestors, resolved ones and all that an unresolved name leaves possible.
        self._java_types: dict[str, _FileTypes] = {}
        self._java_text_bodies: dict[str, list[TextBody]] = {}
        self._java_ancestor_ids: dict[str, tuple[str, ...]] = {}
        self._java_possible: dict[str, frozenset[str]] = {}
        # C++: {file: files its includes reach}, {class id: template parameter names}.
        self._cpp_include_closures: dict[str, frozenset[str]] = {}
        # The same for headers, with what every unit including them reaches.
        self._cpp_context_closures: dict[str, frozenset[str]] = {}
        self._cpp_includer_map: dict[str, list[str]] | None = None
        self._cpp_included_aliases: dict[tuple[str, str, bool], tuple[str, str] | None] = {}
        self._cpp_namespace_directives: dict[tuple[str, frozenset[str]], bool] = {}
        self._cpp_template_names: dict[str, frozenset[str]] = {}
        self._cpp_namespace_blocks: dict[str, dict[str, tuple[tuple[int, int], ...]]] = {}
        self._cpp_file_namespaces: dict[str, list[tuple[int, int, str]]] = {}
        self._cpp_va_lists: dict[tuple[str, str], frozenset[str]] = {}
        # {C++ type alias id: whether it names a repository class}, {file: ids in function bodies}.
        self._cpp_alias_classes: dict[str, bool] = {}
        self._cpp_function_local_ids: dict[str, frozenset[str]] = {}
        # {C++ class or constructor scope: (constructor id, admitted count range) pairs}.
        self._cpp_constructors: dict[
            str, tuple[tuple[str, tuple[int, int | None] | None], ...]
        ] = {}
        self._cpp_file_constructors: dict[str, dict[str, list[Symbol]]] = {}
        # C++ constructors no construction can run: deleted, or private to a class with no friend.
        self._cpp_deleted_constructors: set[str] = set()
        self._cpp_private_constructors: set[str] = set()
        # {member function name: the C++ classes declaring one}, built on first use.
        self._cpp_member_owners: dict[str, frozenset[str]] | None = None
        self._mros: dict[str, tuple[str, ...] | None] = {}
        # {type name: [(file, identity, arity)]}, filled by ``_declared_types_named``.
        self._declared_types: dict[str, list[tuple[str, tuple[str, ...], int]]] = {}
        # Per-file symbol index: {file_path: {symbol_name: symbol_id}}
        self._file_symbols: dict[str, dict[str, str]] = {}
        # The same, top-level symbols only: what a module alias can reach.
        self._file_top_level: dict[str, dict[str, str]] = {}

        # Per-file method index: {file_path: {(class_name, method_name): symbol_id}}
        self._file_methods: dict[str, dict[tuple[str, str], str]] = {}

        # Global method index: {(class_name, method_name): [(file_path, symbol_id)]}
        # in file-insertion order — replaces the trait-dispatch scan over
        # every file's method dict with one short-list lookup.
        self._global_methods: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)

        # C# extension methods and Kotlin extension functions, keyed on the
        # type they extend rather than on their holder: {(type, method):
        # (file_path, symbol_id)} and the
        # per-file view of the same. Held apart from the method index on
        # purpose — merging them would leak C# keys into the C++ and JVM tiers
        # that read ``_global_methods``, and would let an extension answer a
        # site the instance method the language dispatches to should own.
        self._extension_methods: dict[tuple[str, str], tuple[str, str]] = {}
        # {name: every C# extension method of that name}, built once on demand.
        self._csharp_extensions_by_name: dict[str, list[Symbol]] | None = None
        # {path: {folded helper name: extended type}} for Pascal helpers.
        self._pascal_helpers: dict[str, dict[str, str]] = {}
        self._file_extension_methods: dict[str, dict[tuple[str, str], str]] = {}
        self._dart_file_extension_methods: dict[str, dict[tuple[str, str], str]] = {}
        self._merged_import_extensions: dict[str, dict[tuple[str, str], str]] = {}

        # Global symbol index: {name: [symbol_ids]} — for Tier 3
        self._global_symbols: dict[str, list[str]] = defaultdict(list)
        # What a function defines is neither a module export nor a receiver method.
        self._python_nested: dict[tuple[str, str], str] = {}
        # The names of the methods among them, which no global index holds.
        self._python_local_methods: set[str] = set()

        # Overload sets whose members have their own ids. Every index above
        # holds a set by its representative, the first declared member, so the
        # tiers answer exactly as for one id and ``resolve_file`` narrows the
        # answer by argument count: {member id: representative} and
        # {representative: ((member id, (fewest, most) arguments), ...)}.
        self._overload_rep: dict[str, str] = {}
        self._overload_members: dict[str, tuple[tuple[str, tuple[int, int | None]], ...]] = {}

        # Representatives of sets with a member whose range is unknown; a count
        # cannot choose there, since that member may admit it too.
        self._unranged_overload_sets: set[str] = set()

        # Build variants (``f#cfg(unix)``, ``f#cfg(not(unix))``) are not chosen by
        # arguments: a call means every one, so an edge fans out to each.
        self._variant_siblings: dict[str, tuple[str, ...]] = {}
        # C++ const and non-const twins, each id mapped to the other.
        self._const_twins: dict[str, str] = {}
        self._symbols_by_id = symbols_by_id(
            symbol for parsed in parsed_files.values() for symbol in parsed.symbols
        )
        self._symbol_paths_by_id = {
            symbol.id: path for path, parsed in parsed_files.items() for symbol in parsed.symbols
        }
        # Ids two definitions answer to; a call landing on one proves no recursion.
        self._shared_ids = _shared_definition_ids(parsed_files)
        self._overload_return_types = _overload_return_types(parsed_files)
        self._known_type_names = frozenset(
            symbol.name for symbol in self._symbols_by_id.values() if symbol.kind in _TYPE_KINDS
        )
        self._folded_types: frozenset[str] | None = None
        # {C# type name: the type symbols declaring it}, then each name's shape.
        self._csharp_type_shapes: dict[str, set[str]] | None = None
        self._csharp_shape_answers: dict[str, str | None] = {}
        self._jvm_lambda_types: dict[str, bool] | None = None
        # Narrowed to C# for the extension index: the set above is a bare
        # cross-language name match, so a type of that name in any language
        # would admit an extension on the BCL type it shadows.
        self._csharp_type_names = frozenset(
            symbol.name
            for symbol in self._symbols_by_id.values()
            if symbol.kind in _TYPE_KINDS and symbol.language == "csharp"
        )
        # The same, spelled as extension keys are (``Box`1``).
        self._csharp_type_keys = frozenset(
            f"{symbol.name}`{symbol.type_parameter_count}"
            if symbol.type_parameter_count
            else symbol.name
            for symbol in self._symbols_by_id.values()
            if symbol.kind in _TYPE_KINDS and symbol.language == "csharp"
        )

        # Symbols in the index above that are data members, not callables
        # Held as an id set rather than a full id->kind map: it is the only
        # kind question asked of it and the set is small.
        self._non_callable_ids: set[str] = set()
        self._callable_ids: set[str] = set()
        # {Kotlin file: names it imports from a library namespace}
        self._library_names: dict[str, frozenset[str]] = {}
        # {file: its lines}, the files read most recently; see ``_lines_of``.
        self._file_lines: dict[str, list[str]] = {}
        # {Python def id: whether it sits under ``if TYPE_CHECKING:``}.
        self._type_checking_defs: dict[str, bool] = {}
        # C/C++ symbols with internal linkage; see ``_reachable_by_name``.
        self._tu_local_ids: set[str] = set()
        self._property_accessor_ids: set[str] = set()

        # C/C++ forward declaration → the definition it declares. Populated by
        # ``_build_indices``; ``_settle_callee`` applies it to every resolved
        # call so the edge lands on the body rather than the header line.
        self._decl_to_def: dict[str, str] = {}
        # {file: every file it includes, transitively}, filled on demand.
        self._include_closure: dict[str, set[str]] = {}
        # {C file: every file its written includes reach}; see ``_c_written_includes``.
        self._c_include_closure: dict[str, set[str]] = {}
        self._c_macro_files: dict[str, list[str]] | None = None

        # Plain-name alias → the real symbol it stands for (``s`` in
        # ``s = widget``), same-file only. Populated by ``_index_file``,
        # applied alongside ``_decl_to_def`` in ``_redirect_to_definition``
        # (#2791).
        self._alias_to_target: dict[str, str] = {}
        # Module-level aliases of a name the file imports (``s = attrs`` after
        # ``from ._make import attrs``), linked once barrel origins are known.
        self._imported_aliases: list[tuple[str, str, str]] = []

        # Import graph: {file_path: set of imported file paths}
        self._import_targets = import_targets

        # Shared import-name maps (built once per GraphBuilder.build() and
        # injected; standalone construction builds them locally).
        if import_maps is None:
            from .import_index import build_import_name_maps

            import_maps = build_import_name_maps(parsed_files)
        # Import name mapping: {file_path: {local_name: source_file}}
        self._import_names: dict[str, dict[str, str]] = import_maps.import_names
        # Full binding data: {file_path: {local_name: NamedBinding}}
        self._import_bindings: dict[str, dict[str, NamedBinding]] = import_maps.import_bindings
        # Module alias mapping: {file_path: {alias: source_file}}
        self._module_aliases: dict[str, dict[str, str]] = import_maps.module_aliases
        # Scope-aware reads of a name only function-body imports bind.
        self._import_maps = import_maps

        # Lazy per-file merged views of every imported file's symbol and
        # method tables, merged in sorted import order with first-wins so
        # shadowed names resolve deterministically.
        self._merged_import_symbols: dict[str, dict[str, str]] = {}
        self._merged_import_methods: dict[str, dict[tuple[str, str], str]] = {}

        self._init_receiver_typing_caches()
        self._repo_rebound_names: dict[str, frozenset[str]] = {}
        # {file: {(line, receiver, target): the call it is chained onto}}, and
        # the chain links being typed right now, which a cycle would revisit.
        self._chained_sites: dict[str, dict[tuple[int, str | None, str], CallReceiver]] = {}
        self._chain_links_in_flight: set[tuple[str, int, int, str | None, str]] = set()
        # Each chain link's resolved inner call, for the file being resolved: a
        # self-typed hop walks back down its chain, which would otherwise
        # re-resolve every lower link once per hop above it.
        self._chain_inner_resolved: dict[tuple[Any, ...], ResolvedCall | None] = {}
        self._chain_cycle_hits = 0
        # Answers keyed on (caller, name) for the file being resolved: one
        # function calls through the same receiver many times, and each answer
        # reads the whole caller body. Cleared per file, like the chain memo.
        self._site_memo: dict[tuple[str, str, str], Any] = {}
        self._cpp_source_bytes: dict[str, bytes] = {}
        self._cpp_handles: dict[str, bool] = {}
        self._cpp_written_arguments: dict[tuple[str, str, str], str | None] = {}
        self._unindexed_extensions: frozenset[str] | None = None

        # Barrel re-export origins: {barrel_file: {name: origin_file}}
        self._barrel_origins: dict[str, dict[str, str]] = defaultdict(dict)

        # Keep reference for cross-language checks in Tier 3
        self._parsed_files = parsed_files

        self._init_workspace_indexes(repo_path, jvm_index)
        if cpp_index is not None:
            # The C/C++ workspace index the build's warmup already made over
            # these files; without it one is built here on first use.
            self._cpp_index, self._cpp_index_built = cpp_index, True
        if rails_index is not None:
            # The Zeitwerk index the type-reference pass already built.
            self._rails_index, self._rails_index_built = rails_index, True

        self._build_indices(parsed_files)
        self._follow_barrel_exports()
        self._link_imported_aliases()
        # Only a call to one of these has its named arguments typed.
        self._overloaded_names = frozenset(self._symbols_by_id[m].name for m in self._overload_rep)

    def _collapse_declarations(self, sym_ids: list[str]) -> set[str]:
        """Fold each declaration onto the definition it was paired with.

        Two ids naming one symbol must not read as an ambiguity, and neither
        must the members of one overload set, which fold to its representative.
        """
        return {
            self._overload_rep.get(target, target)
            for target in (self._decl_to_def.get(sym_id, sym_id) for sym_id in sym_ids)
        }

    def _build_indices(self, parsed_files: dict[str, ParsedFile]) -> None:
        """Build symbol lookup indices from parsed file data.

        (Import-name maps are shared — see ``import_index.build_import_name_maps``.)
        """
        # (parent, name) → [(file, symbol_id, symbol)] over symbols that carry a
        # body, and the bodiless declarations waiting to be paired against them.
        # Both feed ``_link_declarations`` once every file has been indexed.
        definitions: _Definitions = defaultdict(list)
        declarations: _Declarations = []
        # (extended type, method) -> the symbols claiming it. Settled after the
        # loop, because ambiguity is judged repo-wide.
        extensions: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)

        for path, parsed in parsed_files.items():
            self._index_file(path, parsed, definitions, declarations, extensions)

        self._decl_to_def = self._link_declarations(declarations, definitions)
        self._pair_overload_members()
        self._index_extension_methods(extensions)

    def _index_file(
        self,
        path: str,
        parsed: ParsedFile,
        definitions: _Definitions,
        declarations: _Declarations,
        extensions: dict[tuple[str, str], set[tuple[str, str]]],
    ) -> None:
        """Index one file's symbols, collecting what is settled repo-wide later."""
        file_syms: dict[str, str] = {}
        top_level: dict[str, str] = {}
        file_methods: dict[tuple[str, str], str] = {}
        representatives = self._index_overload_sets(parsed)
        binding_counts = Counter(sym.name for sym in parsed.symbols if sym.parent_name is None)
        # (alias symbol id, the bare name it aliases) — resolved against
        # ``file_syms`` only once the whole file is indexed, so an alias
        # written above the name it aliases is not missed by source order.
        aliases: list[tuple[str, str, str | None]] = []

        for sym in parsed.symbols:
            # A property's setter or deleter runs on assignment or ``del``,
            # never on a call: its name answers with the getter.
            if property_mutator_role(sym.decorators) is not None:
                continue
            # An overload set is indexed once, under its representative.
            index_id = representatives.get(sym.id, sym.id)
            if self._index_python_nested(path, sym, index_id):
                # Lexical closures must stay out of the file, class and global indexes.
                continue
            decl_key = (sym.parent_name, sym.name)
            if sym.is_declaration:
                # A Go interface method spec is not a prototype: its body is
                # never defined, and the structural implementers that carry one
                # differ from the interface by name or package. Pairing on
                # ``(parent, name)`` would redirect the spec onto an unrelated
                # type's method, so it stays unlinked.
                if sym.language != "go":
                    declarations.append((path, sym, index_id))
            else:
                definitions[decl_key].append((path, index_id, sym))
            _index_bare_name(sym, index_id, file_syms, top_level)

            if sym.alias_of is not None and (binding_counts[sym.name] == 1 or "::alias@" in sym.id):
                aliases.append((sym.id, sym.alias_of, sym.parent_name))

            # Method index: (class_name, method_name) → symbol_id. A property
            # holding no function is a value: ``x.f()`` never calls it, and a
            # same-named extension or inherited method is what it reaches.
            uncallable = _is_data_member(sym) and not self._holds_function(path, sym)
            if (
                sym.parent_name
                and sym.kind != "module"
                and not (uncallable and sym.language in _PROPERTY_VARIABLE_LANGUAGES)
            ):
                key = (sym.parent_name, sym.name)
                file_methods[key] = index_id
                self._global_methods[key].append((path, index_id))

            extended = self._extended_type_for_symbol(path, sym)
            if extended is not None:
                extensions[(extended, sym.name)].add((path, index_id))

            self._index_globally(path, sym, index_id, uncallable)

        for alias_id, alias_of_name, parent_name in aliases:
            # Prefer a target in the alias's own scope before falling back
            # to a file-wide symbol with the same name.
            target_id = (
                file_methods.get((parent_name, alias_of_name)) if parent_name is not None else None
            )
            if target_id is None:
                target_id = file_syms.get(alias_of_name)

            # No self-redirect: ``s = s`` names nothing beyond itself.
            if target_id is not None and target_id != alias_id:
                self._alias_to_target[alias_id] = target_id
            elif target_id is None and parent_name is None:
                self._imported_aliases.append((path, alias_id, alias_of_name))

        self._file_symbols[path] = file_syms
        self._file_top_level[path] = top_level
        self._file_methods[path] = file_methods

    def _index_python_nested(self, path: str, sym: Symbol, index_id: str) -> bool:
        """Index what a Python function defines by its lexical owner, returning whether
        *sym* is such a definition."""
        if not is_local_definition(sym):
            return False
        self._python_nested[(f"{path}::{sym.parent_name}", sym.name)] = index_id
        if sym.kind == "method":
            self._python_local_methods.add(sym.name)
        self._record_callability(index_id, False)
        return True

    def _extended_type_for_symbol(self, path: str, sym: Symbol) -> str | None:
        if sym.language == "pascal":
            return self._pascal_extended_type(path, sym)
        if sym.parent_name:
            return self._csharp_extended_type(sym, path) or self._dart_extended_type(sym)
        return self._kotlin_extended_type(sym)

    def _csharp_extended_type(self, sym: Symbol, path: str | None) -> str | None:
        """The C# type *sym* extends, when it is an extension method; a library type included.

        A library key binds only under ``_takes_library_extension``. The method's
        own type parameter (``this TBuilder b``) is no type, so it is left out.
        """
        if sym.language != "csharp":
            return None
        # A static member of a C# 14 ``extension(T)`` block has no ``this``.
        extended = csharp_extension_receiver(sym.signature) or sym.extension_receiver
        bare = extended.partition("`")[0] if extended else None
        if bare is None or not is_resolvable_type_name(bare, "csharp"):
            return None
        if bare in self._csharp_type_names:
            return extended
        if path is None or bare in self._csharp_method_type_parameters(sym, path):
            return None
        return extended

    def _csharp_method_type_parameters(self, sym: Symbol, path: str) -> set[str]:
        """The names in *sym*'s own ``<..>`` list, read off its declaration."""
        lines = self._lines_of(path)[sym.start_line - 1 : max(sym.end_line, sym.start_line)]
        pattern = _CSHARP_METHOD_TYPE_PARAMETERS.format(name=re.escape(sym.name))
        match = re.search(pattern, "\n".join(lines))
        if match is None:
            return set()
        return {param.split()[-1] for param in match.group("params").split(",") if param.strip()}

    def _pascal_extended_type(self, path: str, sym: Symbol) -> str | None:
        """The type a Pascal ``class``/``record helper for T`` method extends.

        A helper's methods answer for calls on any ``T`` value, a builtin
        ``string`` included, which is spelled as the builtin table spells it.
        """
        if not sym.parent_name or sym.kind not in _FUNCTION_KINDS:
            return None
        helpers = self._pascal_helpers.get(path)
        if helpers is None:
            helpers = {
                match.group(1).lower(): builtin_type_spelling(match.group(2), "pascal")
                or match.group(2)
                for match in _PASCAL_HELPER.finditer(self._text_of(path))
            }
            self._pascal_helpers[path] = helpers
        return helpers.get(sym.parent_name.lower())

    def _dart_extended_type(self, sym: Symbol) -> str | None:
        """The bare type a Dart extension method extends, or None."""
        if sym.language != "dart" or not sym.parent_name:
            return None
        parent_id = _extract_class_id(sym.id)
        if not parent_id:
            return None
        parent = self._symbols_by_id.get(parent_id)
        if parent is None or not parent.signature.startswith("extension "):
            return None
        _, _, after_on = parent.signature.partition(" on ")
        if not after_on:
            return None
        raw_type = after_on.strip().rstrip("?")
        bare = bare_type_name(raw_type) or raw_type
        return bare.rstrip("?") or None

    def _kotlin_extended_type(self, sym: Symbol) -> str | None:
        """The type a top-level Kotlin extension function extends, a library one included.

        Unlike C#, a library receiver is kept: Kotlin types a ``ByteArray`` or
        ``List`` receiver too, and only an extension can be the repo's callee.
        A member extension is left out, since only its holder's scope sees it.

        Ceiling: the key is the bare type, so ``List<String>.f`` and
        ``List<Int>.f`` collide (and refuse as ambiguous), and ``Foo?`` keys as
        ``Foo``. Keying on type arguments would need the receiver's too.
        """
        if sym.language != "kotlin" or sym.kind not in _FUNCTION_KINDS:
            return None
        return self._kotlin_receiver(sym)

    def _index_globally(self, path: str, sym: Symbol, index_id: str, uncallable: bool) -> None:
        if _has_internal_linkage(path, sym):
            self._tu_local_ids.add(index_id)
        self._record_callability(index_id, uncallable)
        # A getter and its setter are two declarations under one id, which reads
        # as an overload set and is not one: the name is an attribute.
        if is_property_accessor(sym.decorators):
            self._property_accessor_ids.add(index_id)
        # Same rules as the per-file index, for the global-unique tier.
        bodiless_method = sym.is_declaration and sym.parent_name is not None
        if not (bodiless_method or sym.kind in _EXTENSION_KINDS or is_anonymous_member(sym)):
            self._global_symbols[sym.name].append(index_id)

    def _record_callability(self, index_id: str, uncallable: bool) -> None:
        """Mark *index_id* a data member's, unless anything callable shares it.

        A Kotlin `val isDark` and `fun isDark()` in one file are one id.
        """
        if uncallable:
            if index_id not in self._callable_ids:
                self._non_callable_ids.add(index_id)
        else:
            self._callable_ids.add(index_id)
            self._non_callable_ids.discard(index_id)

    def _holds_function(self, path: str, sym: Symbol) -> bool:
        """Is property *sym* declared with a function value (`val f: () -> Unit`)?"""
        if sym.kind != "variable" or not _is_data_member(sym):
            return False
        lines = self._lines_of(path)[sym.start_line - 1 : max(sym.end_line, sym.start_line)]
        return holds_function("\n".join(lines), sym.name, sym.language)

    def _lines_of(self, path: str) -> list[str]:
        """*path*'s lines, split once per file while it stays among the recent ones.

        A call site's checks read its own file and its callees' files in turn,
        so holding one file re-split it on every switch.
        """
        lines = self._file_lines.get(path)
        if lines is None:
            lines = self._text_of(path).splitlines()
            _store_capped(self._file_lines, path, lines, _SOURCE_CACHE_FILES)
        return lines

    def _index_extension_methods(
        self, candidates: dict[tuple[str, str], set[tuple[str, str]]]
    ) -> None:
        """Record every unambiguous extension pair; drop the rest.

        Two holder classes declaring one ``(type, method)`` are told apart by
        which ``using`` is in scope, which the graph does not model. Refusing
        costs an edge; guessing costs correctness.

        An overload set is not this case -- every overload of one method in one
        class is indexed under one representative id. A ``partial`` class split
        across files is, and stays refused.
        """
        for key, sites in candidates.items():
            for path, sym_id in sites:
                if self._language_of(path) == "dart":
                    self._dart_file_extension_methods.setdefault(path, {})[key] = sym_id
            if len({sym_id for _, sym_id in sites}) != 1:
                continue
            path, sym_id = next(iter(sites))
            self._extension_methods[key] = (path, sym_id)
            self._file_extension_methods.setdefault(path, {})[key] = sym_id

    def _link_declarations(
        self, declarations: _Declarations, definitions: _Definitions
    ) -> dict[str, str]:
        """Pair each C/C++ forward declaration with the definition it declares.

        A header declares ``double Area(double)`` and a .cpp defines it, so the
        two land as separate same-named symbols. Every tier below Tier 1 looks
        the name up in the *header's* symbol table, the file the caller
        includes, so without the pairing the definition gets no inbound edge
        and reads as dead code. ``resolve_file`` moves the edge onto it.

        Pairing prefers a definition whose translation unit includes the
        declaring header, which is the one-definition rule C++ actually means
        and keeps same-named functions in sibling namespaces apart. Failing
        that, a repo-wide unique definition is unambiguous enough to use. An
        overload set spanning several files matches neither test, and stays
        unlinked rather than guessed at.

        For a METHOD that fallback additionally requires the same translation
        unit: the key is ``(class, method)``, so a repo-wide unique definition
        proves the method name unique and says nothing about the class, and two
        unrelated classes of one name would pair across. A free function has no
        class identity to get wrong and is unchanged.

        C-family prototypes pair member by member (``_c_definition_of``).
        """
        redirects: dict[str, str] = {}
        for decl_file, decl, decl_index in declarations:
            rows = definitions.get((decl.parent_name, decl.name), ())
            if decl.language in C_LINKAGE_LANGUAGES:
                target = self._c_definition_of(decl_file, decl, decl_index, rows)
                if target is not None:
                    redirects[decl.id] = target
                continue
            candidates = [(def_file, sym_id) for def_file, sym_id, _sym in rows]
            # An overload stub's implementation shares its id: already defined.
            if any(sym_id == decl_index for _f, sym_id in candidates):
                continue
            defined = self._defining_set(decl_file, decl.parent_name, candidates)
            if defined is not None:
                redirects[decl_index] = defined
        return redirects

    def _defining_set(
        self, decl_file: str, parent: str | None, candidates: list[tuple[str, str]]
    ) -> str | None:
        """The one definition a declaration in *decl_file* can mean, or None."""
        # Deduped by symbol id, not by row: an overload set defined in one
        # file is several definitions sharing one id, and counting rows
        # reads that as an ambiguity that does not exist.
        including = {
            sym_id
            for def_file, sym_id in candidates
            if decl_file in self._import_targets.get(def_file, ())
        }
        if len(including) == 1:
            return next(iter(including))
        distinct = {sym_id for _def_file, sym_id in candidates}
        if len(distinct) == 1 and (
            parent is None or _same_translation_unit(decl_file, candidates[0][0])
        ):
            return next(iter(distinct))
        return None

    def _c_definition_of(
        self, decl_file: str, decl: Symbol, decl_index: str, rows: list[tuple[str, str, Symbol]]
    ) -> str | None:
        """The definition C-family prototype *decl* declares, member by member.

        Another member of *decl*'s own overload set is a different function,
        and a ``static`` body in another translation unit is invisible to the
        header, so neither is a candidate. Definitions with *decl*'s parameter
        list in its own source file or in a file including it, directly or
        not, come first when there are any: a file including the header
        directly may define a same-named function of another namespace.
        Platform variants defining one signature in two files stay unlinked. A
        generator's template (``lexer.in.cc``) beside its output is no candidate.
        """
        # A same-file definition shares the prototype's id: already defined.
        if any(sym.id == decl.id for _f, _i, sym in rows):
            return None
        rows = [
            (def_file, index_id, sym)
            for def_file, index_id, sym in rows
            if index_id != decl_index
            and (def_file == decl_file or index_id not in self._tu_local_ids)
        ]
        rows = [row for row in rows if not _generator_template(row[0], self._parsed_files)]
        candidates = self._signature_candidates(decl_file, decl, rows)
        defined = self._defining_set(decl_file, decl.parent_name, candidates)
        if defined is None:
            return None
        return self._paired_member(decl, decl_index, [r[2] for r in rows if r[1] == defined])

    def _signature_candidates(
        self, decl_file: str, decl: Symbol, rows: list[tuple[str, str, Symbol]]
    ) -> list[tuple[str, str]]:
        """*rows* narrowed to bodies with *decl*'s parameters that see it, when any.

        Only asked when several definitions compete, which keeps the include
        walk and the signature reads off the common one-definition path.
        """
        everything = [(def_file, index_id) for def_file, index_id, _sym in rows]
        if len({index_id for _f, index_id in everything}) < 2:
            return everything
        matching = [
            (def_file, index_id)
            for def_file, index_id, sym in rows
            if same_parameters(decl, sym)
            and (_same_translation_unit(decl_file, def_file) or self._includes(def_file, decl_file))
        ]
        return matching or everything

    def _includes(self, path: str, header: str) -> bool:
        """Does *path* include *header*, directly or through other headers?"""
        reached = self._include_closure.get(path)
        if reached is None:
            reached = self._include_closure[path] = set()
            stack = [path]
            while stack:
                fresh = set(self._import_targets.get(stack.pop(), ())) - reached
                reached |= fresh
                stack.extend(fresh)
        return header in reached

    def _cpp_include_closure(self, file_path: str) -> frozenset[str]:
        """*file_path* and every repository file its includes reach.

        A header also reaches what every translation unit that includes it
        does: a precompiled or umbrella header that each unit includes first,
        or the class header an ``.inl`` is included at the bottom of, supplies
        names the header itself never includes. Only the header's own reach
        widens; a file that includes it walks its written includes.
        Ceiling: what every unit includes after the header counts too.
        """
        own = super()._cpp_include_closure(file_path)
        if not is_cpp_header(file_path, self._language_of(file_path)):
            return own
        found = self._cpp_context_closures.get(file_path)
        if found is None:
            shared: frozenset[str] | None = None
            includers = self._cpp_includers()
            for unit in including_units(file_path, includers, self._is_test_code):
                # The unit's own declarations follow its includes, out of the header's sight.
                closure = super()._cpp_include_closure(unit) - {unit}
                shared = closure if shared is None else shared & closure
            found = self._cpp_context_closures[file_path] = own | shared if shared else own
        return found

    def _is_test_code(self, path: str) -> bool:
        return is_test_code(path, self._parsed_files.get(path))

    def _cpp_includers(self) -> dict[str, list[str]]:
        """``{file: the repository files whose import targets hold it}``, built once."""
        if self._cpp_includer_map is None:
            includers: dict[str, list[str]] = defaultdict(list)
            for path, targets in self._import_targets.items():
                for target in targets:
                    if target != path and target in self._parsed_files:
                        includers[target].append(path)
            self._cpp_includer_map = includers
        return self._cpp_includer_map

    @property
    def declaration_definitions(self) -> dict[str, str]:
        """``{declaration symbol id: definition symbol id}`` for paired decls.

        Read by the graph builder, which stamps the pairing on the declaration
        node so the dead-code pass can tell a superseded declaration from an
        orphaned prototype whose definition no longer exists.
        """
        return self._decl_to_def

    def _redirect_to_definition(self, resolved: ResolvedCall) -> ResolvedCall | None:
        """Redirect calls through aliases and declarations to the final target.

        None when the target is the caller itself: recursion through its own
        prototype draws no edge, as recursion on an overload does not.
        """
        original = resolved.callee_id
        target = original
        visited: set[str] = set()

        while target not in visited:
            visited.add(target)
            next_target = self._decl_to_def.get(target)
            if next_target is None:
                next_target = self._alias_to_target.get(target)
            if next_target is None:
                break
            target = next_target

        # A cycle makes the redirect ambiguous; keep the original resolution.
        if target in visited and (
            self._decl_to_def.get(target) is not None
            or self._alias_to_target.get(target) is not None
        ):
            return resolved

        if target == original:
            return resolved
        if target == resolved.caller_id:
            return None if original in self._decl_to_def else resolved

        return ResolvedCall(
            resolved.caller_id,
            target,
            resolved.confidence,
            resolved.line,
            resolved.origin,
        )

    def _published(self, file_path: str, name: str, *, top_level: bool = False) -> str | None:
        """The symbol *file_path* publishes under *name*, or None.

        A module may declare a symbol under one name and export it under
        another — ``export { stringType as string }`` — and every lookup that
        arrives through a namespace, a barrel or an import asks for the
        published name while the symbol table holds the local one. The table
        answers first, so the alias can only ever add a hit. *top_level*
        leaves class members out of the lookup.
        """
        table = self._file_top_level if top_level else self._file_symbols
        symbols = table.get(file_path, {})
        found = symbols.get(name)
        if found is not None:
            return found
        parsed = self._parsed_files.get(file_path)
        local = parsed.export_aliases.get(name) if parsed else None
        return symbols.get(local) if local else None

    def _published_by(self, file_path: str, owner: str, name: str) -> str | None:
        """What *file_path* publishes under *name*, owned by *owner* where it can be.

        ``_file_symbols`` is flat and last-wins, so a file that declares ``new``
        on four types answers every ``Type::new()`` lookup with whichever came
        last: the right file and the wrong owner. ``_file_methods`` carries the
        owner. A module qualifier owns nothing, so it falls through to the flat
        lookup unchanged.
        """
        owned = self._file_methods.get(file_path, {}).get((owner, name))
        if owned is not None:
            return owned
        return self._published(file_path, name)

    def _merged_symbols_for(self, file_path: str) -> dict[str, str]:
        """Merged ``{name → symbol_id}`` across every file *file_path* imports.

        Sorted-path merge order with first-wins gives deterministic
        precedence for names exported by multiple imports.
        """
        merged = self._merged_import_symbols.get(file_path)
        if merged is None:
            merged = {}
            for imported_file in sorted(self._bare_name_import_sources(file_path)):
                if imported_file.startswith("external:"):
                    continue
                for name, sym_id in self._file_symbols.get(imported_file, {}).items():
                    merged.setdefault(name, sym_id)
            self._merged_import_symbols[file_path] = merged
        return merged

    def _bare_name_import_sources(self, file_path: str) -> set[str]:
        """The imported files a bare name in *file_path* may be looked up in.

        Every language but the lexically-scoped ones can use its whole import
        set: a name reaching this tier arrived through some import, and which
        directive carried it is not knowable from the resolved file alone. For
        a language in ``_NAMED_IMPORT_SCOPE_LANGUAGES`` it is knowable and it
        matters, so only imports that bind a whole module's public names count.
        """
        targets = self._import_targets.get(file_path, set())
        if self._language_of(file_path) not in _NAMED_IMPORT_SCOPE_LANGUAGES:
            return targets
        parsed = self._parsed_files.get(file_path)
        if parsed is None:
            return targets
        return {
            imp.resolved_file
            for imp in parsed.imports
            if imp.resolved_file in targets and list(imp.imported_names) == _WILDCARD_IMPORTED_NAMES
        }

    def _merged_methods_for(self, file_path: str) -> dict[tuple[str, str], str]:
        """Merged ``{(class, method) → symbol_id}`` across imports (see above)."""
        return self._merged_over(file_path, self._file_methods, self._merged_import_methods)

    def _merged_over(
        self,
        file_path: str,
        per_file: dict[str, dict[tuple[str, str], str]],
        cache: dict[str, dict[tuple[str, str], str]],
    ) -> dict[tuple[str, str], str]:
        """One import-merged view over a per-file ``(pair → symbol_id)`` index.

        First import wins, in sorted order, so the merge is deterministic.
        """
        merged = cache.get(file_path)
        if merged is None:
            merged = {}
            for imported_file in sorted(self._import_targets.get(file_path, ())):
                if imported_file.startswith("external:"):
                    continue
                for key, sym_id in per_file.get(imported_file, {}).items():
                    merged.setdefault(key, sym_id)
            cache[file_path] = merged
        return merged

    def resolve_file(
        self,
        file_path: str,
        calls: list[CallSite],
        external: list[ExternalCallSite] | None = None,
    ) -> list[ResolvedCall]:
        """Resolve all calls in a single file to symbol-level edges.

        With *external*, a call bound to no repo symbol whose callee an import
        provably binds to a package is appended there instead
        (:meth:`_external_call_site`); it never becomes an edge.

        A language with an engine (:meth:`_engine_for`) is answered by it alone:
        its empty answer is final and never reaches the tiers.
        """
        results: list[ResolvedCall] = []
        self._chain_inner_resolved.clear()
        self._site_memo.clear()
        engine = self._engine_for(file_path)

        for call in calls:
            if not call.caller_symbol_id:
                # Module-level call — assign to synthetic __module__ symbol
                call = replace(call, caller_symbol_id=module_symbol_id(file_path))

            hits: tuple[ResolvedCall, ...]
            if engine is not None:
                hits = engine.edges(file_path, call)
            else:
                call = self._typed_arguments(file_path, call)
                hit = self._tiered_call(file_path, call)
                hits = (hit,) if hit is not None else ()

            if not hits and external is not None:
                try:
                    site = self._external_call_site(file_path, call)
                except Exception as exc:  # a derived record never fails the graph
                    # Counted, so the build's package calls are stored as incomplete.
                    self.external_call_failures += 1
                    log.debug("external_call_site_failed", path=file_path, error=repr(exc))
                    site = None
                if site is not None:
                    external.append(site)
            for resolved in hits:
                # Properties of the call syntax, not of whoever answered it.
                resolved = replace(
                    resolved,
                    edge_type=call.edge_type,
                    spawned=call.spawned,
                    supplied_props=call.supplied_props,
                )
                results.extend(
                    replace(resolved, callee_id=variant)
                    for variant in self._build_variants(resolved, call)
                )

        return results

    def _tiered_call(self, file_path: str, call: CallSite) -> ResolvedCall | None:
        """The one callee the tiers bind *call* to, carried through to its body."""
        resolved = self._overload_sibling_call(call) or self._resolve_one(file_path, call)
        if resolved:
            resolved = self._cpp_type_name_callee(resolved, call)
        return self._settle_callee(resolved, call) if resolved else None

    def _settle_callee(self, resolved: ResolvedCall, call: CallSite) -> ResolvedCall | None:
        """Carry *resolved* through prototypes, aliases and overload sets to its body.

        A C-family prototype pairs member by member, so its overload set is
        narrowed before the redirect; any other set is redirected first and
        narrowed among its definition's members. The final redirect covers a
        chosen member whose body lives in another file.
        """
        callee = self._symbols_by_id.get(resolved.callee_id)
        member_paired = (
            callee is not None
            and callee.language in C_LINKAGE_LANGUAGES
            and resolved.callee_id in self._overload_rep
        )
        if not member_paired:
            resolved = self._redirect_to_definition(resolved)
        if resolved:
            resolved = self._narrow_overload(resolved, call)
        return self._redirect_to_definition(resolved) if resolved else None

    def _resolve_one(self, file_path: str, call: CallSite) -> ResolvedCall | None:
        """Resolve a single CallSite through the three-tier fallback."""
        caller_id = call.caller_symbol_id
        assert caller_id is not None

        language = self._language_of(file_path) or ""
        if language == "cobol":
            return self._resolve_cobol_call(file_path, call, caller_id)
        receiver_call = call.receiver_call
        if _is_super_call(call, language):
            return self._super_call(call, caller_id)
        # A language with an `external_return_types` table reaches the tier for
        # that table alone; only the constant above admits the full lane.
        if receiver_call is not None and (
            language in self._return_type_chain_languages or get_external_return_types(language)
        ):
            handled, resolved = self._resolve_return_typed_chain(
                file_path, call, caller_id, language
            )
            if handled:
                return resolved

        strategies = self._strategies_for(file_path)
        bare_fallback = strategies.member_bare_fallback
        # --- Method call with receiver: receiver.method() ---
        if call.receiver_name:
            handled, hit = self._resolve_member_call(file_path, call, caller_id)
            if not handled and call.bare_name_fallback and bare_fallback:
                hit = self._resolve_free_call(file_path, call, caller_id)
            return hit
        if receiver_call is not None and not (bare_fallback and strategies.chain_bare_fallback):
            return None
        if call.on_unnamed_object:
            # A call on an object no pattern names: a tier keyed on the
            # caller's file, class or imports would read the method as theirs.
            return self._global_unique_call(file_path, call, caller_id)

        # --- Free function call: function() ---
        if strategies.free_exclusive:
            return self._first_strategy_hit(strategies.free, file_path, call, caller_id)
        return self._resolve_bare_call(file_path, call, caller_id)

    def _chain_from_repo_function(
        self, file_path: str, call: CallSite, caller_id: str, *, value_of: str | None = None
    ) -> bool:
        """Whether the inner call of chained *call* resolves to a repo function or method.

        With *value_of*, a repo variable counts too when its declaration line
        writes a function literal returning that type: Go calls a function
        value the repo declares (``var engine = sync.OnceValue(func() *gin.Engine
        {...})``; ``engine()``). One holding a library function does not.
        """
        assert call.receiver_call is not None
        language = self._language_of(file_path) or ""
        # Not gated on the return-type chain lane: whether the inner call is a
        # repo function needs no return type, so every language gets the carve-out.
        inner = self._chain_inner_link(file_path, call, call.receiver_call, caller_id, language)
        symbol = self._symbols_by_id.get(inner.callee_id) if inner is not None else None
        if symbol is None:
            return False
        if symbol.kind in ("function", "method"):
            return True
        return (
            symbol.kind == "variable"
            and value_of is not None
            and self._returns_from_literal(symbol, value_of)
        )

    def _returns_from_literal(self, variable: Symbol, type_name: str) -> bool:
        """Whether *variable*'s declaration line writes ``func(...) [*][pkg.]T``
        with ``T`` *type_name* or a repo type embedding it (Go's ancestors)."""
        path = self._symbol_paths_by_id.get(variable.id)
        lines = self._text_of(path).splitlines() if path else []
        if not 0 < variable.start_line <= len(lines):
            return False
        literal = re.search(
            r"\bfunc\s*\([^)]*\)\s*\*?(?:\w+\.)?(?P<type>[A-Za-z_]\w*)\b",
            lines[variable.start_line - 1],
        )
        if literal is None:
            return False
        returned = literal.group("type")
        return returned == type_name or type_name in self._ancestor_names(returned, "go")

    def _through_kotlin_alias(
        self, alias: Symbol, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """The repo class a Kotlin ``typealias`` names, as a call in its file would reach it."""
        _, _, target = (alias.signature or "").partition(" = ")
        head = strip_type_arguments(target).rstrip("? ").strip()
        alias_file = self._symbol_paths_by_id.get(alias.id)
        # A function type, a qualified (possibly external) name or the alias's own
        # name gives no repo class to construct.
        if alias_file is None or not head.isidentifier() or head == alias.name:
            return None
        hit = self._resolve_free_call(alias_file, replace(call, target_name=head), alias.id)
        target_sym = self._symbols_by_id.get(hit.callee_id) if hit is not None else None
        if target_sym is None or target_sym.kind != "class" or target_sym.name == alias.name:
            return None
        return replace(hit, caller_id=caller_id)

    def _resolve_bare_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A receiver-less call, refused where it lands on an extension it has no receiver for.

        A Kotlin ``typealias`` is followed to the class it names, resolved from
        the alias's own file, and refused when that is not a repo class:
        ``IOException(..)`` through ``actual typealias IOException =
        java.io.IOException`` constructs the external type, which the alias is
        not. Ceiling: a qualified target (``= app.data.Repo``) is refused too.
        """
        invoked = self._operator_invoke_call(file_path, call, caller_id)
        if invoked is not None:
            return invoked
        hit = self._resolve_free_call(file_path, call, caller_id)
        if hit is not None and call.is_construction and not self._is_constructible(hit.callee_id):
            # ``new X(..)`` builds a type, never calls a method X: ask the type tier.
            return self._resolve_csharp_constructed_type(file_path, call, caller_id)
        if hit is not None and self._cpp_names_no_repo_member(file_path, call, hit.callee_id):
            return self._cpp_free_rival(file_path, call, caller_id)
        if hit is not None and self._cpp_chain_is_guess(file_path, call, hit.callee_id):
            return None
        if self._cpp_names_repo_namespace(file_path, call):
            hit = self._cpp_namespace_function(file_path, call, caller_id, hit)
        alias = self._symbols_by_id.get(hit.callee_id) if hit is not None else None
        if _is_kotlin_alias(alias):
            return self._through_kotlin_alias(alias, call, caller_id)
        if hit is not None and call.receiver_call is not None:
            # ``Path(p).resolve()``: a library call or a constructor returns a
            # value, and a value's method is never a module-level function of
            # that name. Only a repo function or method may hand back a module
            # (``_lazy_mod().helper()``, ``self._backend().helper()``), so only
            # its result keeps the name. A Go chain is always a method on that
            # value, so a method hit needs the result of a repo function (or
            # of a function value the repo declares returning the method's
            # type) too: ``http.FileServer(fs).ServeHTTP(w, r)`` is the
            # library handler's.
            go = self._language_of(file_path) == "go"
            narrowed = alias is not None and (alias.kind == "function" or go)
            owner = bare_type_name(alias.parent_name or "") if go and alias is not None else ""
            if narrowed and not self._chain_from_repo_function(
                file_path, call, caller_id, value_of=owner or None
            ):
                return None
            return hit
        if hit is None:
            return hit
        return None if self._lacks_extension_receiver(file_path, call, hit.callee_id) else hit

    def _operator_invoke_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``useCase(args)`` on a Kotlin value whose type declares ``operator fun invoke``.

        The name is typed as the receiver of ``useCase.invoke(args)``: a local,
        a parameter, a property of the caller's class or of its file. A local or
        parameter outranks every function of the name. A property does not
        outrank a function its own scope declares (Kotlin prefers the function
        at one level), so a member or top-level ``fun`` of the name leaves the
        call to the function tiers. The operator may be inherited. A name no
        declaration types, or a type with no such operator, falls through to
        the function tiers too.
        """
        if not self._may_invoke(file_path, call):
            return None
        typed = self._invoked_value_type(file_path, call, caller_id)
        if typed is None:
            return None
        type_name, scope, typing_file = typed
        as_member = replace(call, receiver_name=call.target_name, target_name=_INVOKE_OPERATOR)
        if "::" in type_name:
            hit = self._call_typed_receiver(file_path, as_member, caller_id, type_name)
            return hit if hit is not None and self._is_operator_invoke(hit.callee_id) else None
        found = self._invoke_target(typing_file, as_member, caller_id, type_name)
        if found is None:
            return None
        typed_call = self._field_typed_call if scope == "field" else self._body_typed_call
        return typed_call(caller_id, found[0], found[1], call.line)

    def _may_invoke(self, file_path: str, call: CallSite) -> bool:
        """Is *call* a bare Kotlin call in a repo that declares some ``invoke`` method?"""
        return (
            call.receiver_call is None
            and self._language_of(file_path) == "kotlin"
            and _INVOKE_OPERATOR in self._method_names()
        )

    def _invoke_target(
        self, typing_file: str, as_member: CallSite, caller_id: str, type_name: str
    ) -> tuple[str, str] | None:
        """``(operator invoke id, tier)`` *type_name* declares or inherits, if any."""
        found = self._typed_receiver_target(
            typing_file, as_member, caller_id, type_name
        ) or self._inherited_typed_target(
            typing_file, as_member, caller_id, id_segment_name(type_name)
        )
        return found if found is not None and self._is_operator_invoke(found[0]) else None

    def _invoked_value_type(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[str, str, str] | None:
        """``(type, scope, typing file)`` of the value a bare Kotlin call names, if it may invoke.

        None for an untyped or builtin-typed name, and for a property (not a
        local or parameter) whose scope also declares a function of the name.
        """
        name = call.target_name
        type_name, scope, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, "kotlin", name
        )
        if type_name is None:
            type_name, scope = self._module_types_in(file_path, "kotlin").get(name), "module"
        if type_name is None or external_type_name(type_name) is not None:
            return None
        if scope != "body" and self._function_in_scope(file_path, call, caller_id):
            return None
        return type_name, scope, typing_file

    def _is_operator_invoke(self, sym_id: str) -> bool:
        symbol = self._symbols_by_id.get(sym_id)
        return (
            symbol is not None
            and symbol.name == _INVOKE_OPERATOR
            and _OPERATOR_MODIFIER in symbol.modifiers
        )

    def _function_in_scope(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Does the caller's class, or its file at top level, declare a function *call* names?

        A Kotlin ``val`` and ``fun`` of one name share an id; the id is callable
        when the function is there.
        """
        own = self._enclosing_class_method(file_path, call, caller_id)
        top = self._file_top_level.get(file_path, {}).get(call.target_name)
        return any(sym_id in self._callable_ids for sym_id in (own, top) if sym_id is not None)

    def _resolve_return_typed_chain(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        language: str,
    ) -> tuple[bool, ResolvedCall | None]:
        """Resolve or reject a chained outer call using the inner return type.

        ``handled`` distinguishes a proven refusal from missing evidence. A
        known repository type that does not declare the outer method disproves
        the bare-name fallback; an absent or external type leaves it to run.
        """

        inner = call.receiver_call
        assert inner is not None

        tabled = self._external_chain_return_type(file_path, inner, language)
        from_table = tabled is not None
        inner_callee = (
            None
            if tabled is not None
            else self._chain_inner_callee(file_path, call, inner, caller_id, language)
        )
        if language in _RETURNED_TYPE_ID_LANGUAGES and inner_callee is not None:
            # A go method may sit in any file of its type's package, so the
            # type is read by identity and the method asked for across it.
            # Python and Dart read the return type in the callee's file the same way.
            type_id = self._python_built_class(
                file_path, inner.receiver_name, inner_callee, self._returned_type_id(inner_callee)
            )
            if type_id in self._parsed_files:
                # A module object handed on: ``load().f()`` calls the module's ``f``.
                hit = self._module_alias_call(file_path, type_id, call, caller_id)
                if hit is None:
                    return False, None
                return True, self._return_typed_call(caller_id, hit.callee_id, "import", call.line)
            hit = (
                None
                if type_id is None
                else self._call_typed_receiver(file_path, call, caller_id, type_id)
            )
            if hit is not None:
                tier = hit.origin.removeprefix("receiver_typed_")
                return True, self._return_typed_call(caller_id, hit.callee_id, tier, call.line)
            if language == "kotlin" and type_id is not None:
                # A Kotlin extension function can add the method to the type the
                # inner call returns; a member of the type still wins over it.
                _, extension = self._extension_call(
                    file_path, call, caller_id, self._symbols_by_id[type_id].name
                )
                if extension is not None:
                    return True, extension
        if language in ("python", "dart", "kotlin", "rust"):
            # A type name read in the caller's file is not evidence, and an
            # inherited method or an extension is not a refusal: the bare name
            # keeps the site where the language allows one.
            return False, None
        type_name = (
            tabled
            if tabled is not None
            else self._callee_chain_return_type(
                file_path, call, inner, inner_callee, caller_id, language
            )
        )
        if type_name is None:
            return False, None

        found = self._typed_receiver_target(file_path, call, caller_id, type_name)
        if found is None and language == "csharp":
            return self._csharp_chain_member(file_path, call, caller_id, type_name)
        if language == "cpp" and not _admitted_cpp_chain(type_name, call.target_name):
            return self._cpp_typed_chain(file_path, call, caller_id, type_name, found, inner_callee)
        if found is None or (found[1] == "global" and language in _BOUND_CHAIN_LANGUAGES):
            return self._chain_refusal_is_proven(language, type_name, from_table), None

        sym_id, tier = found
        return True, self._return_typed_call(caller_id, sym_id, tier, call.line)

    def _chain_refusal_is_proven(self, language: str, type_name: str, from_table: bool) -> bool:
        """Whether a chain with no usable target disproves the bare-name fallback."""
        if language == "java":
            # A table type is external in this file and java has no extension
            # methods, so the repository cannot declare its method: the
            # bare-name answer is disproved, not merely unevidenced.
            return from_table
        if language == "go":
            # A go method is declared in its receiver type's package and go has
            # no extension methods, so a head type with no repository method,
            # declared here or not, leaves nothing for the bare name to find.
            return True
        if language in ("csharp", "typescript"):
            return False
        return type_name in self._known_type_names

    def _csharp_chain_member(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
    ) -> tuple[bool, ResolvedCall | None]:
        """The member a C# chain reaches on a head type that does not declare it.

        C# binds an instance method, an inherited one included, before an
        extension, and an extension on a base type serves every type deriving
        from it. Ancestors on two branches answering is ambiguous, and refused.

        With no answer the bare-name fallback is disproved for a known type,
        unless an extension the index leaves out carries the name: one on a
        type parameter (``this TBuilder b``) or an external type may be it.
        """
        type_id = self._unique_type_id(type_name, "csharp")
        if type_id is not None:
            inherited = self._ancestor_method(type_id, call.target_name, caller_id)
            if inherited is not None:
                same_file = self._symbol_paths_by_id.get(inherited) == file_path
                tier = "same_file" if same_file else "import"
                return True, self._return_typed_call(caller_id, inherited, tier, call.line)

        answered, hit = self._extension_call(file_path, call, caller_id, type_name)
        if answered:
            return True, hit
        # Proven only for a type whose members were all asked: one whose every
        # base is a repository type, or a builtin. A name the repository does
        # not declare may be a type parameter (``TBuilder``), whose members are
        # its constraint's.
        known = (
            self._lineage_is_in_repo(type_id)
            if type_id is not None
            else id_segment_name(type_name) in get_builtin_types("csharp")
        )
        return known and call.target_name not in self._unindexed_extension_names(), None

    def _lineage_is_in_repo(self, class_id: str) -> bool:
        """Does every base of *class_id* and of its ancestors resolve to a repository type?"""
        for type_id in (class_id, *self._ancestors_of(class_id)):
            bases = self._declared_bases(type_id)
            if bases is None or any(base.startswith(_EXTERNAL_PREFIX) for base in bases):
                return False
        return True

    def _unique_type_id(self, type_name: str, language: str) -> str | None:
        """The one *language* type *type_name* (``IFoo`1`` or ``IFoo``) names repo-wide, or None."""
        bare, _, arity = type_name.partition("`")
        shape = (language, int(arity or 0))
        candidates = [
            symbol
            for sym_id in self._global_symbols.get(bare, ())
            if (symbol := self._symbols_by_id[sym_id]).kind in _TYPE_KINDS
            and (symbol.language, symbol.type_parameter_count or 0) == shape
        ]
        return candidates[0].id if len(candidates) == 1 else None

    def _unindexed_extension_names(self) -> frozenset[str]:
        """Names of C# extension methods the extension index leaves out; built once.

        Those extend a type parameter, so no typed lookup can reach them and
        only the bare name still can.
        """
        if self._unindexed_extensions is None:
            self._unindexed_extensions = frozenset(
                sym.name
                for sym in self._symbols_by_id.values()
                if sym.language == "csharp"
                and csharp_extension_receiver(sym.signature)
                and self._csharp_extended_type(sym, self._symbol_paths_by_id.get(sym.id)) is None
            )
        return self._unindexed_extensions

    def _csharp_extensions_named(self, name: str) -> list[Symbol]:
        """Every C# extension method called *name*, whatever it extends."""
        if self._csharp_extensions_by_name is None:
            by_name: dict[str, list[Symbol]] = defaultdict(list)
            for sym in self._symbols_by_id.values():
                # An array extension (``this Foo[] xs``) has no key but still competes.
                if sym.language == "csharp" and is_csharp_extension(sym.signature):
                    by_name[sym.name].append(sym)
            self._csharp_extensions_by_name = by_name
        return self._csharp_extensions_by_name.get(name, [])

    def _external_chain_return_type(
        self,
        file_path: str,
        inner: CallReceiver,
        language: str,
    ) -> str | None:
        """The table's return type for ``Type.method(..)`` at the head of a chain.

        None when the head is not a table entry, or when this file binds the
        name to something the repository owns. The bound value has to be read,
        not merely tested: an unresolved import is an ``external:`` marker.

        A repository declaring a type of that name anywhere is exempted
        outright, because java's same-package types need no import and the
        table records the external type's return type, not the repository's.
        """
        receiver = inner.receiver_name
        if not receiver:
            return None
        methods = get_external_return_types(language).get(receiver)
        if methods is None:
            return None
        if receiver in self._known_type_names:
            return None
        bound = self._import_names.get(file_path, {}).get(receiver)
        if bound and not bound.startswith("external:"):
            return None
        return methods.get(inner.target_name)

    def _chain_inner_link(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        caller_id: str,
        language: str,
    ) -> ResolvedCall | None:
        """The inner call of a chain resolved, in any language; None inside a cycle."""
        link = (file_path, call.line, call.start_byte, inner.receiver_name, inner.target_name)
        memo_key = (*link, inner.argument_count, caller_id)
        if memo_key in self._chain_inner_resolved:
            return self._chain_inner_resolved[memo_key]
        # Two links on a line share a name, so the key keeps the outer call's position.
        if link in self._chain_links_in_flight or len(self._chain_links_in_flight) >= _CHAIN_DEPTH:
            self._chain_cycle_hits += 1
            return None
        return self._resolve_chain_link(file_path, call, inner, caller_id, language)

    def _chain_inner_callee(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        caller_id: str,
        language: str,
    ) -> str | None:
        """The repository symbol the inner call of a chain resolves to.

        Ceiling: overloads of a class and its superclass are told apart by argument count only.
        """
        if language not in self._return_type_chain_languages:
            # Admitted by its table alone; inferring from repository return
            # types is not admitted for this language.
            return None
        resolved_inner = self._chain_inner_link(file_path, call, inner, caller_id, language)
        if resolved_inner is None:
            return None
        # The overload the inner call's arguments select is the one whose type it returns.
        callee_id = resolved_inner.callee_id
        rep = self._overload_rep.get(callee_id)
        if rep is not None:
            tied = self._tied_without_representative(
                rep, self._deciding_overloads(rep, inner.argument_count)
            )
            # A tie names a type only when every tied member returns it.
            returns = {
                self._callee_return_type(member, inner.argument_count, language) for member in tied
            }
            if len(returns) > 1 or None in returns:
                return None
            target = self._overload_target(rep, inner.argument_count)
            if target != rep:
                callee_id = target
        return callee_id

    def _resolve_chain_link(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        caller_id: str,
        language: str,
    ) -> ResolvedCall | None:
        """Resolve a chain's inner call, remembered unless a cycle cut it short."""
        matched = self._nested_receiver_site(file_path, call, inner, language)
        nested = matched.receiver_call if matched is not None else None
        link = (file_path, call.line, call.start_byte, inner.receiver_name, inner.target_name)
        inner_call = CallSite(
            target_name=inner.target_name,
            receiver_name=inner.receiver_name,
            caller_symbol_id=caller_id,
            line=call.line,
            argument_count=inner.argument_count,
            receiver_call=nested,
            start_byte=matched.start_byte if matched is not None else call.start_byte,
            # A receiver keeps no qualifier, so ``T::make().m()`` reads it off the link's own site.
            scope_name=matched.scope_name if matched is not None else None,
        )
        cycles = self._chain_cycle_hits
        self._chain_links_in_flight.add(link)
        try:
            if nested is None and inner.unnamed_object:
                # Not a bare call, so not read as one of the caller's scope: a guess by name.
                resolved = self._free_call_tiers(file_path, inner_call, caller_id)
            else:
                resolved = self._resolve_one(file_path, inner_call)
        finally:
            self._chain_links_in_flight.discard(link)
        if resolved is not None and self._cpp_scope_misses(inner_call, resolved.callee_id):
            resolved = None
        if self._chain_cycle_hits == cycles:
            self._chain_inner_resolved[(*link, inner.argument_count, caller_id)] = resolved
        return resolved

    def _callee_chain_return_type(
        self,
        file_path: str,
        call: CallSite,
        inner: CallReceiver,
        callee_id: str | None,
        caller_id: str,
        language: str,
    ) -> str | None:
        if language == "cpp":
            held = self._cpp_chain_held(file_path, call, inner, callee_id, caller_id)
            if held is not None:
                return held
        if callee_id is None:
            return self._cpp_chain_head_class(file_path, inner) if language == "cpp" else None
        if language == "java" and self._returns_java_self_type(callee_id):
            # A self-bounded ``B`` is the type of whatever the call was made on.
            # Ceiling: only a chained receiver is typed; ``b.name(x).w(1)`` stops.
            # The next hop is read from *inner*'s own site, so each step looks
            # strictly left of the last: ``x.name(a).name(b)`` walks down
            # instead of finding the outer ``name`` again forever.
            site = self._nested_receiver_site(file_path, call, inner, language)
            nested = site.receiver_call if site is not None else None
            if nested is None:
                return None
            nested_callee = self._chain_inner_callee(file_path, site, nested, caller_id, language)
            return self._callee_chain_return_type(
                file_path, site, nested, nested_callee, caller_id, language
            )
        return self._callee_return_type(callee_id, inner.argument_count, language)

    def _chained_sites_for(
        self, file_path: str
    ) -> dict[tuple[int, str | None, str], list[CallSite]]:
        sites = self._chained_sites.get(file_path)
        if sites is None:
            parsed = self._parsed_files.get(file_path)
            sites = {}
            # A C++ chain's first link is a site of its own, chained or not.
            every = self._language_of(file_path) == "cpp"
            for c in parsed.calls if parsed else ():
                if c.receiver_call is not None or every:
                    sites.setdefault((c.line, c.receiver_name, c.target_name), []).append(c)
            _store_capped(self._chained_sites, file_path, sites, _SOURCE_CACHE_FILES)
        return sites

    def _nested_receiver_site(
        self, file_path: str, call: CallSite, inner: CallReceiver, language: str
    ) -> CallSite | None:
        """The CallSite in the same chain that corresponds to `inner`.

        A receiver records one hop, but the parser keeps every link of a chain
        as its own site on the chain's first line, so the hop below `inner` is
        that site's receiver. The nearest such site left of `call` is taken.
        """
        if language not in ("apex", "cpp", "csharp", "dart", "go", "java", "kotlin", "rust"):
            return None
        matches = self._chained_sites_for(file_path).get(
            (call.line, inner.receiver_name, inner.target_name)
        )
        if not matches:
            return None
        candidates = [c for c in matches if c.start_byte < call.start_byte]
        if language == "cpp":
            candidates = [c for c in candidates if self._cpp_closes_onto(file_path, c, call)]
        for c in reversed(candidates):
            if inner.argument_count is None or c.argument_count == inner.argument_count:
                return c
        return None

    def _callee_return_type(
        self, callee_id: str, argument_count: int | None, language: str
    ) -> str | None:
        """The type a call to *callee_id* yields, unless its overloads disagree.

        Ceiling, Java: a type parameter names no type, also where the value's type argument is a
        repository type. Wrong, Java: two overloads of one argument count that return one name, a
        type in the first and a type parameter of the method in a later one, read it as the type.
        """
        if language == "cpp":
            return self._cpp_chain_return_class(callee_id, argument_count)
        symbol = self._symbols_by_id.get(callee_id)
        if symbol is None:
            return None
        if symbol.kind in _TYPE_KINDS:
            return symbol.name

        raw_return = declared_return_type(symbol.signature or "")
        type_name = normalize_return_type(raw_return, language) if raw_return else None
        symbol_path = self._symbol_paths_by_id.get(callee_id)
        if symbol_path is None:
            return None
        if self._overloads_disagree(symbol, symbol_path, argument_count):
            return None
        if type_name is not None and language == "java":
            # Read where the method declares it: the caller's file may see another type of the name.
            found = self._java_class_named(symbol_path, callee_id, type_name)
            return found[1] if found and not _is_java_array(raw_return, language) else None
        return type_name

    def _return_typed_call(self, caller_id: str, sym_id: str, tier: str, line: int) -> ResolvedCall:
        """Stamp an edge whose receiver is the inner callee's return type."""
        if tier == "same_file":
            return ResolvedCall(caller_id, sym_id, 0.93, line, "return_type_same_file")
        if tier == "same_package":
            return ResolvedCall(caller_id, sym_id, 0.90, line, "return_type_same_package")
        if tier == "import":
            return ResolvedCall(caller_id, sym_id, 0.88, line, "return_type_import")
        return ResolvedCall(caller_id, sym_id, 0.75, line, "return_type_global")

    def _enclosing_class_method(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> str | None:
        """The caller's own class's method of this name, or None.

        ``_file_symbols`` is flat and last-wins, so a bare ``foo()`` inside
        class ``A`` would bind to class ``B``'s ``foo`` when ``B`` came later in
        the file. ``_file_methods`` carries the class. A member call on its bare
        fallback has an explicit receiver, so the caller's class is not it.
        An anonymous class or enum-constant body (``Gson::FILTER::Filter``)
        sees its own members first, then those of the class around it. A
        construction (``new X()``) looks for a type, so it passes over methods.
        """
        parsed = self._parsed_files.get(file_path)
        if parsed is None or parsed.file_info.language not in _IMPLICIT_RECEIVER_LANGUAGES:
            return None
        if call.receiver_name:
            return None
        methods = self._file_methods.get(file_path, {})
        caller_class = _extract_class_from_symbol_id(caller_id)
        while caller_class:
            own = self._callable_or_none(methods.get((caller_class, call.target_name)))
            if own is not None and (not call.is_construction or self._is_constructible(own)):
                return own
            caller_class = outer_scope(caller_class)
        return None

    def _partial_fragment_member(
        self, file_path: str, caller_id: str, call: CallSite
    ) -> str | None:
        """The caller's class member *call* names, declared in another fragment of it.

        Every fragment of a C#/VB.NET ``partial`` type is one class scope, so a
        member (nested types included) that any fragment declares is visible by
        bare name in all of them. The lookup is keyed on the caller's file and
        class, so a same-named member of an unrelated class never answers.
        Fragments are asked in path order; an overload set split across them
        binds to the first. A nested type answers with its constructor when it
        declares one, as ``new X(..)`` does within a single file; a construction
        never answers with a method.
        """
        caller_class = _extract_class_from_symbol_id(caller_id)
        if not caller_class:
            return None
        name = call.target_name
        for fragment in self._partial_fragments.get((file_path, caller_class), ()):
            if fragment == file_path:
                continue
            methods = self._file_methods.get(fragment, {})
            sym_id = methods.get((caller_class, name))
            if sym_id is None or sym_id == caller_id:
                continue
            if self._symbols_by_id[sym_id].kind in _TYPE_KINDS:
                return methods.get((name, name), sym_id)
            if call.is_construction and not self._is_constructible(sym_id):
                continue
            return sym_id
        return None

    def _resolve_free_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve a free function call (no receiver)."""
        if not self._is_java_bare_call(file_path, call):
            return self._free_call_tiers(file_path, call, caller_id)
        inherited = self._java_inherited_member(file_path, call, caller_id)
        if inherited is not None:
            return inherited
        hit = self._free_call_tiers(file_path, call, caller_id)
        return hit if hit is None or self._java_reaches(file_path, call, hit, caller_id) else None

    def _free_call_tiers(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """The first scope, file, import or repo-wide tier that answers a free call."""
        target_name = call.target_name
        # Every tier keys on the target name, so a name the repo declares
        # nowhere can only be matched under an import alias (2a below).
        declared = target_name in self._global_symbols
        handled, nested = self._python_nested_call(file_path, call, caller_id)
        if handled:
            return nested
        # A parameter or local of that name hides every tier below.
        if self._shadowed_by_local(file_path, call, caller_id):
            return None
        # A C++ class member hides a same-named function, so the caller's class
        # and its bases answer ahead of the flat same-file table. A qualified
        # ``ns::f()`` names its scope, not the caller's class.
        if not call.receiver_name and not call.scope_name:
            own = self._cpp_class_member_call(file_path, call, caller_id, bare=True)
            if own is not None:
                return own
        elif not call.receiver_name:
            handled, own = self._cpp_qualified_member_call(file_path, call, caller_id)
            if handled:
                return own

        # Tier 1: same-file
        handled, resolved = self._same_file_free_call(file_path, call, caller_id)
        if handled:
            return resolved
        # Still the caller's own class, declared in a sibling partial fragment.
        # Not asked when this file declares the name itself: Tier 1 declines a
        # call into the caller's own overload set (one id), and a same-named
        # overload in another fragment is no better evidence than that. Nor for a
        # member call on its bare fallback: its receiver is not the caller's class.
        if not call.receiver_name and target_name not in self._file_symbols.get(file_path, {}):
            sym_id = self._partial_fragment_member(file_path, caller_id, call)
            if sym_id is not None:
                return ResolvedCall(caller_id, sym_id, 0.95, call.line, "enclosing_class")

        # In a Kotlin extension a bare name is a member of the extended type
        # first: it beats every package, import and repo-wide match below.
        if declared and not call.receiver_name:
            hit = self._extension_receiver_member_call(file_path, call, caller_id)
            if hit is not None:
                return hit

        # A language may see names no import mentions (a package sibling, a
        # C/C++ build target), and those beat the import and global tiers.
        if declared:
            hit = self._first_strategy_hit(
                self._strategies_for(file_path).free, file_path, call, caller_id
            )
            if hit is not None:
                return hit

        # Tier 2: import-scoped. A name only other functions import is unbound
        # here: a module-level star import brings it, else that import's
        # binding is read as a guess.
        local = self._import_maps.local_binding(file_path, target_name, call.line)
        if local is not None and local[1]:
            return self._module_star_import_call(file_path, call, caller_id) or _guessed(
                self._bound_import_call(file_path, call, caller_id, local[0])[1]
            )
        binding = (
            local[0]
            if local is not None
            else self._import_bindings.get(file_path, {}).get(target_name)
        )
        handled, hit = self._bound_import_call(file_path, call, caller_id, binding)
        if handled:
            return hit
        # A static import names one repo type's member, declared or inherited. When
        # that type has none, the name tiers below would find a nested type's.
        if (
            binding is not None
            and binding.member_of
            and binding.source_file
            and not binding.source_file.startswith(_EXTERNAL_PREFIX)
        ):
            return None
        # A Python name imported from outside the repository is that module's,
        # not a same-named repo symbol a later tier would find. Python only:
        # Python resolves a repo's own absolute imports by dotted path, while
        # another language's import of the repo's own package by its published
        # name may still be marked external and mean repo code. Ceiling: an
        # in-repo ``except ImportError:`` fallback definition is not linked.
        if (
            binding is not None
            and (binding.source_file or "").startswith(_EXTERNAL_PREFIX)
            and self._language_of(file_path) == "python"
        ):
            return None
        # A Kotlin import from a library namespace the repo does not hold
        # (``import java.io.IOException``) binds the name just as surely.
        if not declared or target_name in self._library_imported_names(file_path):
            return None
        if self._language_of(file_path) == "csharp" and self._csharp_constructed_type_is_ambiguous(
            file_path, call
        ):
            return None
        handled, hit = self._named_import_call(file_path, call, caller_id, binding)
        if handled:
            return hit
        return self._merged_import_call(file_path, call, caller_id) or self._repo_wide_free_call(
            file_path, call, caller_id
        )

    def _python_nested_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[bool, ResolvedCall | None]:
        """A bare Python name in the caller's lexical functions, innermost first."""
        if self._language_of(file_path) != "python" or call.receiver_name:
            return False, None
        handled, target = self._python_local_named(
            file_path, call.target_name, caller_id, call.line
        )
        if target is None or (
            target == caller_id and not self._is_bare_recursion(file_path, call, caller_id)
        ):
            return handled, None
        return True, ResolvedCall(caller_id, target, 0.95, call.line, "same_file")

    def _python_local_named(
        self, file_path: str, name: str, caller_id: str, line: int
    ) -> tuple[bool, str | None]:
        """Whether a function around the code of *caller_id* binds *name*, and the
        function or class it defines as that. None is a value nobody read."""
        for symbol, scope in self._python_scopes(file_path, caller_id):
            if name in scope.escaped:
                break  # ``global`` deliberately bypasses enclosing functions.
            bound = scope.first_bound.get(name)
            # A class body reads a name from outside until it binds it: ``conv = conv``.
            if bound is not None and (symbol.kind != "class" or bound < line):
                return True, None
            target = self._python_nested.get((symbol.id, name))
            if target is not None:
                return True, target
        return False, None

    def _python_scopes(self, file_path: str, caller_id: str) -> Iterator[tuple[Symbol, _Scope]]:
        """The scopes the code of *caller_id* sees: its own, then each function around it."""
        symbol = self._symbols_by_id.get(caller_id)
        if symbol is None or self._symbol_paths_by_id.get(caller_id) != file_path:
            return
        if symbol.kind not in _FUNCTION_KINDS and not is_local_definition(symbol):
            return
        chains = self._scope_chains(file_path, "python")
        scope_id: str | None = caller_id
        while scope_id is not None:
            symbol = self._symbols_by_id[scope_id]
            yield symbol, chains[scope_id][0]
            local = is_local_definition(symbol)
            scope_id = self._python_function_around(scope_id) if local else None

    def _first_strategy_hit(
        self,
        strategies: tuple[str, ...],
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """The first edge a named strategy resolves, in order."""
        for strategy in strategies:
            hit = getattr(self, strategy)(file_path, call, caller_id)
            if hit is not None:
                return hit
        return None

    def _same_file_free_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> tuple[bool, ResolvedCall | None]:
        """Tier 1, as ``(handled, edge)``: a handled None is a refusal."""
        language = self._language_of(file_path)
        if language == "csharp" and call.is_construction:
            # The flat index and the one-parent method key are last-wins across
            # same-named nested types, so a construction asks the line scopes.
            decided = self._csharp_same_file_construction(file_path, call, caller_id)
            if decided is not None:
                return decided
        own = self._enclosing_class_method(file_path, call, caller_id)
        # Own scope answers recursion, where the site proves it is recursion.
        own_refused = own == caller_id and not self._is_bare_recursion(file_path, call, caller_id)
        if self._is_anonymous_id(own):
            return True, None if own_refused else _own_member_call(caller_id, own, call)
        # ``_file_symbols`` is flat and holds class members, but a JS/TS bare
        # call can only name a top-level binding: a same-named method must not
        # shadow an import (or hide a top-level function declared before it).
        # Python, Go and Rust share the member rule but keep the flat table as
        # a fallback for names no top-level symbol claims (class-scoped
        # bindings live there alone).
        if language == "rust":
            item = self._rust_block_call(file_path, call, caller_id)
            if item is not None:
                return True, (
                    None
                    if item == caller_id and not self._is_bare_recursion(file_path, call, caller_id)
                    else ResolvedCall(caller_id, item, 0.95, call.line, "same_file")
                )
        if language in _BARE_CALL_SKIPS_MEMBERS_LANGUAGES or (
            language in _BARE_CALL_TOP_LEVEL_FIRST_LANGUAGES
            and call.target_name in self._file_top_level.get(file_path, {})
        ):
            table = self._file_top_level
        else:
            table = self._file_symbols
        callee_id = table.get(file_path, {}).get(call.target_name)
        if call.is_construction:
            callee_id = self._constructed_in_file(file_path, call.target_name, callee_id)
        if callee_id is None or callee_id in self._non_callable_ids:
            return False, None
        if own is not None and own != callee_id and self._flat_hit_is_stranger(call, callee_id):
            # Own class first: the flat hit is a stranger.
            if own_refused:
                return True, None
            return True, ResolvedCall(caller_id, own, 0.95, call.line, "enclosing_class")
        if callee_id != caller_id or self._bare_name_reaches_caller(file_path, call, own):
            return True, ResolvedCall(caller_id, callee_id, 0.95, call.line, "same_file")
        # A method no bare name reaches here (Python, Go, Rust) is not this call's target.
        return False, None

    def _rust_block_call(self, file_path: str, call: CallSite, caller_id: str) -> str | None:
        """The inline block item a Rust call written bare names, else None.

        Written bare on its line: a chained ``a().f()`` reaches here without
        its receiver.
        """
        if call.receiver_name or call.scope_name:
            return None
        item = self._rust_block_item(file_path, call.line, call.target_name)
        if (
            item is None
            or item in self._non_callable_ids
            or not _called_bare_on_line(self._lines_of(file_path), call)
        ):
            return None
        return item

    def _bare_name_reaches_caller(self, file_path: str, call: CallSite, own: str | None) -> bool:
        """Is a bare call the flat index answers with its own caller recursion?

        From the caller's own class scope, or when the caller is a top-level
        function. Answered here, at the caller's own scope, so recursion never
        falls through to an import, an ancestor or a repo-wide match.
        """
        caller_id = call.caller_symbol_id or ""
        in_scope = own == caller_id or self._symbols_by_id[caller_id].parent_name is None
        return in_scope and self._is_bare_recursion(file_path, call, caller_id)

    def _is_bare_recursion(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Is a receiver-less call to the caller's own name recursion?

        Only where the site is written bare: the parser can lose a receiver or
        qualifier (``Outer.this.f()``, ``::f()``, ``a().f()``) that the source
        line still shows. Not in Kotlin, where a lambda with a receiver
        (``apply { f() }``) rebinds a bare name, nor past a Python import of the
        name inside the caller. Ceiling: a bare site on a line that also
        writes the name qualified is taken as written bare.
        """
        if self._refuses_recursion(caller_id, caller_id, call):
            return False
        if call.receiver_name or call.receiver_call is not None or call.scope_name:
            return False
        language = self._language_of(file_path) or ""
        caller = self._symbols_by_id[caller_id]
        lines = self._lines_of(file_path)
        if self._language_rebinds(language, lines, caller, call):
            return False
        return _written_bare(lines, caller, call)

    def _language_rebinds(
        self, language: str, lines: list[str], caller: Symbol, call: CallSite
    ) -> bool:
        """Does *language* let the caller's own bare name mean something else here?

        A Kotlin lambda with a receiver, a Python import inside the caller, a
        C++ free function of the name in another namespace, a C# explicit
        interface member (``IValidator.Validate(..)``), which has no bare name.
        """
        if language == "kotlin":
            return True
        if language == "python":
            return _imports_name(lines, caller, call.target_name)
        if language == "cpp":
            return self._namespace_rival(caller, call)
        if language == "csharp":
            return _declared_explicitly(lines, caller, call.target_name)
        return False

    def _site_shows_recursion(self, call: CallSite) -> bool:
        """Does a call whose arguments pick its own caller read as a call to itself?

        Not on a chained receiver, and a receiver-less site only when written bare.
        """
        if call.receiver_call is not None:
            return False
        if call.receiver_name is not None:
            return True
        caller_id = call.caller_symbol_id or ""
        file_path = self._symbol_paths_by_id.get(caller_id, "")
        return self._is_bare_recursion(file_path, call, caller_id)

    def _namespace_rival(self, caller: Symbol, call: CallSite) -> bool:
        """Does another C++ free function of the caller's name take the call's arguments?

        Namespaces are on no symbol, so ``detail::f`` and ``fmt::f`` look alike
        and argument lookup may pick either: the call is no proof of recursion.
        """
        if caller.parent_name is not None:
            return False
        return any(
            self._decl_to_def.get(sym_id, sym_id) != caller.id
            and _free_function_taking(self._symbols_by_id.get(sym_id), call)
            for sym_id in self._global_symbols.get(call.target_name, ())
        )

    def _is_constructible(self, sym_id: str | None) -> bool:
        """Is *sym_id* a type, a C# delegate or a constructor, what ``new X(..)`` reaches?"""
        if sym_id is None:
            return False
        symbol = self._symbols_by_id[sym_id]
        if symbol.kind in _TYPE_KINDS:
            return True
        if symbol.parent_name and id_segment_name(symbol.parent_name) == symbol.name:
            return True  # a constructor
        # Construction is marked only in C#, where a delegate is indexed as a function.
        return symbol.language == "csharp" and symbol.kind == "function"

    def _flat_hit_is_stranger(self, call: CallSite, callee_id: str) -> bool:
        """Is the flat same-file hit no rival for the caller's own class member?

        Another class's ordinary method (the flat index is last-wins), or, in
        C#, which writes ``new`` for every construction, a type or constructor
        reached by a plain call.
        """
        if _rivals_a_class_method(callee_id):
            return True
        return (
            not call.is_construction
            and self._symbols_by_id[callee_id].language == "csharp"
            and self._is_constructible(callee_id)
        )

    def _constructed_in_file(self, file_path: str, name: str, hit: str | None) -> str | None:
        """What ``new name(..)`` reaches in this file: *hit*, unless it is a method.

        The flat index is last-wins, so a same-named method may hide the type:
        then the type this file declares, by its constructor when it has one.
        """
        if self._is_constructible(hit):
            return hit
        parsed = self._parsed_files.get(file_path)
        type_id = next(
            (
                s.id
                for s in (parsed.symbols if parsed else ())
                if s.name == name and s.kind in _TYPE_KINDS
            ),
            None,
        )
        if type_id is None:
            return None
        return self._file_methods.get(file_path, {}).get((name, name), type_id)

    def _is_anonymous_id(self, sym_id: str | None) -> bool:
        """Does *sym_id* name an anonymous class member?"""
        return sym_id is not None and is_anonymous_member(self._symbols_by_id[sym_id])

    def _callable_or_none(self, sym_id: str | None) -> str | None:
        return None if sym_id is None or sym_id in self._non_callable_ids else sym_id

    def _resolved_callable(
        self,
        caller_id: str,
        sym_id: str | None,
        confidence: float,
        line: int,
        origin: str,
    ) -> ResolvedCall | None:
        target = self._callable_or_none(sym_id)
        if target is None:
            return None
        return ResolvedCall(caller_id, target, confidence, line, origin)

    def _scoped_import_result(
        self, caller_id: str, line: int, published: str | None
    ) -> tuple[bool, ResolvedCall | None]:
        """Accept *published* at ``import_scoped``, or refuse if non-callable."""
        if published is None:
            return False, None
        # Explicit binding claimed the name; refuse without falling through.
        return True, self._resolved_callable(caller_id, published, 0.90, line, "import_scoped")

    def _bound_import_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        binding: NamedBinding | None,
    ) -> tuple[bool, ResolvedCall | None]:
        """2a: the specific imported name, binding-aware."""
        published = self._imported_symbol(binding, call.target_name, caller_id)
        if published is not None and binding is not None and binding.candidate_files:
            published = self._imported_extension_by_receiver(file_path, call, binding, published)
            if published is None:
                return True, None
        return self._scoped_import_result(caller_id, call.line, published)

    def _imported_symbol(
        self, binding: NamedBinding | None, name: str, caller_id: str = ""
    ) -> str | None:
        """The repo symbol an imported *name* binds, one barrel hop followed.

        *caller_id* keeps a static import from binding the caller to itself; the
        alias pass has no caller and its bindings never name a member's type.
        """
        if not (binding and binding.source_file):
            return None
        source_file = binding.source_file
        barrel = self._barrel_origins.get(source_file, {})
        lookup_name = binding.exported_name or name
        if lookup_name in barrel:
            source_file = barrel[lookup_name]
        if binding.member_of:
            return self._static_import_member(
                source_file, binding.member_of, lookup_name, caller_id
            )
        return self._published(source_file, lookup_name)

    def _static_import_member(
        self, source_file: str, owner: str, name: str, caller_id: str
    ) -> str | None:
        """The method ``import static owner.name`` binds, or None.

        The named type's own declaration answers first, then the one it
        inherits. A nested type's same-named member is neither, so a miss here
        stays a miss instead of falling back to the file's flat symbol table.
        """
        owned = self._file_methods.get(source_file, {}).get((owner, name))
        if owned is not None:
            return owned
        for path, (type_id, *_), _ in self._declared_types_named(owner):
            if path == source_file:
                return self._ancestor_method(type_id, name, caller_id, class_chain_first=True)
        return None

    def _link_imported_aliases(self) -> None:
        """Redirect a module-level alias of an imported name onto its definition.

        ``s = attributes = attrs`` after ``from ._make import attrs`` stands
        for ``_make.attrs``; the same-file pass in ``_index_file`` finds no
        ``attrs`` to link. An ``import x`` binding names a module, so it is
        skipped. Ceiling: ``from pkg import sub`` binds a submodule like a name
        and resolves as the import tier does; calling a module is never valid.
        """
        for path, alias_id, name in self._imported_aliases:
            binding = self._import_bindings.get(path, {}).get(name)
            if binding is None or binding.is_module_alias:
                continue
            target_id = self._imported_symbol(binding, name)
            if (
                target_id is not None
                and target_id != alias_id
                and target_id not in self._non_callable_ids
            ):
                self._alias_to_target[alias_id] = target_id

    def _named_import_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        binding: NamedBinding | None,
    ) -> tuple[bool, ResolvedCall | None]:
        """2a fallback: plain ``_import_names`` (for imports without binding data)."""
        target_name = call.target_name
        name_to_file = self._import_names.get(file_path, {})
        if target_name not in name_to_file or binding:
            return False, None
        source_file = name_to_file[target_name]
        barrel = self._barrel_origins.get(source_file, {})
        if target_name in barrel:
            source_file = barrel[target_name]
        published = self._published(source_file, target_name)
        return self._scoped_import_result(caller_id, call.line, published)

    def _module_star_import_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """The symbol a module-level ``from m import *`` of *file_path* publishes."""
        parsed = self._parsed_files.get(file_path)
        for imp in parsed.imports if parsed else ():
            if imp.scopes is None and "*" in imp.imported_names and imp.resolved_file:
                published = self._published(imp.resolved_file, call.target_name)
                if published is not None:
                    return self._resolved_callable(
                        caller_id, published, 0.85, call.line, "import_merged"
                    )
        return None

    def _merged_import_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """2b: the symbol in any imported file (pre-merged lookup)."""
        target_name = call.target_name
        sym_id = self._merged_symbols_for(file_path).get(target_name)
        # A data member is not callable, here as in tier 3.
        if sym_id is None or sym_id in self._non_callable_ids:
            return None
        # A std-library name is in scope everywhere without an import, so a
        # repo symbol that merely shares it is not what the call site named.
        language = self._language_of(file_path) or ""
        # Except a name a Python ``from m import *`` binds, which is m's own
        # function. Python is asked here alone because its parser drops a
        # literal receiver (``"".join(x).encode()`` reads as a bare
        # ``encode()``), so only the star import tells the two apart.
        if target_name in get_builtin_methods(language) and (
            language != "python" or not self._star_imported(file_path, sym_id)
        ):
            return None
        return ResolvedCall(caller_id, sym_id, 0.85, call.line, "import_merged")

    def _star_imported(self, file_path: str, sym_id: str) -> bool:
        """Does a module-level ``from m import *`` of *file_path* bring in *sym_id*'s file?"""
        source = self._symbol_paths_by_id.get(sym_id)
        parsed = self._parsed_files.get(file_path)
        return any(
            imp.scopes is None and "*" in imp.imported_names and imp.resolved_file == source
            for imp in (parsed.imports if parsed else ())
        )

    def _library_imported_names(self, file_path: str) -> frozenset[str]:
        """The names a Kotlin file binds by importing a JVM library namespace.

        A namespace ``classify_jvm_import`` knows (the JDK, the Kotlin stdlib,
        ``kotlinx``, ``androidx``) counts unless the import resolved into the
        repo, which may be that library. An aliased import binds the alias only.
        """
        names = self._library_names.get(file_path)
        if names is not None:
            return names
        parsed = self._parsed_files.get(file_path)
        kotlin = parsed is not None and parsed.file_info.language == "kotlin"
        imports = parsed.imports if kotlin else ()
        names = frozenset(
            name
            for imp in imports
            if _imports_a_library(imp)
            for name in imp.local_names or [bare_type_name(imp.module_path)]
        ) - {"*"}
        self._library_names[file_path] = names
        return names

    def _repo_wide_free_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Tier 3 and what follows it: answers not grounded in this file or its imports."""
        # Ahead of tier 3: the caller's own hierarchy is better evidence than
        # repo-wide uniqueness, and a JVM package sibling's member never answers.
        inherited = self._implicit_inherited_call(file_path, call, caller_id)
        if inherited is not None:
            return inherited
        hit = self._first_strategy_hit(
            self._strategies_for(file_path).free_fallback, file_path, call, caller_id
        )
        if hit is not None:
            return hit
        return self._global_unique_call(file_path, call, caller_id)

    def _global_unique_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Tier 3: the one declaration of the name repo-wide, only within the same language.

        A C file and a header it includes count as one language (a ``.h`` parses as C++).
        """
        target_name = call.target_name
        # Uniqueness is judged before filtering data members, on purpose: filtering
        # them out first would re-uniquify a name a field and a method share. A
        # symbol the caller cannot name at all is no rival, so that one is dropped.
        candidates = [
            sym_id
            for sym_id in self._global_symbols.get(target_name, ())
            if self._reachable_by_name(file_path, sym_id)
        ]
        if len(candidates) == 1 and candidates[0] != caller_id:
            return self._global_unique_match(
                file_path, call, caller_id, target_name, candidates[0], one_declaration=True
            )

        # An overload set is several declarations under one id, not an ambiguity.
        collapsed = self._collapse_declarations(candidates)
        if len(collapsed) > 1:
            # A C++ class and its own constructors are one construction target.
            constructed = self._cpp_one_constructed_type(collapsed, call)
            collapsed = {constructed} if constructed else collapsed
        if len(candidates) <= 1 or len(collapsed) != 1:
            return None
        only = next(iter(collapsed))
        if only == caller_id or only in self._property_accessor_ids:
            return None
        return self._global_unique_match(file_path, call, caller_id, target_name, only)

    def _reachable_by_name(self, file_path: str, sym_id: str) -> bool:
        """Can a bare name in *file_path* reach *sym_id* with no include in between?

        Not when *sym_id* has internal linkage in another translation unit: a
        ``static`` function in one .c file cannot be linked from any other, nor
        a C++ type or alias declared inside another file's function body. The
        include-grounded tiers need no check, since an included file is part of
        the includer's translation unit. Nor across independent builds
        (``_in_reach_of_build``).
        """
        path = self._symbol_paths_by_id.get(sym_id, "")
        if sym_id in self._tu_local_ids and path != file_path:
            return False
        if path != file_path and self._cpp_function_local(sym_id):
            return False
        return self._in_reach_of_build(file_path, path)

    def _implicit_inherited_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A bare call an ancestor of the caller's class answers.

        A member call on its bare fallback is refused, as in
        ``_enclosing_class_method``.
        """
        lang = self._language_of(file_path)
        if lang not in _IMPLICIT_RECEIVER_LANGUAGES or lang not in _INHERITED_LANGUAGES:
            return None
        if call.receiver_name:
            return None
        sym_id = self._inherited_method(caller_id, call.target_name)
        if sym_id is None:
            return None
        return ResolvedCall(caller_id, sym_id, 0.90, call.line, "enclosing_inherited")

    def _global_unique_match(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        target_name: str,
        candidate: str,
        *,
        one_declaration: bool = False,
    ) -> ResolvedCall | None:
        """Tier 3's gates, applied to the one symbol the name resolves to.

        *one_declaration*: no other declaration of the name is in reach; only
        then may a C caller bind into an included header
        (``_c_included_header_answers``).
        """
        language = self._language_of(file_path) or ""
        if language in _LEXICAL_BARE_NAME_LANGUAGES:
            # Repo-wide uniqueness says nothing about a lexically scoped name.
            return None
        if target_name in get_builtin_methods(language):
            return None
        # C and C++ reach this tier through a translation unit's includes, which
        # may be a header under ``tools/``, so the origin gate is not theirs.
        if candidate in self._non_callable_ids or (
            language not in C_LINKAGE_LANGUAGES and self._ships_into_unshipped(file_path, candidate)
        ):
            # Refused rather than falling through, so this tier can lose an
            # edge but never gain one.
            return None
        caller_lang = symbol_id_language(self._parsed_files, caller_id)
        callee_lang = symbol_id_language(self._parsed_files, candidate)
        if (
            caller_lang
            and callee_lang
            and caller_lang != callee_lang
            and not (
                one_declaration
                and self._c_included_header_answers(file_path, target_name, candidate)
            )
        ):
            return None  # reject cross-language Tier 3 match
        return ResolvedCall(caller_id, candidate, 0.50, call.line, "global_unique")

    def _ships_into_unshipped(self, file_path: str, candidate: str) -> bool:
        """Is *candidate* test, tooling or docs-example code a production caller names?

        Shipped code does not call into those, so a repo-wide name match there
        is some other declaration's namesake (``rows.map(f)`` meeting an e2e
        spec's ``map``). Origins come from the path, as ``path_origin`` gives
        them, plus the traverser's test flag.
        """
        if self._is_test_code(file_path) or path_origin(file_path) != "production":
            return False
        target = self._symbol_paths_by_id.get(candidate, "")
        return self._is_test_code(target) or path_origin(target) in _NOT_CALLED_BY_SHIPPED_CODE

    def _c_included_header_answers(self, file_path: str, name: str, candidate: str) -> bool:
        """Does *candidate*, in a header the C file *file_path* includes, answer *name*?

        A ``.h`` is parsed as C++, so a C caller and its own header look like
        two languages; an include, direct or through other headers, puts the
        header in the caller's translation unit. The name may have at most one
        ``#define`` in the repo, and that one in the candidate's header: the
        parser keeps one ``#if`` arm, so a single symbol does not prove a
        single definition.
        """
        header = self._symbol_paths_by_id.get(candidate, "")
        if self._language_of(file_path) != "c" or not header.lower().endswith(_HEADER_EXTS):
            return False
        if symbol_id_language(self._parsed_files, header) != "cpp":
            return False
        defined_in = self._c_macro_definitions().get(name, [])
        if defined_in and defined_in != [header]:
            return False
        return header in self._c_written_includes(file_path)

    def _c_written_includes(self, file_path: str) -> set[str]:
        """Every file *file_path*'s ``#include``s reach, directly or through headers.

        Only written includes count: a type-use edge in the import map is no
        evidence of one.
        """
        reached = self._c_include_closure.get(file_path)
        if reached is None:
            reached = self._c_include_closure[file_path] = set()
            stack = [file_path]
            while stack:
                parsed = self._parsed_files.get(stack.pop())
                imports = parsed.imports if parsed else ()
                fresh = {imp.resolved_file for imp in imports if imp.resolved_file} - reached
                reached |= fresh
                stack.extend(fresh)
        return reached

    def _c_macro_definitions(self) -> dict[str, list[str]]:
        """``{macro name: the file of each #define}`` over C and C++ sources, read once.

        Read straight from disk: one sweep through the capped source cache would
        evict what the other tiers still read.
        """
        if self._c_macro_files is None:
            found: dict[str, list[str]] = defaultdict(list)
            for path, parsed in self._parsed_files.items():
                if parsed.file_info.language not in ("c", "cpp"):
                    continue
                try:
                    text = Path(parsed.file_info.abs_path).read_text("utf-8", errors="ignore")
                except OSError:
                    continue
                for match in _C_DEFINE_LINE.finditer(text):
                    found[match.group(1)].append(path)
            self._c_macro_files = found
        return self._c_macro_files

    def _resolve_member_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> tuple[bool, ResolvedCall | None]:
        """Resolve receiver.method() calls, as ``(handled, edge)``.

        A handled None is a refusal (the receiver's type is foreign), which a
        bare-name fallback must not overrule.
        """
        receiver_name = call.receiver_name
        method_name = call.target_name
        assert receiver_name is not None

        handled, hit = self._python_local_self_call(file_path, call, caller_id)
        if handled:
            return True, hit
        if self._language_of(file_path) == "python":
            _, local = self._python_local_named(file_path, receiver_name, caller_id, call.line)
            if local is not None:
                method = self._python_class_method(local, method_name)
                if method is None or self._refuses_recursion(method, caller_id, call):
                    return True, None
                return True, ResolvedCall(caller_id, method, 0.93, call.line, "receiver_same_file")

        hit = self._first_strategy_hit(
            self._strategies_for(file_path).constructor, file_path, call, caller_id
        )
        if hit is not None:
            return True, hit

        # Every strategy below ends in a lookup keyed on the method name, so a
        # name the repo declares nowhere cannot resolve.
        if method_name not in self._global_symbols and not self._unindexed_callee_named(
            file_path, method_name
        ):
            return False, None

        strategies = self._strategies_for(file_path)
        if strategies.member_exclusive:
            return True, self._first_strategy_hit(strategies.member, file_path, call, caller_id)

        # A Go local, parameter or ``var`` the body declares is read through its
        # declared type, never as a type name: ``reader.Peek()`` on a
        # ``reader text.Reader`` is the interface's method, not the unexported
        # struct ``reader``'s. Go has no method call on a type name outside a
        # method expression, so the variable reading is the right one.
        if self._go_receiver_is_variable(file_path, call, caller_id):
            hit = self._first_strategy_hit(
                self._strategies_for(file_path).member, file_path, call, caller_id
            )
            if hit is not None:
                return True, hit
            hit = self._unclassed_receiver_call(file_path, call, caller_id)
            if hit is None and self._receiver_type_is_external(file_path, call, caller_id):
                return True, None
            return hit is not None, hit

        # The caller's own file first, ahead of the language strategies: a
        # private inner class here outranks a same-named package sibling.
        own_file = self._file_methods.get(file_path, {}).get((receiver_name, method_name))
        if own_file is not None and own_file != caller_id:
            return True, ResolvedCall(caller_id, own_file, 0.93, call.line, "receiver_same_file")

        # A language may reach a receiver no import statement mentions: a Go
        # package alias spanning several files, a JVM class in the same package.
        hit = (
            self._first_strategy_hit(
                self._strategies_for(file_path).member, file_path, call, caller_id
            )
            or self._module_receiver_call(file_path, call, caller_id)
            or self._crate_root_call(call, caller_id)
        )
        if hit is not None:
            return True, hit

        handled, hit = self._receiver_class_call(file_path, call, caller_id)
        if handled:
            return True, hit

        hit = self._csharp_static_extension_call(file_path, call, caller_id)
        if hit is not None:
            return True, hit

        hit = self._unclassed_receiver_call(file_path, call, caller_id)
        if hit is None and self._receiver_type_is_external(file_path, call, caller_id):
            # The method is the external type's: refused, not left to a name match.
            return True, None
        return hit is not None, hit

    def _python_local_self_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[bool, ResolvedCall | None]:
        """A closure's own ``self`` binding cannot name its enclosing instance, and one
        that a method of a local class does not bind is that of the method around it."""
        receiver = call.receiver_name or ""
        if self._language_of(file_path) != "python" or (
            receiver != "self" and not receiver.startswith("self.")
        ):
            return False, None
        holder = self._python_self_holder(file_path, caller_id)
        if holder is None:
            return False, None
        symbol, scope, left_class = holder
        if symbol.kind != "method" and is_local_definition(symbol):
            return True, self._closure_self_call(file_path, call, caller_id, scope)
        if not left_class:
            return False, None
        handled, hit = self._resolve_member_call(file_path, call, symbol.id)
        return handled, replace(hit, caller_id=caller_id) if hit is not None else None

    def _python_self_holder(
        self, file_path: str, caller_id: str
    ) -> tuple[Symbol, _Scope, bool] | None:
        """The function whose ``self`` the code of *caller_id* reads, its scope, and
        whether a method of a local class lies between."""
        left_class = False
        for symbol, scope in self._python_scopes(file_path, caller_id):
            method = symbol.kind == "method"
            if (
                "self" in scope.first_bound
                or not is_local_definition(symbol)
                or (not method and "self" in scope.escaped)
            ):
                return symbol, scope, left_class
            left_class = left_class or method
        return None

    def _closure_self_call(
        self, file_path: str, call: CallSite, caller_id: str, scope: _Scope
    ) -> ResolvedCall | None:
        """``self.m()`` where *scope*, a closure's, binds ``self``: the method its type names.

        An unread type is a refusal, including for a chained receiver; no
        same-named class method answers instead.
        """
        if "self" in scope.escaped or call.receiver_name != "self":
            return None
        type_name, _, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, "python", "self", call.line
        )
        if type_name is None:
            return None
        if "::" in type_name:
            return self._call_typed_receiver(file_path, call, caller_id, type_name)
        found = self._typed_receiver_target(typing_file, call, caller_id, type_name)
        return self._body_typed_call(caller_id, *found, call.line) if found else None

    def _unindexed_callee_named(self, file_path: str, method_name: str) -> bool:
        """Whether a method ``_global_symbols`` leaves out can be the callee.

        A Go interface method spec, a Rust trait's required method and a C++
        pure virtual are what an interface-typed receiver (``x: &dyn Trait``)
        binds to. A C++ declaration nothing defines is not, so only pure
        virtual names are admitted there. A method of a Python local class is
        left out too, and its own class reaches it.
        """
        language = self._language_of(file_path)
        if language in ("go", "rust"):
            return method_name in self._method_names()
        if language == "python":
            return method_name in self._python_local_methods
        return language == "cpp" and method_name in self._pure_virtual_names()

    def _go_receiver_is_variable(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Whether a Go call's receiver is a typed local, parameter or ``var`` of the caller."""
        receiver_name = call.receiver_name or ""
        if "." in receiver_name or self._language_of(file_path) != "go":
            return False
        return receiver_name in self._declared_types_in(file_path, caller_id, "go")

    def _unclassed_receiver_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A receiver no class name answers: ``self``/``this``, a local or a parameter.

        The fallback strategies ask only once everything above declined.
        """
        return (
            self._self_scope_call(file_path, call, caller_id)
            or self._first_strategy_hit(
                self._strategies_for(file_path).member_fallback, file_path, call, caller_id
            )
            or self._self_inherited_call(file_path, call, caller_id)
        )

    def _module_receiver_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Strategies 1 and 1b: the receiver names an imported module."""
        if self._language_of(file_path) in ("c", "cpp"):
            # An ``#include`` binds no name: a receiver spelled like a header's stem is a value.
            return None
        receiver_name = call.receiver_name
        held = self._module_held_by_local(file_path, caller_id, receiver_name)
        if held is not None:
            hit = self._module_alias_call(file_path, held, call, caller_id)
            if hit is not None:
                return self._body_typed_call(caller_id, hit.callee_id, "import", call.line)
        local = self._import_maps.local_binding(file_path, receiver_name, call.line)
        if local is not None:
            binding, guessed = local
            # A parameter holds what its caller passes, never the module.
            if binding is None or (
                guessed and self._python_parameter_at(file_path, call.line, receiver_name)
            ):
                return None
            module_file = binding.source_file if binding.is_module_alias else None
            name_file = binding.source_file
        else:
            guessed = False
            module_file = self._module_aliases.get(file_path, {}).get(receiver_name)
            name_file = self._import_names.get(file_path, {}).get(receiver_name)
        # Strategy 1: receiver is a module alias (e.g. "import models" → "models.User()")
        if module_file:
            hit = self._module_alias_call(file_path, module_file, call, caller_id)
            return _guessed(hit) if guessed else hit

        # Strategy 1b: receiver in import names (non-alias fallback for backward compat)
        if name_file is None:
            return None
        handled, hit = self._python_imported_name_call(file_path, call, caller_id)
        if not handled:
            published = self._published_by(name_file, receiver_name, call.target_name)
            if published is not None:
                hit = self._resolved_callable(caller_id, published, 0.88, call.line, "module_alias")
            elif self._language_of(file_path) == "python":
                binding = local[0] if local is not None else None
                hit = self._python_from_imported_module_call(
                    file_path, call, caller_id, name_file, binding
                )
        return _guessed(hit) if guessed else hit

    def _python_from_imported_module_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        name_file: str,
        binding: NamedBinding | None,
    ) -> ResolvedCall | None:
        """``util.f()`` after ``from pkg import util``, where *name_file* is the module itself."""
        if binding is None:
            binding = self._import_bindings.get(file_path, {}).get(call.receiver_name)
        if binding is None or self._module_bound(binding) != name_file:
            return None
        return self._module_alias_call(file_path, name_file, call, caller_id)

    def _python_imported_name_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[bool, ResolvedCall | None]:
        """Strategy 1b in Python before its flat lookup, as ``(handled, edge)``.

        A parameter of the import's name holds what its caller passes, so it
        is refused. An imported module-level instance is no module: its
        method is its class's, read through the type, ahead of the file's
        flat last-declared one of that name; a type that does not declare it
        (an inherited library method) leaves the call with no edge. An
        imported class (``from redash.models import User``, re-exported by the
        package) is its own method's owner, read through the re-export: the
        package file's flat last-declared ``all`` is another class's.
        """
        receiver_name = call.receiver_name
        if self._language_of(file_path) != "python":
            return False, None
        if self._python_parameter_at(file_path, call.line, receiver_name):
            return True, None
        method = self._python_imported_class_method(file_path, call, caller_id)
        if method is not None:
            return True, ResolvedCall(caller_id, method, 0.88, call.line, "receiver_import")
        if not self._imports_a_module_value(file_path, receiver_name or ""):
            return False, None
        return self._imported_value_call(file_path, call, caller_id, receiver_name or "")

    def _imported_value_call(
        self, file_path: str, call: CallSite, caller_id: str, name: str
    ) -> tuple[bool, ResolvedCall | None]:
        """``(handled, edge)`` for a method called on a module-level value *name*
        imports: its class's, or none, never another class's. Its type unread,
        the flat lookup answers as it always did only when its file declares
        the method once (of two, last-wins is a guess), and never for a name
        imported twice or rebound through ``global``, which may hold anything."""
        imported = self._imported_instance_type(file_path, caller_id, name, call.line)
        if imported is not None:
            typed = self._resolve_typed_receiver(file_path, call, caller_id)
            return True, typed or self._imported_class_member(imported, call, caller_id)
        if self._imported_name_ambiguous(file_path, name):
            return True, None
        source = self._import_names.get(file_path, {}).get(name, "")
        return self._declared_more_than_once(source, call.target_name), None

    def _declared_more_than_once(self, file_path: str, name: str) -> bool:
        """Whether *file_path* declares more than one symbol named *name*."""
        parsed = self._parsed_files.get(file_path)
        return parsed is not None and sum(s.name == name for s in parsed.symbols) > 1

    def _python_parameter_at(self, file_path: str, line: int, name: str | None) -> bool:
        """Is *name* a parameter of a Python function whose span holds *line*?

        Ceiling: a nested ``def`` or a lambda is no symbol, so its parameters
        are not seen here.
        """
        parsed = self._parsed_files.get(file_path)
        return any(
            symbol.kind in ("function", "method")
            and symbol.start_line <= line <= symbol.end_line
            and name in parameter_names(symbol)
            for symbol in (parsed.symbols if parsed else ())
        )

    def _module_held_by_local(
        self, file_path: str, caller_id: str, receiver_name: str | None
    ) -> str | None:
        """The module file a Python local holds, typed from the call that bound it.

        ``m = load()`` where ``load`` returns a module object
        (``_python_returned_module``).
        """
        if not receiver_name or self._language_of(file_path) != "python":
            return None
        # Typing the body resolves every call it assigns, so ask only where
        # the receiver is one of those names.
        # The answer itself is not memoised: it is asked again while the
        # body's types are still being filled in, and must see the full map.
        span = self._spans_for(file_path).get(caller_id)
        if span is None or not any(
            span[0] <= line <= span[1]
            for line in self._assignment_lines(file_path).get(receiver_name, ())
        ):
            return None
        held = self._declared_types_in(file_path, caller_id, "python").get(receiver_name)
        return held if held in self._parsed_files else None

    def _assignment_lines(self, file_path: str) -> dict[str, list[int]]:
        """``{name: lines}`` of the Python call assignments in the file being resolved."""
        key = ("assignment_lines", file_path, "")
        lines = self._site_memo.get(key)
        if lines is None:
            lines = defaultdict(list)
            for a in self._call_assignments_for(file_path, "python"):
                lines[a.name].append(a.line)
            self._site_memo[key] = lines
        return lines

    def _module_alias_call(
        self,
        file_path: str,
        module_file: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        method_name = call.target_name
        # Where the alias can only name a module, ``log.message()`` reaches the
        # module's own ``message``, never a same-named method of a class in it.
        top_level = self._language_of(file_path) in _MODULE_ONLY_ALIAS_LANGUAGES
        if top_level:
            published = self._published(module_file, method_name, top_level=True)
        else:
            published = self._published_by(module_file, call.receiver_name, method_name)
        if published is not None:
            return self._resolved_callable(caller_id, published, 0.88, call.line, "module_alias")
        # A namespace over a barrel declares nothing of its own, so chase the
        # re-export map, keyed on the name the declaring file uses: the
        # re-export may rename, and the map records only the file.
        origin = self._barrel_origins.get(module_file, {}).get(method_name)
        if origin is None or origin == module_file:
            return None
        binding = self._import_bindings.get(module_file, {}).get(method_name)
        declared_name = (binding.exported_name if binding else None) or method_name
        published = self._published(origin, declared_name, top_level=top_level)
        return self._resolved_callable(caller_id, published, 0.88, call.line, "module_alias")

    def _crate_root_call(self, call: CallSite, caller_id: str) -> ResolvedCall | None:
        """Strategy 1c: Rust crate-scoped reference (e.g. ``my_crate::module``).

        The receiver is a crate name, the target is a symbol in that crate's lib.rs.
        """
        crate_src = self._get_rust_crate_src().get(call.receiver_name)
        if not crate_src:
            return None
        for root_file in ("lib.rs", "main.rs"):
            crate_root = f"{crate_src}/{root_file}"
            root_syms = self._file_symbols.get(crate_root, {})
            if call.target_name in root_syms:
                target = root_syms[call.target_name]
                if target in self._non_callable_ids:
                    return None
                return ResolvedCall(caller_id, target, 0.88, call.line, "crate_root")
        return None

    def _receiver_class_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> tuple[bool, ResolvedCall | None]:
        """Strategies 2 and 2b, as ``(handled, edge)``.

        The receiver names a class that declares the method: in this file, in
        an imported one, or anywhere at all.
        """
        receiver_name = call.receiver_name
        match = self._receiver_pair_match(file_path, (receiver_name, call.target_name))
        if match is None or match[1] == "global":
            imported = self._python_imported_class_method(file_path, call, caller_id)
            if imported is not None:
                return True, ResolvedCall(caller_id, imported, 0.88, call.line, "receiver_import")
        if match is None:
            return False, None
        sym_id, tier = match
        if tier == "same_file":
            return True, ResolvedCall(caller_id, sym_id, 0.93, call.line, "receiver_same_file")
        if tier == "import":
            return True, ResolvedCall(caller_id, sym_id, 0.88, call.line, "receiver_import")
        if self._answers_for_a_foreign_type(file_path, receiver_name):
            return True, None
        return True, ResolvedCall(caller_id, sym_id, 0.75, call.line, "receiver_global")

    def _python_imported_class_method(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> str | None:
        """The method ``Class.method()`` reaches on the class a Python import binds.

        The bare ``Class(...)`` follows the import through package re-exports
        (``from pkg import Ref`` where ``pkg/__init__.py`` re-exports it), and
        so does this: the merged-import view holds only the imported file's own
        methods, so without it the call fell to the repo-wide pair match. The
        class must declare or inherit the method. A name only function-body
        imports bind is not bound here.
        """
        receiver_name = call.receiver_name
        if self._language_of(file_path) != "python":
            return None
        local = self._import_maps.local_binding(file_path, receiver_name, call.line)
        if local is not None and local[1]:
            return None
        binding = (
            local[0]
            if local is not None
            else self._import_bindings.get(file_path, {}).get(receiver_name)
        )
        # ``import pkg.mod as Ref`` names a module, never the class ``Ref`` in it.
        if binding is None or binding.member_of or binding.is_module_alias:
            return None
        if self._python_name_rebound(file_path, caller_id, receiver_name):
            return None
        class_id = self._imported_symbol(binding, receiver_name)
        symbol = self._symbols_by_id.get(class_id) if class_id else None
        if symbol is None or symbol.kind != "class":
            return None
        class_file = self._symbol_paths_by_id.get(class_id, "")
        method = self._static_import_member(class_file, symbol.name, call.target_name, caller_id)
        return self._callable_or_none(method)

    def _python_name_rebound(self, file_path: str, caller_id: str, name: str) -> bool:
        """Does the caller's own body make *name* a parameter or a local?

        Then the import does not bind it there. Read off the signature and the
        body text (``name =``, ``name: T =``, ``for name in``, ``as name``).
        Ceiling: a nested function's own binding of the name counts too, which
        only declines an edge.
        """
        key = ("name_rebound", caller_id, name)
        found = self._site_memo.get(key)
        if found is None:
            found = self._site_memo[key] = self._reads_name_rebound(file_path, caller_id, name)
        return found

    def _reads_name_rebound(self, file_path: str, caller_id: str, name: str) -> bool:
        """``_python_name_rebound`` read off the caller's signature and body."""
        symbol = self._symbols_by_id.get(caller_id)
        span = self._spans_for(file_path).get(caller_id)
        if symbol is None or span is None:
            return False
        word = re.escape(name)
        # A parameter: the name inside the signature's parentheses, not as a
        # dotted annotation (``x: Ref.Kind``).
        if re.search(rf"\([^)]*(?<![\w.]){word}\b(?!\s*\.)", symbol.signature):
            return True
        lines = self._lines_of(file_path)[span[0] : span[1]]
        bound = re.compile(rf"^\s*{word}\s*(?::[^=]+)?=(?!=)|\bfor\s+{word}\b|\bas\s+{word}\b")
        return any(bound.search(line) for line in lines)

    def _self_scope_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Strategy 3: receiver is "self" or "this", so look in the same class.

        Only the caller's own file, or a sibling fragment of a partial class,
        can hold the match, so index straight into those instead of scanning
        every file's method dict.
        """
        if not (
            self._is_self_receiver(file_path, call.receiver_name)
            or self._is_python_cls_receiver(file_path, call.receiver_name, caller_id)
        ):
            return None
        enclosing = None
        if self._language_of(file_path) == "python":
            enclosing = self._symbols_by_id.get(self._caller_class_id(caller_id))
        if enclosing is not None and is_local_definition(enclosing):
            sym_id = self._declares(enclosing.id, call.target_name)
        else:
            caller_class = enclosing.name if enclosing else _extract_class_from_symbol_id(caller_id)
            if not caller_class:
                return None
            sym_id = self._file_methods.get(file_path, {}).get(
                (caller_class, call.target_name)
            ) or self._partial_fragment_member(file_path, caller_id, call)
        if sym_id is None or self._refuses_recursion(sym_id, caller_id, call):
            return None
        # The caller itself is recursion, answered here so it never reaches an ancestor.
        return ResolvedCall(caller_id, sym_id, 0.95, call.line, "self_scope")

    def _is_self_receiver(self, file_path: str, receiver_name: str | None) -> bool:
        """Whether a receiver names the enclosing class's own instance.

        VB.NET spells it ``Me``, and ``MyClass`` for a call that skips an
        override, in any case since the language is case-insensitive. Asked
        of VB.NET files only: elsewhere ``Me`` is an ordinary identifier.
        """
        if receiver_name in ("self", "this"):
            return True
        return (
            receiver_name is not None
            and receiver_name.lower() in _VBNET_SELF_RECEIVERS
            and self._language_of(file_path) == "vbnet"
        )

    def _is_python_cls_receiver(
        self, file_path: str, receiver_name: str | None, caller_id: str
    ) -> bool:
        """Whether ``cls`` names the caller's own class, as ``self`` names its instance.

        Only when ``cls`` is the first parameter of a method that is not a
        ``@staticmethod``: a classmethod, ``__new__``, ``__init_subclass__``.
        A ``cls`` written later (``def register(self, cls)``) is another class,
        and so is a metaclass method's ``cls`` (a class the metaclass made),
        except in its ``__new__`` and ``__prepare__``.
        """
        if receiver_name != "cls" or self._language_of(file_path) != "python":
            return False
        caller = self._symbols_by_id.get(caller_id)
        if caller is None or caller.parent_name is None:
            return False
        if any(decorator_base(d) == "staticmethod" for d in caller.decorators):
            return False
        if _PY_CLS_FIRST_PARAM.match(caller.signature) is None:
            return False
        if self._python_body_binds(file_path, caller_id, _CLS_REBOUND):
            return False
        return caller.name in _PY_METACLASS_OWN_CLS or not self._python_metaclass(
            self._caller_class_id(caller_id)
        )

    def _python_body_binds(self, file_path: str, caller_id: str, bound: re.Pattern[str]) -> bool:
        """Whether a line of the caller's body after its ``def`` line matches *bound*."""
        span = self._spans_for(file_path).get(caller_id)
        if span is None:
            return False
        return any(bound.search(line) for line in self._lines_of(file_path)[span[0] : span[1]])

    def _python_metaclass(self, class_id: str) -> bool:
        """Whether *class_id* or an ancestor names ``type`` or a ``...Meta`` class as a base.

        Read off each class's header line: heritage leaves the builtin ``type``
        out. Ceiling: a metaclass whose bases name neither is missed.
        """
        for node in (class_id, *self._ancestors_of(class_id)):
            symbol = self._symbols_by_id.get(node)
            path = self._symbol_paths_by_id.get(node)
            lines = self._lines_of(path) if symbol is not None and path else []
            if 0 < getattr(symbol, "start_line", 0) <= len(lines) and _names_metaclass_base(
                lines[symbol.start_line - 1]
            ):
                return True
        return False

    def _self_inherited_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Strategy 3, continued: the method may be inherited.

        Strategy 3 can only see the caller's own class in the caller's own
        file. Asked last so it can add an edge and never displace one.
        """
        if call.receiver_name not in ("self", "this") and not self._is_python_cls_receiver(
            file_path, call.receiver_name, caller_id
        ):
            return None
        if self._language_of(file_path) == "cpp":
            if call.receiver_name != "this":
                return None
            return self._cpp_class_member_call(file_path, call, caller_id, bare=False)
        if self._language_of(file_path) not in _INHERITED_LANGUAGES:
            return None
        sym_id = (
            self._python_inherited_method(caller_id, call.target_name)
            if self._language_of(file_path) == "python"
            else self._inherited_method(caller_id, call.target_name)
        )
        if sym_id is None:
            return None
        return ResolvedCall(caller_id, sym_id, 0.90, call.line, "self_inherited")

    def _language_of(self, file_path: str) -> str | None:
        parsed = self._parsed_files.get(file_path)
        return parsed.file_info.language if parsed else None

    def _receiver_pair_match(
        self,
        file_path: str,
        key: tuple[str, str],
        spelled: str | None = None,
    ) -> tuple[str, str] | None:
        """The symbol a ``(class, method)`` pair names, and the scope that held it.

        No class declares the pair unless the global method index holds it, and
        that check also keeps the merged-import view from being built for a
        pair that cannot be in it. *spelled* is the type as the call site
        wrote it when that carries a C# arity (``Policy`1``) the key drops.
        """
        if key not in self._global_methods:
            return None

        file_methods = self._file_methods.get(file_path, {})
        if key in file_methods:
            return file_methods[key], "same_file"

        merged_methods = self._merged_methods_for(file_path)
        if key in merged_methods:
            return merged_methods[key], "import"

        # An Apex type is one its project reaches (a strategy answers that), never repo-wide.
        if self._language_of(file_path) == "apex":
            return None
        return self._repo_wide_method(key, spelled or key[0], file_path)

    def _repo_wide_method(
        self, key: tuple[str, str], spelled: str, caller_file: str | None = None
    ) -> tuple[str, str] | None:
        """The global tier: the one method *key* can name anywhere, or None.

        Nothing at this scope tells two same-named types apart, so it answers
        only when one repository type can be meant and one method of it
        matches. Otherwise a call on one project's ``MainWindow`` binds to
        whichever ``MainWindow`` sorts first, even one that merely inherits
        the method. A file declaring only a type the call cannot mean (another
        arity of a C# generic) holds no candidate; any other file, including
        one with no type of that name (a trait ``impl``, an out-of-line C++
        body), still does.
        """
        bare, _, arity = spelled.partition("`")
        declared = self._declared_types_named(bare)
        meant = {identity for _, identity, count in declared if count == int(arity or 0)}
        if len(meant) > 1:
            return None
        owners: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        for path, identity, _ in declared:
            owners[path].add(identity)
        candidates = self._collapse_declarations(
            [
                sym_id
                for path, sym_id in self._global_methods[key]
                if len(owners.get(path, ())) != 1 or owners[path] <= meant
            ]
        )
        if len(candidates) > 1 and caller_file is not None:
            # Copies of one Go method across build-variant files are one method.
            chosen = self._go_variant_choice(caller_file, candidates)
            candidates = {chosen} if chosen else candidates
        if len(candidates) != 1:
            return None
        return next(iter(candidates)), "global"

    def _declared_types_named(self, name: str) -> list[tuple[str, tuple[str, ...], int]]:
        """``(file, identity, arity)`` for each repository type declared as *name*.

        The fragments of one ``partial`` type share an identity, headed by the
        first fragment's type id: callers read ``identity[0]`` as a symbol id.
        A forward declaration and a Rust ``impl`` block declare no type.
        """
        found = self._declared_types.get(name)
        if found is not None:
            return found
        found = []
        partial_heads: dict[tuple[str, ...], str] = {}
        for sym_id in self._global_symbols.get(name, ()):
            symbol = self._symbols_by_id[sym_id]
            if symbol.kind not in _TYPE_KINDS or symbol.kind == "impl" or symbol.is_declaration:
                continue
            path = self._symbol_paths_by_id[sym_id]
            arity = symbol.type_parameter_count or 0
            fragments = self._partial_fragments.get((path, name))
            head = partial_heads.setdefault(fragments, sym_id) if fragments else sym_id
            found.append((path, (head, str(arity)), arity))
        self._declared_types[name] = found
        return found

    def _answers_for_a_foreign_type(self, file_path: str, receiver_name: str) -> bool:
        """Is the repo-wide tier about to answer a call on a type we do not own?

        Asked only of the ``global`` tier, which answers whenever the
        repository declares one type of that name with the method. A
        repository that writes ``impl Trait for Vec<Entity>`` declares a
        ``Vec::new``, and without this every ``Vec::new()`` in the tree would
        bind to it. The narrower tiers are grounded in the caller's own file or
        its imports and are left alone.
        """
        if receiver_name not in get_external_receiver_types(self._language_of(file_path) or ""):
            return False
        return receiver_name not in self._names_rebound_from_a_repo_package(file_path)

    def _names_rebound_from_a_repo_package(self, file_path: str) -> frozenset[str]:
        """Names this file imports from one of the repository's own packages.

        A file writing ``use my_crate::collections::HashMap`` means its own
        ``HashMap``, so the refusal above must not fire; only the import list
        separates that from ``use std::collections::HashMap``.

        Read off the raw import statements because a rust import resolves to no
        repository file, so ``_import_names`` cannot answer. A language with
        ``external_receiver_types`` but no workspace index would refuse where
        it should exempt.
        """
        cached = self._repo_rebound_names.get(file_path)
        if cached is not None:
            return cached

        packages = self._get_rust_crate_src()  # keys are already `-`-normalised
        found: set[str] = set()
        parsed = self._parsed_files.get(file_path)
        for imp in parsed.imports if parsed and packages else ():
            head = imp.module_path.split("::")[0].replace("-", "_")
            if head in packages:
                found.update(n for n in (imp.local_names or ()) if n)

        names = frozenset(found)
        _store_capped(self._repo_rebound_names, file_path, names, _SOURCE_CACHE_FILES)
        return names


def _index_bare_name(
    sym: Symbol, index_id: str, file_syms: dict[str, str], top_level: dict[str, str]
) -> None:
    """Index *sym* under its bare name in one file's flat and top-level tables."""
    if sym.is_declaration:
        # A declaration must never displace a definition already
        # indexed under this name — a .cpp that forward-declares a
        # helper above its own body holds both.
        #
        # A method declaration stays out: this index answers
        # unqualified lookups from importing files, and no bare name
        # can legally reach a method. The (class, method) index
        # still takes it.
        if sym.parent_name is None:
            file_syms.setdefault(sym.name, index_id)
            top_level.setdefault(sym.name, index_id)
        return
    if sym.kind in _EXTENSION_KINDS:
        return
    # Top-level symbols and methods. An anonymous class member stays out: only
    # its own class body names it bare, through the (class, method) index. It
    # is never top-level, so ``top_level`` needs no such check.
    if not is_anonymous_member(sym):
        file_syms[sym.name] = index_id
    if sym.parent_name is None:
        top_level[sym.name] = index_id


def _free_function_taking(symbol: Symbol | None, call: CallSite) -> bool:
    """Is *symbol* a free function that can take *call*'s arguments?"""
    if symbol is None or symbol.kind not in _FUNCTION_KINDS or symbol.parent_name is not None:
        return False
    return _could_recurse(symbol, call.argument_count)


def _shared_definition_ids(parsed_files: dict[str, ParsedFile]) -> frozenset[str]:
    """Ids more than one definition answers to (twins, generic or trait overloads)."""
    defined = Counter(
        symbol.id
        for parsed in parsed_files.values()
        for symbol in parsed.symbols
        if not symbol.is_declaration
    )
    return frozenset(sym_id for sym_id, count in defined.items() if count > 1)


def _own_member_call(caller_id: str, own: str, call: CallSite) -> ResolvedCall:
    """An anonymous class body's call to its own member *own*, before any flat name.

    A same-file top-level function of the name included. *own* may be the
    caller itself: recursion.
    """
    return ResolvedCall(caller_id, own, 0.95, call.line, "same_file")


def _name_pattern(name: str, *, call: bool) -> re.Pattern[str]:
    """*name* as a word, followed by its argument list (generics allowed) when *call*."""
    tail = r"\s*(?:<[^<>()]*>\s*)?\(" if call else ""
    return re.compile(rf"\b{re.escape(name)}\b{tail}")


def _written_bare(lines: list[str], caller: Symbol, call: CallSite) -> bool:
    """Does *call*'s line call its name with no receiver or qualifier before it?

    The caller's own declaration names it too and is not a call: the first
    line from the caller's start that names it before ``(``, ``:`` or ``=``
    holds the declaration, so ``const f: T = (`` is one as well as ``f(``.
    """
    if not 0 < call.line <= len(lines):
        return False
    pattern = _name_pattern(call.target_name, call=True)
    declared = _declaration_pattern(call.target_name)
    text = lines[call.line - 1]
    found = list(pattern.finditer(text))
    declaration = next(
        (
            (i + 1, hit.start())
            for i in range(caller.start_line - 1, call.line)
            if (hit := declared.search(lines[i]))
        ),
        None,
    )
    if declaration is not None and declaration[0] == call.line:
        found = [m for m in found if m.start() != declaration[1]]
    return any(_unqualified(text[: m.start()]) for m in found)


def _declaration_pattern(name: str) -> re.Pattern[str]:
    """*name* as a word before its parameters, a type annotation or an assignment."""
    return re.compile(rf"\b{re.escape(name)}\b\s*(?:<[^<>()]*>\s*)?[(:=]")


_C_DEFINE_LINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)", re.MULTILINE)

# An all-caps macro around a call (``FMT_POSIX_CALL(dup(fd))``) may rewrite it,
# typically into ``::dup``.
_MACRO_OPENING = re.compile(r"\b[A-Z][A-Z0-9_]+\s*\([^()]*$")


def _called_bare_on_line(lines: list[str], call: CallSite) -> bool:
    """Does *call*'s line call its name with no receiver or path before it?

    Char literals, strings and a trailing ``//`` comment are blanked first; a turbofish
    (``bar::<Vec<u8>>()``) still reads as a call.
    """
    if not 0 < call.line <= len(lines):
        return False
    text = lines[call.line - 1]
    for pattern, blank in (
        (_CHAR_LITERAL, "' '"),
        (_STRING_LITERAL, '""'),
        (_RUST_LINE_COMMENT, ""),
    ):
        text = pattern.sub(blank, text)
    called = re.compile(rf"\b{re.escape(call.target_name)}\b\s*(?:::\s*<|\()")
    return any(
        not text[: m.start()].rstrip().endswith((".", "::", "->")) for m in called.finditer(text)
    )


_STRING_LITERAL = re.compile(r'"(?:\\.|[^"\\])*"')
_RUST_LINE_COMMENT = re.compile(r"//.*$")
# A char literal, blanked first: ``'"'`` would otherwise open a string.
_CHAR_LITERAL = re.compile(r"'(?:\\.|[^'\\])'")


def _unqualified(before: str) -> bool:
    """Is a name preceded by *before* written with no receiver, qualifier or macro around it?"""
    return not before.rstrip().endswith((".", "::", "->")) and not _MACRO_OPENING.search(before)


def _declared_explicitly(lines: list[str], caller: Symbol, name: str) -> bool:
    """Is the caller declared under a qualified name, ``Owner.name(``?"""
    pattern = _name_pattern(name, call=True)
    for line in lines[caller.start_line - 1 : caller.end_line]:
        found = pattern.search(line)
        if found is not None:
            return line[: found.start()].rstrip().endswith(".")
    return False


def _imports_name(lines: list[str], caller: Symbol, name: str) -> bool:
    """Does the caller's body import *name* (``from m import name``), shadowing itself?"""
    pattern = _name_pattern(name, call=False)
    body = lines[caller.start_line : caller.end_line]
    return any("import" in line.split() and pattern.search(line) for line in body)


def _rivals_a_class_method(symbol_id: str) -> bool:
    """Another class's ordinary method — the one shape that proves last-wins.

    Not a top-level function (Kotlin and C++ put these beside classes, and a
    bare call may genuinely mean one) and not a constructor (name equals its
    parent's), which ``new Entry()`` should reach even inside a class nesting
    its own ``Entry``.
    """
    parts = symbol_id.split("::")
    return len(parts) >= 3 and id_segment_name(parts[-1]) != id_segment_name(parts[-2])


def _names_metaclass_base(header: str) -> bool:
    """Whether a one-line class header lists a metaclass among its bases.

    A ``metaclass=`` keyword names the class's metaclass, not a base. Ceiling:
    a base list spanning lines is not read.
    """
    found = _PY_CLASS_BASES.match(header)
    bases = found.group(1).split(",") if found else []
    return any("=" not in b and _PY_METACLASS_BASE.fullmatch(b.strip()) for b in bases)


def _extract_class_from_symbol_id(symbol_id: str) -> str | None:
    """The parent from a symbol ID like 'path::ClassName::method'.

    Every segment between path and name, the key ``_file_methods`` uses: an
    anonymous class or enum-constant body spans several (``Op::PLUS``).
    """
    parts = symbol_id.split("::")
    if len(parts) >= 3:
        return "::".join(parts[1:-1])
    return None
