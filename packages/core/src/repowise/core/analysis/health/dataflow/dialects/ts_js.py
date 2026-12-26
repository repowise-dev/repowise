"""TypeScript / JavaScript ``DefUseDialect`` (one dialect, shared grammar).

Classifies each identifier in a statement as a write (def) or a read (use).
The write sites are: ``let`` / ``const`` / ``var`` declarations (each nesting a
``variable_declarator``), plain assignments (``x = ...``), compound assignments
(``x += ...``), update expressions (``x++`` / ``--x``, read-modify-write),
destructuring binders (``const [a, b] = ...`` / ``const {p, q} = ...``), and the
loop binder of a ``for ... of`` / ``for ... in``. Member and subscript targets
(``obj.attr = ...`` / ``arr[i] = ...``) bind no *local*, so their base
identifiers are reads -- the precision-first choice that keeps reaching
definitions sound for the locals they actually track.

All grammar specifics live here; the CFG / reaching / slice core stays language-
agnostic. JavaScript and TypeScript share the relevant node shapes, so one
dialect serves ``typescript`` / ``tsx`` / ``javascript`` / ``jsx``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import (
    BaseDefUseDialect,
    DeclaredTypes,
    HandlerHead,
    Occurrence,
    Receiver,
    StatementDefUse,
    node_text,
)

if TYPE_CHECKING:
    from tree_sitter import Node

    from ...complexity.languages import LanguageNodeMap

# Write-site / structural node kinds (kept in lockstep with the TS
# ``LanguageNodeMap``; declared here so the traversal needs no lmap threading).
_ASSIGN_KINDS = frozenset({"assignment_expression"})
_AUG_KINDS = frozenset({"augmented_assignment_expression"})
_UPDATE_KINDS = frozenset({"update_expression"})  # ``x++`` / ``--x``
_DECL_KINDS = frozenset({"lexical_declaration", "variable_declaration"})
_DECLARATOR = "variable_declarator"
# ``var`` hoists to the function scope, so it creates no block-scoped binding.
_VAR_DECL = "variable_declaration"
_VAR = "var"
# Destructuring patterns and their parts.
_ARRAY_PATTERN = "array_pattern"
_OBJECT_PATTERN = "object_pattern"
_SHORTHAND_PAT = "shorthand_property_identifier_pattern"
_PAIR_PATTERN = "pair_pattern"
_REST_PATTERN = "rest_pattern"
_ASSIGN_PATTERN = "assignment_pattern"  # default value ``a = 1`` in a pattern
_CATCH = "catch_clause"
_PARAM_PATTERNS = frozenset({_ARRAY_PATTERN, _OBJECT_PATTERN, _REST_PATTERN, _ASSIGN_PATTERN})
# A ``switch`` is one CFG statement; writes inside its arms are may-defs.
_CONDITIONAL_KINDS = frozenset({"switch_statement"})
# Member / subscript targets bind no local.
_MEMBER = "member_expression"
_SUBSCRIPT = "subscript_expression"
# Nested scopes whose identifiers belong to a different function.
_SCOPE_BOUNDARIES = frozenset(
    {
        "arrow_function",
        "function_expression",
        "function_declaration",
        "generator_function",
        "generator_function_declaration",
        "method_definition",
    }
)
_THIS = frozenset({"this"})


_OPENERS, _CLOSERS = "([{<", ")]}>"


def union_arms(typ: str) -> list[str]:
    """The arms of a TypeScript union type written as *typ*, split on ``|``
    outside brackets (``Map<string, A | B> | undefined`` has two)."""
    arms, depth, start = [], 0, 0
    for n, ch in enumerate(typ):
        if ch in _OPENERS:
            depth += 1
        elif ch in _CLOSERS and typ[n - 1 : n + 1] != "=>":
            depth -= 1
        elif ch == "|" and depth == 0:
            arms.append(typ[start:n].strip())
            start = n + 1
    arms.append(typ[start:].strip())
    return [a for a in arms if a]


def _is_static(method: Node) -> bool:
    return any(c.type == "static" for c in method.children)


class _TsDeclaredTypes(DeclaredTypes):
    def of(self, name: Node) -> str | None:
        """The base rule, plus ``| undefined`` for an optional parameter
        (``x?: T`` holds ``T | undefined`` until something narrows it)."""
        typ = super().of(name)
        if typ is None or name.parent is None or name.parent.type != "optional_parameter":
            return typ
        arms = union_arms(typ)
        if "undefined" in arms:
            return typ
        return f"({typ}) | undefined" if len(arms) == 1 and "=>" in typ else f"{typ} | undefined"


#: Types under which TypeScript lets a ``let`` be read before it is assigned.
_ADMITS_UNDEFINED = frozenset({b"undefined", b"any", b"unknown", b"void"})
_TYPE_WRAPPERS = frozenset({"type_annotation", "union_type", "parenthesized_type"})


def _admits_undefined(type_node: Node) -> bool:
    if type_node.type in _TYPE_WRAPPERS:
        return any(_admits_undefined(child) for child in type_node.named_children)
    return type_node.text in _ADMITS_UNDEFINED


def _unreadable_until_assigned(declarator: Node) -> bool:
    """Whether *declarator* leaves its name without a value to read:
    ``let x: string;``, which TypeScript rejects a read of until an assignment.

    Every other bare declaration holds ``undefined``, a value like any other:
    one with no annotation (all of JavaScript, an implicit ``any``), one whose
    type admits ``undefined`` (``let x: T | undefined;``), and one with a
    definite-assignment ``!``. A type alias is taken at its word: whether
    ``let x: Maybe;`` admits ``undefined`` is not visible here."""
    if declarator.child_by_field_name("value") is not None:
        return False
    annotation = declarator.child_by_field_name("type")
    if annotation is None or any(child.type == "!" for child in declarator.children):
        return False
    return not _admits_undefined(annotation)


class TsJsDefUseDialect(BaseDefUseDialect):
    language = "typescript"
    member_access_kinds = frozenset({"member_expression"})
    receiver_write_kinds = _ASSIGN_KINDS | _AUG_KINDS | _UPDATE_KINDS
    declared_types = _TsDeclaredTypes(
        frozenset({"required_parameter", "optional_parameter", "variable_declarator"})
    )
    keyword_kinds = frozenset()  # object-property keys are not variable reads.
    # ``shorthand_property_identifier`` is an object-literal read (``{ days }``
    # reads the local ``days``). Its ``_pattern`` twin is the destructuring
    # *binder*; the grammars (ts / tsx / js) never emit the non-pattern kind in
    # a write-target position, so counting it as an identifier only adds reads.
    identifier_kinds = frozenset({"identifier", "shorthand_property_identifier"})

    # Only the *statement* forms bind in the enclosing scope, and they hoist.
    # A named function expression binds its name inside its own body only, so
    # recording it here would shadow an unrelated enclosing variable of the
    # same name - the ``var fib = function fib(n) {...}`` idiom exactly.
    enclosing_binder_kinds = frozenset(
        {"function_declaration", "generator_function_declaration"}
    )

    def _is_scope_boundary(self, node: Node) -> bool:
        return node.type in _SCOPE_BOUNDARIES

    # -- public contract ------------------------------------------------------

    def statement_def_use(
        self, node: Node, lmap: LanguageNodeMap, *, head_only: bool
    ) -> StatementDefUse:
        defs: list[Occurrence] = []
        uses: list[Occurrence] = []
        if head_only:
            self._head(node, lmap, defs, uses)
        else:
            self._process(node, defs, uses)
        return StatementDefUse(defs=tuple(defs), uses=tuple(uses))

    def handler_def_use(self, handler: Node) -> StatementDefUse:
        """``catch (e)`` / ``catch ({ message })`` binds its names for the
        handler block only."""
        defs: list[Occurrence] = []
        param = handler.child_by_field_name("parameter")
        self._targets(param, defs, [])
        if param is not None:
            self._declare(defs, 0, param)
        return StatementDefUse(defs=tuple(defs), uses=())

    def handler_head(self, handler: Node) -> HandlerHead:
        """A ``catch`` catches everything; it binds a plain parameter's name."""
        param = handler.child_by_field_name("parameter")
        named = param is not None and param.type == "identifier"
        return None, node_text(param) if named else None

    def parameter_defs(self, fn_node: Node) -> tuple[Occurrence, ...]:
        params_node = fn_node.child_by_field_name("parameters")
        if params_node is None:
            return ()
        out: list[Occurrence] = []
        sink: list[Occurrence] = []
        for child in params_node.named_children:
            # TS wraps each parameter (``required_parameter``); JS lists the name
            # or pattern itself (``b = 1``, ``{ a, b }``, ``[a]``, ``...rest``).
            pattern = child.child_by_field_name("pattern")
            if pattern is None and (
                child.type in self.identifier_kinds or child.type in _PARAM_PATTERNS
            ):
                pattern = child
            self._targets(pattern, out, sink)
        return tuple(out)

    def _own_receiver(self, fn_node: Node, lmap: LanguageNodeMap) -> Receiver | None:
        """``this``, bound when it is a class instance: a class method, or an
        arrow function (which takes ``this`` from where it is written) inside
        one or in a class field. An object-literal method or a plain function
        gets ``this`` from its caller, so a helper method cannot share it. In
        a ``static`` method ``this`` is the class, not an instance: judged
        unbound too, the conservative call."""
        node = fn_node
        while node is not None and node.type not in lmap.class_kinds:
            if node.type in _SCOPE_BOUNDARIES and node.type != "arrow_function":
                parent = node.parent
                in_class = node.type == "method_definition" and parent is not None
                bound = in_class and parent.type == "class_body" and not _is_static(node)
                return self._receiver(_THIS, bound=bound)
            node = node.parent
        return self._receiver(_THIS, bound=node is not None)

    # -- head (loop clause / if condition) ------------------------------------

    def _head(
        self, node: Node, lmap: LanguageNodeMap, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        if node.type in lmap.loop_kinds:
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is not None or right is not None:  # for-of / for-in binder
                start = len(defs)
                self._targets(left, defs, uses)
                kind = node.child_by_field_name("kind")
                if kind is not None and kind.type != _VAR:  # ``const`` / ``let``
                    self._loop_scoped(defs, start)
                self._process(right, defs, uses)
                return
            # C-style for / while / do: initializer + condition + increment.
            self._process(node.child_by_field_name("initializer"), defs, uses)
            self._process(node.child_by_field_name("condition"), defs, uses)
            self._process(node.child_by_field_name("increment"), defs, uses)
        elif node.type in lmap.branch_kinds:
            self._process(node.child_by_field_name("condition"), defs, uses)
        else:
            self._process(node, defs, uses)

    # -- the unified expression / statement walk ------------------------------

    def _process(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
        if t in _ASSIGN_KINDS:
            start = len(defs)
            self._targets(node.child_by_field_name("left"), defs, uses)
            self._written_through(defs, start, node)
            self._process(node.child_by_field_name("right"), defs, uses)
            return
        if t in _AUG_KINDS:
            left = node.child_by_field_name("left")
            start = len(defs)
            self._targets(left, defs, uses)  # write
            self._written_through(defs, start, node)
            self.collect_reads(left, uses)  # ...and read (read-modify-write)
            self._process(node.child_by_field_name("right"), defs, uses)
            return
        if t in _UPDATE_KINDS:  # ``x++`` -- read-modify-write of the argument
            arg = node.child_by_field_name("argument")
            self._targets(arg, defs, uses)
            self.collect_reads(arg, uses)
            return
        if t in _DECL_KINDS:
            for declarator in node.named_children:
                if declarator.type != _DECLARATOR:
                    continue
                start = len(defs)
                self._targets(declarator.child_by_field_name("name"), defs, uses)
                self._declare(
                    defs,
                    start,
                    declarator,
                    binds=t != _VAR_DECL,
                    valueless=_unreadable_until_assigned(declarator),
                )
                self._process(declarator.child_by_field_name("value"), defs, uses)
            return
        if t == _CATCH:  # a nested scope's handler, walked whole
            sdu = self.handler_def_use(node)
            defs.extend(sdu.defs)
            self._process(node.child_by_field_name("body"), defs, uses)
            return
        if t in _CONDITIONAL_KINDS:
            self._process_may_def(node, defs, uses)
            return
        if t in self.member_access_kinds:
            self.collect_reads(node, uses)  # receiver is a read; property is not
            return
        if t in self.identifier_kinds:
            uses.append(self._occ(node))
            return
        if self._is_scope_boundary(node):
            self.boundary_def(node, defs)
            return
        for child in node.named_children:
            self._process(child, defs, uses)

    # -- write-target extraction ----------------------------------------------

    def _targets(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
        if t in self.identifier_kinds or t == _SHORTHAND_PAT:
            defs.append(self._occ(node))
            return
        if t == _ARRAY_PATTERN:
            for child in node.named_children:
                self._targets(child, defs, uses)
            return
        if t == _OBJECT_PATTERN:
            for child in node.named_children:
                if child.type == _PAIR_PATTERN:
                    self._targets(child.child_by_field_name("value"), defs, uses)
                else:  # shorthand / rest / nested pattern
                    self._targets(child, defs, uses)
            return
        if t == _REST_PATTERN:
            for child in node.named_children:
                self._targets(child, defs, uses)
            return
        if t == _ASSIGN_PATTERN:  # ``a = default`` in a pattern / param
            start = len(defs)
            self._targets(node.child_by_field_name("left"), defs, uses)
            self._written_through(defs, start, node)
            self._process(node.child_by_field_name("right"), defs, uses)  # default is a read
            return
        if t in _DECL_KINDS:  # a declaration used as a loop binder (``for (let x ...``)
            self._process(node, defs, uses)
            return
        if t in (_MEMBER, _SUBSCRIPT):  # ``obj.f = ...`` / ``a[i] = ...``: base is a read
            self.collect_reads(node, uses)
            return
        for child in node.named_children:
            self._targets(child, defs, uses)


DIALECT = TsJsDefUseDialect()
