"""GDScript statements and expressions, read in order, as the forms the engine evaluates
(:mod:`...type_engine.languages.gdscript`).

A bare name that is no local belongs to the script or is global, which only the engine
can tell: ``("free", name)``. ``self.x`` and a bare member ``x`` are one path.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Any

from ...type_engine.facts import Expr, TRef
from ...type_engine.limits import MAX_NESTING
from .definitions import Ids, State, Unit, ref

SELF: Expr = ("self",)
_LITERALS = {
    "string": "String",
    "string_name": "StringName",
    "node_path": "NodePath",
    "integer": "int",
    "float": "float",
    "true": "bool",
    "false": "bool",
}
_LISTS = {"array": "Array", "dictionary": "Dictionary"}
_LOADERS = frozenset({"preload", "load"})
#: Nodes that start a scope of their own.
_SCOPES = frozenset({"lambda", "function_definition", "class_definition"})


def text(node: Any) -> str:
    written: str = node.text.decode("utf-8", "replace")
    return written


def named(node: Any) -> list[Any]:
    return [
        c
        for c in node.named_children
        if c.type not in ("comment", "annotations", "region_start", "region_end")
    ]


def written_type(node: Any) -> TRef:
    """The type *node* writes, None for no node."""
    if node is None:
        return None
    if node.type == "type":
        inner = named(node)
        return written_type(inner[0]) if len(inner) == 1 else ("n", text(node), (), None)
    if node.type == "subscript":
        base, *_ = named(node)
        args = tuple(map(written_type, named(node.child_by_field_name("arguments"))))
        if text(base) == "Array" and len(args) == 1:
            return ("arr", args[0])
        return ("n", text(base), args, None)
    name = "".join(text(node).split())
    return ("arr", None) if name == "Array" else ("n", name, (), None)


def string_text(node: Any) -> str:
    return text(node).strip("\"'")


class BodyReader:
    """Reads one function, or the initializers of one class."""

    def __init__(self, unit: Unit) -> None:
        self.unit = unit
        self.state = State()
        #: What a local is declared as, whatever it is assigned.
        self.declared: dict[str, Expr] = {}
        #: The function around, for a bare ``super()``.
        self.function = ""
        self._breaks: list[list[State]] = []
        self._continues: list[list[State]] = []

    # -- Hooks -------------------------------------------------------------

    def assigned_member(self, name: str, number: int) -> None:
        """Hook: the member *name* of this object is given the definition *number*."""

    def assigned_elsewhere(self, name: str) -> None:
        """Hook: *name* of some other object is assigned."""

    # -- Statements --------------------------------------------------------

    def block(self, node: Any) -> None:
        """The statements of *node*. Its locals end with it."""
        if node is None:
            return
        before = set(self.state.names)
        for statement in named(node):
            self.statement(statement)
        self.state = _within(self.state, before)

    def statement(self, node: Any) -> None:
        reader = getattr(self, f"_do_{node.type}", None)
        if reader is not None:
            reader(node)
        else:
            self.read(node)

    def _do_expression_statement(self, node: Any) -> None:
        for inner in named(node):
            self.statement(inner)

    def _do_variable_statement(self, node: Any) -> None:
        name, value = text(node.child_by_field_name("name")), node.child_by_field_name("value")
        written = node.child_by_field_name("type")
        given = self.stored(value) if value is not None else None
        if written is not None and written.type == "inferred_type":
            declared = self.unit.define(given)
            self.declared[name] = ref((declared,))
            self.state.bind(name, (declared,))
        elif written is not None:
            self.declared[name] = ("type", written_type(written))
            self.bind(name, ("held", self.declared[name], given))
        else:
            self.declared.pop(name, None)
            self.bind(name, given)

    def _do_const_statement(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        self.declared.pop(name, None)
        self.bind(name, self.read(node.child_by_field_name("value")))

    def bind(self, name: str, value: Expr) -> None:
        self.state.bind(name, (self.unit.define(value),))

    def _do_assignment(self, node: Any) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        self._assign(left, self.stored(right))

    def _do_augmented_assignment(self, node: Any) -> None:
        left = node.child_by_field_name("left")
        self.read(left)
        self.read(node.child_by_field_name("right"))
        self._assign(left, None, again=True)

    def _assign(self, left: Any, value: Expr, again: bool = False) -> None:
        path = self.path_of(left)
        if path is None:
            if not again:
                self.read(left)
            if left.type == "attribute" and named(left)[-1].type == "identifier":
                self.assigned_elsewhere(text(named(left)[-1]))
            return
        owner, _, name = path.rpartition(".")
        if not owner:
            if name in self.declared:
                value = ("held", self.declared[name], value)
            self.bind(name, value)
            return
        number = self.unit.define(value)
        if owner == "self":
            self.assigned_member(name, number)
        else:
            self.assigned_elsewhere(name)
        held = self.unit.define(("held", self._attribute_of(owner, name), value))
        self.state.bind(path, (held,))

    def _attribute_of(self, owner: str, name: str) -> Expr:
        """What the class of the object at the path *owner* says of its *name*."""
        if owner == "self":
            return ("free", name)
        if owner in self.state.names:
            return ("attr", ref(self.state.names[owner]), name)
        above, _, last = owner.rpartition(".")
        return ("attr", self._attribute_of(above, last) if above else None, name)

    def _end(self) -> None:
        self.state = State(self.state.names, live=False)

    def _do_return_statement(self, node: Any) -> None:
        for inner in named(node):
            self.handed(inner)
        self._end()

    def _do_break_statement(self, _node: Any) -> None:
        if self._breaks:
            self._breaks[-1].append(self.state.copy())
        self._end()

    def _do_continue_statement(self, _node: Any) -> None:
        if self._continues:
            self._continues[-1].append(self.state.copy())
        self._end()

    # -- Branches ----------------------------------------------------------

    def _arm(self, state: State, body: Any) -> State:
        self.state = state
        self.block(body)
        return self.state

    def _do_if_statement(self, node: Any) -> None:
        ends = []
        for arm in (node, *node.children_by_field_name("alternative")):
            if arm.type == "else_clause":
                ends.append(self._arm(self.state, arm.child_by_field_name("body")))
                break
            test = arm.child_by_field_name("condition")
            self.read(test)
            yes, no = self.assume(test, True), self.assume(test, False)
            ends.append(self._arm(yes, arm.child_by_field_name("body")))
            self.state = no
        else:
            ends.append(self.state)
        self.state = self.unit.join(ends)

    def _do_match_statement(self, node: Any) -> None:
        self.read(node.child_by_field_name("value"))
        before = self.state
        ends = [before]
        for section in named(node.child_by_field_name("body")):
            self.state = before.copy()
            body = section.child_by_field_name("body")
            for part in named(section):
                if part != body:
                    self._pattern(part)
            ends.append(_within(self._arm(self.state, body), before.names))
        self.state = self.unit.join(ends)

    def _pattern(self, node: Any) -> None:
        if node.type == "pattern_binding":
            name = text(named(node)[0])
            self.declared.pop(name, None)
            self.bind(name, None)
        elif node.type in ("array", "dictionary", "pair", "pattern_guard"):
            for part in named(node):
                self._pattern(part)
        else:
            self.read(node)

    # -- Loops -------------------------------------------------------------

    def _loop(self, node: Any) -> tuple[State, dict[str, int]]:
        """The state at the head of a loop: each local its body binds is a definition of
        its own, what came before the loop or what a turn of it left."""
        head = self.state.copy()
        heads: dict[str, int] = {}
        for target in _assigned_in(node):
            path = self.path_of(target)
            if path is None:
                continue
            if "." not in path:
                heads[path] = self.unit.define(None)
                head.bind(path, (heads[path],))
            else:
                head.forget_paths(path)
                head.names.pop(path, None)
        self._breaks.append([])
        self._continues.append([])
        return head, heads

    def _close_loop(self, before: State, done: State, heads: dict[str, int], end: State) -> None:
        turn = self.unit.join([end, *self._continues.pop()])
        for name, number in heads.items():
            again: Ids = turn.names.get(name, ()) if turn.live else ()
            entered = before.names.get(name, ())
            self.unit.defs[number] = ("loop", ref(entered), ref(i for i in again if i != number))
        breaks = [_within(state, before.names) for state in self._breaks.pop()]
        self.state = self.unit.join([done, *breaks])

    def _do_for_statement(self, node: Any) -> None:
        over = self.read(node.child_by_field_name("right"))
        before = self.state
        head, heads = self._loop(node)
        self.state = head.copy()
        name = text(node.child_by_field_name("left"))
        written = node.child_by_field_name("type")
        self.declared.pop(name, None)
        self.bind(name, ("type", written_type(written)) if written is not None else ("each", over))
        end = self._arm(self.state, node.child_by_field_name("body"))
        self._close_loop(before, head, heads, end)

    def _do_while_statement(self, node: Any) -> None:
        test = node.child_by_field_name("condition")
        before = self.state
        head, heads = self._loop(node)
        self.state = head
        self.read(test)
        yes, no = self.assume(test, True), self.assume(test, False)
        no.live = no.live and test.type != "true"
        end = self._arm(yes, node.child_by_field_name("body"))
        self._close_loop(before, no, heads, end)

    # -- Tests -------------------------------------------------------------

    def assume(self, test: Any, truth: bool) -> State:
        """The state once *test* came out as *truth*."""
        while test.type == "parenthesized_expression" and len(named(test)) == 1:
            test = named(test)[0]
        if test.type == "unary_operator" and test.children[0].type in ("not", "!"):
            return self.assume(named(test)[-1], not truth)
        after = self.state.copy()
        if test.type != "binary_operator":
            return after
        op = _operator(test)
        left, right = test.child_by_field_name("left"), test.child_by_field_name("right")
        if (op == "and" and truth) or (op == "or" and not truth):
            outer, self.state = self.state, self.assume(left, truth)
            after = self.assume(right, truth)
            self.state = outer
        elif op in ("is", "is not"):
            path = self.path_of(left)
            if path is not None and path != "self":
                holds = truth == (op == "is")
                value = ("narrow", self.read(left), ("type", written_type(right)), holds)
                after.bind(path, (self.unit.define(value),))
        return after

    # -- Expressions -------------------------------------------------------

    def path_of(self, node: Any) -> str | None:
        """``local`` or ``self.member.other``, None for what is no plain path."""
        if node.type == "identifier":
            name = text(node)
            return name if name == "self" or name in self.state.names else f"self.{name}"
        if node.type != "attribute":
            return None
        first, *rest = named(node)
        head = self.path_of(first)
        if head is None or any(part.type != "identifier" for part in rest):
            return None
        return ".".join((head, *map(text, rest)))

    def read(self, node: Any) -> Expr:
        if node is None or self.unit.depth >= MAX_NESTING:
            return None
        self.unit.depth += 1
        try:
            return self._form(node)
        finally:
            self.unit.depth -= 1

    def _form(self, node: Any) -> Expr:
        kind = node.type
        if kind in _LITERALS:
            return ("lit", ("n", _LITERALS[kind], (), None))
        reader = getattr(self, f"_read_{kind}", None)
        if reader is not None:
            made: Expr = reader(node)
            return made
        for child in named(node):
            self.read(child)
        return None

    def stored(self, node: Any) -> Expr:
        """The value of *node* once a variable holds it. A list written out there may take
        other values later, so what is in it now says nothing."""
        value = self.handed(node)
        if node.type in _LISTS:
            return ("lit", ("arr", None) if node.type == "array" else ("n", "Dictionary", (), None))
        return value

    def handed(self, node: Any) -> Expr:
        """The value of *node* where it is passed on. A function named there may run."""
        value = self.read(node)
        if node is not None and node.type == "attribute":
            node = named(node)[-1]
        if node is not None and node.type == "identifier":
            self._name_handed(node, value)
        return value

    def _name_handed(self, name: Any, value: Expr) -> None:
        # What a variable holds was named where it was given.
        if value is not None and value[0] in ("free", "attr"):
            self.site(name, ("handed", value))

    def site(self, name: Any, expr: Expr) -> None:
        self.unit.sites.setdefault(name.start_byte, (name.start_point[0] + 1, expr))

    def _name(self, name: str) -> Expr:
        if name == "self":
            return SELF
        if name == "super":
            return ("super",)
        for path in (name, f"self.{name}"):
            if path in self.state.names:
                return ref(self.state.names[path])
        return ("free", name)

    def _read_null(self, _node: Any) -> Expr:
        return ("null",)

    def _read_identifier(self, node: Any) -> Expr:
        return self._name(text(node))

    def _read_parenthesized_expression(self, node: Any) -> Expr:
        inner = [self.read(child) for child in named(node)]
        return inner[0] if len(inner) == 1 else None

    _read_await_expression = _read_parenthesized_expression

    def _read_attribute(self, node: Any) -> Expr:
        first, *rest = named(node)
        held = self.read(first)
        if first.type == "identifier" and rest and rest[0].type == "attribute_call":
            self._name_handed(first, held)  # ``_on_hit.bind(1)``
        path = self.path_of(first)
        for part in rest:
            if part.type == "identifier":
                name = text(part)
                path = f"{path}.{name}" if path is not None else None
                held = (
                    ref(self.state.names[path])
                    if path in self.state.names
                    else ("attr", held, name)
                )
                continue
            path = None
            inner = named(part)
            if not inner:  # broken code
                held = None
                continue
            name = text(inner[0])
            held = ("attr", held, name)
            if part.type == "attribute_call":
                self.site(inner[0], held)
                loaded = self._arguments(part.child_by_field_name("arguments"), name == "load")
                held = loaded or ("call", held)
            else:
                self._arguments(part.child_by_field_name("arguments"))
                held = ("item", held)
        return held

    def _arguments(self, node: Any, loads: bool = False) -> Expr:
        """Read the arguments. With *loads*, what a call that loads the first one gives."""
        written = named(node) if node is not None else []
        for argument in written:
            self.handed(argument)
        if loads and written and written[0].type == "string":
            return ("resource", string_text(written[0]))
        return None

    def _read_call(self, node: Any) -> Expr:
        callee, arguments = named(node)[0], node.child_by_field_name("arguments")
        if callee.type != "identifier":
            held = self.read(callee)
            self._arguments(arguments)
            return ("call", held)
        name = text(callee)
        # A variable is called by ``call()``, so a bare name is always a function.
        target: Expr = ("attr", ("super",), self.function) if name == "super" else ("free", name)
        self.site(callee, target)
        return self._arguments(arguments, name in _LOADERS) or ("call", target)

    def _read_base_call(self, node: Any) -> Expr:
        """Godot 3's ``.method()``."""
        callee = named(node)[0]
        target: Expr = ("attr", ("super",), text(callee))
        self.site(callee, target)
        self._arguments(node.child_by_field_name("arguments"))
        return ("call", target)

    def _read_subscript(self, node: Any) -> Expr:
        held = self.read(named(node)[0])
        self._arguments(node.child_by_field_name("arguments"))
        return ("item", held)

    def _read_binary_operator(self, node: Any) -> Expr:
        op = _operator(node)
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        value = self.read(left)
        if op == "as":
            return ("held", ("type", written_type(right)), value)
        if op in ("and", "or", "&&", "||"):
            outer, self.state = self.state, self.assume(left, op in ("and", "&&"))
            self.read(right)
            self.state = outer
        elif op not in ("is", "is not"):
            self.read(right)
            return None
        return ("lit", ("n", "bool", (), None))

    def _read_conditional_expression(self, node: Any) -> Expr:
        test = node.child_by_field_name("condition")
        self.read(test)
        outer = self.state
        values = []
        for field, truth in (("left", True), ("right", False)):
            self.state = outer
            self.state = self.assume(test, truth)
            values.append(self.read(node.child_by_field_name(field)))
        self.state = outer
        return ("either", tuple(values))

    def _read_array(self, node: Any) -> Expr:
        return ("list", tuple(map(self.handed, named(node))))

    def _read_dictionary(self, node: Any) -> Expr:
        keys, values = [], []
        for pair in named(node):
            if pair.type != "pair":
                self.read(pair)
                continue
            left, right = pair.child_by_field_name("left"), pair.child_by_field_name("value")
            # ``{name = 1}`` writes a key, not a variable.
            quoted = left.type == "identifier" and any(c.type == "=" for c in pair.children)
            keys.append(None if quoted else self.read(left))
            values.append(self.handed(right))
        return ("dict", tuple(keys), tuple(values))

    def _read_get_node(self, _node: Any) -> Expr:
        """``$Path``: the scene knows what stands there, and no link kept names a node."""
        return None

    def _read_lambda(self, node: Any) -> Expr:
        outer, declared = self.state, dict(self.declared)
        loops, self._breaks, self._continues = (self._breaks, self._continues), [], []
        self.state = outer.copy()
        self.parameters(node.child_by_field_name("parameters"))
        self.block(node.child_by_field_name("body"))
        self._breaks, self._continues = loops
        self.state, self.declared = outer, declared
        return ("lit", ("n", "Callable", (), None))

    def parameters(self, node: Any) -> None:
        """Bind the parameters, each to what it is declared as."""
        for name, written, default in parameters_of(node):
            given = self.read(default) if default is not None else None
            self.declared.pop(name, None)
            if written is None:
                self.bind(name, None)
                continue
            value = given if written.type == "inferred_type" else ("type", written_type(written))
            self.bind(name, value)
            self.declared[name] = ref(self.state.names[name])


