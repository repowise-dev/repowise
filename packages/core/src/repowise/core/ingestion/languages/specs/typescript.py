"""LanguageSpec for typescript (extracted from the registry data table)."""

from ..spec import LanguageSpec
from ._lockfiles import NODE_LOCK_FILES

#: Predeclared / lib.dom / lib.es type names that never resolve to a user-
#: defined symbol in the workspace. Filtering them before the resolver
#: lookup avoids polluting the graph with edges for ubiquitous globals
#: (``string``, ``Promise``, ``Pick``) the dead-code analyzer does not
#: care about. The list intentionally errs on the side of inclusion: a
#: user type colliding with one of these names will fail to resolve via
#: the type-ref path, but cross-file usage still surfaces through the
#: value-import + call path.
#:
#: Exported because javascript shares the TS extractor and needs the same set.
BUILTIN_TYPES: frozenset[str] = frozenset(
    {
        # Primitives + structural
        "string", "number", "boolean", "bigint", "symbol",
        "void", "null", "undefined", "never", "unknown", "any",
        "object", "this", "Object",
        # Built-in containers / wrappers. ``Map`` / ``Set`` / ``WeakMap``
        # / ``WeakSet`` are intentionally **not** listed: they're routinely
        # shadowed by user-defined types (Hono ``interface Set<E>`` /
        # ``interface Get<E>`` is the canonical case) and filtering them
        # at extraction time hides the same-file rescue.
        "Array", "ReadonlyArray", "Promise", "Awaited", "WeakRef",
        "Date", "RegExp", "Error", "TypeError", "RangeError",
        "SyntaxError", "ReferenceError", "EvalError",
        "Function", "CallableFunction", "NewableFunction",
        "ArrayBuffer", "SharedArrayBuffer", "DataView",
        "Int8Array", "Uint8Array", "Uint8ClampedArray",
        "Int16Array", "Uint16Array", "Int32Array", "Uint32Array",
        "Float32Array", "Float64Array", "BigInt64Array", "BigUint64Array",
        "Iterable", "AsyncIterable", "Iterator", "AsyncIterator",
        "IterableIterator", "AsyncIterableIterator",
        "Generator", "AsyncGenerator", "GeneratorFunction",
        "Proxy", "Reflect", "JSON", "Math",
        # Utility types
        "Record", "Partial", "Required", "Readonly",
        "Pick", "Omit", "Exclude", "Extract", "NonNullable",
        "Parameters", "ConstructorParameters", "ReturnType",
        "InstanceType", "ThisType", "ThisParameterType", "OmitThisParameter",
        "Uppercase", "Lowercase", "Capitalize", "Uncapitalize",
        # Common DOM / Node globals that show up everywhere as parameter
        # types — listing here is a perf optimisation, not correctness.
        "URL", "URLSearchParams", "Request", "Response", "Headers",
        "Blob", "File", "FormData", "FileReader",
        "AbortController", "AbortSignal", "AbortError",
        "EventTarget", "Event", "CustomEvent", "MessageEvent",
        "Element", "HTMLElement", "Node", "Document", "Window",
        "Buffer", "NodeJS",
    }
)

#: Methods the ECMAScript built-in prototypes declare (Array, String, Object,
#: Map, Set, Promise, Function, Number, RegExp). A call the receiver tiers
#: could not type (``rows.map(f)``, ``res.then(g)``) is a call on one of these
#: far more often than on the one repo method that shares the name, so the
#: bare-name tiers do not answer them (``LanguageSpec.builtin_methods``).
#: Exported because every JS-family spec (javascript, svelte, vue, astro)
#: reads the same set.
BUILTIN_METHODS: frozenset[str] = frozenset(
    {
        # Array.prototype
        "at", "concat", "copyWithin", "entries", "every", "fill", "filter",
        "find", "findIndex", "findLast", "findLastIndex", "flat", "flatMap",
        "forEach", "includes", "indexOf", "join", "keys", "lastIndexOf", "map",
        "pop", "push", "reduce", "reduceRight", "reverse", "shift", "slice",
        "some", "sort", "splice", "toReversed", "toSorted", "toSpliced",
        "unshift", "values", "with",
        # String.prototype
        "charAt", "charCodeAt", "codePointAt", "endsWith", "isWellFormed",
        "localeCompare", "match", "matchAll", "normalize", "padEnd", "padStart",
        "repeat", "replace", "replaceAll", "search", "split", "startsWith",
        "substr", "substring", "toLocaleLowerCase", "toLocaleUpperCase",
        "toLowerCase", "toUpperCase", "toWellFormed", "trim", "trimEnd",
        "trimLeft", "trimRight", "trimStart",
        # Object.prototype
        "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable",
        "toLocaleString", "toString", "valueOf",
        # Map.prototype and Set.prototype
        "add", "clear", "delete", "get", "has", "set", "difference",
        "intersection", "isDisjointFrom", "isSubsetOf", "isSupersetOf",
        "symmetricDifference", "union",
        # Promise.prototype
        "then", "catch", "finally",
        # Function.prototype, Number.prototype, RegExp.prototype
        "apply", "bind", "call", "toExponential", "toFixed", "toPrecision",
        "exec", "test",
    }
)

SPEC = LanguageSpec(
    tag="typescript",
    display_name="TypeScript",
    import_support="full",
    # ``.test-d.`` is the type-test convention tsd and vitest's typecheck mode
    # collect (``index.test-d.ts``): assertions on types, run by the test runner.
    # ``.suite.`` holds ``describe`` blocks a ``.test.ts`` file registers.
    # Infixes apply to every source extension, so a benchmark.js
    # ``array.suite.js`` reads as test too: accepted, none seen in the corpora.
    # ``.e2e.`` names end-to-end suites and their helpers (``gateway.e2e.ts``).
    test_infixes=(".test.", ".spec.", ".test-d.", ".suite.", ".e2e."),
    extensions=frozenset({".ts", ".tsx", ".mts", ".cts"}),
    grammar_package="tree_sitter_typescript",
    grammar_loader="language_typescript",
    scm_file="typescript.scm",
    heritage_node_types=frozenset(
        {"class_declaration", "abstract_class_declaration", "interface_declaration"}
    ),
    entry_point_patterns=("index.ts", "main.ts", "app.ts", "server.ts"),
    # A bundler's ``entry.ts``: flagged (dead-code exempt) but ranked neutral,
    # since it is as often a module defining ``class Entry`` as a front door.
    entry_flag_stems=("entry",),
    manifest_files=("package.json",),
    lock_files=NODE_LOCK_FILES,
    generated_suffixes=("_pb.ts",),
    shebang_tokens=(),
    blocked_dirs=("node_modules", ".next", "dist", "build"),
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
    builtin_types=BUILTIN_TYPES,
    builtin_methods=BUILTIN_METHODS,
    color_hex="#3178C6",
)
