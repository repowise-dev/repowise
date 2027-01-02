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
_SPREAD_PARAM = "spread_parameter"  # ``String... names``
_INSTANCEOF = "instanceof_expression"
# ``case String s`` and a part of ``case Point(int x, var y)``.
_PATTERNS = frozenset({"type_pattern", "record_pattern_component"})
_BINDERS = frozenset({_CATCH_PARAM, _SPREAD_PARAM})
_NO_TYPE = frozenset({"modifiers", "line_comment", "block_comment", _DECLARATOR})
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


def _bound_type(name: Node) -> str | None:
    """The type of a name bound outside a typed declaration: a caught exception
    (empty for ``A | B e``, which has no one type to write), or a varargs parameter, which the
    method sees as an array."""
    holder = name.parent
    if holder is not None and holder.type == _DECLARATOR:
        holder = holder.parent
    if holder is None or holder.type not in _BINDERS:
        return None
    kinds = [c for c in holder.named_children if c.type not in _NO_TYPE and c != name]
    typ = next(iter(kinds), None)
    if typ is None:
        return None
    if typ.type == "catch_type" and sum("comment" not in c.type for c in typ.named_children) != 1:
        return ""
    text = node_text(typ)
    return f"{text}[]" if holder.type == _SPREAD_PARAM else text


def _pattern_name(node: Node) -> Node | None:
    """The name a pattern declares, last in ``case String s``."""
    if node.type in _PATTERNS and node.named_children:
        return node.named_children[-1]
    return node.child_by_field_name("name") if node.type == _INSTANCEOF else None


def _pattern_names(fn_node: Node) -> frozenset[str]:
    """Names a pattern in *fn_node* declares."""
    names: set[str] = set()
    stack = [fn_node]
    while stack:
        node = stack.pop()
        name = _pattern_name(node)
        if name is not None:
            names.add(node_text(name))
        stack.extend(node.named_children)
    return frozenset(names)


class JavaDeclaredTypes(DeclaredTypes):
    """Java declarations, including explicit types implied by a ``var`` initializer,
    a caught exception and a varargs parameter."""

    def reaches(self, name: Node, start_line: int, end_line: int) -> bool:
        """False for a caught exception whose handler does not hold the lines:
        it ended, and the same name is a field or another variable there."""
        handler = name.parent.parent if name.parent is not None else None
        if handler is None or handler.type != _CATCH:
            return True
        return handler.start_point[0] < start_line and end_line <= handler.end_point[0] + 1

    def of(self, name: Node) -> str | None:
        declared = super().of(name)
        if declared is None:
            declared = _bound_type(name)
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
        types = tuple(
            node_text(t) for t in (kinds.named_children if kinds else ()) if "comment" not in t.type
        )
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

    def pattern_names(self, fn_node: Node) -> frozenset[str]:
        return _pattern_names(fn_node)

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
        can also be a field; a ``static`` method has none, but a bare name can
        still be a static field. A lambda has none of its own: it reaches the
        enclosing method's (``receiver``)."""
        if fn_node.type in lmap.lambda_kinds:
            return NO_RECEIVER
        modifiers = next((c for c in fn_node.named_children if c.type == "modifiers"), None)
        if modifiers is not None and any(c.type == "static" for c in modifiers.children):
            return self._receiver(frozenset(), implicit=True)
        return self._receiver(lmap.self_identifiers, implicit=True)

    def _binder_identifier(self, node: Node) -> Node | None:
        named = node.child_by_field_name("name")
        if named is not None and named.type in self.identifier_kinds:
            return named
        for child in node.named_children:
            if child.type == "modifiers":  # ``@Ann String... xs``: ``Ann`` binds nothing
                continue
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
        if t == _INSTANCEOF or t in _PATTERNS:
            self._pattern(node, defs, uses)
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

    def _pattern(self, node: Node, defs: list[Occurrence], uses: list[Occurrence]) -> None:
        """``o instanceof String s`` and ``case String s`` declare ``s``."""
        self._process(node.child_by_field_name("left"), defs, uses)
        self._process(node.child_by_field_name("pattern"), defs, uses)
        name = _pattern_name(node)
        start = len(defs)
        if name is not None and name.type in self.identifier_kinds:
            defs.append(self._occ(name))
            self._declare(defs, start, node)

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


DIALECT = JavaDefUseDialect()

# JDK exceptions no method has to declare. One missing here is declared for
# nothing, which still compiles.
_UNCHECKED = frozenset(
    {
        "ArithmeticException", "ArrayIndexOutOfBoundsException", "AssertionError",
        "ClassCastException", "ConcurrentModificationException", "DateTimeException",
        "DateTimeParseException", "Error", "IllegalArgumentException", "IllegalStateException",
        "IndexOutOfBoundsException", "LinkageError", "NoClassDefFoundError",
        "NoSuchElementException", "NullPointerException", "NumberFormatException",
        "OutOfMemoryError", "PatternSyntaxException", "RejectedExecutionException",
        "RuntimeException", "SecurityException", "StackOverflowError",
        "UncheckedIOException", "UnsupportedOperationException",
    }
)  # fmt: skip
_COVERS_ALL = frozenset({"Throwable", "Exception", "java.lang.Throwable", "java.lang.Exception"})


def _last_name(typ: str) -> str:
    return typ.rsplit(".", 1)[-1]


def _may_need_declaring(typ: str) -> bool:
    """False for an unchecked JDK type, written short or in full."""
    short = _last_name(typ)
    return short not in _UNCHECKED or (typ != short and not typ.startswith("java."))


def declared_types(own: tuple[str, ...], caught: tuple[str, ...]) -> tuple[str, ...]:
    """What a helper declares: the types its host does (*own*) and, unless
    those cover them, the checked ones of those *caught* around its lines."""
    needed = [t for t in caught if _may_need_declaring(t)]
    if any(t in _COVERS_ALL for t in own):
        needed = [t for t in needed if _last_name(t) == "Throwable"]
    return tuple(dict.fromkeys((*own, *needed)))


def thrown_types(fn_node: Node) -> tuple[str, ...]:
    """The types *fn_node*'s own ``throws`` clause names."""
    clause = next((c for c in fn_node.named_children if c.type == "throws"), None)
    if clause is None:
        return ()
    return tuple(node_text(t) for t in clause.named_children if "comment" not in t.type)
