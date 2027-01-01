"""TypeScript / JavaScript imports: ESM, dynamic ``import()`` and CommonJS ``require``.

Also serves the SFC tags (svelte, vue, astro), whose script blocks parse as TS.
"""

from __future__ import annotations

import posixpath
import re
from functools import lru_cache

from tree_sitter import Node

from ...models import GlobImport, Import
from ..bindings.ts_js import (
    cjs_statement_is_reexport,
    collect_cjs_requires,
    dynamic_import_bindings,
)
from ..helpers import node_text
from ._types import ImportExtractor
from .generic import _generic_import

# CommonJS is read for plain TS/JS files only, not the SFC tags.
_CJS_LANGUAGES = ("javascript", "typescript")
_CJS_STATEMENTS = ("assignment_expression", "call_expression")
_REQUIRE_NAME = re.compile(rb"\brequire\b")
# Made for another path, it would resolve ``./x`` from there.
_NODE_REQUIRE = re.compile(
    rb"(?:\w+\.)?createRequire\(\s*(?:import\.meta\.(?:url|filename)|__filename)\s*,?\s*\)"
)
_NAME_TYPES = ("identifier", "shorthand_property_identifier_pattern")
_PATTERN_TYPES = (
    "object_pattern",
    "array_pattern",
    "pair_pattern",
    "rest_pattern",
    "assignment_pattern",
    "object_assignment_pattern",
)
_BLOCK_TYPES = ("statement_block", "program")
_FUNCTION_TYPES = (
    "function_declaration",
    "function_expression",
    "generator_function_declaration",
    "generator_function",
    "arrow_function",
    "method_definition",
)


def _is_dynamic_esm_import(stmt_node: Node) -> bool:
    if stmt_node.type != "call_expression":
        return False
    fn = stmt_node.child_by_field_name("function")
    return fn is not None and fn.type == "import"


def _is_meta_glob(stmt_node: Node, src: str) -> bool:
    """``import.meta.glob(...)``, Vite's glob import."""
    if stmt_node.type != "call_expression":
        return False
    fn = stmt_node.child_by_field_name("function")
    obj = fn.child_by_field_name("object") if fn is not None else None
    return obj is not None and obj.type == "meta_property" and node_text(obj, src) == "import.meta"


def _string_value(node: Node, src: str) -> str | None:
    """A string literal's value, or a template's with no ``${}``; ``None`` for anything else."""
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.named_children
    ):
        return node_text(node, src)[1:-1]
    if node.type != "string":
        return None
    return node_text(node, src)[1:-1]


def _rebase(pattern: str, base: str | None) -> str:
    """*pattern* read from the call's ``base:`` option; only relative patterns move."""
    negated = pattern.startswith("!")
    body = pattern[1:] if negated else pattern
    if not base or not body.startswith(("./", "../")):
        return pattern
    joined = posixpath.normpath(posixpath.join(base, body))
    if base.startswith(("./", "../")) and not joined.startswith("../"):
        joined = "./" + joined
    return ("!" if negated else "") + joined


def _glob_option(options: Node | None, key: str, src: str) -> str | None:
    """The string value of *key* in a glob call's options object, if written as a literal."""
    if options is None or options.type != "object":
        return None
    for pair in options.named_children:
        name = pair.child_by_field_name("key") if pair.type == "pair" else None
        value = pair.child_by_field_name("value") if name is not None else None
        if value is not None and node_text(name, src).strip("\"'") == key:
            return _string_value(value, src)
    return None


def _meta_glob_import(stmt_node: Node, module_node: Node, raw: str, src: str) -> list[Import]:
    """One import for an ``import.meta.glob`` call, holding all its patterns.

    The module each matched file is loaded as keeps its exports live (``*``),
    or only the one ``import:`` names. A ``query:`` such as ``?raw`` or
    ``?url`` loads the file as text or a URL, which uses none of its exports.
    """
    items = module_node.named_children if module_node.type == "array" else [module_node]
    args = stmt_node.child_by_field_name("arguments")
    rest = [c for c in args.named_children if c.id != module_node.id] if args else []
    options = rest[0] if rest else None
    base = _glob_option(options, "base", src)
    patterns = tuple(_rebase(p, base) for item in items if (p := _string_value(item, src)))
    positive = [p for p in patterns if not p.startswith("!")]
    if not positive:
        return []
    imported = _glob_option(options, "import", src)
    names = [imported] if imported else ["*"]
    if _glob_option(options, "query", src) or _glob_option(options, "as", src):
        names = []
    return [
        GlobImport(
            raw_statement=raw,
            module_path=positive[0],
            imported_names=names,
            is_relative=positive[0].startswith("."),
            resolved_file=None,
            glob_patterns=patterns,
        )
    ]


_PATH_START = ("./", "../", "/")


