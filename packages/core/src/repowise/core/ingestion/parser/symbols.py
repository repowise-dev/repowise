"""Symbol extraction: one query match to one ``Symbol``, and the parent it belongs to.

Exception: a Python assignment that rebinds a ``def``/``class`` of its name yields
no symbol (see ``_drop_python_rebindings``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace

from tree_sitter import Node

from ..cpp_export_macros import (
    CppExportTypes,
    _cpp_export_macro_parent,
    _cpp_normalize_identifier,
    _CppExportType,
    collect_cpp_export_types,
)
from ..extractors import (
    build_signature,
    extract_go_receiver_type,
    extract_symbol_docstring,
    node_text,
)
from ..extractors.cobol import cobol_condition_parent
from ..extractors.synthetic_symbols import extract_synthetic_symbols
from ..extractors.synthetic_symbols.csharp_extension_blocks import (
    drop_extension_block_symbols,
    rewrite_extension_block_members,
)
from ..extractors.tcl import is_tcl_switch_arm, tcl_proc_namespace
from ..extractors.visibility import py_module_all_names, ts_deferred_export_names
from ..lang_helpers import swift
from ..lang_helpers.luau import (
    LUAU_TABLE_FIELD,
    LuauFileExports,
    collect_luau_file_exports,
    luau_leading_attributes,
    luau_parent_name,
    luau_signature,
    luau_symbol_kind,
    refine_luau_visibility,
)
from ..lang_helpers.pascal import _inherit_pascal_declared_visibility, _pascal_visibility
from ..lang_helpers.python import LOCAL, is_member, lexical_owner
from ..lang_helpers.source_prep import cpp_class_head_macros
from ..lang_helpers.ts_js import handed_out_owner, ts_assignment_owner, ts_assignment_runs_at_load
from ..language_configs import LanguageConfig
from ..languages.perl_packages import (
    is_perl_lexical_sub,
    is_perl_package_sub,
    perl_sub_owner,
)
from ..models import FileInfo, Symbol
from ..nested_identity import split_nested_namesakes
from ..parser_helpers import (
    _build_qualified_name,
    _cpp_member_qualifiers,
    _cpp_template_parameters,
    _csharp_type_parameter_count,
    _dedupe_objc_interface_symbols,
    _dedupe_pascal_interface_symbols,
    _elixir_module_parent,
    _explicit_interface,
    _fsharp_binding_is_nested,
    _fsharp_parent_is_type,
    _fsharp_parent_name,
    _has_callable_ancestor,
    _is_async_node,
    _kotlin_receiver_fields,
    _objc_container_node,
    _objc_container_parent,
    _qualified_cpp_parent,
    _qualified_pascal_parent,
    _ruby_definition_scope,
    _rust_implementing_type,
    _ts_nested_object_method_owner,
    cpp_template_type_name,
    follow_renamed_hosts,
    in_anonymous_class,
    is_anonymous_member,
    scope_segment,
)
from ..symbol_identity import (
    disambiguate_colliding_ids,
    make_symbol_id,
    rust_impl_member_id,
    settle_rust_owners,
    split_generic_types,
    split_python_property_mutators,
    split_type_value_twins,
    symbol_discriminator,
)
from .symbol_rules import (
    _TS_JS_LANGUAGES,
    _attribute_decorators,
    _dart_mixin_parent,
    _declared_modifiers,
    _drop_swift_extensions_of_local_types,
    _is_declaration,
    _is_fsharp_binding,
    _keep_ts_overloads_beside_a_body,
    _language_symbol_name,
    _module_binding_kind,
    _refine_symbol_kind,
    _refine_visibility,
    _symbol_end_line,
    cpp_local_type_member,
)

_node_text = node_text

# Node types whose .scm patterns are anchored at module level, so the
# callable-ancestor filter must not apply to them.
_MODULE_ANCHORED_NODE_TYPES = frozenset({"assignment", "variable_declarator"})
_TS_VALUE_DEFINITIONS = frozenset(
    {"pair", "export_statement", "arrow_function", "function_expression"}
)
#: How TypeScript defines a function that a function around it may hand out.
_TS_FUNCTION_NODES = frozenset(
    {"function_declaration", "generator_function_declaration", "lexical_declaration", "arrow_function",
     "function_expression"}
)  # fmt: skip


def _normalize_newlines(text: str | None) -> str | None:
    """Return *text* with CRLF line endings rewritten as LF.

    The signature and docstring strings are sliced straight out of the file
    bytes, so a repository committed with CRLF — or a Windows checkout with
    ``core.autocrlf=true`` — stores literal ``\r\n`` in them. The same
    symbol then reads differently depending on the checkout's line-ending
    setting, and the extra carriage returns cost tokens on every MCP reply.

    Normalising the source before parsing is not an option: tree-sitter byte
    offsets and line numbers have to keep matching the real file. So it
    happens here, where the stored strings are produced. A lone ``\r`` is
    not a line ending and is left alone.

    *None* passes straight through: the docstring helpers return it when a
    symbol has no docstring, and that absence is information.
    """
    if text is None:
        return None
    return text.replace("\r\n", "\n")


def _match_identity(
    capture_dict: dict,
    config: LanguageConfig,
    language: str,
    src: str,
    cpp_exports: CppExportTypes,
    seen: set[tuple[int, str, int]],
) -> tuple[Node, list[Node], str, _CppExportType | None, int] | None:
    """``(def_node, name_nodes, name, export_type, start_line)`` for a new symbol match.

    None drops the match: no definition or name, a recovery match this file
    does not support, a suppressed export macro, or a duplicate. The
    ``(start_line, name, name offset)`` key is recorded in *seen* here: a decorated or exported
    twin of a definition matches the same name, and a second declaration of the same name on
    the same line (an overload, a constructor beside its class) matches another.
    """
    def_nodes = capture_dict.get("symbol.def", [])
    name_nodes = capture_dict.get("symbol.name", [])
    captured_export_type_nodes = capture_dict.get("symbol.cpp_export_type", [])

    if (
        captured_export_type_nodes
        and captured_export_type_nodes[0].id not in cpp_exports.capture_ids
    ):
        # The query also sees ordinary ``struct Tag variable;`` forms;
        # discard only the unsupported recovery match.
        return None

    if not def_nodes or not name_nodes:
        return None

    def_node = def_nodes[0]
    name = _language_symbol_name(
        language, def_node, config.symbol_name_fn(_node_text(name_nodes[0], src), def_node.type), src
    )
    if name is None:
        return None

    export_type = cpp_exports.defs.get(def_node.id)
    if export_type is not None and name != export_type.name:
        # The ordinary struct/class query sees the same specifier, but
        # tree-sitter calls the export macro its name. Keep only the
        # dedicated match whose name is the outer declarator.
        return None

    if def_node.type == "preproc_def" and (
        _cpp_normalize_identifier(name) in cpp_exports.macro_names
        or def_node.id in cpp_exports.macro_def_ids
    ):
        # Body-form macros are suppressed by name;
        # ambiguous forward declarations suppress only the exact
        # active definition that made recovery safe.
        return None

    start_line = def_node.start_point[0] + 1
    if export_type is not None:
        start_line = export_type.range_node.start_point[0] + 1
    dedup_key = (start_line, name, name_nodes[0].start_byte)
    if dedup_key in seen:
        return None
    seen.add(dedup_key)
    return def_node, name_nodes, name, export_type, start_line


def _parent_type_name(ancestor: Node, src: str) -> str | None:
    """The name a class/impl ancestor gives its members, without type arguments."""
    name_node = ancestor.child_by_field_name("name") or (
        ancestor.child_by_field_name("type")  # Rust impl_item
    )
    if name_node is None:
        return None
    if name_node.type == "template_type":
        return cpp_template_type_name(name_node, src)
    # For Rust impl blocks with generic types (e.g. impl<T> Foo<T>),
    # extract only the base type name, not the full generic signature.
    if name_node.type in ("generic_type", "scoped_type_identifier"):
        inner = name_node.child_by_field_name(
            "type" if name_node.type == "generic_type" else "name"
        )
        if inner and inner.type == "type_identifier":
            name_node = inner
    return _node_text(name_node, src)


def _nesting_parent(def_node: Node, config: LanguageConfig, src: str) -> str | None:
    """The class/impl ancestor naming *def_node*'s parent.

    An anonymous class is a class of its own, so its members gain segments
    below it: ``Gson::FILTER::Filter::check``.
    """
    segments: list[str] = []
    child, ancestor = def_node, def_node.parent
    while ancestor is not None:
        if ancestor.type in config.parent_class_types:
            name = _parent_type_name(ancestor, src)
            if name is not None:
                return "::".join([name, *reversed(segments)])
        else:
            segment = scope_segment(
                ancestor, child, bool(segments), config.anonymous_class_types, src
            )
            if segment is not None:
                segments.append(segment)
        child, ancestor = ancestor, ancestor.parent
    # A Kotlin top-level function's object expression: ``f::Foo``.
    return "::".join(reversed(segments)) or None


def _java_enum_constant(def_node: Node, config: LanguageConfig, src: str) -> str | None:
    """The enum constant whose body declares *def_node*, before any enclosing type.

    An anonymous class is such a type: ``_find_parent`` names its members.
    """
    ancestor = def_node.parent
    while (
        ancestor is not None
        and ancestor.type not in config.parent_class_types
        and ancestor.type not in config.anonymous_class_types
    ):
        if ancestor.type == "enum_constant":
            name = ancestor.child_by_field_name("name")
            return _node_text(name, src) if name else None
        ancestor = ancestor.parent
    return None


def _cpp_exports_for(
    matches: list[dict], language: str, src: str, original_source: bytes
) -> CppExportTypes:
    if language != "cpp":
        return CppExportTypes()
    return collect_cpp_export_types(matches, src, cpp_class_head_macros(original_source))


def _build_symbol_pass(
    matches: list[dict],
    config: LanguageConfig,
    file_info: FileInfo,
    src: str,
    original_source: bytes,
) -> _SymbolPass:
    language = file_info.language
    ts_exports = ts_deferred_export_names(src) if language in _TS_JS_LANGUAGES else None
    py_names = py_module_all_names(src) if language == "python" else None
    luau_exports = collect_luau_file_exports(matches, src) if language == "luau" else None
    return _SymbolPass(
        config,
        file_info,
        src,
        original_source,
        _cpp_exports_for(matches, language, src, original_source),
        ts_exports,
        py_names,
        luau_exports=luau_exports,
    )


def _extract_symbols(
    matches: list[dict],
    config: LanguageConfig,
    file_info: FileInfo,
    src: str,
    original_source: bytes = b"",
) -> list[Symbol]:
    language = file_info.language
    symbols: list[Symbol] = []
    node_types: list[str] = []
    objc_container_kinds: list[str | None] = []
    file = _build_symbol_pass(matches, config, file_info, src, original_source)
    # TS/JS: index of each ``Foo.prototype.m = ...`` / ``Foo.m = ...`` symbol -> ``Foo``.
    assigned_owners: dict[int, str] = {}
    # Rust: the type each trait method is written for, by ``id()`` of its symbol.
    for capture_dict in matches:
        if "symbol.def" not in capture_dict:
            continue
        built = _symbol_from_match(capture_dict, file)
        if built is None:
            continue
        symbol, def_node = built
        if language == "pascal":
            # Per section, which the per-declaration visibility_fn cannot see.
            symbol.visibility = _pascal_visibility(def_node)
        symbols.append(symbol)
        node_types.append(def_node.type)

        if def_node.type == "assignment_expression" and symbol.parent_name is None:
            owner = ts_assignment_owner(def_node, src)
            if owner is not None:
                assigned_owners[len(symbols) - 1] = owner

        if language == "rust" and (written := _rust_implementing_type(def_node)):
            symbol.id = rust_impl_member_id(symbol, written)

        if language == "python" and def_node.type == "assignment":
            for alias_symbol in _python_assignment_alias_symbols(
                symbol, def_node, file_info.path, src
            ):
                symbols.append(alias_symbol)
                node_types.append(def_node.type)

        if language == "objectivec":
            container = _objc_container_node(def_node, config.parent_class_types)
            objc_container_kinds.append(container.type if container else None)

    if language == "pascal":
        _inherit_pascal_declared_visibility(symbols, node_types)
        symbols = _dedupe_pascal_interface_symbols(symbols, node_types)

    if language in _TS_JS_LANGUAGES:
        owner_of = {id(symbols[index]): owner for index, owner in assigned_owners.items()}
        symbols, node_types = _drop_repeated_properties(symbols, node_types)
        # Those dropped moved the ones after them.
        assigned_owners = {
            index: owner_of[id(symbol)]
            for index, symbol in enumerate(symbols)
            if id(symbol) in owner_of
        }
        symbols, node_types = _settle_assigned_functions(
            symbols, node_types, assigned_owners, file_info.path
        )
        symbols = _keep_ts_overloads_beside_a_body(symbols, node_types)

    if language == "swift":
        symbols = _drop_swift_extensions_of_local_types(symbols)

    # A .m file routinely declares its private methods in a class
    # extension and defines them below in the @implementation, which
    # builds each symbol id twice in one file.
    if language == "objectivec":
        symbols = _dedupe_objc_interface_symbols(symbols, node_types, objc_container_kinds)

    return symbols


def _drop_repeated_properties(
    symbols: list[Symbol], node_types: list[str]
) -> tuple[list[Symbol], list[str]]:
    """Drop the functions of objects that share one name and owner.

    Each column of ``const COLUMNS = [{ value: () => ... }, { value: () => ... }]`` is no
    thing a reader can name, and one symbol for all would hold the calls of every one.
    """
    times = Counter(symbol.id for symbol in symbols)
    kept = [
        (symbol, node_type)
        for symbol, node_type in zip(symbols, node_types, strict=True)
        if node_type != "pair" or times[symbol.id] == 1
    ]
    return [symbol for symbol, _ in kept], [node_type for _, node_type in kept]


# What a top-level binding must be to own ``Foo.m = ...``: a class or function,
# or an object held in a const (``const api = {}``; ``api::get`` is how an
# object-literal method of it is named already).
_ASSIGNED_METHOD_OWNER_KINDS = frozenset({"class", "function", "variable", "constant"})


def _settle_assigned_functions(
    symbols: list[Symbol], node_types: list[str], owners: dict[int, str], path: str
) -> tuple[list[Symbol], list[str]]:
    """Give each function assigned to a property its owner and a unique id.

    ``Foo.prototype.m = ...`` / ``Foo.m = ...`` becomes a method of ``Foo`` when
    the file declares ``Foo`` as a top-level symbol: it takes the id a class
    method gets (``path::Foo::m``), so a ``Foo.m()`` call resolves the same
    way. A ``Foo`` the file does not declare (``Array.prototype.m``, a global)
    leaves a top-level function named ``m``. *owners* maps a symbol's index to
    its ``Foo``.

    A property assigned again (a fallback, a polyfill, a class method patched
    after the fact) is one name: an assignment whose id another symbol of the
    file holds already is dropped, and of two assignments the first is kept.
    """
    if "assignment_expression" not in node_types:
        return symbols, node_types
    declared = {
        s.name
        for s, node_type in zip(symbols, node_types, strict=True)
        if s.parent_name is None
        and node_type != "assignment_expression"
        and s.kind in _ASSIGNED_METHOD_OWNER_KINDS
    }
    for index, owner in owners.items():
        if owner not in declared:
            continue
        symbol = symbols[index]
        symbols[index] = replace(
            symbol,
            id=make_symbol_id(path, owner, symbol.name),
            qualified_name=_build_qualified_name(path, owner, symbol.name),
            kind="method",
            parent_name=owner,
        )
    taken = {
        s.id
        for s, node_type in zip(symbols, node_types, strict=True)
        if node_type != "assignment_expression"
    }
    kept_symbols: list[Symbol] = []
    kept_types: list[str] = []
    for symbol, node_type in zip(symbols, node_types, strict=True):
        if node_type == "assignment_expression":
            if symbol.id in taken:
                continue
            taken.add(symbol.id)
        kept_symbols.append(symbol)
        kept_types.append(node_type)
    return kept_symbols, kept_types


@dataclass
class _SymbolPass:
    """Per-file inputs every symbol match of one file is read against."""

    config: LanguageConfig
    file_info: FileInfo
    src: str
    written: bytes
    cpp_exports: CppExportTypes
    ts_deferred_exports: frozenset[str] | None
    py_all_names: frozenset[str] | None
    luau_exports: LuauFileExports | None = None
    # (start_line, name, name offset) of every match kept so far: dedups decorated twins.
    seen: set[tuple[int, str, int]] = field(default_factory=set)


def _modifier_texts(modifiers: list[Node], file: _SymbolPass) -> list[str]:
    if file.file_info.language != "swift" or not file.written:
        return [_node_text(m, file.src) for m in modifiers]
    # An attribute's arguments the grammar cannot read are blanked in the tree.
    ends = (m.next_sibling.start_byte if m.next_sibling else m.end_byte for m in modifiers)
    cut = (file.written[m.start_byte : end] for m, end in zip(modifiers, ends, strict=True))
    return [text.decode("utf-8", errors="replace").strip() for text in cut]


def _symbol_from_match(capture_dict: dict, file: _SymbolPass) -> tuple[Symbol, Node] | None:
    """One query match as a symbol and its definition node, or None to drop it.

    Records the match's ``(start_line, name, name offset)`` in ``file.seen`` once it passes
    the name checks, so a later duplicate is dropped even if this one is.
    """
    config, file_info, src = file.config, file.file_info, file.src
    language = file_info.language
    if not _is_ts_definition(capture_dict, language):
        return None
    identity = _match_identity(capture_dict, config, language, src, file.cpp_exports, file.seen)
    if identity is None:
        return None
    def_node, name_nodes, name, export_type, start_line = identity

    node_type = def_node.type
    # A TS/JS object-literal method inside an anonymous callback is kept,
    # qualified by the binding that owns its object.
    object_owner = (
        _ts_nested_object_method_owner(def_node, src, config.symbol_node_types)
        if language in _TS_JS_LANGUAGES
        else None
    )
    if node_type == "pair" and object_owner is None:
        return None
    function_owner, nested_function = _function_owner(def_node, name, language)
    spanned = _kind_and_end_line(
        def_node, name, export_type, object_owner is not None or function_owner is not None, file
    )
    if spanned is None:
        return None
    kind, end_line = spanned

    parent_name = function_owner or object_owner or _resolve_parent_name(
        def_node,
        config,
        capture_dict.get("symbol.receiver", []),
        name_nodes,
        language,
        src,
        no_export_type=export_type is None,
        export_type_parents=file.cpp_exports.parents,
    )

    modifier_texts = _modifier_texts(capture_dict.get("symbol.modifiers", []), file)
    visibility, is_exported_symbol = _symbol_visibility(
        def_node, (name, parent_name), modifier_texts, file
    )

    # Anonymous Go interface methods have no named owner and are not symbols.
    if node_type == "method_elem" and parent_name is None:
        return None

    # A ``field_declaration`` cannot occur outside a class body, so a
    # missing parent means the class did not parse. Grammar recovery,
    # not a member function.
    if node_type == "function_declarator" and parent_name is None:
        return None

    params_nodes = capture_dict.get("symbol.params", [])
    params_text = _node_text(params_nodes[0], src) if params_nodes else ""
    scope = _id_scope(def_node, parent_name, config, language, src)
    sym_id = (
        make_symbol_id(file_info.path, scope, name) if scope else make_symbol_id(file_info.path, name)
    )
    symbol = Symbol(
        id=sym_id,
        name=name,
        qualified_name=_build_qualified_name(file_info.path, scope, name),
        kind=kind if nested_function else _method_or_kind(kind, parent_name, def_node, language),  # type: ignore[arg-type]
        signature=_normalize_newlines(_symbol_signature(def_node, name, params_text, file)) or "",
        start_line=start_line,
        end_line=end_line,
        docstring=_normalize_newlines(
            extract_symbol_docstring(def_node, src, language)
        ),
        decorators=_symbol_decorators(def_node, modifier_texts, file),
        visibility="private" if function_owner else visibility,  # type: ignore[arg-type]
        is_async=_is_async_node(def_node, src, name),
        language=language,
        parent_name=parent_name,
        is_exported_symbol=is_exported_symbol,
        is_declaration=_is_declaration(def_node, config, language, export_type, src),
        type_parameter_count=(
            _csharp_type_parameter_count(def_node) if language == "csharp" else None
        ),
        template_parameters=_cpp_template_parameters(def_node, src, language),
        explicit_interface=_explicit_interface(def_node, language),
        **_kotlin_receiver_fields(def_node, params_nodes, language, name),
        modifiers=(
            _symbol_declared_modifiers(def_node, file)
            + _cpp_member_qualifiers(def_node, language)
            + ((LOCAL,) if function_owner and (language in _TS_JS_LANGUAGES or not nested_function) else ())
        ),
    )
    return symbol, def_node


def _symbol_visibility(
    def_node: Node,
    names: tuple[str, str | None],
    modifier_texts: list[str],
    file: _SymbolPass,
) -> tuple[str, bool]:
    name, parent_name = names
    lang = file.file_info.language
    if lang == "luau":
        return refine_luau_visibility(def_node, name, parent_name, file.luau_exports)
    return _refine_visibility(
        def_node,
        lang,
        file.config.visibility_fn(name, modifier_texts),
        name,
        file.ts_deferred_exports,
        file.py_all_names,
        file.src,
    )


def _symbol_decorators(
    def_node: Node, modifier_texts: list[str], file: _SymbolPass
) -> list[str]:
    at_mods = [m for m in modifier_texts if m.startswith("@")]
    lang = file.file_info.language
    if lang == "luau":
        return at_mods + luau_leading_attributes(def_node, file.written)
    return at_mods + _attribute_decorators(def_node, lang, file.src)


def _symbol_declared_modifiers(def_node: Node, file: _SymbolPass) -> tuple[str, ...]:
    if file.file_info.language == "luau" and def_node.type == "field":
        return (LUAU_TABLE_FIELD,)
    return _declared_modifiers(def_node, file.config.modifier_node_types, file.src)


def _symbol_signature(def_node: Node, name: str, params_text: str, file: _SymbolPass) -> str:
    """Human-readable signature for *def_node*, reading Luau types from ``file.written``."""
    lang = file.file_info.language
    if lang == "luau":
        sig = luau_signature(def_node, name, file.src, file.written)
        if sig is not None:
            return sig
    return build_signature(
        def_node.type, name, params_text, def_node, file.src, language=lang, written=file.written
    )


def _function_owner(def_node: Node, name: str, language: str) -> tuple[str | None, bool]:
    """The function whose body defines *name*, and whether *name* is a function itself."""
    if language == "python":
        owner = lexical_owner(def_node)
        is_function = def_node.type == "function_definition" and not is_member(def_node)
        return owner, owner is not None and is_function
    if language == "swift" and def_node.type == "function_declaration":
        owner = swift.lexical_owner(def_node)
        return owner, owner is not None
    if def_node.type in _TS_FUNCTION_NODES and language in ("typescript", "javascript"):
        owner = handed_out_owner(def_node, name)
        return owner, owner is not None
    return None, False


def _is_ts_definition(capture_dict: dict, language: str) -> bool:
    """Whether a match of the patterns below is a definition: of other languages that share
    the TypeScript query none is, and a function given to a call only if it is handed out."""
    nodes, names = capture_dict.get("symbol.def"), capture_dict.get("symbol.name")
    if not nodes or not names or nodes[0].type not in _TS_VALUE_DEFINITIONS:
        return True
    if language not in ("typescript", "javascript"):
        return False
    is_argument = nodes[0].type in ("arrow_function", "function_expression")
    return not is_argument or handed_out_owner(nodes[0], names[0].text.decode()) is not None


_LUAU_REFINED_NODES = frozenset({"variable_declaration", "assignment_statement", "field"})
_FIXED_NODE_KINDS = {"export_statement": "function", "pair": "method"}


def _luau_refined_kind(def_node: Node, name: str, file: _SymbolPass) -> str | None:
    return luau_symbol_kind(
        def_node, name, file.luau_exports or LuauFileExports(), file.src
    )


def _post_refine_kind(
    kind: str, def_node: Node, name: str, file: _SymbolPass
) -> str | None:
    fixed = _FIXED_NODE_KINDS.get(def_node.type)
    if fixed is not None:
        return fixed
    if file.file_info.language == "luau" and def_node.type in _LUAU_REFINED_NODES:
        return _luau_refined_kind(def_node, name, file)
    return kind


def _kind_and_end_line(
    def_node: Node,
    name: str,
    export_type: _CppExportType | None,
    has_lexical_owner: bool,
    file: _SymbolPass,
) -> tuple[str, int] | None:
    """``(kind, end_line)`` of a match, or None when it is not a symbol here."""
    config, language, src = file.config, file.file_info.language, file.src
    kind = _symbol_kind(
        def_node,
        config,
        language,
        src,
        file.cpp_exports.container_ids,
        # An anonymous class member is a method of its own class, even
        # inside another method's body; ``_find_parent`` names it. So is a
        # member of a C++ class declared in a function body.
        keep_nested=(
            has_lexical_owner
            or in_anonymous_class(def_node, config.anonymous_class_types)
            or (language == "cpp" and cpp_local_type_member(def_node, config.parent_class_types))
        ),
    )
    if kind is None:
        return None

    end_line = _symbol_end_line(def_node, config, language, export_type)
    if end_line is None:
        return None

    if def_node.type in _MODULE_ANCHORED_NODE_TYPES:
        kind = _module_binding_kind(def_node, name, language, src)
    elif def_node.type == "assignment_expression":
        # ``obj.f = function () {}``: the query matched a function value. One
        # assigned per call (a constructor's ``self.f = ...``) declares nothing.
        kind = "function" if ts_assignment_runs_at_load(def_node) else None
    else:
        kind = _post_refine_kind(kind, def_node, name, file)
    return (kind, end_line) if kind is not None else None


def _method_or_kind(kind: str, parent_name: str | None, def_node: Node, language: str) -> str:
    """Upgrade a function with a parent to a method.

    F#: a nested module is a parent too (for id uniqueness), but it is not a
    type, so a ``let`` inside one stays a function.
    """
    if parent_name and kind == "function" and (
        language != "fsharp" or _fsharp_parent_is_type(def_node)
    ):
        return "method"
    return kind


def _id_scope(
    def_node: Node, parent_name: str | None, config: LanguageConfig, language: str, src: str
) -> str | None:
    """The id scope: the parent, plus a Java enum constant whose body declares the symbol.

    Each constant's override is then its own node while the enum stays its owner.
    """
    constant = _java_enum_constant(def_node, config, src) if language == "java" else None
    return f"{parent_name}::{constant}" if parent_name and constant else parent_name


def _symbol_kind(
    def_node: Node,
    config: LanguageConfig,
    language: str,
    src: str,
    container_ids: frozenset[int],
    *,
    keep_nested: bool = False,
) -> str | None:
    """The symbol kind for *def_node*, or None when it is not a symbol here."""
    node_type = def_node.type
    kind = config.symbol_node_types.get(node_type)
    if kind is None:
        return None

    # A Perl ``my sub`` / ``state sub`` is lexical: no package owns it.
    if language == "perl" and is_perl_lexical_sub(def_node):
        return None

    # Only module-level and class-body members are symbols; the query is
    # recursive, so defs nested in a callable are dropped. Module-anchored
    # node types only match at module level and skip the check, as does a
    # def the caller has placed already (``keep_nested``), a Perl named
    # ``sub``, which is package-global wherever it is declared, and a Tcl
    # ``proc``, which defines a real command when the proc around it runs.
    if language == "tcl" and node_type == "procedure" and is_tcl_switch_arm(def_node):
        return None
    # A Swift ``let`` in an initializer, accessor or closure is a local: none of those is a symbol.
    if language == "swift" and node_type == "property_declaration" and swift.in_body(def_node):
        return None
    if (
        not keep_nested
        and node_type not in _MODULE_ANCHORED_NODE_TYPES
        and not (language == "perl" and is_perl_package_sub(def_node))
        and not (language == "tcl" and node_type == "procedure")
        and not (language == "swift" and swift.is_displaced(def_node))
        and _has_callable_ancestor(def_node, config.symbol_node_types, container_ids)
    ):
        return None

    # F#: a ``let`` nested in another binding has no callable ancestor, so
    # it is checked separately. A ``let`` in a type body is a field and stays.
    if _is_fsharp_binding(language, node_type) and _fsharp_binding_is_nested(def_node):
        return None
    return _refine_symbol_kind(kind, def_node, config, language, src)


def _resolve_parent_name(
    def_node: Node,
    config: LanguageConfig,
    receiver_nodes: list[Node],
    name_nodes: list[Node],
    language: str,
    src: str,
    *,
    no_export_type: bool,
    export_type_parents: dict[int, str],
) -> str | None:
    """The enclosing type or module name, trying each language's own shape."""
    if language == "cpp":
        export_parents = export_type_parents if no_export_type else None
        return _cpp_parent_name(def_node, config, name_nodes, src, export_parents)

    # Ruby ``class Api::UsersController``: the parent is the namespace written
    # in the name, the same path its methods' parent (the whole name) carries.
    if language == "ruby" and name_nodes:
        scope = _ruby_definition_scope(name_nodes[0], src)
        if scope is not None:
            return scope

    parent_name = _find_parent(def_node, config, receiver_nodes, src)
    if parent_name is not None:
        return parent_name

    # Dart mixin_declaration exposes no ``name`` field, so
    # ``_find_parent``'s field lookup misses mixin members.
    if language == "dart":
        return _dart_mixin_parent(def_node, config, src)

    # F#: no type node carries a ``name`` field -- the name hangs off
    # a ``type_name`` child -- so the generic walk finds the ancestor
    # and then reads nothing off it.
    if language == "fsharp":
        return _fsharp_parent_name(def_node, src)

