"""Class-level analysis (LCOM4 / god-class).

``_collect_classes`` builds a ``ClassComplexity`` per class-like node for
languages that opt in (``class_kinds`` non-empty). ``_compute_lcom4`` is the
cohesion metric: connected components over the methods, where two methods are
linked if they share an instance member or one calls the other. The safety
valve returns ``1`` ("no signal") when no instance-member references are
detected, so an unmapped language never produces a false ``low_cohesion`` hit.

A member reference is explicit (``self.x`` / ``this.x``) or, for a language
whose map names its field declarations, implicit: a bare name that resolves to
a field declared in the class body or to a sibling method, and that no
parameter or local of the method rebinds. A C# ``partial`` class is scored
from the part in this file and flagged, and the health pass clears the score
when the repository holds another part (``clear_split_partials``). A part whose
other half the build writes (markup code-behind, members a source generator
completes) or that shares its file with another part is never scored. In those
languages only components that hold state count (``_stateful_groups``).
A Rust trait impl is not scored either: its methods are the trait's contract.
A member a class only calls and never reads or writes (``self.x()`` on an
inherited, abstract or trait-provided method) links the methods that call it
but is not counted as a field.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple

from ....ingestion.python_overload import is_python_overload
from ....test_paths import is_test_related_path
from .ast_utils import (
    _count_parameters,
    _find_function_entry_name,
    _find_name,
    is_extra_function_unit,
    is_function_node,
    is_misread_scope,
    member_name,
    member_object,
    self_member_name,
)
from .languages import LanguageNodeMap, get_language_map, is_class_def
from .models import ClassComplexity, CohesionGroup, FunctionComplexity, MemberUse
from .nloc import CodeLineIndex
from .signature import is_trait_impl

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tree_sitter import Node

# Fields of a binding node that hold the bound name, in probe order.
_BINDING_NAME_FIELDS = ("name", "declarator", "left", "parameters")
# A method's signature children: names there declare, they do not reference.
_SIGNATURE_FIELDS = frozenset({"name", "declarator", "type", "returns"})
# Declaration words that make a member class-level rather than instance state.
_STATIC_WORDS = frozenset({"static", "const"})


class _ClassBody(NamedTuple):
    """The direct members of one class node."""

    methods: list[Node]
    field_decls: list[Node]
    nested: list[Node]  # nested classes


class _MemberRefs(NamedTuple):
    """Each method's member references, the referenced members that are
    methods rather than fields (a C++ method declared here and defined out of
    line, a ``self.x()`` the class only calls: call targets, never state),
    and the indices of the methods that are contracts rather than behaviour
    (constructors and overrides)."""

    per_method: list[set[str]]
    call_targets: frozenset[str]
    contracts: frozenset[int] = frozenset()


#: The code-behind half of a markup type. The build generates the other half
#: from the markup, with the named elements as fields and the handlers wired.
_CODE_BEHIND_SUFFIXES = (".xaml.cs", ".axaml.cs", ".razor.cs", ".cshtml.cs")


def cohesion_applies(file_path: str, language: str) -> bool:
    """Whether class cohesion findings and splits apply to *file_path*.

    Not in test files of implicit-receiver languages: a test class groups its
    tests by the fixtures they share (a date fixture pair, a datetime pair),
    which reads as a split but is how the tests are meant to be organised.
    Not in markup code-behind either: the markup and the half the build writes
    from it read the members too.
    """
    lmap = get_language_map(language)
    implicit = lmap is not None and bool(lmap.field_decl_kinds)
    if file_path.lower().endswith(_CODE_BEHIND_SUFFIXES):
        return False
    return not (implicit and is_test_related_path(file_path, language))


def _class_name(node: Node) -> str:
    """Best-effort class/impl name.

    Tries the ``name`` field (most class grammars), then ``type`` (Rust's
    ``impl T`` exposes the implemented type there), then F#'s nested
    ``type_name`` and the generic identifier scan.
    """
    node = _naming_node(node)
    for field_name in ("name", "type"):
        child = node.child_by_field_name(field_name)
        if child is not None and child.text is not None:
            return child.text.decode("utf-8", errors="replace")
    if node.type == "call":
        # Elixir: ``defmodule App.Foo`` -- the name is the first argument,
        # an ``alias`` leaf whose text is the dotted module path.
        args = next((c for c in node.children if c.type == "arguments"), None)
        first = next((c for c in (args.children if args else []) if c.is_named), None)
        if first is not None and first.text is not None:
            return first.text.decode("utf-8", errors="replace")
    return _fsharp_type_name(node) or _find_name(node)


def _naming_node(node: Node) -> Node:
    """The node that carries a class's name: Pascal names the type on ``declType``."""
    parent = node.parent
    if node.type == "declClass" and parent is not None and parent.type == "declType":
        return parent
    return node


def _fsharp_type_name(node: Node) -> str | None:
    """F#'s nested ``type_name``; the field excludes modifiers and generic arguments."""
    if node.type not in {"anon_type_defn", "record_type_defn", "union_type_defn", "enum_type_defn"}:
        return None
    type_name = next((c for c in node.children if c.type == "type_name"), None)
    name = type_name.child_by_field_name("type_name") if type_name is not None else None
    return name.text.decode("utf-8", errors="replace") if name is not None and name.text else None


def _text(node: Node) -> str:
    return node.text.decode("utf-8", errors="replace") if node.text is not None else ""


def _is_own_method(node: Node, lmap: LanguageNodeMap, language: str, source: str) -> bool:
    """A method of this class: not a nested type the grammar misread as a
    function (its members are not ours), not a Python ``@overload`` stub."""
    if not is_function_node(node, lmap):
        return False
    return language != "python" or not is_python_overload(node, source)


def _is_ruby_self_singleton(node: Node) -> bool:
    """True when *node* is Ruby ``class << self``."""
    if node.type != "singleton_class":
        return False
    value = node.child_by_field_name("value")
    return value is not None and value.type == "self"


def _is_ruby_enclosing_singleton(node: Node, language: str, lmap: LanguageNodeMap) -> bool:
    """True for Ruby ``class << self`` inside an enclosing class or module."""
    if language != "ruby" or not _is_ruby_self_singleton(node):
        return False
    parent = node.parent
    while parent is not None:
        if is_function_node(parent, lmap):
            return False
        if parent.type in lmap.class_kinds and not _is_ruby_self_singleton(parent):
            return parent.type != "singleton_class"
        parent = parent.parent
    return False


