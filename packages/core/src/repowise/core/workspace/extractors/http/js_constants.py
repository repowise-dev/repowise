"""The string constants a JavaScript or TypeScript file imports by a relative path.

``app.setGlobalPrefix(API_PREFIX)`` or ``@Controller(ROUTES.USERS)``: the text sits in
another module (``export const API_PREFIX = 'api'``, an exported object, enum or class
static). :class:`ImportingStrings` is the file's :class:`..calls.FileStrings` that goes
and reads that module, only when an argument does not resolve in the file alone, and
follows ``export { X } from`` and ``export * from`` a few modules deep.

A name is settled only when its scope binds it once, to an expression made of plain
strings, and nothing writes to it. A value that depends on the environment or a call
(``process.env.X || 'api'``, ``getPrefix()``) stays unread. Modules are read from their
syntax tree: a value read wrongly would put every route of an app at the wrong path.

Ceiling: only relative specifiers and ``src/...`` (TypeScript's ``baseUrl`` at the
package) are followed. ``@/constants`` needs the ``paths`` of a tsconfig; reading those is
the upgrade.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple

from ..calls import FileStrings
from ..langs import JS_EXTENSION_RE
from ..strings import JS_SYNTAX

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from tree_sitter import Node

    from ..base import ScanContext
    from ..strings import Arg

_NAME_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")
#: Calls that write to their first argument.
_WRITING_CALL_RE = re.compile(
    r"Object\.(?:assign|definePropert(?:y|ies))|Reflect\.(?:set|defineProperty|deleteProperty)"
)
_MODULE_FILES = (".ts", ".tsx", ".js", ".mjs", "/index.ts", "/index.js")
#: How many names, across modules, one value is followed through.
_MAX_STEPS = 12
#: Wrappers that leave a value what it is.
_TRANSPARENT = {
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
}
_DECLARES_MEMBERS = ("enum_declaration", "class_declaration", "abstract_class_declaration")
#: The parents under which an identifier in this field is a binding, not a use.
_BINDS = {
    "variable_declarator": "name",
    "required_parameter": "pattern",
    "optional_parameter": "pattern",
    "arrow_function": "parameter",
    "catch_clause": "parameter",
    "pair_pattern": "value",
    "object_assignment_pattern": "left",
    "assignment_pattern": "left",
    "for_in_statement": "left",
    "function_declaration": "name",
    "generator_function_declaration": "name",
    "function_signature": "name",
    "internal_module": "name",
}
_WRITERS = {
    "assignment_expression": "left",
    "augmented_assignment_expression": "left",
    "update_expression": "argument",
    "unary_expression": "argument",  # `delete K.p`
}


class ImportingStrings(FileStrings):
    """A file's strings, with the constants it imports read when an argument needs them."""

    __slots__ = ("_ctx", "_looked_up")

    def __init__(self, ctx: ScanContext) -> None:
        super().__init__(ctx.content, JS_SYNTAX)
        self._ctx = ctx
        self._looked_up: set[str] = set()

    def resolve(
        self, args: list[str], arg: Arg, normalize: Callable[[str], str | None] | None = None
    ) -> tuple[list[str], bool]:
        values, refused = super().resolve(args, arg, normalize)
        if refused and self._look_up(args):
            return super().resolve(args, arg, normalize)
        return values, refused

    def _look_up(self, args: list[str]) -> bool:
        """Read the names *args* use from the syntax tree, through imports."""
        names = {name for raw in args for name in _NAME_RE.findall(raw)} - self._looked_up
        self._looked_up |= names
        found = False
        for name in names:
            for member, text in _named(self._ctx, self._ctx.rel_path, self.content, name).items():
                self.constants[name + member] = f"'{text}'"
                found = True
        return found


class _Binding(NamedTuple):
    value: Node | None = None  # None: not a constant this reads
    imported: tuple[str, str] | None = None  # (specifier, exported name)


class _Module(NamedTuple):
    """What one module binds, exports and writes to."""

    bound: dict[str, list[_Binding]]  # every binding of a name, at any depth
    exports: dict[str, str | _Binding]  # exported name -> its local name, or what it is
    stars: list[str]  # `export * from` specifiers
    written: set[str]  # names a member of which is assigned


def _text(node: Node | None) -> str:
    return node.text.decode("utf-8", errors="replace") if node is not None and node.text else ""


def _string(node: Node | None) -> str | None:
    """The text of a plain string literal, None for anything else."""
    if node is None or node.type != "string":
        return None
    if any(child.type != "string_fragment" for child in node.named_children):
        return None
    return "".join(map(_text, node.named_children))


def _walk(node: Node) -> Iterator[Node]:
    pending = [node]
    while pending:
        current = pending.pop()
        yield current
        pending += current.named_children