def parameters_of(node: Any) -> Iterator[tuple[str, Any, Any]]:
    """The name, type and default of each parameter."""
    for param in named(node) if node is not None else ():
        name = param if param.type == "identifier" else next(iter(named(param)), None)
        if name is not None:
            yield text(name), param.child_by_field_name("type"), param.child_by_field_name("value")


def _operator(node: Any) -> str:
    """The operator of a binary expression, ``is not`` in one."""
    right = node.child_by_field_name("right")
    left = node.child_by_field_name("left")
    signs = [c.type for c in node.children if c not in (left, right) and c.type != "comment"]
    return {"&&": "and", "||": "or"}.get(signs[0], " ".join(signs)) if signs else ""


def _within(state: State, before: Iterable[str]) -> State:
    """*state* without the locals that are not among the names *before*."""
    kept = set(before)
    if state.names.keys() <= kept:
        return state
    names = {
        name: ids
        for name, ids in state.names.items()
        if (head := name.partition(".")[0]) == "self" or head in kept
    }
    return State(names, state.live)


def _assigned_in(node: Any) -> Iterator[Any]:
    """The targets a loop assigns, those of a lambda in it aside: it has copies."""
    pending = [node]
    while pending:
        at = pending.pop()
        if at.type in ("assignment", "augmented_assignment"):
            yield at.child_by_field_name("left")
        pending += [c for c in at.named_children if c.type not in _SCOPES]
