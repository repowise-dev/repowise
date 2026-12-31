"""Signature building for parsed symbols."""

from __future__ import annotations

import re

from tree_sitter import Node

from ..lang_helpers import swift
from .helpers import node_text


def _type_parameter_decl(def_node: Node, src: str) -> str:
    """PEP 695 type parameters of a Python ``def`` or ``class``, brackets included.

    The Python grammar keeps ``type_parameter`` as an unfielded child between the
    name and the parameter list, so a signature built from the name alone drops
    the type variables the body then uses.
    """
    for child in def_node.children:
        if child.type == "type_parameter":
            return node_text(child, src)
    return ""


#: The name a header gives a declaration for Swift. The grammar does not see it: the macros
#: of Objective-C are blanked before it reads the file.
_SWIFT_NAME_RE = re.compile(rb"\bNS_SWIFT_NAME\((?:[^()]|\([^()]*\))*\)")
_SWIFT_NAME_OF_TYPE_RE = re.compile(_SWIFT_NAME_RE.pattern + rb"[^;@}]*@(?:interface|protocol)\s+$")
#: How far in front of the name of a type its macros are looked for.
_BEFORE_TYPE = 300


def _objc_member(
    node_type: str, name: str, def_node: Node, src: str, written: bytes
) -> str | None:
    """A method or a property as Objective-C declares it, with its type, and a type that
    has another name in Swift with that."""
    start, end = def_node.start_byte, def_node.end_byte
    if node_type == "property_declaration":
        return " ".join(node_text(def_node, src).split())
    if node_type in ("class_interface", "protocol_declaration"):
        at = next((c.start_byte for c in def_node.children if c.type == "identifier"), start)
        renamed = _SWIFT_NAME_OF_TYPE_RE.search(written[max(0, at - _BEFORE_TYPE) : at])
        return f"{name} {_swift_name(renamed)}" if renamed is not None else None
    if node_type not in ("method_declaration", "method_definition"):
        return None
    given = next((c for c in def_node.children if c.type == "method_type"), None)
    shown = " ".join(node_text(given, src).split()) if given is not None else ""
    renamed = _SWIFT_NAME_RE.search(written[start:end]) if node_type == "method_declaration" else None
    behind = f" {_swift_name(renamed)}" if renamed is not None else ""
    return f"{node_text(def_node.children[0], src)} {shown}{name}{behind}"


def _swift_name(found: re.Match[bytes]) -> str:
    text = found[0].decode("utf-8", "replace")
    return text[: text.rindex(")") + 1]