def _collect_class_body(
    class_node: Node, lmap: LanguageNodeMap, language: str, source: str
) -> _ClassBody:
    """Direct method, field-declaration and nested-class nodes of *class_node*.

    Stops at nested types (their members are not ours) and does not descend
    into a method body (nested local defs roll up into the method, mirroring
    ``_collect_function_nodes``). Python ``@overload`` stubs are dropped here
    so they never reach the method counts or LCOM4. Ruby ``class << self``
    opens the enclosing class's singleton class, so its methods belong to the
    enclosing class.
    """
    body = _ClassBody([], [], [])
    stack: list[Node] = list(class_node.children)
    while stack:
        node = stack.pop()
        if is_class_def(node, lmap) and not _is_ruby_enclosing_singleton(node, language, lmap):
            body.nested.append(node)
        elif is_function_node(node, lmap):
            if _is_own_method(node, lmap, language, source):
                body.methods.append(node)
        elif is_extra_function_unit(node, lmap):
            body.methods.append(node)
        elif node.type in lmap.field_decl_kinds:
            body.field_decls.append(node)
            # A Swift property holds its own function units: a computed
            # property's body, a ``willSet`` / ``didSet`` block. They are
            # members like any method. The unit carries the property's name, so
            # a reference to it is a reference to a method, not to a field.
            units = [child for child in node.children if is_function_node(child, lmap)]
            body.methods.extend(u for u in units if _is_own_method(u, lmap, language, source))
        elif node.type not in lmap.nested_type_kinds:
            stack.extend(node.children)
    return body


def _generated_part(class_node: Node, lmap: LanguageNodeMap) -> bool:
    """Whether a source generator writes another part of this ``partial`` type.

    A ``partial`` member (method, property, event) is a declaration the
    generator completes, and an attribute on a field (``[ObservableProperty]``)
    asks it to write the property the methods use in the field's place. Neither part is in the
    repository, so the cohesion graph would miss the links they make.
    """
    members = [m for child in class_node.children for m in child.children]
    types = lmap.class_kinds | lmap.nested_type_kinds  # a nested partial type is no member
    if any(m.type not in types and "partial" in _decl_words(m) for m in members):
        return True
    return any(
        c.type == "attribute_list"
        for m in members
        if m.type in lmap.field_decl_kinds
        for c in m.children
    )


def clear_split_partials(
    classes: list[ClassComplexity], split_names: frozenset[str] | None
) -> list[ClassComplexity]:
    """*classes* with the cohesion score cleared on each ``partial`` type the
    repository also declares elsewhere: in this file (two parts side by side)
    or in another (*split_names*, from the .NET index). One part alone does not
    show the fields and calls the other parts share. *split_names* ``None``
    means nothing says which types are split (a pass over a change's files
    alone), so every ``partial`` type is cleared."""
    counts: dict[str, int] = {}
    for cls in classes:
        if cls.partial:
            counts[cls.name] = counts.get(cls.name, 0) + 1
    return [
        replace(
            cls,
            lcom4=1,
            field_count=0,
            components=[],
            tcc=1.0,
            # What a split by responsibility reads, as an unscored class keeps it.
            member_use=(),
            fixed_fields=frozenset(),
        )
        if cls.partial
        and (split_names is None or cls.name in split_names or counts[cls.name] > 1)
        else cls
        for cls in classes
    ]


def _decl_words(node: Node) -> set[str]:
    """Keyword and modifier words directly on a declaration (``static``,
    ``partial``, ``override``, Kotlin ``val``)."""
    words: set[str] = set()
    for child in node.children:
        if (
            not child.is_named
            or "modifier" in child.type
            or child.type in ("storage_class_specifier", "binding_pattern_kind")
        ):
            words.update(_text(child).split())
    return words


def _next_in_chain(node: Node, lmap: LanguageNodeMap) -> Node | None:
    nxt = node.child_by_field_name("declarator") or node.child_by_field_name("name")
    if nxt is not None:
        return nxt
    return next(
        (
            c
            for c in node.named_children
            if c.type in lmap.identifier_kinds or c.type.endswith("declarator")
        ),
        None,
    )


def _unwrap_name(node: Node | None, lmap: LanguageNodeMap) -> tuple[Node | None, bool]:
    """Follow a declarator chain (``*p``, ``&r``, ``a[3]``, ``x = 1``, ``f()``)
    down to its name token. The flag says the chain declared a function."""
    is_function = False
    for _ in range(8):
        if node is None or node.type in lmap.identifier_kinds:
            return node, is_function
        is_function = is_function or node.type == "function_declarator"
        node = _next_in_chain(node, lmap)
    return None, is_function


def _variable_declarators(node: Node) -> list[Node]:
    """C# wraps declarators in a ``variable_declaration``; Kotlin's holds the
    name directly."""
    if node.type not in ("variable_declarator", "variable_declaration"):
        return []
    inner = [c for c in node.named_children if c.type == "variable_declarator"]
    return inner or [node]


def _declaration_targets(decl: Node, lmap: LanguageNodeMap) -> list[Node]:
    """The declarator nodes of one class-body declaration. A Kotlin
    constructor parameter is its own first name token (later ones are the
    type and default value)."""
    targets = decl.children_by_field_name("declarator") or decl.children_by_field_name("name")
    if not targets:
        targets = [d for child in decl.named_children for d in _variable_declarators(child)]
    return targets or [c for c in decl.named_children if c.type in lmap.identifier_kinds][:1]


def _declared_members(decl: Node, lmap: LanguageNodeMap) -> tuple[list[str], list[str]]:
    """``(fields, methods)`` one class-body declaration names.

    Static and const members are class-level, not instance state, and a Kotlin
    constructor parameter is a property only with ``val`` / ``var``. A C++
    declarator that is a function is a method declared here and defined out
    of line.
    """
    words = _decl_words(decl)
    if words & _STATIC_WORDS or (decl.type == "class_parameter" and not words & {"val", "var"}):
        return [], []
    fields: list[str] = []
    methods: list[str] = []
    for target in _declaration_targets(decl, lmap):
        name, is_function = _unwrap_name(target, lmap)
        if name is not None:
            (methods if is_function else fields).append(_text(name))
    return fields, methods


def _bound_names(node: Node, lmap: LanguageNodeMap) -> list[str]:
    """Names a parameter or local binding node introduces."""
    for field_name in _BINDING_NAME_FIELDS:
        targets = node.children_by_field_name(field_name)
        if targets:
            names = (_unwrap_name(t, lmap)[0] for t in targets)
            return [_text(n) for n in names if n is not None]
    named = node.named_children
    if not named:
        return [_text(node)]  # C#'s ``x => ...`` parameter is a bare token
    return [_text(c) for c in named if c.type in lmap.identifier_kinds]


