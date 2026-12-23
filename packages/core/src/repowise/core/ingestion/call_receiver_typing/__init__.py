"""Receiver typing mixed into ``CallResolver``: ``x.m()`` typed from a declaration."""

from __future__ import annotations

import posixpath
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, NamedTuple, TypeVar

from ..lang_helpers.anonymous_classes import is_anonymous_member
from ..lang_helpers.python import is_local_definition, is_nested_function
from ..languages.receiver_types import (
    BINDING_LANGUAGES,
    CALL_SHADOW_LANGUAGES,
    CALL_TYPED_LANGUAGES,
    EXTERNAL_TYPE_LANGUAGES,
    FRAMEWORK_DECORATOR_LANGUAGES,
    IMPLICIT_FIELD_LANGUAGES,
    RANGE_LANGUAGES,
    RECEIVER_TYPE_LANGUAGES,
    STRING_LITERAL_TYPE,
    CallAssignment,
    DartCallback,
    Declaration,
    Destructuring,
    RangeScan,
    ScopeMarks,
    bound_types,
    external_type_name,
    go_named_container,
    in_spans,
    merge_spans,
    names_in_span,
    record_type,
    scan_binding_positions,
    scan_bindings,
    scan_call_assignments,
    scan_call_shadows,
    scan_declarations,
    scan_destructurings,
    scan_scope_marks,
    types_by_class,
    types_in_span,
    unwrapped_names_in_span,
)
from ..models import (
    JSX_GRAMMARS,
    STRING_LITERAL_RECEIVER,
    CallSite,
    NamedBinding,
    ParsedFile,
    Symbol,
)
from ..resolved_call import ResolvedCall
from ..return_types import (
    declared_return_type,
    normalize_return_type,
    signature_parameter_count,
    signature_parameter_range,
)
from ..symbol_identity import (
    base_symbol_id,
    id_segment_name,
    is_type_forward_declaration,
    symbols_by_id,
)
from ..type_names import (
    POINTER_LIKE_MEMBERS,
    RUST_SHARED_MEMBERS,
    bare_type_name,
    csharp_extension_receiver,
    is_resolvable_type_name,
    type_qualifier,
)

# The rest of the call_* modules read these from here.
from ._shared import (  # noqa: F401
    _FUNCTION_KINDS,
    _SOURCE_CACHE_FILES,
    _TYPE_KINDS,
    _is_module_level_function,
    _store_capped,
)
from .callbacks import CallbackParameterTypes, _TypedCallback
from .cpp import CppFieldOwners, _CppFacts
from .csharp import CSharpTypeVisibility
from .framework import FrameworkReceiverTypes
from .go import GoReturnTypes
from .java import _JAVA_TYPE_PARAMETERS, JavaTypeVisibility, _header_type_parameters  # noqa: F401
from .python import PythonReturnTypes
from .ranges import RangeVariableTypes, _is_its_own_container  # noqa: F401
from .rust import RustReturnTypes

# Languages whose extensions the extension index holds, keyed on the type extended.
# Pascal's are ``class``/``record helper for T`` methods.
_EXTENSION_LANGUAGES = frozenset({"csharp", "kotlin", "pascal", "dart"})
# Bitwise members of Kotlin's ``Int`` and ``Long`` and the parameter type each
# takes (None: the receiver's own). A member beats a same-named extension
# wherever it accepts the argument, so ``i and 0x3f`` is ``Int.and(Int)``.
_KOTLIN_BITWISE_MEMBERS = {
    "and": None,
    "or": None,
    "xor": None,
    "shl": "Int",
    "shr": "Int",
    "ushr": "Int",
}
# Members an extension of the same name can never beat: those of Kotlin's
# ``Any``, which every type has, and the common ones of the builtin types a
# library declares, which the repo's index cannot see. Not exhaustive.
_ANY_MEMBERS = frozenset({"equals", "hashCode", "toString"})
_LIBRARY_MEMBERS = frozenset(
    {
        "get",
        "set",
        "contains",
        "containsAll",
        "containsKey",
        "containsValue",
        "size",
        "isEmpty",
        "iterator",
        "indexOf",
        "lastIndexOf",
        "subList",
        "add",
        "addAll",
        "remove",
        "removeAll",
        "retainAll",
        "clear",
        "put",
        "putAll",
        "length",
        "subSequence",
        "compareTo",
    }
)


# Any Java type spelling before a declared name, for ``_declares_name``; the
# words that may precede a bare name without declaring it.
_JAVA_ANY_TYPE = r"[\w$]+(?:\.[\w$]+)*(?:<[^;{}()]*>)?(?:\[\])*(?:\.\.\.)?"
# Every name a Java owner declares with any type.
_JAVA_ANY_DECLARATION = re.compile(
    rf"(?<![\w.@$])(?P<type>{_JAVA_ANY_TYPE})\s+(?P<name>[\w$]+)\s*(?=[=;,):])"
)
# ``in``: ``foreach (var x in Items)`` declares no ``Items``. ``is``, ``as``
# and ``instanceof``: ``o is Engine`` and ``o as Motor`` test or cast a type,
# they declare no ``Engine`` or ``Motor`` (``o is Engine e`` still declares
# ``e``, whose name follows the type).
_NOT_A_TYPE = frozenset(
    {"return", "throw", "new", "else", "case", "yield", "assert", "in", "is", "as", "instanceof"}
)


# Languages whose grammar mints ``a.b.c.m()`` with the dotted path as its
# receiver, every segment after the head a field. Each maps to the name that
# means the caller's own instance; TypeScript's ``self`` is a global, not
# ``this``. Go has no such name: its receiver is a parameter, typed from the
# body, and a ``pkg.Var`` head types nothing, so it cannot pass for ``s.field``.
_CHAIN_SELF: dict[str, str | None] = {
    "csharp": "this",
    "python": "self",
    "typescript": "this",
    "go": None,
    "dart": "this",
    "java": "this",
    "kotlin": "this",
    "rust": "self",
}
# Fields walked after the head, at most: ``h.f1.f2.f3.m()``.
_MAX_CHAIN_FIELDS = 3
# A chain is only as scoped as its weakest hop.
_CHAIN_TIER_RANK = {"same_file": 0, "import": 1}
_BODY_TYPE_CACHE_ENTRIES = 2048
# What an ``await`` unwraps: Dart's ``Future<T>`` / ``FutureOr<T>`` and C#'s
# ``Task<T>`` / ``ValueTask<T>`` yield ``T``.
_AWAITED_FUTURE = {
    "dart": re.compile(r"(?:Future|FutureOr)<(.+)>\??"),
    "csharp": re.compile(r"(?:(?:System\.)?Threading\.Tasks\.)?(?:Task|ValueTask)<(.+)>"),
}


def _awaited_type(raw: str, language: str | None) -> str | None:
    """What awaiting a value declared *raw* yields: Dart passes a non-future through."""
    unwrap = _AWAITED_FUTURE.get(language or "")
    future = unwrap.fullmatch(raw) if unwrap is not None else None
    if future is not None:
        return future.group(1)
    # A C# awaitable that is no Task<T> yields no type written here.
    return None if language == "csharp" else raw


_T = TypeVar("_T", bound=tuple)


class _Scope(NamedTuple):
    """What one symbol's span binds, including a Python closure's own rebinding."""

    first_bound: dict[str, int]  # name -> first line a positional binding binds it
    hoisted: frozenset[str]
    escaped: frozenset[str]


def _in_lines(pairs: tuple[_T, ...], start: int, end: int) -> tuple[_T, ...]:
    """The entries (each led by its line) on lines *start* through *end*."""
    lo = bisect_left(pairs, start, key=lambda pair: pair[0])
    return pairs[lo : bisect_right(pairs, end, lo=lo, key=lambda pair: pair[0])]


def _scope_of(symbol: Symbol, bindings: tuple[tuple[int, str], ...], marks: ScopeMarks) -> _Scope:
    start, end, own = symbol.start_line, symbol.end_line, symbol.name
    first_bound: dict[str, int] = {}
    for line, name in _in_lines(bindings, start, end):
        # A closure's name is defined in its parent, so an own-name parameter
        # or assignment here shadows that binding rather than declaring it.
        if name != own or is_nested_function(symbol):
            first_bound.setdefault(name, line)
    return _Scope(
        first_bound,
        frozenset(
            name
            for _, name, depth in _in_lines(marks.hoisted, start, end)
            if name != own and depth == _body_depth(marks, start)
        ),
        frozenset(name for _, name in _in_lines(marks.escaped, start, end)),
    )


def _body_depth(marks: ScopeMarks, start_line: int) -> int:
    """The brace depth of the statements directly in the body opening on *start_line*."""
    depths = marks.line_depths
    return (depths[start_line] if start_line < len(depths) else 0) + 1


def _admits(symbol: Symbol, argument_count: int | None) -> bool:
    """Could *symbol*'s parameters take *argument_count* arguments? Unknown counts could."""
    admitted = signature_parameter_range(symbol.signature or "", symbol.language)
    if argument_count is None or admitted is None:
        return True
    fewest, most = admitted
    return fewest <= argument_count and (most is None or argument_count <= most)


def _takes_on_receiver(extension: Symbol, argument_count: int | None) -> bool:
    """Could C# *extension* take *argument_count* arguments after its receiver fills ``this``?"""
    # The range already reads ``this`` as optional; here it is always filled.
    admitted = signature_parameter_range(extension.signature or "", "csharp")
    if argument_count is None or admitted is None:
        return True
    fewest, most = admitted
    return fewest <= argument_count and (most is None or argument_count < most)


def _enclosing_id(symbol_id: str) -> str:
    """The id of the symbol enclosing *symbol_id*: a method's class."""
    # Our own ``path::Class::method`` ID separator, not a type qualifier.
    return symbol_id.rpartition("::")[0]


def _is_dart_constructor(symbol: Symbol) -> bool:
    """A Dart constructor: a method named for its class, bare or as ``Class.named``."""
    parent = symbol.parent_name
    return (
        symbol.language == "dart"
        and symbol.kind == "method"
        and bool(parent)
        and (symbol.name == parent or symbol.name.startswith(f"{parent}."))
    )


def _fields_by_class(
    declarations: tuple[Declaration, ...], symbols: Sequence[Symbol], language: str
) -> dict[str, dict[str, str | None]]:
    # A forward declaration has no body, so it owns no field; read as a class
    # span, ``class Pool* pool_;`` would own the field it is written in.
    return types_by_class(
        declarations,
        {
            s.id: (s.start_line, s.end_line)
            for s in _type_symbols(symbols)
            if not is_type_forward_declaration(vars(s))
        },
        [(s.start_line, s.end_line) for s in symbols if s.kind in _FUNCTION_KINDS],
        language,
    )


def class_field_types(parsed: ParsedFile, text: str) -> dict[str, dict[str, str | None]]:
    """``{class_id: {field: written type}}`` as a chained call reads another file's fields.

    The same reading the resolver makes of a class's source when it types
    ``obj.field.method()``, so a caller can tell whether an edit changed it.
    """
    language = parsed.file_info.language
    if not _type_symbols(parsed.symbols):
        return {}
    return _fields_by_class(scan_declarations(text, language), parsed.symbols, language)


def go_named_containers(parsed: ParsedFile, text: str) -> dict[str, str]:
    """``{type id: container}`` for the Go named container types *parsed* declares.

    ``type methodTrees []methodTree``: the same reading a range over a
    ``methodTrees`` makes (``RangeVariableTypes._go_underlying_container``), so
    a caller can tell whether an edit changed what such a range yields.
    """
    if parsed.file_info.language != "go":
        return {}
    lines = text.splitlines()
    out: dict[str, str] = {}
    for symbol in parsed.symbols:
        if symbol.kind == "type_alias" and 0 < symbol.start_line <= len(lines):
            container = go_named_container(lines[symbol.start_line - 1], symbol.name)
            if container:
                out[symbol.id] = container
    return out


def _type_symbols(symbols: Sequence[Symbol]) -> list[Symbol]:
    """The types *symbols* declare, less an ``impl`` or a forward declaration of one beside it.

    A Rust ``impl Foo`` shares ``Foo``'s id and adds methods, never a second
    type or a field, so the struct alone answers for the name and its span.
    A C++ ``struct Builder;`` shares the id of the ``struct Builder {..}`` it
    names and has no members, so the definition answers there too. The parser
    already drops a Swift ``extension`` of a same-file type.
    """
    types = [s for s in symbols if s.kind in _TYPE_KINDS]
    declared = {s.id for s in types if s.kind != "impl"}
    defined = {s.id for s in types if s.kind != "impl" and not s.is_declaration}
    return [
        s
        for s in types
        if (s.kind != "impl" or s.id not in declared) and not (s.is_declaration and s.id in defined)
    ]


def _rust_own_type_names(parsed: ParsedFile | None) -> frozenset[str]:
    """The types a Rust file declares, which no `use` of its module may also bind.

    Rust refuses a `use` of a name its module declares, so beside a same-file
    type that `use` sits in a nested module (`use super::T`). An `impl` of an
    imported type declares none. Ceiling: a nested module's own `use` of a name
    the file declares at top level is read as the file's type.
    """
    if parsed is None or parsed.file_info.language != "rust":
        return frozenset()
    return frozenset(s.name for s in parsed.symbols if s.kind in _TYPE_KINDS and s.kind != "impl")


def _types_by_name(parsed: ParsedFile) -> dict[str, list[str]]:
    """``{name: [type symbol ids]}`` for the types one file declares."""
    by_name: dict[str, list[str]] = {}
    for symbol in _type_symbols(parsed.symbols):
        by_name.setdefault(symbol.name, []).append(symbol.id)
    return by_name


