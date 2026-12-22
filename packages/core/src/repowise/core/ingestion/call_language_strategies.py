"""Per-language call strategies mixed into ``CallResolver``.

Each resolves what a language-neutral tier cannot: package siblings, build
targets and crate roots that no import statement names.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .call_inheritance import _EXTERNAL_PREFIX
from .call_receiver_typing import (
    _BODY_TYPE_CACHE_ENTRIES,
    _FUNCTION_KINDS,
    _TYPE_KINDS,
    _store_capped,
)
from .extractors.tcl import tcl_scope
from .lang_helpers.kotlin_lambdas import in_lambda
from .languages.csharp_same_namespace import _BCL_COMMON_TYPES, _USING_ALIAS_RE, _USING_NS_RE
from .languages.perl_packages import PerlImport, PerlPackageIndex
from .languages.receiver_types import dart_named_constructors
from .languages.tcl_sources import TclSourceIndex
from .models import CallSite, HeritageRelation, NamedBinding, ParsedFile, Symbol
from .resolved_call import ResolvedCall
from .resolvers.dotnet.namespace_map import (
    declared_namespaces,
    enclosing_namespaces,
    scan_type_declarations,
)
from .resolvers.jvm_gradle import (
    SourceSetGraph,
    build_source_set_graph,
    declaration_rank,
    source_set_dir,
)
from .resolvers.perl import is_perl_pragma
from .source_text import source_bytes
from .symbol_identity import base_symbol_id, outer_scope
from .type_names import bare_type_name, dotted_type_segments


class CallEngine(Protocol):
    """Answers every call of one language in place of the tiers."""

    def edges(self, file_path: str, call: CallSite) -> tuple[ResolvedCall, ...]:
        """The repo symbols *call* reaches; empty when it leaves the repo or is not known."""
        ...


@dataclass(frozen=True, slots=True)
class _LanguageCallStrategies:
    """What a language resolves that the language-neutral tiers cannot.

    ``free`` runs after the same-file tier and before the import tiers;
    ``member`` runs before every receiver strategy; ``member_fallback`` runs
    after all of them, so a strategy there only ever sees a call nothing else
    claimed and can only add an edge. ``constructor`` runs ahead of ``member``,
    even for a name no symbol carries, since a named constructor is no symbol.
    ``free_fallback`` runs after the import and inherited tiers and before the
    global one, so it sees only a bare call nothing grounded claimed.
    All five stop at the first hit.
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
    :class:`CallEngine`. With one, no strategy above is asked.
    """

    free: tuple[str, ...] = ()
    free_fallback: tuple[str, ...] = ()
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
    free=("_resolve_cpp_scoped_call", "_resolve_cpp_same_target"),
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
        free_fallback=("_resolve_csharp_constructed_type",),
        member_fallback=_TYPED_RECEIVER,
        inherited_fields=True,
    ),
    "python": _LanguageCallStrategies(member_fallback=_TYPED_RECEIVER),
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
    # Rust walks a module-path receiver (`crate::a::f()`, `super::f()`) down
    # the module tree, types a local or parameter, and walks a `self.field`
    # receiver through the struct's field declarations. A chained call is
    # resolved by its inner call's return type or not at all.
    "rust": _LanguageCallStrategies(
        member=("_resolve_rust_module_path",),
        member_fallback=_TYPED_RECEIVER,
        chain_bare_fallback=False,
    ),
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


def _csharp_lookup_levels(
    text: str, project_usings: frozenset[str]
) -> tuple[tuple[frozenset[str], str, float], ...]:
    """Where C# looks for a bare type name in *text*, as ``(namespaces, origin, confidence)``.

    Each namespace the file declares and each one around it, innermost first,
    then the global namespace with every ``using`` as one level: two types the
    usings bring in are ambiguous to the compiler too. Ceiling: the text is
    read as one scope, so a ``using`` inside a namespace block counts at file
    level and a file declaring two namespaces sees both chains.
    """
    chain = {
        outer for ns in declared_namespaces(text) for outer in enclosing_namespaces(ns) if outer
    }
    innermost_first = sorted(chain, key=lambda ns: -ns.count("."))
    # ``using static`` names a type, whose members are not types in scope.
    usings = {m.group(1) for m in _USING_NS_RE.finditer(text) if "static" not in m.group(0)}
    return (
        *((frozenset({ns}), "same_package", 0.90) for ns in innermost_first),
        (frozenset({"", *usings, *project_usings}), "import_merged", 0.85),
    )


def _type_argument_count(line: str, at: int) -> int:
    """The type arguments a ``<..>`` at *at* in *line* lists, 0 when none opens there."""
    if line[at : at + 1] != "<":
        return 0
    depth, count = 0, 1
    for char in line[at:]:
        depth += (char == "<") - (char == ">")
        if depth == 0:
            return count
        count += char == "," and depth == 1
    return count


def _scope_segments(symbol: Symbol) -> tuple[str, ...]:
    """The scope segments a type or namespace block opens: ``Box`1``, or ``ns:A``, ``ns:B``.

    A namespace segment is marked, so it never reads as a type of that name.
    """
    if symbol.kind == "module":
        return tuple(f"ns:{part}" for part in symbol.name.split("."))
    arity = symbol.type_parameter_count or 0
    return (f"{symbol.name}`{arity}" if arity else symbol.name,)


