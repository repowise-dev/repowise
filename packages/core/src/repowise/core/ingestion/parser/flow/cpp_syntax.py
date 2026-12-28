"""C++ names, types and declarators as written, for :mod:`.cpp_body` and :mod:`.cpp`.

Beside the shared :data:`~...type_engine.facts.TRef` forms::

    ("n", name, args, qualifier)   *args* None where no ``<>`` is written. The qualifier is
                                   ``("root",)`` for a leading ``::``
    ("prim", name)                 a built-in type, its words in one order
    ("arr", TRef)                  a pointer or an array
    ("ref", TRef, "&" or "&&")     ("const", TRef)
    ("fn", params, ret)            ("decltype", Expr)
    ("auto",)                      ("val", text)   a template argument that is a value
    ("pack", TRef)                 ``Args...``
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ...type_engine.facts import REST, UNREAD, Param, TRef

ROOT: TRef = ("root",)
AUTO: TRef = ("auto",)
#: The mode of ``...`` as last parameter: any arguments.
ELLIPSIS = "ellipsis"
#: The default of a parameter that has one.
GIVEN = ("given",)

_ABSTRACT = {
    "abstract_pointer_declarator": "arr",
    "abstract_array_declarator": "arr",
    "pointer_declarator": "arr",
    "pointer_type_declarator": "arr",
    "array_declarator": "arr",
}
_REFERENCES = frozenset({"abstract_reference_declarator", "reference_declarator"})
_FUNCTIONS = frozenset({"abstract_function_declarator", "function_declarator"})
_WRAPPERS = frozenset(
    {"parenthesized_declarator", "abstract_parenthesized_declarator", "attributed_declarator"}
    | {"init_declarator", "variadic_declarator"}
)
_LONGS = {
    "signed": "int", "unsigned": "unsigned int", "long": "long", "short": "short",
    "long int": "long", "long long int": "long long", "short int": "short",
}  # fmt: skip
SPECIFIERS = frozenset({"class_specifier", "struct_specifier", "union_specifier", "enum_specifier"})


class Declared(NamedTuple):
    """What one declarator declares."""

    #: The name, None where there is none.
    node: Any
    type: TRef
    #: The declarator of a function, None for a variable.
    function: Any = None


def text(node: Any) -> str:
    """The source of *node*, "" for a part that broken code leaves out."""
    return node.text.decode("utf-8", "replace") if node is not None else ""


def first(node: Any) -> Any:
    """The first part of *node* that is no comment."""
    return next((c for c in node.named_children if c.type != "comment"), None)


def final(node: Any) -> Any:
    """The last part of *node* that is no comment."""
    return next((c for c in reversed(node.named_children) if c.type != "comment"), None)


def child_of(node: Any, *kinds: str) -> Any:
    return next((c for c in node.named_children if c.type in kinds), None)


def unscoped(node: Any) -> Any:
    """*node*, or the last name of it where the parser made up the ``::`` between two names."""
    part = node
    while part is not None and part.type == "qualified_identifier":
        name = part.child_by_field_name("name")
        if any(c.type == "::" and c.is_missing for c in part.children):
            return name or node
        part = name
    return node


def _made_up_scope(node: Any) -> Any:
    """The name that *node* declares where the parser made up a ``::`` in it."""
    while node is not None and node.type != "qualified_identifier":
        inner = node.child_by_field_name("declarator")
        if inner is None and node.type == "reference_declarator":
            inner = final(node)
        node = inner
    return node if node is not None and unscoped(node) is not node else None


def primitive(words: str) -> TRef:
    """A built-in type, whatever order its words are in."""
    held = words.split()
    if len(held) == 1:
        return ("prim", _LONGS.get(words, words))
    kept = [w for w in held if w != "signed" and (w != "int" or len(held) == 1)]
    if "unsigned" in kept:
        kept = ["unsigned", *(w for w in kept if w != "unsigned")]
    if kept in (["unsigned"], []):
        kept = [*kept, "int"]
    return ("prim", " ".join(kept))


def operator_name(node: Any) -> str:
    """``operator==`` without the spaces some write in it."""
    written = "".join(text(node).split())
    word = written.removeprefix("operator")
    return f"operator {word}" if word[:1].isalpha() else written


_TYPES_IN_ERROR = ("identifier", "type_identifier", "qualified_identifier", "primitive_type", "template_function")


class SyntaxReader:
    """Names and types. A subclass reads the expressions and the types defined inside."""

    def expression(self, node: Any) -> Any:
        raise NotImplementedError

    def ahead(self, node: Any) -> None:
        """Take note of ``class T`` written where a type is, which may be what declares it."""

    def defined(self, node: Any, name: str | None = None) -> TRef:
        """The type that the specifier *node* defines."""
        raise NotImplementedError

    # -- Names ---------------------------------------------------------------

    def ref(self, node: Any, qualifier: TRef = None) -> TRef:
        """The name *node* writes, None where it is none."""
        while node is not None:
            kind = node.type
            if kind in ("qualified_identifier", "nested_namespace_specifier"):
                if kind == "nested_namespace_specifier":
                    for part in node.named_children:
                        qualifier = self.ref(part, qualifier)
                    return qualifier
                scope = node.child_by_field_name("scope")
                qualifier = self.ref(scope, qualifier) if scope is not None else ROOT
                node = node.child_by_field_name("name")
            elif kind in ("template_type", "template_function", "template_method"):
                name = node.child_by_field_name("name")
                return ("n", text(name), self.arguments(node.child_by_field_name("arguments")), qualifier)
            elif kind in ("dependent_name", "dependent_type", "pointer_type_declarator"):
                node = first(node)
            elif kind == "operator_name":
                return ("n", operator_name(node), None, qualifier)
            elif kind == "operator_cast":
                return ("n", ".conv", None, qualifier)
            elif kind == "decltype":
                return self.type(node)
            elif kind == "destructor_name":
                return ("n", "".join(text(node).split()), None, qualifier)
            else:
                return ("n", text(node), None, qualifier)
        return None

    def last(self, node: Any) -> Any:
        """The node of the last name in *node*, which is where a call is placed."""
        while node is not None:
            if node.type in ("dependent_name", "dependent_type"):
                node = first(node)
                continue
            inner = node.child_by_field_name("name")
            if inner is None:
                break
            node = inner
        return node

    def arguments(self, node: Any) -> tuple[TRef, ...]:
        """The arguments of a template."""
        read: list[TRef] = []
        for child in node.named_children if node is not None else ():
            kind = child.type
            if kind == "type_descriptor":
                read.append(self.descriptor(child))
            elif kind == "parameter_pack_expansion":
                inner = first(child)
                of = self.descriptor(inner) if inner is not None and inner.type == "type_descriptor" else UNREAD
                read.append(("pack", of))
            elif kind == "qualified_identifier":
                read.append(self.ref(child))
            elif kind != "comment":
                read.append(("val", "".join(text(child).split())))
        return tuple(read)

    # -- Types ---------------------------------------------------------------

    def descriptor(self, node: Any) -> TRef:
        """The type of a ``type_descriptor``: ``const T*``."""
        if node is None:
            return None
        if node.type != "type_descriptor":
            return self.type(node)
        base = self.based(node)
        return self.wrapped(base, node.child_by_field_name("declarator")).type

    def based(self, node: Any) -> TRef:
        """The type in front of the declarators of *node*, with its ``const``."""
        read = self.type(_behind_a_macro(node.child_by_field_name("type")))
        if read is None:
            return None
        for child in node.children:
            if child.type == "type_qualifier" and child.text in (b"const", b"constexpr"):
                return ("const", read)
        return read

    def type(self, node: Any) -> TRef:
        """The type *node* writes, None where nothing is written."""
        if node is None:
            return None
        kind = node.type
        if kind == "type_identifier":
            return ("n", text(node), None, None)
        if kind in ("primitive_type", "sized_type_specifier"):
            return primitive(text(node))
        if kind in ("qualified_identifier", "template_type", "template_function", "dependent_type", "dependent_name"):
            return self.ref(node)
        if kind == "placeholder_type_specifier":
            return AUTO
        if kind in SPECIFIERS:
            if node.child_by_field_name("body") is not None:
                return self.defined(node)
            self.ahead(node)
            return self.ref(node.child_by_field_name("name"))
        if kind == "decltype":
            inner = first(node)
            return AUTO if inner is None or inner.type == "auto" else ("decltype", self.expression(inner))
        if kind == "type_descriptor":
            return self.descriptor(node)
        if kind == "identifier":
            return ("n", text(node), None, None)
        return UNREAD

    # -- Declarators ---------------------------------------------------------

    def wrapped(self, base: TRef, node: Any) -> Declared:
        """What the declarator *node* makes of the type *base*, abstract ones too."""
        made_up = _made_up_scope(node)
        if made_up is not None:
            # ``static MACRO T f()``: the made up scope is the type.
            scope = self._scope_of(made_up, unscoped(made_up))
            base = ("const", scope) if base is not None and base[0] == "const" else scope
        read = base
        while node is not None:
            if node.type in _FUNCTIONS:
                inner = node.child_by_field_name("declarator")
                pointed = self._pointed(inner)
                if inner is not None and pointed is None:
                    return Declared(unscoped(inner), self._returned(node, read), node)
                params = node.child_by_field_name("parameters")
                read = ("fn", tuple(p.type for p in self.parameters(params)), self._returned(node, read))
                node = pointed
            elif node.type in _ABSTRACT or node.type in _REFERENCES or node.type in _WRAPPERS:
                read = _wrapped_in(node, read)
                node = _declarator_in(node)
            else:
                return Declared(unscoped(node), read)
        return Declared(None, read)

    def _scope_of(self, node: Any, name: Any) -> TRef:
        """What stands in front of *name* in the name *node*."""
        scope: TRef = None
        while node != name:
            written = node.child_by_field_name("scope")
            scope = self.ref(written, scope) if written is not None else ROOT
            node = node.child_by_field_name("name")
        return scope

    @staticmethod
    def _pointed(node: Any) -> Any:
        """What stands behind the ``*`` in ``(*name)`` or ``(T::*name)``, None for the name of
        a function."""
        if node is None or node.type not in ("parenthesized_declarator", "abstract_parenthesized_declarator"):
            return None
        inner = first(node)
        while inner is not None and inner.type == "qualified_identifier":
            inner = inner.child_by_field_name("name")
        if inner is not None and inner.type == "pointer_type_declarator":
            return final(inner)
        if inner is None or not inner.type.endswith(("pointer_declarator", "reference_declarator")):
            return None
        return inner.child_by_field_name("declarator") or final(inner)

    def _returned(self, node: Any, base: TRef) -> TRef:
        """The return type of a function declarator, with ``-> T`` read."""
        trailing = child_of(node, "trailing_return_type")
        written = first(trailing) if trailing is not None else None
        return self.descriptor(written) if written is not None else base

    def parameters(self, node: Any) -> tuple[Param, ...]:
        read: list[Param] = []
        for child in node.children if node is not None else ():
            kind = child.type
            if kind == "...":
                read.append(Param("", None, ELLIPSIS))
            if not kind.endswith("parameter_declaration"):
                continue
            declarator = child.child_by_field_name("declarator")
            made_up = _made_up_scope(declarator)
            if made_up is not None:
                # ``T a MACRO(, U b)``: the made up scope is the parameter.
                read.append(Param(text(made_up.child_by_field_name("scope")), self.based(child)))
                continue
            made = self.wrapped(self.based(child), declarator)
            t, mode = made.type, None
            if kind.startswith("variadic"):
                t = _unpacked(t)
                mode = REST
            named = made.node is not None and made.node.type in ("identifier", "type_identifier")
            default = GIVEN if kind.startswith("optional") else None
            read.append(Param(text(made.node) if named else "", t, mode, default))
        if len(read) == 1 and read[0] == Param("", ("prim", "void")):
            return ()
        return tuple(read)


def _wrapped_in(node: Any, read: TRef) -> TRef:
    """What the pointer, array, reference or pack *node* makes of *read*."""
    shape = _ABSTRACT.get(node.type)
    if shape is not None:
        fixed = any(c.type == "type_qualifier" and c.text == b"const" for c in node.children)
        return ("const", (shape, read)) if fixed else (shape, read)
    if node.type in _REFERENCES:
        return ("ref", read, "&&" if any(c.type == "&&" for c in node.children) else "&")
    return ("pack", read) if node.type == "variadic_declarator" else read


def _declarator_in(node: Any) -> Any:
    """The declarator that *node* is written around."""
    inner = node.child_by_field_name("declarator")
    if inner is not None or node.type == "abstract_array_declarator":
        return inner
    return next((c for c in node.named_children if c.type not in ("type_qualifier", "comment")), None)


def _behind_a_macro(node: Any) -> Any:
    """The type written after *node* where the grammar took a macro for the type (``API_MACRO T f()``)."""
    if node is None or node.type != "type_identifier":
        return node
    after = node.next_sibling
    if after is None or after.type != "ERROR" or after.child_count != 1:
        return node
    held = after.children[0]
    return held if held.type in _TYPES_IN_ERROR else node


def _unpacked(ref: TRef) -> TRef:
    """*ref* without the ``...`` in it."""
    if ref is None or ref[0] not in ("pack", "ref", "const", "arr"):
        return ref
    return ref[1] if ref[0] == "pack" else (ref[0], _unpacked(ref[1]), *ref[2:])
