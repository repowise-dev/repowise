"""Java ``DefUseDialect``.

Classifies each identifier in a statement as a write (def) or a read (use).
Java's write sites are: ``local_variable_declaration`` (each nested
``variable_declarator`` binds one name), plain and compound assignments (both
are an ``assignment_expression`` -- told apart by the operator token, ``=`` vs
``+=``, as in Go), update expressions (``x++`` / ``--x``, read-modify-write),
the binder of an enhanced ``for`` (``for (T v : xs)``), the C-style ``for``
initializer, the resource clause of try-with-resources, and the exception
variable of a ``catch`` clause (``catch (IOException | RuntimeException e)``,
a def scoped to the handler block). Field targets (``obj.f = ...`` /
``this.f = ...``) and array targets (``arr[i] = ...``) bind no *local*, so
their base identifiers are reads -- the precision-first choice that keeps
reaching definitions sound for the locals they actually track.

A ``method_invocation``'s ``name`` is the called method, not a variable, so
the walk processes only its ``object`` and ``arguments``; the same for a
``method_reference``'s method side. A ``switch`` stays a single CFG statement
(no per-arm blocks), so a write inside an arm is only a *may*-def: it is
recorded as both a def and a use, which keeps the promotion pass's must-def
reasoning conservative (an uncertain write can only ever refuse a promotion,
never license one).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import (
    NO_RECEIVER,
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

# Write-site / structural node kinds (kept in lockstep with the Java
# ``LanguageNodeMap``; declared here so the traversal needs no lmap threading).
_ASSIGN_KINDS = frozenset({"assignment_expression"})
_UPDATE_KINDS = frozenset({"update_expression"})  # ``x++`` / ``--x``
_DECL_KINDS = frozenset({"local_variable_declaration"})
_DECLARATOR = "variable_declarator"
_RESOURCE = "resource"  # ``try (var res = open())``
_CATCH = "catch_clause"
_CATCH_PARAM = "catch_formal_parameter"  # ``catch (IOException e)``
_ENHANCED_FOR = "enhanced_for_statement"
_METHOD_INVOCATION = "method_invocation"
_METHOD_REFERENCE = "method_reference"  # ``Integer::parseInt``
# Field (``obj.f``) and array (``arr[i]``) targets bind no local.
_FIELD_ACCESS = "field_access"
_ARRAY_ACCESS = "array_access"
# A ``switch`` is one CFG statement; writes inside its arms are may-defs.
_CONDITIONAL_KINDS = frozenset({"switch_expression", "switch_statement"})
# Nested scopes whose identifiers belong to a different function. A
# ``class_body`` covers anonymous-class methods inside an expression.
_SCOPE_BOUNDARIES = frozenset({"lambda_expression", "class_body"})
_LOOP_KINDS = frozenset({"for_statement", "enhanced_for_statement", "while_statement", "do_statement"})
_FUNCTION_KINDS = frozenset({"method_declaration", "constructor_declaration", "lambda_expression", "class_body"})
_JUMP_KINDS = frozenset({"break_statement", "continue_statement"})


class JavaDeclaredTypes(DeclaredTypes):
    """Java declarations, including explicit types implied by a ``var`` initializer."""

    def of(self, name: Node) -> str | None:
        declared = super().of(name)
        if declared is not None:
            return declared
        holder = name.parent
        while holder is not None and holder.type in self.wrapper_kinds:
            holder = holder.parent
        if holder is None or holder.type not in self.holder_kinds:
            return None
        typ = holder.child_by_field_name("type")
        if typ is None or node_text(typ) != "var":
            return None
        declarator = name.parent
        value = declarator.child_by_field_name("value") if declarator is not None else None
        if value is None:
            return None
        if value.type in {"object_creation_expression", "cast_expression"}:
            created = value.child_by_field_name("type")
            text = node_text(created) if created is not None else ""
            return text if text and "<>" not in text else None
        return None


class JavaDefUseDialect(BaseDefUseDialect):
    language = "java"
    member_access_kinds = frozenset({"field_access"})
    receiver_write_kinds = _ASSIGN_KINDS | _UPDATE_KINDS
    declared_types = JavaDeclaredTypes(
        frozenset({"formal_parameter", "local_variable_declaration", "enhanced_for_statement", "resource"}),
        frozenset({"variable_declarator"}),
    )
    keyword_kinds = frozenset()  # Java has no keyword arguments.

    def _is_scope_boundary(self, node: Node) -> bool:
        return node.type in _SCOPE_BOUNDARIES

    def handler_head(self, handler: Node) -> HandlerHead:
        """``catch (A | B e)`` names ``A`` and ``B`` and binds ``e``."""
        kids = handler.named_children
        param = next((c for c in kids if c.type == "catch_formal_parameter"), None)
        if param is None:
            return (), None
        kinds = next((c for c in param.named_children if c.type == "catch_type"), None)
        types = tuple(node_text(t) for t in kinds.named_children) if kinds else ()
        name = param.child_by_field_name("name")
        return types, node_text(name) if name is not None else None

    def handler_def_use(self, handler: Node) -> StatementDefUse:
        """``catch (IOException | RuntimeException e)`` binds ``e`` for the
        handler block only. The exception types are ``type_identifier`` nodes,
        never variable reads, so the head reads nothing."""
        defs: list[Occurrence] = []
        param = next((c for c in handler.named_children if c.type == _CATCH_PARAM), None)
        name = param.child_by_field_name("name") if param is not None else None
        if param is not None and name is not None:
            defs.append(self._occ(name))
            self._declare(defs, 0, param)
        return StatementDefUse(defs=tuple(defs), uses=())

    def collect_reads(self, node: Node | None, out: list[Occurrence]) -> None:
        """Like the base collector, but a ``method_invocation`` / ``method_reference``
        contributes only its receiver and arguments -- never the method name."""
        if node is not None and node.type == _METHOD_INVOCATION:
            self.collect_reads(node.child_by_field_name("object"), out)
            self.collect_reads(node.child_by_field_name("arguments"), out)
            return
        if node is not None and node.type == _METHOD_REFERENCE:
            first = node.named_children[0] if node.named_children else None
            if first is not None and first.type in self.identifier_kinds:
                out.append(self._occ(first))
            return
        super().collect_reads(node, out)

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

    def parameter_defs(self, fn_node: Node) -> tuple[Occurrence, ...]:
        """Names bound by the signature. A ``formal_parameter`` names its
        binder in the ``name`` field; a varargs ``spread_parameter`` nests it
        in a ``variable_declarator`` -- both are found by the same probe (the
        type side is ``type_identifier`` nodes, never a bare ``identifier``)."""
        params_node = fn_node.child_by_field_name("parameters")
        if params_node is None:
            return ()
        out: list[Occurrence] = []
        for child in params_node.named_children:
            name_node = self._binder_identifier(child)
            if name_node is not None:
                out.append(self._occ(name_node))
        return tuple(out)

    def _own_receiver(self, fn_node: Node, lmap: LanguageNodeMap) -> Receiver | None:
        """``this`` for an instance method or constructor, where a bare name
        can also be a field; a ``static`` method has none. A lambda has none
        of its own: it reaches the enclosing method's (``receiver``)."""
        if fn_node.type in lmap.lambda_kinds:
            return NO_RECEIVER
        modifiers = next((c for c in fn_node.named_children if c.type == "modifiers"), None)
        if modifiers is not None and any(c.type == "static" for c in modifiers.children):
            return NO_RECEIVER
        return self._receiver(lmap.self_identifiers, implicit=True)

    def _binder_identifier(self, node: Node) -> Node | None:
        named = node.child_by_field_name("name")
        if named is not None and named.type in self.identifier_kinds:
            return named
        for child in node.named_children:
            found = self._binder_identifier(child)
            if found is not None:
                return found
        return None

    # -- head (loop clause / if condition / try resources) --------------------

    def _head(
        self, node: Node, lmap: LanguageNodeMap, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        t = node.type
        if t == _ENHANCED_FOR:
            self._enhanced_for_head(node, defs, uses)
        elif t in lmap.loop_kinds:  # for: init/cond/update; while / do: cond
            self._process(node.child_by_field_name("init"), defs, uses)
            self._process(node.child_by_field_name("condition"), defs, uses)
            self._process(node.child_by_field_name("update"), defs, uses)
        elif t in lmap.branch_kinds:
            self._process(node.child_by_field_name("condition"), defs, uses)
        elif t in lmap.try_kinds:  # try-with-resources: the resource bindings
            resources = node.child_by_field_name("resources")
            if resources is not None:
                for res in resources.named_children:
                    if res.type == _RESOURCE:
                        start = len(defs)
                        self._targets(res.child_by_field_name("name"), defs, uses)
                        self._declare(defs, start, res)
                        self._process(res.child_by_field_name("value"), defs, uses)
        else:
            self._process(node, defs, uses)

    def _enhanced_for_head(
        self, node: Node, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        """``for (T v : xs)``: the binder is a def, the collection a read."""
        start = len(defs)
        self._targets(node.child_by_field_name("name"), defs, uses)
        self._loop_scoped(defs, start)
        self._process(node.child_by_field_name("value"), defs, uses)

    # -- the unified expression / statement walk ------------------------------

    def _process(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
        if t == _ENHANCED_FOR:  # inside a statement walked whole (``synchronized``)
            self._enhanced_for_head(node, defs, uses)
            self._process(node.child_by_field_name("body"), defs, uses)
            return
        if t == _CATCH:  # a handler walked whole (inside a lambda or a ``switch`` arm)
            sdu = self.handler_def_use(node)
            defs.extend(sdu.defs)
            uses.extend(sdu.uses)
            self._process(node.child_by_field_name("body"), defs, uses)
            return
        if t in _ASSIGN_KINDS:
            left = node.child_by_field_name("left")
            start = len(defs)
            self._targets(left, defs, uses)
            self._written_through(defs, start, node)
            op = node.child_by_field_name("operator")
            if op is not None and op.text not in (b"=", None):  # compound: read too
                self.collect_reads(left, uses)
            self._process(node.child_by_field_name("right"), defs, uses)
            return
        if t in _UPDATE_KINDS:  # ``x++`` / ``--x`` -- read-modify-write
            for child in node.named_children:
                self._targets(child, defs, uses)
                self.collect_reads(child, uses)
            return
        if t in _DECL_KINDS:
            for declarator in node.named_children:
                if declarator.type != _DECLARATOR:
                    continue
                start = len(defs)
                self._targets(declarator.child_by_field_name("name"), defs, uses)
                value = declarator.child_by_field_name("value")
                # ``List<T> xs;``: a local must be assigned before it is read.
                self._declare(defs, start, declarator, valueless=value is None)
                self._process(value, defs, uses)
            return
        if t == _METHOD_INVOCATION:  # the ``name`` is a method, not a variable
            self._process(node.child_by_field_name("object"), defs, uses)
            self._process(node.child_by_field_name("arguments"), defs, uses)
            return
        if t == _METHOD_REFERENCE:  # ``recv::method`` -- only the receiver reads
            first = node.named_children[0] if node.named_children else None
            if first is not None and first.type in self.identifier_kinds:
                uses.append(self._occ(first))
            return
        if t in _CONDITIONAL_KINDS:
            self._process_may_def(node, defs, uses)
            targets = _switch_loop_targets(node)
            for loop in targets:
                uses.extend(_loop_state(node, loop, self.identifier_kinds))
            return
        if t in self.member_access_kinds:
            self.collect_reads(node, uses)  # receiver is a read; field name is not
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
        if t in self.identifier_kinds:
            defs.append(self._occ(node))
            return
        if t in (_FIELD_ACCESS, _ARRAY_ACCESS):  # ``obj.f = ...`` / ``a[i] = ...``
            self.collect_reads(node, uses)
            return
        for child in node.named_children:
            self._targets(child, defs, uses)


def _switch_loop_targets(switch: Node) -> list[Node]:
    nearest_loop = _enclosing_loop(switch)
    if nearest_loop is None:
        return []
    targets: dict[int, Node] = {}
    stack = list(switch.named_children)
    while stack:
        node = stack.pop()
        if node.type in _JUMP_KINDS:
            label = _jump_label(node)
            if node.type == "continue_statement":
                if label is None:
                    target = _enclosing_loop(node)
                    if target is None or target.id != nearest_loop.id:
                        continue
                else:
                    target = _label_target_loop(_matching_label(node, label))
                if target is not None:
                    targets[target.id] = target
            elif label is not None:
                label_node = _matching_label(node, label)
                for target in _loops_until_label(node, label_node):
                    targets[target.id] = target
            continue
        if node.type in _FUNCTION_KINDS:
            continue
        stack.extend(node.named_children)
    return [targets[key] for key in sorted(targets)]


def _enclosing_loop(node: Node) -> Node | None:
    cur = node.parent
    while cur is not None and cur.type not in _LOOP_KINDS:
        if cur.type in _FUNCTION_KINDS:
            return None
        cur = cur.parent
    return cur


def _loop_state(switch: Node, loop: Node, identifier_kinds: frozenset[str]) -> list[Occurrence]:
    line, column = switch.start_point[0] + 1, switch.start_point[1]
    names: set[str] = set()
    stack = [loop]
    while stack:
        node = stack.pop()
        if node.type in identifier_kinds and _is_variable_identifier(node):
            names.add(node_text(node))
        stack.extend(node.named_children)
    return [Occurrence(name, line, column) for name in sorted(names)]


def _jump_label(jump: Node) -> str | None:
    label = jump.child_by_field_name("label")
    if label is None:
        label = next((child for child in jump.named_children if child.type == "identifier"), None)
    return node_text(label) if label is not None else None


def _matching_label(node: Node, name: str) -> Node | None:
    cur = node.parent
    while cur is not None and cur.type not in _FUNCTION_KINDS:
        if cur.type == "labeled_statement":
            label = cur.child_by_field_name("label")
            if label is None and cur.named_children:
                label = cur.named_children[0]
            if label is not None and node_text(label) == name:
                return cur
        cur = cur.parent
    return None


def _label_target_loop(label: Node | None) -> Node | None:
    if label is None:
        return None
    body = _labeled_body(label)
    while body is not None and body.type == "labeled_statement":
        body = _labeled_body(body)
    return body if body is not None and body.type in _LOOP_KINDS else None


def _labeled_body(label: Node) -> Node | None:
    body = label.child_by_field_name("body")
    if body is not None:
        return body
    return label.named_children[1] if len(label.named_children) > 1 else None


def _loops_until_label(jump: Node, label: Node | None) -> list[Node]:
    if label is None:
        return []
    loops: list[Node] = []
    cur = jump.parent
    while cur is not None and cur.id != label.id:
        if cur.type in _LOOP_KINDS:
            loops.append(cur)
        cur = cur.parent
    return loops


def _is_variable_identifier(node: Node) -> bool:
    parent = node.parent
    if parent is None:
        return True
    if parent.type in {"type_identifier", "scoped_type_identifier", "integral_type", "floating_point_type"}:
        return False
    if parent.type == "field_access" and _same_node(parent.child_by_field_name("field"), node):
        return False
    if parent.type == "method_invocation" and _same_node(parent.child_by_field_name("name"), node):
        return False
    if parent.type == "object_creation_expression" and _same_node(parent.child_by_field_name("type"), node):
        return False
    return not (
        parent.type == "method_reference"
        and len(parent.named_children) > 1
        and _same_node(parent.named_children[-1], node)
    )


def _same_node(left: Node | None, right: Node) -> bool:
    return left is not None and left.id == right.id


DIALECT = JavaDefUseDialect()
