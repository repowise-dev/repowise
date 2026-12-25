"""LanguageSpec for rust (extracted from the registry data table)."""

from ..spec import LanguageSpec

# Primitives plus the prelude names a file may use without importing them.
_PRELUDE_TYPES = frozenset(
    {
        "bool", "char", "str", "u8", "u16", "u32", "u64", "u128", "usize",
        "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64",
        "String", "Vec", "Option", "Result", "Box", "Arc", "Rc",
        "HashMap", "HashSet", "BTreeMap", "BTreeSet", "Cow",
        "Pin", "Future", "Send", "Sync", "Sized", "Copy", "Clone",
        "Debug", "Display", "Default", "Iterator", "IntoIterator",
        "From", "Into", "TryFrom", "TryInto", "AsRef", "AsMut",
        "Fn", "FnMut", "FnOnce", "Drop", "Deref", "DerefMut",
        "Self", "self",
    }
)

SPEC = LanguageSpec(
    tag="rust",
    display_name="Rust",
    file_loops_ordinary=True,
    import_support="full",
    entry_stems=("mod",),
    # Cargo conventions: src/bin/ holds extra binaries; workspace binary
    # crates are conventionally named <project>-cli (typst-cli, …).
    layer_dir_hints=(("src/bin", "CLI"), ("-cli", "CLI")),
    extensions=frozenset({".rs"}),
    grammar_package="tree_sitter_rust",
    scm_file="rust.scm",
    # No `function_item`: it was here only so a function's `where` bounds could
    # be read as heritage, which said the function inherited from the trait.
    heritage_node_types=frozenset({"impl_item", "trait_item", "struct_item", "enum_item"}),
    entry_point_patterns=("main.rs", "lib.rs"),
    manifest_files=("Cargo.toml",),
    lock_files=("Cargo.lock",),
    generated_suffixes=(".generated.rs", ".pb.rs", ".flatbuffers_generated.rs"),
    # ``parser_tests.rs`` beside ``parser.rs``, declared with ``#[cfg(test)] mod``.
    test_camel_suffixes=("_tests",),
    blocked_dirs=("target",),
    builtin_calls=frozenset(
        {
            "println",
            "eprintln",
            "print",
            "eprint",
            "format",
            "format_args",
            "vec",
            "panic",
            "todo",
            "unimplemented",
            "unreachable",
            "assert",
            "assert_eq",
            "assert_ne",
            "debug_assert",
            "debug_assert_eq",
            "debug_assert_ne",
            "cfg",
            "include",
            "include_str",
            "include_bytes",
            "env",
            "option_env",
            "concat",
            "stringify",
            "line",
            "column",
            "file",
            "write",
            "writeln",
        }
    ),
    builtin_parents=frozenset(
        {
            "Error",
            "Display",
            "Debug",
            "Clone",
            "Copy",
            "Default",
            "PartialEq",
            "Eq",
            "PartialOrd",
            "Ord",
            "Hash",
            "Send",
            "Sync",
            "Sized",
            "Unpin",
            "Iterator",
            "IntoIterator",
            "From",
            "Into",
            "TryFrom",
            "TryInto",
            "AsRef",
            "AsMut",
            "Borrow",
            "BorrowMut",
            "Drop",
            "Deref",
            "DerefMut",
            "Add",
            "Sub",
            "Mul",
            "Div",
            "Rem",
            "Neg",
            "Fn",
            "FnMut",
            "FnOnce",
        }
    ),
    # Primitives plus the prelude names a file may use without importing them,
    # so a type reference to one can never point at a file this repo declares.
    # Wider than ``builtin_parents``: that set only has to cover what may sit in
    # an impl clause, this one every position a type may be written in.
    builtin_types=_PRELUDE_TYPES,
    color_hex="#DEA584",
)
