"""Per-language call strategies mixed into ``CallResolver``.

Each resolves what a language-neutral tier cannot: package siblings, build
targets and crate roots that no import statement names.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Protocol

from .call_inheritance import _EXTERNAL_PREFIX
from .call_overload_selection import C_LINKAGE_LANGUAGES, _overload_phase, is_cpp_header
from .call_receiver_typing import (
    _BODY_TYPE_CACHE_ENTRIES,
    _FUNCTION_KINDS,
    _TYPE_KINDS,
    _store_capped,
)
from .extractors.tcl import tcl_scope
from .lang_helpers.kotlin_lambdas import in_lambda
from .lang_helpers.preproc_twins import defined_under_condition, macros_an_include_replaces
from .language_data import get_builtin_calls
from .languages.perl_packages import PerlImport, PerlPackageIndex
from .languages.receiver_types import dart_named_constructors
from .languages.tcl_sources import TclSourceIndex
from .models import CallSite, NamedBinding, ParsedFile, Symbol
from .open_calls import Undecided
from .resolved_call import ResolvedCall
from .resolvers.jvm_gradle import (
    SourceSetGraph,
    build_source_set_graph,
    declaration_rank,
    source_set_dir,
)
from .resolvers.perl import is_perl_pragma
from .return_types import signature_parameter_range
from .source_text import source_bytes
from .symbol_identity import outer_scope
from .type_engine.stored_reads import READS_KEPT
from .type_names import bare_type_name, dotted_type_segments

if TYPE_CHECKING:
    from .resolvers.rust_workspace import CargoWorkspaceIndex


class CallEngine(Protocol):
    """Answers every call of one language in place of the tiers."""

    def edges(self, file_path: str, call: CallSite) -> tuple[ResolvedCall, ...]:
        """The repo symbols *call* reaches; empty when it leaves the repo or is not known."""
        ...

    def undecided(self, file_path: str, call: CallSite) -> Undecided | None:
        """Why *call* has no answer and what it may run, None where it has one or is known
        to leave the repo."""
        ...

    def outside(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        """The full names of what *call* runs outside the repo, none where not known."""
        ...

    def rests_on(self, file_path: str) -> frozenset[tuple[Any, ...]]:
        """The keys of the declarations what was answered for the file rests on."""
        ...


@dataclass(frozen=True, slots=True)
class _LanguageCallStrategies:
    """What a language resolves that the language-neutral tiers cannot.

    ``free`` runs after the same-file tier and before the import tiers;
    ``member`` runs before every receiver strategy; ``member_fallback`` runs
    after all of them, so a strategy there only ever sees a call nothing else
    claimed and can only add an edge. ``constructor`` runs ahead of ``member``,
    even for a name no symbol carries, since a named constructor is no symbol.
    All four stop at the first hit.
    Strategies are named rather than bound so a probe can substitute one.

    ``member_bare_fallback`` lets a member or chained call nothing claimed fall
    back to the bare-name tiers; ``chain_bare_fallback`` withholds that from a
    call chained on another call (``a.b().c()``) alone, which is resolved by
    its inner call's return type or not at all. ``inherited_typed_receiver`` lets a typed
    receiver whose type lacks the method answer with the one ancestor that
    declares it; ``inherited_fields`` lets a receiver be typed from a field an
    ancestor declares. ``member_exclusive`` makes ``member`` the only answer to
    a receiver call, and ``free_exclusive`` makes ``free`` the only answer to a
    bare one: a decline is a refusal, never left to the class- and file-keyed
    tiers, for a language whose scoping those tiers cannot model.

    ``engine`` names the ``CallResolver`` method that builds the language's
    :class:`CallEngine`. With one, no strategy above is asked;
    ``inherited_fields`` still serves external references.
    """

    free: tuple[str, ...] = ()
    constructor: tuple[str, ...] = ()
    member: tuple[str, ...] = ()
    member_fallback: tuple[str, ...] = ()
    member_bare_fallback: bool = True
    chain_bare_fallback: bool = True
    inherited_typed_receiver: bool = False
    inherited_fields: bool = False
    member_exclusive: bool = False
    free_exclusive: bool = False
    engine: str | None = None
    #: Whether a call may be looked up through files that re-export names. An engine that
    #: follows them itself saves the build that map.
    follows_barrels: bool = True


_NO_LANGUAGE_STRATEGIES = _LanguageCallStrategies()

# Languages whose builds are told apart by ``build_roots``.
_BUILD_ROOT_LANGUAGES = frozenset({"dart", "java", "kotlin", "scala", "swift"})

_TYPED_RECEIVER = ("_resolve_typed_receiver",)

# Kotlin Multiplatform's common declaration.
_EXPECT = "expect"


_FRIEND = re.compile(r"\bfriend\b")

_PERL_PACKAGE = re.compile(r"^[A-Za-z_]\w*(?:::\w+)*$")

# Receivers that are the invocant of the sub they appear in, by convention.
_PERL_INVOCANTS = frozenset({"$self", "$class", "$this", "$proto", "shift", "$_[0]", "__PACKAGE__"})

# ``$self->SUPER::m()`` arrives with this receiver (parser/calls.py).
_PERL_SUPER = "SUPER"

# ``ref($self)->m()``: the invocant's class, which dispatches as ``$self`` does.
_PERL_REF = re.compile(r"^ref\s*\(?\s*(\$\w+)\s*\)?$")


@dataclass(frozen=True, slots=True)
class _PerlDispatch:
    package: str
    origin: str
    confidence: float
    inherited_origin: str
    inherited_confidence: float
    is_super: bool = False


def _perl_names_explicitly(imp: PerlImport, name: str) -> bool:
    """Whether *imp* is a ``use`` whose import list names *name*."""
    return not imp.is_require and imp.names is not None and name in imp.names


def _perl_may_export(imp: PerlImport, target: str) -> bool:
    """Whether *imp* is a default ``use`` of a module outside the repo (``use Carp;``).

    Its export list is unknown, so it may bind any name. Pragmas export nothing.
    """
    return (
        not imp.is_require
        and imp.names is None
        and target.startswith(_EXTERNAL_PREFIX)
        and not is_perl_pragma(imp.module)
    )


def _perl_receiver(receiver: str) -> str:
    referenced = _PERL_REF.match(receiver)
    if referenced and referenced.group(1) in _PERL_INVOCANTS:
        return referenced.group(1)
    return receiver



_TCL_CONFIDENCE = {
    "enclosing_class": 0.95,
    "same_file": 0.95,
    "scoped_name": 0.93,
    "import_merged": 0.85,
    "global_unique": 0.50,
}


def _tcl_lookup_order(current: str | None, qualifier: str | None) -> tuple[str | None, ...]:
    """The namespaces a Tcl command is looked up in, first match wins; None is global."""
    if qualifier is not None and qualifier.startswith("::"):
        return (qualifier.strip(":") or None,)
    if qualifier is not None:
        nested = f"{current}::{qualifier}" if current else qualifier
        return tuple(dict.fromkeys((nested, qualifier)))
    return tuple(dict.fromkeys((current, None)))


def _tcl_origins(namespace: str | None) -> tuple[str, str, str]:
    """The origin a proc found in this file, a sourced file, or repo-wide is reported as."""
    if namespace is None:
        return ("same_file", "import_merged", "global_unique")
    return ("scoped_name", "scoped_name", "scoped_name")


def _tcl_pick(
    found: list[tuple[str, str]],
    file_path: str,
    sourced: frozenset[str],
    origins: tuple[str, str, str],
) -> tuple[str, str] | None:
    """The one candidate in this file, else in a sourced file, else repo-wide."""
    for tier, keep in enumerate((lambda p: p == file_path, lambda p: p in sourced, lambda _p: True)):
        ids = {sym_id for path, sym_id in found if keep(path)}
        if len(ids) == 1:
            return next(iter(ids)), origins[tier]
        if ids:
            return None
    return None
def member_head_flags(lines: list[str], symbol: Symbol) -> tuple[bool, bool]:
    """How a C++ member function's first line reads: ``(outside its class, qualified)``.

    Outside its class: a ``friend``, or a ``#define`` written in a class body.
    Qualified: the line writes ``Owner::name``.
    """
    head = lines[symbol.start_line - 1] if 0 < symbol.start_line <= len(lines) else ""
    outside = bool(_FRIEND.search(head)) or head.lstrip().startswith("#")
    return outside, f"::{symbol.name}" in head


def _is_member_function(symbol: Symbol | None) -> bool:
    """A method other than a constructor, which a bare call may still name."""
    return (
        symbol is not None
        and symbol.kind == "method"
        and bool(symbol.parent_name)
        and symbol.name != bare_type_name(symbol.parent_name or "")
    )


#: The kinds of symbol a C or C++ ``name(..)`` runs: a function or function macro, an object
#: macro standing for one, a variable holding one.
_CPP_CALLED_KINDS = frozenset({"function", "variable", "constant"})


def _is_unqualified(call: CallSite) -> bool:
    """Is *call* written ``name(..)``, with no receiver and no scope?"""
    return not (call.receiver_name or call.receiver_call is not None or call.scope_name)


def _is_std_scope(scope: str) -> bool:
    return scope == "std" or scope.startswith("std::")


def _is_free_function(symbol: Symbol | None) -> bool:
    """A function outside every class, not a macro body (``TEST_F``) that may sit in one."""
    return (
        symbol is not None
        and symbol.kind == "function"
        and not symbol.parent_name
        and not symbol.name.isupper()
    )


def _gradle_script_receiver(path: str) -> str | None:
    """The ``this`` a Gradle Kotlin script's own code runs with."""
    if not path.endswith(".gradle.kts"):
        return None
    return "Settings" if path.rpartition("/")[2] == "settings.gradle.kts" else "Project"


_JVM_STRATEGIES = _LanguageCallStrategies(
    free=("_resolve_jvm_same_package",),
    member=("_resolve_jvm_receiver_same_package",),
)

# C++ reaches the typed fallback and registers no `member` strategy, so an
# `obj->m()` is looked for in the caller's own file, in what it includes, and
# then in the global pair index. `c` shares this object and is excluded a layer
# up instead: it is absent from `_LANGUAGE_PATTERNS`, and a struct declares no
# method for the pair index to hold. A field a base class declares types a
# receiver as an own one does (``lexer_.ReadToken()`` in a derived parser).
_CPP_STRATEGIES = _LanguageCallStrategies(
    free=("_resolve_cpp_scoped_call", "_resolve_cpp_included_call", "_resolve_cpp_same_target"),
    member_fallback=_TYPED_RECEIVER,
    inherited_fields=True,
)

