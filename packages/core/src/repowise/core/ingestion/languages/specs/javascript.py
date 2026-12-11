"""LanguageSpec for javascript (extracted from the registry data table)."""

from ..spec import LanguageSpec
from ._lockfiles import NODE_LOCK_FILES
from .typescript import BUILTIN_METHODS as _TS_BUILTIN_METHODS
from .typescript import BUILTIN_TYPES as _TS_BUILTIN_TYPES

SPEC = LanguageSpec(
    tag="javascript",
    display_name="JavaScript",
    import_support="full",
    test_infixes=(".test.", ".spec.", ".e2e."),
    # Cypress keeps custom commands and fixture data beside ``cypress/e2e/``.
    test_dir_paths=("cypress/support", "cypress/fixtures"),
    extensions=frozenset({".js", ".jsx", ".mjs", ".cjs"}),
    grammar_package="tree_sitter_javascript",
    scm_file="javascript.scm",
    heritage_node_types=frozenset({"class_declaration"}),
    entry_point_patterns=("index.js", "main.js", "app.js", "server.js"),
    # A bundler's ``entry.js``, as for TypeScript.
    entry_flag_stems=("entry",),
    manifest_files=("package.json",),
    lock_files=NODE_LOCK_FILES,
    generated_suffixes=("_pb.js",),
    shebang_tokens=("node",),
    blocked_dirs=("node_modules", "dist", "build"),
    # JavaScript shares TypeScript's builtin calls
    builtin_calls=frozenset(
        {
            "parseInt",
            "parseFloat",
            "isNaN",
            "isFinite",
            "decodeURI",
            "decodeURIComponent",
            "encodeURI",
            "encodeURIComponent",
            "setTimeout",
            "setInterval",
            "clearTimeout",
            "clearInterval",
            "fetch",
            "require",
            "eval",
            "atob",
            "btoa",
            "JSON",
            "Math",
            "console",
            "Reflect",
            "Proxy",
            "Object",
            "Array",
            "String",
            "Number",
            "Boolean",
            "Date",
            "RegExp",
            "Promise",
            "Set",
            "Map",
            "WeakMap",
            "WeakSet",
            "Symbol",
            "ArrayBuffer",
            "DataView",
            "Uint8Array",
            "Error",
            "TypeError",
            "RangeError",
            "SyntaxError",
            "ReferenceError",
            "Int8Array",
            "Int16Array",
            "Int32Array",
            "Float32Array",
            "Float64Array",
        }
    ),
    builtin_parents=frozenset({"Error", "Object"}),
    # Same TS extractor and type grammar as typescript.py, so the same
    # builtin set applies.
    builtin_types=_TS_BUILTIN_TYPES,
    builtin_methods=_TS_BUILTIN_METHODS,
    color_hex="#F1E05A",
)
