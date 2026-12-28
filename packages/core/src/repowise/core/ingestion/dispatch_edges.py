"""Override dispatch: a base method and the implementations that answer for it.

A call written against a base type resolves to the base's method, and there the
graph stops. Nothing joins ``Handler.handle`` to the twelve classes that
implement it, so a traversal from the caller never reaches the code that runs,
and every implementation reads as called by nobody.

This pass runs once over the built graph and emits ``dispatches_to`` from a
base method to each same-named method declared by a type that inherits from it.
It is a post-pass rather than a resolution tier because it needs the heritage
edges to exist first, and it reads only the graph — no source text, no parse.

**Node-anchored.** Both the ancestor walk and the method lookup go through
symbol ids: parents come from the graph's own ``extends`` / ``implements``
edges, methods from ``has_method``. A name-keyed version would union the
parents of every same-named class in the repo, which is the error
``heritage_ancestors`` refuses in terms.

**What it deliberately cannot see.** ``has_method`` is emitted per file, so a
method declared away from its type — a C++ class whose bodies live in the
``.cc``, a C# partial class — is invisible here. That is a missed edge, never a
wrong one. Go is the exception: its type's methods are read from every file of
the type's package.

**Go and Rust.** A Go type names no interface, so its parent is a
``method_implements`` edge, and only one the satisfaction pass marked exact
(:data:`GO_METHOD_SET_HINT`): an interface whose whole method set the repo
spells out, answered with the same parameter and result counts. A Go
``extends`` edge counts only between interfaces: a struct embed promotes its
methods, and a same-named method of the outer type shadows rather than
overrides. A Rust method answers for a trait only when it is written inside
that trait's ``impl Trait for Type`` block (``explicit_interface``), never an
inherent method that shares its name.
"""

from __future__ import annotations

import posixpath
from collections import defaultdict
from collections.abc import Callable, Iterable
from functools import partial

import structlog

from .heritage_resolver import heritage_ancestors
from .lang_helpers import swift
from .lang_helpers.python import is_local
from .languages.go_interface_satisfaction import GO_METHOD_SET_HINT
from .symbol_identity import id_segment_name, symbol_id_arity
from .type_names import bare_type_name

log = structlog.get_logger(__name__)

# Languages whose dispatch edges passed a precision audit. A language absent
# here is mostly one that was never attempted — except C++, which was
# attempted and failed at 21/30: a qualified external parent binds to a
# same-named local type, so unrelated siblings land in one hierarchy, and a
# class-scoped boilerplate macro is extracted as a method every subtype
# "overrides".
DISPATCH_LANGUAGES: frozenset[str] = frozenset(
    {"java", "csharp", "kotlin", "swift", "python", "pascal", "go", "rust", "gdscript"}
)

_HERITAGE_EDGE_TYPES = frozenset({"extends", "implements"})

# Ancestors within four hops: ``heritage_ancestors`` bounds expansion, not
# reach, so 3 reaches 4. Same depth the resolver's inherited tier uses.
_MAX_EXPAND_DEPTH = 3
# Past any chain of interfaces written by hand; the walk visits each one once.
_WHOLE_CHAIN = 100

# A base method answered by more implementations than this is a dispatch point
# too broad to say anything useful about — every implementation would gain an
# incoming edge from it and the base would gain the out-degree of a hub it is
# not. Refused whole rather than truncated, so the cap cannot be mistaken for
# a complete answer. Classes local to a Python function do not count: only that
# function can name them, so they never cost the base its other implementations.
_MAX_IMPLEMENTATIONS = 50

# Name-matched, no signature compared, so the relation is a possible dispatch
# target rather than a proven override. Sits at the confidence the resolver
# gives its own "the pair exists somewhere in the repo" tier.
_DISPATCH_CONFIDENCE = 0.75

# A constructor is never dispatched to: calling the base's runs the base's.
# Python spells it; the C family names it after the class, which is the same
# rule `_rivals_a_class_method` encodes in the resolver.
_CONSTRUCTOR_NAMES = frozenset({"__init__", "__new__", "constructor"})
# GDScript's own spelling, an ordinary private name anywhere else.
_GDSCRIPT_CONSTRUCTOR = "_init"