# Rust's crate-root strategy is deliberately absent: it runs for every language
# today, and gating it here would drop crate-name receivers in mixed repos.
_LANGUAGE_CALL_STRATEGIES: dict[str, _LanguageCallStrategies] = {
    # Go's package tier runs first and claims ``pkg.Func()`` outright, so a
    # package qualifier never reaches the typed fallback.
    "go": _LanguageCallStrategies(
        free=("_resolve_go_same_package",),
        member=("_resolve_go_package_call", "_resolve_go_package_var_call"),
        member_fallback=_TYPED_RECEIVER,
    ),
    # Kotlin shares the JVM tiers and the typed-receiver fallback. Java takes
    # the uniqueness-gated package tier, Kotlin the open one; see
    # ``_resolve_java_same_package_unique`` for why that is a language rule.
    # A Java member call never reaches the bare-name tiers: measured on jsoup
    # and gson, they bound such calls at 0.38 site precision. Kotlin is
    # unmeasured, so it keeps both defaults.
    "java": replace(
        _JVM_STRATEGIES,
        free=("_resolve_java_same_package_unique",),
        member=("_resolve_java_member_type_call", "_resolve_jvm_receiver_same_package"),
        member_fallback=_TYPED_RECEIVER,
        member_bare_fallback=False,
        inherited_typed_receiver=True,
        inherited_fields=True,
    ),
    # A chained call keeps no bare-name fallback: ``.send()`` on a result the
    # return type does not type is not the repo's ``send``.
    "kotlin": replace(
        _JVM_STRATEGIES,
        member=("_resolve_kotlin_labelled_this", *_JVM_STRATEGIES.member),
        member_fallback=_TYPED_RECEIVER,
        chain_bare_fallback=False,
        inherited_typed_receiver=True,
    ),
    "csharp": _LanguageCallStrategies(
        inherited_fields=True,
        engine="_csharp_engine",
    ),
    "php": _LanguageCallStrategies(engine="_php_engine"),
    "python": _LanguageCallStrategies(engine="_python_engine"),
    "gdscript": _LanguageCallStrategies(engine="_gdscript_engine"),
    # Swift and Dart register the fallback: neither has a package tier of its
    # own, so a typed receiver is looked for in the caller's file, in what the
    # file imports, and then in the global pair index. A Dart chained call is
    # resolved by its inner call's return type or not at all: on pub its bare
    # name bound `File(p).statSync()` and `.then()` to repo functions. The
    # flag reaches chains only, since no Dart member call has a bare twin.
    "swift": _LanguageCallStrategies(member_fallback=_TYPED_RECEIVER),
    "dart": _LanguageCallStrategies(
        constructor=("_resolve_dart_named_constructor",),
        member_fallback=_TYPED_RECEIVER,
        member_bare_fallback=False,
    ),
    # TypeScript's typed fallback also walks a dotted receiver's fields. A chained
    # call is typed by its inner call's return type or not at all:
    # ``db.selectFrom(t).execute()`` on a library builder is not the repo's ``execute``.
    "typescript": _LanguageCallStrategies(
        member_fallback=_TYPED_RECEIVER, chain_bare_fallback=False
    ),
    # JavaScript has no return types to type the inner call with, so a chain binds nothing.
    "javascript": _LanguageCallStrategies(chain_bare_fallback=False),
    # The type engine answers every Rust call: paths, methods and chains.
    "rust": _LanguageCallStrategies(engine="_rust_engine", follows_barrels=False),
    "cpp": _CPP_STRATEGIES,
    "c": _CPP_STRATEGIES,
    # Pascal types a field, parameter or local (``FToast: TToast``); a typed
    # receiver whose class lacks the method answers with the ancestor that
    # declares it, and a field may be declared by an ancestor too.
    "pascal": _LanguageCallStrategies(
        member_fallback=_TYPED_RECEIVER,
        inherited_typed_receiver=True,
        inherited_fields=True,
    ),
    # A Perl package is a file region, not a class: a bare name means the
    # caller's package or what a ``use`` in it imported, and dispatch walks
    # ``@ISA`` in its own order. The Perl strategies alone answer both.
    "perl": _LanguageCallStrategies(
        free=("_resolve_perl_bare_call",),
        member=("_resolve_perl_method_call",),
        member_exclusive=True,
        free_exclusive=True,
    ),
    # Apex resolves type names in its project namespace; no bare-name fallback (Java's rule).
    # A Tcl command resolves through namespaces: the caller's, then global.
    "tcl": _LanguageCallStrategies(free=("_resolve_tcl_command",), free_exclusive=True),
    "apex": _LanguageCallStrategies(
        free=("_resolve_apex_namespace_type",),
        member=("_resolve_apex_receiver_type",),
        member_fallback=_TYPED_RECEIVER,
        member_bare_fallback=False,
        inherited_typed_receiver=True,
        inherited_fields=True,
    ),
    # A Ruby constant resolves through the Zeitwerk index, as an import would:
    # ``Foo.new`` runs ``Foo#initialize`` and ``FooJob.perform_later`` runs
    # ``FooJob#perform``. A receiver named after a model (``@conversation``)
    # is typed by that Rails convention, after every other tier declined.
    "ruby": _LanguageCallStrategies(
        constructor=("_resolve_ruby_constant_call",),
        member_fallback=("_resolve_ruby_conventional_receiver",),
    ),
}

# Class-level calls that run an instance method of the receiver class.
# ActiveJob (``perform_later``/``perform_now``) and Sidekiq (``perform_async``,
# ``perform_in``, ``perform_at``) enqueue or run ``perform``.
_RUBY_CLASS_CALL_TARGETS: dict[str, str] = {
    "new": "initialize",
    "perform_later": "perform",
    "perform_now": "perform",
    "perform_async": "perform",
    "perform_in": "perform",
    "perform_at": "perform",
}

# ``conversation`` / ``@conversation`` / ``@@conversation``: a snake_case name.
_RUBY_CONVENTIONAL_RECEIVER = re.compile(r"^@{0,2}([a-z][a-z0-9]*(?:_[a-z0-9]+)*)$")


