"""Python statements, read in order: what each name holds behind every one of them."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from ...type_engine.facts import Expr
from .definitions import State, ref
from .python_expr import ExpressionReader, named, path_of, text

_DEFINITIONS = frozenset({"function_definition", "class_definition"})
_TYPE_VARIABLES = frozenset({"TypeVar", "ParamSpec", "TypeVarTuple"})
_TARGETS = {
    "assignment": "left",
    "augmented_assignment": "left",
    "for_statement": "left",
    "named_expression": "name",
    "function_definition": "name",
    "class_definition": "name",
}


class BodyReader(ExpressionReader):
    """Reads the statements of one scope of a unit."""

    #: Inside a class's ``if TYPE_CHECKING:``.
    unreal = False

    def block(self, node: Any) -> None:
        for statement in named(node) if node is not None else ():
            self.statement(statement)

    def statement(self, node: Any) -> None:
        reader = getattr(self, f"_do_{node.type}", None)
        if reader is not None:
            reader(node)
        else:
            self.read(node)

    # -- Assignments -------------------------------------------------------

    def _do_expression_statement(self, node: Any) -> None:
        for inner in named(node):
            self.statement(inner)

    def _do_assignment(self, node: Any) -> None:
        self._assign(node)

    def _assign(self, node: Any) -> Expr:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        written = node.child_by_field_name("type")
        value: Expr = None
        if right is not None:
            value = self._assign(right) if right.type == "assignment" else self.read(right)
        if written is not None:
            self._annotated(left, self.type_text(written), value, right is not None)
            return value
        if left.type == "identifier":
            name = text(left)
            if _is_type_variable(right):
                value = ("typevar", None, name, value)
            elif right is not None and right.type == "lambda":
                value = ("titled", value, self.symbol_of(left, name))
            elif name in self.scope.declared:
                value = ("declared", self.scope.declared[name], value)
        elif left.type == "attribute":
            value = ("assigned", ("attr", self.read(left.child_by_field_name("object")), text(left.child_by_field_name("attribute"))), value)
        self.bind(left, value)
        return value

    def _annotated(self, left: Any, written: Expr, value: Expr, assigned: bool) -> None:
        made: Expr = ("declared", written, value)
        if left.type == "identifier":
            self.scope.declared[text(left)] = written
            if assigned or self.scope.kind != "function":
                self.bind_name(text(left), made)
            else:
                self.scope.held.setdefault(text(left), []).append(self.unit.define(made))
        elif left.type == "attribute":
            self.declared_attribute(left, written)
            self.bind(left, made)

    def declared_attribute(self, target: Any, written: Expr) -> None:
        """Hook: an attribute was annotated."""

    def symbol_of(self, target: Any, name: str) -> str | None:
        """Hook: the symbol of the variable *name*."""
        return None

    def _do_augmented_assignment(self, node: Any) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        op = text(node.child_by_field_name("operator")).removesuffix("=")
        value: Expr = ("binary", op, self.read(left), self.read(right))
        path = path_of(left)
        if left.type == "identifier":
            self.bind_name(text(left), value)
        elif path is not None:
            # What it holds now is what its class says.
            self.state.forget_paths(path)
            self.state.names.pop(path, None)

    def _do_type_alias_statement(self, node: Any) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        while left.type in ("type", "generic_type"):
            left = named(left)[0]
        self.bind_name(text(left), ("alias", self.type_text(right)))

    def _do_delete_statement(self, node: Any) -> None:
        for target in named(node):
            path = path_of(target)
            if path is None:
                self.read(target)
            else:
                self.state.forget_paths(path)
                self.state.names.pop(path, None)

    def _do_global_statement(self, node: Any) -> None:
        kind = node.type.removesuffix("_statement")
        if self.scope.kind == "function":
            self.scope.elsewhere.update((text(n), kind) for n in named(node))

    _do_nonlocal_statement = _do_global_statement

    # -- Imports -----------------------------------------------------------

    def _do_import_statement(self, node: Any) -> None:
        for item in node.children_by_field_name("name"):
            if item.type == "aliased_import":
                module = text(item.child_by_field_name("name"))
                self.bind_name(text(item.child_by_field_name("alias")), ("import", module, None))
            else:
                module = text(item)
                head = module.partition(".")[0]
                # ``import a.b`` binds ``a``.
                self.bind_name(head, ("import", module, None) if head == module else ("package", module))

    def _do_import_from_statement(self, node: Any) -> None:
        module = "".join(text(node.child_by_field_name("module_name")).split())
        names = node.children_by_field_name("name")
        for item in names:
            alias = item.child_by_field_name("alias") if item.type == "aliased_import" else item
            name = item.child_by_field_name("name") if item.type == "aliased_import" else item
            self.bind_name(text(alias), ("import", module, text(name)))
        if not names:
            self.star_import(module)

    def star_import(self, module: str) -> None:
        """Hook: every name of *module* was imported."""

    # -- Branches ----------------------------------------------------------

    def _arm(self, state: State, body: Any) -> State:
        self.scope.state = state
        self.block(body)
        return self.state

    def _do_if_statement(self, node: Any) -> None:
        test, other = node.child_by_field_name("condition"), node.child_by_field_name("alternative")
        typing = _typing_arm(test)
        if typing is not None and other is not None and self.scope.kind != "class":
            self._checked_apart(node, typing)
        else:
            self._branches(node, [node, *node.children_by_field_name("alternative")])

    def _checked_apart(self, node: Any, typing: bool) -> None:
        """``if TYPE_CHECKING:`` with an ``else``. A name both bind has two values: one for
        whoever checks types, and one that runs."""
        before = self.state
        first = self._arm(before.copy(), node.child_by_field_name("consequence"))
        self.scope.state = before.copy()
        self._branches(node, node.children_by_field_name("alternative"))
        checked, runs = (first, self.state) if typing else (self.state, first)
        met = runs.copy()
        met.live = checked.live and runs.live
        for name, ids in checked.names.items():
            old = before.names.get(name)
            if ids == old:
                continue
            if runs.names.get(name, old) != old:
                ids = (self.unit.define(("checked", ref(ids), ref(runs.names[name]))),)
            met.bind(name, ids)
        self.scope.state = met

    def _branches(self, node: Any, arms: list[Any]) -> None:
        ends = []
        for arm in arms:
            if arm.type == "else_clause":
                ends.append(self._arm(self.state, arm.child_by_field_name("body")))
                break
            test = arm.child_by_field_name("condition")
            self.read(test)
            # A method written for the type checker is not there when the class runs.
            unreal = self.scope.kind == "class" and _is_typing_flag(test)
            known = None if unreal else _known_test(test)
            before = self.state
            yes, no = self.assume(test, True), self.assume(test, False)
            yes.live = before.live and known is not False
            no.live = before.live and known is not True
            outer, self.unreal = self.unreal, self.unreal or unreal
            ends.append(self._arm(yes, arm.child_by_field_name("consequence")))
            self.unreal = outer
            self.scope.state = no
        else:
            ends.append(self.state)
        self.scope.state = self.unit.join(ends)

    def _do_match_statement(self, node: Any) -> None:
        subjects = [self.read(s) for s in node.children_by_field_name("subject")]
        written = node.children_by_field_name("subject")
        subject = subjects[0] if len(subjects) == 1 else ("tuple", tuple(subjects))
        value = ref((self.unit.define(subject),))
        path = path_of(written[0]) if len(written) == 1 else None
        before, ends, open_ended = self.state, [], True
        for case in named(node.child_by_field_name("body")):
            if case.type != "case_clause":
                continue
            self.scope.state = before.copy()
            if self._enter_case(case, path, value):
                open_ended = False
            ends.append(self._arm(self.state, case.child_by_field_name("consequence")))
            taken = self._class_taken(case)
            if taken is not None and path is not None:
                # The cases below, and what follows, see no object of that class.
                value = ref((self.unit.define(("narrow", value, ("isinstance", taken), False)),))
                before = before.copy()
                before.bind(path, value[1])
        self.scope.state = self.unit.join([*ends, before] if open_ended or not ends else ends)

    def _class_taken(self, case: Any) -> Expr:
        """The class of ``case A():``, which takes every object of it."""
        patterns = [c for c in named(case) if c.type == "case_pattern"]
        inner = named(patterns[0]) if len(patterns) == 1 else []
        if case.child_by_field_name("guard") is not None or len(inner) != 1:
            return None
        whole = inner[0].type == "class_pattern" and len(named(inner[0])) == 1
        return self._dotted(named(inner[0])[0]) if whole else None

    def _enter_case(self, case: Any, path: str | None, value: Expr) -> bool:
        """Bind what one case says of the subject; whether the case takes everything."""
        patterns = [c for c in named(case) if c.type == "case_pattern"]
        held = self.pattern(patterns[0], value) if len(patterns) == 1 else None
        if len(patterns) > 1:  # ``case a, b:``
            self._parts(patterns, value)
        if held is not None and path is not None:
            self.state.bind(path, (self.unit.define(held),))
        guard = case.child_by_field_name("guard")
        if guard is None:
            return bool(patterns) and not named(patterns[0])
        self.read(named(guard)[0])
        self.scope.state = self.assume(named(guard)[0], True)
        return False

    def pattern(self, node: Any, value: Expr) -> Expr:
        """Bind the names of a pattern matched on *value*, and what *value* is then."""
        inner = named(node)
        if node.type == "case_pattern":
            return self.pattern(inner[0], value) if len(inner) == 1 else None
        if node.type == "dotted_name":
            if len(inner) == 1:
                self.bind_name(text(inner[0]), value)
            return None
        if node.type == "as_pattern":
            held = self.pattern(inner[0], value)
            self.bind_name(text(inner[-1]), held or value)
            return held
        if node.type == "class_pattern":
            held = ("narrow", value, ("isinstance", self._dotted(inner[0])), True)
            source = ref((self.unit.define(held),))
            for part in inner[1:]:
                part = named(part)[0] if part.type == "case_pattern" and named(part) else part
                if part.type == "keyword_pattern":
                    name, wanted = named(part)[0], named(part)[-1]
                    self.pattern(wanted, ("attr", source, text(name)))
                else:
                    self.pattern(part, None)
            return held
        if node.type == "union_pattern":
            arms = [self.pattern(p, value) for p in inner]
            if None in arms:
                return None
            return ref(self.unit.define(arm) for arm in arms)
        if node.type in ("list_pattern", "tuple_pattern"):
            self._parts(inner, value)
            return None
        if node.type == "splat_pattern":
            if inner and inner[0].type == "identifier":
                self.bind_name(text(inner[0]), value)
            elif inner:
                self.pattern(inner[0], None)
            return None
        for part in inner:
            if part.type.endswith("pattern"):
                self.pattern(part, None)
        return None

    def _parts(self, patterns: list[Any], value: Expr) -> None:
        star = next((i for i, p in enumerate(patterns) if _is_splat(p)), None)
        for i, part in enumerate(patterns):
            at = i if star is None or i < star else i - len(patterns)
            self.pattern(part, ("part", value, "*" if i == star else at, len(patterns)))

    def _dotted(self, node: Any) -> Expr:
        parts = named(node)
        held = self.name(text(parts[0]))
        for part in parts[1:]:
            held = ("attr", held, text(part))
        return held

    # -- Loops -------------------------------------------------------------

    def _loop(self, node: Any, before: State) -> tuple[State, dict[str, int]]:
        """The state at the head of a loop: each name its body binds is a definition of
        its own, what came before the loop or what a turn of it left."""
        head = before.copy()
        heads: dict[str, int] = {}
        for path in _bound_in(node):
            if "." in path:
                head.forget_paths(path)
                head.names.pop(path, None)
            elif self.scope.elsewhere.get(path) is None:
                heads[path] = self.unit.define(None)
                head.bind(path, (heads[path],))
            else:  # whatever it is ever assigned
                head.forget_paths(path)
                head.names.pop(path, None)
        self.scope.breaks.append([])
        self.scope.continues.append([])
        return head, heads

    def _close_loop(self, before: State, heads: dict[str, int], end: State) -> list[State]:
        """Fill the definitions at the head. The states its ``break`` leave with."""
        turn = self.unit.join([end, *self.scope.continues.pop()])
        for name, number in heads.items():
            again = turn.names.get(name, ()) if turn.live else ()
            entered = before.names.get(name, ())
            self.unit.defs[number] = ("loop", ref(entered), ref(i for i in again if i != number))
        return self.scope.breaks.pop()

    def _do_for_statement(self, node: Any) -> None:
        over = self.read(node.child_by_field_name("right"))
        waits = any(c.type == "async" for c in node.children)
        before = self.state
        head, heads = self._loop(node, before)
        self.scope.state = head.copy()
        self.bind(node.child_by_field_name("left"), ("each", over, waits))
        end = self._arm(self.state, node.child_by_field_name("body"))
        self._leave_loop(node, head, self._close_loop(before, heads, end))

    def _do_while_statement(self, node: Any) -> None:
        test = node.child_by_field_name("condition")
        before = self.state
        head, heads = self._loop(node, before)
        self.scope.state = head
        self.read(test)
        yes, no = self.assume(test, True), self.assume(test, False)
        no.live = no.live and _known_test(test) is not True
        end = self._arm(yes, node.child_by_field_name("body"))
        self._leave_loop(node, no, self._close_loop(before, heads, end))

    def _leave_loop(self, node: Any, done: State, breaks: list[State]) -> None:
        self.scope.state = done
        other = node.child_by_field_name("alternative")
        if other is not None:
            self.block(other.child_by_field_name("body"))
        self.scope.state = self.unit.join([self.state, *breaks])

    def _end(self) -> None:
        self.scope.state = State(self.state.names, live=False)

    def _do_break_statement(self, _node: Any) -> None:
        if self.scope.breaks:
            self.scope.breaks[-1].append(self.state.copy())
        self._end()

    def _do_continue_statement(self, _node: Any) -> None:
        if self.scope.continues:
            self.scope.continues[-1].append(self.state.copy())
        self._end()

    def _do_return_statement(self, node: Any) -> None:
        inner = named(node)
        value = self.read(inner[0]) if inner else ("none",)
        if self.state.live:
            self.scope.returns.append(value)
        self._end()

    def _do_raise_statement(self, node: Any) -> None:
        for part in named(node):
            self.read(part)
        self._end()

    def _do_assert_statement(self, node: Any) -> None:
        inner = named(node)
        for part in inner:
            self.read(part)
        after = self.assume(inner[0], True)
        after.live = after.live and inner[0].type != "false"
        self.scope.state = after

    # -- with, try ---------------------------------------------------------

    def _do_with_statement(self, node: Any) -> None:
        before, first, suppresses = self.state.copy(), len(self.unit.defs), False
        waits = any(c.type == "async" for c in node.children)
        clause = next(c for c in node.children if c.type == "with_clause")
        items = named(clause)
        if len(items) == 1 and items[0].type == "with_item":
            only = items[0].child_by_field_name("value")
            if only.type == "tuple":  # ``with (a as b, c as d):``
                items = named(only)
        for item in items:
            value = item.child_by_field_name("value") if item.type == "with_item" else item
            suppresses = suppresses or _suppresses(value)
            if value.type == "as_pattern":
                held = self.read(named(value)[0])
                self.bind(value.child_by_field_name("alias"), ("enter", held, waits))
            else:
                self.read(value)
        self.block(node.child_by_field_name("body"))
        if suppresses:
            self.scope.state = self.unit.join([self.state, self._interrupted(before, first)])

    def _do_try_statement(self, node: Any) -> None:
        before = self.state
        first = len(self.unit.defs)
        self.scope.state = before.copy()
        self.block(node.child_by_field_name("body"))
        end = self.state
        failed = self._interrupted(before, first)
        ends = []
        final = None
        for clause in named(node):
            if clause.type in ("except_clause", "except_group_clause"):
                ends.append(self._caught(clause, failed.copy()))
            elif clause.type == "else_clause":
                end = self._arm(end, clause.child_by_field_name("body"))
            elif clause.type == "finally_clause":
                final = clause
        after = self.unit.join([end, *ends])
        if final is not None:
            live = after.live
            self.scope.state = after if live else self._interrupted(before, first)
            self.block(next((c for c in final.children if c.type == "block"), None))
            self.state.live = self.state.live and live
        else:
            self.scope.state = after

    def _interrupted(self, before: State, first: int) -> State:
        """The state where any part of what was read since definition *first* ran."""
        after = before.copy()
        for name, numbers in self.scope.held.items():
            new = [n for n in numbers if n >= first]
            if new:
                after.bind(name, tuple(sorted({*before.names.get(name, ()), *new})))
        for name in self.scope.elsewhere:
            after.forget_paths(name)
            after.names.pop(name, None)
        for path in [n for n in after.names if "." in n and self.state.names.get(n) != after.names[n]]:
            del after.names[path]
        return after

    def _caught(self, clause: Any, state: State) -> State:
        self.scope.state = state
        value = clause.child_by_field_name("value")
        body = next((c for c in clause.children if c.type == "block"), None)
        parts = [value] if value is not None else [c for c in named(clause) if c != body]
        if parts and parts[0].type == "as_pattern":
            held = self.read(named(parts[0])[0])
            self.bind(parts[0].child_by_field_name("alias"), ("caught", held))
        else:
            for part in parts:
                self.read(part)
        self.block(body)
        return self.state


def _is_type_variable(node: Any) -> bool:
    if node is None or node.type != "call":
        return False
    return text(node.child_by_field_name("function")).rpartition(".")[2] in _TYPE_VARIABLES


def _is_typing_flag(node: Any) -> bool:
    return text(node).rpartition(".")[2] == "TYPE_CHECKING"


def _typing_arm(test: Any) -> bool | None:
    """Whether the type checker takes the first arm behind *test*, None for another test."""
    if test.type == "not_operator":
        inner = _typing_arm(test.child_by_field_name("argument"))
        return None if inner is None else not inner
    return True if _is_typing_flag(test) else None


def _suppresses(manager: Any) -> bool:
    """Whether *manager* is ``suppress(...)``, whose block may end anywhere."""
    if manager.type != "call":
        return False
    return text(manager.child_by_field_name("function")).rpartition(".")[2] == "suppress"


def _known_test(node: Any) -> bool | None:
    """What a test comes out as for a reader of the code, None for either."""
    while node.type == "parenthesized_expression":
        node = named(node)[0]
    if node.type == "not_operator":
        held = _known_test(node.child_by_field_name("argument"))
        return None if held is None else not held
    if node.type in ("true", "false"):
        return bool(node.type == "true")
    written = text(node)
    if _is_typing_flag(node) or written == "1":
        return True
    if node.type == "comparison_operator" and written.startswith("sys.version_info"):
        # Read as the newest Python does.
        sign = "".join(c.type for c in node.children if not c.is_named)
        return {">=": True, ">": True, "<": False, "<=": False}.get(sign)
    return None


def _bound_in(node: Any) -> Iterator[str]:
    """Every name and dotted path a loop binds, once each."""
    found: dict[str, None] = {}
    pending = [node]
    while pending:
        at = pending.pop()
        if at.type in _TARGETS:
            found.update(dict.fromkeys(_paths(at.child_by_field_name(_TARGETS[at.type]))))
        elif at.type == "as_pattern_target":
            found.update(dict.fromkeys(_paths(at)))
        elif at.type in ("import_statement", "import_from_statement"):
            for item in at.children_by_field_name("name"):
                name = item.child_by_field_name("alias") or item
                found[text(name).partition(".")[0]] = None
        elif at.type == "case_pattern":
            found.update((text(c), None) for c in _captures(at))
        if at.type not in _DEFINITIONS and at.type != "lambda":
            pending += at.named_children
    yield from sorted(found)


def _paths(target: Any) -> Iterator[str]:
    path = path_of(target)
    if path is not None:
        yield path
    elif target.type != "subscript":
        for inner in named(target):
            yield from _paths(inner)


def _captures(pattern: Any) -> Iterator[Any]:
    """The names a ``case`` binds, and not the classes and keywords it writes."""
    inner = named(pattern)
    if pattern.type == "class_pattern":
        inner = inner[1:]
    elif pattern.type == "keyword_pattern":
        inner = inner[-1:]
    for one in inner:
        if one.type == "identifier" or (one.type == "dotted_name" and len(named(one)) == 1):
            yield one
        elif one.type.endswith("pattern"):
            yield from _captures(one)


def _is_splat(pattern: Any) -> bool:
    inner = named(pattern)
    return pattern.type == "splat_pattern" or (
        pattern.type == "case_pattern" and len(inner) == 1 and inner[0].type == "splat_pattern"
    )