_KOTLIN_HEADER_TOKEN = re.compile(
    r'//[^\n]*|/\*|"""[\s\S]*?(?:"""|\Z)|"(?:\\.|[^"\\\n])*"|'
    r"'(?:\\.|[^'\\\n])*'|[(){}]"
)
_KOTLIN_COMMENT_MARKER = re.compile(r"/\*|\*/")


def _kotlin_block_end(text: str, pos: int) -> int:
    depth = 1
    for marker in _KOTLIN_COMMENT_MARKER.finditer(text, pos):
        depth += 1 if marker.group() == "/*" else -1
        if depth == 0:
            return marker.end()
    return len(text)


def _kotlin_class_body_start(text: str, start_line: int, end_line: int) -> int:
    """Line of the class body brace, excluding comments, strings and constructor defaults."""
    pos = depth = 0
    while token := _KOTLIN_HEADER_TOKEN.search(text, pos):
        pos = token.end()
        value = token.group()
        if value == "/*":
            pos = _kotlin_block_end(text, pos)
        elif value == "{":
            if depth == 0:
                return start_line + text.count("\n", 0, token.start())
        else:
            depth = max(0, depth + {"(": 1, ")": -1}.get(value, 0))
    return end_line


def _ends_the_statement(text: str, at: int) -> bool:
    """Whether, from *at*, *text* holds nothing but one balanced ``(...)`` (it
    may span lines) and then the end of the line or a comment."""
    if text.startswith("(", at):
        depth = 0
        for index in range(at, len(text)):
            char = text[index]
            depth += {"(": 1, ")": -1}.get(char, 0)
            if depth == 0:
                at = index + 1
                break
        else:
            return False
    rest = text[at:].split("\n", 1)[0].strip()
    return not rest or rest.startswith("#")


def _rebinds_global(text: str, name: str) -> bool:
    """Whether a ``global`` statement in Python *text* names *name*: a function
    may rebind the module's name to anything."""
    return re.search(rf"^\s*global\s+(?:\w+\s*,\s*)*{re.escape(name)}\b", text, re.M) is not None


