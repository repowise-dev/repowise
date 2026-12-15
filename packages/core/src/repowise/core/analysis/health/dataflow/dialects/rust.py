"""Rust ``DefUseDialect``.

Classifies each identifier in a statement as a write (def) or a read (use).
Rust's write sites are: ``let`` declarations (whose pattern may destructure --
tuple, slice, struct, ``&``-reference, ``ref`` / ``mut`` binders), plain
assignments (``assignment_expression``), compound assignments
(``compound_assignment_expr``, read-modify-write), the binder of a ``for``
pattern, and the pattern of a ``let_condition`` (``if let`` / ``while let``).
Place-expression targets -- field (``self.f = ...``), index (``arr[i] = ...``),
and deref (``*ptr = ...``) -- bind no *local*, so their base identifiers are
reads. A ``self_parameter`` is seeded like a Go receiver so a span reading
``self`` infers it as an IN.

Two conservatisms keep the promotion pass's must-def reasoning sound on
expression-oriented grammar the CFG does not open up:

* a ``match`` (and any control-flow expression met in *expression* position)
  stays a single CFG statement, so a write inside it executes only on some
  path -- it is recorded as both a def and a use (a may-def), which can only
  ever refuse a promotion, never license one;
* a ``let_condition`` binder only binds when the pattern matches, so it is a
  may-def too (unlike a ``for`` binder, which binds on every body entry).

Macro bodies (``format!(...)``) are walked as token trees, so identifiers
inside them still register as reads, and so do the names a string literal in
one captures inline (``"{name}"``, ``"{x:>width$}"``, Rust 2021 format args);
a macro that *binds* a local is invisible, which errs toward extra refusals,
never a wrong proof. Statement-position
control flow arrives here already unwrapped from its ``expression_statement``
carrier by the CFG builder (``statement_wrapper_kinds``).
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from .base import (
    NO_RECEIVER,
    BaseDefUseDialect,
    DeclaredTypes,
    Occurrence,
    Receiver,
    StatementDefUse,
    echoes,
    node_text,
)

if TYPE_CHECKING:
    from tree_sitter import Node

    from ...complexity.languages import LanguageNodeMap

# Write-site / structural node kinds (kept in lockstep with the Rust
# ``LanguageNodeMap``; declared here so the traversal needs no lmap threading).
_ASSIGN_KINDS = frozenset({"assignment_expression"})
_AUG_KINDS = frozenset({"compound_assignment_expr"})
_LET_DECL = "let_declaration"
_LET_CONDITION = "let_condition"  # ``if let PAT = expr`` / ``while let ...``
_MATCH_ARM = "match_arm"  # ``PAT [if guard] => value``
# Pattern containers whose identifier leaves are binders (defs).
_PATTERN_CONTAINERS = frozenset(
    {
        "tuple_pattern",
        "slice_pattern",
        "or_pattern",
        "reference_pattern",
        "mut_pattern",
        "captured_pattern",
        "ref_pattern",
        "match_pattern",
        "parenthesized_pattern",
    }
)
# Patterns that carry a *type* side to skip (``Some(v)`` / ``Point { x }`` --
# the type is a plain ``identifier`` node in tuple-struct position, so a naive
# descent would mint a phantom def for ``Some``).
_TYPED_PATTERNS = frozenset({"tuple_struct_pattern", "struct_pattern"})
_FIELD_PATTERN = "field_pattern"
# Shorthand struct-pattern binder leaf (``Point { x, y }``).
_SHORTHAND_BINDER = "shorthand_field_identifier"
# Place-expression targets that bind no local: field / index / deref.
_PLACE_TARGETS = frozenset({"field_expression", "index_expression", "unary_expression"})
# Control-flow expressions met in expression position (or as the mega-statement
# a ``match`` stays): their writes are may-defs.
_CONDITIONAL_KINDS = frozenset(
    {
        "match_expression",
        "if_expression",
        "if_let_expression",
        "while_expression",
        "while_let_expression",
        "for_expression",
        "loop_expression",
    }
)
# A ``scoped_identifier`` (``Vec::new`` / ``Color::Red``) is a path, never a
# local variable; its component identifiers are skipped wholesale.
_SCOPED_IDENTIFIER = "scoped_identifier"
# A string literal inside a macro's token tree: a format string whose inline
# captures (``{name}``, ``{x:>width$}``) read locals the tree never names.
_MACRO_TOKEN_TREE = "token_tree"
_STRING_KINDS = frozenset({"string_literal", "raw_string_literal"})
# ``{{`` is a literal brace; a capture is ``{ident}`` or ``{ident:spec}``, and a
# spec may name a width or precision argument as ``ident$``.
_FORMAT_PIECE = re.compile(
    r"\{\{|\{([A-Za-z_][A-Za-z0-9_]*)?(?::([^{}]*))?\}"
)
_SPEC_ARG = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\$")
# Nested scopes whose identifiers belong to a different function; an
# ``async_block`` captures like a closure and runs later.
_SCOPE_BOUNDARIES = frozenset({"closure_expression", "function_item", "async_block"})


class RustDefUseDialect(BaseDefUseDialect):
    language = "rust"
    member_access_kinds = frozenset({"field_expression"})
    receiver_write_kinds = _ASSIGN_KINDS | _AUG_KINDS
    declared_types = DeclaredTypes(frozenset({"parameter", "let_declaration"}))
    keyword_kinds = frozenset()  # struct-literal field names are not reads.
    # ``self`` is its own node type in tree-sitter-rust, not an ``identifier``;
    # without it here every ``self.field`` read would drop its receiver (Go and
    # Python receivers are plain identifiers, so only Rust needs the addition).
    identifier_kinds = frozenset({"identifier", "self"})

    # A nested ``fn`` item is visible in the enclosing block, like Python.
    enclosing_binder_kinds = frozenset({"function_item"})

    def _is_scope_boundary(self, node: Node) -> bool:
        return node.type in _SCOPE_BOUNDARIES

    def collect_reads(self, node: Node | None, out: list[Occurrence]) -> None:
        """Like the base collector, but a path (``Vec::new``) reads nothing and
        a macro's format string reads what it captures."""
        if node is not None and node.type == _SCOPED_IDENTIFIER:
            return
        if node is not None and node.type in _STRING_KINDS:
            out.extend(_format_captures(node))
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
        """Names bound by the signature: each ``parameter``'s pattern (which
        may destructure) plus a ``self_parameter``, seeded like a Go receiver."""
        params_node = fn_node.child_by_field_name("parameters")
        if params_node is None:
            return ()
        out: list[Occurrence] = []
        sink: list[Occurrence] = []
        for child in params_node.named_children:
            if child.type == "self_parameter":
                for sub in child.children:
                    if sub.type == "self":
                        out.append(self._occ(sub))
                        break
                continue
            self._targets(child.child_by_field_name("pattern"), out, sink)
        return tuple(out)

    def receiver_decl(self, fn_node: Node) -> str | None:
        """The ``self_parameter`` as written (``&self``, ``&mut self``, ``self``)."""
        params = fn_node.child_by_field_name("parameters")
        found = next(
            (c for c in params.named_children if c.type == "self_parameter"), None
        ) if params is not None else None
        return node_text(found) if found is not None else None

    def _own_receiver(self, fn_node: Node, lmap: LanguageNodeMap) -> Receiver | None:
        """``self`` when the signature takes it (``self_parameter``)."""
        params = fn_node.child_by_field_name("parameters")
        if params is None or not any(c.type == "self_parameter" for c in params.named_children):
            return NO_RECEIVER
        return self._receiver(lmap.self_identifiers)

    # -- head (loop clause / if condition) ------------------------------------

    def _head(
        self, node: Node, lmap: LanguageNodeMap, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        t = node.type
        if t in lmap.loop_kinds:
            pattern = node.child_by_field_name("pattern")
            if pattern is not None:  # ``for PAT in expr`` -- binds every entry
                start = len(defs)
                self._targets(pattern, defs, uses)
                self._loop_scoped(defs, start)
                self._process(node.child_by_field_name("value"), defs, uses)
            else:  # ``while cond`` / ``while let`` / bare ``loop`` (no head)
                self._condition(node.child_by_field_name("condition"), defs, uses)
        elif t in lmap.branch_kinds:
            self._condition(node.child_by_field_name("condition"), defs, uses)
        else:
            self._process(node, defs, uses)

    def _condition(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """An ``if`` / ``while`` condition; a ``let_condition`` binds its
        pattern only when it matches, so those binders are may-defs."""
        if node is None:
            return
        if node.type == _LET_CONDITION:
            binders: list[Occurrence] = []
            self._targets(node.child_by_field_name("pattern"), binders, uses)
            defs.extend(binders)
            uses.extend(echoes(binders))
            self._process(node.child_by_field_name("value"), defs, uses)
        else:
            self._process(node, defs, uses)

    # -- the unified expression / statement walk ------------------------------

    def _process(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
        if t == "use_declaration":
            return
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
        if t == _LET_DECL:
            start = len(defs)
            self._targets(node.child_by_field_name("pattern"), defs, uses)
            # ``let`` binds a new name (shadowing included) from the end of
            # the statement, so its own initializer reads the outer one.
            value = node.child_by_field_name("value")
            # ``let x;`` is assigned later: the borrow checker proves it.
            self._declare(defs, start, node, valueless=value is None)
            self._process(value, defs, uses)
            # ``let ... else { diverge }``: the arm runs only on mismatch, so
            # anything it writes is a may-def.
            alternative = node.child_by_field_name("alternative")
            if alternative is not None:
                self._process_may_def(alternative, defs, uses)
            return
        if t in _CONDITIONAL_KINDS:
            self._process_may_def(node, defs, uses)
            return
        if t == _LET_CONDITION:
            self._condition(node, defs, uses)
            return
        if t == _MATCH_ARM:
            self._arm_pattern(node.child_by_field_name("pattern"), defs, uses)
            self._process(node.child_by_field_name("value"), defs, uses)
            return
        if t == _SCOPED_IDENTIFIER:  # a path, never a local read
            return
        if t in _STRING_KINDS:
            uses.extend(_format_captures(node))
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

    def _arm_pattern(
        self, pattern: Node | None, defs: list[Occurrence], uses: list[Occurrence]
    ) -> None:
        """A match arm's pattern binds the names it holds for the arm's value.

        The arm sits inside a ``match`` the CFG keeps as one statement, so these
        are may-defs like the arm's other writes. A bare capitalised name
        (``None``, ``MAX``) is a unit variant or a constant, not a binder: Rust
        lints a capitalised binding, so the convention holds. The guard
        (``y if y > 2``) only reads.
        """
        if pattern is None:
            return
        guard = pattern.child_by_field_name("condition")
        binders: list[Occurrence] = []
        for child in pattern.named_children:
            if guard is None or child.id != guard.id:
                self._targets(child, binders, uses)
        # The names exist from the end of the pattern, so the arm's value on
        # the same line reads them, not an outer variable.
        self._declare(binders, 0, pattern)
        defs.extend(b for b in binders if not b.name[:1].isupper())
        self._process(guard, defs, uses)

    # -- write-target extraction (assignment LHS + binding patterns) ----------

    def _targets(self, node: Node | None, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        if node is None:
            return
        t = node.type
        if t == _SCOPED_IDENTIFIER:  # a path (``std::i32::MAX``) never binds
            return
        if t in self.identifier_kinds or t == _SHORTHAND_BINDER:
            defs.append(self._occ(node))
            return
        if t in _PATTERN_CONTAINERS:
            for child in node.named_children:
                self._targets(child, defs, uses)
            return
        if t in _TYPED_PATTERNS:  # skip the type side (``Some`` / ``Point``)
            type_node = node.child_by_field_name("type")
            for child in node.named_children:
                if type_node is not None and child.id == type_node.id:
                    continue
                self._targets(child, defs, uses)
            return
        if t == _FIELD_PATTERN:  # ``x: pat`` descends; shorthand ``x`` binds
            pattern = node.child_by_field_name("pattern")
            if pattern is not None:
                self._targets(pattern, defs, uses)
            else:
                name = node.child_by_field_name("name")
                if name is not None:
                    self._targets(name, defs, uses)
            return
        if t in _PLACE_TARGETS:  # ``obj.f`` / ``a[i]`` / ``*p``: bases are reads
            self.collect_reads(node, uses)
            return
        for child in node.named_children:
            self._targets(child, defs, uses)


def _format_captures(node: Node) -> list[Occurrence]:
    """The locals a string literal in a macro's token tree reads by inline
    capture. Any macro counts, not only the ``format_args!`` family: a capture
    in a string some other macro never formats is an extra read, which can
    only add a parameter or refuse a span, never drop a needed input."""
    parent = node.parent
    if parent is None or parent.type != _MACRO_TOKEN_TREE:
        return []
    text = (node.text or b"").decode("utf-8", "replace")
    row, col = node.start_point
    out: list[Occurrence] = []
    for piece in _FORMAT_PIECE.finditer(text):
        names = [(piece.group(1), piece.start(1))] if piece.group(1) else []
        spec = piece.group(2)
        if spec:
            base = piece.start(2)
            names += [(m.group(1), base + m.start(1)) for m in _SPEC_ARG.finditer(spec)]
        for name, at in names:
            if name == "self":
                continue
            # Line and column of the name inside a literal that may span lines.
            before = text[:at]
            lines_down = before.count("\n")
            column = at - before.rfind("\n") - 1 if lines_down else col + at
            out.append(Occurrence(name=name, line=row + 1 + lines_down, column=column))
    return out


#: Methods whose result holds a mutable borrow of their receiver: every
#: ``*_mut`` accessor (``get_mut``, ``iter_mut``, ``as_mut``, ``last_mut``)
#: plus the std ones not named so. Ceiling: a user method returning
#: ``&mut`` under another name is not seen; reading signatures would catch it.
_MUT_BORROW_METHODS = frozenset({"entry", "drain"})


def mut_borrow_roots(fn_node: Node) -> dict[str, frozenset[str]]:
    """Per local of *fn_node*, the other names whose value it may hold a
    mutable borrow into (``let files = vec![(p, &mut theme.index)]`` gives
    ``files -> {theme}``; ``let node = self.tree.get_mut(id)`` gives
    ``node -> {self}``), followed through locals that borrow in turn.

    Flow-insensitive over the whole function: any ``let``, assignment or
    ``for`` binder whose value takes such a borrow counts, which can only
    refuse more. A call that hands both a borrower and its owner to one
    helper does not compile while the borrow lives.
    """
    direct: dict[str, set[str]] = {}
    stack = [fn_node]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        binder, value = _binding_parts(node)
        if binder is None or value is None:
            continue
        roots = _mut_borrowed_roots(value)
        if not roots:
            continue
        names: list[Occurrence] = []
        DIALECT._targets(binder, names, [])
        for occ in names:
            direct.setdefault(occ.name, set()).update(roots)
    out: dict[str, frozenset[str]] = {}
    for name in direct:
        seen: set[str] = set()
        todo = [name]
        while todo:
            for root in direct.get(todo.pop(), ()):
                if root not in seen:
                    seen.add(root)
                    todo.append(root)
        seen.discard(name)
        if seen:
            out[name] = frozenset(seen)
    return out


def _binding_parts(node: Node) -> tuple[Node | None, Node | None]:
    """The binder and the value of a ``let``, an assignment or a ``for``."""
    if node.type == _LET_DECL:
        return node.child_by_field_name("pattern"), node.child_by_field_name("value")
    if node.type in _ASSIGN_KINDS:
        return node.child_by_field_name("left"), node.child_by_field_name("right")
    if node.type == "for_expression":
        return node.child_by_field_name("pattern"), node.child_by_field_name("value")
    return None, None


def _mut_borrowed_roots(value: Node) -> set[str]:
    """The root names *value* takes a mutable borrow of anywhere inside it."""
    roots: set[str] = set()
    stack = [value]
    while stack:
        node = stack.pop()
        stack.extend(node.named_children)
        target: Node | None = None
        if node.type == _MACRO_TOKEN_TREE:
            # ``vec![(p, &mut theme.index)]``: tokens, not expressions. Only the
            # ``&mut name`` shape is read here; a ``*_mut`` call inside a macro
            # is not (ceiling).
            kids = node.children
            roots.update(
                node_text(kids[k + 1])
                for k in range(1, len(kids) - 1)
                if kids[k].type == "mutable_specifier"
                and kids[k - 1].type == "&"
                and kids[k + 1].type in ("identifier", "self")
            )
        elif node.type == "reference_expression" and any(
            c.type == "mutable_specifier" for c in node.children
        ):
            target = node.child_by_field_name("value")
        elif node.type == "call_expression":
            fn = node.child_by_field_name("function")
            method = fn.child_by_field_name("field") if fn is not None else None
            name = node_text(method) if method is not None else ""
            if fn is not None and fn.type == "field_expression" and (
                name.endswith("_mut") or name in _MUT_BORROW_METHODS
            ):
                target = fn.child_by_field_name("value")
        root = _root_name(target)
        if root is not None:
            roots.add(root)
    return roots


def _root_name(node: Node | None) -> str | None:
    """The variable a place or receiver expression starts from
    (``self.tree.nodes[i]`` -> ``self``, ``node.value()`` -> ``node``), None
    when it starts from a free function's result or a literal."""
    while node is not None:
        if node.type in ("identifier", "self"):
            return node_text(node)
        if node.type == "call_expression":
            fn = node.child_by_field_name("function")
            node = fn if fn is not None and fn.type == "field_expression" else None
            continue
        if node.type in ("field_expression", "index_expression", "unary_expression",
                         "reference_expression", "parenthesized_expression", "try_expression"):
            node = node.child_by_field_name("value") or (
                node.named_children[0] if node.named_children else None
            )
        else:
            return None
    return None


DIALECT = RustDefUseDialect()
