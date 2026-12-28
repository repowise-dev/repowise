"""Rust items as type-engine facts. Bodies are read by :mod:`.rust_body`.

What a module declares or brings in by name is a :class:`~...type_engine.facts.Member`
of it, whatever its kind; the file's own module is the header itself, and any other one
(``mod name { }``, a block that declares items) a ``TypeDecl`` of kind ``module``:

=============  =====================================================================
kind           what the member holds
=============  =====================================================================
``function``   the patterns of its parameters stand in its body
``const``      ``ret``, the written type of a constant or a static
``type``       ``value``: ``(name, arity)`` of a struct, enum or trait declared beside
``alias``      ``ret``, with its own type parameters
``use``        ``value``: the path, ``*`` as name for a glob; ``pub`` in ``mods``
``mod``        a child module in a file of its own
``module``     ``value``: ``(name, 0)`` of an inline one
``macro``
=============  =====================================================================

An ``impl`` is a ``TypeDecl`` with what it is written for as ``target`` and its trait as
base. The associated types of a trait are its last type parameters, in the order of its
members of kind ``assoc``, so that ``Iterator<Item = T>`` is a type with one argument.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import islice, pairwise
from typing import Any

from ...type_engine.facts import Body, Bound, Expr, FlowFacts, Header, Member, Param, TRef, TypeDecl
from .rust_body import ITEMS, BodyReader, is_labelled
from .rust_syntax import SKIPPED, UNIT, future, named
from .symbols import SymbolIds

_STRUCTS = {"struct_item": "struct", "union_item": "struct"}
#: What a type is written after among the tokens of a macro.
_TYPE_WORDS = frozenset({"struct", "enum", "union"})


def _with(mods: tuple[str, ...], borrowed: str | None) -> tuple[str, ...]:
    """*mods* and how the type is *borrowed*, see :meth:`Syntax.borrowed`."""
    return (*mods, borrowed) if borrowed is not None else mods


def _self_mode(node: Any) -> str | None:
    """How ``self``, ``&self`` and ``&mut self`` take it."""
    kinds = {c.type for c in node.children}
    return None if "&" not in kinds else "&mut" if "mutable_specifier" in kinds else "&"


def lower_rust(root: Any, source: bytes, ids: SymbolIds) -> FlowFacts:
    file = _File(ids)
    file.items(BodyReader(source, file.block), named(root), file.root)
    return file.facts()


class _Module:
    """A module or a block while its items are read."""

    def __init__(self, number: int | None, twin: _Module | None = None) -> None:
        #: Its place among the types, None for the file's own.
        self.number = number
        self.members: list[Member] = []
        #: Shared with its *twin*, a module of the same path for another build.
        self._used: dict[str, int] = twin._used if twin is not None else {}
        self._inner: dict[str, _Module] = twin._inner if twin is not None else {}

    def unique(self, name: str) -> str:
        """*name* with a number that no other declaration here has."""
        count = self._used[name] = self._used.get(name, 0) + 1
        return f"{name}#{count}"

    def inner(self, name: str, number: int) -> _Module:
        """The module *name* in this one."""
        made = self._inner[name] = _Module(number, self._inner.get(name))
        return made


#: The kind of the declaration that says which type a ``type X = ..`` is another name of.
ALIAS = "type"


#: Marks an ``impl`` that stands for whatever a macro or an attribute adds to its type.
EXTENDED = "extended"
#: What the compiler derives, all of which the bundled signatures give every type.
_DERIVES = frozenset(
    {"Clone", "Copy", "Debug", "Default", "Eq", "Hash", "Ord", "PartialEq", "PartialOrd"}
)
#: Attributes that add nothing to a type.
_PLAIN_ATTRIBUTES = frozenset(
    {"allow", "cfg", "deny", "deprecated", "doc", "expect", "forbid", "must_use"}
    | {"non_exhaustive", "repr", "warn"}
)
#: Macros that hold items in the braces of each branch.
_BRANCHES = frozenset({"cfg_if", "cfg_select"})
#: Macros that name types and add nothing to them.
_PLAIN_MACROS = frozenset({"lazy_static", "thread_local"})


def _identifiers(node: Any) -> Iterator[str]:
    """Every identifier in *node*, in order."""
    pending = [node]
    while pending:
        at = pending.pop()
        kind = at.type
        if kind in ("identifier", "type_identifier"):
            yield at.text.decode("utf-8", "replace")
        elif kind != "string_literal":
            pending += reversed(at.named_children)


def _adds(attribute: Any) -> bool:
    """Whether *attribute* may add something to the type it stands on."""
    names = list(islice(_identifiers(attribute), 1))
    if names and names[0] in _PLAIN_ATTRIBUTES:
        return False
    names = list(_identifiers(attribute))
    if names[:1] == ["cfg_attr"]:
        names = names[names.index("derive") :] if "derive" in names else ["cfg"]
    if names[:1] == ["derive"]:
        return any(name[:1].isupper() and name not in _DERIVES for name in names)
    return not names or names[0] not in _PLAIN_ATTRIBUTES


class _File:
    def __init__(self, ids: SymbolIds) -> None:
        self._ids = ids
        self.root = _Module(None)
        self._inside = self.root
        #: The function being read, which names the blocks in it.
        self._function = ""
        self._types: list[TypeDecl] = []
        self._modules: dict[int, _Module] = {}
        self._bodies: list[Body] = []

    def facts(self) -> FlowFacts:
        types = [
            t._replace(members=tuple(self._modules[i].members)) if i in self._modules else t
            for i, t in enumerate(self._types)
        ]
        return FlowFacts(Header(tuple(types), tuple(self.root.members)), tuple(self._bodies))

    # -- Modules -----------------------------------------------------------

    def _open(self, name: str, module: _Module) -> _Module:
        self._types.append(TypeDecl(name, "module", outer=module.number))
        number = len(self._types) - 1
        made = self._modules[number] = module.inner(name, number)
        return made

    @contextmanager
    def block(self, reader: BodyReader, items: list[Any]) -> Iterator[str]:
        """Declares the *items* of a block in a scope of its own and gives its name. The
        blocks in this one are read inside it."""
        around = self._inside
        name = around.unique(f"{{{self._function}}}")
        self._inside = self._open(name, around)
        try:
            self.items(reader, items, self._inside)
            yield name
        finally:
            self._inside = around

    def items(self, reader: BodyReader, nodes: list[Any], module: _Module) -> None:
        outer, self._inside = self._inside, module
        try:
            for node in nodes:
                if node.type in ITEMS:
                    if reader.base or self._ids.keeps(node):
                        self._item(reader, node, module)
                elif node.type in ("macro_invocation", "expression_statement"):
                    self._declaring_macro(reader, node, module)
        finally:
            self._inside = outer

    def _declaring_macro(self, reader: BodyReader, node: Any, module: _Module) -> None:
        """A macro called among the items, and the items in its braces:
        ``cfg_if! { if #[cfg(unix)] { ... } }``. Arguments that are no items are read as
        those of a call: ``fuzz_target!(|data| run(data))``."""
        if node.type == "expression_statement":
            node = next(iter(named(node)), None)
        if node is not None and node.type == "block":
            # ``unsafe extern "C" { fn f(); }``, which the grammar reads as a stray block.
            self.items(reader, named(node), module)
            return
        if node is None or node.type != "macro_invocation":
            return
        trees = [c for c in node.children if c.type == "token_tree"]
        called = reader.text(node.child_by_field_name("macro")).rpartition("::")[2]
        if called in _BRANCHES:
            trees = [c for tree in trees for c in tree.children if c.type == "token_tree"]
        declares = any([self._items_in_braces(reader, tree, module) for tree in trees])
        module.members.append(self._called_macro(reader, node, declares))
        if not declares and called not in _PLAIN_MACROS:
            written = dict.fromkeys(name for tree in trees for name in _identifiers(tree))
            for name in written:
                if name[:1].isupper():
                    self._extended(name, reader.line(node), module)
        self._written_types(reader, [c for tree in trees for c in tree.children], module)

    def _items_in_braces(self, reader: BodyReader, tree: Any, module: _Module) -> bool:
        """Read the items of ``{ .. }`` in a macro call. False where it holds none."""
        opened = tree.children[0]
        inside = tree.children[1:-1]
        if opened.type != "{" or not inside or is_labelled(inside):
            return False
        start, end, row = opened.end_byte, tree.children[-1].start_byte, opened.end_point[0]
        with reader.parsed(b"", start, end, b"", row) as root:
            if root is None:
                return False
            self.items(reader, named(root), module)
            return True

    def _extended(self, name: str, line: int, module: _Module) -> None:
        """Something at *line* may add to the type *name* what the source does not show."""
        unique, target = module.unique(f"impl {name}"), ("n", name, (), None)
        self._types.append(
            TypeDecl(
                unique, "impl", outer=module.number, mods=(EXTENDED,), line=line, target=target
            )
        )

    def _written_types(self, reader: BodyReader, tokens: list[Any], module: _Module) -> None:
        """The types a macro's arguments name in a form only the macro knows:
        ``bitflags! { struct Flags: u8 { .. } }``. Their impls stand outside it."""
        held = {m.name for m in module.members if m.kind == "type"}
        for word, name in pairwise(tokens):
            if word.type not in _TYPE_WORDS or name.type != "identifier":
                continue
            written = reader.text(name)
            if written not in held:
                held.add(written)
                self._types.append(TypeDecl(written, "struct", outer=module.number))
                module.members.append(Member(written, "type", value=(written, 0), mods=("pub",)))

    def _called_macro(self, reader: BodyReader, node: Any, declares: bool) -> Member:
        """A macro called where an item stands, as a constant without a name."""
        read = reader.called_macro if declares else reader.read
        number = self._body(reader, lambda: ("fn", (), read(node)))
        return Member("_", "const", line=reader.line(node), body=number)

    # -- Items -------------------------------------------------------------

    def _item(self, reader: BodyReader, node: Any, module: _Module) -> None:
        field = node.child_by_field_name
        name = reader.text(field("name"))
        public = any(c.type == "visibility_modifier" for c in node.children)
        mods = ("pub",) if public else ()
        match node.type:
            case "use_declaration":
                self._use(reader, field("argument"), (), module, mods)
            case "extern_crate_declaration":
                local = reader.text(field("alias")) or name
                module.members.append(Member(local, "use", value=("::", name), mods=mods))
            case "function_item" | "function_signature_item":
                module.members.append(self._function_of(reader, node, "function", mods))
            case "const_item" | "static_item":
                module.members.append(self._constant(reader, node, mods))
            case "struct_item" | "union_item" | "enum_item" | "trait_item":
                self._type(reader, node, name, module, mods)
            case "type_item":
                names, bounds = reader.generics(node)
                target = reader.type(field("type"))
                module.members.append(
                    Member(name, "alias", tparams=names, bounds=bounds, ret=target, mods=mods)
                )
                # An ``impl`` may be written on the alias: see ``Traits._names``.
                self._types.append(
                    TypeDecl(name, ALIAS, tparams=names, bases=(target,), outer=module.number)
                )
            case "impl_item":
                self._impl(reader, node, module)
            case "macro_definition":
                symbol = self._symbol(reader, node, name)
                module.members.append(Member(name, "macro", symbol_id=symbol))
            case "foreign_mod_item":
                body = field("body")
                self.items(reader, named(body) if body is not None else [], module)
            case "mod_item":
                body = field("body")
                if body is None:
                    module.members.append(Member(name, "mod", mods=mods))
                    return
                module.members.append(Member(name, "module", value=(name, 0), mods=mods))
                self.items(reader, named(body), self._open(name, module))

    def _symbol(self, reader: BodyReader, node: Any, name: str) -> str | None:
        return (
            self._ids.at(node, name) if not reader.base else self._ids.on(reader.line(node), name)
        )

    def _use(
        self, reader: BodyReader, node: Any, prefix: tuple[str, ...], module: _Module, mods: Any
    ) -> None:
        """One member per name a ``use`` tree brings in."""
        if node is None:
            return
        field = node.child_by_field_name

        def path(written: Any) -> tuple[str, ...]:
            return prefix + tuple(name for name, _ in reader.path(written)) if written else prefix

        match node.type:
            case "use_list":
                for child in named(node):
                    self._use(reader, child, prefix, module, mods)
            case "scoped_use_list":
                self._use(reader, field("list"), path(field("path")), module, mods)
            case "use_wildcard":
                inside = next(iter(named(node)), None)
                module.members.append(Member("*", "use", value=path(inside), mods=mods))
            case _:
                alias = field("alias") if node.type == "use_as_clause" else None
                full = path(field("path") if alias is not None else node)
                # ``use a::{self}`` brings in the module ``a`` and nothing else named so.
                whole = len(full) > 1 and full[-1] == "self"
                full = full[:-1] if whole else full
                if full:
                    local = reader.text(alias) if alias is not None else full[-1]
                    kept = (*mods, "module") if whole else mods
                    module.members.append(Member(local, "use", value=full, mods=kept))

    # -- Functions and constants -------------------------------------------

    def _body(self, reader: BodyReader, read: Any) -> int | None:
        """The number of the body *read* makes. None for no body, and for one nested too
        deeply to read."""
        sites, reader.sites = reader.sites, []
        try:
            root = read()
            if root is None:
                return None
            self._bodies.append(Body(root, tuple(reader.sites)))
            return len(self._bodies) - 1
        except RecursionError:
            return None
        finally:
            reader.sites = sites

    def _function_of(
        self, reader: BodyReader, node: Any, kind: str, mods: tuple[str, ...] = ()
    ) -> Member:
        field = node.child_by_field_name
        name = reader.text(field("name"))
        names, bounds = reader.generics(node)
        hidden, reader._hidden = reader._hidden, []
        params: list[Param] = []
        patterns: list[Any] = []
        for child in named(field("parameters")):
            pattern = child.child_by_field_name("pattern")
            if child.type == "self_parameter" or (pattern is not None and pattern.type == "self"):
                typed = child.child_by_field_name("type")
                mode = _self_mode(child) if typed is None else reader.borrowed(typed)
                params.append(Param("self", reader.type(typed) or ("n", "Self", (), None), mode))
                patterns.append(("bind", "self", None))
                mods = (*mods, "self")
            elif child.type == "parameter":
                typed = child.child_by_field_name("type")
                params.append(Param("_", reader.type(typed), reader.borrowed(typed)))
                patterns.append(reader.pattern(pattern))
        made, reader._hidden = reader._hidden, hidden
        names += tuple(f"impl#{i}" for i in range(len(made)))
        bounds += tuple(Bound(f"impl#{i}", t) for i, held in enumerate(made) for t in held)
        returned: TRef = reader.type(field("return_type")) if field("return_type") else UNIT
        mods = _with(mods, reader.borrowed(field("return_type")))
        modifiers = next((c for c in node.children if c.type == "function_modifiers"), None)
        if modifiers is not None and any(c.type == "async" for c in modifiers.children):
            returned, mods = future(returned), (*mods, "async")
        outer, self._function = self._function, name
        body = field("body")
        number = self._body(
            reader, lambda: ("fn", tuple(patterns), reader.read(body)) if body is not None else None
        )
        self._function = outer
        symbol = self._symbol(reader, node, name)
        return Member(
            name,
            kind,
            tuple(params),
            names,
            bounds,
            returned,
            mods,
            symbol_id=symbol,
            line=reader.line(node),
            body=number,
        )

    def _constant(self, reader: BodyReader, node: Any, mods: tuple[str, ...] = ()) -> Member:
        field = node.child_by_field_name
        name, value = reader.text(field("name")), field("value")

        def body() -> Expr:
            return ("fn", (), reader.read(value)) if value is not None else None

        outer, self._function = self._function, name
        number = self._body(reader, body)
        self._function = outer
        return Member(
            name,
            "const",
            ret=reader.type(field("type")),
            mods=mods,
            symbol_id=self._symbol(reader, node, name),
            line=reader.line(node),
            body=number,
        )

    # -- Types -------------------------------------------------------------

    def _type(
        self, reader: BodyReader, node: Any, name: str, module: _Module, mods: tuple[str, ...]
    ) -> None:
        names, bounds = reader.generics(node)
        symbol = self._symbol(reader, node, name)
        body = node.child_by_field_name("body")
        kind = _STRUCTS.get(node.type, "enum" if node.type == "enum_item" else "trait")
        bases: tuple[TRef, ...] = ()
        if kind == "trait":
            written = node.child_by_field_name("bounds")
            bases = reader.traits(named(written)) if written is not None else ()
            members, extra = self._members(reader, body, module)
            names += tuple(m.name for m in members if m.kind == "assoc")
            # ``trait A: B`` is ``where Self: B``, which reads ``Self`` as a base cannot.
            bounds += (*extra, *(Bound("Self", base) for base in bases))
        elif kind == "enum":
            members = self._variants(reader, body)
        else:
            fields = self._fields(reader, body)
            members = tuple(
                Member(p.name, "field", ret=p.type, mods=_with((), p.mode)) for p in fields
            )
            mods = (*mods, _shape(body))
        made = TypeDecl(
            name,
            kind,
            tparams=names,
            bounds=bounds,
            bases=bases,
            outer=module.number,
            members=members,
            mods=mods,
            symbol_id=symbol,
            line=reader.line(node),
        )
        self._types.append(made)
        before = node.prev_named_sibling
        while before is not None and before.type in SKIPPED:
            if before.type == "attribute_item" and _adds(before):
                self._extended(name, reader.line(node), module)
                break
            before = before.prev_named_sibling
        module.members.append(
            Member(name, "type", value=(name, len(names)), mods=mods, symbol_id=symbol)
        )

    def _fields(self, reader: BodyReader, body: Any) -> tuple[Param, ...]:
        """The fields of a struct or a variant, those without a name by their number."""
        if body is None:
            return ()
        if body.type == "ordered_field_declaration_list":
            types = [c for c in named(body) if c.type != "visibility_modifier"]
            return tuple(
                Param(str(i), reader.type(t), reader.borrowed(t)) for i, t in enumerate(types)
            )
        return tuple(
            Param(
                reader.text(c.child_by_field_name("name")),
                reader.type(c.child_by_field_name("type")),
                reader.borrowed(c.child_by_field_name("type")),
            )
            for c in named(body)
            if c.type == "field_declaration"
        )

    def _variants(self, reader: BodyReader, body: Any) -> tuple[Member, ...]:
        read = []
        for node in named(body) if body is not None else ():
            if node.type != "enum_variant":
                continue
            name = reader.text(node.child_by_field_name("name"))
            held = node.child_by_field_name("body")
            read.append(
                Member(
                    name,
                    "variant",
                    self._fields(reader, held),
                    mods=(_shape(held),),
                    symbol_id=self._symbol(reader, node, name),
                    line=reader.line(node),
                )
            )
        return tuple(read)

    def _members(
        self, reader: BodyReader, body: Any, module: _Module
    ) -> tuple[tuple[Member, ...], tuple[Bound, ...]]:
        """What a trait or an impl declares, and the bounds of its associated types."""
        read: list[Member] = []
        bounds: list[Bound] = []
        for node in named(body) if body is not None else ():
            name = reader.text(node.child_by_field_name("name"))
            if node.type in ("function_item", "function_signature_item"):
                if self._ids.keeps(node):
                    read.append(self._function_of(reader, node, "method"))
            elif node.type == "const_item":
                read.append(self._constant(reader, node))
            elif node.type == "macro_invocation":
                read.append(self._called_macro(reader, node, declares=False))
            elif node.type in ("associated_type", "type_item"):
                names, _ = reader.generics(node)
                target = reader.type(node.child_by_field_name("type"))
                read.append(Member(name, "assoc", tparams=names, ret=target))
                written = node.child_by_field_name("bounds")
                if written is not None:
                    bounds += [Bound(name, t) for t in reader.traits(named(written))]
        return tuple(read), tuple(bounds)

    def _impl(self, reader: BodyReader, node: Any, module: _Module) -> None:
        if any(c.type == "!" for c in node.children):
            return
        names, bounds = reader.generics(node)
        written = node.child_by_field_name("type")
        target = reader.type(written)
        trait = node.child_by_field_name("trait")
        head = str(target[1]) if target is not None and target[0] == "n" else "*"
        body = node.child_by_field_name("body")
        members, _ = self._members(reader, body, module)
        mods = _with((), reader.borrowed(written))
        if body is not None and any(c.type in ("macro_invocation", "ERROR") for c in named(body)):
            mods = (*mods, EXTENDED)
        self._types.append(
            TypeDecl(
                module.unique(f"impl {head}"),
                "impl",
                tparams=names,
                bounds=bounds,
                bases=(reader.type(trait),) if trait is not None else (),
                outer=module.number,
                members=members,
                mods=mods,
                line=reader.line(node),
                target=target,
            )
        )


def _shape(body: Any) -> str:
    """How a struct or a variant with this *body* is built."""
    if body is None:
        return "unit"
    return "tuple" if body.type == "ordered_field_declaration_list" else "fields"