def _is_callee(node: Node, lmap: LanguageNodeMap) -> bool:
    """Whether *node* is the function a call invokes (``self.x()``)."""
    parent = node.parent
    if parent is None or parent.type not in lmap.call_kinds:
        return False
    function = parent.child_by_field_name("function")
    return function is not None and function.id == node.id


def _self_member_nodes(method_node: Node, lmap: LanguageNodeMap) -> Iterator[tuple[Node, str]]:
    """Every ``self.member`` access in *method_node* with its member name.

    Walks the method body (descending through nested functions/lambdas,
    which close over the same instance) but stops at nested class
    definitions.
    """
    stack: list[Node] = list(method_node.children)
    while stack:
        node = stack.pop()
        if is_class_def(node, lmap):
            continue  # nested class has its own self
        if node.type in lmap.member_access_kinds:
            name = self_member_name(node, lmap.self_identifiers)
            if name:
                yield node, name
        stack.extend(node.children)


def _collect_self_members(
    method_node: Node, lmap: LanguageNodeMap
) -> tuple[set[str], set[str]]:
    """Instance-member names *method_node* references, and the subset it
    reads or writes rather than only calls.

    Both field reads and method calls reduce to a member name here: both
    are evidence two methods touch the same thing.
    """
    if not lmap.self_identifiers or not lmap.member_access_kinds:
        return set(), set()
    accesses = list(_self_member_nodes(method_node, lmap))
    members = {name for _, name in accesses}
    read = {name for node, name in accesses if not _is_callee(node, lmap)}
    return members, read


def _explicit_refs(method_nodes: list[Node], lmap: LanguageNodeMap) -> _MemberRefs:
    """Each method's ``self.x`` references. A member no method reads or
    writes, only calls, is a method the class gets from elsewhere (a base
    class, an abstract declaration, a trait default): a call target, never
    this class's state. Without field declarations a callback field that is
    only ever invoked reads the same way; that can merge or drop a split,
    never invent one."""
    pairs = [_collect_self_members(node, lmap) for node in method_nodes]
    referenced: set[str] = set().union(*(members for members, _ in pairs))
    read: set[str] = set().union(*(names for _, names in pairs))
    return _MemberRefs([members for members, _ in pairs], frozenset(referenced - read))


def _foreign_member_id(node: Node, lmap: LanguageNodeMap) -> int | None:
    """The id of the member-name child of ``other.name``: that name belongs
    to another object, never to the enclosing class."""
    if node.type not in lmap.member_access_kinds:
        return None
    obj, prop = member_object(node), member_name(node)
    if obj is None or prop is None or obj.id == prop.id:
        return None  # a bare call (``id()``) has no receiver
    # The child of *node* that holds the name: the name itself, or the
    # wrapper around it (Swift's ``navigation_suffix``).
    while prop.parent is not None and prop.parent.id != node.id:
        prop = prop.parent
    return prop.id


def _body_nodes(method_node: Node, lmap: LanguageNodeMap) -> Iterator[tuple[Node, bool]]:
    """Every node under *method_node* with whether it sits in the signature,
    skipping nested classes and the member side of ``other.name``."""
    stack: list[tuple[Node, bool]] = [
        (child, method_node.field_name_for_child(i) in _SIGNATURE_FIELDS)
        for i, child in enumerate(method_node.children)
    ]
    while stack:
        node, in_signature = stack.pop()
        if is_class_def(node, lmap):
            continue  # nested class has its own members
        yield node, in_signature
        skip = _foreign_member_id(node, lmap)
        stack.extend((child, in_signature) for child in node.children if child.id != skip)


def _collect_implicit_members(
    method_node: Node, lmap: LanguageNodeMap, declared: frozenset[str]
) -> set[str]:
    """Bare names in *method_node* that resolve to a declared member.

    A name counts when it is in *declared* (the class's fields and methods),
    is not the member side of ``other.name``, and no parameter or local
    anywhere in the method binds it. Shadowing is method-wide rather than
    scoped, which can only drop an edge, never invent one.
    """
    refs, bound = _body_names(method_node, lmap)
    if lmap.case_insensitive_names:
        canon = _canonical_names(declared)
        shadowed = {name.lower() for name in bound}
        return {canon[k] for k in {r.lower() for r in refs} & canon.keys() - shadowed}
    return (refs & declared) - bound


def _body_names(method_node: Node, lmap: LanguageNodeMap) -> tuple[set[str], set[str]]:
    """``(referenced names, bound names)`` in *method_node*; the signature adds no references."""
    refs: set[str] = set()
    bound: set[str] = set()
    for node, in_signature in _body_nodes(method_node, lmap):
        if node.type in lmap.binding_kinds:
            bound.update(_bound_names(node, lmap))
        elif node.type in lmap.identifier_kinds and not in_signature:
            refs.add(_text(node))
    return refs, bound


def _canonical_names(declared: frozenset[str] | set[str]) -> dict[str, str]:
    """Lowercased name -> its declared spelling, for a case-insensitive language."""
    canon: dict[str, str] = {}
    for name in sorted(declared):
        canon.setdefault(name.lower(), name)
    return canon


class _ClassFacts(NamedTuple):
    """What a class declares beyond its fields and method bodies."""

    #: Lowercased property name -> the names its ``getter`` / ``setter`` give.
    properties: dict[str, tuple[str, ...]]
    #: Lowercased names of constructors, destructors and overrides.
    contracts: frozenset[str]


_NO_FACTS = _ClassFacts({}, frozenset())


def _class_facts(class_node: Node, lmap: LanguageNodeMap, language: str) -> _ClassFacts:
    """Properties and contract methods declared in a Pascal class body.

    An override is marked on the declaration in the class, not on the
    ``defProc`` that implements it, so it is read here.
    """
    if language != "pascal":
        return _NO_FACTS
    properties: dict[str, tuple[str, ...]] = {}
    contracts: set[str] = set()
    stack: list[Node] = list(class_node.children)
    while stack:
        node = stack.pop()
        if node.type in lmap.class_kinds or node.type in lmap.function_kinds:
            continue
        name = node.child_by_field_name("name")
        if name is None:
            stack.extend(node.children)
        elif node.type in lmap.property_kinds:
            properties[_text(name).lower()] = _property_targets(node)
        elif _is_contract_declaration(node):
            contracts.add(_text(name).lower())
    return _ClassFacts(properties, frozenset(contracts))