@lru_cache(maxsize=32)
def _read_module(content: str, tsx: bool) -> _Module | None:
    """*content*'s bindings and exports, None when no grammar can parse it."""
    from tree_sitter import Parser

    from repowise.core.ingestion.parser import _get_language

    grammar = _get_language("tsx" if tsx else "typescript")
    if grammar is None:
        return None
    root = Parser(grammar).parse(content.encode("utf-8")).root_node
    module = _Module(defaultdict(list), {}, [], set())
    for node in _walk(root):
        if node.type == "import_statement":
            _read_import(node, module)
        elif node.type in _DECLARES_MEMBERS:
            module.bound[_text(node.child_by_field_name("name"))].append(_Binding(node))
        elif node.type == "shorthand_property_identifier_pattern":
            module.bound[_text(node)].append(_Binding())
        elif node.type == "identifier":
            _read_identifier(node, module)
    for node in root.named_children:
        if node.type == "export_statement":
            _read_export(node, module)
    return module


def _read_import(node: Node, module: _Module) -> None:
    spec = _string(node.child_by_field_name("source"))
    for part in _walk(node):
        if part.type == "import_specifier":
            name = part.child_by_field_name("name")
            local = part.child_by_field_name("alias") or name
            module.bound[_text(local)].append(
                _Binding(imported=(spec, _text(name))) if spec else _Binding()
            )
        elif part.type == "identifier" and part.parent is not None:
            if part.parent.type == "import_clause":
                module.bound[_text(part)].append(
                    _Binding(imported=(spec, "default")) if spec else _Binding()
                )
            elif part.parent.type != "import_specifier":  # `* as X`, `X = require()`
                module.bound[_text(part)].append(_Binding())


def _is_field(node: Node, parent: Node, field: str | None) -> bool:
    return field is not None and parent.child_by_field_name(field) == node


def _read_identifier(node: Node, module: _Module) -> None:
    """Record *node* when it binds a name, or a write to a member of what it names."""
    parent = node.parent
    if parent is None:
        return
    if parent.type in ("array_pattern", "rest_pattern", "formal_parameters") or _is_field(
        node, parent, _BINDS.get(parent.type)
    ):
        module.bound[_text(node)].append(_Binding(_constant_value(parent)))
        return
    while parent.type in ("member_expression", "subscript_expression", *_TRANSPARENT):
        if parent.type.endswith("expression") and parent.named_children[0] != node:
            return  # an index, `other[NAME]`
        node, parent = parent, parent.parent
        if parent is None:
            return
    first = node
    while first.named_children:
        first = first.named_children[0]
    call = parent.parent if parent.type == "arguments" else None
    if _is_field(node, parent, _WRITERS.get(parent.type)) or (
        call is not None
        and parent.named_children[0] == node
        and _WRITING_CALL_RE.fullmatch(_text(call.child_by_field_name("function")))
    ):
        module.written.add(_text(first))


def _constant_value(declarator: Node) -> Node | None:
    """The value of ``const X = value``, None for any other binding."""
    if declarator.type != "variable_declarator" or declarator.parent is None:
        return None
    if _text(declarator.parent.child_by_field_name("kind")) != "const":
        return None
    return declarator.child_by_field_name("value")


def _read_export(node: Node, module: _Module) -> None:
    source = node.child_by_field_name("source")
    spec = _string(source)
    clause = next((c for c in node.named_children if c.type == "export_clause"), None)
    if clause is not None:
        for part in clause.named_children:
            name = _text(part.child_by_field_name("name"))
            alias = _text(part.child_by_field_name("alias")) or name
            module.exports[alias] = (
                name if source is None else _Binding(imported=(spec, name) if spec else None)
            )
        return
    if source is not None:
        renamed = next((c for c in node.named_children if c.type == "namespace_export"), None)
        if renamed is not None:
            module.exports[_text(renamed.named_children[0])] = _Binding()
        elif spec:
            module.stars.append(spec)
        return
    if (value := node.child_by_field_name("value")) is not None:
        module.exports["default"] = _Binding(value)
        return
    declared = node.child_by_field_name("declaration")
    if declared is None:
        return
    is_default = any(child.type == "default" for child in node.children)
    for part in declared.named_children if "name" not in _fields(declared) else [declared]:
        name = part.child_by_field_name("name")
        for bound in _walk(name) if name is not None else ():
            if bound.type in ("identifier", "type_identifier") or bound.type.startswith(
                "shorthand_property_identifier"
            ):
                module.exports["default" if is_default else _text(bound)] = _text(bound)


def _fields(node: Node) -> set[str]:
    return {f for i in range(node.child_count) if (f := node.field_name_for_child(i))}


def _module_file(ctx: ScanContext, importer: str, spec: str) -> str | None:
    """The file *spec* names in *importer*, or None when it is not one of the repo's."""
    if ctx.repo_root is None:
        return None
    if spec.startswith("."):
        base = posixpath.dirname(importer)
    elif spec.startswith("src/") and "/src/" in f"/{importer}":
        base = f"/{importer}".split("/src/", 1)[0][1:]
    else:
        return None
    path = posixpath.normpath(posixpath.join(base, spec))
    if path.startswith(".."):
        return None
    stem = JS_EXTENSION_RE.sub("", path)
    return next(
        (stem + end for end in _MODULE_FILES if (ctx.repo_root / (stem + end)).is_file()), None
    )


