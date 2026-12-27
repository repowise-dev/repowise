"""PHP statements, read in order: what each variable holds behind every one of them."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar

from .definitions import State, Unit, ref
from .php_doc import read_doc
from .php_expr import (
    ExpressionReader,
    Function,
    member,
    named,
    operands,
    path_of,
    readers,
    text,
    variable,
)
from .php_names import Names

_CLASSES = frozenset(
    {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
)
_FUNCTIONS = frozenset(
    {"function_definition", "method_declaration", "anonymous_function", "arrow_function"}
)
_ASSIGNMENTS = frozenset(
    {"assignment_expression", "reference_assignment_expression", "augmented_assignment_expression"}
)
_CALLS = frozenset({"function_call_expression", "member_call_expression", "scoped_call_expression"})
#: Statements and expressions that bind or unbind a variable.
_BINDING = _ASSIGNMENTS | {
    "foreach_statement",
    "catch_clause",
    "unset_statement",
    "global_declaration",
}
_LOOPS = frozenset({"foreach_statement", "for_statement", "while_statement", "do_statement"})
#: Assertions of test and guard libraries: where the class and the value stand.
_ASSERTIONS = {"assertinstanceof": (0, 1), "isinstanceof": (1, 0)}


class BodyReader(ExpressionReader):
    """Reads the statements of one function, or of one file."""

    #: ``_do_<kind>`` by kind.
    _statements: ClassVar[dict[str, Any]] = {}
    #: The ``@var`` lines in front of the statement being read.
    said: Mapping[str, Any] = MappingProxyType({})

    def __init_subclass__(cls) -> None:
        super().__init_subclass__()
        cls._statements = readers(cls, "_do_")

    def declaration(self, node: Any) -> None:
        """A class or function declared among the statements."""
        raise NotImplementedError

    def __init__(self, names: Names, unit: Unit, function: Function) -> None:
        super().__init__(names, unit, function)
        #: What each loop binds, by where it starts.
        self._bound: dict[int, frozenset[str]] = {}
        #: The last definition an element of a loop is given at its head, by its place.
        self._elements: dict[int, int] = {}

    def closure_body(self, node: Any) -> None:
        self.block(node)

    def block(self, node: Any) -> None:
        comment = None
        for statement in node.named_children if node is not None else ():
            if statement.type == "comment":
                comment = statement
            else:
                self.statement(statement, comment)
                comment = None

    def statement(self, node: Any, comment: Any = None) -> None:
        """Read *node*, which has *comment* in front of it."""
        kind = node.type
        if kind in _CLASSES or kind == "function_definition":
            self.declaration(node)
            return
        written = text(comment) if comment is not None else ""
        # What ``@var`` says of the statement below it, by variable, "" for none.
        self.said = read_doc(written, self.names).var if "@var" in written else {}
        said = self.said
        for name, t in said.items():
            if name and t is not None:
                self.bind(f"${name}", ("typed", t, None))
        reader = self._statements.get(kind)
        if reader is not None:
            reader(self, node)
        else:
            for part in named(node):
                self.read(part)
        if said and kind == "expression_statement":
            self._declared_behind(node, said)

    def _declared_behind(self, node: Any, said: Mapping[str, Any]) -> None:
        """A ``@var`` in front of an assignment says what is assigned."""
        inner = named(node)
        if not inner or inner[0].type not in _ASSIGNMENTS:
            return
        path = path_of(operands(inner[0])[0])
        if path is None or path not in self.state.names:
            return
        t = said.get(path[1:]) or said.get("")
        if t is not None:
            self.bind(path, ("typed", t, ref(self.state.names[path])))

    # -- Branches ----------------------------------------------------------

    def _arm(self, state: State, body: Any) -> State:
        self.function.state = state
        if body is not None:
            self.block(body) if body.type in ("compound_statement", "colon_block") else (
                self.statement(body)
            )
        return self.state

    _do_compound_statement = block
    _do_colon_block = block

    def _do_if_statement(self, node: Any) -> None:
        ends: list[State] = []
        for arm in (node, *node.children_by_field_name("alternative")):
            if arm.type == "else_clause":
                ends.append(self._arm(self.state, arm.child_by_field_name("body")))
                break
            test = arm.child_by_field_name("condition")
            self.read(test)
            yes, no = self.assumed(test)
            yes.live = no.live = self.state.live
            ends.append(self._arm(yes, arm.child_by_field_name("body")))
            self.function.state = no
        else:
            ends.append(self.state)
        self.function.state = self.unit.join(ends)

    def _do_switch_statement(self, node: Any) -> None:
        subject = node.child_by_field_name("condition")
        self.read(subject)
        by_truth = text(subject).strip("() ").lower() == "true"
        before, end = self.state, State(live=False)
        self._enter_loop()
        with_default = False
        for case in named(node.child_by_field_name("body")):
            value = case.child_by_field_name("value")
            self.function.state = before.copy()
            if value is not None:
                self.read(value)
                if by_truth:
                    self.function.state, before = self.assumed(value)
            with_default = with_default or case.type == "default_statement"
            # The case above may run on into this one.
            self.function.state = self.unit.join([self.state, end]) if end.live else self.state
            for statement in named(case):
                if statement != value:
                    self.statement(statement)
            end = self.state
        ends = [end, *self._leave_loop()]
        self.function.state = self.unit.join(ends if with_default else [*ends, before])

    # -- Loops -------------------------------------------------------------

    def _enter_loop(self) -> None:
        self.function.breaks.append([])
        self.function.continues.append([])

    def _leave_loop(self) -> list[State]:
        """The states that leave the loop or switch early, whichever way."""
        return [*self.function.breaks.pop(), *self.function.continues.pop()]

    def _bound_in(self, node: Any) -> frozenset[str]:
        """Every variable and path the loop *node* binds."""
        known = self._bound.get(node.start_byte)
        if known is not None:
            return known
        found: set[str] = set()
        pending = [node]
        while pending:
            at = pending.pop()
            kind = at.type
            if kind in _FUNCTIONS or kind in _CLASSES:
                continue
            if kind in _BINDING:
                for target in _targets(at):
                    found.update(_paths(target))
            if kind in _LOOPS and at is not node:
                found |= self._bound_in(at)
            elif at.named_child_count:
                pending += at.named_children
        bound = self._bound[node.start_byte] = frozenset(found)
        return bound

    def _head(self, node: Any, before: State) -> tuple[State, dict[str, int]]:
        """The state at the head of a loop: what its body binds is a definition of its
        own there, what came before the loop or what a turn of it left."""
        head = before.copy()
        heads: dict[str, int] = {}
        for path in sorted(self._bound_in(node)):
            if "." in path:
                head.forget_paths(path)
                head.names.pop(path, None)
            else:
                heads[path] = self.unit.define(None)
                head.bind(path, (heads[path],))
        return head, heads

    def _close(self, before: State, heads: dict[str, int], turn: State) -> None:
        for name, number in heads.items():
            again = turn.names.get(name, ()) if turn.live else ()
            entered = before.names.get(name, ())
            # A name with no value before the loop has the loop's own.
            self.unit.defs[number] = ("loop", ref(entered), ref(i for i in again if i != number))

    def _loop(self, node: Any, test: Any, body: Any, step: Any, bound: Any = None) -> None:
        before = self.state
        head, heads = self._head(node, before)
        self._enter_loop()
        self.function.state = head.copy()
        after = head
        if test is not None:
            self.read(test)
            self.function.state, after = self.assumed(test)
        if bound is not None:
            bound()
        end = self._arm(self.state, body)
        turn = self.unit.join([end, *self.function.continues.pop()])
        breaks = self.function.breaks.pop()
        self.function.state = turn
        if step is not None:
            self.read(step)
        self._close(before, heads, self.state)
        self.function.state = self.unit.join([after, *breaks])

    def _do_while_statement(self, node: Any) -> None:
        field = node.child_by_field_name
        self._loop(node, field("condition"), field("body"), None)

    def _do_do_statement(self, node: Any) -> None:
        before = self.state
        head, heads = self._head(node, before)
        self._enter_loop()
        end = self._arm(head, node.child_by_field_name("body"))
        self.function.state = self.unit.join([end, *self.function.continues.pop()])
        breaks = self.function.breaks.pop()
        test = node.child_by_field_name("condition")
        self.read(test)
        again, after = self.assumed(test)
        self._close(before, heads, again)
        self.function.state = self.unit.join([after, *breaks])

    def _do_for_statement(self, node: Any) -> None:
        field = node.child_by_field_name
        if field("initialize") is not None:
            self.read(field("initialize"))
        self._loop(node, field("condition"), field("body"), field("update"))

    def _do_foreach_statement(self, node: Any) -> None:
        body = node.child_by_field_name("body")
        over, target = [c for c in named(node) if c != body][:2]
        said = self.said
        source = ref((self.unit.define(self.read(over)),))

        def bound() -> None:
            value = target
            if target.type == "pair":
                key, value = named(target)
                self.assign(key, ("keyof", source))
            self.assign(value, ("each", source))
            self._elements[target.start_byte] = len(self.unit.defs) - 1
            self._each_declared(said, value)

        self._loop(node, None, body, None, bound)
        self._written_through(over, target)

    def _written_through(self, over: Any, target: Any) -> None:
        """``foreach ($all as &$one)``: what the loop assigns *$one* is in *$all*."""
        value = named(target)[-1] if target.type == "pair" else target
        name = variable(named(value)[0]) if value.type == "by_ref" else None
        first = self._elements.pop(target.start_byte)
        written = [n for n in self.function.held.get(name or "", ()) if n > first]
        if written:
            self.assign_quietly(over, ("put", self.read(over), None, ref(written)))

    def _each_declared(self, said: Mapping[str, Any], target: Any) -> None:
        """``/** @var Foo $x */`` in front of the loop that binds ``$x``."""
        name = variable(target) if target.type == "variable_name" else None
        t = said.get(name[1:]) if name is not None else None
        if name is not None and t is not None:
            self.bind(name, ("typed", t, None))

    def _jump(self, node: Any, to: list[list[State]]) -> None:
        inner = named(node)
        levels = int(text(inner[0])) if inner and text(inner[0]).isdecimal() else 1
        if to:
            to[-min(levels, len(to))].append(self.state.copy())
        self.end()

    def _do_break_statement(self, node: Any) -> None:
        self._jump(node, self.function.breaks)

    def _do_continue_statement(self, node: Any) -> None:
        self._jump(node, self.function.continues)

    # -- Ends --------------------------------------------------------------

    def _do_return_statement(self, node: Any) -> None:
        inner = named(node)
        doc = self.said.get("")
        value = self.read(inner[0]) if inner else ("null",)
        if self.state.live:
            self.function.returns.append(("typed", doc, value) if doc is not None else value)
        self.end()

    def _do_exit_statement(self, node: Any) -> None:
        self.read(node)

    def _do_expression_statement(self, node: Any) -> None:
        for part in named(node):
            self.read(part)
            if part.type in _CALLS:
                self._asserted(part)

    def _asserted(self, call: Any) -> None:
        """Behind an assertion, what it asserts holds."""
        name = text(
            call.children[0] if call.type == "function_call_expression" else member(call)[1]
        )
        name = name.lstrip("\\").lower()
        if name != "assert" and name not in _ASSERTIONS:
            return
        given = [named(a)[-1] for a in named(call.child_by_field_name("arguments")) if named(a)]
        live = self.state.live
        if call.type == "function_call_expression":
            if name == "assert" and given:
                self.function.state, _ = self.assumed(given[0])
        elif len(given) > 1 and name in _ASSERTIONS:
            of, subject = (given[i] for i in _ASSERTIONS[name])
            self.function.state = self.narrowed(subject, self.read(of), True)
        self.state.live = live

    def _do_unset_statement(self, node: Any) -> None:
        for target in named(node):
            path = path_of(target)
            if path is None:
                self.read(target)
            else:
                self.state.forget_paths(path)
                self.state.names.pop(path, None)

    def _do_global_declaration(self, node: Any) -> None:
        for target in named(node):
            name = variable(target)
            if name is not None:
                self.bind(name, None)

    def _do_function_static_declaration(self, node: Any) -> None:
        for one in named(node):
            name = variable(one.child_by_field_name("name"))
            value = self.read(one.child_by_field_name("value"))
            if name is not None:
                # It keeps what an earlier call left in it.
                self.function.held.setdefault(name, []).append(self.unit.define(value))
                self.function.shared.setdefault(name, self.unit.define(None))

    def _do_try_statement(self, node: Any) -> None:
        before = self.state
        first = len(self.unit.defs)
        end = self._arm(before.copy(), node.child_by_field_name("body"))
        failed = self._interrupted(before, first)
        ends = [end]
        final = None
        for clause in named(node):
            if clause.type == "catch_clause":
                self.function.state = failed.copy()
                name = clause.child_by_field_name("name")
                if name is not None:
                    caught = self.type(clause.child_by_field_name("type"))
                    self.bind(variable(name) or "", ("typed", caught, None))
                ends.append(self._arm(self.state, clause.child_by_field_name("body")))
            elif clause.type == "finally_clause":
                final = clause
        after = self.unit.join(ends)
        if final is None:
            self.function.state = after
            return
        live = after.live
        self._arm(
            after if live else self._interrupted(before, first), final.child_by_field_name("body")
        )
        self.state.live = self.state.live and live

    def _interrupted(self, before: State, first: int) -> State:
        """The state where any part of what was read since definition *first* ran."""
        after = before.copy()
        for name, numbers in self.function.held.items():
            new = [n for n in numbers if n >= first]
            if new:
                after.bind(name, tuple(sorted({*before.names.get(name, ()), *new})))
        for path in [n for n in after.names if "." in n]:
            if self.state.names.get(path) != after.names[path]:
                del after.names[path]
        return after


def _targets(node: Any) -> Sequence[Any]:
    """What *node* itself gives a value or takes it from."""
    if node.type in _ASSIGNMENTS:
        return operands(node)[:1]
    if node.type == "foreach_statement":
        body = node.child_by_field_name("body")
        return [c for c in named(node) if c != body][1:]
    if node.type == "catch_clause":
        caught = node.child_by_field_name("name")
        return () if caught is None else (caught,)
    return named(node) if node.type in ("unset_statement", "global_declaration") else ()


def _paths(target: Any) -> Iterator[str]:
    path = path_of(target)
    if path is not None:
        yield path
    elif target.type == "subscript_expression":
        yield from _paths(named(target)[0])
    elif target.type in (
        "list_literal",
        "array_creation_expression",
        "by_ref",
        "pair",
        "array_element_initializer",
    ):
        for inner in named(target):
            yield from _paths(inner)