class ReceiverTypingMixin(
    CSharpTypeVisibility,
    JavaTypeVisibility,
    PythonReturnTypes,
    GoReturnTypes,
    RustReturnTypes,
    RangeVariableTypes,
    CallbackParameterTypes,
    FrameworkReceiverTypes,
    CppFieldOwners,
):
    """Typed-receiver and C# extension strategies, with the source caches they read."""

    def _init_receiver_typing_caches(self) -> None:
        # Source-derived caches are capped: files resolve one at a time, so a
        # few slots always hit and a whole repo's source never stays resident.
        # Scans are memoised per function, not per reference.
        self._source_text: dict[str, str] = {}
        self._raw_sources: dict[str, bytes] = {}
        self._declarations: dict[str, tuple[Declaration, ...]] = {}
        self._kotlin_headers: dict[str, dict[str, dict[str, str | None]]] = {}
        self._call_assignments: dict[str, tuple[CallAssignment, ...]] = {}
        self._destructurings: dict[str, tuple[Destructuring, ...]] = {}
        # {file: {(line, receiver, target): call site}}, for the calls above.
        self._call_sites: dict[str, dict[tuple[int, str | None, str], CallSite]] = {}
        self._symbol_spans: dict[str, dict[str, tuple[int, int]]] = {}
        # {C# file: its namespace declarations}, kept for every file asked about.
        self._csharp_namespace_spans: dict[str, list[tuple[int, int, str]]] = {}
        self._body_types: dict[tuple[str, str], dict[str, str | None]] = {}
        self._field_types: dict[str, dict[str, dict[str, str | None]]] = {}
        # {file: {class_id: {field: type}}} for fields held through an Arc/Rc.
        self._wrapped_fields: dict[str, dict[str, dict[str, str | None]]] = {}
        self._range_scans: dict[str, RangeScan] = {}
        # Dart callbacks per file, and per body once typed from their receivers.
        self._callback_scans: dict[str, tuple[DartCallback, ...]] = {}
        self._callback_types: dict[tuple[str, str], tuple[_TypedCallback, ...]] = {}
        # {file: {class_id: {field: container spelling}}}
        self._container_fields: dict[str, dict[str, dict[str, str | None]]] = {}
        self._module_types: dict[str, dict[str, str | None]] = {}
        # {python function id: module file every return of it hands on, or None}
        self._returned_modules: dict[str, str | None] = {}
        # {file: {type name: [type symbol ids]}}, built once on first use.
        self._type_ids: dict[str, dict[str, list[str]]] | None = None
        # {directory: its Go files}, built once on first use, as ``_type_ids``.
        self._go_files_by_dir: dict[str, tuple[str, ...]] | None = None
        # Go selector chains through package variables (``GoSelectorTypes``).
        self._go_selector_walk: Any = None
        self._bindings: dict[str, tuple[tuple[int, str], ...]] = {}
        self._binding_positions: dict[str, tuple[tuple[int, int, str], ...]] = {}
        self._bound_names: dict[tuple[str, str], frozenset[str]] = {}
        self._declared_names: dict[tuple[str, str], frozenset[str]] = {}
        self._scope_chain_cache: dict[str, dict[str, tuple[_Scope, ...]]] = {}
        # {file: {name: type}} — module-level defs a framework decorator retyped.
        self._framework_types: dict[str, dict[str, str]] = {}
        self._external_names: dict[str, frozenset[str]] = {}
        self._method_name_set: frozenset[str] | None = None
        # C++: {(file, class name): (header, class id) or None}, {declaration id: pure virtual}.
        self._cpp_declaring_classes: dict[tuple[str, str], tuple[str, str] | None] = {}
        self._cpp_type_aliases: dict[str, _CppFacts] = {}
        self._pure_virtuals: dict[str, bool] = {}
        self._pure_virtual_name_set: frozenset[str] | None = None
        self._framework_name_set: frozenset[str] | None = None

    def _merged_extension_methods_for(self, file_path: str) -> dict[tuple[str, str], str]:
        """Merged ``{(extended type, method) → symbol_id}`` across imports.

        This is the tier C# extensions actually live on: ``using`` is how a
        holder class is brought into scope, so an imported extension is better
        evidence here than the repo-wide fallback below it.
        """
        return self._merged_over(
            file_path, self._file_extension_methods, self._merged_import_extensions
        )

    def _dart_extension_target(
        self, file_path: str, type_name: str, method_name: str, key: tuple[str, str]
    ) -> tuple[str, str] | None:
        if self._reaches_a_member(type_name, method_name):
            return None
        repo_types = [
            path
            for path, _, _ in self._declared_types_named(type_name)
            if self._language_of(path) == "dart"
        ]
        if len(repo_types) > 1:
            return None
        dart_exts = getattr(self, "_dart_file_extension_methods", {})
        own = dart_exts.get(file_path, {})
        if key in own:
            return (
                (own[key], "same_file")
                if self._writes_one_type(file_path, file_path, type_name)
                else None
            )
        matches = [
            (p, sym_id)
            for p in self._visible_files(file_path)
            if (sym_id := dart_exts.get(p, {}).get(key)) is not None
        ]
        if len(matches) != 1:
            return None
        ext_path, sym_id = matches[0]
        return (sym_id, "import") if self._writes_one_type(file_path, ext_path, type_name) else None

    def _extension_target(
        self, file_path: str, key: tuple[str, str], argument_count: int | None = None
    ) -> tuple[str, str] | None:
        """The extension method a ``(type, method)`` pair names, and its scope.

        Same three scopes as ``_receiver_pair_match``, over the extension index.
        Kotlin has no global one: see ``_kotlin_extension_scope``.
        """
        type_name, method_name = key
        lang = self._language_of(file_path)
        if lang == "dart":
            return self._dart_extension_target(file_path, type_name, method_name, key)

        site = self._extension_methods.get(key)
        if site is None:
            return None
        type_name, method_name = id_segment_name(key[0]), key[1]
        if not self._writes_one_type(file_path, site[0], type_name):
            return None
        if self._reaches_a_member(type_name, method_name, argument_count):
            return None
        own = self._file_extension_methods.get(file_path, {})
        if key in own:
            return own[key], "same_file"
        if lang == "kotlin":
            return self._kotlin_extension_scope(file_path, site, method_name)
        merged = self._merged_extension_methods_for(file_path)
        if key in merged:
            return merged[key], "import"
        return site[1], "global"

    def _kotlin_extension_scope(
        self, file_path: str, site: tuple[str, str], name: str
    ) -> tuple[str, str] | None:
        """The Kotlin extension at *site*, scoped ``import`` when *file_path* sees it.

        Kotlin brings a top-level function into scope only from the caller's
        own package (an implicit import) or by an import naming it or its
        package's ``*``, so a repo-wide name match is no evidence. ``private``
        stays in its file and ``internal`` in its build.
        """
        path, sym_id = site
        if self._symbols_by_id[sym_id].visibility == "private":
            return None
        if not self._in_reach_of_build(file_path, path):
            return None
        index = self._get_jvm_index()
        package = index.package_for_file(path) if index is not None else None
        parsed = self._parsed_files.get(file_path)
        wanted = {f"{package}.{name}", f"{package}.*"}
        seen = self._same_jvm_package(path, file_path) or (
            package is not None
            and any(imp.module_path in wanted for imp in (parsed.imports if parsed else ()))
        )
        return (sym_id, "import") if seen else None

    def _writes_one_type(self, file_path: str, other_path: str, name: str) -> bool:
        """Do the two files mean one type by *name*?

        Both a repo or builtin one, or both the same library import.
        """
        written = self._external_import(file_path, name)
        other = self._external_import(other_path, name)
        return written == other

    def _external_import(self, file_path: str, name: str) -> str | None:
        """The path *file_path* imports *name* from outside the repo, else None.

        Read off the names the file writes, so an alias (``import a.B as C``)
        binds ``C`` and leaves ``B`` free.
        """
        parsed = self._parsed_files.get(file_path)
        for imp in parsed.imports if parsed else ():
            outside = not imp.resolved_file or imp.resolved_file.startswith("external:")
            if outside and name in imp.local_names:
                return imp.module_path
        return None

    def _typed_receiver_language(self, file_path: str, call: CallSite) -> str | None:
        """The language receiver typing may run in here, or None to decline.

        Shared by both typed strategies so the cheap refusals happen once and
        in the same order: a receiver that names no local, a language with no
        declaration shapes, and a method name no class in the repo declares.
        """
        receiver_name = call.receiver_name or ""
        if receiver_name in ("self", "this"):
            return None
        parsed = self._parsed_files.get(file_path)
        language = parsed.file_info.language if parsed else ""
        if language not in RECEIVER_TYPE_LANGUAGES:
            return None
        # A capitalised receiver already names a type and every tier above has
        # tried it, so only a C# or Pascal one is read further: both spell
        # properties and fields that way (``FToast``, ``AItem``). An underscore
        # one cannot be anything but a name.
        head = receiver_name[:1]
        literal = receiver_name == STRING_LITERAL_RECEIVER
        if not (head.islower() or head == "_" or literal or language in ("csharp", "pascal")):
            return None

        # Refuse before reading the file: nothing resolves unless some class
        # declares a method of this name or an extension carries it, which a
        # free function does not prove.
        if call.target_name not in self._method_names():
            return None
        return language

    def _typed_receiver_target(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
    ) -> tuple[str, str] | None:
        """Read a C++ alias before asking which class declares the member."""
        if self._language_of(file_path) != "cpp":
            return self._typed_receiver_class_target(file_path, call, caller_id, type_name)
        position = self._cpp_receiver_position(
            file_path, caller_id, call.receiver_name or "", type_name
        )
        if position is None:
            return None
        # ``Shape::Result r;`` names the member alias of ``Shape``, not a bare ``Result``.
        alias = not self._declared_types_named(type_name)
        receiver = call.receiver_name or ""
        scope = self._cpp_written_scope(file_path, receiver, type_name) if alias else None
        aliased = None if scope else self._cpp_aliased_type(file_path, type_name, position)
        found = None
        if aliased is not None:
            found = self._typed_receiver_class_target(file_path, call, caller_id, aliased)
        if found is None and alias:
            found = self._cpp_expanded_target(
                file_path, call, caller_id, type_name, scope, position
            )
        return found

    def _cpp_expanded_target(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
        scope: str | None,
        position: int,
    ) -> tuple[str, str] | None:
        """The member *call* names on the class the alias *type_name*, under *scope*, expands to."""
        written = f"{scope}::{type_name}" if scope else type_name
        expanded = self._cpp_alias_class(file_path, caller_id, written, position)
        if expanded is None:
            return None
        return self._typed_receiver_class_target(file_path, call, caller_id, expanded)

    def _typed_receiver_class_target(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
    ) -> tuple[str, str] | None:
        """The symbol ``type_name.method()`` names, and the scope that held it.

        The scope is returned rather than an edge so that each caller stamps
        its own origin literal, which is what keeps a field-typed edge separable
        from a body-typed one after the build.

        A C# generic spelling (``IFoo`1``) first asks for the type that carries
        that arity in its id, which exists only beside a same-file ``IFoo``;
        a repo-wide guess under it is not taken over the bare name's answer.

        A Java name is read in the caller's scope (``_read_java_type``) unless
        it arrives already read, as a type id.
        """
        if self._language_of(file_path) == "python":
            _, local = self._python_local_named(file_path, type_name, caller_id, call.line)
            if local is not None:
                method = self._python_class_method(local, call.target_name)
                return None if method is None else (method, "same_file")
        if self._language_of(file_path) == "java":
            type_name = self._read_java_type(file_path, caller_id, type_name)
            if "::" in type_name:
                return self._java_member_target(file_path, call, caller_id, type_name)
        bare = id_segment_name(type_name)
        if bare != type_name:
            found = self._typed_receiver_lookup(file_path, call, caller_id, type_name)
            if found is not None and found[1] != "global":
                return found
        found = self._typed_receiver_lookup(file_path, call, caller_id, bare, type_name)
        if found is not None:
            return found
        return self._undeclared_typed_target(file_path, call, caller_id, bare)

    def _undeclared_typed_target(
        self, file_path: str, call: CallSite, caller_id: str, bare: str
    ) -> tuple[str, str] | None:
        """``_typed_receiver_class_target`` for a method the type *bare* itself lacks."""
        if self._strategies_for(file_path).inherited_typed_receiver:
            return self._inherited_typed_target(file_path, call, caller_id, bare)
        language = self._language_of(file_path)
        if language == "go":
            promoted = self._go_embedded_method(file_path, bare, call.target_name)
            if promoted is not None and promoted[1] != caller_id:
                return promoted[1], "import"
        if language == "cpp":
            reached = self._cpp_reached_method(file_path, call, caller_id, bare)
            return reached or self._cpp_base_class_target(call, caller_id, bare)
        return None

    def _member_target(
        self, typing_file: str, call: CallSite, caller_id: str, type_name: str, language: str
    ) -> tuple[str, str] | None:
        """``_typed_receiver_target``, then for C# the method a base type declares."""
        found = self._typed_receiver_target(typing_file, call, caller_id, type_name)
        if found is None and language == "csharp":
            return self._csharp_base_type_target(typing_file, call, caller_id, type_name)
        return found

    def _csharp_base_type_target(
        self, file_path: str, call: CallSite, caller_id: str, type_name: str
    ) -> tuple[str, str] | None:
        """The one ancestor method a typed C# receiver reaches when its type lacks it.

        C# binds an applicable inherited instance method before any extension.
        Only for the repository's one type of that name, unbound by an external
        import, and refused when that type declares the method itself: its own
        overloads were what the tiers above asked for. Two ancestors declaring
        it (an override among them) refuse. A chain reaches ancestors through
        ``_csharp_chain_member`` instead.
        """
        if id_segment_name(type_name) in self._externally_bound_names(file_path):
            return None
        type_id = self._unique_type_id(type_name, "csharp")
        if type_id is None or self._declares(type_id, call.target_name) is not None:
            return None
        hit = self._ancestor_method(type_id, call.target_name, caller_id)
        if hit is None or not _admits(self._symbols_by_id[hit], call.argument_count):
            return None
        return hit, "global"

    def _cpp_base_class_target(
        self, call: CallSite, caller_id: str, bare: str
    ) -> tuple[str, str] | None:
        """The one base-class method a typed C++ receiver reaches when its class lacks it.

        ``specs.set_align()`` on a ``format_specs&`` names ``basic_specs::set_align``
        when ``format_specs`` derives from it and declares no ``set_align``. Only
        for the repository's one type of that name, and refused when any class
        of that name declares the method anywhere, an out-of-line body in a
        ``.cc`` included, since that declaration hides the base's. The owner is
        compared bare: an out-of-line template member keeps its class's
        arguments (``Foo<T>::bar``). Not the ``inherited_typed_receiver`` flag:
        its Java visibility gate refuses a type reached through an include.
        """
        if (bare, call.target_name) in self._global_methods or any(
            bare_type_name(self._symbols_by_id[sym_id].parent_name or "") == bare
            for sym_id in self._global_symbols.get(call.target_name, ())
        ):
            return None
        identities = {identity for _, identity, _ in self._declared_types_named(bare)}
        if len(identities) != 1:
            return None
        hit = self._ancestor_method(next(iter(identities))[0], call.target_name, caller_id)
        return None if hit is None else (hit, "global")

    def _typed_receiver_lookup(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
        spelled: str | None = None,
    ) -> tuple[str, str] | None:
        key = (type_name, call.target_name)
        if self._language_of(file_path) == "python" and "." in type_name:
            found = self._python_qualified_class(file_path, type_name)
            if found is None:
                return None
            _, class_id, tier = found
            sym_id = self._declares(class_id, call.target_name) or self._ancestor_method(
                class_id, call.target_name, caller_id
            )
            return None if sym_id is None else (sym_id, tier)
        # What an import binds is the written name, never its arity.
        written = id_segment_name(type_name)

        # An import statement binds the name outright, so it settles which type
        # this is before any scope search. A Python import in a function binds
        # there, and elsewhere only where every such import agrees.
        bound = self._import_maps.source_at(file_path, written, call.line)
        if bound is not None and not bound.startswith("external:"):
            sym_id = self._import_bound_method(file_path, bound, key)
            return None if sym_id is None else (sym_id, "import")

        # Bound to something outside the repo: there is no edge to find,
        # however many local classes share the simple name.
        if written in self._externally_bound_names(file_path):
            return None

        # The caller's own file first: a nested class here outranks a
        # same-named one in a package sibling, and a class declared in the
        # calling function (named under it) outranks both.
        file_methods = self._file_methods.get(file_path, {})
        caller_scope = base_symbol_id(caller_id).removeprefix(f"{file_path}::")
        sym_id = file_methods.get((f"{caller_scope}::{type_name}", call.target_name))
        if sym_id is None:
            sym_id = file_methods.get(key)
        if sym_id is not None:
            return sym_id, "same_file"

        # Only the JVM registers both a member strategy and these fallbacks, so
        # the scope that answers here is its same-package one.
        typed_call = replace(call, receiver_name=type_name)
        hit = self._first_strategy_hit(
            self._strategies_for(file_path).member, file_path, typed_call, caller_id
        )
        if hit is not None:
            return hit.callee_id, "same_package"

        return self._receiver_pair_match(file_path, key, spelled)

    def _import_bound_method(self, file_path: str, bound: str, key: tuple[str, str]) -> str | None:
        """The method *key* names on a type an import bound to the file *bound*."""
        sym_id = self._file_methods.get(bound, {}).get(key)
        if sym_id is not None:
            return sym_id
        # The bound module may be a package ``__init__`` that re-exports the
        # type, so chase the re-export map by the *exported* name; a mutual
        # re-export can leave an entry naming its own file.
        type_name, method_name = key
        binding = self._import_bindings.get(file_path, {}).get(type_name)
        exported = (binding.exported_name if binding else None) or type_name
        declaring = self._barrel_origins.get(bound, {}).get(exported)
        if declaring is None or declaring == bound:
            return None
        return self._file_methods.get(declaring, {}).get((exported, method_name))

    def _resolve_typed_receiver(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
    ) -> ResolvedCall | None:
        """Resolve ``x.method()`` by typing ``x`` from its declaration.

        The declaration is in the calling body when ``x`` is a local or a
        parameter, and at the enclosing class's own scope when it is a field —
        the dependency-injection shape, held on a field and called throughout
        the class.

        Emits nothing unless the inferred type declares the method, which is
        what makes a text scan safe: a mis-inference reaches no index and
        yields no edge.
        """
        language = self._typed_receiver_language(file_path, call)
        if language is None:
            return None

        receiver_name = call.receiver_name or ""
        if "." in receiver_name:
            if language not in _CHAIN_SELF:
                return None
            return self._resolve_chained_receiver(file_path, call, caller_id, language)
        type_name, scope, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, language, receiver_name, call.line
        )
        if type_name is None:
            return None
        builtin = external_type_name(type_name)
        if builtin is not None:
            # A builtin's own members are not the repo's: only an extension on
            # it is, unless a repo class shadows the builtin's name.
            if builtin not in self._known_type_names:
                return self._typed_extension_call(file_path, call, caller_id, builtin, language)
            type_name = builtin
        if "::" in type_name:
            # A symbol id, recorded by ``_add_call_typed_locals``.
            return self._call_typed_receiver(file_path, call, caller_id, type_name)
        if self._means_the_wrapper(file_path, caller_id, language, call, receiver_name, scope):
            return None
        if language == "cpp":
            type_name = self._cpp_handle_held(
                typing_file, file_path, call, receiver_name, type_name
            )

        found = self._member_target(typing_file, call, caller_id, type_name, language)
        if found is None:
            # Last, because C# and Kotlin prefer a member to an extension.
            return self._extension_call(file_path, call, caller_id, type_name)[1]
        sym_id, tier = self._typed_callee(found[0], caller_id), found[1]
        if sym_id is None:
            return None
        if scope == "framework":
            return self._framework_typed_call(caller_id, sym_id, tier, call.line)
        if scope == "field":
            return self._field_typed_call(caller_id, sym_id, tier, call.line)
        if scope == "imported":
            # The instance came in through an import, so the edge is an import's.
            return self._body_typed_call(caller_id, sym_id, "import", call.line)
        return self._body_typed_call(caller_id, sym_id, tier, call.line)

    def _receiver_type_and_scope(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        receiver_name: str,
        line: int | None = None,
    ) -> tuple[str | None, str, str]:
        """The receiver's declared type, the scope that declared it, and the file to read it in.

        A Dart closure parameter answers first, from the ``Iterable`` call that
        hands it the literal, but only on a *line* inside that literal: it is
        no local of the body at large. One whose type is unread still hides
        the locals and fields it shadows.

        A local shadows a field, so the body answers first and its answer
        stands — including when that answer is "declared twice, no usable
        type". Only a name the body never mentions reaches class scope, and
        only a name neither binds reaches module scope. A name the body binds
        with no type it can read (`{ api -> api.m() }`) is still a local, so it
        refuses the field too. A field a repository ancestor declares is read
        in that ancestor's file. A name an anonymous class member's body
        neither types nor binds is asked of the function around it, whose
        locals it captures and whose class fields it sees.
        """
        if receiver_name == STRING_LITERAL_RECEIVER:
            return STRING_LITERAL_TYPE, "body", file_path
        if line is not None and language == "dart":
            bound, closure_type = self._callback_parameter(
                file_path, caller_id, language, receiver_name, line
            )
            if bound:
                return closure_type, "body", file_path
        caller_id, body_types = self._typing_scope(file_path, caller_id, language, receiver_name)
        # A builtin type answers only when nothing else does, so a local
        # ``String data`` leaves ``this.data.m()``, which reaches here as
        # ``data.m()``, to the field.
        declared = body_types.get(receiver_name)
        builtin_local = external_type_name(declared) is not None
        if receiver_name in body_types and not builtin_local:
            return declared, "body", file_path
        if language in IMPLICIT_FIELD_LANGUAGES:
            found = self._field_type(file_path, caller_id, language, receiver_name, builtin_local)
            if found is not None:
                return found
        if builtin_local:
            return declared, "body", file_path
        # Third scope: a module-level def a framework decorator turned into an
        # instance, which is neither in the body nor a field.
        if language in FRAMEWORK_DECORATOR_LANGUAGES:
            type_name = self._framework_receiver_type(file_path, caller_id, language, receiver_name)
            if type_name is not None:
                return type_name, "framework", file_path
        return self._module_scope_type(file_path, caller_id, language, receiver_name, line)

    def _module_scope_type(
        self, file_path: str, caller_id: str, language: str, receiver_name: str, line: int | None
    ) -> tuple[str | None, str, str]:
        """The type a module-scope declaration gives *receiver_name*: this file's
        own, else in Python the instance an import binds it to (``imported``)."""
        type_name = self._module_receiver_type(file_path, caller_id, language, receiver_name)
        if type_name is None and language == "python":
            imported = self._imported_instance_type(file_path, caller_id, receiver_name, line)
            if imported is not None:
                return imported[0], "imported", imported[1]
        return type_name, "body", file_path

    def _imported_instance_type(
        self, file_path: str, caller_id: str, name: str, line: int | None
    ) -> tuple[str, str, str] | None:
        """The type of the module-level instance ``from pkg.loader import name``
        binds, and the file declaring it: ``connection_loader =
        PluginLoader(...)`` read in ``pkg/loader.py``, so
        ``connection_loader.all()`` reaches ``PluginLoader.all``.

        Only a name (aliased or not) this file binds once, at module scope, from a
        repository file (or the package re-exporting it) that declares it once
        at module scope and never rebinds it through ``global``. A name the
        caller or this file binds itself refuses. Ceiling: Python only; a
        chained ``loader.connection_loader.all()`` and JS/TS ``import {
        client }`` stay unresolved until each gets its own precision check.
        """
        binding = self._imported_name_binding(file_path, caller_id, name, line)
        if binding is None:
            return None
        exported = binding.exported_name or name
        source = self._instance_file(binding.source_file or "", exported, file_path)
        if source is None:
            return None
        type_name = self._module_types_in(source, "python").get(exported)
        if type_name is None:
            type_name = self._assigned_class(source, exported)
        if type_name is None or _rebinds_global(self._text_of(source), exported):
            return None
        return type_name, source, exported

    def _assigned_class(self, source: str, name: str) -> str | None:
        """The class *source* assigns to *name*: an instance of it
        (``cache_loader = _CacheLoader(...)``) or the class itself
        (``chord = _chord``), when the class is declared in *source*. The scan
        behind :meth:`_module_types_in` reads only a capitalised constructor.

        Only when the file binds *name* once, at any indentation and by no
        ``for``, ``as`` or import, at column 0, and the right side is the bare
        class or one call of it with nothing after (``Cls().build()``, ``Cls()
        if c else D()`` and ``Cls() or x`` are not the class's).
        """
        text = self._text_of(source)
        word = re.escape(name)
        binds = re.findall(rf"^[ \t]*{word}[ \t]*(?::[^=\n]+)?=(?!=)", text, re.M)
        if len(binds) != 1 or re.search(
            rf"\bas[ \t]+{word}\b|^[ \t]*for[ \t]+{word}\b|^[ \t]*(?:from|import)\b[^\n]*\b{word}\b",
            text,
            re.M,
        ):
            return None
        match = re.search(rf"^{word}[ \t]*(?::[^=\n]+)?=[ \t]*([A-Za-z_]\w*)[ \t]*", text, re.M)
        if match is None or not _ends_the_statement(text, match.end()):
            return None
        symbol = self._symbols_by_id.get(f"{source}::{match.group(1)}")
        return match.group(1) if symbol is not None and symbol.kind == "class" else None

    def _imported_class_member(
        self, imported: tuple[str, str, str], call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """The method *call* names on the class *imported* reads, declared or the
        one its ancestors declare. Reached where the typed tier declines a
        receiver by its spelling (``DNS_NAME.get_fqdn()``, ``D.unit_attname()``),
        and only for a value its file builds from that class, never one an
        annotation alone types (``current_app: FlaskProxy = LocalProxy(...)``)."""
        type_name, source, exported = imported
        if self._assigned_class(source, exported) != type_name:
            return None
        found = self._class_named(source, type_name, caller_id)
        if found is None:
            return None
        class_id = found[1]
        method = self._declares(class_id, call.target_name) or self._ancestor_method(
            class_id, call.target_name, caller_id
        )
        if method is None or method == caller_id:
            return None
        return self._body_typed_call(caller_id, method, "import", call.line)

    def _imported_name_ambiguous(self, file_path: str, name: str) -> bool:
        """Whether *file_path* imports *name* more than once, or it or the file
        the import reads rebinds it through ``global``."""
        parsed = self._parsed_files.get(file_path)
        imports = parsed.imports if parsed else ()
        if sum(b.local_name == name for imp in imports for b in imp.bindings) != 1:
            return True
        if _rebinds_global(self._text_of(file_path), name):
            return True
        binding = self._import_bindings.get(file_path, {}).get(name)
        source = binding.source_file if binding is not None else None
        exported = (binding.exported_name if binding is not None else None) or name
        return bool(source) and _rebinds_global(self._text_of(source), exported)

    def _imports_a_module_value(self, file_path: str, name: str) -> bool:
        """Whether *file_path*'s ``from x import name`` binds a value its repository
        file assigns at module scope (an instance, a constant), not a module,
        class or function: no symbol of that file is its attribute."""
        binding = self._import_bindings.get(file_path, {}).get(name)
        if binding is None or binding.is_module_alias or binding.source_file is None:
            return False
        exported = binding.exported_name or name
        return self._instance_file(binding.source_file, exported, file_path) is not None

    def _instance_file(self, source: str, exported: str, file_path: str) -> str | None:
        """The repository file declaring *exported* at module scope, as an import
        from *source* reads it (a package re-export followed), or None.

        ``from . import cli`` binds the submodule ``cli.py``, even when that
        module also declares a ``cli = Group()`` of its own, so it is none.
        """
        if posixpath.basename(source) == f"{exported}.py" or source.endswith(
            f"{exported}/__init__.py"
        ):
            return None
        if not self._module_value(source, exported):
            source = self._barrel_origins.get(source, {}).get(exported) or ""
        if source in ("", file_path) or not self._module_value(source, exported):
            return None
        return source

    def _module_value(self, file_path: str, name: str) -> bool:
        """Whether *file_path* assigns *name* at module scope (a variable or a
        constant symbol), whatever its type."""
        symbol = self._symbols_by_id.get(f"{file_path}::{name}")
        return symbol is not None and symbol.kind in ("variable", "constant")

    def _imported_name_binding(
        self, file_path: str, caller_id: str, name: str, line: int | None
    ) -> NamedBinding | None:
        """The ``from x import name`` binding *name* reads at *line*: the file's
        only import of the name, of a name (not a module), that neither the
        caller, this file's module scope nor a ``global`` in this file rebinds."""
        binding = self._import_bindings.get(file_path, {}).get(name)
        if binding is None or binding.is_module_alias or binding.source_file is None:
            return None
        if self._imported_name_ambiguous(file_path, name):
            return None
        if self._import_maps.source_at(file_path, name, line) != binding.source_file:
            return None
        if name in self._module_types_in(file_path, "python"):
            return None
        if self._binds_locally(file_path, caller_id, "python", name):
            return None
        return binding

    def _field_type(
        self, file_path: str, caller_id: str, language: str, name: str, builtin_local: bool
    ) -> tuple[str | None, str, str] | None:
        """The caller class's field *name*, else the one a repository ancestor declares.

        A name the body binds with no readable type is a local and refuses both.
        """
        if not builtin_local and self._body_binds(file_path, caller_id, language, name):
            return None
        class_file, class_id = self._field_owner(file_path, caller_id, language)
        fields = self._field_types_in(class_file, language).get(class_id, {})
        if name in fields:
            field = fields[name]
            return (
                None
                if builtin_local and external_type_name(field)
                else (field, "field", class_file)
            )
        if builtin_local:
            return None
        extended = self._extended_class_field(file_path, caller_id, name, language)
        if extended is not None:
            return extended
        inherited = self._inherited_field(file_path, caller_id, class_id, name, language)
        return None if inherited is None else (inherited[1], "field", inherited[0])

    def _extended_class_field(
        self, file_path: str, caller_id: str, name: str, language: str
    ) -> tuple[str | None, str, str] | None:
        """The property *name* of the class a Kotlin extension function extends.

        The extended class is the function's implicit ``this``, so ``buffer``
        in ``fun Source.f() = buffer.size()`` is ``Source``'s property. A
        ``private`` or ``protected`` one is not visible outside its class.
        Ceiling: a lambda with receiver (``with(other) { .. }``) rebinds
        ``this`` and is not read, the same as for the caller class's own fields.
        """
        caller = self._symbols_by_id.get(caller_id)
        if caller is None or caller.language != "kotlin" or not caller.extension_receiver:
            return None
        class_id = self._extended_class_id(file_path, caller)
        if class_id is None:
            return None
        class_file = self._symbol_paths_by_id[class_id]
        fields = self._field_types_in(class_file, language).get(class_id, {})
        if name not in fields or self._is_hidden_member(class_file, class_id, name, language):
            return None
        return fields[name], "field", class_file

    def _extended_class_id(self, file_path: str, caller: Symbol) -> str | None:
        """The class *caller*'s receiver names: imported or declared here, else a package sibling."""
        receiver = caller.extension_receiver or ""
        found = self._class_named(file_path, receiver)
        if found is not None:
            return found[1]
        hit = self._class_seen_from(file_path, caller.id, receiver, caller.start_line)
        return None if hit is None else hit.callee_id

    def _is_hidden_member(self, class_file: str, class_id: str, name: str, language: str) -> bool:
        """Is the property *name* of *class_id* ``private`` or ``protected``, a constructor one included?"""
        start, end = self._spans_for(class_file).get(class_id, (1, 0))
        lines = self._text_of(class_file).splitlines()
        hidden = re.compile(
            rf"\b(?:private|protected)\b[^,(){{}}=]*\b(?:val|var)\s+`?{re.escape(name)}\b"
        )
        return any(
            d.name == name and start <= d.line <= end and hidden.search(lines[d.line - 1])
            for d in self._declarations_for(class_file, language)
        )

    def _body_binds(self, file_path: str, caller_id: str, language: str, name: str) -> bool:
        """Does the calling body bind *name*, with or without a readable type?

        The binding scan reads lowercase names, so a capitalised one (a C#
        ``Foo Rules`` parameter) is asked of the caller's declarations too.
        """
        if name in self._bound_names_in(file_path, caller_id, language):
            return True
        return name[:1].isupper() and self._declares_name(file_path, caller_id, name)

    def _inherited_field(
        self, file_path: str, caller_id: str, class_id: str, name: str, language: str
    ) -> tuple[str, str | None] | None:
        """``(declaring file, type)`` of the field *name* the nearest superclass declares.

        Only where a language reads ancestors' fields (Java, Apex, C#). The
        declaration scan skips a type it cannot read (``b.Reader x``,
        ``int[] x``), so the caller, its class and each superclass passed are
        also asked whether they declare the name at all: one that does hides
        the rest, and refuses.
        """
        if not self._strategies_for(file_path).inherited_fields:
            return None
        if self._declares_name(file_path, caller_id, name) or self._declares_name(
            file_path, class_id, name
        ):
            return None
        for ancestor in self._superclass_chain(class_id):
            path = self._symbol_paths_by_id.get(ancestor)
            if path is None:
                return None
            fields = self._field_types_in(path, language).get(ancestor, {})
            if name in fields:
                return path, fields[name]
            if self._declares_name(path, ancestor, name):
                return None
        return None

    def _declares_name(self, file_path: str, owner_id: str, name: str) -> bool:
        """Does *owner_id*, a method or a class's own scope, declare *name* with any type?"""
        return name in self._names_declared_by(file_path, owner_id)

    def _names_declared_by(self, file_path: str, owner_id: str) -> frozenset[str]:
        """Every name *owner_id* declares with any type.

        One scan per owner, asked only where an inherited field or a named
        argument would answer: admitting every type spelling to the
        declaration scan slows it by about two thirds. Ceiling: a later
        declarator (``int a, x;``) is missed.
        """
        key = (file_path, owner_id)
        found = self._declared_names.get(key)
        if found is not None:
            return found
        spans = self._spans_for(file_path)
        start, end = spans.get(owner_id, (1, 0))
        owner = self._symbols_by_id.get(owner_id)
        bodies = merge_spans(
            span
            for sym_id, span in spans.items()
            if owner is not None
            and owner.kind not in _FUNCTION_KINDS
            and getattr(self._symbols_by_id.get(sym_id), "kind", None) in _FUNCTION_KINDS
        )
        lines = self._text_of(file_path).splitlines()
        names: set[str] = set()
        for number in range(start, min(end, len(lines)) + 1):
            if in_spans(bodies, number):
                continue
            names.update(
                match.group("name")
                for match in _JAVA_ANY_DECLARATION.finditer(lines[number - 1])
                if match.group("type") not in _NOT_A_TYPE
            )
        found = frozenset(names)
        _store_capped(self._declared_names, key, found, _BODY_TYPE_CACHE_ENTRIES)
        return found

    def _module_receiver_type(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        receiver_name: str,
    ) -> str | None:
        """The type a module-scope declaration gives *receiver_name*, if unshadowed.

        Asked only where a binding scan can prove the name is not a local:
        every function enclosing the caller is checked, since a closure's
        parameter shadows the module name just as the caller's own does.
        """
        if language not in BINDING_LANGUAGES:
            return None
        type_name = self._module_types_in(file_path, language).get(receiver_name)
        if type_name is None or self._binds_locally(file_path, caller_id, language, receiver_name):
            return None
        return type_name

    def _shadowed_by_local(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Is a bare call's name a parameter or local of the calling function?

        Then no module, import or repo-wide symbol of that name is the callee.
        In the languages added for that question alone, a member call on its
        bare fallback (`vm.onClick()`) is never the local.
        """
        language = self._language_of(file_path) or ""
        if call.receiver_name and language not in BINDING_LANGUAGES:
            return False
        return language in CALL_SHADOW_LANGUAGES and self._binds_locally(
            file_path, caller_id, language, call.target_name, call.line, call.start_byte or None
        )

    def _binds_locally(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        name: str,
        through_line: int | None = None,
        through_byte: int | None = None,
    ) -> bool:
        """Does the caller, or a function enclosing it, bind *name* itself?

        Scopes are asked innermost first, so a ``global`` stops the walk. When
        *through_line* is given only positional bindings at or before it count:
        a callback's parameter further down cannot shadow a use above, while a
        hoisted declaration binds its whole scope. *through_byte*, the use's
        offset, applies the same rule within that line: in ``make({ id }, ({ id
        }) => ...)`` the parameter is written after the first ``id`` and does
        not hide it. When the scope first binds
        *name* on the line an in-body import binds it (``const { f } =
        require(...)``), *name* is the import's unless another binding of it,
        at any other position from that line through *through_line*, shadows it.
        """
        binding = self._import_bindings.get(file_path, {}).get(name)
        import_line = binding.line if binding is not None else None
        for scope in self._scope_chains(file_path, language).get(caller_id, ()):
            if name in scope.escaped:
                return False
            if name in scope.hoisted:
                return True
            line = scope.first_bound.get(name)
            if line is None or (through_line is not None and line > through_line):
                continue
            if (
                line == through_line
                and through_byte is not None
                and self._bound_only_after(file_path, language, name, line, through_byte)
            ):
                continue
            if binding is None or line != import_line or through_line is None:
                return True
            return self._rebinds_import(file_path, language, binding, through_line)
        return False

    def _bound_only_after(
        self, file_path: str, language: str, name: str, line: int, use_byte: int
    ) -> bool:
        """Is every binding of *name* on *line* written to the right of the use at *use_byte*?"""
        # Offsets are into the raw bytes tree-sitter parsed (``_text_of`` folds
        # CRLF); the scan counts characters, so the line's head is decoded.
        raw = self._raw_source(file_path)
        if len(raw) < use_byte:
            # Unread or changed since the parse: no column, so the binding stands.
            return False
        head = raw[raw.rfind(b"\n", 0, use_byte) + 1 : use_byte]
        use_column = len(head.decode("utf-8", errors="replace"))
        columns = [
            column
            for _, column, bound in _in_lines(
                self._binding_positions_for(file_path, language), line, line
            )
            if bound == name
        ]
        return bool(columns) and min(columns) > use_column

    def _rebinds_import(
        self, file_path: str, language: str, binding: NamedBinding, through_line: int
    ) -> bool:
        """Is *binding*'s name bound anywhere but at the import itself, up to *through_line*?"""
        line = binding.line or 0
        line_text = self._text_of(file_path).split("\n", line)[line - 1]
        positions = self._binding_positions_for(file_path, language)
        for bound_line, column, bound in _in_lines(positions, line, through_line):
            if bound != binding.local_name:
                continue
            # The scan counts characters, tree-sitter counts bytes.
            if bound_line > line or len(line_text[:column].encode()) != binding.column:
                return True
        return False

    def _scope_chains(self, file_path: str, language: str) -> dict[str, tuple[_Scope, ...]]:
        """``{symbol_id: scopes}``, the symbol's own then each enclosing function's.

        Built once per file in one sweep over the symbols in span order, so a
        call site's question is a few dict hits however many it asks.
        """
        chains = self._scope_chain_cache.get(file_path)
        if chains is not None:
            return chains
        parsed = self._parsed_files.get(file_path)
        text = self._text_of(file_path)
        bindings = self._call_shadows_for(file_path, language)
        marks = scan_scope_marks(text, language)
        chains = {}
        open_functions: list[tuple[Symbol, _Scope]] = []
        symbols = sorted(
            parsed.symbols if parsed else (), key=lambda s: (s.start_line, -s.end_line)
        )
        nested_spans: dict[str, list[tuple[int, int]]] = {}
        for symbol in symbols:
            if is_local_definition(symbol):
                parent = f"{file_path}::{symbol.parent_name}"
                nested_spans.setdefault(parent, []).append((symbol.start_line, symbol.end_line))
        for symbol in symbols:
            while open_functions and open_functions[-1][0].end_line < symbol.start_line:
                open_functions.pop()
            children = merge_spans(nested_spans.get(symbol.id, ()))
            if children:
                # What a local definition binds, its own name included, belongs to
                # its symbol, not to the enclosing function's variables.
                own_bindings = tuple(
                    b for b in _in_lines(bindings, symbol.start_line, symbol.end_line)
                    if not in_spans(children, b[0])
                )
                own_marks = marks._replace(
                    escaped=tuple(m for m in marks.escaped if not in_spans(children, m[0]))
                )
                own = _scope_of(symbol, own_bindings, own_marks)
            else:
                own = _scope_of(symbol, bindings, marks)
            enclosing = tuple(
                scope
                for outer, scope in reversed(open_functions)
                if symbol.end_line <= outer.end_line
            )
            chains[symbol.id] = (own, *enclosing)
            if symbol.kind in _FUNCTION_KINDS:
                open_functions.append((symbol, own))
        _store_capped(self._scope_chain_cache, file_path, chains, _SOURCE_CACHE_FILES)
        return chains

    def _resolve_chained_receiver(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        language: str,
    ) -> ResolvedCall | None:
        """Resolve ``h.f1…fn.m()`` by typing ``h``, then each field in turn.

        ``this`` (Python's ``self``) is the caller's own class. Every hop must name
        exactly one class, bound by an import or declared in the file that
        wrote the type, and the last class must itself declare the method: a
        field whose type is a union, a builtin, a bare type parameter or
        missing refuses the whole chain.
        """
        # An instance path, not a type name: the head is a variable and every
        # later segment a field, so each is walked, none discarded.
        head, *fields = (call.receiver_name or "").split(".")
        if len(fields) > _MAX_CHAIN_FIELDS or not all(fields):
            return None
        found = self._chain_head(file_path, caller_id, language, head, call.line)
        holder = found
        for field in fields:
            if found is None:
                return None
            holder, found = found, self._chain_hop(found, field, language)
        if found is None:
            return None
        if (
            fields
            and holder is not None
            and self._holds_a_wrapper(holder, fields[-1], call, language)
        ):
            return None  # ``self.store.clone()`` on an ``Arc<Store>`` field

        _, class_id, tier = found
        sym_id = self._declares(class_id, call.target_name)
        if sym_id is None and language == "go":
            sym_id = self._go_visible_method(file_path, class_id, call.target_name)
        if sym_id is None or self._refuses_recursion(sym_id, caller_id, call):
            return None
        if tier == "same_file":
            return ResolvedCall(caller_id, sym_id, 0.93, call.line, "receiver_chain_same_file")
        return ResolvedCall(caller_id, sym_id, 0.88, call.line, "receiver_chain_import")

    def _go_visible_method(self, file_path: str, class_id: str, method: str) -> str | None:
        """The Go method of *class_id* declared in another file of its package,
        when *file_path* can see that file (``_go_file_sees``)."""
        hit = self._package_method(class_id, method)
        return hit[1] if hit is not None and _go_file_sees(file_path, hit[0]) else None

    def _chain_head(
        self, file_path: str, caller_id: str, language: str, head: str, line: int
    ) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for a chain's head name, as bound on *line*."""
        if head == _CHAIN_SELF[language]:
            class_id = self._caller_class_id(caller_id)
            symbol = self._symbols_by_id.get(class_id)
            if symbol is None or symbol.kind not in _TYPE_KINDS:
                return None
            return file_path, class_id, "same_file"
        type_name, scope, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, language, head, line
        )
        if self._csharp_qualified_head_field(file_path, caller_id, language, head, scope):
            return None
        if type_name is not None and language == "python" and "::" in type_name:
            return self._located(file_path, type_name)  # typed from a call
        found = None if type_name is None else self._class_named(typing_file, type_name, caller_id)
        if found is not None and scope == "imported":
            return found[0], found[1], "import"
        return found

    def _chain_hop(
        self, found: tuple[str, str, str], field: str, language: str
    ) -> tuple[str, str, str] | None:
        """The class *field* of *found*'s class holds, tiered by the weaker hop.

        A Python field no assignment types may be a ``@property``, typed by its
        getter's return annotation; a Dart one may be a getter, typed by its
        declared return type.
        """
        class_file, class_id, tier = found
        if language == "csharp" and self._csharp_qualified_field_type(class_id, field):
            return None
        fields = self._field_types_in(class_file, language).get(class_id, {})
        if field in fields:
            type_name = fields[field]
            hop = None if type_name is None else self._class_named(class_file, type_name, class_id)
        elif language == "python":
            hop = self._located(class_file, self._property_type_id(class_file, class_id, field))
        elif language == "dart":
            hop = self._located(class_file, self._dart_getter_type_id(class_file, class_id, field))
        else:
            hop = None
        if hop is None:
            return None
        return hop[0], hop[1], max(tier, hop[2], key=_CHAIN_TIER_RANK.__getitem__)

    def _csharp_qualified_head_field(
        self, file_path: str, caller_id: str, language: str, head: str, scope: str | None
    ) -> bool:
        """Whether a chain's head is a C# field of the caller's class with a qualified type."""
        if language != "csharp" or scope != "field":
            return False
        _, owner = self._field_owner(file_path, caller_id, language)
        return self._csharp_qualified_field_type(owner, head)

    def _csharp_qualified_field_type(self, class_id: str, field: str) -> bool:
        """A qualified field type cannot be proved by a chain's bare-name lookup."""
        symbol = self._symbols_by_id.get(f"{class_id}::{field}")
        raw = declared_return_type(symbol.signature or "") if symbol is not None else None
        return raw is not None and bool(type_qualifier(raw))

    def _dart_getter_type_id(self, class_file: str, class_id: str, name: str) -> str | None:
        """The class the Dart getter *name* of *class_id* is declared to return.

        Only a getter carries a bare ``name -> Type`` signature, with no
        parameter list; a method of the name is a call, never a field read.
        """
        symbol = self._symbols_by_id.get(self._declares(class_id, name) or "")
        if symbol is None or symbol.language != "dart" or "(" in (symbol.signature or ""):
            return None
        return self._written_returned_class(symbol, class_file)

    def _located(self, file_path: str, type_id: str | None) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for a class already known by id, seen from *file_path*."""
        if type_id is None:
            return None
        path = self._symbol_paths_by_id.get(type_id)
        if path is None:
            return None
        return path, type_id, "same_file" if path == file_path else "import"

    def _class_named(
        self, file_path: str, type_name: str, scope_id: str | None = None
    ) -> tuple[str, str, str] | None:
        """``(file, class id, tier)`` for the one class *type_name* names in *file_path*.

        The name must be imported (a re-export followed to its declaration)
        or declared in *file_path* itself, and name exactly one type there:
        no repo-wide guess, since every hop of a chain rests on this. A Java
        member type seen from *scope_id* answers first.
        """
        if scope_id is not None and self._language_of(file_path) == "java":
            return self._java_class_named(file_path, scope_id, type_name)
        if self._language_of(file_path) == "python" and "." in type_name:
            return self._python_qualified_class(file_path, type_name)
        # A chain hop asks for the type by its written name, arity aside.
        type_name = id_segment_name(type_name)
        bound = self._import_names.get(file_path, {}).get(type_name)
        if bound is not None:
            if bound.startswith("external:"):
                return None
            binding = self._import_bindings.get(file_path, {}).get(type_name)
            exported = (binding.exported_name if binding else None) or type_name
            declaring = self._barrel_origins.get(bound, {}).get(exported) or bound
            class_id = self._only_type_in(declaring, exported)
            return None if class_id is None else (declaring, class_id, "import")
        if type_name in self._externally_bound_names(file_path):
            return None
        class_id = self._only_type_in(file_path, type_name)
        if class_id is None:
            return self._class_seen_unimported(file_path, type_name, scope_id)
        return file_path, class_id, "same_file"

    def _class_seen_unimported(
        self, file_path: str, type_name: str, scope_id: str | None
    ) -> tuple[str, str, str] | None:
        """``_class_named`` for a class no import names: Dart's whole-library
        import, or a Kotlin package sibling.

        Neither binds the name, so the file's own free-call tiers say which
        class a written name means. A nullable ``T?`` is the class ``T``; a
        generic or prefixed spelling types nothing. A Go package sibling is
        the one type of the name another file of the directory declares:
        Go's package is its directory, and an unqualified name is in it.
        """
        if self._language_of(file_path) == "go":
            qualifier = type_qualifier(type_name)
            if qualifier:
                return self._go_imported_type(file_path, qualifier, bare_type_name(type_name))
            return self._go_package_type(file_path, type_name)
        scope = self._symbols_by_id.get(scope_id or "")
        written = type_name.rstrip("?")
        if scope is None or scope.language not in ("dart", "kotlin") or not written.isidentifier():
            return None
        found = self._class_seen_from(file_path, scope.id, written, scope.start_line)
        return None if found is None else self._located(file_path, found.callee_id)

    def _go_package_type(self, file_path: str, type_name: str) -> tuple[str, str, str] | None:
        """``(file, class id, "import")`` for the one Go type *type_name* names in
        *file_path*'s directory, outside the file itself; two refuse."""
        if not type_name.isidentifier():
            return None
        package = file_path.rpartition("/")[0]
        found = [
            (path, class_id)
            for path in self._go_package_files(package)
            if path != file_path and (class_id := self._only_type_in(path, type_name))
        ]
        return (found[0][0], found[0][1], "import") if len(found) == 1 else None

    def _go_imported_type(
        self, file_path: str, qualifier: str, type_name: str
    ) -> tuple[str, str, str] | None:
        """``(file, class id, "import")`` for the Go type ``qualifier.type_name``
        written in *file_path*: the one type of the name in the repository
        package the file imports as *qualifier*.

        An unaliased import's name is read off its path, so the package's own
        clause must confirm it, as ``GoSelectorTypes.chain_type`` requires; an
        import outside the repository, or two types of the name, refuse.
        """
        if not (qualifier.isidentifier() and type_name.isidentifier()):
            return None
        package = self._imported_dir(file_path, qualifier)
        if package is None:
            return None
        walker = self._go_selectors()
        if qualifier in walker.facts(file_path).guessed_imports:
            # An external test file (``package eng_test``) is not what imports name.
            names = {
                walker.facts(p).package
                for p in self._go_package_files(package)
                if not p.endswith("_test.go")
            }
            if names != {qualifier}:
                return None
        found = [
            (path, class_id)
            for path in self._go_package_files(package)
            if _go_file_sees(file_path, path) and (class_id := self._only_type_in(path, type_name))
        ]
        return (found[0][0], found[0][1], "import") if len(found) == 1 else None

    def _go_package_files(self, package: str) -> tuple[str, ...]:
        """The Go files directly in directory *package*, indexed once per resolver."""
        if self._go_files_by_dir is None:
            by_dir: dict[str, list[str]] = {}
            for path, parsed in self._parsed_files.items():
                if parsed.file_info.language == "go":
                    by_dir.setdefault(path.rpartition("/")[0], []).append(path)
            self._go_files_by_dir = {d: tuple(paths) for d, paths in by_dir.items()}
        return self._go_files_by_dir.get(package, ())

    def _only_type_in(self, file_path: str, type_name: str) -> str | None:
        """The id of the single type *file_path* declares as *type_name*."""
        if self._type_ids is None:
            self._type_ids = {
                path: _types_by_name(parsed) for path, parsed in self._parsed_files.items()
            }
        ids = self._type_ids.get(file_path, {}).get(type_name, ())
        return ids[0] if len(ids) == 1 else None

    def _capture_host(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        receiver_name: str,
        body_types: dict[str, str | None],
    ) -> str | None:
        """The function to ask about a name an anonymous member neither types nor binds."""
        host = self._capturing_function(caller_id)
        if host is None or receiver_name in body_types:
            return None
        if receiver_name in self._bound_names_in(file_path, caller_id, language):
            return None
        return host

    def _kotlin_property_class(self, file_path: str, caller_id: str) -> Symbol | None:
        caller = self._symbols_by_id.get(caller_id)
        if caller is None or caller.kind != "variable" or not caller.parent_name:
            return None
        parsed = self._parsed_files.get(file_path)
        if parsed is None:
            return None
        return min(
            (
                symbol
                for symbol in parsed.symbols
                if symbol.kind == "class"
                and symbol.name == caller.parent_name
                and symbol.start_line <= caller.start_line <= symbol.end_line
            ),
            key=lambda symbol: symbol.end_line - symbol.start_line,
            default=None,
        )

    def _kotlin_header_params(self, file_path: str, caller_id: str) -> dict[str, str | None]:
        parent = self._kotlin_property_class(file_path, caller_id)
        if parent is None:
            return {}
        headers = self._kotlin_headers.get(file_path)
        if headers is None:
            headers = {}
            _store_capped(self._kotlin_headers, file_path, headers, _SOURCE_CACHE_FILES)
        if parent.id not in headers:
            lines = self._text_of(file_path).splitlines(keepends=True)
            header = "".join(lines[parent.start_line - 1 : parent.end_line])
            body_start = _kotlin_class_body_start(header, parent.start_line, parent.end_line)
            headers[parent.id] = types_in_span(
                self._declarations_for(file_path, "kotlin"), parent.start_line, body_start
            )
        return headers[parent.id]

    def _typing_scope(
        self, file_path: str, caller_id: str, language: str, receiver_name: str
    ) -> tuple[str, dict[str, str | None]]:
        """The function whose body answers for *receiver_name*, with that body's types.

        The caller's own, else, for an anonymous class member, out through each
        enclosing function until one types or binds the name.
        """
        body_types = self._declared_types_in(file_path, caller_id, language)
        host = self._capture_host(file_path, caller_id, language, receiver_name, body_types)
        while host is not None:
            body_types = self._captured_types(file_path, host, caller_id, language)
            caller_id, host = (
                host,
                self._capture_host(file_path, host, language, receiver_name, body_types),
            )
        if (
            language == "kotlin"
            and receiver_name not in body_types
            and receiver_name not in self._bound_names_in(file_path, caller_id, language)
        ):
            header_types = self._kotlin_header_params(file_path, caller_id)
            if header_types:
                body_types = header_types | body_types
        return caller_id, body_types

    def _captured_types(
        self, file_path: str, host: str, caller_id: str, language: str
    ) -> dict[str, str | None]:
        """``{name: type}`` for the *host* locals its anonymous member *caller_id* sees.

        Those declared above the member, outside every symbol nested in the
        host, such as another anonymous class's method. A lambda is no symbol,
        so its locals still read as the host's, as they do for the host's own
        calls.
        """
        spans = self._spans_for(file_path)
        start, end = spans[host][0], spans[caller_id][0] - 1
        nested = merge_spans(
            span for sym_id, span in spans.items() if sym_id != host and start < span[0] <= end
        )
        declarations = tuple(
            d for d in self._declarations_for(file_path, language) if not in_spans(nested, d.line)
        )
        return types_in_span(declarations, start, end)

    def _capturing_function(self, caller_id: str) -> str | None:
        """The function an anonymous class member *caller_id* is declared in, or a
        Python closure or method of a local class.

        Found by walking up the member's id to the first symbol. A class there
        (a field initializer's anonymous class) or an overloaded function,
        whose id carries a signature the holder segment does not, answers None.
        """
        caller = self._symbols_by_id.get(caller_id)
        if caller is not None and is_local_definition(caller):
            return self._python_function_around(caller_id)
        if caller is None or not is_anonymous_member(caller):
            return None
        scope = _enclosing_id(caller_id)
        while "::" in scope:
            scope = _enclosing_id(scope)
            holder = self._symbols_by_id.get(scope)
            if holder is not None:
                return scope if holder.kind in _FUNCTION_KINDS else None
        return None

    def _python_function_around(self, symbol_id: str) -> str | None:
        """The function a Python local definition sits in, past the classes in
        between: their names are not seen from inside a method."""
        scope_id = _enclosing_id(symbol_id)
        while (scope := self._symbols_by_id.get(scope_id)) is not None:
            if scope.kind in _FUNCTION_KINDS:
                return scope_id
            if not is_local_definition(scope):
                break
            scope_id = _enclosing_id(scope_id)
        return None

    def _caller_class_id(self, caller_id: str) -> str:
        """The id of the type whose method *caller_id* is.

        A method id names only its own class (``path::Inner::m``) while a
        nested class's id also names the outer one (``path::Outer::Inner``),
        so the id prefix finds no nested class. The file's one type of that
        name is the class; two of them leave the method id ambiguous, and a
        method declared away from its type (a Go receiver, a C++ out-of-line
        body) has none, so both keep the prefix.
        """
        caller = self._symbols_by_id.get(caller_id)
        while caller is not None and is_nested_function(caller):
            caller_id = _enclosing_id(caller_id)
            caller = self._symbols_by_id.get(caller_id)
        file_path = self._symbol_paths_by_id.get(caller_id)
        if caller is not None and caller.parent_name and file_path is not None:
            class_id = self._only_type_in(file_path, caller.parent_name)
            if class_id is not None:
                return class_id
        return _enclosing_id(caller_id)

    def _extension_call(
        self, file_path: str, call: CallSite, caller_id: str, type_name: str
    ) -> tuple[bool, ResolvedCall | None]:
        """The extension a *type_name* receiver reaches, as ``(answered, edge)``.

        One on the type itself, else one on an ancestor, which serves every
        type deriving from it. Ancestors on two branches answering is
        ambiguous: answered, with no edge.
        """
        language = self._language_of(file_path) or ""
        if language not in _EXTENSION_LANGUAGES:
            return False, None
        own = self._typed_extension_call(file_path, call, caller_id, type_name, language)
        if own is not None:
            return True, own
        hits = {}
        for name in self._ancestor_names(type_name, language):
            hit = self._typed_extension_call(file_path, call, caller_id, name, language)
            if hit is not None:
                hits[hit.callee_id] = hit
        if not hits:
            return False, None
        return True, next(iter(hits.values())) if len(hits) == 1 else None

    def _csharp_static_extension_call(
        self, file_path: str, call: CallSite, caller_id: str
    ) -> ResolvedCall | None:
        """``AssetLoader.ReadAllText()`` on a static member a C# 14 ``extension(AssetLoader)`` block adds.

        Reached only once the type itself declares no such member. The receiver
        must be a repository type: a static member is called on the type, never
        on a value, so no receiver typing is involved.
        """
        receiver = call.receiver_name
        if not receiver or self._language_of(file_path) != "csharp":
            return None
        if receiver not in self._csharp_type_keys:
            return None
        return self._typed_extension_call(
            file_path, call, caller_id, receiver, "csharp", static=True
        )

    def _ancestor_names(self, type_name: str, language: str) -> list[str]:
        """The names of the repo ancestors of the one *language* type *type_name* names.

        A C# name keeps its generic arity (``IFoo`1``), as receiver lookups key it.
        """
        type_id = self._unique_type_id(type_name, language)
        return [
            f"{symbol.name}`{count}"
            if language == "csharp" and (count := symbol.type_parameter_count)
            else symbol.name
            for ancestor in (self._ancestors_of(type_id) if type_id is not None else ())
            if (symbol := self._symbols_by_id.get(ancestor)) is not None
        ]

    def _typed_extension_call(
        self,
        file_path: str,
        call: CallSite,
        caller_id: str,
        type_name: str,
        language: str,
        static: bool = False,
    ) -> ResolvedCall | None:
        """*static* asks for a static member of a C# ``extension`` block, else an instance one."""
        if language not in _EXTENSION_LANGUAGES:
            return None
        if language == "kotlin" and _kotlin_member_applies(type_name, call):
            return None
        # A C# extension is keyed by its type's generic arity (``Foo`1``), a
        # Kotlin one by the bare name.
        spelled = type_name if language == "csharp" else id_segment_name(type_name)
        key = (spelled, call.target_name)
        extension = self._extension_target(file_path, key, call.argument_count)
        if extension is None:
            return None
        symbol = self._symbols_by_id[extension[0]]
        if symbol.language != language:
            return None
        if language == "csharp" and (symbol.extension_receiver is not None) != static:
            return None
        library = language == "csharp" and spelled not in self._csharp_type_keys
        if library and not self._takes_library_extension(extension[0], spelled, call):
            return None
        return self._extension_typed_call(caller_id, *extension, call.line)

    def _takes_library_extension(self, sym_id: str, extended: str, call: CallSite) -> bool:
        """May a call on a library-typed receiver bind the repo extension *sym_id*?

        The library type's own members and bases are out of sight, so the key
        alone is weak evidence. It binds only when one repo extension of the
        name takes the call's arity (the receiver fills ``this``), or when every
        one that does extends *extended* in *sym_id*'s overload set and the
        arguments pick a single member of it. Anything else abstains.

        Ceiling: a library type's own member of the name and arity, which C#
        prefers, is not seen; a repo extension sharing a BCL member's name and
        arity takes that call.
        """
        takers = {
            s.id: s
            for s in self._csharp_extensions_named(call.target_name)
            if _takes_on_receiver(s, call.argument_count)
        }
        rep = self._overload_rep.get(sym_id, sym_id)
        if not takers or any(
            self._overload_rep.get(taker, taker) != rep
            or csharp_extension_receiver(s.signature or "") != extended
            for taker, s in takers.items()
        ):
            return False
        if rep not in self._overload_members:
            return len(takers) == 1
        # The member the edge will be narrowed to must be one that takes the call.
        filled = self._csharp_receiver_filled(rep, call)
        picked = self._deciding_overloads(rep, filled.argument_count, filled.argument_types)
        return len(picked) == 1 and picked[0] in takers

    def _means_the_wrapper(
        self,
        file_path: str,
        caller_id: str,
        language: str,
        call: CallSite,
        receiver_name: str,
        scope: str = "body",
    ) -> bool:
        """Is this call on the smart pointer itself rather than on what it holds?

        ``shared_ptr<Foo> p`` gives ``p->m()`` a ``Foo`` and ``p.m()`` a
        ``shared_ptr``, and the grammar query captures no operator to tell them
        apart. The names a dot call can reach are closed by the language, so
        refusing exactly those is what keeps ``p.get()`` off a repo's own
        ``Foo::get`` -- at the cost of an arrow call that really did mean one.
        Asked only of a type that was unwrapped. A field is read in its
        class's span, which may sit in a header. Rust auto-derefs an ``Arc``
        or ``Rc`` for every method but its own: ``a.clone()`` clones the
        handle, never the ``Foo`` it holds.
        """
        members = {"cpp": POINTER_LIKE_MEMBERS, "rust": RUST_SHARED_MEMBERS}.get(language)
        if members is None or call.target_name not in members:
            return False
        owner_file, owner = file_path, caller_id
        if scope == "field":
            owner_file, owner = self._field_owner(file_path, caller_id, language)
        span = self._spans_for(owner_file).get(owner)
        if span is None:
            return False
        return receiver_name in unwrapped_names_in_span(
            self._declarations_for(owner_file, language), *span
        )

    def _holds_a_wrapper(
        self, holder: tuple[str, str, str], field: str, call: CallSite, language: str
    ) -> bool:
        """``_means_the_wrapper`` for a chain's last field, read off *holder*'s class.

        Rust only: a C++ chain names no operator either, but its chains were
        never asked this and are left as they were.
        """
        if language != "rust" or call.target_name not in RUST_SHARED_MEMBERS:
            return False
        class_file, class_id, _ = holder
        by_class = self._wrapped_fields.get(class_file)
        if by_class is None:
            parsed = self._parsed_files.get(class_file)
            wrapped = [d for d in self._declarations_for(class_file, language) if d.unwrapped]
            by_class = _fields_by_class(wrapped, parsed.symbols if parsed else (), language)
            _store_capped(self._wrapped_fields, class_file, by_class, _SOURCE_CACHE_FILES)
        return field in by_class.get(class_id, {})

    def _body_typed_call(self, caller_id: str, sym_id: str, tier: str, line: int) -> ResolvedCall:
        """Stamp an edge whose receiver was typed from the calling body or module scope."""
        if tier == "same_file":
            return ResolvedCall(caller_id, sym_id, 0.93, line, "receiver_typed_same_file")
        if tier == "same_package":
            return ResolvedCall(caller_id, sym_id, 0.90, line, "receiver_typed_same_package")
        if tier == "import":
            return ResolvedCall(caller_id, sym_id, 0.88, line, "receiver_typed_import")
        return ResolvedCall(caller_id, sym_id, 0.75, line, "receiver_typed_global")

    def _field_typed_call(self, caller_id: str, sym_id: str, tier: str, line: int) -> ResolvedCall:
        """Stamp an edge whose receiver was typed from the enclosing class."""
        if tier == "same_file":
            return ResolvedCall(caller_id, sym_id, 0.93, line, "receiver_field_same_file")
        if tier == "same_package":
            return ResolvedCall(caller_id, sym_id, 0.90, line, "receiver_field_same_package")
        if tier == "import":
            return ResolvedCall(caller_id, sym_id, 0.88, line, "receiver_field_import")
        return ResolvedCall(caller_id, sym_id, 0.75, line, "receiver_field_global")

    def _member_admits(self, declared_id: str, argument_count: int | None) -> bool:
        """True if *declared_id* or any of its overloads admits *argument_count*."""
        rep = getattr(self, "_overload_rep", {}).get(declared_id, declared_id)
        overloads = getattr(self, "_overload_members", {}).get(rep)
        if overloads:
            return any(
                _admits(sym, argument_count)
                for mid, _ in overloads
                if (sym := self._symbols_by_id.get(mid)) is not None
            )
        sym = self._symbols_by_id.get(declared_id)
        return sym is not None and _admits(sym, argument_count)

    def _type_hierarchy_admits(
        self, sym_id: str, method_name: str, argument_count: int | None
    ) -> bool:
        """True if *sym_id* or any ancestor declares *method_name* admitting *argument_count*."""
        for a in (sym_id, *self._ancestors_of(sym_id)):
            declared_id = self._declares(a, method_name)
            if declared_id is not None and self._member_admits(declared_id, argument_count):
                return True
        return False

    def _reaches_a_member(
        self, type_name: str, method_name: str, argument_count: int | None = None
    ) -> bool:
        """Could a class of this name reach a member *method_name*, its own or inherited?

        C# and Kotlin dispatch to a member in preference to an extension, and
        every tier above asks only for the literal ``(type, method)`` pair, so
        none of them sees an inherited one, nor one it refused as ambiguous.
        Asked of every class sharing the simple name: which is meant is not
        settled here. A member the repo cannot see, of ``Any`` or of a library
        type, is read off a short list instead.
        """
        if method_name in _ANY_MEMBERS:
            return True
        if type_name not in self._known_type_names and method_name in _LIBRARY_MEMBERS:
            return True
        for sym_id in self._global_symbols.get(type_name, ()):
            symbol = self._symbols_by_id.get(sym_id)
            if symbol is None or symbol.kind not in _TYPE_KINDS:
                continue
            if self._type_hierarchy_admits(sym_id, method_name, argument_count):
                return True
        return False

    def _extension_typed_call(
        self, caller_id: str, sym_id: str, tier: str, line: int
    ) -> ResolvedCall:
        """Stamp an edge onto a C# extension method or a Kotlin extension function.

        One family whatever scope typed the receiver, unlike the three-way
        typed/field/framework split above: what an audit needs to separate is
        the extension binding, whose holder class no call site mentions.
        """
        if tier == "same_file":
            return ResolvedCall(caller_id, sym_id, 0.93, line, "receiver_extension_same_file")
        if tier == "import":
            return ResolvedCall(caller_id, sym_id, 0.88, line, "receiver_extension_import")
        return ResolvedCall(caller_id, sym_id, 0.75, line, "receiver_extension_global")

    def _method_names(self) -> frozenset[str]:
        """Every name a typed receiver can reach: a class's method or an extension, built once."""
        if self._method_name_set is None:
            self._method_name_set = frozenset(
                method for _, method in (*self._global_methods, *self._extension_methods)
            ).union(self._python_local_methods)
        return self._method_name_set

    def _receiver_type_is_external(self, file_path: str, call: CallSite, caller_id: str) -> bool:
        """Is ``x.m()``'s receiver declared with a type the repository does not own?

        Then the method is that type's and no name match in the repo is the
        callee. External means a builtin (``ArrayList``, ``Map.Entry``) or a name
        an import binds outside the repo; a type the repo also declares is
        never external, since an unresolved import or a shadowing ``class
        List`` may mean it. A name that merely resolves nowhere (a generic
        parameter, a wildcard import's member) is unknown, not external.

        The declared type decides, not the runtime one: ``List<E> l`` calling
        ``l.add()`` names ``List.add`` even when a repo class implements
        ``List``, and that override is a dispatch edge, not this call's target.
        """
        receiver_name = call.receiver_name or ""
        if "." in receiver_name:
            return False
        language = self._typed_receiver_language(file_path, call)
        if language not in EXTERNAL_TYPE_LANGUAGES:
            return False
        type_name, _, typing_file = self._receiver_type_and_scope(
            file_path, caller_id, language, receiver_name, call.line
        )
        if type_name is None or "::" in type_name:
            return False
        builtin = external_type_name(type_name)
        # ``Map.Entry``: the builtin head settles it, unless the repo owns the head.
        head = type_qualifier(builtin or type_name) or builtin or type_name
        if head in self._known_type_names:
            return False
        return builtin is not None or head in self._externally_bound_names(typing_file)

    def _externally_bound_names(self, file_path: str) -> frozenset[str]:
        """Simple names this file imports from outside the repo.

        Read off the raw import statements rather than ``_import_names``, which
        only carries bindings that resolved to a file — precisely the ones this
        needs to exclude.

        The names wanted here are the ones *this file writes*, which is what
        ``Import.local_names`` answers: ``imported_names`` carries the source
        module's name, and under an alias the two differ.
        """
        names = self._external_names.get(file_path)
        if names is not None:
            return names

        parsed = self._parsed_files.get(file_path)
        found: set[str] = set()
        for imp in parsed.imports if parsed else ():
            if imp.resolved_file and not imp.resolved_file.startswith("external:"):
                continue
            bound = (*imp.local_names, imp.module_path.rsplit(".", 1)[-1])
            found.update(name for name in bound if name and name != "*")

        names = frozenset(found) - _rust_own_type_names(parsed)
        _store_capped(self._external_names, file_path, names, _SOURCE_CACHE_FILES)
        return names

    def _declared_types_in(
        self,
        file_path: str,
        caller_id: str,
        language: str,
    ) -> dict[str, str | None]:
        """``{name: type}`` for the body of one function."""
        key = (file_path, caller_id)
        types = self._body_types.get(key)
        if types is not None:
            return types

        span = self._spans_for(file_path).get(caller_id)
        declarations = self._declarations_for(file_path, language)
        if span is None:
            types = {}
        elif language in BINDING_LANGUAGES:
            start, end = span
            types = bound_types(
                (d for d in declarations if start <= d.line <= end),
                (b for b in self._bindings_for(file_path, language) if start <= b[0] <= end),
                language,
            )
        else:
            types = types_in_span(declarations, *span)
            if language == "cpp" and None in types.values():
                local = self._cpp_without_class_fields(file_path, declarations)
                types = types_in_span(local, *span)
            if language in RANGE_LANGUAGES:
                self._type_range_variables(file_path, language, span, types, caller_id)

        _store_capped(self._body_types, key, types, _BODY_TYPE_CACHE_ENTRIES)
        if span is not None and language in CALL_TYPED_LANGUAGES:
            # Stored first and filled in place: typing ``x := y.f()`` resolves
            # ``y.f()``, which reads this body's types back, including the
            # locals typed from earlier calls.
            self._add_call_typed_locals(file_path, language, types, *span)
            self._add_destructured_locals(file_path, language, caller_id, types, *span)
        return types

    def _add_call_typed_locals(
        self,
        file_path: str,
        language: str,
        types: dict[str, str | None],
        start: int,
        end: int,
    ) -> None:
        """Type ``x := f(..)`` locals from the declared return type of ``f``.

        The value recorded is the type's symbol id, not its name: the name is
        read in the callee's package, and a same-named type elsewhere must
        not answer for it. Go never retypes a variable after declaring it, so
        only a second ``:=`` of the name (another block) can disagree, and
        that makes the name unanswerable, as for any declaration. A name a
        declaration already types keeps that reading untouched.

        A Python or Rust name may be rebound (a Rust `let` shadows), so one the
        body also binds other than by a call assignment is skipped, and one
        whose call assignments do not all yield a type is unanswerable. So is
        a C++ one: sibling blocks reuse a name, and the body is read as one
        scope. A C++ free call that is no function call records a name (see
        ``_cpp_call_assigned_type``).
        """
        assignments = self._call_assignments_for(file_path, language)
        sites = self._call_sites_for(file_path)
        declared = frozenset(types)
        first = bisect_left(assignments, start, key=lambda a: a.line)
        in_body = [a for a in assignments[first:] if a.line <= end]
        rebound = self._rebound_names(file_path, language, in_body, (start, end))
        for assignment in in_body:
            if assignment.name in declared or assignment.name in rebound:
                continue
            site = sites.get((assignment.line, assignment.receiver, assignment.target))
            if language == "cpp":
                type_id = self._cpp_call_assigned_type(
                    file_path, site, assignment.target, assignment.receiver
                )
            elif site is None:
                type_id = None
            else:
                type_id = self._site_returned_type_id(file_path, site, assignment.awaited)
            if type_id is not None:
                record_type(types, assignment.name, type_id)
            elif language in ("cpp", "python", "rust"):
                types[assignment.name] = None

    def _add_destructured_locals(
        self,
        file_path: str,
        language: str,
        caller_id: str,
        types: dict[str, str | None],
        start: int,
        end: int,
    ) -> None:
        """Type Kotlin ``val (a, b) = p`` locals from the ``componentN()`` of ``p``'s type.

        ``p`` must be a name the body types as a repository class, and that class
        must declare ``componentN()`` with a return type a call would read. A
        name the body binds anywhere else (a lambda parameter, a second ``val``)
        or already types is left alone, as is ``_`` and a position the class
        has no component for.
        """
        if language != "kotlin":
            return
        found = self._destructurings_for(file_path, language)
        first = bisect_left(found, start, key=lambda d: d.line)
        in_body = [d for d in found[first:] if d.line <= end]
        if not in_body:
            return
        bound = {
            name
            for line, _, name in self._binding_positions_for(file_path, language)
            if start <= line <= end
        }
        declared = frozenset(types)
        for destructuring in in_body:
            owner = self._destructured_type_id(file_path, caller_id, types, destructuring)
            if owner is None:
                continue
            for position, name in enumerate(destructuring.names, start=1):
                if name is None or name in declared or name in bound:
                    continue
                component = self._declares(owner, f"component{position}")
                type_id = None if component is None else self._returned_type_id(component)
                if type_id is not None:
                    record_type(types, name, type_id)

    def _destructured_type_id(
        self,
        file_path: str,
        caller_id: str,
        types: dict[str, str | None],
        destructuring: Destructuring,
    ) -> str | None:
        """The repository class a destructuring's source name is typed as, as a symbol id."""
        written = types.get(destructuring.source)
        if written is None or external_type_name(written) is not None:
            return None
        if "::" in written:
            return written
        if not written.isidentifier():
            return None
        found = self._class_seen_from(file_path, caller_id, written, destructuring.line)
        return None if found is None else found.callee_id

    def _rebound_names(
        self,
        file_path: str,
        language: str,
        assignments: list[CallAssignment],
        span: tuple[int, int],
    ) -> set[str]:
        """Names the body binds anywhere but in one of its call *assignments*.

        Counted by position, so a second binding on an assignment's own line counts.
        """
        assigned = Counter((a.line, a.name) for a in assignments)
        bound = Counter(
            (line, name)
            for line, _, name in self._binding_positions_for(file_path, language)
            if span[0] <= line <= span[1]
        )
        return {name for (line, name), count in bound.items() if count > assigned[(line, name)]}

    def _site_returned_type_id(self, file_path: str, site: CallSite, awaited: bool) -> str | None:
        """The type id the call at *site* returns, read off the callee it resolves to."""
        resolved = self._resolve_one(file_path, site)
        # A repo-wide guess at the callee is not evidence of what it returns.
        if resolved is None or "global" in resolved.origin:
            return None
        type_id = self._returned_type_id(resolved.callee_id, awaited, site.argument_count)
        return self._python_built_class(file_path, site.receiver_name, resolved.callee_id, type_id)

    def _returned_type_id(
        self, callee_id: str, awaited: bool = False, argument_count: int | None = None
    ) -> str | None:
        """The repository type a call to *callee_id* yields, as a symbol id.

        A go ``T`` is looked up in the callee's own package and ``pkg.T`` in the
        package the callee's file imports as ``pkg``; exactly one type there
        must carry the name. A slice, map or external type yields None.

        A Python return annotation must be one bare class name, quoted or not,
        read in the callee's file as a chain hop reads a field's type. A
        property is read, not called, and an ``async def`` returns a coroutine
        unless the call is *awaited*. A Rust call is *awaited* when a ``?`` or
        ``.unwrap()`` unwraps it. Any other language's declared return type is
        read by ``_written_returned_class``. Overloads that disagree
        on what they return type nothing.
        """
        symbol = self._symbols_by_id.get(callee_id)
        path = self._symbol_paths_by_id.get(callee_id)
        if symbol is None or path is None:
            return None
        if symbol.kind in _TYPE_KINDS:
            return callee_id  # a conversion, ``T(x)``
        if _is_dart_constructor(symbol):
            # ``Repo()`` and ``Repo.fromJson(..)`` build the class that declares them.
            class_id = _enclosing_id(callee_id)
            return class_id if class_id in self._symbols_by_id else None
        if self._overloads_disagree(symbol, path, argument_count):
            return None
        if symbol.language == "go":
            return self._go_returned_type_id(symbol, path)
        if symbol.language == "python":
            return self._python_call_returns(symbol, path, awaited)
        if symbol.language == "rust":
            return self._rust_returned_type_id(symbol, path, awaited)
        return self._written_returned_class(symbol, path, awaited)

    def _overloads_disagree(self, symbol: Symbol, path: str, argument_count: int | None) -> bool:
        """Do the overloads a call to *symbol* may mean declare different return types?

        Asked at the call's argument count and at the symbol's own parameter
        count: overloads sharing an id keep one declaration, and an extension
        is called one argument short of its parameters.
        """
        counts = {argument_count, signature_parameter_count(symbol.signature or "")}
        scope = (path, symbol.parent_name, symbol.extension_receiver, symbol.name)
        return any(len(self._overload_return_types.get((*scope, n), ())) > 1 for n in counts)

    def _written_returned_class(
        self, symbol: Symbol, path: str, awaited: bool = False
    ) -> str | None:
        """The class *symbol*'s declared return type names, as its file *path* sees it.

        One unqualified class name, nullable or not; an *awaited* Dart
        ``Future<T>`` or C# ``Task<T>`` yields its ``T``. Ceiling: any other generic
        (``Result<T>``) or prefixed (``p.Foo``) return type types nothing.
        """
        raw = declared_return_type(symbol.signature or "") or ""
        if symbol.language == "cpp":
            written = self._cpp_returned_class_name(symbol, path, raw) or ""
        else:
            written = ((_awaited_type(raw, symbol.language) if awaited else raw) or "").rstrip("?")
        if not written.isidentifier() or self._csharp_type_parameter(symbol, path, written):
            return None
        found = self._class_seen_from(path, symbol.id, written, symbol.start_line)
        return None if found is None else found.callee_id

    def _csharp_type_parameter(self, symbol: Symbol, path: str, name: str) -> bool:
        """Does a C# method's own ``<..>`` list declare *name*? Its signature drops the list."""
        if symbol.language != "csharp":
            return False
        header = " ".join(self._lines_of(path)[symbol.start_line - 1 : symbol.start_line + 3])
        listed = re.search(rf"\b{re.escape(symbol.name)}\s*<([^<>()]*)>\s*\(", header)
        return listed is not None and name in re.findall(r"\w+", listed.group(1))

    def _class_seen_from(
        self, file_path: str, scope_id: str, name: str, line: int
    ) -> ResolvedCall | None:
        """The edge a bare ``name(..)`` in *scope_id* draws, when it lands on a class.

        The tiers a constructor call takes say which class a name means in a
        file. A repository-wide guess is no evidence of that and is not taken,
        nor is a same-package class the file's import from outside shadows.
        """
        if name in self._externally_bound_names(file_path):
            return None
        probe = CallSite(
            target_name=name,
            receiver_name=None,
            caller_symbol_id=scope_id,
            line=line,
            argument_count=None,
        )
        hit = self._resolve_free_call(file_path, probe, scope_id)
        if hit is None or "global" in hit.origin:
            return None
        callee = self._symbols_by_id[hit.callee_id]
        owner = self._symbols_by_id.get(_enclosing_id(hit.callee_id))
        if callee.kind in _FUNCTION_KINDS and owner is not None and owner.name == callee.name:
            # A class with constructors answers ``name(..)`` with one; it still names the class.
            callee = owner
            hit = replace(hit, callee_id=owner.id)
        return hit if callee.kind in _TYPE_KINDS else None

    def _call_typed_receiver(
        self, file_path: str, call: CallSite, caller_id: str, type_id: str
    ) -> ResolvedCall | None:
        """``x.m()`` where ``x`` holds the type *type_id*, bound by identity.

        A go method may sit in any file of its type's package, so the method
        is looked for across that package, not only the type's own file. Any
        other language's method is the one its class declares.
        """
        if self._symbols_by_id[type_id].language != "go":
            return self._class_typed_call(file_path, call, caller_id, type_id)
        # The type's own method is the target even when it is the caller (recursion).
        hit = self._package_method(type_id, call.target_name)
        if hit is None or self._refuses_recursion(hit[1], caller_id, call):
            return None
        method_file, sym_id = hit
        package = posixpath.dirname(self._symbol_paths_by_id[type_id])
        if method_file == file_path:
            tier = "same_file"
        elif package == posixpath.dirname(file_path):
            tier = "same_package"
        else:
            tier = "import"
        return self._body_typed_call(caller_id, sym_id, tier, call.line)

    def _class_typed_call(
        self, file_path: str, call: CallSite, caller_id: str, type_id: str
    ) -> ResolvedCall | None:
        """``_call_typed_receiver`` for a class: no package tier."""
        local = is_local_definition(self._symbols_by_id[type_id])
        find = self._python_class_method if local else self._declares
        hit = self._located(file_path, find(type_id, call.target_name))
        if hit is None or self._refuses_recursion(hit[1], caller_id, call):
            return None
        return self._body_typed_call(caller_id, hit[1], hit[2], call.line)

    def _module_types_in(self, file_path: str, language: str) -> dict[str, str | None]:
        """``{name: type}`` for the declarations one file makes at module scope.

        A line is at module scope when no function or type encloses it and
        any other symbol enclosing it is the declared name itself (the
        ``const client = …`` it sits in). That keeps an object literal's keys
        and a type alias's members out.
        """
        types = self._module_types.get(file_path)
        if types is not None:
            return types
        parsed = self._parsed_files.get(file_path)
        symbols = parsed.symbols if parsed else ()
        blocked = merge_spans(
            (s.start_line, s.end_line)
            for s in symbols
            if s.kind in _FUNCTION_KINDS or s.kind in _TYPE_KINDS
        )
        owners: dict[int, str] = {}
        for s in symbols:
            if s.kind not in _FUNCTION_KINDS and s.kind not in _TYPE_KINDS:
                for line in range(s.start_line, s.end_line + 1):
                    owners[line] = s.name

        def at_module_scope(line: int, name: str) -> bool:
            return not in_spans(blocked, line) and owners.get(line, name) == name

        types = bound_types(
            (
                d
                for d in self._declarations_for(file_path, language)
                if at_module_scope(d.line, d.name)
            ),
            (b for b in self._bindings_for(file_path, language) if at_module_scope(*b)),
            language,
            rebinding_refuses=True,
        )
        _store_capped(self._module_types, file_path, types, _SOURCE_CACHE_FILES)
        return types

    def _field_types_in(
        self,
        file_path: str,
        language: str,
    ) -> dict[str, dict[str, str | None]]:
        """``{class_id: {name: type}}`` for the fields one file's classes declare."""
        # Read in the file's own language: the caller may be Java and the class Kotlin.
        language = self._language_of(file_path) or language
        by_class = self._field_types.get(file_path)
        if by_class is None:
            by_class = self._class_scope_types(
                file_path, self._declarations_for(file_path, language), language
            )
            if language == "csharp":
                self._add_csharp_declared_fields(file_path, by_class)
            _store_capped(self._field_types, file_path, by_class, _SOURCE_CACHE_FILES)
        return by_class

    def _add_csharp_declared_fields(
        self, file_path: str, by_class: dict[str, dict[str, str | None]]
    ) -> None:
        """Read C# property and field types the AST kept, regardless of line layout."""
        parsed = self._parsed_files.get(file_path)
        symbols = parsed.symbols if parsed else ()
        generic_scopes = tuple(
            f"{s.id}::" for s in symbols if s.type_parameter_count and s.kind != "method"
        )
        for symbol in symbols:
            declared = self._csharp_declared_field_type(file_path, symbol, generic_scopes)
            if declared is not None:
                owner, type_name = declared
                record_type(by_class.setdefault(owner, {}), symbol.name, type_name)

    def _csharp_declared_field_type(
        self, file_path: str, symbol: Symbol, generic_scopes: tuple[str, ...]
    ) -> tuple[str, str] | None:
        """The declaring class and usable type of an AST-backed C# field/property."""
        owner = _enclosing_id(symbol.id)
        owner_symbol = self._symbols_by_id.get(owner)
        raw = declared_return_type(symbol.signature or "")
        if symbol.kind != "variable" or raw is None or owner_symbol is None:
            return None
        if owner_symbol.kind not in _TYPE_KINDS or type_qualifier(raw):
            return None
        type_name = normalize_return_type(raw, "csharp")
        if type_name is None or not self._csharp_nominal_field_type(
            file_path, symbol.id, type_name, generic_scopes
        ):
            return None
        return owner, type_name

    def _csharp_nominal_field_type(
        self, file_path: str, symbol_id: str, type_name: str, generic_scopes: tuple[str, ...]
    ) -> bool:
        """A resolvable name, or a proven same-file S/U outside generic scopes."""
        if is_resolvable_type_name(type_name, "csharp"):
            return True
        return (
            len(type_name) == 1
            and type_name.isupper()
            and self._only_type_in(file_path, type_name) is not None
            and not any(symbol_id.startswith(scope) for scope in generic_scopes)
        )

    def _class_scope_types(
        self, file_path: str, declarations: tuple[Declaration, ...], language: str
    ) -> dict[str, dict[str, str | None]]:
        """*declarations* grouped by the class in *file_path* each is a field of."""
        parsed = self._parsed_files.get(file_path)
        return _fields_by_class(declarations, parsed.symbols if parsed else (), language)

    def _bound_names_in(self, file_path: str, caller_id: str, language: str) -> frozenset[str]:
        """Every name the calling body binds, however it was bound."""
        key = (file_path, caller_id)
        names = self._bound_names.get(key)
        if names is None:
            span = self._spans_for(file_path).get(caller_id)
            if span is None:
                names = frozenset()
            else:
                names = names_in_span(self._bindings_for(file_path, language), *span)
            _store_capped(self._bound_names, key, names, _BODY_TYPE_CACHE_ENTRIES)
        return names

    def _call_shadows_for(self, file_path: str, language: str) -> tuple[tuple[int, str], ...]:
        """The bindings that hide a bare call of their name, read off one file."""
        if language in BINDING_LANGUAGES:
            return self._bindings_for(file_path, language)
        return scan_call_shadows(self._text_of(file_path), language)

    def _read_as_jsx(self, file_path: str) -> bool:
        """Whether the parser read the file with a grammar that holds JSX
        (``ParsedFile.grammar_tag``). A file the parser did not read with a grammar is read as
        holding no JSX."""
        parsed = self._parsed_files.get(file_path)
        return parsed is not None and parsed.grammar_tag in JSX_GRAMMARS

    def _bindings_for(self, file_path: str, language: str) -> tuple[tuple[int, str], ...]:
        """Every name one file binds, scanned once however many bodies ask."""
        found = self._bindings.get(file_path)
        if found is None:
            found = scan_bindings(
                self._text_of(file_path), language, jsx=self._read_as_jsx(file_path)
            )
            _store_capped(self._bindings, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _binding_positions_for(
        self, file_path: str, language: str
    ) -> tuple[tuple[int, int, str], ...]:
        """``_bindings_for`` with columns, scanned only for files that ask."""
        found = self._binding_positions.get(file_path)
        if found is None:
            found = scan_binding_positions(
                self._text_of(file_path), language, jsx=self._read_as_jsx(file_path)
            )
            _store_capped(self._binding_positions, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _declarations_for(self, file_path: str, language: str) -> tuple[Declaration, ...]:
        """Every declaration in one file, scanned once however many bodies ask."""
        found = self._declarations.get(file_path)
        if found is None:
            found = scan_declarations(self._text_of(file_path), language)
            _store_capped(self._declarations, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _call_assignments_for(self, file_path: str, language: str) -> tuple[CallAssignment, ...]:
        found = self._call_assignments.get(file_path)
        if found is None:
            found = scan_call_assignments(self._text_of(file_path), language)
            _store_capped(self._call_assignments, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _destructurings_for(self, file_path: str, language: str) -> tuple[Destructuring, ...]:
        found = self._destructurings.get(file_path)
        if found is None:
            found = scan_destructurings(self._text_of(file_path), language)
            _store_capped(self._destructurings, file_path, found, _SOURCE_CACHE_FILES)
        return found

    def _call_sites_for(self, file_path: str) -> dict[tuple[int, str | None, str], CallSite]:
        sites = self._call_sites.get(file_path)
        if sites is None:
            parsed = self._parsed_files.get(file_path)
            sites = {}
            # The first of same-named calls on a line is the outer one, the
            # call an assignment holds: ``x = f(a, f(b))``.
            for c in parsed.calls if parsed else ():
                if c.caller_symbol_id and c.receiver_call is None:
                    sites.setdefault((c.line, c.receiver_name, c.target_name), c)
            _store_capped(self._call_sites, file_path, sites, _SOURCE_CACHE_FILES)
        return sites

    def _spans_for(self, file_path: str) -> dict[str, tuple[int, int]]:
        """``{symbol_id: (start_line, end_line)}`` for one file."""
        spans = self._symbol_spans.get(file_path)
        if spans is None:
            parsed = self._parsed_files.get(file_path)
            held = symbols_by_id(parsed.symbols if parsed else ())
            spans = {sym_id: (s.start_line, s.end_line) for sym_id, s in held.items()}
            _store_capped(self._symbol_spans, file_path, spans, _SOURCE_CACHE_FILES)
        return spans

    def _raw_source(self, file_path: str) -> bytes:
        """One file's bytes as the parser saw them, or empty if it cannot be read."""
        raw = self._raw_sources.get(file_path)
        if raw is not None:
            return raw
        raw = (getattr(self, "_source_map", None) or {}).get(file_path)
        parsed = self._parsed_files.get(file_path)
        if raw is None and parsed is not None:
            try:
                raw = Path(parsed.file_info.abs_path).read_bytes()
            except OSError:
                raw = None
        raw = raw or b""
        _store_capped(self._raw_sources, file_path, raw, _SOURCE_CACHE_FILES)
        return raw

    def _text_of(self, file_path: str) -> str:
        """One file's source, or empty if it cannot be read."""
        text = self._source_text.get(file_path)
        if text is not None:
            return text

        parsed = self._parsed_files.get(file_path)
        text = ""
        if parsed is not None:
            try:
                text = Path(parsed.file_info.abs_path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                text = ""

        _store_capped(self._source_text, file_path, text, _SOURCE_CACHE_FILES)
        return text


def _kotlin_member_applies(type_name: str, call: CallSite) -> bool:
    """Would a member of the builtin *type_name* take this call over an extension?

    An argument of unknown type may fit the member, so it counts as fitting.
    """
    if type_name not in ("Int", "Long") or call.target_name not in _KOTLIN_BITWISE_MEMBERS:
        return False
    # An integer literal also fits a ``Long`` parameter: ``n and 0xff`` is ``Long.and``.
    wanted = _KOTLIN_BITWISE_MEMBERS[call.target_name] or type_name
    fits = {None, wanted, "Int"} if wanted == "Long" else {None, wanted}
    argument = (call.argument_types or (None,))[0]
    return call.argument_count == 1 and argument in fits


def _go_file_sees(caller_file: str, declaring_file: str) -> bool:
    """May Go code in *caller_file* see what *declaring_file* declares?

    Only a ``.go`` file Go builds at all (``_x.go`` and ``.x.go`` are ignored),
    and a test file only from its own directory: no importer's build holds it.
    """
    name = posixpath.basename(declaring_file)
    if not name.endswith(".go") or name.startswith(("_", ".")):
        return False
    return not name.endswith("_test.go") or (
        posixpath.dirname(declaring_file) == posixpath.dirname(caller_file)
    )