def _property_targets(prop: Node) -> tuple[str, ...]:
    """The names a Pascal property's ``read`` and ``write`` clauses give."""
    clauses = (prop.child_by_field_name("getter"), prop.child_by_field_name("setter"))
    return tuple(_text(c) for c in clauses if c is not None)


def _is_contract_declaration(node: Node) -> bool:
    """A Pascal ``declProc`` of a constructor, destructor or ``override`` method."""
    if node.type != "declProc":
        return False
    kinds = {c.type for c in node.children}
    kinds.update(g.type for c in node.children if c.type == "procAttribute" for g in c.children)
    return bool(kinds & {"kConstructor", "kDestructor", "kOverride"})


def _resolve_properties(
    refs: set[str], properties: dict[str, tuple[str, ...]], canon: dict[str, str]
) -> set[str]:
    """*refs* with each property replaced by the declared fields and methods it forwards to."""
    out: set[str] = set()
    for name in refs:
        targets = properties.get(name.lower())
        if targets is None:
            out.add(name)
        else:
            out.update(canon[t.lower()] for t in targets if t.lower() in canon)
    return out


def _member_links(
    named_decls: list[tuple[Node, list[str]]],
    nested: list[Node],
    lmap: LanguageNodeMap,
    declared: frozenset[str],
) -> dict[str, set[str]]:
    """Members a reference to one member also reaches.

    A field initializer or computed property reaches what it reads. A nested
    class that reads several outer members ties them together: the outer
    methods that build or call it work on all of them, which no method body
    shows.
    """
    links: dict[str, set[str]] = {}
    for decl, fields in named_decls:
        reads = _collect_implicit_members(decl, lmap, declared) - set(fields)
        for name in fields if reads else ():
            links.setdefault(name, set()).update(reads)
    for inner in nested:
        reads = _collect_implicit_members(inner, lmap, declared)
        for name in reads:
            links.setdefault(name, set()).update(reads - {name})
    return links


def _method_refs(
    node: Node,
    explicit: set[str],
    lmap: LanguageNodeMap,
    declared: frozenset[str],
    links: dict[str, set[str]],
) -> set[str]:
    """One method's references: explicit, implicit, and what they link to."""
    if "static" in _decl_words(node):
        return set()
    members = explicit | _collect_implicit_members(node, lmap, declared)
    for name in [m for m in members if m in links]:
        members |= links[name]
    return members


def _class_member_refs(
    body: _ClassBody,
    method_fcs: list[FunctionComplexity],
    lmap: LanguageNodeMap,
    class_name: str,
    facts: _ClassFacts = _NO_FACTS,
) -> _MemberRefs:
    """Each method's member references.

    Explicit ``self.x`` references always count. Where the map names field
    declarations, a bare name that resolves to a declared field or method
    counts too, and a reference reaches whatever ``_member_links`` ties to
    it. A static method has no instance: a bare name in it (an object
    initializer in a factory) is never this object's state.
    """
    explicit = _explicit_refs(body.methods, lmap)
    if not lmap.field_decl_kinds:
        return explicit
    fields: set[str] = set()
    out_of_line: set[str] = set()
    named_decls: list[tuple[Node, list[str]]] = []
    for decl in body.field_decls:
        decl_fields, decl_methods = _declared_members(decl, lmap)
        fields.update(decl_fields)
        out_of_line.update(decl_methods)
        named_decls.append((decl, decl_fields))
    declared = frozenset(fields | out_of_line | {fc.name for fc in method_fcs})
    if lmap.case_insensitive_names:
        canon = _canonical_names(declared)
        explicit = _MemberRefs(
            [{canon.get(m.lower(), m) for m in members} for members in explicit.per_method],
            frozenset(canon.get(m.lower(), m) for m in explicit.call_targets),
        )
        declared |= frozenset(facts.properties)
    links = _member_links(named_decls, body.nested, lmap, declared)
    per_method = [
        _method_refs(node, members, lmap, declared, links)
        for node, members in zip(body.methods, explicit.per_method, strict=True)
    ]
    if facts.properties:
        per_method = [_resolve_properties(refs, facts.properties, canon) for refs in per_method]
    # A declared field may be read by bare name where ``this->f()`` only calls it.
    call_targets = out_of_line | (explicit.call_targets - fields)
    return _MemberRefs(
        per_method,
        frozenset(call_targets),
        _contract_indices(body.methods, method_fcs, class_name, facts.contracts),
    )


def _constructor_indices(
    method_nodes: list[Node], method_fcs: list[FunctionComplexity], lmap: LanguageNodeMap
) -> frozenset[int]:
    """Indices of the methods that construct the class, as LCOM4 leaves them out.

    A constructor assigns every field it is handed, so linking through it joins
    every method into one component, and a class built by constructor injection
    always read LCOM4 1. LCOM4 (Hitz and Montazeri) and TCC (Bieman and Kang)
    leave constructors out for this reason.

    Only the declaration says so where the language has one: a constructor node
    kind (Java ``int C()`` is a method) or a reserved name (Python ``__init__``,
    so ``def C(self)`` is a method). A name-pattern constructor (Go ``NewX``,
    Rust ``new`` / ``from_x``) is a free function with no receiver, so a method
    of that name that reads its fields is an ordinary method. C++ has neither
    and keeps the class-name match.
    """
    pattern = lmap.ctor_name_pattern
    declared = bool(lmap.ctor_kinds or lmap.ctor_names)
    return frozenset(
        i
        for i, (node, fc) in enumerate(zip(method_nodes, method_fcs, strict=True))
        if fc.is_constructor
        and not (pattern is not None and pattern.fullmatch(fc.name))
        and (not declared or node.type in lmap.ctor_kinds or fc.name in lmap.ctor_names)
    )


def _linking_refs(
    members_per_method: list[set[str]],
    method_fcs: list[FunctionComplexity],
    constructors: frozenset[int],
) -> list[set[str]]:
    """Each method's references as cohesion links.

    A constructor links nothing, neither through the methods it calls nor
    through a method that names it (``this(...)``, a bare type name): it stays
    with the class and wires whatever a split extracts, so it never belongs to
    an extracted group.
    """
    ctor_names = {method_fcs[i].name for i in constructors}
    return [
        set() if i in constructors else members - ctor_names
        for i, members in enumerate(members_per_method)
    ]


def _constructor_bridged(
    members_per_method: list[set[str]],
    method_names: set[str],
    constructors: frozenset[int],
    groups: list[CohesionGroup],
) -> bool:
    """Whether a constructor's fields and calls span two or more of *groups*:
    the components it would have joined had it linked (``self.a = 1`` and
    ``self.set_a()`` initialise the same way)."""
    for i in constructors:
        fields = members_per_method[i] - method_names
        calls = members_per_method[i] & method_names
        joined = sum(
            1 for g in groups if fields.intersection(g.fields) or calls.intersection(g.methods)
        )
        if joined >= 2:
            return True
    return False