# Languages where `private` is enforced and therefore excludes a member from
# dispatch entirely: a private base is not virtual and a private member of a
# subtype overrides nothing. Python and TypeScript are absent because their
# `_name` / `private` are conventions the runtime does not enforce. Found by
# the C# precision audit, where four of six wrong edges were a `private` test
# helper that happened to share a name with a `virtual` base.
_PRIVATE_IS_NOT_DISPATCHED = frozenset({"java", "csharp", "kotlin", "swift", "cpp", "pascal"})


_CSHARP_OVERRIDABLE = frozenset({"virtual", "abstract", "override"})
_JAVA_NOT_OVERRIDABLE = frozenset({"final", "static"})


def _methods_by_name(graph, type_id: str) -> dict[str, list[str]]:
    """``{method name: [symbol ids]}`` for one type node, dispatchable only.

    A list, not a symbol: a class declaring two same-named methods is an
    overload group, and keying by name alone would keep one of them
    arbitrarily.
    """
    out: dict[str, list[str]] = defaultdict(list)
    for _, member, data in graph.out_edges(type_id, data=True):
        if data.get("edge_type") != "has_method":
            continue
        node = graph.nodes[member]
        name = node.get("name")
        if not name:
            continue
        if (
            node.get("visibility") == "private"
            and node.get("language") in _PRIVATE_IS_NOT_DISPATCHED
        ):
            continue
        out[name].append(member)
    return out


def _is_parent_edge(graph, child: str, parent: str, data: dict) -> bool:
    """Whether *child* -> *parent* is a relation a call through *parent* dispatches over."""
    edge_type = data.get("edge_type")
    if graph.nodes[child].get("language") != "go":
        return edge_type in _HERITAGE_EDGE_TYPES
    if edge_type == "method_implements":
        return (
            data.get("hint_source") == GO_METHOD_SET_HINT
            and graph.nodes[parent].get("kind") == "interface"
        )
    return (
        edge_type == "extends"
        and graph.nodes[child].get("kind") == "interface"
        and graph.nodes[parent].get("kind") == "interface"
    )