def _template_paths(node: Node) -> tuple[str, ...]:
    """The paths a template can mean, with ``*`` for each ``${}``; none when it names no folder.

    Webpack's inline loaders end in ``!``, which a file name or a query may hold
    too. So what follows the last one is read, and also the path as written,
    unless only what follows starts like a path (``./``, ``../``, ``/``).
    """
    text, start = node.text or b"", node.start_byte
    parts, at = [], 1
    for hole in (c for c in node.named_children if c.type == "template_substitution"):
        parts.append(text[at : hole.start_byte - start])
        at = hole.end_byte - start
    parts.append(text[at:-1])
    if any(c in part for part in parts for c in b"*{}\\"):
        return ()
    whole = b"\0".join(parts).decode("utf-8", "replace")
    resource = whole.rpartition("!")[2]
    paths = [resource]
    if whole.startswith(_PATH_START) or not (whole[:1] == "!" or resource.startswith(_PATH_START)):
        paths.append(whole)
    return tuple(dict.fromkeys(p for text in paths if (p := _hole_path(text))))


def _hole_path(path: str) -> str | None:
    """*path* without its query (``?v=${stamp}``) and with ``*`` for each hole.

    A hole stands for one path segment or a part of one. ``None`` for a URL,
    and for a path with a hole that does not start with a written folder, as it
    would match any file.
    """
    path = path.partition("?")[0]
    if ":" in path.partition("/")[0]:
        return None  # a URL
    if "\0" in path and not path.partition("\0")[0].rpartition("/")[0]:
        return None
    return re.sub("\0+", "*", path) or None


def _dynamic_import(
    stmt_node: Node, module_node: Node, module_text: str, raw: str, src: str
) -> list[Import]:
    """``import('./mod')`` binds a module namespace at runtime, so it is a
    wildcard, which keeps the target's exports live. The names it is
    destructured into still bind, for call resolution, unless the path is
    computed: no one file declares them then."""
    if module_node.type == "template_string":
        paths = _template_paths(module_node)
        if not paths:
            return []
        path = paths[-1]
        if len(paths) > 1 or "*" in path:
            return [
                GlobImport(
                    raw_statement=raw,
                    module_path=path,
                    imported_names=["*"],
                    is_relative=path.startswith("."),
                    resolved_file=None,
                    glob_patterns=paths,
                    computed=True,
                )
            ]
        module_text = path
    return [
        Import(
            raw_statement=raw,
            module_path=module_text,
            imported_names=["*"],
            is_relative=module_text.startswith("."),
            resolved_file=None,
            bindings=dynamic_import_bindings(stmt_node, src),
            is_reexport=False,
        )
    ]


def _cjs_imports(stmt_node: Node, raw: str, src: str) -> list[Import]:
    """CommonJS: every ``require()`` in the statement, re-exports marked.

    A hub like ``Object.assign(module.exports, require('./a'), ...)`` is
    several imports, and ``module.exports`` shapes are barrels.
    """
    cjs_reexport = cjs_statement_is_reexport(stmt_node, src)
    return [
        Import(
            raw_statement=raw,
            module_path=cjs_module,
            imported_names=["*"] if cjs_reexport else [],
            is_relative=cjs_module.startswith("."),
            resolved_file=None,
            bindings=[],
            is_reexport=cjs_reexport,
        )
        for cjs_module in collect_cjs_requires(stmt_node, src)
    ]


def _is_require_call(node: Node, src: str) -> bool:
    fn = node.child_by_field_name("function") if node.type == "call_expression" else None
    return fn is not None and fn.type == "identifier" and node_text(fn, src) == "require"


def _is_literal(call: Node) -> bool:
    args = call.child_by_field_name("arguments")
    return args is not None and any(arg.type == "string" for arg in args.named_children)


def _has_its_own_statement(call: Node, src: str) -> bool:
    """Whether the declaration, assignment or ``Object.assign`` around a ``require()``
    is an import statement of its own."""
    parent = call.parent
    holder = parent.parent if parent is not None and parent.type == "member_expression" else parent
    if holder is not None and holder.type == "variable_declarator":
        return True
    if parent is not None and parent.type == "assignment_expression":
        left = parent.child_by_field_name("left")
        return left is not None and left.type == "member_expression"
    # An ``Object.assign`` given a module collects every ``require()`` inside it.
    while parent is not None:
        args = parent.child_by_field_name("arguments") if parent.type == "call_expression" else None
        fn = parent.child_by_field_name("function")
        if (
            args is not None
            and fn is not None
            and node_text(fn, src) == "Object.assign"
            and any(_is_require_call(arg, src) and _is_literal(arg) for arg in args.named_children)
        ):
            return True
        parent = parent.parent
    return False