_QUALIFIED_NAME_PARENT_FNS = {
    "c": lambda _d, n, s: _qualified_cpp_parent(n, s),
    "pascal": lambda _d, n, s: _qualified_pascal_parent(n, s),
    "perl": lambda d, n, s: perl_sub_owner(d, _node_text(n, s)),
    "tcl": lambda d, n, s: tcl_proc_namespace(d, _node_text(n, s)),
}


def _name_scoped_parent(
    def_node: Node, name_nodes: list[Node], language: str, src: str
) -> str | None:
    fn = _QUALIFIED_NAME_PARENT_FNS.get(language)
    if fn is not None and name_nodes:
        return fn(def_node, name_nodes[0], src)
    return luau_parent_name(def_node, name_nodes, src) if language == "luau" else None


def _resolve_parent_name(
    def_node: Node,
    config: LanguageConfig,
    receiver_nodes: list[Node],
    name_nodes: list[Node],
    language: str,
    src: str,
    *,
    no_export_type: bool,
    export_type_parents: dict[int, str],
) -> str | None:
    """The enclosing type or module name, trying each language's own shape."""
    if language == "cpp":
        export_parents = export_type_parents if no_export_type else None
        return _cpp_parent_name(def_node, config, name_nodes, src, export_parents)

    # Ruby ``class Api::UsersController``: the parent is the namespace written
    # in the name, the same path its methods' parent (the whole name) carries.
    if language == "ruby" and name_nodes:
        scope = _ruby_definition_scope(name_nodes[0], src)
        if scope is not None:
            return scope

    parent_name = _find_parent(def_node, config, receiver_nodes, src)
    if parent_name is not None:
        return parent_name

    # Dart mixin_declaration exposes no ``name`` field, so
    # ``_find_parent``'s field lookup misses mixin members.
    if language == "dart":
        return _dart_mixin_parent(def_node, config, src)

    # F#: no type node carries a ``name`` field -- the name hangs off
    # a ``type_name`` child -- so the generic walk finds the ancestor
    # and then reads nothing off it.
    if language == "fsharp":
        return _fsharp_parent_name(def_node, src)

    # Elixir: ``defmodule`` is a ``call``; the name is its first argument.
    if language == "elixir":
        return _elixir_module_parent(def_node, src)

    # Objective-C containers name themselves with a bare first identifier.
    if language == "objectivec":
        return _objc_container_parent(def_node, config.parent_class_types, src)

    # COBOL: a level-88 condition name is a value of the item before it.
    if language == "cobol":
        return cobol_condition_parent(def_node)

    return _name_scoped_parent(def_node, name_nodes, language, src)


