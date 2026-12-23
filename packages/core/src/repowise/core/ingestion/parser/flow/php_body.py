"""PHP statements, read in order: what each variable holds behind every one of them."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from .php_doc import read_doc
from .php_expr import ExpressionReader, named, path_of, text, variable
from .python_scope import State, ref

_CLASSES = frozenset(
    {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
)
_FUNCTIONS = frozenset(
    {"function_definition", "method_declaration", "anonymous_function", "arrow_function"}
)
_ASSIGNMENTS = frozenset(
    {"assignment_expression", "reference_assignment_expression", "augmented_assignment_expression"}
)


class BodyReader(ExpressionReader):
    """Reads the statements of one function, or of one file."""

    def declaration(self, node: Any) -> None:
        """A class or function declared among the statements."""
        raise NotImplementedError

    def closure_body(self, node: Any) -> None:
        self.block(node)

    def block(self, node: Any) -> None:
        for statement in named(node) if node is not None else ():
            self.statement(statement)

    def statement(self, node: Any) -> None:
        if node.type in _CLASSES or node.type == "function_definition":
            self.declaration(node)
            return
        self._declared_before(node)
        reader = getattr(self, f"_do_{node.type}", None)
        if reader is not None:
            reader(node)
            return
        for part in named(node):
            self.read(part)
        self._declared_behind(node)

    def _declared_before(self, node: Any) -> None:
        """``/** @var Foo $x */`` in front of a statement that does not assign ``$x``."""
        doc = self._doc_of(node)
        for name, t in doc.items():
            if name and t is not None:
                self.bind(f"${name}", ("typed", t, None))

    def _declared_behind(self, node: Any) -> None:
        """A ``@var`` in front of an assignment says what is assigned."""
        inner = named(node)
        if node.type != "expression_statement" or not inner or inner[0].type not in _ASSIGNMENTS:
            return
        path = path_of(inner[0].child_by_field_name("left"))
        doc = self._doc_of(node)
        if path is None or not doc or path not in self.state.names:
            return
        t = doc.get(path[1:]) or doc.get("")
        if t is not None:
            self.bind(path, ("typed", t, ref(self.state.names[path])))

    def _doc_of(self, node: Any) -> dict[str, Any]:
        before = node.prev_sibling
        if before is None or before.type != "comment":
            return {}
        written = text(before)
        return read_doc(written, self.names).var if "@" in written else {}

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
            yes, no = self.assume(test, True), self.assume(test, False)
            yes.live = no.live = self.state.live
            ends.append(self._arm(yes, arm.child_by_field_name("body")))
            self.function.state = no
        else:
            ends.append(self.state)
        self.function.state = self.unit.join(ends)

    def _do_switch_statement(self, node: Any) -> None:
        self.read(node.child_by_field_name("condition"))
        before, end = self.state, State(live=False)
        self._enter_loop()
        with_default = False
        for case in named(node.child_by_field_name("body")):
            value = case.child_by_field_name("value")
            self.function.state = before.copy()
            if value is not None:
                self.read(value)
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

    def _head(self, node: Any, before: State) -> tuple[State, dict[str, int]]:
        """The state at the head of a loop: what its body binds is a definition of its
        own there, what came before the loop or what a turn of it left."""
        head = before.copy()
        heads: dict[str, int] = {}
        for path in _bound_in(node):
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
            after = self.assume(test, False)
            self.function.state = self.assume(test, True)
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
        self._close(before, heads, self.assume(test, True))
        self.function.state = self.unit.join([self.assume(test, False), *breaks])

    def _do_for_statement(self, node: Any) -> None:
        field = node.child_by_field_name
        if field("initialize") is not None:
            self.read(field("initialize"))
        self._loop(node, field("condition"), field("body"), field("update"))

    def _do_foreach_statement(self, node: Any) -> None:
        body = node.child_by_field_name("body")
        over, target = [c for c in named(node) if c != body][:2]
        source = ref((self.unit.define(self.read(over)),))

        def bound() -> None:
            value = target
            if target.type == "pair":
                key, value = named(target)
                self.assign(key, ("keyof", source))
            self.assign(value, ("each", source))
            self._each_declared(node, value)

        self._loop(node, None, body, None, bound)

    def _each_declared(self, node: Any, target: Any) -> None:
        """``/** @var Foo $x */`` in front of the loop that binds ``$x``."""
        name = variable(target) if target.type == "variable_name" else None
        t = self._doc_of(node).get(name[1:]) if name is not None else None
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
        doc = self._doc_of(node).get("")
        value = self.read(inner[0]) if inner else ("null",)
        if self.state.live:
            self.function.returns.append(("typed", doc, value) if doc is not None else value)
        self.end()

    def _do_exit_statement(self, node: Any) -> None:
        self.read(node)

    def _do_expression_statement(self, node: Any) -> None:
        for part in named(node):
            self.read(part)
            if part.type == "function_call_expression" and _is_assert(part):
                given = named(part.child_by_field_name("arguments"))
                test = named(given[0])[-1] if given and named(given[0]) else None
                if test is not None:
                    live = self.state.live
                    self.function.state = self.assume(test, True)
                    self.state.live = live
        self._declared_behind(node)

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
        self._arm(after if live else self._interrupted(before, first), final.child_by_field_name("body"))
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


def _is_assert(node: Any) -> bool:
    return text(node.child_by_field_name("function")).lstrip("\\").lower() == "assert"


def _bound_in(node: Any) -> Iterator[str]:
    """Every variable and path a loop binds, once each."""
    found: dict[str, None] = {}
    pending = [node]
    while pending:
        at = pending.pop()
        if at.type in _FUNCTIONS or at.type in _CLASSES:
            continue
        if at.type in _ASSIGNMENTS:
            found.update(dict.fromkeys(_paths(at.child_by_field_name("left"))))
        elif at.type == "foreach_statement":
            body = at.child_by_field_name("body")
            for target in [c for c in named(at) if c != body][1:]:
                found.update(dict.fromkeys(_paths(target)))
        elif at.type == "catch_clause" and at.child_by_field_name("name") is not None:
            found.update(dict.fromkeys(_paths(at.child_by_field_name("name"))))
        elif at.type in ("unset_statement", "global_declaration"):
            for target in named(at):
                found.update(dict.fromkeys(_paths(target)))
        pending += at.named_children
    yield from sorted(found)


def _paths(target: Any) -> Iterator[str]:
    path = path_of(target)
    if path is not None:
        yield path
    elif target.type == "subscript_expression":
        yield from _paths(named(target)[0])
    elif target.type in ("list_literal", "array_creation_expression", "by_ref", "pair", "array_element_initializer"):
        for inner in named(target):
            yield from _paths(inner)