@lru_cache(maxsize=1)
def _own_require_scopes(root: Node) -> tuple[tuple[int, int], ...]:
    """The byte ranges in which ``require`` is one that the file declares itself.

    A plain parameter is none: bundler and AMD wrappers pass the real one in. Nor are Node's
    ``createRequire`` for this file and an ambient ``declare const require``.
    """
    scopes = []
    for match in _REQUIRE_NAME.finditer(root.text or b""):
        start, end = (root.start_byte + at for at in match.span())
        name = root.descendant_for_byte_range(start, end)
        if name is not None and name.type in _NAME_TYPES:
            scope = _scope_declaring(name)
            if scope is not None:
                scopes.append((scope.start_byte, scope.end_byte))
    return tuple(scopes)


def _scope_declaring(name: Node) -> Node | None:
    """The block in which *name* is declared by a variable, a function or an import."""
    node, owner = name, name.parent
    while owner is not None and owner.type in _PATTERN_TYPES:
        if owner.child_by_field_name("right") == node:
            return None
        node, owner = owner, owner.parent
    if owner is None:
        return None
    if owner.child_by_field_name("value") is not None and owner.type == "required_parameter":
        node, owner = owner, owner.parent
    if owner is not None and owner.type == "formal_parameters":
        # ``(require = custom) => ..`` chooses its own, a plain parameter is given one.
        return owner.parent if node.type in ("assignment_pattern", "required_parameter") else None
    if owner is None:
        return None
    if owner.type == "variable_declarator":
        value = owner.child_by_field_name("value")
        if owner.child_by_field_name("name") != node or (
            value is not None and _NODE_REQUIRE.fullmatch(value.text or b"")
        ):
            return None
    elif owner.type == "import_specifier":
        if (owner.child_by_field_name("alias") or owner.child_by_field_name("name")) != node:
            return None
    elif owner.type == "function_expression":
        return owner
    elif owner.type not in ("function_declaration", "import_clause"):
        return None
    of_function = owner.parent is not None and owner.parent.type == "variable_declaration"
    while owner is not None and not _ends_scope(owner, of_function):
        if owner.type == "ambient_declaration":
            return None
        owner = owner.parent
    return owner


def _ends_scope(block: Node, of_function: bool) -> bool:
    """Whether a name declared in *block* ends with it; a ``var`` lives on to the function's end."""
    if block.type not in _BLOCK_TYPES:
        return False
    holder = block.parent
    return not of_function or holder is None or holder.type in _FUNCTION_TYPES


def _is_own_require(call: Node) -> bool:
    root = call
    while root.parent is not None:
        root = root.parent
    return any(
        start <= call.start_byte and call.end_byte <= end
        for start, end in _own_require_scopes(root)
    )


def _is_not_inline(call: Node, src: str) -> bool:
    return _has_its_own_statement(call, src) or _is_own_require(call)


def _inline_require(
    call: Node, module_text: str, raw: str, language: str, src: str
) -> list[Import]:
    """``require('./x')(app)``: the module is loaded and no name of it is bound here.

    The picked name of ``require('./x').fetch()`` is not recorded, or a later plain
    ``fetch()`` would be read as the module's.
    """
    if language not in _CJS_LANGUAGES or _is_not_inline(call, src):
        return []
    return [
        Import(
            raw_statement=raw,
            module_path=module_text,
            imported_names=[],
            is_relative=module_text.startswith("."),
            resolved_file=None,
        )
    ]


def _ts_js_statement(
    stmt_node: Node, module_node: Node, module_text: str, raw: str, language: str, src: str
) -> list[Import]:
    if _is_meta_glob(stmt_node, src):
        return _meta_glob_import(stmt_node, module_node, raw, src)
    if stmt_node.type == "new_expression":
        # ``new URL('./x', import.meta.url)`` loads the file beside the caller
        # as a worker, plugin or asset, not as a module whose names it binds.
        if not module_text.startswith(("./", "../")):
            return []
        return [
            Import(
                raw_statement=raw,
                module_path=module_text,
                imported_names=[],
                is_relative=True,
                resolved_file=None,
            )
        ]
    if _is_dynamic_esm_import(stmt_node):
        return _dynamic_import(stmt_node, module_node, module_text, raw, src)
    if _is_require_call(stmt_node, src):
        return _inline_require(stmt_node, module_text, raw, language, src)
    if language in _CJS_LANGUAGES and stmt_node.type in _CJS_STATEMENTS:
        return _cjs_imports(stmt_node, raw, src)
    return [_generic_import(stmt_node, module_text, raw, language, src)]


def _ts_js_dedup_key(stmt_node: Node, raw: str, src: str) -> str:
    # Two ``import('./m')`` calls share their text but not the names each one binds.
    if _is_dynamic_esm_import(stmt_node):
        return f"{raw}|at={stmt_node.start_byte}"
    # A ``require()`` that records nothing must not hide or change another of its text.
    if _is_require_call(stmt_node, src) and _is_not_inline(stmt_node, src):
        return f"{raw}|covered"
    return raw


TS_JS_IMPORTS = ImportExtractor(statement=_ts_js_statement, dedup_key=_ts_js_dedup_key)
