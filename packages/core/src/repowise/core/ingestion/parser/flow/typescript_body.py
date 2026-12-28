"""TypeScript and JavaScript statements, read in order: what each name holds behind
every one of them."""

from __future__ import annotations

from typing import Any

from ...type_engine.facts import Expr
from .definitions import State
from .typescript_expr import ExpressionReader, unwrapped
from .typescript_scope import Assigned, Block, Var, merged, named, text

FUNCTION_DECLARATIONS = frozenset({"function_declaration", "generator_function_declaration"})
CLASS_DECLARATIONS = frozenset({"class_declaration", "abstract_class_declaration"})
_PATTERNS = frozenset({"object_pattern", "array_pattern", "rest_pattern"})
_NAMES = frozenset({"identifier", "shorthand_property_identifier_pattern"})
#: Statements that declare nothing, which most are.
_PLAIN = frozenset({"expression_statement", "return_statement", "if_statement", "for_in_statement"})


def names_of(pattern: Any) -> list[str]:
    """The names a pattern binds."""
    if pattern is None:
        return []
    if pattern.type in _NAMES:
        return [text(pattern)]
    if pattern.type == "pair_pattern":
        return names_of(pattern.child_by_field_name("value"))
    if pattern.type in ("assignment_pattern", "object_assignment_pattern"):
        return names_of(pattern.child_by_field_name("left"))
    if pattern.type not in _PATTERNS:
        return []
    return [name for part in named(pattern) for name in names_of(part)]


