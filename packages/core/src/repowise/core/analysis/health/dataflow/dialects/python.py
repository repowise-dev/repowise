"""Python ``DefUseDialect``.

Classifies each identifier in a statement as a write (def) or a read (use).
Python's write sites are: assignment LHS (``x = ...``), augmented-assignment LHS
(``x += ...`` -- both read and write), tuple/list unpacking (``a, b = ...``),
the walrus operator (``(x := ...)``), ``for`` targets, and ``with ... as``
aliases. A comprehension's ``for`` targets are scoped to the comprehension
(Python 3), so they are neither the function's writes nor its reads.
Attribute and subscript targets (``obj.attr = ...`` / ``arr[i] = ...``) bind
no *local* variable, so their base identifiers are reads, not defs -- the
precision-first choice that keeps reaching definitions sound for the locals
they actually track.

All grammar specifics live here; the core (``defuse.py`` / ``reaching.py``) and
the reaching-definitions fixpoint are language-agnostic.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from .base import (
    NO_RECEIVER,
    BaseDefUseDialect,
    Captured,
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

# Write-site node kinds (kept in lockstep with the Python ``LanguageNodeMap``'s
# ``assignment_kinds`` / ``augmented_assign_kinds``; declared here so the
# traversal needs no lmap threading and stays thread-safe under parallel files).
_ASSIGN_KINDS = frozenset({"assignment"})
_AUG_KINDS = frozenset({"augmented_assignment"})

# Tuple / list unpacking target containers.
_TARGET_CONTAINERS = frozenset(
    {"pattern_list", "tuple_pattern", "list_pattern", "tuple", "list", "expression_list"}
)
# Splat targets: ``*rest`` / ``**kw`` on the LHS.
_SPLAT_TARGETS = frozenset({"list_splat_pattern", "dictionary_splat_pattern", "list_splat"})
# Subscript target (``arr[i] = ...``) -- not a local def; bases are reads.
_SUBSCRIPT_KINDS = frozenset({"subscript"})
# Nested scopes whose identifiers belong to a different function.
_SCOPE_BOUNDARIES = frozenset({"lambda", "function_definition", "async_function_definition"})
_COMPREHENSIONS = frozenset(
    {"list_comprehension", "set_comprehension", "dictionary_comprehension", "generator_expression"}
)
# A ``match`` is one CFG statement; writes inside its arms are may-defs.
_CONDITIONAL_KINDS = frozenset({"match_statement"})
# A module path is not a read; an import writes only the names it binds.
_IMPORT_KINDS = frozenset({"import_statement", "import_from_statement"})


class PythonDefUseDialect(BaseDefUseDialect):
    language = "python"
    member_access_kinds = frozenset({"attribute"})
    receiver_write_kinds = _ASSIGN_KINDS | _AUG_KINDS
    declared_types = DeclaredTypes(
        frozenset({"typed_parameter", "typed_default_parameter", "assignment"})
    )
    keyword_kinds = frozenset({"keyword_argument"})

    # A nested ``def`` is visible in the enclosing scope from its statement on.
    enclosing_binder_kinds = frozenset({"function_definition", "async_function_definition"})
    # Assignment makes a closure-local name; only ``nonlocal`` / ``global``
    # reach out of a nested scope.
    closure_writes_outer = False
    outer_decl_kinds = frozenset({"nonlocal_statement", "global_statement"})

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

    def parameter_defs(self, fn_node: Node) -> tuple[Occurrence, ...]:
        params_node = fn_node.child_by_field_name("parameters")
        if params_node is None:
            return ()
        out: list[Occurrence] = []
        for child in params_node.named_children:
            name_node = self._param_name_node(child)
            if name_node is not None:
                out.append(self._occ(name_node))
        return tuple(out)

    def handler_def_use(self, handler: Node) -> StatementDefUse:
        """``except E as e:`` reads ``E`` and binds ``e``: the same ``value``
        field shape as a ``with`` item. Python unbinds ``e`` when the handler
        ends; that is not modelled, so a later read of ``e`` (an error in the
        original too) sees this binding and a span holding it takes ``e`` in."""
        defs: list[Occurrence] = []
        uses: list[Occurrence] = []
        self._with_item(handler, defs, uses)
        return StatementDefUse(defs=tuple(defs), uses=tuple(uses))

    def handler_head(self, handler: Node) -> HandlerHead:
        """``except (A, b.C) as e:`` names ``A`` and ``b.C`` and binds ``e``;
        a bare ``except:`` catches everything."""
        value = handler.child_by_field_name("value")
        if value is None:
            return None, None
        alias = None
        if value.type == "as_pattern":
            alias = value.child_by_field_name("alias")
            value = value.named_children[0]
        grouped = value.type in ("tuple", "parenthesized_expression")
        names = value.named_children if grouped else [value]
        return tuple(node_text(n) for n in names), node_text(alias) if alias else None

    def _own_receiver(self, fn_node: Node, lmap: LanguageNodeMap) -> Receiver | None:
        """A method's first parameter when it is ``self`` / ``cls`` and the
        function sits in a class body; a nested function reaches ``self`` as a
        captured name instead, which is already one of its parameters. A
        ``@staticmethod``'s first parameter is an ordinary argument."""
        params = self.parameter_defs(fn_node)
        if not params or params[0].name not in lmap.self_identifiers:
            return NO_RECEIVER
        holder = fn_node.parent
        if holder is not None and holder.type in lmap.decorated_definition_kinds:
            decorators = (c.text for c in holder.children if c.type in lmap.decorator_kinds)
            if any(text and text.strip().endswith(b"staticmethod") for text in decorators):
                return NO_RECEIVER
            holder = holder.parent
        owner = holder.parent if holder is not None else None
        if owner is None or owner.type not in lmap.class_kinds:
            return NO_RECEIVER
        return self._receiver(frozenset({params[0].name}))

    # -- head (compound construct condition / loop clause) --------------------

    def _head(
        self, node: Node, lmap: LanguageNodeMap, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        if node.type in lmap.loop_kinds:
            left = node.child_by_field_name("left")
            if left is not None:  # for-style loop: ``for <target> in <iterable>``
                self._targets(left, defs, uses)
                self._process(node.child_by_field_name("right"), defs, uses)
            else:  # while-style loop: condition only
                self._process(node.child_by_field_name("condition"), defs, uses)
        elif node.type in lmap.branch_kinds:
            self._process(node.child_by_field_name("condition"), defs, uses)
        elif node.type in lmap.with_kinds:
            clause = next(
                (child for child in node.named_children if child.type == "with_clause"),
                None,
            )
            self._process(clause, defs, uses)
        else:
            self._process(node, defs, uses)

    # -- the unified expression / statement walk ------------------------------

    def _process(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """Walk *node*, recording defs at write-sites and uses at reads.

        Handles every Python write-site wherever it nests (so a walrus or a
        comprehension target inside an expression is captured), treats member
        access and keyword names as non-variables, and does not descend into a
        nested function / lambda (a different scope).
        """
        if node is None:
            return
        t = node.type
        if t in _ASSIGN_KINDS:
            start = len(defs)
            self._targets(node.child_by_field_name("left"), defs, uses)
            self._written_through(defs, start, node)
            self.collect_reads(node.child_by_field_name("type"), uses)  # annotation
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
        if t == "named_expression":  # walrus ``x := value``
            self._targets(node.child_by_field_name("name"), defs, uses)
            self._process(node.child_by_field_name("value"), defs, uses)
            return
        if t in _COMPREHENSIONS:
            self._comprehension(node, defs, uses)
            return
        if t in _IMPORT_KINDS:
            self._import_binds(node, defs)
            return
        if t == "future_import_statement":
            return
        if t == "with_item":
            self._with_item(node, defs, uses)
            return
        if t == "except_clause":  # a nested scope's handler, walked whole
            self._with_item(node, defs, uses)
            value = node.child_by_field_name("value")
            for child in node.named_children:
                if value is None or child.id != value.id:
                    self._process(child, defs, uses)
            return
        if t in _CONDITIONAL_KINDS:
            self._process_may_def(node, defs, uses)
            return
        if t == "case_pattern":
            self._pattern(node, defs, uses)
            return
        if t in self.member_access_kinds:
            self.collect_reads(node, uses)  # receiver is a read; member is not
            return
        if t in self.keyword_kinds:
            self._process(node.child_by_field_name("value"), defs, uses)
            return
        if t in self.identifier_kinds:
            uses.append(self._occ(node))
            return
        if self._is_scope_boundary(node):
            self.boundary_def(node, defs)
            return
        for child in node.named_children:
            self._process(child, defs, uses)

    def _pattern(self, node: Node, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """A ``match`` pattern: a bare name captures (a def), a dotted name is a
        value pattern (its head is a read), and a class pattern's class is a read.
        ``_``, keyword names and literal keys bind nothing."""
        t = node.type
        if t == "dotted_name":
            parts = [c for c in node.named_children if c.type in self.identifier_kinds]
            if len(parts) == 1:
                if node_text(parts[0]) != "_":
                    defs.append(self._occ(parts[0]))
            else:
                self._value_name(node, uses)
            return
        if t in ("splat_pattern", "as_pattern"):
            for child in node.named_children:
                if child.type in self.identifier_kinds:
                    if node_text(child) != "_":
                        defs.append(self._occ(child))
                else:
                    self._pattern(child, defs, uses)
            return
        if t == "keyword_pattern":
            # ``x=px``: ``x`` names the attribute, only the pattern after it binds.
            for child in node.named_children[1:]:
                self._pattern(child, defs, uses)
            return
        if t == "class_pattern":
            cls, *args = node.named_children
            self._value_name(cls, uses)
            for child in args:
                self._pattern(child, defs, uses)
            return
        if t == "dict_pattern":
            # Keys are values (``Const.K: v`` reads ``Const``); the patterns bind.
            for child in node.named_children:
                if child.type == "dotted_name":
                    self._value_name(child, uses)
                else:
                    self._pattern(child, defs, uses)
            return
        for child in node.named_children:
            self._pattern(child, defs, uses)

    def _value_name(self, node: Node, uses: list[Occurrence]) -> None:
        """``Color.RED`` or ``mod.Point`` in a pattern reads its first name only."""
        head = next((c for c in node.named_children if c.type in self.identifier_kinds), None)
        if head is not None:
            uses.append(self._occ(head))

    def _import_binds(self, node: Node, defs: list[Occurrence]) -> None:
        """``import a.b`` binds ``a``, ``... as c`` binds ``c``, ``from m
        import n`` binds ``n``; a ``*`` import binds nothing it names."""
        start = len(defs)
        for i, child in enumerate(node.children):
            if node.field_name_for_child(i) != "name":
                continue
            bound = child.child_by_field_name("alias") or child
            if bound.type == "dotted_name" and bound.named_children:
                bound = bound.named_children[0]
            if bound.type in self.identifier_kinds:
                defs.append(replace(self._occ(bound), imports=True))
        self._declare(defs, start, node, binds=False)

    def _comprehension(self, node: Node, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """Only the first iterable runs in the enclosing scope; every other read
        of a name a ``for`` clause binds is the comprehension's own, nested
        comprehensions and closures included (``[lambda: v for v in xs]``
        reads no outer ``v``; see :meth:`collect_captured`). A walrus inside
        still writes the enclosing scope (PEP 572)."""
        first_iterable, rest = _split_first_iterable(node)
        outer: list[Occurrence] = []
        inner: list[Occurrence] = []
        self._process(first_iterable, defs, outer)
        for child in rest:
            self._process(child, defs, inner)
        bound = self._comprehension_binders(node)
        kept = [*outer, *(u for u in inner if u.name not in bound)]
        uses.extend(sorted(kept, key=lambda u: (u.line, u.column)))

    def _comprehension_binders(self, node: Node) -> set[str]:
        binders: list[Occurrence] = []
        for child in node.named_children:
            if child.type == "for_in_clause":
                self._targets(child.child_by_field_name("left"), binders, [])
        return {b.name for b in binders}

    def collect_captured(self, node: Node | None, out: Captured, lmap: LanguageNodeMap) -> None:
        """Like the base, but a closure inside a comprehension reading one of
        its binders reads the comprehension's name, not the function's."""
        if node is None or node.type not in _COMPREHENSIONS:
            super().collect_captured(node, out, lmap)
            return
        first_iterable, rest = _split_first_iterable(node)
        self.collect_captured(first_iterable, out, lmap)
        inner = Captured()
        for child in rest:
            self.collect_captured(child, inner, lmap)
        bound = self._comprehension_binders(node)
        out.reads.extend(o for o in inner.reads if o.name not in bound)
        out.shared.extend(o for o in inner.shared if o.name not in bound)
        out.writes.extend(o for o in inner.writes if o.name not in bound)

    def _with_item(self, node: Node, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        value = node.child_by_field_name("value")
        if value is not None and value.type == "as_pattern":
            # ``ctx() as name`` -> the context expression is a read, the alias a def.
            named = value.named_children
            if named:
                self._process(named[0], defs, uses)
            self._targets(value.child_by_field_name("alias"), defs, uses)
        else:
            self._process(value, defs, uses)

    # -- write-target extraction ----------------------------------------------

    def _targets(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """Record the plain-local write targets in an assignment LHS.

        A bare identifier (or one nested in tuple/list unpacking or a splat) is a
        def. An attribute or subscript target binds no local, so its base
        identifiers are recorded as reads instead.
        """
        if node is None:
            return
        t = node.type
        if t in self.identifier_kinds:
            defs.append(self._occ(node))
            return
        if t in _TARGET_CONTAINERS or t in _SPLAT_TARGETS:
            for child in node.named_children:
                self._targets(child, defs, uses)
            return
        if t in self.member_access_kinds or t in _SUBSCRIPT_KINDS:
            self.collect_reads(node, uses)
            return
        if t == "as_pattern_target":
            for child in node.named_children:
                self._targets(child, defs, uses)
            return
        # parenthesized / typed target wrappers: descend.
        for child in node.named_children:
            self._targets(child, defs, uses)

    # -- parameter-name extraction --------------------------------------------

    def _param_name_node(self, node: Node) -> Node | None:
        if node.type in self.identifier_kinds:
            return node
        named = node.child_by_field_name("name")
        if named is not None and named.type in self.identifier_kinds:
            return named
        # typed_parameter / splat: first identifier descendant (``**kw: Any``
        # nests the splat in the typed parameter).
        for child in node.named_children:
            if child.type in self.identifier_kinds:
                return child
            if child.type in _SPLAT_TARGETS:
                return self._param_name_node(child)
        return None


def _split_first_iterable(node: Node) -> tuple[Node | None, list[Node]]:
    """A comprehension's first iterable (evaluated in the enclosing scope) and
    every other part to walk: the body, later ``for`` clauses' iterables, the
    ``if`` filters. ``for`` targets are left out; they bind, not read."""
    first: Node | None = None
    rest: list[Node] = []
    for child in node.named_children:
        if child.type != "for_in_clause":
            rest.append(child)
            continue
        right = child.child_by_field_name("right")
        if first is None:
            first = right
        elif right is not None:
            rest.append(right)
    return first, rest


DIALECT = PythonDefUseDialect()