def _contract_indices(
    method_nodes: list[Node],
    method_fcs: list[FunctionComplexity],
    class_name: str,
    declared_contracts: frozenset[str] = frozenset(),
) -> frozenset[int]:
    """Indices of the constructors and overrides among *method_nodes*.

    *declared_contracts* are lowercased names the class body marks (Pascal).
    """
    return frozenset(
        i
        for i, (node, fc) in enumerate(zip(method_nodes, method_fcs, strict=True))
        if fc.name == class_name or fc.name.lower() in declared_contracts or _is_override(node)
    )


def _is_override(method_node: Node) -> bool:
    """Java ``@Override``, C#/Kotlin ``override``, C++ ``override`` / ``final``."""
    if _decl_words(method_node) & {"@Override", "override"}:
        return True
    declarator = method_node.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "function_declarator":
        declarator = declarator.child_by_field_name("declarator")  # ``T* f() override``
    return declarator is not None and any(
        c.type == "virtual_specifier" for c in declarator.children
    )


def _stateful_groups(
    indexed_groups: list[tuple[list[int], CohesionGroup]], contracts: frozenset[int]
) -> list[CohesionGroup]:
    """The components that are a responsibility of their own.

    Where member access is implicit the graph cannot see inherited members,
    an outer instance or a base constructor, so a method that touches no
    visible state is unplaced rather than a split. A component counts when it
    spans at least two fields (accessors over one field are how a data class
    exposes state) and is not made only of constructors and overrides. A
    constructor sets fields that properties or out-of-line methods this pass
    cannot place may read, and ``toString`` / ``Equals`` are contracts; neither
    is a class to extract. Rust gets the same count for its own reason: a
    builder setter, a getter or a ``match self`` arm touches one field or
    none, and ``new()`` has no ``self`` at all.
    """
    return [
        group
        for idxs, group in indexed_groups
        if holds_state(group) and not contracts.issuperset(idxs)
    ]


def holds_state(group: CohesionGroup) -> bool:
    """Whether a cohesion component is state of its own: two or more fields.
    Accessors, setters and counters over one field are how a data class or a
    builder exposes its state, not a class to extract."""
    return len(group.fields) >= 2


def _tcc(field_sets: list[set[str]]) -> float:
    """Tight Class Cohesion (Bieman-Kang): the fraction of method pairs that
    share at least one instance field, in ``[0, 1]``.

    *field_sets* is the per-method set of instance fields (method names already
    excluded). Returns ``1.0`` ("no signal") when there are fewer than two
    methods, so an unparsed/fieldless class never reads as low-cohesion — the
    same posture as the LCOM4 safety valve.
    """
    n = len(field_sets)
    if n < 2:
        return 1.0
    possible = n * (n - 1) // 2
    if possible == 0:
        return 1.0
    connected = 0
    for i in range(n):
        fi = field_sets[i]
        if not fi:
            continue
        for j in range(i + 1, n):
            if fi & field_sets[j]:
                connected += 1
    return connected / possible


def _member_buckets(
    members_per_method: list[set[str]],
    method_fcs: list[FunctionComplexity],
    merge_overloads: bool,
) -> dict[str, list[int]]:
    """Method indices by each member they reference. With *merge_overloads*
    (implicit receivers) every method also sits in its own name's bucket, so
    same-named methods are one node: a bare call cannot say which overload it
    reaches."""
    buckets: dict[str, list[int]] = {}
    for i, members in enumerate(members_per_method):
        for m in members:
            buckets.setdefault(m, []).append(i)
    if merge_overloads:
        for i, fc in enumerate(method_fcs):
            buckets.setdefault(fc.name, []).append(i)
    return buckets


def _component_roots(
    members_per_method: list[set[str]],
    method_fcs: list[FunctionComplexity],
    merge_overloads: bool,
) -> list[int]:
    """Union-find root of each method index.

    Methods join when they share a bucket (``_member_buckets``); the method
    that *defines* a referenced name (a callee) joins that bucket too, so
    call edges and shared-field edges are both captured in one pass.
    """
    parent = list(range(len(method_fcs)))

    def _find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[ra] = rb

    name_to_idx = {fc.name: i for i, fc in enumerate(method_fcs)}
    for member, idxs in _member_buckets(members_per_method, method_fcs, merge_overloads).items():
        callee = name_to_idx.get(member)
        for other in idxs[1:] + ([callee] if callee is not None else []):
            _union(idxs[0], other)
    return [_find(i) for i in range(len(method_fcs))]


def _indexed_groups(
    roots: list[int],
    method_fcs: list[FunctionComplexity],
    members_per_method: list[set[str]],
    method_names: set[str],
    call_targets: frozenset[str],
) -> list[tuple[list[int], CohesionGroup]]:
    """The per-component membership behind the LCOM4 integer.

    Each group's methods (and the groups themselves) are ordered by source
    position, ``(start_line, name)`` rather than collection index, so the
    split reads top-to-bottom and is stable across runs. Each group keeps its
    method indices, which stay correct when method names repeat. Its fields
    are the members its methods reference that aren't method names; the
    call targets they reach are kept apart as its calls.
    """
    by_root: dict[int, list[int]] = {}
    for i, root in enumerate(roots):
        by_root.setdefault(root, []).append(i)

    def _pos(i: int) -> tuple[int, str]:
        return (method_fcs[i].start_line, method_fcs[i].name)

    # A call to a sibling method is an edge, not a use of something inherited.
    outside_calls = call_targets - {fc.name for fc in method_fcs}
    indexed: list[tuple[list[int], CohesionGroup]] = []
    for member_idxs in by_root.values():
        member_idxs.sort(key=_pos)
        referenced: set[str] = set().union(*(members_per_method[i] for i in member_idxs))
        group = CohesionGroup(
            methods=[method_fcs[i].name for i in member_idxs],
            fields=sorted(referenced - method_names),
            calls=tuple(sorted(referenced & outside_calls)),
        )
        indexed.append((member_idxs, group))
    indexed.sort(key=lambda pair: _pos(pair[0][0]))
    return indexed


