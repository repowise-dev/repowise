"""Package-local Go receiver types keyed by the method token's byte offset.

Read declarations before bodies so file order never affects a result. Unknown
bindings hide outer ones. Only a value with a known local type can add an edge.
"""

from __future__ import annotations

import posixpath
from bisect import bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from tree_sitter import Node

from .go_selector_types import (
    _SCOPES,
    GoFileFacts,
    _source_tree,
    _text,
    _type_parameters,
    go_file_facts,
)
from .specs.go import SPEC as _GO

_FUNCTIONS = {"function_declaration", "method_declaration", "func_literal"}


def _name(node: Node | None) -> str:
    return _text(node) if node else ""


def _type(node: Node | None, depth: int = 0) -> str:
    if node is None or depth > 12:
        return ""
    if node.type == "type_identifier":
        return _text(node)
    if node.type == "pointer_type" and node.named_children:
        return _type(node.named_children[0], depth + 1)
    if node.type in {"array_type", "slice_type", "map_type"}:
        key = "value" if node.type == "map_type" else "element"
        item = _type(node.child_by_field_name(key), depth + 1)
        return "[]" + item if item else ""
    return ""


def _visible_type(node: Node | None, env: dict[str, str]) -> str:
    """A local declaration may shadow the same spelling in the package."""
    typ = _type(node)
    return "" if typ.lstrip("[]") in env else typ


def _arguments(node: Node | None) -> Iterator[tuple[str, str]]:
    for arg in node.named_children if node else ():
        if arg.type in {"parameter_declaration", "variadic_parameter_declaration"}:
            typ = _type(arg.child_by_field_name("type"))
            if typ and arg.type == "variadic_parameter_declaration":
                typ = "[]" + typ
            for name in arg.children_by_field_name("name") or [None]:
                yield _name(name), typ


@dataclass
class PackageTypes:
    """What a package, or one file of it, says its types, fields and results are."""

    aliases: set[str] = field(default_factory=set)
    underlying: dict[str, str] = field(default_factory=dict)
    fields: dict[tuple[str, str], str] = field(default_factory=dict)
    results: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)
    declared: set[str] = field(default_factory=set)
    ambiguous: set[str] = field(default_factory=set)

    def declare(self, node: Node) -> None:
        if node.type == "type_declaration":
            for spec in node.named_children:
                if spec.type in {"type_spec", "type_alias"}:
                    self._declare_type(spec)
        elif node.type in _FUNCTIONS and not _type_parameters(node):
            owner = next(_arguments(node.child_by_field_name("receiver")), ("", ""))[1]
            key = owner, _name(node.child_by_field_name("name"))
            result = node.child_by_field_name("result")
            self.results[key] = () if key in self.results else _returns(result)

    def add(self, other: PackageTypes) -> None:
        """Take in another file's declarations, as if this one had held them."""
        self.ambiguous |= other.ambiguous | (self.declared & other.declared)
        self.declared |= other.declared
        self.aliases |= other.aliases
        self.underlying.update(other.underlying)
        self.fields.update(other.fields)
        for key, types in other.results.items():
            self.results[key] = () if key in self.results else types

    def _declare_type(self, spec: Node) -> None:
        name = _name(spec.child_by_field_name("name"))
        if name in self.declared or spec.child_by_field_name("type_parameters"):
            self.ambiguous.add(name)
        self.declared.add(name)
        body = spec.child_by_field_name("type")
        if body is None:
            return
        if spec.type == "type_alias":
            self.aliases.add(name)
        self.underlying[name] = _type(body)
        if body.type == "struct_type":
            self._declare_fields(name, body)

    def _declare_fields(self, name: str, body: Node) -> None:
        for group in body.named_children:
            for member in group.named_children:
                typ = _type(member.child_by_field_name("type"))
                for label in member.children_by_field_name("name"):
                    self.fields[name, _text(label)] = typ

    def follow(self, typ: str, *, containers: bool = False) -> str:
        """Aliases share methods. Defined types only share the underlying shape."""
        seen = set()
        while typ in self.aliases or (containers and typ in self.underlying):
            if typ in seen or typ in self.ambiguous:
                return ""
            seen.add(typ)
            typ = self.underlying.get(typ, "")
        return "" if typ in self.ambiguous else typ

    def element(self, typ: str) -> str:
        value = self.follow(typ, containers=True)
        return value[2:] if value.startswith("[]") else ""


