"""Per-language parser configuration data.

``LanguageConfig`` plus the declarative ``LANGUAGE_CONFIGS`` table that
drives :class:`~repowise.core.ingestion.parser.ASTParser`: the parser holds
behaviour, this module the per-language data. The parser keeps re-exporting both names, so
``from ...parser import LANGUAGE_CONFIGS, LanguageConfig`` still works.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from tree_sitter import Node

from .extractors.cobol import (
    cobol_symbol_end_line,
    normalize_cobol_call_target,
    normalize_cobol_symbol_name,
)
from .extractors.imports import (
    DART_IMPORTS,
    ELIXIR_IMPORTS,
    FSHARP_IMPORTS,
    GENERIC_IMPORTS,
    JVM_IMPORTS,
    PASCAL_IMPORTS,
    PHP_IMPORTS,
    PYTHON_IMPORTS,
    RUST_IMPORTS,
    SCALA_IMPORTS,
    SWIFT_IMPORTS,
    TS_JS_IMPORTS,
    ImportExtractor,
)
from .extractors.tcl import tcl_call_name, tcl_leaf_name
from .extractors.visibility import (
    apex_visibility,
    csharp_visibility,
    dart_visibility,
    elixir_visibility,
    go_visibility,
    java_visibility,
    kotlin_visibility,
    php_visibility,
    public_by_default,
    py_visibility,
    rust_visibility,
    scala_visibility,
    swift_visibility,
    ts_visibility,
    vbnet_visibility,
)
from .languages.perl_packages import perl_sub_name


def _identity_name(name: str, _node_type: str) -> str:
    return name


@dataclass
class LanguageConfig:
    """Per-language metadata used by ASTParser.

    The ASTParser itself contains no language-specific if/elif logic.
    All branching happens through these configs and the .scm query files.
    """

    # Maps tree-sitter node type → our canonical SymbolKind string
    symbol_node_types: dict[str, str]

    # tree-sitter node types that carry import information (descriptive metadata; not read at runtime)
    import_node_types: list[str]

    # tree-sitter node types that export symbols (descriptive metadata; not read at runtime)
    export_node_types: list[str]

    # (name: str, modifier_texts: list[str]) → "public" | "private" | ...
    visibility_fn: Callable[[str, list[str]], str]

    # How to determine a method's parent class:
    #   "nesting"  — walk up AST; parent class types in parent_class_types
    #   "receiver" — extract from @symbol.receiver capture (Go)
    #   "impl"     — look for impl_item ancestor (Rust)
    #   "none"     — no parent tracking
    parent_extraction: str = "nesting"

    # Node types that indicate a class context (used with "nesting" mode)
    parent_class_types: frozenset[str] = field(default_factory=frozenset)

    # Anonymous class expressions (Java ``new Foo() {..}``, Kotlin ``object : Foo {..}``)
    # whose members are symbols named under the declaration holding them.
    anonymous_class_types: frozenset[str] = field(default_factory=frozenset)

    # Node types whose symbols are bodiless declarations. C/C++ headers declare
    # what a .cpp defines, so both sides land as same-named symbols; this is
    # what tells them apart downstream (see ``Symbol.is_declaration``).
    declaration_node_types: frozenset[str] = field(default_factory=frozenset)

    # Optional syntax-level normalization hooks. Most grammars capture a bare
    # identifier and use the defaults. Languages whose grammar exposes a full
    # header or quoted static target can normalize without branching in the
    # parser.
    symbol_name_fn: Callable[[str, str], str] = _identity_name
    call_target_name_fn: Callable[[str, str], str] = _identity_name
    symbol_end_line_fn: Callable[[Node, int], int] | None = None

    # Call-site node types that name a symbol without invoking it. Rust's
    # ``foo!(..)`` expands a ``macro_rules! foo``; which symbol the name means
    # is the same question a call asks, so these still run the call tiers, but
    # the edge they produce is ``references`` rather than ``calls``.
    reference_call_node_types: frozenset[str] = field(default_factory=frozenset)

    # Call-site node types that represent object construction syntax (e.g. C#
    # ``new Foo()``: ``object_creation_expression``). Recorded on ``CallSite``
    # so bare-name resolution does not bind it to a same-named member method.
    construction_call_node_types: frozenset[str] = field(default_factory=frozenset)

    # Children of a declaration that hold its keyword modifiers (C#
    # ``modifier``, Kotlin ``modifiers``), read into ``Symbol.modifiers``.
    modifier_node_types: frozenset[str] = field(default_factory=frozenset)

    # How this language's import matches become ``Import`` records; see
    # ``extractors.imports``.
    import_extractor: ImportExtractor = GENERIC_IMPORTS


LANGUAGE_CONFIGS: dict[str, LanguageConfig] = {
    "python": LanguageConfig(
        import_extractor=PYTHON_IMPORTS,
        symbol_node_types={
            "function_definition": "function",
            "class_definition": "class",
            # Module-level assignments (the .scm pattern is module-anchored).
            # Refined in the parser: SCREAMING_CASE → constant, else variable.
            "assignment": "constant",
        },
        import_node_types=["import_statement", "import_from_statement"],
        export_node_types=[],
        visibility_fn=py_visibility,
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_definition"}),
    ),
    "typescript": LanguageConfig(
        import_extractor=TS_JS_IMPORTS,
        symbol_node_types={
            "function_declaration": "function",
            "generator_function_declaration": "function",
            "arrow_function": "function",
            "class_declaration": "class",
            "abstract_class_declaration": "class",
            "interface_declaration": "interface",
            "type_alias_declaration": "type_alias",
            "enum_declaration": "enum",
            "method_definition": "method",
            # Class properties holding a function (``static create = (...) => {}``,
            # ``handler = function () {}``). The .scm pattern gates on the value
            # being an arrow_function / function_expression, so no plain data
            # property (``count = 0``) ever reaches this mapping; a class member
            # is a member, so the kind is "method".
            "public_field_definition": "method",
            "lexical_declaration": "function",  # const foo = () => {}
            # Top-level const/let with a literal value (the .scm pattern is
            # program-anchored). Refined in the parser like Python assignments.
            "variable_declarator": "constant",
            # ``obj.f = function () {}`` (the .scm pattern gates on a function
            # value). A value kind here, like the declarator above, so an
            # assignment never reads as a callable that hides the definitions
            # nested under it; the parser sets the kind.
            "assignment_expression": "constant",
            # A function in an object, and ``export default () => {}``: value kinds for
            # the same reason.
            "pair": "constant",
            "export_statement": "constant",
            # Overload signatures (the .scm keeps method ones to class bodies).
            "function_signature": "function",
            "method_signature": "method",
        },
        import_node_types=["import_statement"],
        export_node_types=["export_statement"],
        visibility_fn=ts_visibility,
        modifier_node_types=frozenset({"override_modifier"}),
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_declaration", "abstract_class_declaration"}),
        declaration_node_types=frozenset({"function_signature", "method_signature"}),
    ),
    "javascript": LanguageConfig(
        import_extractor=TS_JS_IMPORTS,
        symbol_node_types={
            "function_declaration": "function",
            "generator_function_declaration": "function",
            "arrow_function": "function",
            "class_declaration": "class",
            "method_definition": "method",
            "lexical_declaration": "function",
            "variable_declarator": "constant",
            "assignment_expression": "constant",  # see typescript
            "pair": "constant",
            "export_statement": "constant",
        },
        import_node_types=["import_statement"],
        export_node_types=["export_statement"],
        visibility_fn=public_by_default,
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_declaration"}),
    ),
    "go": LanguageConfig(
        symbol_node_types={
            "function_declaration": "function",
            "func_literal": "function",  # Its locals stay local even in a package initializer.
            "method_declaration": "method",
            "method_elem": "method",  # interface method spec; bodiless
            "type_spec": "struct",  # refined in post-processing
            "type_alias": "type_alias",  # type Old = int
            "const_spec": "variable",  # const MaxRetries = 3
            "var_spec": "variable",  # var ErrNotFound = errors.New(...)
        },
        import_node_types=["import_declaration"],
        export_node_types=[],
        visibility_fn=go_visibility,
        parent_extraction="receiver",
        parent_class_types=frozenset(),
        # An interface method spec promises a body it does not carry; keep it
        # out of the definition indexes, as Rust trait signatures are.
        declaration_node_types=frozenset({"method_elem"}),
    ),
    "rust": LanguageConfig(
        import_extractor=RUST_IMPORTS,
        symbol_node_types={
            "function_item": "function",
            "function_signature_item": "function",
            "struct_item": "struct",
            "enum_item": "enum",
            "trait_item": "trait",
            "impl_item": "impl",
            "const_item": "constant",
            "type_item": "type_alias",
            "mod_item": "module",
            "macro_definition": "function",
            "static_item": "constant",
            "enum_variant": "variable",
            "field_declaration": "property",
            "union_item": "struct",
        },
        import_node_types=["use_declaration"],
        export_node_types=[],
        visibility_fn=rust_visibility,
        parent_extraction="impl",
        # ``trait_item`` parents a trait's own defaulted methods. Without it the
        # ancestor walk runs past the trait to the enclosing ``mod``, or off the
        # top of the file, and the method is emitted parentless -- which also
        # keeps its kind at ``function``, since that upgrade is gated on having
        # a parent.
        parent_class_types=frozenset({"impl_item", "mod_item", "trait_item"}),
        # A bodiless ``fn foo();`` is a declaration in the same sense a C
        # prototype is: it promises a body it does not carry. Unmarked it reads
        # as a definition, which puts a trait's method names into the global
        # bare-name index that call resolution consults for unqualified calls.
        declaration_node_types=frozenset({"function_signature_item"}),
        reference_call_node_types=frozenset({"macro_invocation"}),
    ),
    "java": LanguageConfig(
        import_extractor=JVM_IMPORTS,
        symbol_node_types={
            "class_declaration": "class",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            "record_declaration": "class",  # Java 16+ records
            # ``@interface Ann { String value(); }``: ``ann.value()`` calls an element.
            "annotation_type_declaration": "interface",
            "annotation_type_element_declaration": "method",
            "method_declaration": "method",
            "constructor_declaration": "function",
        },
        import_node_types=["import_declaration"],
        export_node_types=[],
        visibility_fn=java_visibility,
        modifier_node_types=frozenset({"modifiers"}),
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {
                "class_declaration",
                "interface_declaration",
                "enum_declaration",
                "record_declaration",
                "annotation_type_declaration",
            }
        ),
        anonymous_class_types=frozenset({"object_creation_expression"}),
    ),
    "cpp": LanguageConfig(
        symbol_node_types={
            "function_definition": "function",
            "class_specifier": "class",
            "struct_specifier": "struct",
            "enum_specifier": "enum",
            "namespace_definition": "module",
            "template_declaration": "class",  # template<> class/struct/function
            "type_definition": "struct",  # typedef struct { ... } Name;
            "preproc_def": "variable",  # #define MACRO value
            "preproc_function_def": "function",  # #define MACRO(x) ...
            "declaration": "function",  # forward declarations + dtor decls
            # In-class member-function declaration; cpp.scm anchors these on
            # the declarator, not the enclosing ``field_declaration``.
            "function_declarator": "function",
            "alias_declaration": "type_alias",  # using X = Y;
        },
        import_node_types=["preproc_include"],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_specifier", "struct_specifier"}),
        declaration_node_types=frozenset({"declaration", "function_declarator"}),
        construction_call_node_types=frozenset(
            {"new_expression", "compound_literal_expression", "init_declarator"}
        ),
    ),
    "c": LanguageConfig(
        symbol_node_types={
            "function_definition": "function",
            "struct_specifier": "struct",
            "enum_specifier": "enum",
            "type_definition": "struct",  # typedef struct { ... } Name;
            "preproc_def": "variable",  # #define MACRO value
            "preproc_function_def": "function",  # #define MACRO(x) ...
            "declaration": "function",  # forward declarations
        },
        import_node_types=["preproc_include"],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
        declaration_node_types=frozenset({"declaration"}),
    ),
    "kotlin": LanguageConfig(
        import_extractor=JVM_IMPORTS,
        symbol_node_types={
            "function_declaration": "function",
            "class_declaration": "class",
            "object_declaration": "class",
            "type_alias": "type_alias",
            "property_declaration": "variable",
            # Named after its class by the query, like a Java constructor.
            "secondary_constructor": "method",
        },
        import_node_types=["import"],
        export_node_types=[],
        visibility_fn=kotlin_visibility,
        modifier_node_types=frozenset({"modifiers"}),
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_declaration", "object_declaration"}),
        anonymous_class_types=frozenset({"object_literal"}),
    ),
    "ruby": LanguageConfig(
        symbol_node_types={
            "method": "function",
            "singleton_method": "function",
            "class": "class",
            "module": "module",
            "assignment": "constant",
        },
        import_node_types=["call"],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="nesting",
        parent_class_types=frozenset({"class", "module"}),
    ),
    "csharp": LanguageConfig(
        symbol_node_types={
            "class_declaration": "class",
            "interface_declaration": "interface",
            "struct_declaration": "struct",
            "enum_declaration": "enum",
            "enum_member_declaration": "variable",
            "method_declaration": "method",
            "constructor_declaration": "function",
            "property_declaration": "variable",
            "field_declaration": "variable",
            "record_declaration": "class",
            "delegate_declaration": "function",
            "event_declaration": "variable",
            "event_field_declaration": "variable",
            "namespace_declaration": "module",
            "file_scoped_namespace_declaration": "module",
        },
        import_node_types=["using_directive", "global_using_directive"],
        export_node_types=[],
        visibility_fn=csharp_visibility,
        modifier_node_types=frozenset({"modifier"}),
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {
                "class_declaration",
                "interface_declaration",
                "struct_declaration",
                "enum_declaration",
                "record_declaration",
                "namespace_declaration",
                "file_scoped_namespace_declaration",
            }
        ),
        construction_call_node_types=frozenset({"object_creation_expression"}),
    ),
    "vbnet": LanguageConfig(
        symbol_node_types={
            "class_block": "class",
            "interface_block": "interface",
            "module_block": "class",
            "structure_block": "struct",
            "enum_block": "enum",
            "method_declaration": "function",
            "property_declaration": "variable",
            "event_declaration": "variable",
            "field_declaration": "variable",
            "namespace_block": "module",
        },
        import_node_types=["imports_statement"],
        export_node_types=[],
        visibility_fn=vbnet_visibility,
        modifier_node_types=frozenset({"modifiers"}),
        construction_call_node_types=frozenset({"new_expression"}),
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {
                "class_block",
                "interface_block",
                "module_block",
                "structure_block",
                "enum_block",
                "namespace_block",
            }
        ),
    ),
    # Apex reads Java's node names; there are no imports to extract.
    "apex": LanguageConfig(
        symbol_node_types={
            "class_declaration": "class",
            "interface_declaration": "interface",
            "enum_declaration": "enum",
            # A trigger is one body the platform runs on DML events.
            "trigger_declaration": "function",
            "method_declaration": "method",
            "constructor_declaration": "function",
            # Only a field with an accessor list is captured (a property).
            "field_declaration": "variable",
        },
        import_node_types=[],
        export_node_types=[],
        visibility_fn=apex_visibility,
        # ``global``, ``webservice``, ``testmethod``, ...; annotations stay decorators.
        modifier_node_types=frozenset({"modifiers"}),
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {"class_declaration", "interface_declaration", "enum_declaration"}
        ),
    ),
    "swift": LanguageConfig(
        import_extractor=SWIFT_IMPORTS,
        symbol_node_types={
            "class_declaration": "class",
            "protocol_declaration": "interface",
            "function_declaration": "function",
            "protocol_function_declaration": "function",
            "property_declaration": "variable",
            "subscript_declaration": "method",
        },
        import_node_types=["import_declaration"],
        export_node_types=[],
        visibility_fn=swift_visibility,
        modifier_node_types=frozenset({"modifiers"}),
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_declaration", "protocol_declaration"}),
    ),
    "dart": LanguageConfig(
        import_extractor=DART_IMPORTS,
        symbol_node_types={
            "class_definition": "class",
            "mixin_declaration": "class",
            "enum_declaration": "enum",
            "extension_declaration": "class",
            "function_signature": "function",
            "constructor_signature": "function",
            "factory_constructor_signature": "function",
            "constant_constructor_signature": "function",
            "getter_signature": "function",
            "setter_signature": "function",
            "type_alias": "type_alias",
        },
        import_node_types=[
            "import_specification",
            "library_export",
            "part_directive",
            "part_of_directive",
        ],
        export_node_types=[],
        visibility_fn=dart_visibility,
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {
                "class_definition",
                "mixin_declaration",
                "extension_declaration",
                "enum_declaration",
            }
        ),
    ),
    "scala": LanguageConfig(
        import_extractor=SCALA_IMPORTS,
        symbol_node_types={
            "class_definition": "class",
            "trait_definition": "trait",
            "object_definition": "class",
            "function_definition": "function",
            "function_declaration": "function",
            "val_definition": "variable",
            "var_definition": "variable",
            "enum_definition": "enum",
            "given_definition": "variable",
        },
        import_node_types=["import_declaration"],
        export_node_types=[],
        visibility_fn=scala_visibility,
        modifier_node_types=frozenset({"modifiers"}),
        parent_extraction="nesting",
        parent_class_types=frozenset({"class_definition", "trait_definition", "object_definition"}),
    ),
    "php": LanguageConfig(
        import_extractor=PHP_IMPORTS,
        symbol_node_types={
            "class_declaration": "class",
            "interface_declaration": "interface",
            "trait_declaration": "trait",
            "enum_declaration": "enum",
            "method_declaration": "method",
            "function_definition": "function",
            "const_declaration": "constant",
            "property_declaration": "variable",
        },
        import_node_types=["namespace_use_declaration"],
        export_node_types=[],
        visibility_fn=php_visibility,
        parent_extraction="nesting",
        parent_class_types=frozenset(
            {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
        ),
    ),
    "elixir": LanguageConfig(
        import_extractor=ELIXIR_IMPORTS,
        symbol_node_types={
            # Elixir's one node kind for every definition. "module" is a
            # placeholder, refined per keyword in refine_elixir_call_kind --
            # but it must stay a NON-callable kind: a `def` sits inside its
            # `defmodule`'s do_block, so a callable mapping here would make
            # _has_callable_ancestor drop every function in every module.
            "call": "module",
        },
        import_node_types=["call"],
        export_node_types=[],  # every public function is exported; no syntax
        # `defp` / `defmacrop` / `defguardp` are private; elixir.scm captures
        # the defining keyword as @symbol.modifiers so this can read it.
        visibility_fn=elixir_visibility,
        parent_extraction="nesting",
        # Deliberately empty. The generic nesting walk reads a `name` field,
        # which an Elixir `call` does not have; the module name lives in the
        # call's first argument, so parent detection runs through
        # _elixir_module_parent instead.
        parent_class_types=frozenset(),
    ),
    "fsharp": LanguageConfig(
        import_extractor=FSHARP_IMPORTS,
        symbol_node_types={
            # `module Foo.Bar` / `namespace Foo.Bar` head the file;
            # `module X =` nests inside one.
            "named_module": "module",
            "namespace": "module",
            "module_defn": "module",
            # The captured node is the binding's left-hand side, not the
            # enclosing function_or_value_defn: that one node holds every
            # clause of a `let rec f ... and g ...` group, so capturing it
            # would give every clause the same span. the parser extends each
            # symbol over its own clause and filters the nested ones.
            "function_declaration_left": "function",
            "value_declaration_left": "variable",
            # A record is a named product of fields, the same concept Go and
            # Rust spell "struct". A discriminated union is a sum type, which
            # is what "enum" means everywhere else in this table -- a
            # single-case union written `type Alias = string` parses as one
            # too, and reads as an enum; the grammar offers nothing to tell
            # the abbreviation from the union.
            "record_type_defn": "struct",
            "union_type_defn": "enum",
            "enum_type_defn": "enum",
            "delegate_type_defn": "type_alias",
            "type_abbrev_defn": "type_alias",
            # Classes, structs and interfaces share this node; refined by
            # refine_fsharp_type_kind.
            "anon_type_defn": "class",
            "exception_definition": "class",
            "member_defn": "method",
        },
        import_node_types=["import_decl"],
        export_node_types=[],  # F# has no re-export syntax
        # F# spells assembly scope `internal` the way Kotlin does and has no
        # `protected` binding form, so kotlin_visibility answers both.
        visibility_fn=kotlin_visibility,
        parent_extraction="nesting",
        # Deliberately empty: no F# type node carries a `name` field, so the
        # generic walk in _find_parent would match an ancestor and then read
        # nothing off it. The parent walk is language-gated in the parser --
        # see _fsharp_parent_name.
        parent_class_types=frozenset(),
    ),
    "objectivec": LanguageConfig(
        symbol_node_types={
            # An @interface and its @implementation are two physical nodes in
            # (usually) two files, the same way a C declaration and its
            # definition are: both become symbols, the @interface one marked
            # is_declaration. Within one file they collapse -- see
            # _dedupe_objc_interface_symbols.
            "class_interface": "class",
            "class_implementation": "class",
            "protocol_declaration": "interface",
            "method_declaration": "method",
            "method_definition": "method",
            # Matches C#'s and Pascal's choice for the same concept: a field
            # and a callable value share "variable" everywhere except Rust.
            "property_declaration": "variable",
            # Plain C inside a .m file, mapped the way c/cpp map it.
            "function_definition": "function",
            "declaration": "function",
            "preproc_def": "variable",
            "preproc_function_def": "function",
            "enum_specifier": "enum",
            "struct_specifier": "struct",
            "type_definition": "struct",
        },
        import_node_types=["preproc_include"],
        export_node_types=[],  # no re-export syntax; the header is the export
        # Objective-C has no method access modifiers. @private/@protected on
        # instance variables is the only visibility syntax and no ivars are
        # captured, so the placeholder C/C++/Pascal use is honest here.
        visibility_fn=public_by_default,
        parent_extraction="nesting",
        # A method_declaration is a direct child of its class_interface and
        # a method_definition of its class_implementation, so the ancestor
        # walk needs no per-language dig -- unlike C++ and Pascal, where a
        # definition sits outside the class body. Reading the ancestor's name
        # does: these nodes carry it as a bare first identifier child and not
        # in a `name` field, so _objc_container_parent supplies it.
        parent_class_types=frozenset(
            {"class_interface", "class_implementation", "protocol_declaration"}
        ),
        # A @protocol is not a declaration of anything defined elsewhere:
        # nothing ever implements it under its own name.
        declaration_node_types=frozenset(
            {"class_interface", "method_declaration", "declaration"}
        ),
    ),
    "pascal": LanguageConfig(
        import_extractor=PASCAL_IMPORTS,
        symbol_node_types={
            # declType wraps class/record/interface/helper/enum/set/array/alias
            # in one node shape (see spec docstring) -- "class" is the closest
            # single bucket, same tradeoff Go makes for `type_spec`: "struct".
            # A real kind refinement (peek at the `type` field to distinguish
            # class/struct/interface/enum) would need a hook the parser doesn't
            # currently expose per-language the way it does for Go/Kotlin --
            # flagged as a follow-up, not attempted here.
            "declType": "class",
            "declProc": "function",  # signature only (interface decl / forward decl)
            "defProc": "function",  # full definition with body
            # Matches C#'s choice for the same concept (property_declaration ->
            # "variable"). Rust is the one language that keeps fields under a
            # distinct "property" kind; everywhere else a field and a callable
            # value share "variable", which is what stops the call resolver's
            # non-callable refusal from extending beyond Rust.
            "declProp": "variable",
        },
        import_node_types=["declUses"],
        export_node_types=[],  # Pascal has no explicit re-export syntax
        # No pascal_visibility exists yet. Pascal visibility is per-*section*
        # (`strict private`/`protected`/`public`/`published` governs every
        # declaration until the next section keyword, i.e. extractors/
        # visibility.py's per-declaration-modifier shape doesn't fit Pascal
        # without a declSection sibling-walk). public_by_default is the same
        # placeholder C/C++/JS/Ruby/Luau/Shell already use for real, not a
        # Pascal-specific hack -- but it is a placeholder, not a real answer.
        visibility_fn=public_by_default,
        parent_extraction="nesting",
        # NOT {"declClass", "declIntf", "declHelper"} -- see the spec docstring.
        # parser.symbols._find_parent walks ancestors checking `ancestor.type in
        # parent_class_types` then reads `ancestor.child_by_field_name("name")`;
        # only declType carries a name field, so pointing this at the inner
        # class/interface/helper node would silently return no parent for every
        # method (found by tracing _find_parent's actual implementation, not
        # guessed).
        parent_class_types=frozenset({"declType"}),
    ),
    "cobol": LanguageConfig(
        symbol_node_types={
            "program_definition": "module",
            # PROGRAM-ID without its terminal period is recovered as ERROR;
            # cobol.scm predicates the capture to that header only.
            "ERROR": "module",
            "section_header": "function",
            "paragraph_header": "function",
            "data_description": "variable",
        },
        # COPY is masked before parsing; parse_file reads it from the source.
        import_node_types=[],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
        symbol_name_fn=normalize_cobol_symbol_name,
        call_target_name_fn=normalize_cobol_call_target,
        symbol_end_line_fn=cobol_symbol_end_line,
    ),
    "gdscript": LanguageConfig(
        symbol_node_types={
            # `class_name Foo` names the script-level class. The node spans
            # only that statement, not the whole file -- GDScript has no
            # syntactic node for "the implicit outer class", so there is
            # nothing wider to point at.
            "class_name_statement": "class",
            "class_definition": "class",  # inner `class Foo:` blocks
            "function_definition": "function",
            "constructor_definition": "function",  # `func _init(...)`
            "variable_statement": "variable",
            "export_variable_statement": "variable",  # GDScript 3 `export var`
            "onready_variable_statement": "variable",  # GDScript 3 `onready var`
            "const_statement": "constant",
            "enum_definition": "enum",
            # Members of both named and anonymous enums. An anonymous
            # `enum {IDLE, RUNNING}` has no enum symbol at all, so without
            # this its members would vanish entirely.
            "enumerator": "constant",
            # No "signal"/"event" member in the SymbolKind literal. "variable"
            # is the same bucket Pascal's `declProp` and C#'s
            # `property_declaration` land in -- a declared member that is not
            # a callable of this class.
            "signal_statement": "variable",
        },
        # `preload(...)`/`load(...)` are ordinary calls; see queries/gdscript.scm.
        import_node_types=["call", "extends_statement"],
        export_node_types=[],  # GDScript has no re-export syntax
        # GDScript's privacy convention is Python's, leading underscore and
        # all -- including the engine callbacks (`_ready`, `_process`), which
        # genuinely are not meant to be called by other scripts. Reusing
        # py_visibility rather than adding a byte-identical gdscript_visibility.
        visibility_fn=py_visibility,
        parent_extraction="nesting",
        # Only class_definition: `class_name_statement` is a sibling of the
        # members it logically owns, not their ancestor, so a script-level
        # func gets no parent -- which is correct, it belongs to the file.
        parent_class_types=frozenset({"class_definition"}),
        # Tells the script's own class from an inner one.
        modifier_node_types=frozenset({"class_name"}),
    ),
    "luau": LanguageConfig(
        symbol_node_types={
            "function_declaration": "function",
            "type_definition": "type_alias",
            # Non-callable placeholders so nested function fields inside a
            # top-level table constructor are not dropped by the callable
            # ancestor filter; refined in ``luau_symbol_kind``.
            "variable_declaration": "constant",
            "assignment_statement": "constant",
            "field": "function",
        },
        import_node_types=["function_call"],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
    ),
    "shell": LanguageConfig(
        # Both `foo() {}` and `function foo {}` parse as function_definition.
        # Shell has no classes, so no parent tracking.
        symbol_node_types={
            "function_definition": "function",
        },
        import_node_types=["command"],  # `source` / `.` — see queries/shell.scm
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
    ),
    "perl": LanguageConfig(
        # `package Foo;` scopes the subs that follow it as siblings, not
        # children, so the parser reads a sub's package off the tree
        # (`parser/symbols.py`) rather than by nesting.
        symbol_node_types={
            "subroutine_declaration_statement": "function",
            "method_declaration_statement": "method",
        },
        import_node_types=["use_statement", "require_expression"],
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
        symbol_name_fn=perl_sub_name,
    ),
    "tcl": LanguageConfig(
        # `namespace eval` scopes procs by name, not by nesting a class.
        symbol_node_types={"procedure": "function"},
        import_node_types=["command"],  # `source` / `package require`; see queries/tcl.scm
        export_node_types=[],
        visibility_fn=public_by_default,
        parent_extraction="none",
        parent_class_types=frozenset(),
        symbol_name_fn=tcl_leaf_name,
        call_target_name_fn=tcl_call_name,
    ),
}

# An SFC's <script> block IS TypeScript, and sfc_source hands the parser a TS
# buffer, so the TypeScript config applies verbatim. Aliasing rather than
# copying keeps them from drifting apart.
LANGUAGE_CONFIGS["svelte"] = LANGUAGE_CONFIGS["typescript"]
LANGUAGE_CONFIGS["vue"] = LANGUAGE_CONFIGS["typescript"]
LANGUAGE_CONFIGS["astro"] = LANGUAGE_CONFIGS["typescript"]
LANGUAGE_CONFIGS["arkts"] = LANGUAGE_CONFIGS["typescript"]
# Razor projects its C# regions (``@code`` / ``@{ }`` blocks) into a C#
# buffer through the same sfc_source seam, so the C# config applies verbatim.
LANGUAGE_CONFIGS["razor"] = LANGUAGE_CONFIGS["csharp"]