def build_signature(
    node_type: str,
    name: str,
    params_text: str,
    def_node: Node,
    src: str,
    *,
    language: str | None = None,
    written: bytes = b"",
) -> str:
    """Build a human-readable signature string. *written*: the file before its source was
    prepared for the grammar."""

    # Helper: try multiple field names for "return type", fall back gracefully.
    def _ret(fields: tuple[str, ...], node: Node | None = None) -> str:
        for f in fields:
            n = (node or def_node).child_by_field_name(f)
            if n is not None:
                text = node_text(n, src)
                # TypeScript/JavaScript's return_type is a type_annotation
                # node whose text already carries a leading colon (": string"),
                # unlike Python ("int"), Rust ("i32"), or Go ("string"). Strip
                # it so we never emit a doubled " -> : type".
                if text.startswith(":"):
                    text = text[1:].lstrip()
                return f" -> {text}"
        return ""

    if (
        language == "csharp"
        and (member := _csharp_member_signature(node_type, name, def_node, src)) is not None
    ):
        return member

    if language == "objectivec" and (shown := _objc_member(node_type, name, def_node, src, written)) is not None:
        return shown
    if language == "swift" and node_type in swift.CALLABLE_NODES:
        keyword = "" if node_type == "subscript_declaration" else "function "
        shown = swift.returned_type(def_node, written)
        return f"{keyword}{name}{swift.parameter_list(def_node, written)}{shown and f' -> {shown}'}"
    if node_type == "function_definition":
        # C/C++ share this node name with Python but expose the declared type
        # through ``type`` rather than ``return_type``.
        if def_node.child_by_field_name("type") is not None:
            return f"{name}{params_text}{_ret(('type',))}"
        # Detect async via child "async" keyword (tree-sitter-python >= 0.23)
        prefix = "async " if any(c.type == "async" for c in def_node.children) else ""
        type_parameters = _type_parameter_decl(def_node, src)
        return f"{prefix}def {name}{type_parameters}{params_text}{_ret(('return_type',))}"

    def _type_params(fields: tuple[str, ...]) -> str:
        for f in fields:
            n = def_node.child_by_field_name(f)
            if n is not None:
                return node_text(n, src)
        return ""
    if node_type in ("function_item", "function_signature_item"):
        # Rust: return_type field. A bodiless ``function_signature_item`` carries
        # the same ``name`` / ``parameters`` / ``return_type`` fields, so it
        # takes this branch rather than the bare-name fallback at the end.
        return (
            f"fn {name}{_type_params(('type_parameters',))}{params_text}"
            f"{_ret(('return_type',))}"
        )
    if node_type in ("function_declaration", "generator_function_declaration") or (
        # TS overload signature; Dart's same-named node has no ``parameters`` field.
        node_type == "function_signature" and def_node.child_by_field_name("parameters")
    ):
        # TS/JS use return_type; Go uses result
        returns = _ret(("return_type", "result")) or _kotlin_return(def_node, src)
        params = _type_params(("type_parameters", "type_parameter_list"))
        return f"function {_kotlin_receiver(def_node, src)}{name}{params}{params_text}{returns}"
    if node_type == "function_signature":
        # Dart: the return type is the unfielded nodes ahead of the name.
        name_node = def_node.child_by_field_name("name")
        returns = ""
        for child in def_node.children if name_node is not None else ():
            if child == name_node:
                break
            returns += node_text(child, src)
        return f"{name}{params_text} -> {returns}" if returns else f"{name}{params_text}"
    if node_type == "getter_signature":
        # Dart: the return type is the nodes ahead of ``get``. A getter takes no
        # parameters, so it reads ``name -> Type``, with no parameter list.
        returns = ""
        for child in def_node.children:
            if child.type == "get":
                break
            returns += node_text(child, src)
        return f"{name} -> {returns}" if returns else name
    if node_type in ("class_definition", "class_declaration", "abstract_class_declaration"):
        base = f"class {name}{_type_parameter_decl(def_node, src)}"
        if params_text:
            base += params_text
        return base
    if node_type == "extension_declaration":
        found_on = False
        extended = ""
        for child in def_node.children:
            if child.type == "on":
                found_on = True
                continue
            if found_on and child.type not in ("extension_body", ";"):
                extended = node_text(child, src).strip()
                break
        return f"extension {name} on {extended}" if extended else f"extension {name}"
    if node_type == "interface_declaration":
        return f"interface {name}"
    if node_type == "annotation_type_declaration":
        return f"@interface {name}"
    if node_type == "annotation_type_element_declaration":
        # Java: an element takes no arguments and its declared type is what it returns.
        return f"{name}(){_ret(('type',))}"
    if node_type == "type_alias_declaration":
        return f"type {name}"
    if node_type == "type_alias" and any(c.type == "typealias" for c in def_node.children):
        # Kotlin: keep the aliased type, which a call through the alias constructs.
        target = def_node.children[-1]
        return f"typealias {name} = {node_text(target, src)}"
    if node_type == "enum_declaration":
        return f"enum {name}"
    if node_type == "trigger_declaration":
        # Apex: the sObject and the DML events are the trigger's whole contract.
        sobject = def_node.child_by_field_name("object")
        events = ", ".join(
            node_text(e, src) for e in def_node.children_by_field_name("events") if e.is_named
        )
        on = f" on {node_text(sobject, src)}" if sobject is not None else ""
        return f"trigger {name}{on} ({events})"
    if node_type in ("method_definition", "method_signature"):
        # TypeScript/JavaScript class method
        return f"{name}{params_text}{_ret(('return_type',))}"
    if node_type == "method_elem":
        # A method a Go interface asks for.
        return f"{name}{params_text}{_ret(('result',))}"
    if node_type == "method_declaration":
        recv_node = def_node.child_by_field_name("receiver")
        declared_type_fields = ("type", "returns")
        if recv_node is None and any(
            def_node.child_by_field_name(field) is not None for field in declared_type_fields
        ):
            # Java/C#: the declared type is the return type; there is no method keyword.
            return f"{name}{params_text}{_ret(declared_type_fields)}"
        # Go method: include receiver text and result type. A PHP method lands
        # here too and names its declared type ``return_type``.
        recv_text = node_text(recv_node, src) if recv_node else ""
        recv_prefix = f"{recv_text} " if recv_text else ""
        return f"func {recv_prefix}{name}{params_text}{_ret(('result', 'return_type'))}"
    if node_type in ("struct_item", "struct_specifier"):
        return f"struct {name}"
    if node_type in ("enum_item", "enum_specifier"):
        return f"enum {name}"
    if node_type == "trait_item":
        return f"trait {name}"
    if node_type == "impl_item":
        return f"impl {name}"
    if node_type in ("class_specifier",):
        return f"class {name}"
    if node_type in ("assignment", "variable_declarator"):
        # Module-level constant/variable: the signature IS the assignment —
        # the verbatim line answers "what is the default value of X" without
        # a follow-up source read. First line only, bounded; multi-line
        # values (dicts, arrays) stay reachable via get_symbol.
        text = node_text(def_node, src)
        first_line = text.splitlines()[0].strip() if text else name
        if len(first_line) > 160:
            first_line = first_line[:157] + "..."
        return first_line
    if node_type == "typealias_declaration":
        # Swift: with the aliased type, as Kotlin above.
        word = next((c for c in def_node.children if c.type == "typealias"), def_node)
        return " ".join(written[word.start_byte : def_node.end_byte].decode("utf-8", "replace").split())
    if node_type == "init_declaration":
        return _swift_init_signature(def_node, src, written)
    if node_type in ("lexical_declaration", "assignment_expression", "public_field_definition"):
        # Arrow function assigned to const/let, a function assigned to a
        # property (``obj.f = (a) => ...``), or a TS class field holding one.
        # params_text is either "(a, b)" (formal_parameters) or a bare
        # identifier "x" (unparenthesized single-param arrow: x => ...).
        from ..parser_helpers import _bound_function_value  # parser_helpers imports this package

        if params_text and not params_text.startswith("("):
            params_text = f"({params_text})"
        # The return type is on the function value, not on the binding.
        value = _bound_function_value(def_node, name, src)
        return f"{name}{params_text}{_ret(('return_type',), value) if value else ''}"
    # Fallback
    return f"{name}{params_text}"