def _returns(node: Node | None) -> tuple[str, ...]:
    if node is not None and node.type == "parameter_list":
        return tuple(typ for _, typ in _arguments(node))
    return (_type(node),)


def _short_declaration(node: Node) -> bool:
    # An assignment to existing variables retains their declared types.
    return any(c.type == ":=" for c in node.children)


@dataclass
class _Body:
    package: PackageTypes
    sites: dict[int, str]

    def value(self, node: Node | None, env: dict[str, str], depth: int = 0) -> str:
        if node is None or depth > 12:
            return ""
        if node.type == "identifier":
            return env.get(_text(node), "")
        if node.type == "type_assertion_expression":
            return _visible_type(node.child_by_field_name("type"), env)
        if node.type == "index_expression":
            return self.package.element(
                self.value(node.child_by_field_name("operand"), env, depth + 1)
            )
        if node.type == "selector_expression":
            owner = self.value(node.child_by_field_name("operand"), env, depth + 1)
            return self.package.fields.get(
                (self.package.follow(owner), _name(node.child_by_field_name("field"))), ""
            )
        if node.type == "call_expression" and depth == 0:
            results = self.call_results(node, env, depth + 1)
            return results[0] if len(results) == 1 else ""
        return ""

    def call_results(self, node: Node, env: dict[str, str], depth: int) -> tuple[str, ...]:
        fn = node.child_by_field_name("function")
        if fn is None:
            return ()
        if fn.type == "identifier" and _text(fn) not in env:
            return self.package.results.get(("", _text(fn)), ())
        if fn.type == "selector_expression":
            owner = self.value(fn.child_by_field_name("operand"), env, depth)
            owner = self.package.follow(owner)
            if owner:
                return self.package.results.get((owner, _name(fn.child_by_field_name("field"))), ())
        return ()

    def bind(self, node: Node, env: dict[str, str]) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or right is None:
            return
        if node.type in {"range_clause", "receive_statement"}:
            if not _short_declaration(node):
                return
            # A select receive shadows outer names only in its own case.
            values = (
                ("", self.package.element(self.value(right, env)))
                if node.type == "range_clause"
                else ()
            )
        else:
            values = self.values(right, env)
        names = (n for n in left.named_children if n.type == "identifier")
        for i, name in enumerate(names):
            env[_text(name)] = values[i] if i < len(values) else ""

    def values(self, right: Node, env: dict[str, str]) -> tuple[str, ...]:
        expressions = [n for n in right.named_children if n.type != "comment"]
        if len(expressions) == 1 and expressions[0].type == "call_expression":
            return self.call_results(expressions[0], env, 0)
        return tuple(self.value(n, env) for n in expressions)

    def visit(self, node: Node, env: dict[str, str], depth: int = 0) -> None:
        if depth > 100:
            return
        if node.type in _SCOPES:
            env = env.copy()
        if node.type in _FUNCTIONS:
            if _type_parameters(node):
                return
            around = env.copy()  # a closure's types may be ones the function declares
            for key in ("receiver", "parameters", "result"):
                for name, typ in _arguments(node.child_by_field_name(key)):
                    env[name] = "" if typ.lstrip("[]") in around else typ
        if node.type == "type_case":
            self.case(node, env)
        if node.type == "call_expression":
            self.record(node, env)
        for child in node.named_children:
            if child.named_child_count:
                self.visit(child, env, depth + 1)
        self.declaration(node, env)

    def declaration(self, node: Node, env: dict[str, str]) -> None:
        if node.type in {"range_clause", "short_var_declaration", "receive_statement"}:
            self.bind(node, env)
        elif node.type in {"var_spec", "const_spec", "type_spec", "type_alias"}:
            typ = (
                _visible_type(node.child_by_field_name("type"), env)
                if node.type == "var_spec"
                else ""
            )
            for name in node.children_by_field_name("name"):
                env[_text(name)] = typ
        elif (
            node.type == "expression_list"
            and node.parent.type == "type_switch_statement"
            and node == node.parent.child_by_field_name("alias")
        ):
            env[_text(node)] = ""

    def case(self, node: Node, env: dict[str, str]) -> None:
        alias = node.parent.child_by_field_name("alias")
        types = node.children_by_field_name("type")
        if alias:
            env[_text(alias)] = _visible_type(types[0], env) if len(types) == 1 else ""

    def record(self, node: Node, env: dict[str, str]) -> None:
        fn = node.child_by_field_name("function")
        if fn is None or fn.type != "selector_expression":
            return
        method = fn.child_by_field_name("field")
        typ = self.value(fn.child_by_field_name("operand"), env)
        typ = self.package.follow(typ)
        if method and typ in self.package.declared:
            self.sites[method.start_byte] = typ