def _go_package_methods(graph) -> dict[tuple[str, str, bool], dict[str, list[str]]]:
    """``{(package dir, receiver type, in tests): {method name: [symbol ids]}}`` for Go.

    A Go method may sit in any file of its type's package, and ``has_method``
    only joins the ones in the type's own file. A name holds several ids when
    build-constrained files each declare it; each is a target. Test files are
    kept apart: ``package p_test`` shares p's directory, and the satisfaction
    pass certified the type against the methods of its own side only.
    """
    out: dict[tuple[str, str, bool], dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for node_id, node in graph.nodes(data=True):
        if node.get("language") != "go" or node.get("kind") != "method":
            continue
        owner, name, path = node.get("parent_name"), node.get("name"), node.get("file_path")
        if owner and name and path:
            out[(posixpath.dirname(path), owner, path.endswith("_test.go"))][name].append(node_id)
    return out


def _answers_for(graph, impl: str, ancestor: str) -> bool:
    """False for a Rust method written outside *ancestor*'s ``impl`` block.

    The trait is compared by bare name: a type implementing two different
    traits that share a name (``a::Store``, ``b::Store``) would have each
    method answer for both. Deliberate ceiling; the written path could be
    resolved through the file's ``use`` items if that ever shows up.
    """
    node = graph.nodes[impl]
    if node.get("language") != "rust":
        return True
    written = node.get("explicit_interface")
    return bool(written) and bare_type_name(written) == graph.nodes[ancestor].get("name")


def is_constructor(name: str, type_id: str, language: str | None) -> bool:
    if language == "gdscript" and name == _GDSCRIPT_CONSTRUCTOR:
        return True
    if language == "swift" and name == "init":
        return True
    return name in _CONSTRUCTOR_NAMES or name == id_segment_name(type_id.rpartition("::")[2])


def _same_overload(base: str, impl: str) -> bool:
    """False only when both are overload members of different arities.

    Parameter types are not compared: a generic base's ``T`` erases apart from
    the ``String`` its implementation writes.
    """
    base_arity = symbol_id_arity(base)
    impl_arity = symbol_id_arity(impl)
    return base_arity is None or impl_arity is None or base_arity == impl_arity


def _same_labels(base: dict, impl: dict) -> bool:
    """Whether two Swift methods of one name share their argument labels, which are part of it."""
    if impl.get("language") != "swift":
        return True
    listed = [swift.parameters(node.get("signature") or "") for node in (base, impl)]
    first, second = ([p.label for p in one] if one is not None else None for one in listed)
    return first is None or second is None or first == second


def _listed_interfaces(graph, type_id: str, parents_of: Callable[[str], Iterable[str]]) -> set[str]:
    """The interfaces a C# *type_id* is declared with, and all those they extend.

    Followed to the end: a base class can bring one within
    :data:`_MAX_EXPAND_DEPTH` that the type itself lists through a longer chain.
    """
    if graph.nodes[type_id].get("language") != "csharp":
        return set()

    def interfaces(of: str) -> list[str]:
        return [p for p in parents_of(of) if graph.nodes[p].get("kind") == "interface"]

    return heritage_ancestors(type_id, interfaces, max_expand_depth=_WHOLE_CHAIN)


def _is_override(base: dict, impl: dict, owner: dict, lists_owner: bool) -> bool:
    """Whether the language lets *impl* answer a call of *base*, a member of *owner*.

    A C# class says it on both methods. A C# interface member is answered by the
    type that lists the interface and by an ``override`` below it, unless the
    member is ``sealed`` or a plain ``static`` one. A Java method is, unless it is
    ``final`` or ``static``. Another namesake only hides the base.

    Ceiling: ``new virtual`` starts a slot of its own, and an ``override`` of it
    is still taken for one of the slot it hides.
    """
    modifiers = frozenset(base.get("modifiers") or ())
    language = base.get("language")
    if language == "java":
        return modifiers.isdisjoint(_JAVA_NOT_OVERRIDABLE)
    if language != "csharp":
        return True
    says_so = not modifiers.isdisjoint(_CSHARP_OVERRIDABLE)
    overrides = "override" in (impl.get("modifiers") or ())
    if owner.get("kind") != "interface":
        return says_so and overrides
    if "sealed" in modifiers or ("static" in modifiers and not says_so):
        return False
    return overrides or lists_owner


def _may_run(graph, base: str, impl: str, ancestor: str, listed: set[str]) -> bool:
    """Whether a call of *base*, a method of *ancestor*, may run its namesake *impl*.

    *listed* are the :func:`_listed_interfaces` of the type of *impl*.
    """
    node = graph.nodes[impl]
    return (
        impl != base
        and _is_override(graph.nodes[base], node, graph.nodes[ancestor], ancestor in listed)
        and not is_constructor(node["name"], ancestor, node.get("language"))
        and not (node["name"] == "deinit" and node.get("language") == "swift")
        and _same_overload(base, impl)
        and _same_labels(graph.nodes[base], node)
        and _answers_for(graph, impl, ancestor)
    )


def overridden_members(graph, member: str) -> list[str]:
    """The base methods a call of which may run *member*, however many others answer too.

    An edge says so for most. A base with more implementations than
    :data:`_MAX_IMPLEMENTATIONS` has none, and a reader that takes a missing edge for
    "called by nobody" has to ask here. Not for Go, whose methods can sit in another
    file than their type.
    """
    node = graph.nodes[member]
    if node.get("language") not in DISPATCH_LANGUAGES - {"go"}:
        return []
    name = node.get("name")
    found: list[str] = []
    for owner, _, data in graph.in_edges(member, data=True):
        if data.get("edge_type") != "has_method":
            continue
        if member not in _methods_by_name(graph, owner).get(name, ()):
            continue
        parents_of = partial(_parents_of, graph)
        ancestors = heritage_ancestors(owner, parents_of, max_expand_depth=_MAX_EXPAND_DEPTH)
        listed = _listed_interfaces(graph, owner, parents_of)
        for ancestor in sorted(ancestors - {owner}):
            bases = _methods_by_name(graph, ancestor).get(name, ())
            found += [base for base in bases if _may_run(graph, base, member, ancestor, listed)]
    return found


def _parents_of(graph, type_id: str) -> list[str]:
    return sorted(
        parent
        for _, parent, data in graph.out_edges(type_id, data=True)
        if graph.nodes[parent].get("node_type") == "symbol"
        and _is_parent_edge(graph, type_id, parent, data)
    )


def _within_cap(graph, impls: set[str], cap: int) -> set[str]:
    """*impls*, those left without the classes local to a function, or none over *cap*."""
    if len(impls) > cap:
        impls = {impl for impl in impls if not is_local(graph.nodes[impl])}
    return impls if len(impls) <= cap else set()


def resolve_override_dispatch(
    graph,
    *,
    languages: frozenset[str] = DISPATCH_LANGUAGES,
    max_implementations: int = _MAX_IMPLEMENTATIONS,
) -> int:
    """Emit ``dispatches_to`` edges. Returns the number added."""
    parents: dict[str, set[str]] = defaultdict(set)
    for child, parent, data in graph.edges(data=True):
        if (
            graph.nodes[child].get("node_type") == "symbol"
            and graph.nodes[parent].get("node_type") == "symbol"
            and _is_parent_edge(graph, child, parent, data)
        ):
            parents[child].add(parent)

    methods: dict[str, dict[str, list[str]]] = {}
    go_methods: dict[tuple[str, str, bool], dict[str, list[str]]] | None = None

    def methods_of(type_id: str) -> dict[str, list[str]]:
        nonlocal go_methods
        got = methods.get(type_id)
        if got is None:
            node = graph.nodes[type_id]
            if node.get("language") == "go" and node.get("kind") != "interface":
                if go_methods is None:
                    go_methods = _go_package_methods(graph)
                path = node.get("file_path") or ""
                key = (posixpath.dirname(path), node.get("name"), path.endswith("_test.go"))
                got = go_methods.get(key) or {}
            else:
                got = _methods_by_name(graph, type_id)
            methods[type_id] = got
        return got

    # base method id -> the implementations that could answer for it
    candidates: dict[str, set[str]] = defaultdict(set)
    for child in sorted(parents):
        node = graph.nodes[child]
        if node.get("language") not in languages:
            continue
        if node.get("language") == "go" and node.get("kind") == "interface":
            # An interface's own methods implement nothing: it is an ancestor only.
            continue
        child_methods = methods_of(child)
        if not child_methods:
            continue
        listed = _listed_interfaces(graph, child, lambda t: sorted(parents.get(t, ())))
        # Sorted, because the walk stops expanding an anchor after its first
        # visit: which branch reaches it first decides how much of its own
        # chain is expanded, and a set's order is not stable across processes.
        for ancestor in heritage_ancestors(
            child, lambda t: sorted(parents.get(t, ())), max_expand_depth=_MAX_EXPAND_DEPTH
        ):
            if ancestor == child:
                continue
            for name, bases in methods_of(ancestor).items():
                impls = child_methods.get(name)
                if impls is None:
                    continue
                for base in bases:
                    candidates[base].update(
                        impl for impl in impls if _may_run(graph, base, impl, ancestor, listed)
                    )

    added = 0
    refused = 0
    for base in sorted(candidates):
        impls = _within_cap(graph, candidates[base], max_implementations)
        if not impls:
            refused += bool(candidates[base])
            continue
        for impl in sorted(impls):
            if graph.has_edge(base, impl):
                continue
            graph.add_edge(
                base,
                impl,
                edge_type="dispatches_to",
                confidence=_DISPATCH_CONFIDENCE,
            )
            added += 1

    log.info("dispatch_edges", added=added, bases=len(candidates), over_cap=refused)
    return added
