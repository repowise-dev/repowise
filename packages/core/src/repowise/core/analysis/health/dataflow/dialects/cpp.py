"""C++ ``DefUseDialect``.

Classifies each identifier in a statement as a write (def) or a read (use).
C++'s write sites are: a ``declaration`` (each nested ``init_declarator`` binds
one name, and a bare ``declarator`` binds an uninitialised one), plain and
compound assignments (both an ``assignment_expression``, told apart by the
``operator`` token ``=`` vs ``+=``, as in Java and Go), update expressions
(``x++`` / ``--x``, read-modify-write), the binder of a range-``for``
(``for (auto& v : xs)``) and the C-style ``for`` initializer. A ``catch``
clause's exception variable (``catch (const std::exception& e)``) is a def
scoped to the handler block, recorded through ``handler_def_use`` as the
handler's head; ``catch (...)`` and an unnamed ``catch (int)`` bind nothing.

Field targets (``obj.f = …`` / ``this->f = …``) and subscript targets
(``arr[i] = …``) bind no *local*, so their base identifiers are reads — the
precision-first choice that keeps reaching definitions sound for the locals
they actually track. Pointer and reference declarators are transparent: ``int*
p = …`` and ``int& r = …`` both bind the inner ``identifier``.

Two grammar properties make the extraction simple and safe:

* a **type is never a bare ``identifier``** in tree-sitter-cpp (it is
  ``primitive_type`` / ``type_identifier`` / ``qualified_identifier`` /
  ``placeholder_type_specifier``), so "the first ``identifier`` descendant of a
  declarator" is unambiguously the bound name — no field threading needed for
  the reference/pointer wrappers, which label no field on their identifier;
* a ``call_expression``'s callee is its ``function`` field, so the called name
  is skipped while the receiver of a member callee (``db.execute()`` -> ``db``)
  is still read.

A ``switch`` stays a single CFG statement (no per-arm blocks), so a write inside
an arm is only a *may*-def: recorded as both a def and a use, which keeps the
promotion pass's must-def reasoning conservative — an uncertain write can only
ever refuse a promotion, never license one.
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

# Write-site / structural node kinds (kept in lockstep with the C++
# ``LanguageNodeMap``; declared here so the traversal needs no lmap threading).
_ASSIGN_KINDS = frozenset({"assignment_expression"})
_UPDATE_KINDS = frozenset({"update_expression"})  # ``x++`` / ``--x``
_DECL_KINDS = frozenset({"declaration"})
_INIT_DECLARATOR = "init_declarator"
_CATCH = "catch_clause"
_CATCH_PARAM = "parameter_declaration"  # ``catch (const std::exception& e)``
_RANGE_FOR = "for_range_loop"

_CALL = "call_expression"
# Declarator wrappers that are transparent for binding (``int* p`` / ``int& r``
# / ``int a[8]`` / ``T f(x)`` — the most-vexing-parse form of a construction).
_DECLARATOR_WRAPPERS = frozenset(
    {"pointer_declarator", "reference_declarator", "array_declarator", "function_declarator"}
)
# Field (``obj.f``) and subscript (``arr[i]``) targets bind no local.
_FIELD_EXPRESSION = "field_expression"
_SUBSCRIPT_EXPRESSION = "subscript_expression"
# A ``switch`` is one CFG statement; writes inside its arms are may-defs.
_CONDITIONAL_KINDS = frozenset({"switch_statement", "conditional_expression"})
# Nested scopes whose identifiers belong to a different function.
_SCOPE_BOUNDARIES = frozenset({"lambda_expression"})
# Callee node kinds that name a function, not a variable.
_CALLEE_NAME_KINDS = frozenset({"identifier", "qualified_identifier", "template_function"})


def _is_static(declaration: Node) -> bool:
    """Whether a ``declaration`` carries the ``static`` storage class."""
    return any(
        child.type == "storage_class_specifier" and child.text == b"static"
        for child in declaration.children
    )


def _declarator_name(fn_node: Node) -> Node | None:
    """The innermost node of a definition's ``declarator`` chain (its name),
    None for a lambda, which has no declarator."""
    name = fn_node.child_by_field_name("declarator")
    while name is not None and name.child_by_field_name("declarator") is not None:
        name = name.child_by_field_name("declarator")
    return name


class _CppDeclaredTypes(DeclaredTypes):
    def _declarator_token(self, node: Node) -> str:
        """``*`` for a pointer declarator, ``&`` / ``&&`` for a reference."""
        if node.type == "init_declarator" or not node.children:
            return ""
        return node_text(node.children[0])

    def _type_prefix(self, holder: Node, typ: Node) -> str:
        """``const`` / ``volatile`` written before the type."""
        quals = [
            node_text(c)
            for c in holder.named_children
            if c.type == "type_qualifier" and c.end_byte <= typ.start_byte
        ]
        return "".join(q + " " for q in quals)


class CppDefUseDialect(BaseDefUseDialect):
    language = "cpp"
    member_access_kinds = frozenset({_FIELD_EXPRESSION})
    receiver_write_kinds = _ASSIGN_KINDS | _UPDATE_KINDS
    keyword_kinds = frozenset()  # C++ has no keyword arguments.
    declared_types = _CppDeclaredTypes(
        frozenset({"parameter_declaration", "optional_parameter_declaration", "declaration"}),
        frozenset({"init_declarator", "pointer_declarator", "reference_declarator"}),
    )

    def _is_scope_boundary(self, node: Node) -> bool:
        return node.type in _SCOPE_BOUNDARIES

    def handler_head(self, handler: Node) -> HandlerHead:
        """``catch (const E& e)`` names ``E``; ``catch (...)`` catches
        everything. The bound name is not needed: C++ re-raises with ``throw;``."""
        params = handler.child_by_field_name("parameters")
        decl = next(
            (c for c in params.named_children if c.type == "parameter_declaration"), None
        ) if params is not None else None
        kind = decl.child_by_field_name("type") if decl is not None else None
        return ((node_text(kind),) if kind is not None else None), None

    def collect_reads(self, node: Node | None, out: list[Occurrence]) -> None:
        """Like the base collector, but a ``call_expression`` contributes only
        its receiver and arguments — never the called function's name."""
        if node is not None and node.type == _CALL:
            fn = node.child_by_field_name("function")
            if fn is not None and fn.type not in _CALLEE_NAME_KINDS:
                # A member / computed callee: the receiver is a real read.
                self.collect_reads(fn, out)
            self.collect_reads(node.child_by_field_name("arguments"), out)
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
        """Names bound by the signature.

        The parameter list hangs off the ``declarator`` chain
        (``function_definition -> function_declarator -> parameter_list``), not
        off the function node, so the chain is walked to find it.
        """
        params = self._parameter_list(fn_node)
        if params is None:
            return ()
        out: list[Occurrence] = []
        for child in params.named_children:
            name_node = self._binder_identifier(child)
            if name_node is not None:
                out.append(self._occ(name_node))
        return tuple(out)

    def receiver_decl(self, fn_node: Node) -> str | None:
        """``const`` when the member function is (``int f() const``): a helper
        method it calls must be ``const`` too."""
        node = fn_node.child_by_field_name("declarator")
        while node is not None and node.type != "function_declarator":
            node = node.child_by_field_name("declarator")
        if node is None:
            return None
        quals = {node_text(c) for c in node.children if c.type == "type_qualifier"}
        return "const" if "const" in quals else None


    def _own_receiver(self, fn_node: Node, lmap: LanguageNodeMap) -> Receiver | None:
        """``this`` for a member function defined in its class (a bare name
        can also be a field); none for a ``static`` one or a free function.
        Unknown for an out-of-class ``A::f`` definition (whether it is static
        is declared in the class, which this file may not hold) and for a
        lambda, which captures ``this`` or not in a list this does not read."""
        name = _declarator_name(fn_node)
        if name is None:
            return None
        if any(
            c.type == "storage_class_specifier" and c.text == b"static"
            for c in fn_node.named_children
        ):
            return NO_RECEIVER
        parent = fn_node.parent
        if parent is not None and parent.type == "template_declaration":
            parent = parent.parent
        if parent is not None and parent.type == "field_declaration_list":
            return self._receiver(lmap.self_identifiers, implicit=True)
        return None if name.type == "qualified_identifier" else NO_RECEIVER

    def _parameter_list(self, fn_node: Node) -> Node | None:
        node: Node | None = fn_node
        for _ in range(6):
            if node is None:
                return None
            params = node.child_by_field_name("parameters")
            if params is not None:
                return params
            node = node.child_by_field_name("declarator")
        return None

    def _binder_identifier(self, node: Node) -> Node | None:
        """The bound name inside a declarator. Safe to search for a bare
        ``identifier``: a C++ *type* is never one (see the module docstring)."""
        if node.type in self.identifier_kinds:
            return node
        declarator = node.child_by_field_name("declarator")
        if declarator is not None:
            found = self._binder_identifier(declarator)
            if found is not None:
                return found
        for child in node.named_children:
            if child.type in self.identifier_kinds:
                return child
            if child.type in _DECLARATOR_WRAPPERS:
                found = self._binder_identifier(child)
                if found is not None:
                    return found
        return None

    def handler_def_use(self, handler: Node) -> StatementDefUse:
        """``catch (const std::exception& e)`` binds ``e`` for the handler
        block only. The binder is read off the parameter's ``declarator``, so
        the type is never mistaken for it, and ``catch (...)`` or an unnamed
        ``catch (int)`` (no declarator) binds nothing."""
        defs: list[Occurrence] = []
        params = handler.child_by_field_name("parameters")
        children = params.named_children if params is not None else []
        decl = next((c for c in children if c.type == _CATCH_PARAM), None)
        declarator = decl.child_by_field_name("declarator") if decl is not None else None
        binder = self._binder_identifier(declarator) if declarator is not None else None
        if decl is not None and binder is not None:
            defs.append(self._occ(binder))
            self._declare(defs, 0, decl)
        return StatementDefUse(defs=tuple(defs), uses=())

    # -- head (loop clause / if condition) ----------------------------------

    def _head(
        self, node: Node, lmap: LanguageNodeMap, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        t = node.type
        if t == _RANGE_FOR:  # ``for (auto& v : xs)``
            binder = self._binder_identifier(node.child_by_field_name("declarator"))
            if binder is not None:
                defs.append(self._occ(binder))
                self._loop_scoped(defs, len(defs) - 1)
            self._process(node.child_by_field_name("right"), defs, uses)
        elif t in lmap.loop_kinds:  # for: init/cond/update; while / do: cond
            self._process(node.child_by_field_name("initializer"), defs, uses)
            self._process(node.child_by_field_name("condition"), defs, uses)
            self._process(node.child_by_field_name("update"), defs, uses)
        elif t in lmap.branch_kinds:
            self._process(node.child_by_field_name("condition"), defs, uses)
        # NB: a C++ ``try`` has no head, and a ``catch`` clause's binder does not
        # come through here: the CFG records the handler as its own head and
        # ``handler_def_use`` answers for it.
        else:
            self._process(node, defs, uses)

    # -- the unified expression / statement walk ------------------------------

    def _process(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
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
            arg = node.child_by_field_name("argument")
            self._targets(arg, defs, uses)
            self.collect_reads(arg, uses)
            return
        if t in _DECL_KINDS:
            val = node.child_by_field_name("value")
            if val is not None:
                start = len(defs)
                decl = node.child_by_field_name("declarator")
                binder = self._binder_identifier(decl)
                if binder is not None:
                    defs.append(self._occ(binder))
                self._declare(defs, start, node)
                self._process(val, defs, uses)
                return

            for child in node.named_children:
                start = len(defs)
                if child.type == _INIT_DECLARATOR:
                    binder = self._binder_identifier(child.child_by_field_name("declarator"))
                    if binder is not None:
                        defs.append(self._occ(binder))
                    self._declare(defs, start, child)
                    self._process(child.child_by_field_name("value"), defs, uses)
                elif child.type in self.identifier_kinds or child.type in _DECLARATOR_WRAPPERS:
                    # ``int x;`` / ``int* p;`` — a binding with no initialiser.
                    # A ``static`` one is zero-initialised, which is a value.
                    binder = self._binder_identifier(child)
                    if binder is not None:
                        defs.append(self._occ(binder))
                    self._declare(defs, start, child, valueless=not _is_static(node))
            return
        if t == _CALL:
            self.collect_reads(node, uses)
            return
        if t in _CONDITIONAL_KINDS:
            self._process_may_def(node, defs, uses)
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
        if t in (_FIELD_EXPRESSION, _SUBSCRIPT_EXPRESSION):  # ``o.f =`` / ``a[i] =``
            self.collect_reads(node, uses)
            return
        if t == "pointer_expression":  # ``*p = …`` writes through, not to, ``p``
            self.collect_reads(node, uses)
            return
        for child in node.named_children:
            self._targets(child, defs, uses)


DIALECT = CppDefUseDialect()


def sizeof_arrays(fn_node: Node) -> list[tuple[int, str]]:
    """Each ``sizeof`` of a local array in *fn_node* (``char buf[80]`` ...
    ``sizeof(buf)``), as ``(line, name)``. Passed to a helper the array decays
    to a pointer, where the same ``sizeof`` gives the pointer's size.

    Ceiling: ``sizeof`` only, not a macro over it (``ARRAY_SIZE(buf)``), and
    an array declared with ``[]``, not through a typedef (``Buffer buf``)."""
    arrays: set[str] = set()
    sites: list[tuple[int, str]] = []
    stack = [fn_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        if node.type == "array_declarator":
            name = _local_array_name(node)
            if name is not None:
                arrays.add(name)
        elif node.type == "sizeof_expression":
            name = _sizeof_name(node)
            if name is not None:
                sites.append((node.start_point[0] + 1, name))
    return [(line, name) for line, name in sites if name in arrays]


def _local_array_name(node: Node) -> str | None:
    """The name array declarator *node* gives a local of a ``declaration``,
    None in a parameter (already a pointer), a struct field or a nested
    dimension (``m[2]`` of ``m[2][3]``)."""
    name = node.child_by_field_name("declarator")
    if name is None or name.type != "identifier":
        return None
    parent = node.parent
    while parent is not None and (
        parent.type in _DECLARATOR_WRAPPERS or parent.type == _INIT_DECLARATOR
    ):
        parent = parent.parent
    return node_text(name) if parent is not None and parent.type in _DECL_KINDS else None


def _sizeof_name(node: Node) -> str | None:
    """The plain name ``sizeof name`` / ``sizeof(name)`` measures, else None."""
    value = node.child_by_field_name("value")
    while value is not None and value.type == "parenthesized_expression":
        value = next((c for c in value.named_children if c.type != "comment"), None)
    return node_text(value) if value is not None and value.type == "identifier" else None