def _cpp_parent_name(
    def_node: Node,
    config: LanguageConfig,
    name_nodes: list[Node],
    src: str,
    export_type_parents: dict[int, str] | None,
) -> str | None:
    """A C++ symbol's parent, by the first shape that names one.

    A local class's scope, the enclosing class, an export-macro type, or the
    class an out-of-line ``Foo::method`` names.
    """
    parent_name = _cpp_local_parent(def_node, config, src) or _nesting_parent(def_node, config, src)
    if parent_name is None and export_type_parents is not None:
        parent_name = _cpp_export_macro_parent(def_node, export_type_parents)
    if parent_name is None and name_nodes:
        parent_name = _qualified_cpp_parent(name_nodes[0], src)
    return parent_name


def _cpp_local_parent(def_node: Node, config: LanguageConfig, src: str) -> str | None:
    """The parent of a class declared in a function body, or of a member of one.

    It is the function's own id scope followed by every class between it and
    *def_node* (``Plan::Compute::TopoSort``), so a local ``struct bytes`` never
    shares an id with a namespace-scope ``bytes``. None when *def_node* is not
    inside a local class (or is not one).
    Ceiling: overloads of one function share the scope without their
    discriminator, so same-named local classes in two overloads share ids.
    """
    classes: list[str] = []
    child, node = def_node, def_node.parent
    while node is not None:
        if node.type in config.parent_class_types:
            classes.append(_parent_type_name(node, src) or "")
        elif node.type == "function_definition":
            if not classes and def_node.type not in config.parent_class_types:
                return None
            # Only a class in the body is local. One the grammar recovered as
            # a broken function's return type (an unexpanded macro before the
            # next definition) is a namespace-scope class and keeps its own id.
            body = node.child_by_field_name("body")
            if body is None or body.id != child.id:
                return None
            owner = _cpp_function_scope(node, config, src)
            return "::".join([owner, *reversed(classes)]) if owner else None
        child, node = node, node.parent
    return None