def _compute_lcom4(
    method_nodes: list[Node],
    method_fcs: list[FunctionComplexity],
    lmap: LanguageNodeMap,
    refs: _MemberRefs | None = None,
    constructors: frozenset[int] = frozenset(),
) -> tuple[int, int, list[CohesionGroup], float]:
    """Return ``(lcom4, field_count, components, tcc)`` for a class.

    LCOM4 = number of connected components over the methods, where two
    methods are connected if they share an instance member or one calls
    the other (a call shows up as a reference to the callee's name).
    ``components`` is the per-component membership behind that integer:
    one ``CohesionGroup`` (methods + the fields they touch) per connected
    component, stable-ordered. It *is* the Extract Class split.

    **Safety valve:** if no instance-member references are detected at all
    (a pure-static class, or — importantly — a language whose
    member-access node type we have not mapped), return ``1`` rather than
    ``len(methods)``. This prevents ``low_cohesion`` from false-firing on
    an unverified language: a missing mapping yields "no signal", never a
    spurious high-LCOM hit. ``components`` is empty in every no-signal case
    (the integer carries no real split to expose).

    *refs* defaults to the explicit ``self.x`` references. Where the map
    names field declarations (implicit receivers), overloads are one node and
    only ``_stateful_groups`` count toward LCOM4; a map that sets
    ``cohesion_counts_state_only`` gets the same count without the implicit
    references. Otherwise every access is a visible ``self.x``, so a
    component touching one field is a real cluster, but one touching none is
    a static helper or a hook override (a Move Method or a function, never a
    class to extract): it stays in ``components``, where ``move_method``
    reads the inherited members it calls, and does not count.
    """
    if not method_nodes:
        return 1, 0, [], 1.0
    if refs is None:
        refs = _explicit_refs(method_nodes, lmap)
    method_names = {fc.name for fc in method_fcs} | refs.call_targets
    all_members: set[str] = set().union(*refs.per_method)
    field_count = len(all_members - method_names)
    members_per_method = _linking_refs(refs.per_method, method_fcs, constructors)

    # TCC over instance fields only (method-call edges don't count toward it),
    # so it complements LCOM4 rather than restating it.
    tcc = _tcc(
        [m - method_names for i, m in enumerate(members_per_method) if i not in constructors]
    )

    if not all_members:
        return 1, field_count, [], tcc

    implicit = bool(lmap.field_decl_kinds)
    roots = _component_roots(members_per_method, method_fcs, implicit)
    indexed = _indexed_groups(
        roots, method_fcs, members_per_method, method_names, refs.call_targets
    )
    if implicit or lmap.cohesion_counts_state_only:
        groups = _stateful_groups(indexed, refs.contracts)
        return max(len(groups), 1), field_count, groups, tcc
    components = [g for _, g in indexed]
    # Methods a constructor used to join may each read one field: accessors,
    # not responsibilities, so only components that hold state count then.
    bridged = _constructor_bridged(refs.per_method, method_names, constructors, components)
    counts = holds_state if bridged else (lambda g: bool(g.fields))
    return max(sum(1 for g in components if counts(g)), 1), field_count, components, tcc


def _collect_namespace_names(root_node: Node) -> set[str]:
    """Names of all declared C++ namespaces in the file."""
    names: set[str] = set()
    stack = [root_node]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children)
        if cur.type != "namespace_definition":
            continue
        name_node = cur.child_by_field_name("name")
        if name_node is None or name_node.text is None:
            continue
        full_name = name_node.text.decode("utf-8", errors="replace")
        names.add(full_name)
        names.update(seg for seg in full_name.split("::") if seg)
    return names