class BodyReader(ExpressionReader):
    """Reads the statements of one unit."""

    assigned: Assigned

    # -- Blocks ------------------------------------------------------------

    def block_of(self, node: Any) -> None:
        """Read the statements between two braces, or a single one."""
        if node is None:
            return
        if node.type != "statement_block":
            self.statement(node)
            return
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        self.statements(node)
        self.block = outer

    _do_statement_block = block_of

    def statements(self, node: Any) -> None:
        held = named(node)
        self.hoist_all(held)
        for statement in held:
            self.statement(statement)

    def hoist_all(self, statements: list[Any]) -> None:
        """Declare what the statements of one block declare. Functions come last: their
        bodies are read here, and see every name of the block."""
        functions = []
        for statement in statements:
            if statement.type in _PLAIN:
                continue
            if statement.type == "export_statement":
                statement = statement.child_by_field_name("declaration")
            if statement is None:
                continue
            if statement.type in FUNCTION_DECLARATIONS:
                functions.append(statement)
            else:
                self.hoist(statement)
        # Each may call one that is written after it.
        for function, number in [(f, self.bind(self.declare(text(f.child_by_field_name("name"))), None)) for f in functions]:
            self.hoist_function(function, number)

    def statement(self, node: Any) -> None:
        reader = getattr(self, f"_do_{node.type}", None)
        if reader is not None:
            reader(node)
        else:
            self.read(node)

    def hoist(self, node: Any) -> None:
        """Declare what a statement declares for the whole block around it."""
        kind = node.type
        if kind == "lexical_declaration":
            for declarator in named(node):
                for name in names_of(declarator.child_by_field_name("name")):
                    self.declare(name)
        elif kind in CLASS_DECLARATIONS:
            self.hoist_class(node)
        else:
            self.hoist_other(node)

    def hoist_function(self, node: Any, number: int) -> None:
        """Read the function *node*, the definition *number* of its name."""
        raise NotImplementedError

    def hoist_class(self, node: Any) -> None:
        raise NotImplementedError

    def hoist_other(self, node: Any) -> None:
        """Hook: any other statement of a block."""

    def declare(self, name: str) -> Var:
        var = self.block.names.get(name)
        if var is None:
            key = self.unit.key(name)
            var = self.block.names[name] = self.assigned.var(name, self.block, key)
        return var

    # -- Variables ---------------------------------------------------------

    def _do_expression_statement(self, node: Any) -> None:
        for inner in named(node):
            self.statement(inner)

    def _do_lexical_declaration(self, node: Any) -> None:
        for declarator in named(node):
            self.declarator(declarator)

    _do_variable_declaration = _do_lexical_declaration

    def declarator(self, node: Any) -> None:
        target, right = node.child_by_field_name("name"), node.child_by_field_name("value")
        if target is None:  # what the grammar could not read
            self.read(node)
            return
        written = self.annotation(node)
        if written is not None and target.type == "identifier":
            found = self.variable(text(target))
            if found is not None:
                found[1].declared = written
        value = self.declared_value(node, target, right, written)
        if written is not None and target.type != "identifier":
            value = ("typed", written)
        if right is not None or written is not None:
            self.bind_pattern(target, value)

    def annotation(self, node: Any) -> Expr:
        """The type written for the declaration *node*."""
        return self.type(node.child_by_field_name("type"))

    def declared_value(self, _node: Any, _target: Any, right: Any, written: Expr) -> Expr:
        return self.read(right, written)

    def bind_pattern(self, target: Any, value: Expr) -> None:
        """Give the variables *target* declares their first values."""
        if target.type not in _NAMES:
            self.come_apart(target, value, self.bind_pattern)
            return
        found = self.variable(text(target))
        if found is None:
            return
        block, var = found
        if var.declared is not None:
            value = ("declared", var.declared, value)
        self.bind(var, value, here=block.function is self.fn)

    # -- Branches ----------------------------------------------------------

    def _arm(self, state: State, body: Any) -> State:
        self.fn.state = state
        self.block_of(body)
        return self.state

    def _do_if_statement(self, node: Any) -> None:
        test = node.child_by_field_name("condition")
        self.read(test)
        yes, no = self.assume(test, True), self.assume(test, False)
        first = self._arm(yes, node.child_by_field_name("consequence"))
        other = node.child_by_field_name("alternative")
        second = self._arm(no, named(other)[0]) if other is not None else no
        self.fn.state = self.unit.join((first, second))

    def _do_switch_statement(self, node: Any) -> None:
        self.read(node.child_by_field_name("value"))
        body = node.child_by_field_name("body")
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, body)
        cases = named(body)
        written = [[c for c in case.children_by_field_name("body") if c.is_named] for case in cases]
        self.hoist_all([statement for held in written for statement in held])
        before, whole = self.state, False
        self.fn.breaks.append([])
        behind = State(live=False)
        for case, statements in zip(cases, written, strict=True):
            whole = whole or case.type == "switch_default"
            self.fn.state = before.copy()
            self.read(case.child_by_field_name("value"))
            # A case that does not leave goes on in the next one.
            self.fn.state = self.unit.join((self.state, behind))
            for statement in statements:
                self.statement(statement)
            behind = self.state
        ends = [behind, *self.fn.breaks.pop()]
        self.fn.state = self.unit.join(ends if whole else [before, *ends])
        self.block = outer

    # -- Loops -------------------------------------------------------------

    def _loop(self, node: Any) -> tuple[State, dict[str, int]]:
        """Begin a loop: each name its body assigns is a definition of its own at the
        head, what came before the loop or what a turn of it left."""
        before = self.state
        head = State({n: i for n, i in before.names.items() if "." not in n}, before.live)
        heads: dict[str, int] = {}
        for name in self.assigned.names_in(node):
            found = self.variable(name)
            if found is None or found[0].unit is not self.unit:
                head.names.pop(f"~{name}", None)
            elif found[1].key in before.names:
                heads[found[1].key] = self.unit.define(None)
        for key, number in heads.items():
            head.names[key] = (number,)
        self.fn.breaks.append([])
        self.fn.continues.append([])
        self.fn.state = head
        return before, heads

    def _leave_loop(self, before: State, heads: dict[str, int], done: State, end: State) -> None:
        turn = self.unit.join((end, *self.fn.continues.pop()))
        for key, number in heads.items():
            again = turn.names.get(key, ()) if turn.live else ()
            after = ("use", tuple(i for i in again if i != number))
            self.unit.defs[number] = ("loop", ("use", before.names[key]), after)
        self.fn.state = self.unit.join((done, *self.fn.breaks.pop()))

    def _do_for_in_statement(self, node: Any) -> None:
        over = self.read(node.child_by_field_name("right"))
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        left = node.child_by_field_name("left")
        value: Expr = ("lit", "string")
        if node.child_by_field_name("operator").type == "of":
            value = ("each", over, any(c.type == "await" for c in node.children))
        before, heads = self._loop(node)
        if node.child_by_field_name("kind") is not None:
            for name in names_of(left):
                self.declare(name)
            self.bind_pattern(left, value)
        else:
            self.assign(left, value)
        done = self.state.copy()
        self.block_of(node.child_by_field_name("body"))
        self._leave_loop(before, heads, done, self.state)
        self.block = outer

    def _do_for_statement(self, node: Any) -> None:
        outer, self.block = self.block, Block(self.unit, self.fn, self.block, node)
        first = node.child_by_field_name("initializer")
        if first is not None and first.is_named:
            self.hoist(first)
            self.statement(first)
        tests = [c for c in node.children_by_field_name("condition") if c.is_named]
        before, heads = self._loop(node)
        yes = done = self.state
        for test in tests:
            self.read(test)
            yes, done = self.assume(test, True), self.assume(test, False)
        done = done.copy()
        done.live = done.live and bool(tests)
        self._arm(yes.copy(), node.child_by_field_name("body"))
        self.read(node.child_by_field_name("increment"))
        self._leave_loop(before, heads, done, self.state)
        self.block = outer

    def _do_while_statement(self, node: Any) -> None:
        test = node.child_by_field_name("condition")
        before, heads = self._loop(node)
        self.read(test)
        yes, done = self.assume(test, True), self.assume(test, False)
        done.live = done.live and text(unwrapped(test)) not in ("true", "1")
        end = self._arm(yes, node.child_by_field_name("body"))
        self._leave_loop(before, heads, done, end)

    def _do_do_statement(self, node: Any) -> None:
        before, heads = self._loop(node)
        end = self._arm(self.state, node.child_by_field_name("body"))
        self.read(node.child_by_field_name("condition"))
        self._leave_loop(before, heads, end.copy(), end)

    def _do_labeled_statement(self, node: Any) -> None:
        self.statement(node.child_by_field_name("body"))

    # -- Leaving -----------------------------------------------------------

    def _end(self) -> None:
        self.fn.state = State(self.state.names, live=False)

    def _do_break_statement(self, _node: Any) -> None:
        # Ceiling: a label is not followed, so the innermost loop is left.
        if self.fn.breaks:
            self.fn.breaks[-1].append(self.state.copy())
        self._end()

    def _do_continue_statement(self, _node: Any) -> None:
        if self.fn.continues:
            self.fn.continues[-1].append(self.state.copy())
        self._end()

    def _do_return_statement(self, node: Any) -> None:
        inner = named(node)
        value = self.read(inner[0], self.fn.expected) if inner else ("null",)
        if self.state.live:
            self.fn.returns.append(value)
        self._end()

    def _do_throw_statement(self, node: Any) -> None:
        for part in named(node):
            self.read(part)
        self._end()

    def _do_try_statement(self, node: Any) -> None:
        before, logged = self.state, len(self.unit.log)
        self.fn.state = before.copy()
        self.block_of(node.child_by_field_name("body"))
        ends = [self.state]
        handler = node.child_by_field_name("handler")
        if handler is not None:
            self.fn.state = merged(before, self.unit.log[logged:])
            outer, self.block = self.block, Block(self.unit, self.fn, self.block, handler)
            for name in names_of(handler.child_by_field_name("parameter")):
                self.bind(self.declare(name), None)
            self.block_of(handler.child_by_field_name("body"))
            self.block = outer
            ends.append(self.state)
        after = self.unit.join(ends)
        final = node.child_by_field_name("finalizer")
        if final is None:
            self.fn.state = after
            return
        live = after.live
        self.fn.state = after if live else merged(before, self.unit.log[logged:])
        self.block_of(final.child_by_field_name("body"))
        self.state.live = self.state.live and live