class LanguageStrategiesMixin:
    """Language-specific strategies and the lazy workspace indexes they read."""

    def _init_workspace_indexes(self, repo_path: str | None, jvm_index: Any = None) -> None:
        self._engines: dict[str, CallEngine] = {}  # by builder name, made on first use

        # Rust cross-crate resolution
        self._repo_path = repo_path
        self._cargo_index: CargoWorkspaceIndex | None = None
        self._cargo_index_built = False

        # Go package-scoped resolution (lazy GoPackageIndex). ``_go_index``
        # holds the built index; ``_go_index_built`` distinguishes "not yet
        # built" from "built but unavailable" (no repo_path / no go files).
        self._go_index: Any = None
        self._go_index_built = False

        # Whether any symbol is a Kotlin Multiplatform ``expect``; None until asked.
        self._has_expect: bool | None = None

        # Kotlin Multiplatform source-set dependencies; None until asked.
        self._source_set_graph: SourceSetGraph | None = None

        # {Dart class id: the named constructors its body declares}
        self._dart_constructors: dict[str, frozenset[str]] = {}

        # JVM same-package resolution: the JvmWorkspaceIndex the build's warmup
        # made over these files, else one built here on first use.
        self._jvm_index: Any = jvm_index
        self._jvm_index_built = jvm_index is not None

        # Apex project namespaces (lazy ApexNamespaces)
        self._apex_namespaces: Any = None
        self._apex_retyping = False

        # Perl packages and their parents (lazy PerlPackageIndex)
        self._perl_index: PerlPackageIndex | None = None

        # Rails / Zeitwerk autoload index (lazy RailsIndex; None outside Rails)
        self._rails_index: Any = None
        self._rails_index_built = False

        # C/C++ same-target resolution (lazy CppWorkspaceIndex)
        self._cpp_index: Any = None
        self._cpp_index_built = False

        # Tcl procs by (namespace or None for global, name), built on first use,
        # and each Tcl file's transitively sourced files.
        self._tcl_procs: dict[tuple[str | None, str], list[tuple[str, str]]] | None = None
        self._tcl_sourced: dict[str, frozenset[str]] = {}
        self._tcl_source_index: TclSourceIndex | None = None

        # Independent builds in the repo (lazy BuildRoots), and the build roots
        # each file's imports land in.
        self._build_roots: Any = None
        self._imported_roots: dict[str, frozenset[str | None]] = {}

    def _get_cargo_index(self) -> CargoWorkspaceIndex | None:
        """The crates of the repo, None where it has none. Built on first use."""
        if not self._cargo_index_built:
            self._cargo_index_built = True
            if self._repo_path:
                from .resolvers.rust_workspace import get_or_build_cargo_workspace_index

                class _Ctx:
                    repo_path = self._repo_path
                    path_set = self._parsed_files

                self._cargo_index = get_or_build_cargo_workspace_index(_Ctx())
        return self._cargo_index

    def _rust_crate_source(self, name: str, path: str) -> str | None:
        """The source directory of the crate the file *path* calls *name*."""
        index = self._get_cargo_index()
        return index.lookup(name, path) if index is not None else None

    def _get_go_index(self) -> Any:
        """Lazily build the GoPackageIndex (or None if unavailable).

        Mirrors ``_get_cargo_index``: the resolver runs without a
        ``ResolverContext``, so it constructs a minimal stand-in and rebuilds
        the package index. The build is one walk over the ``.go`` files; the
        result is cached for the lifetime of the resolver.
        """
        if self._go_index_built:
            return self._go_index
        self._go_index_built = True
        if not self._repo_path:
            return None
        from pathlib import Path

        from .resolvers.go_workspace import build_go_package_index

        class _Ctx:
            def __init__(self, rp: str, pf: dict[str, ParsedFile]) -> None:
                self.repo_path = Path(rp)
                self.path_set = set(pf.keys())
                self.sorted_paths = tuple(sorted(self.path_set))
                self.parsed_files = pf
                self.go_modules: tuple[tuple[str, str], ...] = ()
                self.go_module_path: str | None = None
                # The revision being indexed, not the working tree.
                self.source_map = source_map

        source_map = self._source_map
        self._go_index = build_go_package_index(_Ctx(self._repo_path, self._parsed_files))
        return self._go_index

    def _strategies_for(self, file_path: str) -> _LanguageCallStrategies:
        """The extra strategies this file's language gets."""
        parsed = self._parsed_files.get(file_path)
        language = parsed.file_info.language if parsed else ""
        return _LANGUAGE_CALL_STRATEGIES.get(language, _NO_LANGUAGE_STRATEGIES)

    def _engine_for(self, file_path: str) -> CallEngine | None:
        """The engine answering this file's calls; None for a language of the tiers."""
        name = self._strategies_for(file_path).engine
        if name is None:
            return None
        if name not in self._engines:
            self._engines[name] = getattr(self, name)()
        return self._engines[name]

    def engine_reads(self, file_path: str) -> frozenset[tuple[Any, ...]] | None:
        """What a file resolved here rests on, None where no update reads that."""
        if self._parsed_files[file_path].file_info.language not in READS_KEPT:
            return None
        engine = self._engine_for(file_path)
        return engine.rests_on(file_path) if engine is not None else None

    def _get_perl_index(self) -> PerlPackageIndex:
        """Lazily read every Perl file's packages and parents, as the analysed revision has them."""
        if self._perl_index is None:
            self._perl_index = PerlPackageIndex.build(
                (path, source_bytes(path, parsed.file_info.abs_path, self._source_map))
                for path, parsed in self._parsed_files.items()
                if parsed.file_info.language == "perl"
            )
        return self._perl_index

    def _perl_sub_in(self, package: str, name: str, caller_file: str) -> tuple[str | None, bool]:
        """The sub *name* in *package*, as ``(symbol id, ambiguous)``.

        Two files declaring the package (a copied module) bind nothing, unless
        the caller is in one of them: the code running is the copy it is in.
        That is settled before the sub is looked for, so a sub only one copy
        defines does not pick that copy. A package no file declares binds
        nothing: a package-less ``Foo.pm`` defines its subs in ``main``. A file
        adding subs by ``sub Pkg::f`` is searched too, without counting as a copy.
        """
        if package == "main":
            return self._perl_main_sub(name, caller_file), False
        index = self._get_perl_index()
        files = index.files.get(package, ())
        added = index.sub_files.get(package, ())
        if not files and not added:
            return None, False
        if caller_file in files:
            files = (caller_file,)
        elif len(files) > 1:
            return None, True
        files = (*files, *added)
        found = {
            sym_id for path, sym_id in self._global_methods.get((package, name), ()) if path in files
        }
        if len(found) > 1:
            return None, True
        return next(iter(found), None), False

    def _perl_main_sub(self, name: str, caller_file: str) -> str | None:
        """``main::name``: the caller's file's package-less sub, else one a ``require`` there loads.

        ``main`` is each script's own: an unrelated script's sub is never in it.
        """
        own = self._file_top_level.get(caller_file, {}).get(name)
        if own is not None:
            return own
        parsed = self._parsed_files.get(caller_file)
        resolved = {imp.module_path: imp.resolved_file for imp in parsed.imports} if parsed else {}
        found = set()
        for imp in self._get_perl_index().imports.get(caller_file, ()):
            target = resolved.get(imp.module) or ""
            if imp.is_require and target and not target.startswith(_EXTERNAL_PREFIX):
                sym_id = self._perl_required_sub(imp, target, name)
                if sym_id is not None:
                    found.add(sym_id)
        return next(iter(found)) if len(found) == 1 else None

    def _resolve_perl_bare_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A bare ``foo()``: the caller's own package's sub, else one a ``use`` there imported.

        In ``main`` (no package) the caller's file's package-less subs answer
        first, then those of package-less files it ``require``s, which Perl
        compiles into ``main``. A package never falls back to ``main``.
        Ceiling: ``AUTOLOAD`` and subs installed through the symbol table
        (``*foo = sub {..}``) are not seen.
        """
        package = self._get_perl_index().package_at(file_path, call.start_byte)
        if package is None:
            own = self._file_top_level.get(file_path, {}).get(call.target_name)
        else:
            own = self._perl_sub_in(package, call.target_name, file_path)[0]
        if own is not None:
            # The caller's package owns the name, so no import can: a call to
            # the caller itself is recursion, or nothing.
            if self._refuses_recursion(own, caller_id, call):
                return None
            origin = "enclosing_class" if package else "same_file"
            return ResolvedCall(caller_id, own, 0.95, call.line, origin)
        return self._perl_imported_call(file_path, package, call, caller_id)

    def _perl_imported_call(
        self, file_path: str, package: str | None, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """The sub a ``use`` (or, in ``main``, a ``require``) in *package* brought in.

        The last import that binds the name wins, as Exporter overwrites it:
        one that lists the name settles it, even from a module outside the repo,
        and a default ``use`` of an outside module may have exported it, so it
        leaves the call unresolved.
        """
        parsed = self._parsed_files.get(file_path)
        resolved = {imp.module_path: imp.resolved_file for imp in parsed.imports} if parsed else {}
        for imp in reversed(self._get_perl_index().imports.get(file_path, ())):
            if imp.package != package:
                continue
            target = resolved.get(imp.module) or ""
            hit = None
            if target and not target.startswith(_EXTERNAL_PREFIX):
                hit = self._perl_import_hit(imp, target, file_path, call.target_name)
            if hit is not None:
                sym_id, confidence, origin = hit
                if sym_id == caller_id:
                    return None
                return ResolvedCall(caller_id, sym_id, confidence, call.line, origin)
            if _perl_names_explicitly(imp, call.target_name) or _perl_may_export(imp, target):
                return None
        return None

    def _perl_import_hit(
        self, imp: PerlImport, target: str, importer: str, name: str
    ) -> tuple[str, float, str] | None:
        """``(sub id, confidence, origin)`` that *imp* binds *name* to in *target*, if any.

        *target* must declare the imported package; the duplicate-package guard
        is judged from *importer*, the file making the call.
        """
        if imp.is_require:
            sym_id = self._perl_required_sub(imp, target, name)
            return (sym_id, 0.90, "import_scoped") if sym_id else None
        if imp.names is not None and name not in imp.names:
            return None
        if target not in self._get_perl_index().files.get(imp.module, ()):
            return None
        sym_id = self._perl_sub_in(imp.module, name, importer)[0]
        if sym_id is None:
            return None
        if imp.names is None:
            return sym_id, 0.85, "import_merged"
        return sym_id, 0.90, "import_scoped"

    def _perl_required_sub(self, imp: PerlImport, target: str, name: str) -> str | None:
        """*name* in a package-less library ``main`` requires: Perl compiles its subs into main."""
        if imp.package is not None or self._get_perl_index().by_file.get(target):
            return None
        return self._file_top_level.get(target, {}).get(name)

    def _resolve_perl_method_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A Perl method call, dispatched through ``@ISA`` as Perl does.

        ``$self->m()`` (or ``$class``, ``shift``, ``__PACKAGE__``) starts at the
        package around the call, ``$self->SUPER::m()`` at its parents, and
        ``Pkg->m()`` at ``Pkg``. ``Pkg::m()`` names one sub and is never
        dispatched. ``$obj->m()`` starts at ``Pkg`` when the caller last assigned
        ``$obj`` from ``Pkg->new(..)`` or ``new Pkg(..)``. The first package in the
        depth-first order that defines the sub answers; two files defining it
        there bind nothing.
        Ceiling: any other receiver is untyped and left alone, a later
        non-constructor reassignment of ``$obj`` is not seen, and ``use mro 'c3'``
        is read as the default depth-first order.
        """
        receiver = _perl_receiver(call.receiver_name or "")
        dispatch = self._perl_dispatch(file_path, call, caller_id, receiver)
        if dispatch is None:
            return None
        index = self._get_perl_index()
        order = (
            index.mro(dispatch.package, file_path)
            if call.scope_name is None
            else (dispatch.package,)
        )
        if dispatch.is_super:
            order = order[1:]
        return self._resolve_perl_order(order, dispatch, file_path, call, caller_id)

    def _perl_dispatch(
        self, file_path: str, call: CallSite, caller_id: str, receiver: str
    ) -> _PerlDispatch | None:
        index = self._get_perl_index()
        if receiver in _PERL_INVOCANTS or receiver == _PERL_SUPER:
            start = index.package_at(file_path, call.start_byte) or "main"
            return _PerlDispatch(start, "self_scope", 0.95, "self_inherited", 0.90,
                                 receiver == _PERL_SUPER)
        elif receiver.startswith("$"):
            caller = self._symbols_by_id.get(caller_id)
            first = caller.start_line if caller is not None else 1
            start = index.constructed_type(file_path, receiver, first, call.line)
            if start is None:
                return None
            return _PerlDispatch(
                start, "receiver_typed_global", 0.75, "receiver_typed_global", 0.75
            )
        elif _PERL_PACKAGE.match(receiver):
            return _PerlDispatch(receiver, "scoped_name", 0.93, "self_inherited", 0.90)
        else:
            return None

    def _resolve_perl_order(
        self,
        order: tuple[str, ...],
        dispatch: _PerlDispatch,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        for depth, package in enumerate(order):
            sym_id, ambiguous = self._perl_sub_in(package, call.target_name, file_path)
            if ambiguous:
                return None
            if sym_id is None:
                continue
            if self._refuses_recursion(sym_id, caller_id, call):
                return None
            own = depth == 0 and not dispatch.is_super
            origin = dispatch.origin if own else dispatch.inherited_origin
            confidence = dispatch.confidence if own else dispatch.inherited_confidence
            return ResolvedCall(caller_id, sym_id, confidence, call.line, origin)
        return None

    def _get_cpp_index(self) -> Any:
        """Lazily build a CppWorkspaceIndex via a minimal stand-in context."""
        if self._cpp_index_built:
            return self._cpp_index
        self._cpp_index_built = True
        if not self._repo_path:
            return None
        from pathlib import Path

        from .resolvers.cpp_workspace import build_cpp_workspace_index

        class _Ctx:
            def __init__(self, rp: str, pf: dict[str, ParsedFile]) -> None:
                self.repo_path = Path(rp)
                self.path_set = set(pf.keys())
                self.sorted_paths = tuple(sorted(self.path_set))
                self.parsed_files = pf
                self.stem_map: dict[str, list[str]] = {}

        self._cpp_index = build_cpp_workspace_index(_Ctx(self._repo_path, self._parsed_files))
        return self._cpp_index

    def _resolve_tcl_command(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """A Tcl command, looked up as Tcl does.

        A call runs in its proc's namespace, moved by any ``namespace eval``
        blocks around it (outside a proc, from the global one). Unqualified
        ``f`` in namespace ``N``: ``N::f``, then ``::f``. Relative ``a::f``:
        ``N::a::f``, then ``::a::f``. Absolute ``::a::f``: that proc.
        Ceiling: ``namespace path`` / ``namespace import`` are not followed.
        """
        if self._tcl_source_index is None:
            self._tcl_source_index = TclSourceIndex(self._parsed_files, self._source_map)
        caller = self._symbols_by_id.get(caller_id)
        matches: list[ResolvedCall] = []
        for root, base in self._tcl_source_index.execution_contexts(file_path):
            namespace = caller.parent_name if caller is not None else None
            if root != file_path or base:
                if caller is not None:
                    found, namespace = self._tcl_source_index.proc_namespace(
                        file_path, caller_id, base
                    )
                    if not found:
                        return None
                else:
                    namespace = base or None
            current = tcl_scope(namespace, call.namespace)
            match = self._resolve_tcl_in_context(file_path, root, call, caller_id, current)
            if match is None:
                return None
            matches.append(match)
        if not matches or len({match.callee_id for match in matches}) != 1:
            return None
        return min(matches, key=lambda match: match.confidence)

    def _resolve_tcl_in_context(
        self, file_path: str, root: str, call: CallSite, caller_id: str, current: str | None
    ) -> ResolvedCall | None:
        assert self._tcl_source_index is not None
        procs = self._get_tcl_procs()
        sourced = self._tcl_sourced_from(root) | {root}
        projected_files, projected = self._tcl_source_index.project(root)
        for namespace in _tcl_lookup_order(current, call.scope_name):
            key = namespace, call.target_name
            found = [entry for entry in procs.get(key, ()) if entry[0] not in projected_files]
            found += projected.get(key, [])
            if not found:
                continue
            # Tcl only looks further when the command is absent here; two
            # candidates it cannot tell apart leave the call unresolved.
            hit = _tcl_pick(found, file_path, sourced, _tcl_origins(namespace))
            if hit is None or self._refuses_recursion(hit[0], caller_id, call):
                return None
            sym_id, origin = hit
            own = namespace is not None and namespace == current and call.scope_name is None
            origin = "enclosing_class" if own else origin
            return ResolvedCall(caller_id, sym_id, _TCL_CONFIDENCE[origin], call.line, origin)
        return None

    def _tcl_sourced_from(self, file_path: str) -> frozenset[str]:
        """Every Tcl file *file_path* sources, directly or through the files it sources."""
        cached = self._tcl_sourced.get(file_path)
        if cached is not None:
            return cached
        seen: set[str] = set()
        pending = [file_path]
        while pending:
            for target in self._import_targets.get(pending.pop(), ()):
                if target not in seen and self._language_of(target) == "tcl":
                    seen.add(target)
                    pending.append(target)
        seen.discard(file_path)
        self._tcl_sourced[file_path] = frozenset(seen)
        return self._tcl_sourced[file_path]

    def _get_tcl_procs(self) -> dict[tuple[str | None, str], list[tuple[str, str]]]:
        """Every Tcl proc as ``(path, id)`` under its ``(namespace, name)``; global is None."""
        if self._tcl_procs is None:
            tcl_files = {
                p for p, pf in self._parsed_files.items() if pf.file_info.language == "tcl"
            }
            procs: dict[tuple[str | None, str], list[tuple[str, str]]] = defaultdict(list)
            for path in sorted(tcl_files):
                for name, sym_id in self._file_top_level.get(path, {}).items():
                    procs[(None, name)].append((path, sym_id))
            for (namespace, name), entries in self._global_methods.items():
                for path, sym_id in entries:
                    if path in tcl_files:
                        procs[(namespace, name)].append((path, sym_id))
            self._tcl_procs = dict(procs)
        return self._tcl_procs

    def _resolve_cpp_scoped_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve ``Qualifier::name()`` against the class the qualifier names.

        The qualifier is written at the call site, so this infers nothing: the
        repository either declares ``Qualifier::name`` or it does not.

        It declines rather than refusing when the pair is unknown, because a
        qualifier may equally name a NAMESPACE and C++ namespaces are recorded
        on no symbol -- so absence here is not evidence of anything.
        """
        scope = call.scope_name
        if not scope:
            return None
        candidates = self._global_methods.get((scope, call.target_name))
        if not candidates:
            return None
        # A class name is not repository-unique. Prefer a declaration this file
        # actually includes; failing that accept a repo-wide unique one, and
        # otherwise leave it, because the qualifier has not settled which.
        imported = self._import_targets.get(file_path, ())
        preferred = [
            sym_id for f, sym_id in candidates if f == file_path or f in imported
        ]
        # A header's declaration and the .cc's definition are ONE symbol, and a
        # translation unit routinely sees both, so count them after the pairing
        # redirect or every paired method reads as ambiguous.
        if len(self._collapse_declarations(preferred)) == 1:
            sym_id = preferred[0]
        elif len(self._collapse_declarations([c[1] for c in candidates])) == 1:
            sym_id = candidates[0][1]
        else:
            return None
        # The qualifier names the caller's own class: recursion, when nothing else answers to the id.
        if self._refuses_recursion(sym_id, caller_id, call):
            return None
        return ResolvedCall(caller_id, sym_id, 0.93, call.line, "scoped_name")

    def _cpp_names_no_repo_member(self, file_path: str, call: CallSite, callee_id: str) -> bool:
        """Can a receiver-less C/C++ call not mean *callee_id*, whatever its name?

        ``std::find(..)`` is the standard library's, never a repo symbol that
        shares the name. A bare ``count(..)`` in a function outside every class
        cannot reach a member function either: with no ``this`` and no
        qualifier, only a free function or a ``using namespace`` import answers.
        Nor can one in a member function of a class that neither is, derives
        from nor nests in the callee's class. A constructor is still reached
        (``Slice(s)``). A caller named in capitals is a macro body (``TEST_F``),
        which may sit inside a class, and a caller that is not a function may
        be a class whose member bodies the parse folded in, so both are left alone.

        A qualifier no repository type answers to names a namespace or a
        library class, never the callee's class: ``detail::compare(..)`` is no
        member ``compare``, nor a ``friend`` defined in a class body, which
        only argument lookup finds.
        """
        if self._language_of(file_path) not in ("c", "cpp"):
            return False
        scope = call.scope_name or ""
        if _is_std_scope(scope):
            return True
        if call.receiver_call is not None:
            return False
        callee = self._symbols_by_id.get(callee_id)
        caller = self._symbols_by_id.get(call.caller_symbol_id or "")
        if scope:
            return self._cpp_qualifier_misses_member(scope, callee)
        if not self._is_cpp_member_function(callee):
            return False
        assert callee is not None
        if _is_free_function(caller):
            return True
        # C has no member functions: a C "member" caller is a macro the parse misread.
        if self._language_of(file_path) != "cpp" or not _is_member_function(caller):
            return False
        return not self._cpp_class_reaches(
            file_path, caller, bare_type_name(callee.parent_name or "")
        )

    def _cpp_chain_is_guess(self, file_path: str, call: CallSite, callee_id: str) -> bool:
        """Is *callee_id* only a name match for a C++ call on a returned value (``a().m()``)?

        Such a call reaches the bare-name tiers when the inner call's return
        type is unknown. ``m`` is then a member of that unknown type: never a
        free function, and not *callee_id*'s class when another repository
        class declares a member ``m`` too. Picking one of those is a guess, so
        the call is left edgeless. Ceiling: a name one repository class
        declares still binds, even when the value is a library type's.
        """
        if call.receiver_call is None or self._language_of(file_path) != "cpp":
            return False
        callee = self._symbols_by_id.get(callee_id)
        if callee is None or callee.kind != "method" or not callee.parent_name:
            return True
        return len(self._cpp_member_owners_of(call.target_name)) > 1

    def _cpp_member_owners_of(self, name: str) -> frozenset[str]:
        """The repository C++ classes that may declare a member function *name*, as type ids.

        The method index keys a member on its class's bare name, so every class
        of that name counts: ``a::Rule`` and ``b::Rule`` are two owners.
        """
        if self._cpp_member_owners is None:
            owners: dict[str, set[str]] = {}
            for (parent, method), entries in self._global_methods.items():
                if any(self._is_cpp_class_method(sym_id) for _, sym_id in entries):
                    owners.setdefault(method, set()).update(
                        identity[0]
                        for _, identity, _ in self._declared_types_named(bare_type_name(parent))
                    )
            self._cpp_member_owners = {k: frozenset(v) for k, v in owners.items()}
        return self._cpp_member_owners.get(name, frozenset())

    def _cpp_typed_chain(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
        found: tuple[str, str] | None,
        inner_callee: str | None,
    ) -> tuple[bool, ResolvedCall | None]:
        """A C++ chain on a value of known type *type_name*, as ``(handled, edge)``.

        It binds the method the class of that name declares or, lacking one,
        the one method its ancestors declare. A method found only
        repository-wide binds when the includes reach that class (see
        ``_cpp_chain_type``). It is refused where that class, whose whole
        lineage the repository holds, neither declares nor inherits the method.
        Anything else is left to the bare-name tiers.
        """
        chain_type = self._cpp_chain_type(type_name, file_path, inner_callee)
        if chain_type is None:
            return False, None
        type_id, reached, unique = chain_type
        # *found* was looked up by bare name: with a same-named rival it may be the rival's.
        found = found if unique else None
        if found is not None and found[1] != "global":
            return True, self._return_typed_call(caller_id, found[0], found[1], call.line)
        # A repository-wide *found* may be another class's (a caller-side alias): ask the class.
        member = self._cpp_chain_member(type_id, call, caller_id)
        if reached and member is not None:
            return True, self._return_typed_call(caller_id, member, "import", call.line)
        is_class = self._symbols_by_id[type_id].kind in ("class", "struct")
        return member is None and is_class and self._lineage_is_in_repo(type_id), None

    def _cpp_chain_member(self, type_id: str, call: CallSite, caller_id: str) -> str | None:
        """*type_id*'s own method of *call*'s name, else the one its ancestors declare."""
        own = self._declares(type_id, call.target_name)
        if own is not None or self._symbols_by_id[type_id].kind not in ("class", "struct"):
            return own
        # A base's declaration hides the one further up a single-inheritance chain.
        return self._ancestor_method(type_id, call.target_name, caller_id, class_chain_first=True)

    def _is_cpp_class_method(self, sym_id: str) -> bool:
        """A C++ member function, not a constructor, of a class the repository declares."""
        symbol = self._symbols_by_id.get(sym_id)
        if symbol is None or symbol.language != "cpp" or symbol.kind != "method":
            return False
        parent = bare_type_name(symbol.parent_name or "")
        return symbol.name != parent and bool(self._declared_types_named(parent))

    def _cpp_class_reaches(self, file_path: str, caller: Symbol | None, owner: str) -> bool:
        """May a bare call in member *caller* name a member of class *owner*?

        Yes when the caller's class is *owner*, derives from it or nests in it,
        and whenever that class or a base on its way up is unsettled.
        """
        assert caller is not None
        _, class_id = self._field_owner(file_path, caller.id, "cpp")
        if getattr(self._symbols_by_id.get(class_id), "kind", None) not in _TYPE_KINDS:
            return True
        ancestors = self._ancestors_of(class_id)
        names = set(self._cpp_scope_names(class_id))
        names.update(self._symbols_by_id[a].name for a in ancestors)
        for type_id in (class_id, *ancestors):
            bases = self._declared_bases(type_id)
            if bases is None:
                return True
            names.update(bare_type_name(base.removeprefix(_EXTERNAL_PREFIX)) for base in bases)
        return owner in names

    def _cpp_scope_names(self, class_id: str) -> Iterator[str]:
        """The bare names of *class_id* and every class it nests in."""
        scope = class_id
        while "::" in scope:
            yield bare_type_name(scope)
            scope = outer_scope(scope)

    def _cpp_free_rival(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """The one free function of the call's name the caller's file or its includes declare.

        Asked when the flat tiers answered a call with a member it cannot
        reach, since that member may have hidden a free one there. A qualified
        call takes one only from a namespace its qualifier names.
        Ceiling: an unqualified call does not check namespaces, so a free
        function in a namespace the caller never opens still answers, as in
        the flat tiers.
        """
        scope = call.scope_name
        if _is_std_scope(scope or ""):
            return None
        reachable = self._cpp_reachable_named(file_path, call)
        if len(reachable) != 1 or caller_id in reachable:
            return None
        ((settled, sym_id),) = reachable.items()
        if self._symbols_by_id[settled].kind != "function":
            return None
        if self._symbol_paths_by_id.get(sym_id) == file_path:
            return ResolvedCall(caller_id, sym_id, 0.95, call.line, "same_file")
        return ResolvedCall(caller_id, sym_id, 0.85, call.line, "import_merged")

    def _cpp_reachable_named(self, file_path: str, call: CallSite) -> dict[str, str]:
        """``{definition: its declaration in reach}`` of what *call* can name from its file.

        The declaration holds the whole overload set, the definition only its own member.

        An object macro or a function pointer answers a call as a function does,
        so each counts as a rival of a function of that name.
        """
        name, scope = call.target_name, call.scope_name
        key = (file_path, name, scope)
        known = self._cpp_reachable.get(key)
        if known is not None:
            return known
        reach = self._cpp_include_closure(file_path)
        paths = {self._symbol_paths_by_id.get(s, "") for s in self._global_symbols.get(name, ())}
        found: dict[str, str] = {}
        for path in sorted(paths & reach):
            sym_id = self._file_top_level.get(path, {}).get(name)
            if not sym_id or (scope and not self._cpp_in_namespace(sym_id, bare_type_name(scope))):
                continue
            (settled,) = self._collapse_declarations([sym_id])
            # Read off the definition: ``struct buf`` and a prototype ``buf()`` beside it share an id.
            if self._symbols_by_id[settled].kind in _CPP_CALLED_KINDS:
                found.setdefault(settled, sym_id)
        self._cpp_reachable[key] = found
        return found

    def _resolve_cpp_included_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """An unqualified call answered by the one declaration its translation unit includes.

        Several leave it to the tiers below, which read the direct includes, and
        then to :meth:`_undecided_among`. An include the repository does not hold
        cannot change a single answer: a second function of the name would not compile.
        So does a macro with a second ``#define`` in reach, as the parser keeps
        one ``#if`` arm of it.
        """
        if not _is_unqualified(call):
            return None
        hit = self._cpp_free_rival(file_path, call, caller_id)
        if hit is None or not self._cpp_includes_declaration(file_path, call.target_name):
            return None
        if self._names_own_member(file_path, call, caller_id):
            return None
        defines = self._c_macro_definitions().get(call.target_name, ())
        if len(defines) > 1:
            reach = self._cpp_include_closure(file_path)
            if sum(path in reach for path in defines) > 1:
                return None
        takes = self._symbol_paths_by_id.get(hit.callee_id) in defines or self._takes_count(
            hit.callee_id, call.argument_count
        )
        return hit if takes else None

    def _takes_count(self, callee_id: str, argument_count: int | None) -> bool:
        """Can C++ *callee_id*, or a member of its overload set, take that many arguments?

        A friend found by its arguments (``compare(a, b)``) has a namesake in
        reach that cannot.
        """
        if argument_count is None:
            return True
        found = self._cpp_takes.get((callee_id, argument_count))
        if found is None:
            members = self._overload_members.get(self._overload_rep.get(callee_id, callee_id)) or [
                (callee_id, signature_parameter_range(self._symbols_by_id[callee_id].signature or "", "cpp"))
            ]
            found = self._cpp_takes[callee_id, argument_count] = any(
                admitted is None or _overload_phase(admitted, argument_count) is not None
                for _, admitted in members
            )
        return found

    def _cpp_includes_declaration(self, file_path: str, name: str) -> bool:
        """Does a written ``#include`` lead *file_path* to a declaration of *name*?

        A type it uses widens the include closure too, and is no include. A
        header may take names from the units that include it, so its closure stands.
        """
        if is_cpp_header(file_path, self._language_of(file_path)):
            return True
        key = (file_path, name)
        known = self._cpp_declared_in_includes.get(key)
        if known is None:
            declaring = {
                self._symbol_paths_by_id.get(s) for s in self._global_symbols.get(name, ())
            }
            known = self._cpp_declared_in_includes[key] = (
                file_path in declaring
                or not declaring.isdisjoint(self._c_written_includes(file_path))
            )
        return known

    def _names_c_library(self, file_path: str, call: CallSite) -> bool:
        """Is C or C++ *call* written with a name the language's own library has (``free(p)``)?"""
        if not _is_unqualified(call):
            return False
        language = self._language_of(file_path)
        return language in ("c", "cpp") and call.target_name in get_builtin_calls(language)

    def _c_library_name_call(
        self, file_path: str, call: CallSite
    ) -> tuple[ResolvedCall | None, Undecided | None]:
        """The repository's own ``assert`` or ``free``, where the caller's includes reach it.

        Where only some builds define it, the call may be either's. Anything
        else is the library's, and is no open question.
        """
        caller_id = call.caller_symbol_id
        assert caller_id is not None
        if call.target_name not in self._global_symbols or self._shadowed_by_local(
            file_path, call, caller_id
        ):
            return None, None
        if self._names_own_member(file_path, call, caller_id):
            member, why = self._tiered_call(file_path, call)
            own = member is not None and self._symbols_by_id[member.callee_id].parent_name
            return (member, why) if own else (None, None)
        hit = self._resolve_cpp_included_call(file_path, call, caller_id)
        if hit is None or not self._cpp_sees_namespace_of(hit.callee_id, (file_path, call.line)):
            return None, None
        if self._c_conditional_macro(hit.callee_id):
            return None, Undecided("unresolved", (hit.callee_id,))
        return self._settle_callee(hit, call), None

    def _names_own_member(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Does the C++ caller's class, or a base of it, declare the bare name *call* writes?

        Such a member hides every function the includes bring, body or not,
        unless the call writes ``::name(..)``.
        """
        caller = self._symbols_by_id.get(caller_id)  # none for a file's top-level code
        if caller is None or not caller.parent_name or self._language_of(file_path) != "cpp":
            return False
        _, class_id = self._field_owner(file_path, caller_id, "cpp")
        if class_id is None:
            return False
        around = (class_id, *self._ancestors_of(class_id))
        if all(self._declares(c, call.target_name) is None for c in around):
            return False
        lines = self._text_of(file_path).splitlines()[call.line - 1 : call.line]
        qualified = re.compile(rf"(?<![\w>])::\s*{re.escape(call.target_name)}\s*\(")
        return not any(qualified.search(line) for line in lines)

    def _c_conditional_macro(self, sym_id: str) -> bool:
        """Is *sym_id* a macro whose ``#define`` stands in an ``#if`` arm?"""
        found = self._c_conditional_macros.get(sym_id)
        if found is None:
            path, symbol = self._symbol_paths_by_id[sym_id], self._symbols_by_id[sym_id]
            found = path in self._c_macro_definitions().get(
                symbol.name, ()
            ) and defined_under_condition(
                self._text_of(path).encode(), symbol.start_line, symbol.name
            )
            self._c_conditional_macros[sym_id] = found
        return found

    def _c_left_to_an_include(self, file_path: str, sym_id: str) -> bool:
        """Is *sym_id* a macro that, for a caller elsewhere, some builds take from a library?"""
        path = self._symbol_paths_by_id[sym_id]
        name = self._symbols_by_id[sym_id].name
        if path == file_path or path not in self._c_macro_definitions().get(name, ()):
            return False
        names = self._c_include_macros.get(path)
        if names is None:
            names = self._c_include_macros[path] = macros_an_include_replaces(self._text_of(path))
        return name in names

    def _undecided_among(self, file_path: str, call: CallSite) -> tuple[str, ...]:
        """The functions an unanswered C or C++ *call* may mean, by what its file includes."""
        if self._language_of(file_path) not in C_LINKAGE_LANGUAGES or not _is_unqualified(call):
            return ()
        return tuple(sorted(self._cpp_reachable_named(file_path, call)))

    def _competing_definitions(self, file_path: str, callee_id: str) -> tuple[str, ...]:
        """The bodies C or C++ prototype *callee_id* may be linked with, when it has several.

        Two programs of one repository can each define the function a shared
        header declares, and only the build says which one a caller is linked to.
        A test's stand-in is linked with that test alone, so other code never
        means it, which may leave one body.
        """
        tested = self._is_test_code(file_path)
        known = self._c_prototype_bodies.get((callee_id, tested))
        if known is not None:
            return known
        bodies = self._linked_bodies(callee_id)
        if len(bodies) < 2:
            bodies = set()
        elif not tested:
            shipped = {b for b in bodies if not self._is_test_code(self._symbol_paths_by_id[b])}
            bodies = shipped or bodies
        found = self._c_prototype_bodies[callee_id, tested] = tuple(sorted(bodies))
        return found

    def _linked_bodies(self, callee_id: str) -> set[str]:
        """Every body C or C++ prototype *callee_id* may be linked with; none for another symbol."""
        declared = self._symbols_by_id.get(callee_id)
        if (
            declared is None
            or not declared.is_declaration
            or declared.parent_name is not None
            or declared.language not in C_LINKAGE_LANGUAGES
        ):
            return set()
        return {
            sym_id
            for sym_id in self._global_symbols.get(declared.name, ())
            if sym_id not in self._tu_local_ids
            and (body := self._symbols_by_id[sym_id]).kind == "function"
            and body.parent_name is None
            and not body.is_declaration
            and body.language in C_LINKAGE_LANGUAGES
        }

    def _cpp_namespace_function(
        self, file_path: str, call: CallSite, caller_id: str, hit: ResolvedCall | None
    ) -> ResolvedCall | None:
        """The function namespace-qualified *call* means: *hit* unless that namespace holds another.

        ``detail::compare(..)`` inside a member ``compare`` reads to the flat
        tiers as recursion, and inside a free ``vformat_to`` as that function.
        A hit the namespace's blocks do not hold stays when they hold no single
        rival, since a block a macro opens is no symbol.
        """
        if hit is not None and self._cpp_in_namespace(
            hit.callee_id, bare_type_name(call.scope_name or "")
        ):
            return hit
        return self._cpp_free_rival(file_path, call, caller_id) or hit

    def _cpp_names_repo_namespace(self, file_path: str, call: CallSite) -> bool:
        """Does C++ *call*'s qualifier name a repository namespace and no type?"""
        scope = call.scope_name
        if not scope or self._language_of(file_path) != "cpp" or self._cpp_names_type(scope):
            return False
        return bool(self._cpp_namespaces_named(bare_type_name(scope)))

    def _cpp_qualifier_misses_member(self, scope: str, callee: Symbol | None) -> bool:
        """Is *callee* a member or in-class friend a qualifier naming no type cannot reach?"""
        return (
            _is_member_function(callee)
            and bool(self._declared_types_named(bare_type_name(callee.parent_name or "")))
            and not self._cpp_names_type(scope)
        )

    def _cpp_names_type(self, scope: str) -> bool:
        """Does qualifier *scope* name a repository class, struct, enum or type alias?"""
        name = bare_type_name(scope)
        return bool(self._declared_types_named(name)) or any(
            self._symbols_by_id[sym_id].kind == "type_alias"
            for sym_id in self._global_symbols.get(name, ())
        )

    def _cpp_namespaces_named(self, name: str) -> dict[str, tuple[tuple[int, int], ...]]:
        """``{file: ((start, end), ..)}`` of the C++ namespace blocks the repository opens as *name*.

        Read from the parsed symbols: the blocks one file reopens share an id.
        Ceiling: a block is matched by its own name, so ``a::detail`` and
        ``b::detail`` are one namespace here.
        """
        blocks = self._cpp_namespace_blocks.get(name)
        if blocks is None:
            paths = {
                self._symbol_paths_by_id[sym_id] for sym_id in self._global_symbols.get(name, ())
            }
            blocks = {}
            for path in paths:
                spans = tuple(
                    (symbol.start_line, symbol.end_line)
                    for symbol in getattr(self._parsed_files.get(path), "symbols", ())
                    if symbol.name == name and symbol.kind == "module" and symbol.language == "cpp"
                )
                if spans:
                    blocks[path] = spans
            self._cpp_namespace_blocks[name] = blocks
        return blocks

    def _cpp_in_namespace(self, sym_id: str, namespace: str) -> bool:
        """Is function *sym_id* declared in namespace *namespace*, in a block or as ``namespace::f``?

        Ceiling: a block a macro opens (``BEGIN_NAMESPACE``) is no symbol.
        """
        symbol = self._symbols_by_id.get(sym_id)
        if symbol is None:
            return False
        if symbol.parent_name and bare_type_name(symbol.parent_name) == namespace:
            return True
        path = self._symbol_paths_by_id.get(sym_id, "")
        spans = self._cpp_namespaces_named(namespace).get(path, ())
        return any(start <= symbol.start_line <= end for start, end in spans)

    def _is_cpp_member_function(self, symbol: Symbol | None) -> bool:
        """Is *symbol* a member function a bare call from outside its class cannot reach?

        Not when its parent names no repo type: ``int util::clamp()`` is a
        namespace's free function. Nor a ``friend`` defined in the class body,
        which lives at namespace scope and is found by argument lookup. And
        only a body inside its class, or one whose own line writes
        ``Parent::name``: a macro before a C return type
        (``INLINE rtree_t\\nrtree_read(..)``) can parse as a member of that type.
        Nor a ``#define`` written inside a class body, which has no scope.
        """
        if not _is_member_function(symbol):
            return False
        assert symbol is not None
        parent = bare_type_name(symbol.parent_name or "")
        declared = self._declared_types_named(parent)
        if not declared:
            return False
        path = self._symbol_paths_by_id.get(symbol.id, "")
        outside_class, qualified = member_head_flags(self._text_of(path).splitlines(), symbol)
        if outside_class:
            return False
        # A class template is two symbols under one id: its template head and the class.
        owners = {identity[0] for owner_path, identity, _ in declared if owner_path == path}
        span = self._spans_for(path).get(owners.pop()) if len(owners) == 1 else None
        return qualified or (span is not None and span[0] <= symbol.start_line <= span[1])

    def _resolve_cpp_same_target(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve a bare call against the workspace target's source list.

        C++ files in the same CMake/Bazel target share a build unit — an
        unqualified ``Helper(...)`` may be defined in any sibling
        ``.cc``/``.cpp`` in the same target with no ``#include`` line.
        """
        index = self._get_cpp_index()
        if index is None:
            return None
        siblings = index.siblings_in_targets(file_path)
        for sibling in siblings:
            syms = self._file_symbols.get(sibling, {})
            sym_id = syms.get(call.target_name)
            if (
                sym_id is not None
                and sym_id != caller_id
                and sym_id not in self._non_callable_ids
                and self._reachable_by_name(file_path, sym_id)
            ):
                return ResolvedCall(caller_id, sym_id, 0.85, call.line, "same_target")
        return None

    def _in_reach_of_build(self, file_path: str, target_path: str) -> bool:
        """May a bare name in *file_path* mean a symbol in *target_path*, by name alone?

        Not across independent builds, unless the caller's build composes the
        target's in or the caller imports a file there. A Gradle build
        script's classpath is its build logic, not the sources it builds, so a
        script's name reaches only into a build its own composes in.
        """
        if self._language_of(file_path) not in _BUILD_ROOT_LANGUAGES:
            return True
        if self._build_roots is None:
            from .build_roots import BuildRoots

            self._build_roots = BuildRoots(self._repo_path, self._parsed_files)
        roots = self._build_roots
        other = roots.root_of(target_path)
        if file_path.endswith(".gradle.kts"):
            return roots.script_sees(file_path, other)
        own = roots.root_of(file_path)
        return not roots.separates(own, other) or other in self._roots_imported_by(file_path)

    def _roots_imported_by(self, file_path: str) -> frozenset[str | None]:
        """The build roots *file_path*'s imports land in, re-exports followed."""
        imported = self._imported_roots.get(file_path)
        if imported is None:
            assert self._build_roots is not None
            imported = frozenset(map(self._build_roots.root_of, self._visible_files(file_path)))
            self._imported_roots[file_path] = imported
        return imported

    def _visible_files(self, file_path: str) -> set[str]:
        """The files *file_path* imports, and every file those re-export (Dart ``export``)."""
        seen: set[str] = set()
        pending = list(self._import_targets.get(file_path, ()))
        while pending:
            target = pending.pop()
            if target in seen:
                continue
            seen.add(target)
            parsed = self._parsed_files.get(target)
            pending.extend(
                imp.resolved_file
                for imp in (parsed.imports if parsed else ())
                if imp.is_reexport and imp.resolved_file in self._parsed_files
            )
        return seen

    def _same_package_siblings(self, index: Any, file_path: str) -> list[str]:
        """*file_path*'s JVM package siblings within its own build."""
        return [
            sibling
            for sibling in index.same_package_files(file_path)
            if self._in_reach_of_build(file_path, sibling)
        ]

    def _get_jvm_index(self) -> Any:
        """Lazily build the JvmWorkspaceIndex (or None if unavailable)."""
        if self._jvm_index_built:
            return self._jvm_index
        self._jvm_index_built = True
        if not self._repo_path:
            return None
        from pathlib import Path

        from .resolvers.jvm_workspace import build_jvm_workspace_index

        class _Ctx:
            def __init__(self, rp: str, pf: dict[str, ParsedFile]) -> None:
                self.repo_path = Path(rp)
                self.path_set = set(pf.keys())
                self.sorted_paths = tuple(sorted(self.path_set))
                self.parsed_files = pf

        self._jvm_index = build_jvm_workspace_index(_Ctx(self._repo_path, self._parsed_files))
        return self._jvm_index

    def _resolve_jvm_same_package(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve a bare call to a symbol defined in a same-package sibling.

        JVM files in the same package share a namespace — an unqualified
        identifier ``Helper`` may be a class or method defined in any sibling
        file of the same package, with no import statement.
        """
        return self._jvm_same_package(file_path, call, caller_id, unique_only=False)

    def _resolve_java_same_package_unique(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Same tier as ``_resolve_jvm_same_package``, refusing on ambiguity.

        Java-only because Kotlin has package-scope top-level and extension
        functions, so a bare name there really is a package lookup; Java has
        none, so it is a static import, an inherited member, or a member call
        whose receiver the grammar dropped. Refusing is not deleting: the chain
        continues into the import tiers.
        """
        return self._jvm_same_package(file_path, call, caller_id, unique_only=True)

    def _jvm_same_package(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        *,
        unique_only: bool,
    ) -> ResolvedCall | None:
        index = self._get_jvm_index()
        if index is None:
            return None
        found = (
            (sibling, sym_id)
            for sibling in self._same_package_siblings(index, file_path)
            if (sym_id := self._package_symbol(sibling, call.target_name, caller_id)) is not None
        )
        if unique_only:
            # Two siblings declare it and, for Java, nothing here can tell them apart.
            first, second = next(found, None), next(found, None)
            sym_id = first[1] if first is not None and second is None else None
        else:
            sym_id = self._most_visible(file_path, found)
        if sym_id is None:
            return None
        return ResolvedCall(caller_id, sym_id, 0.90, call.line, "same_package")

    def _most_visible(self, file_path: str, found: Iterator[tuple[str, str]]) -> str | None:
        """The first of *found*'s ``(file, symbol id)`` declarations *file_path* sees most directly.

        A Kotlin Multiplatform name has one declaration per source set; see
        ``declaration_rank``. *found* is read lazily: the first declaration
        answers when no rank can tell them apart, and one in the caller's own
        source set ends the search. A declaration in a source set the caller
        cannot see is skipped.
        """
        if source_set_dir(file_path) is None and not self._repo_declares_expect():
            return next(found, (None, None))[1]
        graph = self._get_source_set_graph()
        best: str | None = None
        best_rank: int | None = None
        for path, sym_id in found:
            rank = declaration_rank(file_path, path, self._is_expect(sym_id), graph)
            if rank is None:
                continue
            if rank == 0:
                return sym_id
            if best_rank is None or rank < best_rank:
                best, best_rank = sym_id, rank
        return best

    def _get_source_set_graph(self) -> SourceSetGraph:
        """The repository's Kotlin Multiplatform source-set dependencies. Built once."""
        if self._source_set_graph is None:
            from pathlib import Path

            self._source_set_graph = build_source_set_graph(
                self._parsed_files, Path(self._repo_path) if self._repo_path else None
            )
        return self._source_set_graph

    def _is_expect(self, sym_id: str) -> bool:
        """Is *sym_id* an ``expect`` declaration, or a member of an ``expect`` type?"""
        symbol = self._symbols_by_id[sym_id]
        if _EXPECT in symbol.modifiers:
            return True
        if symbol.parent_name is None:
            return False
        owner = self._symbols_by_id.get(self._caller_class_id(sym_id))
        return owner is not None and _EXPECT in owner.modifiers

    def _repo_declares_expect(self) -> bool:
        """Does any repository symbol carry ``expect``? Asked once."""
        if self._has_expect is None:
            self._has_expect = any(_EXPECT in s.modifiers for s in self._symbols_by_id.values())
        return self._has_expect

    def _package_symbol(self, sibling: str, name: str, caller_id: str) -> str | None:
        """What *name* means in *sibling* to a bare call from another package file.

        The package shares top-level names, not members: a data class's
        synthesized ``copy`` or a ViewModel's ``onClick`` is reached through a
        receiver, an ancestor or a scope function, never by the package alone.
        A nested type and a constructor (named for its class) are not members.
        A member indexed last under the name hides no top-level symbol of it.
        """
        sym_id = self._file_symbols.get(sibling, {}).get(name)
        if sym_id is None:
            return None
        symbol = self._symbols_by_id[sym_id]
        parent = symbol.parent_name
        if parent is not None and symbol.name != parent and symbol.kind not in _TYPE_KINDS:
            sym_id = self._file_top_level.get(sibling, {}).get(name)
        return None if sym_id == caller_id or sym_id in self._non_callable_ids else sym_id

    def _resolve_kotlin_labelled_this(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``this@X.m()``: ``X`` labels the enclosing class or extension function whose ``this`` is meant.

        The innermost enclosing symbol named ``X`` answers. A class's own
        member wins, else the one its ancestors declare; an extension
        function's ``this`` is its receiver type. A lambda label names no
        symbol, so its call is left unresolved.
        """
        receiver = call.receiver_name or ""
        if not receiver.startswith("this@"):
            return None
        label = receiver[len("this@") :]
        scope = caller_id
        while "::" in scope:
            symbol = self._symbols_by_id.get(scope)
            if symbol is not None and symbol.name == label:
                return self._labelled_this_call(file_path, call, caller_id, symbol)
            scope = outer_scope(scope)
        return None

    def _labelled_this_call(
        self, file_path: str, call: CallSite, caller_id: str, labelled: Symbol
    ) -> ResolvedCall | None:
        """The member *call* names on the ``this`` of *labelled*, a class or an extension."""
        if labelled.kind in _TYPE_KINDS:
            sym_id = self._declares(labelled.id, call.target_name)
            origin = "self_scope"
            if sym_id is None:
                sym_id = self._ancestor_method(
                    labelled.id, call.target_name, caller_id, class_chain_first=True
                )
                origin = "self_inherited"
            if sym_id is None or self._refuses_recursion(sym_id, caller_id, call):
                return None
            return ResolvedCall(caller_id, sym_id, 0.93, call.line, origin)
        if labelled.kind in _FUNCTION_KINDS and labelled.extension_receiver:
            found = self._typed_receiver_target(
                file_path, call, caller_id, labelled.extension_receiver
            )
            if found is not None:
                return self._body_typed_call(caller_id, found[0], found[1], call.line)
        return None

    def _resolve_jvm_receiver_same_package(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve ``Receiver.method()`` where the receiver is a package sibling.

        JVM files in the same package see each other's types with no import,
        so the receiver may name a class declared in any sibling file.
        """
        key = (call.receiver_name or "", call.target_name)
        if key not in self._global_methods:
            return None
        index = self._get_jvm_index()
        if index is None:
            return None
        found = (
            (sibling, sym_id)
            for sibling in self._same_package_siblings(index, file_path)
            if (sym_id := self._file_methods.get(sibling, {}).get(key)) is not None
        )
        sym_id = self._most_visible(file_path, found)
        if sym_id is None:
            return None
        return ResolvedCall(caller_id, sym_id, 0.90, call.line, "receiver_same_package")

    def _resolve_java_member_type_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``Outer.Inner.method()``: the method of the type the whole path names.

        The path is read as Java reads it from the caller, so the ``Inner`` of
        another imported type that also nests one is never taken, and a type
        that lacks the method answers nothing. A path naming no repository
        type (an enum constant, an external type) is resolved as its
        receiver-less copy was before the grammar captured the path.
        """
        receiver = call.receiver_name or ""
        if "." not in receiver or not receiver[:1].isupper():
            return None
        type_id = self._java_written_type(file_path, caller_id, receiver)
        if type_id is None:
            return self._free_call_tiers(file_path, replace(call, receiver_name=None), caller_id)
        found = self._java_member_target(file_path, call, caller_id, type_id)
        if found is None:
            return None
        sym_id, scope = found
        # ``receiver_same_file`` / ``_same_package`` / ``_import``: the type is written here.
        confidence = {"same_file": 0.93, "same_package": 0.90}.get(scope, 0.88)
        return ResolvedCall(caller_id, sym_id, confidence, call.line, f"receiver_{scope}")

    def _resolve_go_package_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve ``pkg.Func()`` against *every* file in the package.

        The module-alias strategy resolves only against the single file the
        import resolved to, which misses a function in a sibling file of the
        package, so look across the whole package via the GoPackageIndex.
        """
        index = self._get_go_index()
        if index is None:
            return None
        module_file = self._module_aliases.get(file_path, {}).get(call.receiver_name)
        if not module_file:
            return None
        pkg = index.package_for_file(module_file)
        if pkg is None:
            return None
        for sibling in pkg.files:
            # A package qualifier reaches package-level names, never a method.
            syms = self._file_top_level.get(sibling, {})
            sym_id = syms.get(call.target_name)
            if sym_id is not None and sym_id != caller_id:
                return ResolvedCall(caller_id, sym_id, 0.88, call.line, "package_alias")
        return None

    def _resolve_go_same_package(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve a bare call to a function defined in a sibling file.

        Files in the same Go package share a namespace with no import
        statement, so a bare ``Helper()`` may be defined in any sibling
        file. Search the package directory (excluding the caller's own
        file, already covered by the same-file tier), in files of the
        caller's own package clause only: an external ``p_test`` package
        shares the directory but not the namespace.
        """
        index = self._get_go_index()
        if index is None:
            return None
        pkg = index.package_for_file(file_path)
        if pkg is None:
            return None
        clause = pkg.file_heads.get(file_path, (None,))[0]
        for sibling in pkg.files:
            if sibling == file_path:
                continue
            if clause and pkg.file_heads.get(sibling, (clause,))[0] != clause:
                continue
            syms = self._file_symbols.get(sibling, {})
            sym_id = syms.get(call.target_name)
            if sym_id is not None and sym_id != caller_id:
                return ResolvedCall(caller_id, sym_id, 0.90, call.line, "same_package")
        return None

    def _get_apex_namespaces(self) -> Any:
        """Lazily build the ApexNamespaces index."""
        if self._apex_namespaces is None:
            from .languages.apex_namespace import build_apex_namespaces

            self._apex_namespaces = build_apex_namespaces(self._parsed_files)
        return self._apex_namespaces

    def _apex_type(self, file_path: str, caller_id: str, written: str) -> str | None:
        """The type id an Apex type path (``Foo``, ``Outer.Inner``, ``ns.Foo``) names here.

        The head is a member type of the caller's class or of a class around
        it (an inner class wins inside its outer), else the one top-level type
        of that name the caller's project reaches. A head naming no type is a
        namespace prefix (see ``prefixed_type``). Each later segment is a
        member type of the one before it.
        """
        index = self._get_apex_namespaces()
        head, *rest = dotted_type_segments(written)
        type_id = self._apex_head_type(file_path, caller_id, head)
        if type_id is None and rest:
            prefix, (head, *rest) = head, rest
            type_id = index.prefixed_type(file_path, prefix, head)
        for segment in rest:
            if type_id is None:
                return None
            type_id = index.member_type(type_id, segment)
        return type_id

    def _apex_head_type(self, file_path: str, caller_id: str, name: str) -> str | None:
        """The type a bare Apex type name means in *caller_id*.

        A member type of the caller's class, or of one of its ancestors (a
        handler subclass writes its base's ``DmlWrapper`` bare), then the same
        for each class around it, then a top-level type.
        """
        index = self._get_apex_namespaces()
        caller = self._symbols_by_id.get(caller_id)
        scope = (
            caller_id
            if caller is not None and caller.kind in _TYPE_KINDS
            else self._caller_class_id(caller_id)
        )
        while "::" in scope:
            for owner in (scope, *self._ancestors_of(scope)):
                member = index.member_type(owner, name)
                if member is not None:
                    return member
            scope = outer_scope(scope)
        return index.top_level_type(file_path, name)

    def _apex_type_call(
        self, file_path: str, caller_id: str, type_id: str, line: int, origin: str
    ) -> ResolvedCall | None:
        """``new T(..)``: *type_id*'s constructors when it declares any, else the type."""
        symbol = self._symbols_by_id[type_id]
        path = self._symbol_paths_by_id[type_id]
        target = self._declares(type_id, symbol.name) or type_id
        if target == caller_id:
            return None
        if path == file_path:
            return ResolvedCall(caller_id, target, 0.93, line, "receiver_same_file")
        return ResolvedCall(caller_id, target, 0.90, line, origin)

    def _get_rails_index(self) -> Any:
        """The repository's Zeitwerk index; None outside a Rails app.

        The graph build hands in the one its type-reference pass already built
        (see ``CallResolver``); a resolver built standalone makes its own.
        """
        if not self._rails_index_built:
            self._rails_index_built = True
            if self._repo_path:
                from pathlib import Path

                from .resolvers.ruby_rails import build_rails_index

                self._rails_index = build_rails_index(Path(self._repo_path))
        return self._rails_index

    def _ruby_method_in(self, path: str, owner: str, method: str) -> str | None:
        """The method *method* that class *owner* declares in the file at *path*.

        *owner* is the constant's last segment, and a declaring class keyed
        ``Api::V1::Foo`` (compact) or ``Foo`` both match ``Foo``; another class
        in the same file never does.
        """
        found = {
            sym_id
            for (cls, name), sym_id in self._file_methods.get(path, {}).items()
            if name == method and (cls == owner or cls.endswith(f"::{owner}"))
        }
        return next(iter(found)) if len(found) == 1 else None

    def _resolve_ruby_constant_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``Foo.new`` → ``Foo#initialize``; ``FooJob.perform_later`` → ``FooJob#perform``.

        ``new`` and the job enqueuers are no symbol of the repository, so no
        other tier can bind them. The receiver constant is resolved through
        the Zeitwerk index from the caller's file, which is as good as an
        import. A namespaced receiver arrives as its last segment (see
        ``ruby.scm``), so ``A::Foo.new`` is looked up as ``Foo``.
        """
        method = _RUBY_CLASS_CALL_TARGETS.get(call.target_name)
        receiver = call.receiver_name or ""
        if method is None or not receiver[:1].isupper():
            return None
        index = self._get_rails_index()
        if index is None:
            return None
        written = self._ruby_written_receiver(file_path, call)
        target = index.resolve(written, file_path)
        owner = bare_type_name(written)
        callee = self._ruby_method_in(target, owner, method) if target else None
        if callee is None or callee == caller_id:
            return None
        return ResolvedCall(caller_id, callee, 0.88, call.line, "receiver_import")

    def _ruby_written_receiver(self, file_path: str, call: CallSite) -> str:
        """The receiver as written at the call: ``Billing::Invoice`` where the site holds ``Invoice``.

        ``ruby.scm`` captures only a namespaced receiver's last segment, which
        the class index keys on; the Zeitwerk lookup needs the whole path, or
        ``Billing::Invoice.new`` binds to a top-level ``Invoice``. Read back
        off the call's line; a line that does not show the call as expected
        leaves the captured name.
        """
        lines = self._lines_of(file_path)
        text = lines[call.line - 1] if 0 < call.line <= len(lines) else ""
        receiver = re.escape(call.receiver_name or "")
        pattern = rf"((?:::)?(?:[A-Z]\w*::)*{receiver})\s*\.\s*{re.escape(call.target_name)}\b"
        m = re.search(pattern, text)
        return m.group(1) if m else (call.receiver_name or "")

    def _resolve_ruby_conventional_receiver(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``@conversation.toggle_status`` → ``Conversation#toggle_status``.

        Rails names a variable after the model it holds. The receiver is
        camelized, resolved through the Zeitwerk index, and bound only when
        that class's file declares the method. Ceiling: a variable named after
        a model but holding something else binds wrongly when the model also
        declares the method, so the edge carries the global tier's confidence.
        """
        m = _RUBY_CONVENTIONAL_RECEIVER.match(call.receiver_name or "")
        index = self._get_rails_index() if m is not None else None
        if index is None:
            return None
        constant = "".join(part.capitalize() for part in m.group(1).split("_"))
        target = index.resolve(constant, file_path)
        if target is None or target == file_path:
            return None
        callee = self._ruby_method_in(target, constant, call.target_name)
        if callee is None:
            return None
        return ResolvedCall(caller_id, callee, 0.75, call.line, "receiver_typed_global")

    def _resolve_apex_namespace_type(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``new Foo(..)``: the type its name means in the caller's project.

        A bare Apex name reaches no other class's method, so only a type is
        looked up. The class and its constructors share the name, which is
        why the uniqueness-gated global tier refuses this call.
        """
        type_id = self._apex_head_type(file_path, caller_id, call.target_name)
        # Only the type's own spelling: ``execute()`` inherited from a platform
        # class is not ``new Execute()``.
        if type_id is None or self._symbols_by_id[type_id].name != call.target_name:
            return None
        hit = self._apex_type_call(file_path, caller_id, type_id, call.line, "same_package")
        if hit is not None and hit.origin == "receiver_same_file":
            return replace(hit, confidence=0.95, origin="same_file")
        return hit

    def _resolve_apex_receiver_type(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``Foo.m()``, ``Outer.Inner.m()``, ``new Outer.Inner()``: the receiver names a type.

        A receiver the caller declares as a local, parameter or field is a
        variable, whatever class shares its folded name: it is left to the
        typed fallback. ``this`` and ``super`` are left to their own tiers.
        """
        receiver = call.receiver_name or ""
        if receiver in ("this", "super") or self._apex_variable(file_path, caller_id, receiver):
            return None
        type_id = self._apex_type(file_path, caller_id, receiver)
        if type_id is None:
            # ``Affiliations.get()`` on a local declared ``affiliations``.
            variable = self._apex_variable_spelling(file_path, caller_id, receiver)
            # One hop: the typed lookup asks this strategy again with the declared type.
            if variable is None or self._apex_retyping:
                return None
            self._apex_retyping = True
            try:
                return self._resolve_typed_receiver(
                    file_path, replace(call, receiver_name=variable), caller_id
                )
            finally:
                self._apex_retyping = False
        return self._apex_member_call(file_path, call, caller_id, type_id)

    def _apex_member_call(
        self, file_path: str, call: CallSite, caller_id: str, type_id: str
    ) -> ResolvedCall | None:
        """The member *call* names on the type *type_id*: a member type, a method, an inherited one.

        The name as written first: ``X.errors()`` is the method even where
        ``X`` also nests a class ``Errors``, which ``new X.Errors()`` means.
        """
        sym_id = self._declares(type_id, call.target_name)
        if sym_id is None:
            member = self._get_apex_namespaces().member_type(type_id, call.target_name)
        else:
            member = sym_id if self._symbols_by_id[sym_id].kind in _TYPE_KINDS else None
        if member is not None:
            return self._apex_type_call(
                file_path, caller_id, member, call.line, "receiver_same_package"
            )
        # A property of the name is data, never the callee: an ancestor's method may be.
        if sym_id is None or self._symbols_by_id[sym_id].kind not in _FUNCTION_KINDS:
            sym_id = self._ancestor_method(
                type_id, call.target_name, caller_id, class_chain_first=True
            )
        if sym_id is None or sym_id == caller_id:
            return None
        if self._symbols_by_id[sym_id].kind not in _FUNCTION_KINDS:
            return None
        if self._symbol_paths_by_id.get(sym_id) == file_path:
            return ResolvedCall(caller_id, sym_id, 0.93, call.line, "receiver_same_file")
        return ResolvedCall(caller_id, sym_id, 0.90, call.line, "receiver_same_package")

    def _apex_variable_spelling(self, file_path: str, caller_id: str, receiver: str) -> str | None:
        """The local, parameter or field *receiver* names in another case, as declared."""
        if "." in receiver:
            return None
        declared = (
            *self._declared_types_in(file_path, caller_id, "apex"),
            *self._field_types_in(file_path, "apex").get(self._caller_class_id(caller_id), {}),
        )
        folded = receiver.lower()
        return next((name for name in declared if name.lower() == folded and name != receiver), None)

    def _apex_variable(self, file_path: str, caller_id: str, receiver: str) -> bool:
        """Is the head of *receiver* a local, parameter or field the caller declares?"""
        head = receiver.partition(".")[0]
        type_name, _, _ = self._receiver_type_and_scope(file_path, caller_id, "apex", head)
        return type_name is not None

    def _resolve_dart_named_constructor(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``Foo.named(..)`` or ``p.Foo.named(..)``: the class, when its body declares it.

        A Dart named or factory constructor is no symbol, so the call binds to
        its class, as ``Foo(..)`` does. A static member of the name is a symbol
        and is left to the member tiers. Through an import prefix the class is
        the one the prefixed library declares, and the edge is a
        ``module_alias`` one, as ``p.Foo(..)`` draws.
        """
        prefix, _, class_name = (call.receiver_name or "").rpartition(".")
        if prefix:
            return self._resolve_dart_prefixed_constructor(
                file_path, call, caller_id, prefix, class_name
            )
        if class_name not in self._known_type_names:
            return None
        hit = self._class_seen_from(file_path, caller_id, class_name, call.line)
        if hit is None or self._declares(hit.callee_id, call.target_name) is not None:
            return None
        return hit if call.target_name in self._dart_constructors_of(hit.callee_id) else None

    def _resolve_dart_prefixed_constructor(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        prefix: str,
        class_name: str,
    ) -> ResolvedCall | None:
        """``p.Foo.named(..)``: *prefix* must be an import prefix of the caller's file.

        Only ``prefix.Class`` is read: a longer path is a field chain, not a
        library qualifier. The class is looked up in the prefixed library and
        what it re-exports, and must declare the constructor.
        """
        module_file = self._module_aliases.get(file_path, {}).get(prefix)
        if module_file is None or "." in prefix or class_name not in self._known_type_names:
            return None
        declaring = self._barrel_origins.get(module_file, {}).get(class_name) or module_file
        class_id = self._only_type_in(declaring, class_name)
        if class_id is None or self._declares(class_id, call.target_name) is not None:
            return None
        if call.target_name not in self._dart_constructors_of(class_id):
            return None
        return ResolvedCall(caller_id, class_id, 0.88, call.line, "module_alias")

    def _dart_constructors_of(self, class_id: str) -> frozenset[str]:
        """The named constructors the Dart class *class_id* declares, scanned once."""
        found = self._dart_constructors.get(class_id)
        if found is None:
            class_file = self._symbol_paths_by_id.get(class_id, "")
            start, end = self._spans_for(class_file).get(class_id, (1, 0))
            body = "\n".join(self._text_of(class_file).splitlines()[start - 1 : end])
            found = dart_named_constructors(body, self._symbols_by_id[class_id].name)
            _store_capped(self._dart_constructors, class_id, found, _BODY_TYPE_CACHE_ENTRIES)
        return found

    def _extension_receiver_member_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """A bare call in a Kotlin extension, read as ``this.name(..)`` on the extended type.

        Inside ``fun A.run() = go()`` the implicit ``this`` is an ``A``, and a
        member of ``A`` (or of one of its ancestors) beats any top-level name an
        import brings in. Only a repo class the name resolves to uniquely is
        asked, and only outside a lambda, whose receiver a text scan cannot
        type. A receiver with no such member answers nothing, so the later
        tiers run as before.
        """
        if call.receiver_name or call.receiver_call is not None or call.scope_name:
            return None
        caller = self._symbols_by_id.get(caller_id)
        if caller is None or caller.language != "kotlin" or caller.kind not in _FUNCTION_KINDS:
            return None
        receiver = self._kotlin_receiver(caller)
        if receiver is None or self._call_in_lambda(file_path, call, caller):
            return None
        class_ids = {
            sym_id
            for sym_id in self._global_symbols.get(receiver, ())
            if (symbol := self._symbols_by_id.get(sym_id)) is not None
            and symbol.kind in _TYPE_KINDS
        }
        if len(class_ids) != 1:
            return None
        class_id = next(iter(class_ids))
        own = self._declares(class_id, call.target_name)
        if self._is_member(own, caller_id):
            return ResolvedCall(caller_id, own, 0.95, call.line, "enclosing_class")
        inherited = self._ancestor_method(class_id, call.target_name, caller_id)
        if self._is_member(inherited, caller_id):
            return ResolvedCall(caller_id, inherited, 0.90, call.line, "enclosing_inherited")
        return None

    def _is_member(self, sym_id: str | None, caller_id: str) -> bool:
        """Is *sym_id* a real member, not the caller or an extension of the type?"""
        symbol = self._symbols_by_id.get(sym_id or "")
        return symbol is not None and sym_id != caller_id and not symbol.extension_receiver

    def _lacks_extension_receiver(self, file_path: str, call: CallSite, callee_id: str) -> bool:
        """Is *callee_id* a Kotlin extension this bare call has no receiver for?

        Written bare, ``digest(..)`` reaches ``fun AuthenticationConfig.digest``
        only where the implicit ``this`` is that type: in a member or an
        extension of it or of a subtype, or in a lambda, whose receiver
        (``routing { .. }``) a text scan cannot type and so never refuses.
        """
        receiver = self._extension_receiver(callee_id)
        if receiver is None:
            return False
        caller = self._symbols_by_id.get(call.caller_symbol_id or "")
        if receiver in self._receivers_in_scope(file_path, caller):
            return False
        return not self._call_in_lambda(file_path, call, caller)

    def _imported_extension_by_receiver(
        self, file_path: str, call: CallSite, binding: NamedBinding, published: str
    ) -> str | None:
        """The declaration of an imported Kotlin name this bare call has a receiver for.

        ``import okio.internal.commonIndexOf`` resolves to every file of the
        package that declares it. Each receiver's first declaration is a
        candidate (an ``expect`` and its ``actual`` share one) and the implicit
        ``this`` picks: None when more than one fits or none does.
        """
        if call.receiver_name or self._language_of(file_path) != "kotlin":
            return published
        by_receiver = self._declarations_by_receiver(binding, call.target_name)
        if len(by_receiver) < 2:
            return published
        fits = [
            sym_id
            for sym_id in by_receiver.values()
            if not self._lacks_extension_receiver(file_path, call, sym_id)
        ]
        return fits[0] if len(fits) == 1 else None

    def _declarations_by_receiver(self, binding: NamedBinding, name: str) -> dict[str | None, str]:
        """Each receiver's first declaration of *name* among the files *binding* resolved to."""
        by_receiver: dict[str | None, str] = {}
        for path in binding.candidate_files:
            sym_id = self._imported_symbol(replace(binding, source_file=path), name)
            if sym_id is None or (symbol := self._symbols_by_id.get(sym_id)) is None:
                continue
            by_receiver.setdefault(self._kotlin_receiver(symbol), sym_id)
        return by_receiver

    def _extension_receiver(self, callee_id: str) -> str | None:
        """The repo class a Kotlin extension needs as ``this``.

        None for an external receiver (``List<String>``, a library base the
        caller may extend) or an alias: no repo class says which callers
        have one, so nothing is refused.
        """
        callee = self._symbols_by_id.get(callee_id)
        if callee is None or callee.language != "kotlin" or callee.kind not in _FUNCTION_KINDS:
            return None
        receiver = self._kotlin_receiver(callee)
        return receiver if receiver in self._known_type_names else None

    def _receivers_in_scope(self, file_path: str, caller: Symbol | None) -> set[str]:
        """The bare type names ``this`` may be outside any lambda of *caller*."""
        if caller is not None:
            return self._implicit_receivers(caller)
        script = _gradle_script_receiver(file_path)
        return {script} if script else set()

    def _call_in_lambda(self, file_path: str, call: CallSite, caller: Symbol | None) -> bool:
        """Is *call* inside a lambda of *caller*? True when the text cannot tell."""
        lines = self._text_of(file_path).splitlines()
        start = caller.start_line if caller is not None else 1
        if not 1 <= start <= call.line <= len(lines):
            return True
        last = lines[call.line - 1]
        at = re.search(rf"(?<![\w.]){re.escape(call.target_name)}\b", last)
        source = "\n".join([*lines[start - 1 : call.line - 1], last[: at.start() if at else 0]])
        return in_lambda(source, caller is not None and caller.kind in _FUNCTION_KINDS)

    def _kotlin_receiver(self, symbol: Symbol) -> str | None:
        """The type a Kotlin function extends, as the parser read it off its header."""
        return symbol.extension_receiver

    def _implicit_receivers(self, caller: Symbol) -> set[str]:
        """The bare type names ``this`` may be inside *caller*."""
        extended = self._kotlin_receiver(caller) if caller.language == "kotlin" else None
        names = {extended} if extended else set()
        names.update(self._names_of_classes(self._receiver_classes(caller)))
        parsed = self._parsed_files.get(self._symbol_paths_by_id.get(caller.id, ""))
        names.update(
            bare_type_name(h.parent_name)
            for h in (parsed.heritage if parsed else ())
            if h.child_name in names
        )
        return names

    def _receiver_classes(self, caller: Symbol) -> list[str]:
        """The class whose code *caller* is, then each outer class an ``inner`` one sees."""
        if caller.kind in _TYPE_KINDS:
            class_id = caller.id
        elif caller.parent_name:
            class_id = self._caller_class_id(caller.id)
        else:
            return []
        found = []
        while (symbol := self._symbols_by_id.get(class_id)) is not None:
            found.append(class_id)
            if "inner" not in symbol.modifiers:
                break
            class_id = outer_scope(class_id)
        return found

    def _names_of_classes(self, class_ids: list[str]) -> set[str]:
        """The names of *class_ids* and of their repo ancestors."""
        return {
            symbol.name
            for class_id in class_ids
            for symbol in map(self._symbols_by_id.get, (class_id, *self._ancestors_of(class_id)))
            if symbol is not None
        }
