"""C++ declarations as type-engine facts. Bodies are read by :mod:`.cpp_body`.

A namespace is a ``TypeDecl`` of kind ``namespace``, one per file and full name (``a::b``,
``::`` for the global one). An anonymous or ``inline`` one adds no name: its members are
those of the one around it. What a scope holds is a member, whatever its kind:

==============  ====================================================================
kind            what the member holds
==============  ====================================================================
``function``    of a namespace, ``method`` and ``constructor`` (``.ctor``) of a class
``variable``    ``ret``; ``field`` in a class
``enumerator``  ``ret``, its enum. One of a plain ``enum`` is a member of the scope around
                it too
``alias``       ``ret``, with its own type parameters (``using X = T``, ``typedef``)
``using``       ``ret``, the name it brings in; ``*`` for ``using namespace``
``inline``      an inline namespace in this one
``macro``       in ``::``, as a macro has no scope
``undef``       in ``::``, where a file takes a macro back
``type``        ``value``: ``(name, arity)`` of a type declared here
``forward``     a type declared here and defined elsewhere: a nested one in an ``impl``
``special``     the same of a specialisation of the template of that name
``init``        what a file runs outside any function
==============  ====================================================================

A definition outside its class or namespace (``R A::f() {}``) is a member of an ``impl``
that targets ``A``. A specialisation is a type of its own, its arguments in the name, with
the template it is one of as target. In the bounds of a declaration ``=T`` is the default
of its parameter ``T``, ``...T`` marks a pack and ``#N`` a value.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from typing import Any

from tree_sitter import Parser, Range

from ...cpp_export_macros import misread_scope_keyword
from ...parser_helpers import cpp_template_type_name
from ...type_engine.facts import (
    UNREAD,
    Body,
    Bound,
    Expr,
    FlowFacts,
    Header,
    Member,
    Param,
    TRef,
    TypeDecl,
)
from ..grammars import _get_language
from .cpp_body import BodyReader, bodied, macro_value, macro_variables, shows_nothing
from .cpp_syntax import AUTO, GIVEN, SPECIFIERS, Declared, child_of, final, first, text
from .symbols import SymbolIds

GLOBAL = "::"
_KINDS = {
    "class_specifier": "class", "struct_specifier": "struct",
    "union_specifier": "union", "enum_specifier": "enum",
}  # fmt: skip
#: Holds declarations of the scope around it.
_CONTAINERS = frozenset(
    {"preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef"}
    | {"declaration_list", "ERROR", "labeled_statement", "export_declaration"}
)
_WORDS = {"static": "static", "virtual": "virtual", "explicit": "explicit", "extern": "extern", "mutable": "mutable"}
_SPECIFYING = frozenset(
    {"storage_class_specifier", "virtual", "explicit_function_specifier", "type_qualifier"}
)
_ACCESS = frozenset({"public", "protected", "private"})
_NO_BODY = frozenset({"delete_method_clause", "default_method_clause", "pure_virtual_clause"})


def _arms(node: Any, around: tuple[str, ...]) -> tuple[str, ...]:
    """What has to be defined for the code in *node*, where one name says it."""
    if node.type == "preproc_else":
        above = node.parent
        tested = _tested(above) if above is not None else None
        # What is around already says that the arm above is read.
        return (*around[:-1], _turned(tested)) if tested is not None else around
    tested = _tested(node)
    return (*around, tested) if tested is not None else around


def _tested(node: Any) -> str | None:
    if node.type == "preproc_ifdef":
        word = "!" if any(c.type == "#ifndef" for c in node.children) else ""
        return f"if {word}{text(node.child_by_field_name('name'))}"
    tested = node.child_by_field_name("condition") if node.type == "preproc_if" else None
    word = ""
    if tested is not None and tested.type == "unary_expression" and text(tested).startswith("!"):
        word, tested = "!", tested.child_by_field_name("argument")
    if tested is None or tested.type != "preproc_defined":
        return None
    return f"if {word}{text(first(tested))}"


def _turned(tested: str) -> str:
    return f"if {tested[4:]}" if tested.startswith("if !") else f"if !{tested[3:]}"


def lower_cpp(root: Any, source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(ids, source)
    file.items(root.named_children, file.scope(GLOBAL))
    return file.facts()


class _Scope:
    """A namespace or a class while its declarations are read."""

    __slots__ = ("members", "name", "number", "space", "unnamed")

    def __init__(self, space: str, number: int | None = None, name: str = "") -> None:
        #: The full name of the namespace, or of the one around the class.
        self.space = space
        #: The place of the class among the types, None for a namespace.
        self.number = number
        self.name = name
        self.members: list[Member] = []
        self.unnamed = 0


class _File(BodyReader):
    def __init__(self, ids: SymbolIds, source: bytes) -> None:
        super().__init__(ids)
        self._source = source
        self._namespaces: dict[str, _Scope] = {}
        self._types: list[TypeDecl | None] = []
        self._classes: dict[int, _Scope] = {}
        self._impls: dict[tuple[Any, ...], int] = {}
        self._bodies: list[Body] = []
        #: Where a type that a declaration defines belongs.
        self._at = self.scope(GLOBAL)
        #: The scope of the function whose body is read.
        self._home = self._at
        #: The scopes of functions around, innermost last: a type in a body has none.
        self._functions = 0
        self._inside = False
        #: The class whose member the body around belongs to.
        self._around: TRef = None
        #: In a namespace without a name: nothing there is seen by another file.
        self._hidden = False
        #: ``if X`` or ``if !X`` for each ``#ifdef X`` around, as a mod of a type.
        self._arms: tuple[str, ...] = ()
        #: Name and parameters of a function whose body the parser lost, as `#if` splits a brace.
        self._head: tuple[Any, tuple[Param, ...]] | None = None
        #: What :meth:`ahead` has noted.
        self._ahead: set[tuple[str, str]] = set()

    def scope(self, space: str) -> _Scope:
        return self._namespaces.setdefault(space, _Scope(space))

    def _missed(self) -> None:
        """Keep the calls in what the parser could not read."""
        missed = [
            (start, call)
            for start, call in self.ids.called.items()
            if start not in self.read and call.receiver_name is None
        ]
        if missed:
            root = tuple(
                ("unread", ("n", call.target_name, None, None), i) for i, (_, call) in enumerate(missed)
            )
            self.scope(GLOBAL).members.append(Member("", "init", body=len(self._bodies)))
            self._bodies.append(Body(("block", root), tuple((s, c.line) for s, c in missed)))

    def facts(self) -> FlowFacts:
        self._missed()
        types = [
            t._replace(members=tuple(self._classes[i].members)) if i in self._classes else t
            for i, t in enumerate(self._types)
            if t is not None
        ]
        for space, held in self._namespaces.items():
            if held.members or space != GLOBAL:
                types.append(TypeDecl(space, "namespace", members=tuple(held.members)))
        return FlowFacts(Header(tuple(types)), tuple(self._bodies))

    # -- Scopes ----------------------------------------------------------------

    def items(self, nodes: Iterable[Any], at: _Scope, templates: tuple[Any, ...] = ()) -> None:
        for node in nodes:
            self._item(node, at, templates)

    def _item(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        kind = node.type
        before, self._at = self._at, at
        try:
            read = _ITEMS.get(kind)
            if read is not None:
                read(self, node, at, templates)
            elif kind in _KINDS:
                if node.child_by_field_name("body") is None and not self._inside:
                    at.members.append(Member(text(node.child_by_field_name("name")), "forward"))
                self.based_on(node, templates)
            elif kind in _CONTAINERS:
                tested = node.child_by_field_name("condition")
                if tested is not None:
                    self._loose(tested, at, ())
                arms, self._arms = self._arms, _arms(node, self._arms)
                self.items(node.named_children, at)
                self._arms = arms
        finally:
            self._at = before

    def _template(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        for child in node.named_children:
            if child.type not in ("template_parameter_list", "requires_clause", "comment"):
                self._item(child, at, (*templates, node))

    def _namespace(self, node: Any, at: _Scope, _templates: tuple[Any, ...]) -> None:
        name = node.child_by_field_name("name")
        inner = at
        if name is not None:
            path = "::".join(p for p in "".join(text(name).split()).split("::") if p != "inline")
            # ``namespace a::b`` declares ``a``, too.
            for outer in range(path.count("::")):
                self._inner(at, path.rsplit("::", outer + 1)[0])
            if any(c.type == "inline" for c in node.children):
                at.members.append(Member(path, "inline"))
            else:
                inner = self._inner(at, path)
        body = node.child_by_field_name("body")
        if body is not None:
            hidden, self._hidden = self._hidden, self._hidden or name is None
            self.items(body.named_children, inner)
            self._hidden = hidden

    def _inner(self, at: _Scope, path: str) -> _Scope:
        """The namespace *path* in *at*."""
        return self.scope(path if at.space == GLOBAL else f"{at.space}::{path}")

    def _linkage(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        body = node.child_by_field_name("body")
        if body is not None:
            self._item(body, at, templates)

    def _macro(self, node: Any, _at: _Scope, _templates: tuple[Any, ...]) -> None:
        named = node.child_by_field_name("name")
        if named is None or named.start_point[0] != node.start_point[0]:
            # The parser lost its way in the text of the macro: this is a name after it.
            return
        name = text(named)
        params = node.child_by_field_name("parameters")
        made = ()
        if params is not None:
            made = tuple(Param(text(c) or "...") for c in params.named_children if c.type != "comment")
            if text(params).rstrip(") \t").endswith("...") and (not made or made[-1].name != "..."):
                made = (*made, Param("..."))
        value = text(node.child_by_field_name("value"))
        mods, held = ((), None) if params is not None else (("object",), macro_value(value))
        if params is None and _is_list(value):
            mods = ("object", "many")
        if renamed := _renamed_at(made, value):
            mods = ("renames", *renamed)
        symbol = self.ids.at(node, name)
        self.scope(GLOBAL).members.append(
            Member(
                name,
                "macro",
                made,
                bounds=macro_variables(value, {p.name for p in made}),
                ret=held,
                mods=mods,
                symbol_id=symbol,
                line=node.start_point[0] + 1,
            )
        )

    def _directive(self, node: Any, _at: _Scope, _templates: tuple[Any, ...]) -> None:
        if text(node.child_by_field_name("directive")).replace(" ", "") == "#undef":
            name = text(node.child_by_field_name("argument")).split()
            if name:
                self.scope(GLOBAL).members.append(Member(name[0], "undef", line=node.start_point[0] + 1))

    # -- Types -----------------------------------------------------------------

    def ahead(self, node: Any) -> None:
        name = text(node.child_by_field_name("name"))
        if not self._inside and not self._bare(node) and (self._at.space, name) not in self._ahead:
            self._ahead.add((self._at.space, name))
            self.scope(self._at.space).members.append(Member(name, "forward"))

    def defined(self, node: Any, name: str | None = None) -> TRef:
        return self.based_on(node, (), name)

    def based_on(self, node: Any, templates: tuple[Any, ...], name: str | None = None) -> TRef:
        """The type the specifier *node* defines, declared in the scope around it. *name*
        for one that only a ``typedef`` names."""
        body = node.child_by_field_name("body")
        named = node.child_by_field_name("name")
        if body is None:
            return None
        if misread := (named is None and name is None):
            self._at.unnamed += 1
            name = f"{{{self._at.unnamed}}}"
        at = self._at
        target: TRef = None
        qualifier: TRef = None
        mods: tuple[str, ...] = ()
        shown = name
        if named is not None:
            ref = self.ref(named)
            if ref is None or ref[0] != "n":
                return UNREAD
            name, qualifier = ref[1], ref[3]
            shown = self._shown(named)
            if ref[2] is not None:
                target = ("n", name, ref[2], None)
                name = "".join(text(self.last(named).parent).split())
                mods = ("special",)
        assert name is not None and shown is not None
        plain = str(target[1]) if target is not None else name
        symbol = self._symbol(shown, *templates, node, *((node.parent,) if named is None else ()))
        kind = _KINDS[node.type]
        if kind == "enum" and any(c.type in ("class", "struct") for c in node.children):
            mods = (*mods, "scoped")
        elif kind == "enum" and node.child_by_field_name("base") is not None:
            mods = (*mods, "sized")
        tparams, bounds = self._parameters(templates)
        local = self._inside
        space = f"{at.space}@{self._functions}" if local and at.number is None else at.space
        if qualifier is not None and at.number is None and qualifier[0] == "n":
            # ``struct A::B { }``
            self._at = at = self._impl(qualifier, at, ((), ()))
            local = False
        outer = at.number
        if local and outer is None and self._around is not None:
            outer = self._around_local(at, space)
        number = len(self._types)
        bases = child_of(node, "base_class_clause") if kind != "enum" else None
        made = TypeDecl(
            name, kind, space, tparams,
            bounds=bounds,
            bases=self._bases(bases) if bases is not None else (),
            outer=outer,
            mods=(*mods, "local") if local else mods,
            symbol_id=symbol,
            line=node.start_point[0] + 1,
            target=target,
        )  # fmt: skip
        self._types.append(made)
        if at.number is not None or not local:
            kind_here = "special" if "special" in mods else "type"
            at.members.append(Member(plain, kind_here, mods=self._arms, value=(name, len(tparams))))
        inner = self._classes[number] = _Scope(at.space, number, plain)
        base: TRef = ("n", name, None, None)
        if kind == "enum":
            self._enumerators(body, inner, at if "scoped" not in mods else None, base)
        else:
            self._read_class(body, inner, at)
        if misread and kind in ("struct", "union") and self._bare(node):
            # What an unnamed one holds belongs to the scope around it.
            at.members.extend(m for m in inner.members if m.kind == "field")
        if local and at.number is None:
            inside = space if outer is None else f"{space}.impl#{outer}"
            return ("local", name, inside, len(tparams))
        return base

    def _shown(self, named: Any) -> str:
        """The name that the symbol of a type has."""
        if named.type == "template_type":
            return cpp_template_type_name(named, "")
        return text(self.last(named) if named.type == "qualified_identifier" else named)

    def _around_local(self, at: _Scope, space: str) -> int:
        """What the class of the function around a local type has is seen there, too."""
        outer = len(self._types)
        self._types.append(TypeDecl(f"impl#{outer}", "impl", space, target=self._around))
        self._classes[outer] = _Scope(at.space, outer)
        return outer

    def _read_class(self, body: Any, inner: _Scope, at: _Scope) -> None:
        # A field of a local class starts when the class is made, not in the function around it.
        self._read_items(body.named_children, inner, at)

    @staticmethod
    def _bare(node: Any) -> bool:
        around = node.parent
        return around is not None and around.child_by_field_name("declarator") is None

    def _symbol(self, name: str, *nodes: Any) -> str | None:
        """The symbol that a declaration spread over *nodes* became."""
        asked: set[int] = set()
        for node in nodes:
            line = node.start_point[0]
            if line in asked:
                continue
            asked.add(line)
            found = self.ids.at(node, name)
            if found is not None:
                return found
        return None

    def _bases(self, clause: Any) -> tuple[TRef, ...]:
        read: list[TRef] = []
        for i, child in enumerate(clause.children):
            if child.type in ("type_identifier", "qualified_identifier", "template_type", "decltype"):
                base = self.type(child)
                after = clause.children[i + 1 : i + 2]
                read.append(("pack", base) if after and after[0].type == "..." else base)
        return tuple(read)

    def _enumerators(self, body: Any, inner: _Scope, around: _Scope | None, of: TRef) -> None:
        for child in self._through_arms(body):
            if child.type != "enumerator":
                continue
            named = child.child_by_field_name("name")
            made = Member(text(named), "enumerator", ret=of, line=named.start_point[0] + 1)
            inner.members.append(made)
            if around is not None:
                around.members.append(made)

    def _through_arms(self, node: Any) -> Iterator[Any]:
        for child in node.named_children:
            if child.type in _CONTAINERS:
                yield from self._through_arms(child)
            else:
                yield child

    def _parameters(self, templates: tuple[Any, ...]) -> tuple[tuple[str, ...], tuple[Bound, ...]]:
        """The template parameters of all *templates* and what is known of them."""
        names: list[str] = []
        bounds: list[Bound] = []
        for template in templates:
            if child_of(template, "requires_clause") is not None:
                bounds.append(Bound("?", UNREAD))
            listed = template.child_by_field_name("parameters")
            for child in listed.named_children if listed is not None else ():
                kind = child.type
                if kind == "comment":
                    continue
                if kind == "template_template_parameter_declaration":
                    child = final(child) or child
                default = child.child_by_field_name("default_type") or child.child_by_field_name(
                    "default_value"
                )
                if kind.endswith("type_parameter_declaration") or (child is not None and child.type.endswith(
                    "type_parameter_declaration"
                )):
                    named = child.child_by_field_name("name") or child_of(child, "type_identifier")
                    name = text(named)
                else:
                    made = self.wrapped(self.based(child), child.child_by_field_name("declarator"))
                    name = text(made.node)
                    bounds.append(Bound(f"#{name or len(names)}", made.type))
                name = name or f"#{len(names)}"
                if kind.startswith("variadic"):
                    bounds.append(Bound(f"...{name}", UNREAD))
                if default is not None:
                    is_type = child.child_by_field_name("default_type") is not None
                    ref: TRef = self.descriptor(default) if is_type else ("val", "".join(text(default).split()))
                    bounds.append(Bound(f"={name}", ref))
                names.append(name)
        return tuple(names), tuple(bounds)

    # -- What the parser nests wrongly ---------------------------------------------

    def directive(self, node: Any) -> None:
        if node.type == "preproc_call":
            self._directive(node, self._at, ())
        else:
            self._macro(node, self._at, ())

    def outside(self, nodes: list[Any]) -> None:
        at = self._home
        if at.number is not None and any(_is_qualified(node) for node in nodes):
            at = self.scope(at.space)
        around, self._around = self._around, None
        self._read_items(nodes, at, self._at)
        self._around = around

    def _read_items(self, nodes: Iterable[Any], at: _Scope, back: _Scope) -> None:
        """Read declarations of *at* that stand in the body around, and go *back* to it."""
        sites, inside, caller = self.sites, self._inside, self.caller
        self.sites, self._inside, self.caller = None, False, None
        self.items(nodes, at)
        self.sites, self._inside, self._at, self.caller = sites, inside, back, caller

    def _field(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        behind = self._behind_a_label(node)
        if behind is None:
            self._declaration(node, at, templates)
        else:
            self.items(behind, at)

    def _behind_a_label(self, node: Any) -> list[Any] | None:
        """The member after ``MACRO(X) private:``. Without a semicolon after the macro it reads
        as the width of a field ``private``. None for any other field."""
        width = child_of(node, "bitfield_clause")
        if width is None:
            return None
        labelled = text(node.child_by_field_name("declarator")) in _ACCESS
        # ``signals:`` and ``private slots:``
        broken = any(c.type == "ERROR" for c in (*node.children, *width.children))
        around = node.parent
        if not (labelled or broken) or around is None or around.type != "field_declaration_list":
            return None
        opening, closing = around.children[0], around.children[-1]
        keyword = around.parent.children[0] if around.parent is not None else opening
        colon = width.children[0]
        if closing.type != "}" or closing.is_missing:
            return None
        parts = [_range(keyword), _range(opening), _range(closing)]
        parts.insert(2, Range(colon.end_point, node.end_point, colon.end_byte, node.end_byte))
        read = Parser(_get_language("cpp"), included_ranges=parts).parse(self._source)
        made = read.root_node.named_children
        body = made[0].child_by_field_name("body") if made else None
        return list(body.named_children) if body is not None else None

    # -- Functions and variables -------------------------------------------------

    def _declaration(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        """What a declaration declares: a type, functions, variables or fields."""
        written = node.child_by_field_name("type")
        base = self._typed(node, written, templates)
        mods = self._mods(node)
        declarators = node.children_by_field_name("declarator")
        if not declarators and not self._inside and base is not None and base[0] == "n":
            # ``class Node;``
            at.members.append(Member(base[1], "forward"))
        for declarator in declarators:
            value = None
            braces = bodied(declarator)
            if declarator.type == "init_declarator":
                value = declarator.child_by_field_name("value")
                declarator = declarator.child_by_field_name("declarator")
            made = self.wrapped(base, declarator)
            if made.node is None:
                if declarator is not None and declarator.type == "operator_cast":
                    self._function(node, declarator, made, at, templates, mods)
                continue
            if made.function is not None or made.node.type == "operator_cast":
                self._function(node, declarator, made, at, templates, mods, braces)
                continue
            value = value or node.child_by_field_name("default_value")
            if value is None:
                value = child_of(node, "initializer_list", "argument_list")
            params = self._misread_parameters(value) if made.node.type == "identifier" else None
            if params is not None:
                name = text(made.node)
                symbol, line = self.ids.at(node, name), node.start_point[0] + 1
                kind = "method" if at.number is not None else "function"
                at.members.append(
                    Member(name, kind, params, ret=made.type, mods=(*mods, "declared"), symbol_id=symbol, line=line)
                )
                continue
            self._value(node, made, at, mods, value, written)

    def _misread_parameters(self, given: Any) -> tuple[Param, ...] | None:
        """The parameters of ``void f(T&& a = {});``, which the grammar takes for a variable and
        its arguments, None for real ones: ``{}`` is assigned to nothing there."""
        parts: list[list[Any]] = [[]]
        for child in given.children[1:-1] if given is not None and given.type == "argument_list" else ():
            if child.type == ",":
                parts.append([])
            elif child.type != "comment":
                parts[-1].append(child)
        if not any(_defaults_to_braces(part[-1]) for part in parts if part):
            return None
        return tuple(self._misread_parameter(part) for part in parts if part)

    def _misread_parameter(self, part: list[Any]) -> Param:
        read = part[0]
        named, default = read.child_by_field_name("right"), None
        if named is not None and named.type == "assignment_expression":
            named, default = named.child_by_field_name("left"), GIVEN
        mark = read.child_by_field_name("operator")
        if len(part) > 1 or read.type != "binary_expression" or text(mark) not in ("*", "&", "&&"):
            return Param("", UNREAD, None, GIVEN if "=" in text(part[-1]) else None)
        base = self.type(read.child_by_field_name("left"))
        made: TRef = ("arr", base) if text(mark) == "*" else ("ref", base, text(mark))
        return Param(text(named), made, None, default)

    def _typed(self, node: Any, written: Any, templates: tuple[Any, ...]) -> TRef:
        if written is not None and written.type == "placeholder_type_specifier":
            # ``class A { } MACRO auto f()``: the macro took the place of the semicolon.
            for child in written.named_children:
                if child.type in SPECIFIERS and child.child_by_field_name("body"):
                    self.based_on(child, templates)
        if written is not None and written.type in SPECIFIERS and written.child_by_field_name("body"):
            made = self.based_on(written, templates)
            constant = any(c.type == "type_qualifier" and c.text == b"const" for c in node.children)
            return ("const", made) if constant else made
        return self.based(node)

    @staticmethod
    def _mods(node: Any) -> tuple[str, ...]:
        found = []
        for child in node.children:
            if child.type in _SPECIFYING:
                word = _WORDS.get(text(child).partition("(")[0].strip())
                if word is not None:
                    found.append(word)
        return tuple(found)

    def _value(
        self, node: Any, made: Declared, at: _Scope, mods: tuple[str, ...], value: Any, written: Any
    ) -> None:
        name, held = made.node, made.type
        if name.type == "structured_binding_declarator":
            return
        body = None
        kept: Expr = None
        if value is not None:
            if _is_auto(held):
                kept = self._apart(value)
            sites = self.sites
            self.sites = []
            how = {"argument_list": "(", "initializer_list": "{"}.get(value.type)
            args = self.values(value) if how else (self._reference(value),)
            site = None
            plain_type = written is not None and written.type in (
                "type_identifier", "qualified_identifier", "template_type"
            )  # fmt: skip
            if how and plain_type and not _wrapped(held):
                site = self.site(self.last(written), len(args), "make")
            if self.sites:
                root = ("var", text(name), held, (how or "=", args), site)
                body = len(self._bodies)
                self._bodies.append(Body(root, tuple(self.sites)))
            self.sites = sites
        if name.type == "qualified_identifier":
            # ``int A::count = f();`` is declared in its class already.
            if body is not None:
                self._outside(name, Member(text(name), "init", body=body), at, ((), ()))
            return
        if name.type not in ("identifier", "field_identifier", "type_identifier"):
            return
        kind = "field" if at.number is not None else "variable"
        symbol = self.ids.at(node, text(name))
        at.members.append(
            Member(text(name), kind, ret=held, mods=mods, symbol_id=symbol, line=name.start_point[0] + 1,
                   body=body, value=kept)
        )  # fmt: skip

    def _apart(self, node: Any) -> Expr:
        """The expression *node* for the header: without sites."""
        sites, self.sites = self.sites, None
        read = self.expression(node)
        self.sites = sites
        return read

    def _definition(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        self._head = None
        keyword = misread_scope_keyword(node)
        body = node.child_by_field_name("body")
        if keyword is not None:
            self._misread(node, keyword, body, at, templates)
            return
        base = self._typed(node, node.child_by_field_name("type"), templates)
        declarator = node.child_by_field_name("declarator")
        made = self.wrapped(base, declarator)
        if made.function is None and (made.node is None or made.node.type != "operator_cast"):
            if made.node is not None and made.node.type == "qualified_identifier":
                last = self.last(made.node)
                if last is not None and last.type == "operator_cast":
                    self._function(node, declarator, made, at, templates, self._mods(node))
                    return
            # A macro in front of a scope or a declaration made it one.
            if body is not None:
                self.items(body.named_children, at)
            return
        self._function(node, declarator, made, at, templates, self._mods(node))

    def _misread(self, node: Any, keyword: str, body: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        """``MACRO namespace x {`` and ``class MACRO X {``, which read as functions."""
        name = text(node.child_by_field_name("declarator"))
        if body is None or not name:
            return
        if keyword == "namespace":
            name = "".join(name.split())
            self.items(body.named_children, self._inner(at, name))
            return
        number = len(self._types)
        tparams, bounds = self._parameters(templates)
        bases = tuple(
            self.type(c)
            for error in node.children
            if error.type == "ERROR"
            for c in error.named_children
            if c.type in ("identifier", "type_identifier", "qualified_identifier", "template_type")
        )
        symbol = self._symbol(name, *templates, node)
        line = node.start_point[0] + 1
        kind = "class" if keyword == "class" else "struct"
        self._types.append(
            TypeDecl(name, kind, at.space, tparams, bounds=bounds, bases=bases, outer=at.number,
                     symbol_id=symbol, line=line)
        )  # fmt: skip
        at.members.append(Member(name, "type", mods=self._arms, value=(name, len(tparams))))
        inner = self._classes[number] = _Scope(at.space, number, name)
        self.items(body.named_children, inner)

    def _function(
        self, node: Any, declarator: Any, made: Declared, at: _Scope,
        templates: tuple[Any, ...], mods: tuple[str, ...], braces: Any = None,
    ) -> None:  # fmt: skip
        named, function = made.node, made.function
        last = self.last(named)
        if last is None or not self.ids.keeps(node):
            return
        if last.type == "operator_cast":
            # ``operator T() const``
            ret, function = self._cast_to(last)
            if function is None:
                return
            name, shown = ".conv", "operator " + text(last.child_by_field_name("type"))
        else:
            ret = made.type
            ref = self.ref(last)
            assert ref is not None
            name, shown = str(ref[1]), text(last)
        mods = (*mods, *self._marks(node, named, last, function))
        qualified = named.type == "qualified_identifier" and at.number is None
        owner = at.name if at.number is not None else None
        kind = "method" if at.number is not None else "function"
        if name == owner or (qualified and _names_itself(self.ref(named))):
            name, kind = ".ctor", "constructor"
        elif node.child_by_field_name("type") is None and last.type != "operator_cast" and not qualified:
            # A macro that declares something: ``TEST(a, b) { }``.
            mods = (*mods, "unread") if not name.startswith(("~", "operator")) else mods
        if self._hidden and at.number is None:
            mods = (*mods, "static")
        written = braces or node.child_by_field_name("body")
        written = written or child_of(node, "try_statement", "constructor_try_statement")
        apart = sum(1 for _ in templates)
        own = templates
        around: tuple[tuple[str, ...], tuple[Bound, ...]] = ((), ())
        if qualified and apart:
            # The first ones are the class's: ``template<T> template<U> A<T>::f``.
            ref = self.ref(named)
            count = _templated(ref[3] if ref is not None else None)
            own, around = templates[count:], self._parameters(templates[:count])
        tparams, bounds = self._parameters(own)
        params = self._read_parameters(function, at)
        value: Expr = None
        if written is not None and _is_auto(ret):
            value = self._gives(written)
        nodes = (node, declarator, function, *templates)
        symbol = self._symbol(shown if name != ".ctor" else text(last), *nodes)
        body = None
        if written is not None:
            ref = self.ref(named) if qualified and around == ((), ()) else None
            of = ref[3] if ref is not None else self._class_ref(at.number)
            body = self._body(node, written, of, symbol)
        member = Member(
            name, kind, params, tparams, bounds, ret, mods,
            symbol_id=symbol, line=node.start_point[0] + 1, body=body, value=value,
        )  # fmt: skip
        if written is None:
            member = member._replace(mods=(*mods, "declared"))
        if qualified:
            self._outside(named, member, at, around)
        else:
            at.members.append(member)

    def _cast_to(self, last: Any) -> tuple[TRef, Any]:
        """The type an ``operator T()`` gives, and its declarator."""
        ret = self.wrapped(self.type(last.child_by_field_name("type")), None).type
        function = last.child_by_field_name("declarator")
        while function is not None and function.type != "abstract_function_declarator":
            ret = ("arr", ret) if "pointer" in function.type else ("ref", ret, "&")
            function = function.child_by_field_name("declarator") or first(function)
        return ret, function

    @staticmethod
    def _marks(node: Any, named: Any, last: Any, function: Any) -> Iterator[str]:
        """What a function says of itself behind its name."""
        if any(c.type == "template_function" for c in (named, last.parent) if c is not None):
            yield "special"
        words = {text(c) for c in function.children if c.type in ("type_qualifier", "ref_qualifier")}
        yield from sorted(words & {"const", "&", "&&", "volatile"})
        clause = next((c.type for c in node.named_children if c.type in _NO_BODY), None)
        if clause == "delete_method_clause":
            yield "deleted"
        if child_of(function, "requires_clause") is not None:
            yield "constrained"

    def _read_parameters(self, function: Any, at: _Scope) -> tuple[Param, ...]:
        listed = function.child_by_field_name("parameters")
        params = self.parameters(listed)
        for child in listed.named_children if listed is not None else ():
            given = child.child_by_field_name("default_value")
            if given is not None:
                self._loose(given, at, ())
        return params

    def _outside(
        self, named: Any, member: Member, at: _Scope, around: tuple[tuple[str, ...], tuple[Bound, ...]]
    ) -> None:
        """Declare *member* for the scope its qualified name *named* writes."""
        ref = self.ref(named)
        target = ref[3] if ref is not None else None
        if target is None or target[0] != "n":
            if ref is not None and target is not None and member.kind != "init":
                self.scope(GLOBAL).members.append(member)
            return
        self._impl(target, at, around).members.append(member)

    def _impl(
        self, target: TRef, at: _Scope, around: tuple[tuple[str, ...], tuple[Bound, ...]]
    ) -> _Scope:
        """What is declared outside for *target*, seen from *at*."""
        key = (at.space, target, around)
        number = self._impls.get(key)
        if number is None:
            number = self._impls[key] = len(self._types)
            tparams, bounds = around
            self._types.append(
                TypeDecl(f"impl#{number}", "impl", at.space, tparams, bounds=bounds, target=target)
            )
            self._classes[number] = _Scope(at.space, number)
        return self._classes[number]

    def _gives(self, body: Any) -> Expr:
        """What a function with ``auto`` as return type gives, where one ``return`` says so."""
        found: list[Any] = []
        pending = [body]
        while pending:
            node = pending.pop()
            if node.type == "return_statement":
                found.append(node)
            elif node.type != "lambda_expression":
                pending += reversed(node.named_children)
        given = first(found[0]) if len(found) == 1 else None
        return self._apart(given) if given is not None else None

    def _class_ref(self, number: int | None) -> TRef:
        """The class *number* as its namespace writes it, None where that takes more than names."""
        names: list[str] = []
        while number is not None:
            made = self._types[number]
            if made is None or made.tparams or made.target is not None or "local" in made.mods:
                return None
            names.append(made.name)
            number = made.outer
        ref: TRef = None
        for name in reversed(names):
            ref = ("n", name, None, ref)
        return ref

    def _body(self, node: Any, written: Any, of: TRef, symbol: str | None) -> int | None:
        """Read the statements of the function *symbol* of the class *of*, None where they call nothing."""
        self._around, around = of, self._around
        home = self._home
        if not self._inside:
            self._home = self._at
        self.caller, caller = symbol or self.caller, self.caller
        self._functions += 1
        sites, inside, at = self.sites, self._inside, self._at
        self.sites, self._inside = [], True
        if at.number is not None:
            # A type of the body has no class around it.
            self._at = _Scope(at.space)
        read: list[Expr] = []
        listed = child_of(node, "field_initializer_list") or child_of(written, "field_initializer_list")
        for init in listed.named_children if listed is not None else ():
            if init.type == "field_initializer" and first(init) is not None:
                read.append(self._initializer(init))
        read.append(self.expression(written))
        found, self.sites = self.sites, sites
        self._inside, self._at, self._around, self.caller = inside, at, around, caller
        self._home = home
        if not found or all(map(shows_nothing, read)):
            return None
        self._bodies.append(Body(("block", tuple(read)), tuple(found)))
        return len(self._bodies) - 1

    def _initializer(self, node: Any) -> Expr:
        named, given = first(node), final(node)
        args = self.values(given) if given is not named else ()
        site = self.site(self.last(named), len(args), "make")
        return ("init", self.ref(named), args, given.type == "initializer_list", site)

    # -- Names for others --------------------------------------------------------

    def _named(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        """``using X = T;``"""
        name = text(node.child_by_field_name("name"))
        tparams, bounds = self._parameters(templates)
        read = self.type(node.child_by_field_name("type"))
        symbol = self._symbol(name, *templates, node)
        at.members.append(
            Member(name, "alias", (), tparams, bounds, read, self._arms, symbol_id=symbol, line=node.start_point[0] + 1)
        )

    def _typedefs(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        written = node.child_by_field_name("type")
        declarators = node.children_by_field_name("declarator")
        base: TRef = None
        if written is not None and written.type in SPECIFIERS and written.child_by_field_name("body"):
            first = declarators[0] if declarators else None
            if written.child_by_field_name("name") is None and first is not None:
                bare = first.type == "type_identifier"
                base = self.based_on(written, (), text(first) if bare else None)
                declarators = declarators[1:] if bare else declarators
            else:
                base = self.based_on(written, ())
        else:
            base = self.based(node)
        for declarator in declarators:
            made = self.wrapped(base, declarator)
            if made.node is None:
                continue
            name, read = text(made.node), made.type
            if made.function is not None:
                params = self.parameters(made.function.child_by_field_name("parameters"))
                read = ("fn", tuple(p.type for p in params), made.type)
            if read == ("n", name, None, None):
                continue
            symbol = self._symbol(name, node, made.node)
            at.members.append(
                Member(name, "alias", ret=read, mods=self._arms, symbol_id=symbol, line=node.start_point[0] + 1)
            )

    def _brought(self, node: Any, at: _Scope, _templates: tuple[Any, ...]) -> None:
        read = self._using(node)
        if read is None or read[1] is None or read[1][0] != "n":
            return
        name = "*" if read[0] == "usens" else read[1][1]
        if name != "*" and read[1][3] is not None and read[1][3][0] == "n" and read[1][3][1] == name:
            name = ".ctor"
        at.members.append(Member(name, "using", ret=read[1]))

    def _renamed(self, node: Any, at: _Scope, _templates: tuple[Any, ...]) -> None:
        read = self._namespace_alias(node)
        assert read is not None
        at.members.append(Member(read[1], "alias", ret=read[3]))

    def _friend(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        """A function a class defines as its friend belongs to the namespace around."""
        for child in node.named_children:
            named = self.wrapped(None, child.child_by_field_name("declarator")).node
            is_declared = child.type == "declaration" and named is not None and named.type != "qualified_identifier"
            if child.type != "function_definition" and not is_declared:
                continue
            around = self.scope(at.space)
            before = len(around.members)
            self._at = around
            if is_declared:
                self._declaration(child, around, templates)
            else:
                self._definition(child, around, templates)
            # Only a call with an object of the class finds one that nothing else declares.
            mods = ("friend", "hidden") if is_declared else ("friend",)
            around.members[before:] = [m._replace(mods=(*m.mods, *mods)) for m in around.members[before:]]

    def _lost(self, node: Any, at: _Scope, _templates: tuple[Any, ...]) -> None:
        """The head of a function in what the parser could not read: its statements follow."""
        self._head = (node.child_by_field_name("declarator"), self._read_parameters(node, at))

    def _statement(self, node: Any, at: _Scope, templates: tuple[Any, ...]) -> None:
        named, params = self._head if self._head is not None else (None, ())
        if named is not None and named.type == "qualified_identifier":
            ref = self.ref(named)
            if ref is not None and ref[3] is not None and ref[3][0] == "n":
                at = self._impl(ref[3], at, ((), ()))
        self._loose(node, at, templates, params)

    def _loose(
        self, node: Any, at: _Scope, _templates: tuple[Any, ...], params: tuple[Param, ...] = ()
    ) -> None:
        """An expression outside any function: a macro call, a default argument."""
        sites, self.sites = self.sites, []
        root = self.expression(node)
        if self.sites:
            at.members.append(Member("", "init", params, body=len(self._bodies)))
            self._bodies.append(Body(root, tuple(self.sites)))
        self.sites = sites


def _is_qualified(node: Any) -> bool:
    """Whether *node* defines a member outside its class."""
    declarator = node.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "qualified_identifier":
        declarator = declarator.child_by_field_name("declarator")
    return declarator is not None


def _renamed_at(params: Sequence[Param], value: str) -> list[str]:
    """Which of *params* a macro with the text *value* puts behind ``::`` or beside ``##``."""
    return [
        str(i)
        for i, p in enumerate(params)
        if p.name.isidentifier() and re.search(rf"(::|##)\s*{p.name}\b|\b{p.name}\s*##", value)
    ]


_TEXTS_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'')


def _is_list(value: str) -> bool:
    """Whether the text of a macro stands for several arguments, or for a pack of them."""
    depth = 0
    for c in _TEXTS_RE.sub("", value):
        depth += (c in "([{<") - (c in ")]}>")
        if c == "," and depth == 0:
            return True
    return value.rstrip().endswith("...")


def _range(node: Any) -> Range:
    return Range(node.start_point, node.end_point, node.start_byte, node.end_byte)


def _defaults_to_braces(node: Any) -> bool:
    while node is not None and node.type in ("binary_expression", "assignment_expression"):
        node = node.child_by_field_name("right")
    return node is not None and node.type == "initializer_list"


def _is_auto(ref: TRef) -> bool:
    while ref is not None and ref[0] in ("const", "ref", "arr"):
        ref = ref[1]
    return ref == AUTO


def _wrapped(ref: TRef) -> bool:
    """Whether *ref* is a pointer, a reference or an array."""
    while ref is not None and ref[0] == "const":
        ref = ref[1]
    return ref is not None and ref[0] in ("arr", "ref", "fn")


def _names_itself(ref: TRef) -> bool:
    """``A::A`` or ``A<T>::A``."""
    around = ref[3] if ref is not None and ref[0] == "n" else None
    return ref is not None and around is not None and around[0] == "n" and around[1] == ref[1]


def _templated(ref: TRef) -> int:
    """How many names of the qualifier *ref* write template arguments."""
    count = 0
    while ref is not None and ref[0] == "n":
        count += ref[2] is not None
        ref = ref[3]
    return count


#: Of a function that the parser lost the head of.
_STATEMENTS = (
    "expression_statement", "compound_statement", "if_statement", "for_statement", "for_range_loop",
    "while_statement", "do_statement", "switch_statement", "return_statement",
)  # fmt: skip
_ITEMS: dict[str, Any] = {
    **dict.fromkeys(_STATEMENTS, _File._statement),
    "function_declarator": _File._lost,
    "template_declaration": _File._template,
    "namespace_definition": _File._namespace,
    "linkage_specification": _File._linkage,
    "preproc_def": _File._macro,
    "preproc_function_def": _File._macro,
    "preproc_call": _File._directive,
    "declaration": _File._declaration,
    "field_declaration": _File._field,
    "function_definition": _File._definition,
    "alias_declaration": _File._named,
    "type_definition": _File._typedefs,
    "using_declaration": _File._brought,
    "namespace_alias_definition": _File._renamed,
    "friend_declaration": _File._friend,
    "static_assert_declaration": _File._loose,
}