def _nested_scopes(
    symbols: Iterable[Symbol], heritage: Iterable[HeritageRelation]
) -> list[tuple[Symbol, tuple[str, ...], frozenset[str]]]:
    """Each type and namespace block in source order, the segments around it, its bases.

    Nesting is read from line spans: a scope holds the next one only when
    its span holds that one's whole span, so ``} class B {`` is a sibling.
    """
    bases: dict[tuple[str, int], set[str]] = defaultdict(set)
    for relation in heritage:
        bases[(relation.child_name, relation.line)].add(bare_type_name(relation.parent_name))
    ordered = sorted(
        (s for s in symbols if s.kind in _TYPE_KINDS or s.kind == "module"),
        key=lambda s: (s.start_line, -s.end_line),
    )
    scopes: list[tuple[Symbol, tuple[str, ...], frozenset[str]]] = []
    open_scopes: list[tuple[Symbol, tuple[str, ...]]] = []
    for symbol in ordered:
        while open_scopes and not _spans_within(symbol, open_scopes[-1][0]):
            open_scopes.pop()
        outer = open_scopes[-1][1] + _scope_segments(open_scopes[-1][0]) if open_scopes else ()
        inherited = frozenset(bases.get((symbol.name, symbol.start_line), ()))
        scopes.append((symbol, outer, inherited))
        open_scopes.append((symbol, outer))
    return scopes


def _spans_within(inner: Symbol, outer: Symbol) -> bool:
    return outer.start_line <= inner.start_line and inner.end_line <= outer.end_line


def _scope_lookup(
    named: list[tuple[Symbol, tuple[str, ...]]],
    around: list[tuple[Symbol, tuple[str, ...], frozenset[str]]],
) -> tuple[str, Symbol | None]:
    """Walk out from the innermost scope of *around* to the first holding one of *named*.

    ``("handled", type)`` names it, ``("handled", None)`` refuses (two at
    that scope, or one whose id a declaration elsewhere shares), and with
    none in scope ``"elsewhere"`` (two or more out of scope) or ``"flat"``.
    """
    # Outermost first, one segment per type and per dotted namespace part.
    here = around[-1][1] + _scope_segments(around[-1][0]) if around else ()
    for depth in range(len(here), -1, -1):
        visible = _declared_in(named, around, here[:depth])
        if not visible:
            continue
        ((found_id, found_outer), found), *rest = visible.items()
        shared = any(t.id == found_id and outer != found_outer for t, outer in named)
        # Two levels deep, two types can share one id and its one node.
        return "handled", None if rest or shared else found
    declarations = {(t.id, outer) for t, outer in named}
    return ("elsewhere" if len(declarations) > 1 else "flat"), None


