"""TypeScript and JavaScript expressions as the forms the engine evaluates
(:mod:`...type_engine.languages.typescript`)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ...type_engine.facts import Expr
from ...type_engine.limits import MAX_NESTING
from .chains import DefinedChainReader
from .definitions import State
from .typescript_scope import Block, Function, TsUnit, Var, literal_text, named, text
from .typescript_types import TypeReader

#: Functions written as a value.
FUNCTION_VALUES = frozenset({"arrow_function", "function_expression", "generator_function"})
#: Arguments that take their own types from the parameter they go to.
_CONTEXTUAL = FUNCTION_VALUES | {"object", "array"}
#: Nodes whose value is their one child's.
_WRAPPERS = frozenset({"parenthesized_expression", "satisfies_expression"})
_LITERALS = {
    "string": "string",
    "template_string": "string",
    "number": "number",
    "true": "boolean",
    "false": "boolean",
    "regex": "RegExp",
}
#: Operators that give a boolean.
_TESTS = frozenset({"==", "===", "!=", "!==", "<", ">", "<=", ">=", "instanceof", "in"})
#: A longer text picks no overload and names no property.
_SHORT_TEXT = 40


def unwrapped(node: Any) -> Any:
    """*node* without what does not change what it is."""
    while node is not None and node.type in ("parenthesized_expression", "non_null_expression"):
        inner = named(node)
        if len(inner) != 1:
            break
        node = inner[0]
    return node


def property_name(node: Any) -> str | None:
    """The name of a property as written in a class or object, None for a computed one."""
    if node.type == "computed_property_name":
        inner = named(node)
        if len(inner) == 1 and text(inner[0]).startswith("Symbol."):
            return f"[{text(inner[0])}]"
        return literal_text(inner[0]) if len(inner) == 1 else None
    return literal_text(node) if node.type == "string" else text(node)


#: What hands a member over by its name: ``use(ns.handler)``, ``{ run: this.run }``.
_HANDED_OVER = frozenset({"arguments", "array", "pair", "assignment_expression"})


class ExpressionReader(DefinedChainReader, TypeReader):
    """Reads the expressions of one unit where they stand, in the state there."""

    CALL = "call_expression"
    LINKS = frozenset(
        {"call_expression", "member_expression", "subscript_expression", "non_null_expression"}
    )
    unit: TsUnit

    def __init__(self, unit: TsUnit, fn: Function, block: Block) -> None:
        self.unit = unit
        self.fn = fn
        self.block = block

    @property
    def state(self) -> State:
        return self.fn.state

    # -- Names -------------------------------------------------------------

    def variable(self, name: str) -> tuple[Block, Var] | None:
        """The variable *name* is here, None for a name of no block."""
        block: Block | None = self.block
        while block is not None:
            var = block.names.get(name)
            if var is not None:
                return block, var
            block = block.up
        return None

    def name(self, name: str) -> Expr:
        """What *name* is as a value."""
        found = self.variable(name)
        if found is None or found[0].unit is not self.unit:
            ids = self.state.names.get(f"~{name}")
            return ("use", ids) if ids is not None else self.outer_name(name, found)
        block, var = found
        if var.fixed is not None:
            return var.fixed
        if not var.shared and (block.function is self.fn or not var.mutable):
            ids = self.state.names.get(var.key)
            if ids is not None:
                return ("use", ids)
        if var.captured is None:
            var.captured = self.unit.define(None)
            self.unit.captured.append(var)
        return ("use", (var.captured,))

    def outer_name(self, name: str, found: tuple[Block, Var] | None) -> Expr:
        """A name that this unit does not declare: the module's, or nobody's."""
        if found is not None and found[1].fixed is not None:
            return found[1].fixed
        if name == "undefined":
            return ("null",)
        if found is None or found[0].up is None:
            return ("global", name)
        # What a block of the module declares is its own, unless it is a namespace.
        place = found[0].place
        return ("attr", ("object", place), name) if place is not None else None

    def value_name(self, name: str) -> Expr:
        found = self.variable(name)
        # A module's own names are found by name wherever the type is read.
        return self.outer_name(name, found) if found and found[0].up is None else self.name(name)

    def path(self, node: Any) -> str | None:
        """What :class:`State` knows ``a`` or ``a.b.c`` by, None for any other expression."""
        node = unwrapped(node)
        if node.type == "identifier":
            found = self.variable(text(node))
            if found is None or found[0].unit is not self.unit:
                return f"~{text(node)}"
            return found[1].key if not found[1].shared else None
        if node.type == "this":
            return "this"
        if node.type == "member_expression":
            head = self.path(node.child_by_field_name("object"))
            return f"{head}.{text(node.child_by_field_name('property'))}" if head else None
        return None

    def assign_name(self, name: str, value: Expr) -> None:
        """``name = value``."""
        found = self.variable(name)
        if found is None or found[0].unit is not self.unit:
            number = self.unit.define(value)
            if found is None or found[0].up is None:
                self.assigned_global(name, number)
            self.state.names.pop(f"~{name}", None)
            return
        block, var = found
        if var.declared is not None:
            value = ("declared", var.declared, value)
        self.bind(var, value, here=block.function is self.fn)

    def bind(self, var: Var, value: Expr, *, here: bool = True) -> int:
        number = self.unit.define(value)
        var.held.append(number)
        if not var.mutable and var.fixed is None:
            var.fixed = self._awaited_import(value)
        if here and not var.shared:
            self.state.bind(var.key, (number,))
            self.unit.log.append((var.key, number))
        return number

    def _awaited_import(self, value: Expr) -> Expr:
        """The import that ``await import("./a")``, or a part of it, comes to."""
        name = None
        if value is not None and value[0] == "attr":
            _, value, name = value
            if value is not None and value[0] == "use" and len(value[1]) == 1:
                value = self.unit.defs[value[1][0]]
        if value is None or value[0] != "await" or value[1] is None or value[1][0] != "promised":
            return None
        held = value[1][1]
        return ("import", held[1], name) if held is not None and held[0] == "import" else None

    def assigned_global(self, name: str, number: int) -> None:
        """Hook: a name of the module was assigned."""

    # -- Expressions -------------------------------------------------------

    def read(self, node: Any, wanted: Expr = None) -> Expr:
        """What *node* is. *wanted* is the type its place asks for, where one does: a
        written one, or a parameter (``argof``), property (``propof``), element
        (``elemof``) or result (``retof``) of what is around it."""
        if node is None or self.unit.depth >= MAX_NESTING:
            return None
        self.unit.depth += 1
        try:
            kind = node.type
            if kind in _WRAPPERS:
                return self.read(named(node)[0], wanted)
            if kind in _LITERALS:
                return self._literal(node, kind)
            reader: Callable[[Any, Expr], Expr] | None = getattr(self, f"_read_{kind}", None)
            if reader is not None:
                return reader(node, wanted)
            for child in named(node):
                self.read(child)
            return None
        finally:
            self.unit.depth -= 1

    def _literal(self, node: Any, kind: str) -> Expr:
        if kind == "template_string":
            for child in node.named_children:
                if child.type == "template_substitution":
                    self.read(named(child)[0])
        if kind in ("string", "template_string"):
            held = literal_text(node)
            return ("lit", "string", held) if held is not None and len(held) <= _SHORT_TEXT else ("lit", "string")
        return ("lit", _LITERALS[kind], text(node)) if kind != "regex" else ("lit", "RegExp")

    def _read_identifier(self, node: Any, _wanted: Expr) -> Expr:
        self.named_in(node)
        return self.name(text(node))

    _read_shorthand_property_identifier = _read_identifier

    def _read_null(self, _node: Any, _wanted: Expr) -> Expr:
        return ("null",)

    _read_undefined = _read_null

    def _read_this(self, _node: Any, _wanted: Expr) -> Expr:
        return self.fn.this

    def _read_super(self, _node: Any, _wanted: Expr) -> Expr:
        this = self.fn.this
        return ("super", *this[1:]) if this is not None and this[0] == "this" else None

    def _read_member_expression(self, node: Any, _wanted: Expr) -> Expr:
        value = self.attribute(node)
        parent, held = node.parent, node.child_by_field_name("object")
        if parent.type in _HANDED_OVER and held.type in ("identifier", "this"):
            self.site(node.child_by_field_name("property"), ("named", value))
        return value

    def attribute(self, node: Any) -> Expr:
        name = text(node.child_by_field_name("property"))
        if name == "exports" and text(node) == "module.exports" and self.variable("module") is None:
            return ("global", "exports")
        held = self.read(node.child_by_field_name("object"))
        if self.unit.dotted:
            path = self.path(node)
            if path is not None and path in self.state.names:
                return ("use", self.state.names[path])
        return ("attr", held, name) if held is not None else None

    def _read_subscript_expression(self, node: Any, _wanted: Expr) -> Expr:
        index = node.child_by_field_name("index")
        held, key = self.read(node.child_by_field_name("object")), self.read(index)
        name = literal_text(index)
        return ("attr", held, name) if name is not None else ("item", held, key)

    def _read_as_expression(self, node: Any, wanted: Expr) -> Expr:
        inner = named(node)
        if len(inner) < 2:  # ``as const``
            return self.read(inner[0], wanted)
        written = self.type(inner[1])
        return ("cast", written, self.read(inner[0], written))

    def _read_type_assertion(self, node: Any, _wanted: Expr) -> Expr:
        inner = named(node)
        written = self.type(named(inner[0])[0])
        return ("cast", written, self.read(inner[-1], written))

    def _read_non_null_expression(self, node: Any, wanted: Expr) -> Expr:
        return ("nonnull", self.read(named(node)[0], wanted))

    def _read_await_expression(self, node: Any, _wanted: Expr) -> Expr:
        return ("await", self.read(named(node)[0]))

    def _read_yield_expression(self, node: Any, _wanted: Expr) -> Expr:
        inner = named(node)
        value = self.read(inner[0]) if inner else ("null",)
        whole = any(c.type == "*" for c in node.children)
        self.fn.yields.append(("each", value, False) if whole else value)
        return None

    def _read_sequence_expression(self, node: Any, wanted: Expr) -> Expr:
        *before, last = named(node)
        for part in before:
            self.read(part)
        return self.read(last, wanted)

    def _read_unary_expression(self, node: Any, _wanted: Expr) -> Expr:
        self.read(node.child_by_field_name("argument"))
        operator = text(node.child_by_field_name("operator"))
        kind = {"!": "boolean", "delete": "boolean", "typeof": "string", "void": None}.get(operator, "number")
        return ("lit", kind) if kind is not None else ("null",)

    def _read_update_expression(self, node: Any, _wanted: Expr) -> Expr:
        target = node.child_by_field_name("argument")
        self.read(target)
        if target.type == "identifier":
            self.assign_name(text(target), ("lit", "number"))
        return ("lit", "number")

    def _read_binary_expression(self, node: Any, wanted: Expr) -> Expr:
        operator = node.child_by_field_name("operator").type
        first, second = node.child_by_field_name("left"), node.child_by_field_name("right")
        left = self.read(first, wanted if operator in ("||", "??") else None)
        if operator not in ("&&", "||", "??"):
            right = self.read(second)
            return ("lit", "boolean") if operator in _TESTS else ("binary", operator, left, right)
        before = self.state
        if operator != "??":
            self.fn.state = self.assume(first, operator == "&&")
        else:
            self.fn.state = before.copy()
        logged = len(self.unit.log)
        right = self.read(second, wanted)
        self._leave_part(before, logged)
        return ("logic", operator, left, right)

    def _leave_part(self, before: State, logged: int) -> None:
        """Go on behind code that may not have run."""
        self.fn.state = before
        for key, number in self.unit.log[logged:]:
            held = before.names.get(key, ())
            before.forget_paths(key)
            before.names[key] = tuple(sorted({*held, number}))

    def _read_ternary_expression(self, node: Any, wanted: Expr) -> Expr:
        test = node.child_by_field_name("condition")
        self.read(test)
        before, logged = self.state, len(self.unit.log)
        otherwise = self.assume(test, False)
        self.fn.state = self.assume(test, True)
        first = self.read(node.child_by_field_name("consequence"), wanted)
        self.fn.state = otherwise
        second = self.read(node.child_by_field_name("alternative"), wanted)
        self._leave_part(before, logged)
        return ("choice", first, second)

    # -- Calls -------------------------------------------------------------

    def named_in(self, node: Any) -> None:
        """Keep the read of a name of the module: it uses what has the name, run or not."""
        name = text(node)
        found = self.variable(name)
        if found is None:
            return
        block, var = found
        if block.up is None or var.fixed is not None:
            self.site(node, ("named", self.outer_name(name, found)))
        elif block.function.start == -1:  # ``if (old) { class Shim {} }`` of the module
            self.site(node, ("named", self.name(name)))

    def site(self, name: Any, expr: Expr) -> None:
        self.unit.sites.setdefault(name.start_byte, (name.start_point[0] + 1, expr))

    def callee(self, node: Any) -> Expr:
        """What a call is made on, its name kept as a site."""
        node = unwrapped(node)
        if node.type == "identifier":
            target = self.name(text(node))
            found = self.variable(text(node))
            # The value alone does not say which name of the module it was read by.
            by_value = target is not None and target[0] == "use" and found is not None
            if by_value and found[0].up is None:
                self.site(node, ("called", self.outer_name(text(node), found), target))
            else:
                self.site(node, target)
            return target
        if node.type == "member_expression":
            target = self.attribute(node)
            self.site(node.child_by_field_name("property"), target)
            return target
        if node.type == "super":
            target = ("superclass", *(self.fn.this or (None, None, None))[1:])
            self.site(node, target)
            return target
        return self.read(node)

    def _read_call_expression(self, node: Any, _wanted: Expr) -> Expr:
        return self.chained(node)

    def one_call(self, node: Any) -> Expr:
        function, args = node.child_by_field_name("function"), node.child_by_field_name("arguments")
        module = self._loaded(function, args)
        if module is not None:
            return module
        waits = function.type == "await_expression"
        if waits:  # ``await a.b<T>(x)`` is read as ``(await a.b)<T>(x)``
            function = named(function)[0]
        if args is None or args.type == "template_string":
            target = self.callee(function)
            self.read(args)
            made: Expr = ("call", target, (), self.type_arguments(node))
        else:
            made = self._call("call", self.callee(function), node, args)
        return ("await", made) if waits else made

    def _loaded(self, function: Any, args: Any) -> Expr:
        """The module that ``import('x')`` or ``require('x')`` loads."""
        inner = named(args) if args is not None and args.type == "arguments" else []
        name = literal_text(inner[0]) if inner else None
        if name is None:
            return None
        if function.type == "import":
            return ("promised", ("import", name, None))
        if function.type == "identifier" and text(function) == "require" and self.variable("require") is None:
            return ("import", name, "export=")
        return None

    def _read_new_expression(self, node: Any, _wanted: Expr) -> Expr:
        target = self.callee(node.child_by_field_name("constructor"))
        args = node.child_by_field_name("arguments")
        if args is None:
            return ("new", target, (), self.type_arguments(node))
        return self._call("new", target, node, args)

    def _call(self, form: str, target: Expr, node: Any, args: Any) -> Expr:
        given = named(args)
        types = self.type_arguments(node)
        if not any(unwrapped(arg).type in _CONTEXTUAL for arg in given):
            return (form, target, tuple(map(self._argument, given)), types)
        # The call gets a number first: its arguments ask it what it takes.
        number = self.unit.define(None)
        call = ("use", (number,))
        read = [self._argument(arg, ("argof", call, i)) for i, arg in enumerate(given)]
        self.unit.defs[number] = (form, target, tuple(read), types)
        return call

    def _argument(self, node: Any, wanted: Expr = None) -> Expr:
        if node.type == "spread_element":
            return ("spread", self.read(named(node)[0]))
        return self.read(node, wanted)

    # -- Values made of others ---------------------------------------------

    def _read_array(self, node: Any, wanted: Expr) -> Expr:
        inner = ("elemof", wanted) if wanted is not None else None
        return ("array", tuple([self._argument(part, inner) for part in named(node)]))

    def _read_object(self, node: Any, wanted: Expr) -> Expr:
        return self.object_value(node, wanted)

    def object_value(self, node: Any, wanted: Expr) -> Expr:
        raise NotImplementedError

    def _read_arrow_function(self, node: Any, wanted: Expr) -> Expr:
        return self.function_value(node, wanted)

    _read_function_expression = _read_generator_function = _read_arrow_function

    def function_value(self, node: Any, wanted: Expr) -> Expr:
        raise NotImplementedError

    def _read_class(self, node: Any, _wanted: Expr) -> Expr:
        return self.class_value(node)

    def class_value(self, node: Any) -> Expr:
        raise NotImplementedError

    # -- JSX ---------------------------------------------------------------

    def _read_jsx_element(self, node: Any, _wanted: Expr) -> Expr:
        for part in named(node):
            if part.type != "jsx_closing_element":
                self.read(part)
        return ("jsx",)

    def _read_jsx_opening_element(self, node: Any, _wanted: Expr) -> Expr:
        name = node.child_by_field_name("name")
        props: Expr = None
        if name is not None and (name.type != "identifier" or not text(name)[:1].islower()):
            props = ("propsof", self.callee(name))
        for part in node.children_by_field_name("attribute"):
            if part.type != "jsx_attribute":
                self.read(part)
                continue
            inner = named(part)
            if len(inner) > 1:
                value = named(inner[1]) if inner[1].type == "jsx_expression" else inner[1:]
                if value:
                    self.read(value[0], ("propof", props, text(inner[0])) if props else None)
        return ("jsx",)

    _read_jsx_self_closing_element = _read_jsx_opening_element

    # -- Assignments -------------------------------------------------------

    def _read_assignment_expression(self, node: Any, _wanted: Expr) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        value = self.read(right, self._target_type(left))
        self.assign(left, value)
        return value

    def _target_type(self, target: Any) -> Expr:
        """What a value assigned to *target* is taken for."""
        if target.type == "identifier":
            found = self.variable(text(target))
            return found[1].declared if found is not None else None
        if target.type == "member_expression":
            owner = target.child_by_field_name("object")
            if owner.type in ("this", "identifier"):
                name = text(target.child_by_field_name("property"))
                return ("typeof", ("attr", self.read(owner), name))
        return None

    def _read_augmented_assignment_expression(self, node: Any, _wanted: Expr) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        operator = text(node.child_by_field_name("operator")).removesuffix("=")
        first, second = self.read(left), self.read(right)
        logic = operator in ("&&", "||", "??")
        value: Expr = ("logic" if logic else "binary", operator, first, second)
        self.assign(left, value)
        return value

    def assign(self, target: Any, value: Expr) -> None:
        """Assign *value* to *target*, which may come apart."""
        kind = target.type
        if kind in ("identifier", "shorthand_property_identifier_pattern"):
            self.assign_name(text(target), value)
        elif kind == "member_expression":
            owner = self.read(target.child_by_field_name("object"))
            name = text(target.child_by_field_name("property"))
            number = self.unit.define(("declared", None, value))
            self.assigned_attribute(target, owner, name, number)
            path = self.path(target)
            if path is not None:
                self.unit.defs[number] = ("held", ("attr", owner, name), value)
                self.state.bind(path, (number,))
                self.unit.dotted = True
        elif kind in ("parenthesized_expression", "non_null_expression"):
            self.assign(named(target)[0], value)
        elif kind == "subscript_expression":
            self.read(target)
        else:
            self.come_apart(target, value, self.assign)

    def assigned_attribute(self, target: Any, owner: Expr, name: str, number: int) -> None:
        """Hook: *name* of an object was assigned."""

    def come_apart(self, pattern: Any, value: Expr, bind: Callable[[Any, Expr], None]) -> None:
        """Hand each part of *value* to *bind* with the part of *pattern* it goes to."""
        kind = pattern.type
        if kind in ("assignment_pattern", "object_assignment_pattern"):
            left, right = pattern.child_by_field_name("left"), pattern.child_by_field_name("right")
            bind(left, ("default", value, self.read(right)))
        elif kind == "object_pattern":
            source = self._once(value)
            taken = []
            for part in named(pattern):
                key, inner = self._part_of(part)
                if part.type == "rest_pattern":
                    bind(inner, ("rest", source, tuple(taken)))
                elif key is not None:
                    taken.append(key)
                    bind(inner, ("attr", source, key))
                else:
                    bind(inner, None)
        elif kind == "array_pattern":
            source, at = self._once(value), 0
            for part in pattern.children:
                if part.type == ",":
                    at += 1
                elif part.type == "rest_pattern":
                    bind(named(part)[0], ("part", source, at, True))
                elif part.is_named and part.type != "comment":
                    bind(part, ("part", source, at, False))
        elif kind == "rest_pattern":
            bind(named(pattern)[0], value)

    def key_of(self, node: Any) -> str | None:
        """:func:`property_name`, with what a computed one is worked out from read."""
        if node.type == "computed_property_name":
            self.read(named(node)[0])
        return property_name(node)

    def _part_of(self, part: Any) -> tuple[str | None, Any]:
        """The property one part of an object pattern takes, and where it puts it."""
        if part.type == "pair_pattern":
            key = part.child_by_field_name("key")
            return self.key_of(key), part.child_by_field_name("value")
        if part.type == "object_assignment_pattern":
            return text(part.child_by_field_name("left")), part
        return (None, named(part)[0]) if part.type == "rest_pattern" else (text(part), part)

    def _once(self, value: Expr) -> Expr:
        if value is None or value[0] in ("use", "global", "this"):
            return value
        return ("use", (self.unit.define(value),))

    # -- Tests -------------------------------------------------------------

    def assume(self, test: Any, truth: bool) -> State:
        """The state behind *test*, which was read here and came out as *truth*."""
        test = unwrapped(test)
        kind = test.type
        if kind == "unary_expression" and text(test.child_by_field_name("operator")) == "!":
            return self.assume(test.child_by_field_name("argument"), not truth)
        if kind == "binary_expression":
            operator = test.child_by_field_name("operator").type
            if operator in ("&&", "||"):
                return self._assume_both(test, truth) if truth == (operator == "&&") else self.state.copy()
            return self._assume_compared(test, operator, truth)
        if kind == "call_expression":
            return self._assume_call(test, truth)
        return self.state.copy()

    def _assume_both(self, test: Any, truth: bool) -> State:
        held = self.fn.state
        self.fn.state = self.assume(test.child_by_field_name("left"), truth)
        after = self.assume(test.child_by_field_name("right"), truth)
        self.fn.state = held
        return after

    def _narrowed(self, subject: Any, tested: Expr, truth: bool) -> State:
        after = self.state.copy()
        path = self.path(subject)
        if path is not None:
            value = self.read(unwrapped(subject))
            after.bind(path, (self.unit.define(("narrow", value, tested, truth)),))
            self.unit.dotted = self.unit.dotted or "." in path
        return after

    def _assume_compared(self, test: Any, operator: str, truth: bool) -> State:
        left, right = test.child_by_field_name("left"), test.child_by_field_name("right")
        if operator == "instanceof":
            return self._narrowed(left, ("instanceof", self.read(right)), truth)
        if operator == "in" and (name := literal_text(left)) is not None:
            return self._narrowed(right, ("has", name), truth)
        if operator not in ("===", "==", "!==", "!="):
            return self.state.copy()
        truth = truth == operator.startswith("=")
        if left.type in ("string", "null", "undefined"):
            left, right = right, left
        left, name = unwrapped(left), literal_text(right)
        if name is None:
            return self.state.copy()
        if left.type == "unary_expression" and text(left.child_by_field_name("operator")) == "typeof":
            return self._narrowed(left.child_by_field_name("argument"), ("typeof", name), truth)
        if left.type == "member_expression":
            tested = ("tagged", text(left.child_by_field_name("property")), name)
            return self._narrowed(left.child_by_field_name("object"), tested, truth)
        return self.state.copy()

    def _assume_call(self, test: Any, truth: bool) -> State:
        """The state behind ``isUser(x)`` or ``x.isUser()``, which may say what *x* is."""
        args = test.child_by_field_name("arguments")
        given = named(args) if args is not None and args.type == "arguments" else []
        callee = test.child_by_field_name("function")
        if not given and callee.type == "member_expression":
            name = text(callee.child_by_field_name("property"))
            return self._narrowed(callee.child_by_field_name("object"), ("asked", name), truth)
        if len(given) != 1 or callee.type not in ("identifier", "member_expression"):
            return self.state.copy()
        if self.path(given[0]) is None:
            return self.state.copy()
        target = self.name(text(callee)) if callee.type == "identifier" else self.attribute(callee)
        return self._narrowed(given[0], ("guard", target), truth)