def _cpp_function_scope(function: Node, config: LanguageConfig, src: str) -> str | None:
    """``Class::name`` (or ``name``) of a C++ function definition, as its symbol id spells it."""
    declarator = function.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "function_declarator":
        declarator = declarator.child_by_field_name("declarator") or next(
            iter(declarator.named_children), None
        )
    name = declarator.child_by_field_name("declarator") if declarator is not None else None
    while name is not None and name.type == "qualified_identifier":
        name = name.child_by_field_name("name")
    if name is None:
        return None
    owner = _qualified_cpp_parent(name, src) or _nesting_parent(function, config, src)
    return f"{owner}::{_node_text(name, src)}" if owner else _node_text(name, src)


def _go_interface_owner(def_node: Node, src: str) -> str | None:
    """Name of the interface type_spec that directly declares def_node."""
    iface = def_node.parent
    if iface is None or iface.type != "interface_type":
        return None
    spec = iface.parent
    if spec is None or spec.type != "type_spec":
        return None
    name = spec.child_by_field_name("name")
    return _node_text(name, src).strip() if name is not None else None


def _find_parent(
    def_node: Node,
    config: LanguageConfig,
    receiver_nodes: list[Node],
    src: str,
) -> str | None:
    """Determine the parent class/type for a symbol."""
    if config.parent_extraction == "receiver":
        # Go interface methods belong to their named interface declaration.
        if def_node.type == "method_elem":
            return _go_interface_owner(def_node, src)
        # Go: extract type name from receiver parameter list
        if receiver_nodes:
            return extract_go_receiver_type(_node_text(receiver_nodes[0], src))
        return None

    if config.parent_extraction in ("nesting", "impl"):
        return _nesting_parent(def_node, config, src)

    return None  # "none" mode