def _named(ctx: ScanContext, path: str, content: str, name: str, steps: int = 0) -> dict[str, str]:
    """``member suffix -> text`` for *name* as *content*, the file at *path*, binds it.

    The suffix is ``""`` for a string and ``.PREFIX`` for a member of an object, enum or
    class. Empty when no text is settled.
    """
    module = _read_module(content, path.endswith((".tsx", ".jsx")))
    if module is None or name in module.written or len(module.bound.get(name, ())) != 1:
        return {}
    return _bound(ctx, path, content, module.bound[name][0], steps)


def _bound(
    ctx: ScanContext, path: str, content: str, binding: _Binding, steps: int
) -> dict[str, str]:
    if steps > _MAX_STEPS:
        return {}
    if binding.imported is not None:
        spec, exported = binding.imported
        target = _module_file(ctx, path, spec)
        return (_exported(ctx, target, exported, steps + 1) or {}) if target else {}
    if binding.value is None:
        return {}
    values = _value(binding.value, lambda name: _named(ctx, path, content, name, steps + 1))
    return {k: v for k, v in values.items() if not re.search(r"[$'\\\n]", v)}


def _exported(
    ctx: ScanContext, path: str, name: str, steps: int, starred: set[str] | None = None
) -> dict[str, str] | None:
    """:func:`_named` for what the module at *path* exports as *name*; None when it does not.

    *starred* is the modules one chain of ``export *`` already asked: barrels re-export
    each other, and a module reached twice is one declaration.
    """
    starred = starred if starred is not None else set()
    if steps > _MAX_STEPS or ctx.repo_root is None:
        return {}
    if path in starred:
        return None
    starred.add(path)
    try:
        content = (ctx.repo_root / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    module = _read_module(content, path.endswith((".tsx", ".jsx")))
    if module is None:
        return {}
    own = module.exports.get(name)
    if isinstance(own, str):
        return _named(ctx, path, content, own, steps)
    if own is not None:
        return _bound(ctx, path, content, own, steps)
    declared: list[dict[str, str]] = []
    for spec in module.stars if name != "default" else ():
        target = _module_file(ctx, path, spec)
        found = _exported(ctx, target, name, steps, starred) if target else None
        if found is not None:
            declared.append(found)
    if not declared:
        return None
    return declared[0] if len(declared) == 1 else {}


def _value(node: Node, named: Callable[[str], dict[str, str]]) -> dict[str, str]:
    """``member suffix -> text`` for an expression, enum or class; *named* reads a name."""
    kind = node.type
    if kind in _TRANSPARENT:
        return _value(node.named_children[0], named)
    if kind == "string":
        text = _string(node)
        return {} if text is None else {"": text}
    if kind == "identifier":
        return named(_text(node))
    if kind == "template_string":
        parts = [
            {"": _text(c)}
            if c.type == "string_fragment"
            else _value(c.named_children[0], named)
            if c.type == "template_substitution"
            else {}
            for c in node.named_children
        ]
        return _joined(parts)
    if kind == "binary_expression" and _text(node.child_by_field_name("operator")) == "+":
        sides = (node.child_by_field_name("left"), node.child_by_field_name("right"))
        return _joined([_value(side, named) if side is not None else {} for side in sides])
    if kind == "member_expression":
        at = "." + _text(node.child_by_field_name("property"))
        owner = node.child_by_field_name("object")
        of = _value(owner, named) if owner is not None else {}
        return {k[len(at) :]: v for k, v in of.items() if k == at or k.startswith(at + ".")}
    if kind == "call_expression" and _text(node.child_by_field_name("function")) == "Object.freeze":
        frozen = node.child_by_field_name("arguments")
        return _value(frozen.named_children[0], named) if frozen and frozen.named_children else {}
    return _members(node, named)


def _joined(parts: list[dict[str, str]]) -> dict[str, str]:
    texts = [part.get("") for part in parts]
    return {} if None in texts else {"": "".join(t for t in texts if t is not None)}


def _members(node: Node, named: Callable[[str], dict[str, str]]) -> dict[str, str]:
    """The settled members of an object literal, an enum, or a class's statics."""
    body = node if node.type == "object" else node.child_by_field_name("body")
    if (node.type != "object" and node.type not in _DECLARES_MEMBERS) or body is None:
        return {}
    out: dict[str, str] = {}
    seen: set[str] = set()
    for entry in body.named_children:
        if entry.type == "spread_element":
            return {}  # it may set any key
        key = entry.child_by_field_name("key") or entry.child_by_field_name("name")
        if key is None or entry.type == "method_definition":
            continue
        if key.type == "computed_property_name":
            return {}
        if entry.type == "public_field_definition" and not any(
            child.type == "static" for child in entry.children
        ):
            continue
        member = "." + (_string(key) if key.type == "string" else _text(key) or "")
        value = entry.child_by_field_name("value")
        if member in seen or value is None:
            out = {k: v for k, v in out.items() if k != member}
            continue
        seen.add(member)
        out |= {member + rest: text for rest, text in _value(value, named).items()}
    return out


__all__ = ["ImportingStrings"]