def declared_shapes(text: str) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
    """What a file's types stand for, and its structs' container fields, for an update to compare.

    Another file's receiver is typed through both, and its code may spell neither. An alias
    is marked ``= B``: it shares the methods of ``B``, a type defined as ``B`` does not.
    """
    if "type" not in text:
        return {}, {}
    package = go_file_facts(text).declared or PackageTypes()
    # A scalar has no methods, so a type defined as one types no call. An alias is kept:
    # another file of the package can declare a type under the built-in's name.
    shapes = {
        name: f"= {typ}" if name in package.aliases else typ
        for name, typ in package.underlying.items()
        if (bare := typ.lstrip("[]"))
        and (name in package.aliases or bare not in _GO.builtin_types)
    }
    return shapes, {key: typ for key, typ in package.fields.items() if typ.startswith("[]")}


class PackageSites:
    """The types Go method calls are made on, for every package of a repository.

    Keeps each package's declarations and the syntax tree of one file, the last asked about.
    """

    def __init__(
        self,
        files_in: Callable[[str], tuple[str, ...]],
        read: Callable[[str], bytes],
        facts: Callable[[str], GoFileFacts],
    ) -> None:
        self._files_in = files_in
        self._read = read
        self._facts = facts
        self._packages: dict[tuple[str, bool], dict[str, PackageTypes]] = {}
        self._path: str | None = None
        self._functions: list[Node] = []
        self._body = _Body(PackageTypes(), {})

    def owner(self, path: str, offset: int) -> str | None:
        """The type whose method the call at *offset* (its method's name) names."""
        if path != self._path:
            self._open(path)
        at = bisect_right(self._functions, offset, key=lambda fn: fn.start_byte) - 1
        if at >= 0 and offset < self._functions[at].end_byte:
            self._body.visit(self._functions.pop(at), {})
        return self._body.sites.get(offset)

    def _open(self, path: str) -> None:
        package = self._package(posixpath.dirname(path), path.endswith("_test.go"))
        root = _source_tree(self._read(path))
        scope = package.get(self._facts(path).package) if root is not None else None
        # A function leaves the list once its calls are read.
        self._functions = (
            [n for n in root.named_children if n.type in _FUNCTIONS] if scope is not None else []
        )
        self._body = _Body(scope or PackageTypes(), {})
        self._path = path

    def _package(self, directory: str, include_tests: bool) -> dict[str, PackageTypes]:
        key = directory, include_tests
        found = self._packages.get(key)
        if found is None:
            found = self._packages[key] = {}
            for path in self._files_in(directory):
                if include_tests or not path.endswith("_test.go"):
                    facts = self._facts(path)
                    if facts.declared is not None:
                        found.setdefault(facts.package, PackageTypes()).add(facts.declared)
        return found