def _cpp_class_name_from_qualifier(fc_name: str, namespace_names: set[str]) -> str | None:
    """Class name from a qualified C++ function name (e.g. ``DBImpl::Get`` -> ``DBImpl``).

    Returns ``None`` if *fc_name* is not qualified or belongs to a namespace.
    """
    if "::" not in fc_name:
        return None
    qualifier, _ = fc_name.rsplit("::", 1)
    parts = [re.sub(r"<.*>$", "", part).strip() for part in qualifier.split("::")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    last = parts[-1]
    if (
        last in namespace_names
        or last == "std"
        or qualifier in namespace_names
        or qualifier.startswith("std::")
    ):
        return None
    return last


def _collect_cpp_out_of_line(
    fn_nodes: list[Node],
    fc_by_node_id: dict[int, FunctionComplexity],
    root_node: Node,
) -> dict[str, list[tuple[Node, FunctionComplexity]]]:
    out: dict[str, list[tuple[Node, FunctionComplexity]]] = {}
    namespaces = _collect_namespace_names(root_node)
    for fn_node in fn_nodes:
        fc = fc_by_node_id.get(fn_node.id)
        if fc is None:
            continue
        cname = _cpp_class_name_from_qualifier(fc.name, namespaces)
        if cname is not None:
            out.setdefault(cname, []).append((fn_node, fc))
    return out


def _pascal_class_key(fc_name: str, header: Node | None) -> str | None:
    """Lowercased class name of ``procedure TFoo.Bar``, from the header's qualifier.

    ``None`` for a free routine. Pascal is case-insensitive, hence the lowering.
    """
    name = header.child_by_field_name("name") if header is not None else None
    lhs = name.child_by_field_name("lhs") if name is not None and name.type == "genericDot" else None
    if lhs is None or lhs.text is None:
        return None
    return lhs.text.decode("utf-8", errors="replace").split(".")[-1].strip().lower() or None


def _collect_pascal_out_of_line(
    fn_nodes: list[Node],
    fc_by_node_id: dict[int, FunctionComplexity],
) -> dict[str, list[tuple[Node, FunctionComplexity]]]:
    out: dict[str, list[tuple[Node, FunctionComplexity]]] = {}
    for fn_node in fn_nodes:
        fc = fc_by_node_id.get(fn_node.id)
        if fc is None:
            continue
        key = _pascal_class_key(fc.name, fn_node.child_by_field_name("header"))
        if key is not None:
            out.setdefault(key, []).append((fn_node, fc))
    return out


def _is_forward_declaration(node: Node) -> bool:
    """``TFoo = class;``: a Pascal class node with no ``end``, so no members."""
    return node.type == "declClass" and not any(c.type == "kEnd" for c in node.children)


def _build_synthetic_class(
    cname: str, entries: list[tuple[Node, FunctionComplexity]]
) -> ClassComplexity:
    fcs = [fc for _, fc in entries]
    return ClassComplexity(
        name=cname,
        start_line=min(fc.start_line for fc in fcs),
        end_line=max(fc.end_line for fc in fcs),
        method_count=len(fcs),
        total_nloc=sum(fc.nloc for fc in fcs),
        methods=fcs,
        lcom4=1,
        max_method_ccn=max((fc.ccn for fc in fcs), default=0),
        field_count=0,
        components=[],
        tcc=1.0,
        contract_impl=False,
        field_readers=frozenset(),
    )


def _match_name(language: str, cname: str) -> str:
    """The key out-of-line methods are filed under: generics dropped for C and C++, lowercase for Pascal."""
    if language in ("cpp", "c"):
        return re.sub(r"<.*>$", "", cname).strip()
    return cname.lower() if language == "pascal" else cname


def _out_of_line_methods(
    language: str,
    fn_nodes: list[Node] | None,
    fc_by_node_id: dict[int, FunctionComplexity],
    root_node: Node | None,
) -> dict[str, list[tuple[Node, FunctionComplexity]]]:
    """Methods defined outside their class, by the key of the class they belong to."""
    if language in ("cpp", "c") and fn_nodes is not None and root_node is not None:
        return _collect_cpp_out_of_line(fn_nodes, fc_by_node_id, root_node)
    if language == "pascal" and fn_nodes is not None:
        return _collect_pascal_out_of_line(fn_nodes, fc_by_node_id)
    return {}


def _class_complexity(
    class_node: Node,
    cname: str,
    ool_entries: list[tuple[Node, FunctionComplexity]],
    lmap: LanguageNodeMap,
    source: bytes,
    source_str: str,
    fc_by_node_id: dict[int, FunctionComplexity],
    code_lines: CodeLineIndex,
    language: str,
) -> ClassComplexity:
    """Metrics for one class, its out-of-line methods included."""
    body = _collect_class_body(class_node, lmap, language, source_str)
    partial = "partial" in _decl_words(class_node)
    generated = partial and _generated_part(class_node, lmap)
    if lmap.group_clauses_by_name and body.methods:
        # One ``name/arity`` is one method, not one clause.
        seen: set[tuple[str, int]] = set()
        methods: list[Node] = []
        for m in body.methods:
            key = (_find_function_entry_name(m, lmap), _count_parameters(m))
            if key not in seen:
                seen.add(key)
                methods.append(m)
        body = body._replace(methods=methods)
    body = body._replace(methods=body.methods + [n for n, _ in ool_entries])
    body = body._replace(methods=[m for m in body.methods if m.id in fc_by_node_id])
    method_fcs = [fc_by_node_id[m.id] for m in body.methods]
    contract_impl = is_trait_impl(class_node, lmap)
    refs = _class_member_refs(body, method_fcs, lmap, cname, _class_facts(class_node, lmap, language))
    scored = not (contract_impl or generated)
    constructors = _constructor_indices(body.methods, method_fcs, lmap) if scored else frozenset()
    if scored:
        lcom4, field_count, components, tcc = _compute_lcom4(
            body.methods, method_fcs, lmap, refs, constructors
        )
    else:
        lcom4, field_count, components, tcc = 1, 0, [], 1.0
    return ClassComplexity(
        name=cname,
        start_line=class_node.start_point[0] + 1,
        end_line=class_node.end_point[0] + 1,
        method_count=len(method_fcs),
        total_nloc=code_lines.count(class_node, source) + sum(fc.nloc for _, fc in ool_entries),
        methods=method_fcs,
        lcom4=lcom4,
        max_method_ccn=max((fc.ccn for fc in method_fcs), default=0),
        field_count=field_count,
        components=components,
        tcc=tcc,
        contract_impl=contract_impl,
        field_readers=_field_readers(method_fcs, refs),
        kind=class_node.type,
        extends_class=lmap.extends_class is not None and lmap.extends_class(class_node),
        nested=_is_nested(class_node, lmap),
        member_use=_member_use(method_fcs, refs, constructors) if scored else (),
        fixed_fields=_fixed_fields(body, lmap) if scored else frozenset(),
        self_bound=_self_bound(body, method_fcs, lmap),
        pinned_methods=frozenset(
            fc.name
            for node, fc in zip(body.methods, method_fcs, strict=True)
            if _is_pinned(node, fc.name)
        ),
        partial=partial,
    )


#: A class this small is never split by responsibility, so its per-method
#: member use is not kept (it is pickled with every walk).
MEMBER_USE_MIN_METHODS = 10

#: Modifiers that fix a field once the object is built.
_FIXED_WORDS = frozenset({"final", "readonly", "val"})
#: Accessor nodes that make a declared property computed, not stored.
_ACCESSOR_TYPES = frozenset({"getter", "setter", "accessor_list", "property_delegate"})


def _member_use(
    method_fcs: list[FunctionComplexity], refs: _MemberRefs, constructors: frozenset[int]
) -> tuple[MemberUse, ...]:
    """Each method's fields and sibling calls, for a class big enough to
    split. A constructor sets every injected field, so it is left out, as
    LCOM4 leaves it out."""
    if len(method_fcs) < MEMBER_USE_MIN_METHODS:
        return ()
    members = {fc.name for fc in method_fcs} | refs.call_targets
    # A call to a member the class does not declare (inherited, or the outer
    # class's) stays a call, so a group making one is not free to leave.
    calls = {fc.name for i, fc in enumerate(method_fcs) if i not in constructors}
    calls |= refs.call_targets - {fc.name for fc in method_fcs}
    return tuple(
        MemberUse(fc.name, frozenset(used - members), frozenset(used & calls - {fc.name}))
        for i, (fc, used) in enumerate(zip(method_fcs, refs.per_method, strict=True))
        if i not in constructors
    )


def _self_bound(
    body: _ClassBody, method_fcs: list[FunctionComplexity], lmap: LanguageNodeMap
) -> frozenset[str]:
    """Names of the methods that name one of the class's static fields or use
    ``this`` / ``self`` as a value (``ClassComplexity.self_bound``)."""
    statics: set[str] = set()
    for decl in body.field_decls:
        if _decl_words(decl) & _STATIC_WORDS:
            for target in _declaration_targets(decl, lmap):
                name, is_function = _unwrap_name(target, lmap)
                if name is not None and not is_function:
                    statics.add(_text(name))
    bound_methods = set()
    for node, fc in zip(body.methods, method_fcs, strict=True):
        refs, bound = _body_names(node, lmap)
        if (refs - bound) & statics or _passes_self(node, lmap):
            bound_methods.add(fc.name)
    return frozenset(bound_methods)


def _passes_self(method_node: Node, lmap: LanguageNodeMap) -> bool:
    """Whether the body uses the receiver as a value, not to reach a member
    (``register(this)``, ``list.indexOf(this)``, ``return self``)."""
    for node, in_signature in _body_nodes(method_node, lmap):
        if in_signature or _text(node) not in lmap.self_identifiers or node.child_count:
            continue
        parent = node.parent
        # A Python ``self`` parameter declares the receiver; it does not use it.
        if parent is None or parent.type in lmap.member_access_kinds or "parameter" in parent.type:
            continue
        return True
    return False


def _fixed_fields(body: _ClassBody, lmap: LanguageNodeMap) -> frozenset[str]:
    """Instance fields declared ``final`` / ``readonly`` / ``val``. A Kotlin
    ``val`` with a getter or a ``by`` delegate is computed on each read, so it
    is not fixed."""
    fixed: set[str] = set()
    for decl in body.field_decls:
        if _decl_words(decl) & _FIXED_WORDS and not any(
            c.type in _ACCESSOR_TYPES for c in decl.children
        ):
            fixed.update(_declared_members(decl, lmap)[0])
    return frozenset(fixed)


def _is_nested(class_node: Node, lmap: LanguageNodeMap) -> bool:
    """Whether *class_node* is declared inside another class."""
    parent = class_node.parent
    while parent is not None:
        if parent.type in lmap.class_kinds:
            return True
        parent = parent.parent
    return False


#: Modifiers that tie a method to its class's type hierarchy or monitor.
_PINNING_WORDS = frozenset(
    {"override", "virtual", "abstract", "open", "@Override", "synchronized"}
)
#: Annotation, attribute and decorator nodes across the grammars.
_ANNOTATION_TYPES = frozenset({"annotation", "marker_annotation", "attribute", "decorator"})
#: Annotations that describe a method without binding it to a framework.
_NEUTRAL_ANNOTATIONS = frozenset(
    {
        "deprecated", "obsolete", "suppresswarnings", "suppressmessage",
        "safevarargs", "nullable", "nonnull", "notnull", "checkfornull", "nonnullapi",
        "property", "cached_property", "staticmethod", "classmethod",
        "functools.cached_property", "pure", "testvisible", "inline", "jvmstatic",
        "mustbeinvokedbyoverriders", "contract",
    }
)


def _annotation_names(method_node: Node) -> list[str]:
    """Lowercased names of the annotations, attributes and decorators on a
    method: its own children, its modifier list, a Python
    ``decorated_definition`` around it, and the TypeScript decorators the
    class body lists just before it."""
    holders = [method_node]
    if method_node.parent is not None and method_node.parent.type == "decorated_definition":
        holders.append(method_node.parent)
    stack = [c for h in holders for c in h.children]
    sibling = method_node.prev_named_sibling
    while sibling is not None and sibling.type == "decorator":
        stack.append(sibling)
        sibling = sibling.prev_named_sibling
    names: list[str] = []
    while stack:
        node = stack.pop()
        if node.type in _ANNOTATION_TYPES:
            names.extend(_annotation_name(node))
        elif "modifier" in node.type or node.type == "attribute_list":
            stack.extend(node.children)
    return names


def _annotation_name(node: Node) -> list[str]:
    """``[name]`` of one annotation node, lowercased and unqualified."""
    name = node.child_by_field_name("name")
    match = re.match(r"[@\[\s]*([\w.]+)", _text(name) if name is not None else _text(node))
    return [match.group(1).rsplit(".", 1)[-1].lower()] if match else []


#: Methods a language calls by protocol: Python dunders, JavaScript hooks.
_PROTOCOL_NAME = re.compile(r"^__\w+__$|^(?:toString|toJSON|valueOf)$")


def _is_pinned(method_node: Node, name: str) -> bool:
    """Whether a method is bound to its class (``ClassComplexity.pinned_methods``)."""
    if _decl_words(method_node) & _PINNING_WORDS or _is_override(method_node):
        return True
    # ``len(obj)`` and ``String(x)`` find these on the class; a JavaScript
    # ``get`` / ``set`` accessor is read as a property of it.
    if _PROTOCOL_NAME.match(name) and name != "__init__":
        return True
    if any(c.type in ("get", "set") for c in method_node.children):
        return True
    return any(n not in _NEUTRAL_ANNOTATIONS for n in _annotation_names(method_node))


def _collect_classes(
    class_nodes: list[Node],
    lmap: LanguageNodeMap,
    source: bytes,
    fc_by_node_id: dict[int, FunctionComplexity],
    code_lines: CodeLineIndex,
    language: str,
    *,
    fn_nodes: list[Node] | None = None,
    root_node: Node | None = None,
) -> list[ClassComplexity]:
    """Build ``ClassComplexity`` for every class-like node in the file.

    *class_nodes* are every named ``class_kinds`` node in the file, nested
    classes included, in the order ``file_scan`` found them.
    """
    if not lmap.class_kinds:
        return []
    source_str = source.decode("utf-8", errors="replace")
    out_of_line_by_class = _out_of_line_methods(language, fn_nodes, fc_by_node_id, root_node)

    matched_classes: set[str] = set()
    # A class the grammar fused into a misread scope's head runs on over the
    # code after it, so its member list is not the class's own. A Pascal
    # forward declaration holds no members and must not take the methods.
    trusted = [
        n
        for n in class_nodes
        if (n.parent is None or not is_misread_scope(n.parent, lmap))
        and not (language == "pascal" and fn_nodes is not None and _is_forward_declaration(n))
        and not _is_ruby_enclosing_singleton(n, language, lmap)
    ]
    classes: list[ClassComplexity] = []
    for class_node in trusted:
        cname = _class_name(class_node)
        key = _match_name(language, cname)
        entries = [] if key in matched_classes else out_of_line_by_class.get(key, [])
        if entries:
            matched_classes.add(key)
        classes.append(
            _class_complexity(
                class_node, cname, entries, lmap, source, source_str,
                fc_by_node_id, code_lines, language,
            )
        )

    # A Pascal method whose class is not in this file (inherited from another
    # unit) has no members to measure, so it gets no synthetic class.
    unmatched = {} if language == "pascal" else out_of_line_by_class
    for cname, entries in sorted(
        unmatched.items(), key=lambda it: min(fc.start_line for _, fc in it[1])
    ):
        if cname not in matched_classes and entries:
            classes.append(_build_synthetic_class(cname, entries))
    return classes


def _field_readers(method_fcs: list[FunctionComplexity], refs: _MemberRefs) -> frozenset[str]:
    """Names of the methods whose references include a field, not a method."""
    methods = {fc.name for fc in method_fcs} | refs.call_targets
    return frozenset(
        fc.name
        for fc, members in zip(method_fcs, refs.per_method, strict=True)
        if members - methods
    )
