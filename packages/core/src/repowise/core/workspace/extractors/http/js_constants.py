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
Calls need the setting itself as their base, so :func:`.thin_wrappers.imported_constants`
reads theirs.

A member counts as declared only while the file that uses it and the file that declares it
do nothing but read the object: one assigned, aliased or passed to an unknown call is not.
Ceiling: a write in a third file (``config.API.prefix = process.env.X``) goes unseen;
seeing it takes a search of the whole repository per name.

A relative specifier and ``src/...`` (TypeScript's ``baseUrl`` at the package) are looked up
here, any other (``@/constants``, a ``paths`` alias of a tsconfig) by the repo's own import
resolver.
"""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from functools import lru_cache, partial
from typing import TYPE_CHECKING, NamedTuple

from ..calls import FileStrings
from ..strings import JS_SYNTAX

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from tree_sitter import Node

    from ..base import ScanContext
    from ..strings import Arg

_NAME_RE = re.compile(r"(?<![\w$.])[A-Za-z_$][\w$]*")
#: The nodes of a declaration's name, or of the pattern in its place, that are names.
_NAMES = (
    "identifier",
    "type_identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
)
#: Calls that only read the object handed to them, and those that hand on its members.
_READING_CALL_RE = re.compile(r"Object\.(?:keys|isFrozen)|JSON\.stringify|console\.\w+")
_LISTING_CALL_RE = re.compile(r"Object\.(?:values|entries|freeze)")
#: Marks the members of an enum, which TypeScript lets no code write to by accident:
#: `IsEnum(K)` hands an enum on and leaves it as declared.
_ENUM = "\0"
_INDEX_FILES = ("/index.ts", "/index.tsx", "/index.js")
_MODULE_FILES = (".ts", ".tsx", ".js", ".jsx", ".mjs", *_INDEX_FILES)
#: The files an import that spells an extension may mean: a compiled name is its source.
_SPELLED = {
    ".js": (".ts", ".tsx", ".js", ".jsx"),
    ".jsx": (".tsx", ".jsx"),
    ".mjs": (".mts", ".mjs"),
    ".cjs": (".cts", ".cjs"),
    ".ts": (".ts",),
}
#: How many bindings, across modules, one value may be made of.
_MAX_BINDINGS = 40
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
#: The parents under which a member (``K.p``) is a target: ``[K.p] = ...``.
_PATTERNS = (
    "array_pattern",
    "object_pattern",
    "pair_pattern",
    "assignment_pattern",
    "rest_pattern",
)
_REACHES = ("member_expression", "subscript_expression", "type_assertion", *_TRANSPARENT)
_WRITERS = {
    "for_in_statement": "left",
    "assignment_expression": "left",
    "augmented_assignment_expression": "left",
    "update_expression": "argument",
}
#: The parents that read a value and hand no reference to it on, or only spell its name.
_READERS = {
    "enum_declaration",
    "function_expression",
    "import_clause",
    "import_specifier",
    "call_expression",  # as the function: arguments sit in a node of their own
    "class_heritage",
    "computed_property_name",
    "export_specifier",
    "export_statement",
    "expression_statement",
    "extends_clause",
    "if_statement",
    "nested_identifier",
    "nested_type_identifier",
    "new_expression",
    "switch_statement",
    "template_substitution",
    "type_query",
    "unary_expression",
    "while_statement",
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

    def at(self, pos: int) -> FileStrings:
        """Itself: an argument of a decorator is read where no function hides a constant."""
        return self

    def _look_up(self, args: list[str]) -> bool:
        """Read the names *args* use from the syntax tree, through imports."""
        names = {name for raw in args for name in _NAME_RE.findall(raw)} - self._looked_up
        self._looked_up |= names
        found = False
        for name in names:
            settled = _named(self._ctx, self._ctx.rel_path, self.content, name)
            settled.pop(_ENUM, None)
            for member, text in settled.items():
                self.constants[name + member] = f"'{text}'"
                found = True
        return found


class _Binding(NamedTuple):
    value: Node | None = None  # None: not a constant this reads
    imported: tuple[str, str] | None = None  # (specifier, exported name)


class _Open(NamedTuple):
    """Members of an object that may not hold what its declaration says.

    Those more than *depth* steps below *path*: -1 is an assignment to *path* itself, 0
    an object handed to code that may write to its members, 1 one member of it, unnamed.
    """

    path: str
    depth: int

    def covers(self, member: str) -> bool:
        if member != self.path and not member.startswith(self.path + "."):
            return False
        return member.count(".") - self.path.count(".") > self.depth


class _Module(NamedTuple):
    """What one module binds, exports and writes to."""

    bound: dict[str, list[_Binding]]  # every binding of a name, at any depth
    exports: dict[str, str | _Binding]  # exported name -> its local name, or what it is
    stars: list[str]  # `export * from` specifiers
    open: dict[str, set[_Open]]  # name -> where the file may let its members change
    unread: list[Node]  # exports of a shape this does not know: a name may be one of them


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
    """*content*'s bindings and exports, None when it does not parse cleanly."""
    from tree_sitter import Parser

    from repowise.core.ingestion.parser import _get_language

    grammar = _get_language("tsx" if tsx else "typescript")
    if grammar is None:
        return None
    root = Parser(grammar).parse(content.encode("utf-8")).root_node
    if root.has_error:
        return None
    module = _Module(defaultdict(list), {}, [], defaultdict(set), [])
    for node in _walk(root):
        if node.type == "import_statement":
            _read_import(node, module)
        elif node.type in _DECLARES_MEMBERS:
            module.bound[_text(node.child_by_field_name("name"))].append(_Binding(node))
        elif node.type == "shorthand_property_identifier_pattern":
            module.bound[_text(node)].append(_Binding())
        elif node.type in ("identifier", "shorthand_property_identifier"):
            _read_identifier(node, module)
        elif node.type == "this" and (opened := _opened(node)) is not None:
            for owner in _owners(node, by_constructor=opened.path.startswith(".constructor")):
                module.open[owner].add(_Open("", 0))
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
    """Record *node* when it binds a name, or opens the members of what it names."""
    parent = node.parent
    if parent is None:
        return
    if parent.type in ("array_pattern", "rest_pattern", "formal_parameters") or _is_field(
        node, parent, _BINDS.get(parent.type)
    ):
        module.bound[_text(node)].append(_Binding(_constant_value(parent)))
        return
    if (opened := _opened(node)) is not None:
        module.open[_text(node)].add(opened)


def _opened(node: Node) -> _Open | None:
    """What the use of an object at *node* leaves open, None for a plain read."""
    reached = _reach(node)
    if reached is None or (parent := reached.node.parent) is None:
        return None
    path, named = reached.path, reached.named
    if _is_assigned(reached.node, parent) and (path or not named or parent.type not in _PATTERNS):
        return _Open(path, -1 if named else 0)
    if _only_reads(reached.node, parent):
        return None
    listed = parent.type == "arguments" and _LISTING_CALL_RE.fullmatch(_callee(parent))
    return _Open(path, 0 if named and not listed else 1)


class _Reach(NamedTuple):
    node: Node  # the whole of `K.a.b`, with its casts
    path: str  # `.a.b`, up to the first computed step
    named: bool  # no step is computed


def _reach(node: Node) -> _Reach | None:
    """The member expression that starts at *node*, None when *node* is an index in one."""
    path, named = "", True
    while (parent := node.parent) is not None and parent.type in _REACHES:
        if parent.type != "type_assertion" and parent.named_children[0] != node:
            return None
        if parent.type in ("member_expression", "subscript_expression"):
            step = _step(parent)
            named = named and bool(step)
            path += f".{step}" if named else ""
        node = parent
    return _Reach(node, path, named)


def _step(reach: Node) -> str | None:
    """The member ``K.p`` or ``K['p']`` reaches, None when it is computed."""
    named = _text(reach.child_by_field_name("property"))
    return named or _string(reach.child_by_field_name("index"))


def _is_assigned(node: Node, parent: Node) -> bool:
    if parent.type == "unary_expression":
        return _text(parent.child_by_field_name("operator")) == "delete"
    return parent.type in _PATTERNS or _is_field(node, parent, _WRITERS.get(parent.type))


def _only_reads(node: Node, parent: Node) -> bool:
    if parent.type == "binary_expression":  # `K || other` may be K
        return _text(parent.child_by_field_name("operator")) not in ("||", "&&", "??")
    if parent.type == "arguments":
        return _READING_CALL_RE.fullmatch(_callee(parent)) is not None
    return parent.type in _READERS


def _callee(arguments: Node) -> str:
    call = arguments.parent
    return _text(call.child_by_field_name("function")) if call is not None else ""


def _owners(this: Node, *, by_constructor: bool) -> Iterator[str]:
    """The names whose object *this* may be: the class of a static member (or of any,
    *by_constructor*), and what an object literal around it is declared or exported as."""
    node, on_instance = this.parent, False
    while node is not None:
        if node.type in ("method_definition", "public_field_definition"):
            on_instance = all(child.type != "static" for child in node.children)
        if node.type in _DECLARES_MEMBERS:
            if by_constructor or not on_instance:
                yield _text(node.child_by_field_name("name"))
            return
        if node.type == "variable_declarator":
            yield _text(node.child_by_field_name("name"))
        if node.type == "export_statement":
            yield "default"
        node = node.parent


def _constant_value(declarator: Node) -> Node | None:
    """The value of ``const X = value``, None for any other binding."""
    if declarator.type != "variable_declarator" or declarator.parent is None:
        return None
    if _text(declarator.parent.child_by_field_name("kind")) != "const":
        return None
    return declarator.child_by_field_name("value")


def _child(node: Node, kind: str) -> Node | None:
    return next((c for c in node.named_children if c.type == kind), None)


def _read_export(node: Node, module: _Module) -> None:
    source = node.child_by_field_name("source")
    if (clause := _child(node, "export_clause")) is not None:
        _read_export_list(clause, source, module)
    elif source is not None:
        renamed, spec = _child(node, "namespace_export"), _string(source)
        if renamed is not None:
            module.exports[_text(renamed.named_children[0])] = _Binding()
        elif spec and all(child.type != "type" for child in node.children):
            module.stars.append(spec)
    elif (value := node.child_by_field_name("value")) is not None:
        module.exports["default"] = _Binding(value)
    elif names := _declared_names(node.child_by_field_name("declaration")):
        is_default = any(child.type == "default" for child in node.children)
        module.exports.update({"default" if is_default else name: name for name in names})
    else:
        module.unread.append(node)


def _read_export_list(clause: Node, source: Node | None, module: _Module) -> None:
    """``export { a, b as c }``, of this module or ``from`` another."""
    spec = _string(source)
    for part in clause.named_children:
        name = _text(part.child_by_field_name("name"))
        renamed_to = part.child_by_field_name("alias")
        alias = _string(renamed_to) or _text(renamed_to) or name
        module.exports[alias] = (
            name if source is None else _Binding(imported=(spec, name) if spec else None)
        )


def _declared_names(declared: Node | None) -> list[str]:
    """The names an exported declaration binds, destructured ones included."""
    if declared is None:
        return []
    parts = [declared] if declared.child_by_field_name("name") else declared.named_children
    names = [name for part in parts if (name := part.child_by_field_name("name")) is not None]
    return [_text(bound) for name in names for bound in _walk(name) if bound.type in _NAMES]


def _module_file(ctx: ScanContext, importer: str, spec: str) -> str | None:
    """The file *spec* names in *importer*, or None when it is not one of the repo's."""
    if ctx.repo_root is None:
        return None
    if spec.startswith("."):
        base = posixpath.dirname(importer)
    elif spec.startswith("src/") and "/src/" in f"/{importer}":
        base = f"/{importer}".split("/src/", 1)[0][1:]
    else:
        return ctx.imports(importer, spec) if ctx.imports is not None else None
    path = posixpath.normpath(posixpath.join(base, spec))
    if path.startswith(".."):
        return None
    stem, extension = posixpath.splitext(path)
    if posixpath.basename(spec) in ("", ".", ".."):  # a directory, never `boot.ts`
        stem, ends = path, _INDEX_FILES
    elif extension in _SPELLED:
        ends = _SPELLED[extension]
    else:
        stem, ends = path, _MODULE_FILES
    return next((f for end in ends if (ctx.repo_root / (f := stem + end)).is_file()), None)


#: ``(path, where the binding is) -> its members``. A binding still being read has none, so
#: a cycle settles nothing.
_Seen = dict[tuple[str, object], dict[str, str]]


def _named(
    ctx: ScanContext, path: str, content: str, name: str, seen: _Seen | None = None
) -> dict[str, str]:
    """``member suffix -> text`` for *name* as *content*, the file at *path*, binds it.

    The suffix is ``""`` for a string and ``.PREFIX`` for a member of an object, enum or
    class. Empty when no text is settled.
    """
    module = _read_module(content, path.endswith((".tsx", ".jsx")))
    if module is None or len(module.bound.get(name, ())) != 1:
        return {}
    values = _bound(ctx, path, content, module.bound[name][0], {} if seen is None else seen)
    return _settled(values, module.open.get(name, ()))


def _settled(values: dict[str, str], opened: Iterable[_Open]) -> dict[str, str]:
    if _ENUM in values:
        opened = [o for o in opened if o.depth < 0]
    return {k: v for k, v in values.items() if not any(o.covers(k) for o in opened)}


def _bound(
    ctx: ScanContext, path: str, content: str, binding: _Binding, seen: _Seen
) -> dict[str, str]:
    if binding.imported is None and binding.value is None:
        return {}
    at = (path, binding.imported or (binding.value.start_byte if binding.value else None))
    if at in seen or len(seen) > _MAX_BINDINGS:
        return seen.get(at, {})
    seen[at] = {}
    if binding.imported is not None:
        spec, exported = binding.imported
        target = _module_file(ctx, path, spec)
        values = (_exported(ctx, target, exported, seen) if target else None) or {}
    else:
        values = _value(binding.value, lambda name: _named(ctx, path, content, name, seen))
    seen[at] = {k: v for k, v in values.items() if not re.search(r"[$'\\\n]", v)}
    return seen[at]


def _exported(
    ctx: ScanContext, path: str, name: str, seen: _Seen, starred: set[str] | None = None
) -> dict[str, str] | None:
    """:func:`_named` for what the module at *path* exports as *name*; None when it does not.

    *starred* is the modules one chain of ``export *`` already asked: barrels re-export
    each other, and a module reached twice is one declaration.
    """
    starred = starred if starred is not None else set()
    if ctx.repo_root is None:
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
        return _named(ctx, path, content, own, seen)
    if own is not None:
        return _settled(_bound(ctx, path, content, own, seen), module.open.get(name, ()))
    if module.unread:
        return {}
    declared: list[dict[str, str]] = []
    for spec in module.stars if name != "default" else ():
        target = _module_file(ctx, path, spec)
        found = _exported(ctx, target, name, seen, starred) if target else None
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


def _under(member: str, values: dict[str, str]) -> dict[str, str]:
    return {member + rest: text for rest, text in values.items() if rest != _ENUM}


#: Members spelled without a value: ``{ prefix }``, ``enum { A }``.
_BARE_MEMBERS = ("shorthand_property_identifier", "property_identifier", "string")


def _joined(parts: list[dict[str, str]]) -> dict[str, str]:
    texts = [part.get("") for part in parts]
    return {} if None in texts else {"": "".join(t for t in texts if t is not None)}


def _members(node: Node, named: Callable[[str], dict[str, str]]) -> dict[str, str]:
    """The settled members of an object literal, an enum, or a class's statics."""
    if node.type == "object":
        body = node
    elif node.type in _DECLARES_MEMBERS:
        body = node.child_by_field_name("body")
    else:
        return {}
    out: dict[str, str] = {_ENUM: ""} if node.type == "enum_declaration" else {}
    taken: set[str] = set()
    beside = partial(_beside, node, out, taken, named)
    for name, value in _entries(body):
        if name is None:
            return {}  # it may set any key
        member = "." + name
        if member in taken:
            for k in [k for k in out if f"{k}.".startswith(f"{member}.")]:
                del out[k]
        elif value is not None:
            out |= _under(member, _value(value, beside))
        taken.add(member)
    return out


def _entries(body: Node | None) -> Iterator[tuple[str | None, Node | None]]:
    """``(name, value)`` of each member, the name None where the source computes it."""
    for entry in body.named_children if body is not None else ():
        key = _member_key(entry)
        if entry.type == "spread_element" or (key and key.type == "computed_property_name"):
            yield None, None
            continue
        name = _string(key) or _text(key)
        if name and "." not in name:  # `'a.b'` would read as a member of `a`
            yield name, entry.child_by_field_name("value")


def _beside(
    node: Node,
    out: dict[str, str],
    taken: set[str],
    named: Callable[[str], dict[str, str]],
    name: str,
) -> dict[str, str]:
    """*name* where a member's value stands: *node*'s class or enum itself, with its
    members so far, an enum's member, or what the module binds."""
    if name == _text(node.child_by_field_name("name")):
        return out
    member = "." + name
    if node.type == "enum_declaration" and member in taken:
        return {"": out[member]} if member in out else {}
    return named(name)


def _member_key(entry: Node) -> Node | None:
    """The node that names *entry*, None for a comment or a field of a class's instances."""
    if entry.type in _BARE_MEMBERS:
        return entry
    if entry.type == "public_field_definition" and all(c.type != "static" for c in entry.children):
        return None
    return entry.child_by_field_name("key") or entry.child_by_field_name("name")


__all__ = ["ImportingStrings"]