def _finalize_symbols(
    symbols: list[Symbol], root: Node, src: str, file_info: FileInfo
) -> list[Symbol]:
    """Add generator-emitted symbols and settle colliding ids.

    Runs before calls and references are extracted, so both attribute to
    the final ids.
    """
    lang = file_info.language
    synthetic = extract_synthetic_symbols(root, src, file_info)
    # Classes first, so that overloads and trait impls are settled within one.
    declared = [*symbols, *synthetic]
    if lang == "csharp":
        split_generic_types(declared)
    split_nested_namesakes(declared)
    if synthetic:
        # Keyed with the discriminator too, so a record's synthetic
        # canonical constructor survives beside an explicit overload of
        # another arity. A language without one dedupes on the id alone.
        existing = {(s.id, symbol_discriminator(s)) for s in symbols}
        symbols.extend(s for s in synthetic if (s.id, symbol_discriminator(s)) not in existing)
    if lang == "csharp":
        symbols = rewrite_extension_block_members(symbols, root, src, file_info)
        # The grammar reads a C# 14 extension block as a constructor
        # named ``extension``; its members were added above instead.
        symbols = drop_extension_block_symbols(symbols, root, src)
    if lang == "python":
        symbols = _drop_python_rebindings(symbols)
        split_python_property_mutators(symbols)
    if lang in (*_TS_JS_LANGUAGES, "luau"):
        split_type_value_twins(symbols)
    if lang == "rust":
        # Here and not at extraction: a macro block may hold one of the impls.
        settle_rust_owners(symbols)
    # Anonymous members go last, once the overloads holding them carry
    # their discriminators.
    anonymous = [s for s in symbols if is_anonymous_member(s)]
    disambiguate_colliding_ids([s for s in symbols if not is_anonymous_member(s)], lang)
    follow_renamed_hosts(symbols)
    disambiguate_colliding_ids(anonymous, lang)
    return symbols


