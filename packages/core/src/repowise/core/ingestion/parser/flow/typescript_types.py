"""What TypeScript writes as types, as the forms the front end evaluates.

``("n", name, args, qualifier)`` is a type by its name, ``("tvar", owner, name)`` a type
parameter and ``("object", number)`` a type written out in braces. The rest are named
after what they write: ``tunion``, ``tinter``, ``tarray``, ``ttuple``, ``tfn``, ``tnew``,
``tlit``, ``tprim``, ``tpred``, ``typeof``, ``tindex``, ``tkeyof``, ``tmapped``,
``timport``. A type that is written in any other form is ``("unread",)``.
"""

from __future__ import annotations

from typing import Any

from ...type_engine.facts import REST, UNREAD, Expr, Param
from .typescript_scope import Block, Function, TsUnit, literal_text, named, text

#: Types whose value is their one child's.
_WRAPPERS = frozenset(
    {"type_annotation", "parenthesized_type", "constraint", "default_type", "readonly_type"}
)
_LITERALS = {"string": "string", "number": "number", "true": "boolean", "false": "boolean"}


class TypeReader:
    """Reads types where they stand."""

    unit: TsUnit
    block: Block
    fn: Function

    #: How many generic function types are being read, one in another.
    _generic = 0

    def value_name(self, name: str) -> Expr:
        raise NotImplementedError

    def type_members(self, node: Any) -> Expr:
        """The type whose members *node* (an ``object_type``) writes."""
        raise NotImplementedError

    def type(self, node: Any) -> Expr:
        """The type *node* writes, None where nothing is written."""
        while node is not None and node.type in _WRAPPERS:
            inner = named(node)
            if not inner:
                return UNREAD
            node = inner[-1]
        if node is None:
            return None
        reader = getattr(self, f"_type_{node.type}", None)
        made: Expr = reader(node) if reader is not None else UNREAD
        return made

    def type_arguments(self, node: Any) -> tuple[Expr, ...]:
        """The ``<A, B>`` of *node*."""
        held = node.child_by_field_name("type_arguments")
        return tuple(map(self.type, named(held))) if held is not None else ()

    def _type_type_identifier(self, node: Any) -> Expr:
        return self._type_named(text(node))

    def _type_named(self, name: str) -> Expr:
        block: Block | None = self.block
        while block is not None:
            if name in block.types:
                return block.types[name]
            block = block.up
        self.named_as_type(name)
        return ("n", name, (), None)

    def named_as_type(self, name: str) -> None:
        """Hook: a type is written by *name*, which no block declares as one."""

    _type_identifier = _type_type_identifier

    def _type_nested_type_identifier(self, node: Any) -> Expr:
        inner = named(node)
        return ("n", text(inner[-1]), (), self.type(inner[0]))

    _type_nested_identifier = _type_member_expression = _type_nested_type_identifier

    def _type_call_expression(self, node: Any) -> Expr:
        """``import('x').Y``, whose head the grammar reads as a call."""
        args = node.child_by_field_name("arguments")
        inner = named(args) if args is not None else []
        if node.child_by_field_name("function").type != "import" or not inner:
            return UNREAD
        return ("timport", text(inner[0]).strip("'\"`"))

    def _type_generic_type(self, node: Any) -> Expr:
        base, args = self.type(named(node)[0]), self.type_arguments(node)
        if base is not None and base[0] == "n":
            return ("n", base[1], args, base[3])
        return ("tapp", base, args)

    def _type_predefined_type(self, node: Any) -> Expr:
        return ("tprim", text(node))

    def _type_this_type(self, _node: Any) -> Expr:
        return self._type_named("this")

    def _type_literal_type(self, node: Any) -> Expr:
        inner = named(node)[0]
        if inner.type in ("null", "undefined"):
            return ("null",)
        kind = _LITERALS.get(inner.type)
        written = literal_text(inner) if kind == "string" else text(inner)
        return ("tlit", kind, written) if kind is not None else UNREAD

    def _type_undefined(self, _node: Any) -> Expr:
        return ("null",)

    def _type_template_literal_type(self, node: Any) -> Expr:
        for part in named(node):
            if part.type == "template_type":
                self.type(named(part)[0])
        return ("tprim", "string")

    def _type_union_type(self, node: Any) -> Expr:
        return ("tunion", tuple(map(self.type, named(node))))

    def _type_intersection_type(self, node: Any) -> Expr:
        return ("tinter", tuple(map(self.type, named(node))))

    def _type_array_type(self, node: Any) -> Expr:
        return ("tarray", self.type(named(node)[0]))

    def _type_tuple_type(self, node: Any) -> Expr:
        held = []
        for part in named(node):
            if part.type == "rest_type":
                return ("tarray", ("tindex", self.type(named(part)[0]), ("tprim", "number")))
            labelled = part.type in ("required_parameter", "optional_parameter")
            held.append(self.type(part.child_by_field_name("type") if labelled else part))
        return ("ttuple", tuple(held))

    def _type_optional_type(self, node: Any) -> Expr:
        return self.type(named(node)[0])

    def _type_object_type(self, node: Any) -> Expr:
        first = next(iter(named(node)), None)
        if first is not None and first.type == "index_signature":
            clause = next((c for c in named(first) if c.type == "mapped_type_clause"), None)
            if clause is not None:
                return self._mapped(clause, first.child_by_field_name("type"))
        return self.type_members(node)

    def _mapped(self, clause: Any, value: Any) -> Expr:
        """``{ [K in keyof T]: V }``: a *T* where V is its own ``T[K]``, a record of V
        elsewhere."""
        name, over = text(clause.child_by_field_name("name")), clause.child_by_field_name("type")
        outer = self.block.types.get(name)
        self.block.types[name] = UNREAD
        held = self.type(value)
        if outer is None:
            del self.block.types[name]
        else:
            self.block.types[name] = outer
        source = self.type(named(over)[0]) if over.type == "index_type_query" else None
        if source is not None and held == ("tindex", source, UNREAD):
            return source
        return ("tmapped", held)

    def _type_function_type(self, node: Any) -> Expr:
        self._generic += 1
        block = Block(self.unit, self.fn, self.block, node)
        outer, self.block = self.block, block
        bounds = self.type_parameters(node, f"~{self._generic}")
        params = self.signature_params(node.child_by_field_name("parameters"))
        returned = node.child_by_field_name("return_type") or node.child_by_field_name("type")
        ret = self.type(returned)
        self.block = outer
        self._generic -= 1
        return ("tfn", tuple((p.name, p.mode, p.type) for p in params), ret, bounds)

    def _type_constructor_type(self, node: Any) -> Expr:
        made = self._type_function_type(node)
        return ("tnew", made[1], made[2]) if made is not None else None

    def _type_type_query(self, node: Any) -> Expr:
        inner = named(node)[0]
        return ("typeof", self._queried(inner))

    def _queried(self, node: Any) -> Expr:
        if node.type == "identifier":
            self.named_in(node)
            return self.value_name(text(node))
        if node.type in ("member_expression", "nested_identifier"):
            inner = named(node)
            return ("attr", self._queried(inner[0]), text(inner[-1]))
        if node.type == "call_expression" and node.child_by_field_name("function").type == "import":
            given = named(node.child_by_field_name("arguments"))
            module = literal_text(given[0]) if given else None
            return ("import", module, None) if module is not None else None
        return None

    def _type_index_type_query(self, node: Any) -> Expr:
        return ("tkeyof", self.type(named(node)[0]))

    def _type_lookup_type(self, node: Any) -> Expr:
        inner = named(node)
        return ("tindex", self.type(inner[0]), self.type(inner[-1]))

    def _type_type_predicate(self, node: Any) -> Expr:
        subject = text(node.child_by_field_name("name"))
        return ("tpred", subject, self.type(node.child_by_field_name("type")), False)

    def _type_type_predicate_annotation(self, node: Any) -> Expr:
        return self.type(named(node)[0])

    def _type_asserts(self, node: Any) -> Expr:
        inner = named(node)[0]
        if inner.type != "type_predicate":
            return ("tprim", "void")
        made = self._type_type_predicate(inner)
        return (*made[:3], True) if made is not None else None

    _type_asserts_annotation = _type_type_predicate_annotation

    # -- Parameters --------------------------------------------------------

    def type_parameters(self, node: Any, owner: str | int) -> tuple[tuple[str, Expr, Expr], ...]:
        """The type parameters of *node*, put in scope. Per one, its name, what it extends
        and what it is where nobody says."""
        held = node.child_by_field_name("type_parameters")
        if held is None:
            return ()
        params = [p for p in named(held) if p.type == "type_parameter"]
        names = [text(p.child_by_field_name("name")) for p in params]
        for name in names:
            self.block.types[name] = ("tvar", owner, name)
        return tuple(
            (
                name,
                self.type(param.child_by_field_name("constraint")),
                self.type(param.child_by_field_name("value")),
            )
            for name, param in zip(names, params, strict=True)
        )

    def signature_params(self, node: Any) -> tuple[Param, ...]:
        """The parameters of a function that has no body here."""
        made = []
        for param in named(node):
            pattern = param.child_by_field_name("pattern") or param
            if pattern.type == "this":
                continue
            made.append(
                Param(
                    parameter_name(pattern),
                    self.type(param.child_by_field_name("type")),
                    parameter_mode(param, pattern),
                )
            )
        return tuple(made)


def parameter_name(pattern: Any) -> str:
    """The name of a parameter, "" for one that comes apart."""
    if pattern.type in ("rest_pattern", "assignment_pattern"):
        pattern = named(pattern)[0]
    return text(pattern) if pattern.type == "identifier" else ""


def parameter_mode(param: Any, pattern: Any) -> str | None:
    if pattern.type == "rest_pattern":
        return REST
    left_out = param.type == "optional_parameter" or param.child_by_field_name("value") is not None
    return "?" if left_out or pattern.type == "assignment_pattern" else None