def _declared_in(
    named: list[tuple[Symbol, tuple[str, ...]]],
    around: list[tuple[Symbol, tuple[str, ...], frozenset[str]]],
    chain: tuple[str, ...],
) -> dict[tuple[str, tuple[str, ...]], Symbol]:
    """The *named* declarations scope *chain* holds, else those its own base classes hold.

    A type's own members hide what it inherits. Keyed by ``(id, scope)``, so
    ``partial`` fragments of one type count once.
    """
    own = {(t.id, outer): t for t, outer in named if outer == chain}
    if own:
        return own
    bases = next((b for t, o, b in around if o + _scope_segments(t) == chain), ())
    return {(t.id, outer): t for t, outer in named if outer and outer[-1].split("`")[0] in bases}


class LanguageStrategiesMixin:
    """Language-specific strategies and the lazy workspace indexes they read."""

    def _init_workspace_indexes(self, repo_path: str | None, jvm_index: Any = None) -> None:
        self._engines: dict[str, CallEngine] = {}  # by builder name, made on first use

        # Rust cross-crate resolution
        self._repo_path = repo_path
        self._rust_crate_src: dict[str, str] | None = None  # lazy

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

        # {C# file: (types and namespace blocks with their scopes, types by name)}
        self._csharp_type_nesting: dict[str, Any] = {}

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

        # {C# file: {top-level type name: namespace}}, read off its source, and
        # {C# file: where a bare type name in it is looked up}.
        self._csharp_type_namespaces: dict[str, dict[str, str]] = {}
        self._csharp_lookups: dict[
            str, tuple[frozenset[str], tuple[tuple[frozenset[str], str, float], ...]]
        ] = {}

        # Independent builds in the repo (lazy BuildRoots), and the build roots
        # each file's imports land in.
        self._build_roots: Any = None
        self._imported_roots: dict[str, frozenset[str | None]] = {}

    def _get_rust_crate_src(self) -> dict[str, str]:
        """Lazily build a mapping from normalised crate name to src/ dir."""
        if self._rust_crate_src is not None:
            return self._rust_crate_src
        self._rust_crate_src = {}
        if not self._repo_path:
            return self._rust_crate_src
        from .resolvers.rust_workspace import get_or_build_cargo_workspace_index

        class _Ctx:
            def __init__(self, rp, pf):
                self.repo_path = rp
                self.parsed_files = pf

        ctx = _Ctx(self._repo_path, self._parsed_files)
        ws = get_or_build_cargo_workspace_index(ctx)
        if ws:
            for crate in ws.crates:
                for import_name in crate.import_names:
                    # First crate wins, as CargoWorkspaceIndex.lookup does.
                    self._rust_crate_src.setdefault(import_name, crate.src_dir)
        return self._rust_crate_src

    def _get_go_index(self) -> Any:
        """Lazily build the GoPackageIndex (or None if unavailable).

        Mirrors ``_get_rust_crate_src``: the resolver runs without a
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
        found = [
            sym_id
            for path in self._cpp_include_closure(file_path)
            if (sym_id := self._file_top_level.get(path, {}).get(call.target_name))
            and getattr(self._symbols_by_id.get(sym_id), "kind", None) == "function"
            and (not scope or self._cpp_in_namespace(sym_id, bare_type_name(scope)))
        ]
        settled = self._collapse_declarations(found)
        if len(settled) != 1 or caller_id in settled:
            return None
        sym_id = settled.pop()
        if self._symbol_paths_by_id.get(sym_id) == file_path:
            return ResolvedCall(caller_id, sym_id, 0.95, call.line, "same_file")
        return ResolvedCall(caller_id, sym_id, 0.85, call.line, "import_merged")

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
            return self._resolve_one(file_path, replace(call, receiver_name=None))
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
        target = self._file_methods.get(path, {}).get((symbol.name, symbol.name), type_id)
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

    def _resolve_csharp_constructed_type(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """``new Foo(..)`` that no import tier reached: the one type of that name in scope.

        C# finds a bare type name in the caller's namespace, then in each one
        around it, then in the namespaces a ``using`` brings in: the file's
        own, every ``global using`` in its project and the project's MSBuild
        ``<Using>`` items. Two types at the first level holding one refuse.
        With none visible, a name the repository declares once is taken, as
        the global tier would were the constructor not a second symbol of
        that name.
        """
        name = call.target_name
        # A C++ construction never names a C# type, even in a repo holding both.
        if call.receiver_name or name not in self._csharp_type_names:
            return None
        if self._language_of(file_path) in ("c", "cpp"):
            return None
        arity = self._constructed_arity(file_path, call)
        found = None if arity is None else self._csharp_type_in_scope(file_path, name, arity)
        if found is None:
            return None
        type_id, origin, confidence = found
        return self._csharp_type_call(type_id, caller_id, call, origin, confidence)

    def _csharp_constructed_type_is_ambiguous(self, file_path: str, call: CallSite) -> bool:
        """Whether ``new Name<T>(..)`` sees multiple types at its first lookup level."""
        name = call.target_name
        if call.receiver_name or name not in self._csharp_type_names:
            return False
        arity = self._constructed_arity(file_path, call)
        if arity is None:
            return False
        aliases, levels = self._csharp_lookup(file_path)
        if name in aliases:
            return False
        types = [
            (namespace, type_id)
            for namespace, type_id, type_arity in self._csharp_constructible_types(name)
            if type_arity == arity
        ]
        for level, _origin, _confidence in levels:
            visible = [type_id for namespace, type_id in types if namespace in level]
            if visible:
                return len(visible) > 1
        return False

    def _csharp_same_file_construction(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[bool, ResolvedCall | None] | None:
        """The same-file tier's ``(handled, edge)`` for a C# ``new Name``, None for the flat table."""
        verdict, hit = self._csharp_type_in_file_scope(file_path, call, caller_id)
        if verdict == "flat":
            return None
        if verdict == "elsewhere":
            # Only the namespace and ``using`` tier: it reads top-level types,
            # where a later name tier would take one of this file's nested ones.
            # It keys a file's types by name, so it cannot pick between this
            # file's own declarations of the name either.
            hit = self._resolve_csharp_constructed_type(file_path, call, caller_id)
            if hit is not None and self._symbol_paths_by_id.get(hit.callee_id) == file_path:
                hit = None
        return True, hit

    def _csharp_type_in_file_scope(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> tuple[str, ResolvedCall | None]:
        """``new Name(..)`` read against the types this file declares, as ``(verdict, edge)``.

        The verdict is ``"handled"`` for an edge or a refusal, ``"elsewhere"``
        when no type this file declares in scope is meant (the namespace and
        ``using`` tier may still find a top-level one), and ``"flat"`` for the
        file's own name table.

        C# looks a bare type name up in the type around the site, then in the
        types it inherits from, then outward through each type and namespace
        around it. The scopes come from line spans, not ids: a nested type's
        id keeps one parent segment, so the 30 ``DatabaseInitializer``
        classes of one test file share a name and their members one id. The
        first scope declaring *Name* answers; two declarations there refuse,
        as does one whose id a declaration in another scope holds too
        (``A.B.C`` beside ``D.B.C``). With none in scope, two or more
        declarations elsewhere in the file are not taken and only the
        namespace tier looks further, and a lone one is left to the flat
        table, as a type nested in a base class another file declares may
        be. Ceilings: a base
        class declared in another file is not searched for nested types, and
        the scopes are line spans, so two types on one line share a scope.
        """
        if call.receiver_name or call.scope_name:
            return "flat", None
        scopes, by_name, _ = self._csharp_scopes(file_path)
        candidates = by_name.get(call.target_name)
        if not candidates:
            return "flat", None
        arity = self._constructed_arity(file_path, call)
        named = [
            (t, outer)
            for t, outer, _ in candidates
            if arity is None or (t.type_parameter_count or 0) == arity
        ]
        if not named:
            # The file declares the name, but none with the arity written here.
            return "elsewhere", None
        around = [e for e in scopes if e[0].start_line <= call.line <= e[0].end_line]
        verdict, found = _scope_lookup(named, around)
        if found is None:
            return verdict, None
        return verdict, self._csharp_scoped_type_call(file_path, found, caller_id, call)

    def _csharp_scopes(
        self, file_path: str
    ) -> tuple[
        list[tuple[Symbol, tuple[str, ...], frozenset[str]]],
        dict[str, list[tuple[Symbol, tuple[str, ...], frozenset[str]]]],
        dict[str, list[Symbol]],
    ]:
        """*file_path*'s scopes in source order, its types by name, its members by overload id.

        A scope is a type or namespace block, with the scope segments around
        it and the bare names of the types it inherits from.
        """
        found = self._csharp_type_nesting.get(file_path)
        if found is not None:
            return found
        parsed = self._parsed_files.get(file_path)
        symbols = parsed.symbols if parsed else ()
        scopes = _nested_scopes(symbols, parsed.heritage if parsed else ())
        by_name: dict[str, list[tuple[Symbol, tuple[str, ...], frozenset[str]]]] = defaultdict(list)
        for entry in scopes:
            if entry[0].kind in _TYPE_KINDS:
                by_name[entry[0].name].append(entry)
        members: dict[str, list[Symbol]] = defaultdict(list)
        for symbol in symbols:
            if symbol.kind not in _TYPE_KINDS and symbol.kind != "module":
                members[base_symbol_id(symbol.id)].append(symbol)
        found = (scopes, dict(by_name), dict(members))
        _store_capped(self._csharp_type_nesting, file_path, found, _BODY_TYPE_CACHE_ENTRIES)
        return found

    def _csharp_written_arity(self, file_path: str, call: CallSite) -> int | None:
        """How many type arguments the site writes after its type name, None when unread.

        Read from the name's own bytes, so a second ``new`` on the line or type
        arguments that run onto the next line count for their own site.
        """
        raw = self._raw_source(file_path)
        name = call.target_name.encode()
        at = call.start_byte + len(name)
        if raw[call.start_byte : at] != name:
            return None
        while raw[at : at + 1].isspace():
            at += 1
        if raw[at : at + 1] != b"<":
            return 0
        depth, count = 0, 1
        for byte in raw[at:]:
            depth += (byte in b"<([") - (byte in b">)]")
            if depth == 0:
                return count
            count += byte == ord(",") and depth == 1
        return None

    def _csharp_scoped_type_call(
        self, file_path: str, type_symbol: Symbol, caller_id: str, call: CallSite
    ) -> ResolvedCall | None:
        """The type tier's edge to *type_symbol*: its constructor, else the type.

        Constructors of two same-named types in one file can share their
        ``Name::Name`` id, its graph node and its overload set. The
        constructor is kept only when every member of its set in this file is
        declared directly in *type_symbol* (any ``partial`` fragment of it);
        otherwise the edge stops at the type, whose id names its enclosing type.
        """
        hit = self._csharp_type_call(type_symbol.id, caller_id, call, "same_file", 0.95)
        if hit is None or hit.callee_id == type_symbol.id:
            return hit
        if self._symbol_paths_by_id.get(hit.callee_id) != file_path:
            return hit  # a partial fragment's constructor, in another file
        scopes, _, members = self._csharp_scopes(file_path)
        ctor_set = members.get(base_symbol_id(hit.callee_id), ())
        if all(self._csharp_owner_id(scopes, member) == type_symbol.id for member in ctor_set):
            return hit
        if type_symbol.id == caller_id:
            return None
        return ResolvedCall(caller_id, type_symbol.id, 0.95, call.line, "same_file")

    @staticmethod
    def _csharp_owner_id(
        scopes: list[tuple[Symbol, tuple[str, ...], frozenset[str]]], member: Symbol
    ) -> str | None:
        """The id of the innermost type whose span holds *member*."""
        owner = None
        for t, _, _ in scopes:  # outermost first, so the last holding it is innermost
            if t.kind in _TYPE_KINDS and t.start_line <= member.start_line <= t.end_line:
                owner = t.id
        return owner

    def _constructed_arity(self, file_path: str, call: CallSite) -> int | None:
        """How many type arguments *call*'s line writes after ``new Name``, None for no ``new``.

        Counted at the site's own name where its bytes are read, so a second
        ``new`` on the line has its own count. A site records neither ``new``
        nor its type arguments, and a bare
        ``Foo()`` may be a local function or a ``using static`` method no
        tier indexed.
        """
        lines = self._lines_of(file_path)
        line = lines[call.line - 1] if 0 < call.line <= len(lines) else ""
        match = re.search(rf"\bnew\s+{re.escape(call.target_name)}\b\s*", line)
        if match is None:
            return None
        written = self._csharp_written_arity(file_path, call)
        return _type_argument_count(line, match.end()) if written is None else written

    def _csharp_type_in_scope(
        self, file_path: str, name: str, arity: int
    ) -> tuple[str, str, float] | None:
        """``(type id, origin, confidence)`` of the one type *name* with *arity* means here."""
        types = [
            (ns, type_id) for ns, type_id, n in self._csharp_constructible_types(name) if n == arity
        ]
        aliases, levels = self._csharp_lookup(file_path)
        if not types or name in aliases:  # ``using Foo = X.Bar;`` shadows every type Foo
            return None
        for level, origin, confidence in levels:
            visible = [type_id for namespace, type_id in types if namespace in level]
            if visible:
                return (visible[0], origin, confidence) if len(visible) == 1 else None
        if len(types) > 1 or name in _BCL_COMMON_TYPES:
            return None
        return types[0][1], "global_unique", 0.50

    def _csharp_lookup(
        self, file_path: str
    ) -> tuple[frozenset[str], tuple[tuple[frozenset[str], str, float], ...]]:
        """*file_path*'s ``using`` aliases and the levels a bare type name is looked up in."""
        found = self._csharp_lookups.get(file_path)
        if found is None:
            text = self._text_of(file_path)
            found = (
                frozenset(m.group(1) for m in _USING_ALIAS_RE.finditer(text)),
                _csharp_lookup_levels(
                    text, self._csharp_project_usings.get(file_path, frozenset())
                ),
            )
            self._csharp_lookups[file_path] = found
        return found

    def _csharp_constructible_types(self, name: str) -> list[tuple[str, str, int]]:
        """``(namespace, type id, arity)`` for each top-level C# class or struct named *name*.

        The fragments of one ``partial`` type count once, under the first;
        ``Box`` and ``Box<T>`` are two types.
        """
        found: dict[tuple[str, tuple[str, ...], int], str] = {}
        for sym_id in self._global_symbols.get(name, ()):
            symbol = self._symbols_by_id[sym_id]
            if symbol.language != "csharp" or symbol.kind not in ("class", "struct"):
                continue
            path = self._symbol_paths_by_id[sym_id]
            namespace = self._csharp_top_level_types(path).get(name)
            if namespace is None:  # nested: visible by bare name only inside its outer type
                continue
            fragments = self._partial_fragments.get((path, name)) or (path,)
            found.setdefault((namespace, fragments, symbol.type_parameter_count or 0), sym_id)
        return [(namespace, sym_id, arity) for (namespace, _, arity), sym_id in found.items()]

    def _csharp_top_level_types(self, path: str) -> dict[str, str]:
        """``{type name: namespace}`` for the top-level types *path* declares."""
        types = self._csharp_type_namespaces.get(path)
        if types is None:
            types = {
                decl.name: decl.namespace
                for decl in scan_type_declarations(self._text_of(path))
                if decl.qualified == decl.name
            }
            self._csharp_type_namespaces[path] = types
        return types

    def _csharp_type_call(
        self, type_id: str, caller_id: str, call: CallSite, origin: str, confidence: float
    ) -> ResolvedCall | None:
        """``new T(..)``: *type_id*'s constructor, else the type.

        Also the type when ``partial`` fragments each declare constructors:
        an overload set is chosen within one file, so it could not pick
        among them.
        """
        name = call.target_name
        path = self._symbol_paths_by_id[type_id]
        # A generic type beside a same-named plain one owns its members as ``Box`1``.
        arity = self._symbols_by_id[type_id].type_parameter_count or 0
        owner = f"{name}`{arity}" if arity and type_id.endswith(f"`{arity}") else name
        ctors = [
            ctor
            for fragment in self._partial_fragments.get((path, name)) or (path,)
            if (ctor := self._file_methods.get(fragment, {}).get((owner, name))) is not None
        ]
        target = ctors[0] if len(ctors) == 1 else type_id
        if target == caller_id:
            return None
        return ResolvedCall(caller_id, target, confidence, call.line, origin)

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