_PYTHON_ASSIGNMENT_KINDS = frozenset({"variable", "constant"})


def _drop_python_rebindings(symbols: list[Symbol]) -> list[Symbol]:
    """Drop a module-level assignment that rebinds a ``def`` or ``class`` of its name.

    ``Factory = _add_hash(Factory)`` declares nothing new, yet it shares the
    class's id, so the graph node took the assignment's line and every call to
    ``Factory`` landed there.
    """
    defined = {s.id for s in symbols if s.kind not in _PYTHON_ASSIGNMENT_KINDS}
    return [s for s in symbols if s.kind not in _PYTHON_ASSIGNMENT_KINDS or s.id not in defined]


def _python_name_alias_chain(def_node: Node, src: str) -> tuple[list[str], str | None]:
    """Every bare-identifier target of a Python assignment, and its terminal name.

    ``a = b = c`` nests in tree-sitter-python: the outer assignment's own
    ``right`` field is itself an ``assignment`` node, not a sibling target, so
    walking ``right`` is what reaches ``b`` at all -- the query that captures
    ``@symbol.def`` only ever matches the outermost ``a``. The walk stops, and
    returns ``(targets_so_far, None)``, the moment a target is not a bare
    identifier (tuple unpacking, an attribute target) or the chain bottoms out
    on anything but a bare identifier (a call, a literal, an attribute access)
    -- those are not an alias of a name and must not be treated as one (#2791).

    Returns ``([], None)`` for a plain, non-chained ``x = <non-name>``, since
    there is nothing beyond the one target the caller already has.
    """
    targets: list[str] = []
    node: Node | None = def_node
    while node is not None and node.type == "assignment":
        left = node.child_by_field_name("left")
        if left is None or left.type != "identifier":
            return [], None
        targets.append(_node_text(left, src))
        node = node.child_by_field_name("right")
    if node is None or node.type != "identifier":
        return [], None
    return targets, _node_text(node, src)