def _csharp_member_signature(node_type: str, name: str, node: Node, src: str) -> str | None:
    """Keep the declared type of a C# field or property without reading its body."""
    if node_type == "property_declaration":
        declared_type = node.child_by_field_name("type")
    elif node_type == "field_declaration":
        declaration = next(
            (child for child in node.named_children if child.type == "variable_declaration"), None
        )
        declared_type = declaration.child_by_field_name("type") if declaration else None
    else:
        return None
    return f"{name} -> {node_text(declared_type, src)}" if declared_type is not None else None


def _kotlin_receiver(def_node: Node, src: str) -> str:
    """``<T> List<T>.`` for a Kotlin extension function; ``""`` without a receiver.

    tree-sitter-kotlin leaves the receiver type (and a generic extension's
    ``type_parameters``) as unfielded children between ``fun`` and the ``.``
    before the name, so a ``.`` there is what marks an extension.
    """
    name_node = def_node.child_by_field_name("name")
    parts: list[str] = []
    after_fun = False
    for child in def_node.children:
        if child == name_node:
            break
        if child.type == "fun":
            after_fun = True
        elif child.type == "." and after_fun and parts:
            return " ".join(parts) + "."
        elif after_fun:
            parts.append(node_text(child, src))
    return ""


def _swift_init_signature(def_node: Node, src: str, written: bytes) -> str:
    """``init?(x: Int = 0)``: ``init``, its failable mark and its parameter list."""
    mark = ""
    for child in def_node.children:
        if child.type == "(":
            break
        if child.type in ("?", "bang"):
            mark = node_text(child, src)
    return f"init{mark}{swift.parameter_list(def_node, written)}"


def _kotlin_return(def_node: Node, src: str) -> str:
    """`` -> T`` for a Kotlin function: the unfielded type after ``(..):``."""
    after_parameters = False
    colon = False
    for child in def_node.children:
        if child.type == "function_value_parameters":
            after_parameters = True
        elif after_parameters and child.type == ":":
            colon = True
        elif colon:
            return f" -> {node_text(child, src)}"
        elif after_parameters:
            return ""
    return ""