def _python_assignment_alias_symbols(
    symbol: Symbol, def_node: Node, file_path: str, src: str
) -> list[Symbol]:
    """Mark *symbol* as an alias in place, and return the chain's other targets.

    ``symbol`` is already built for the outermost target (``s`` in
    ``s = attributes = widget``), the only one the query itself captures. This
    walks the rest of the chain and:

    - sets ``symbol.alias_of`` when the chain bottoms out on a bare name, so
      the call resolver can redirect calls through ``s`` onto ``widget``;
    - returns one freshly built ``Symbol`` per further target (``attributes``
      here), none of which the query ever sees at all today, each carrying
      the same ``alias_of``.

    A target equal to the terminal name (``s = s``) is left as an ordinary,
    non-aliased symbol -- there is no other definition to redirect onto.
    Returns ``[]``, and leaves ``symbol`` untouched, for every shape outside
    this issue's scope: no chain, a non-identifier target, or a right-hand
    side that is not a bare name (#2791).
    """
    targets, terminal = _python_name_alias_chain(def_node, src)
    if terminal is None or not targets:
        return []
    if targets[0] != terminal:
        symbol.alias_of = terminal

    extra: list[Symbol] = []
    for target in targets[1:]:
        extra.append(
            replace(
                symbol,
                id=make_symbol_id(file_path, target, f"alias@{def_node.start_byte}"),
                name=target,
                qualified_name=_build_qualified_name(file_path, None, target),
                alias_of=terminal if target != terminal else None,
            )
        )
    return extra
