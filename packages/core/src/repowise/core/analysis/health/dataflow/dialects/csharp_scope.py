"""What a C# method holds that code outside it cannot name.

An anonymous type has no name to write in a parameter list or a return type,
and a local function can be called only inside the method declaring it, or
handed on as a delegate. Both are read from the method's own tree, which
decides an anonymous type by the shape of the initializer: LINQ that hands its
elements on keeps the type, ``Select`` takes its selector's. A call this does
not know on a source of anonymous values is taken to hand them on, so a doubt
refuses a helper.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from .base import node_text

if TYPE_CHECKING:
    from collections.abc import Iterator

    from tree_sitter import Node

_LAMBDA = "lambda_expression"
_LOCAL_FUNCTION = "local_function_statement"
_NESTED = frozenset({_LAMBDA, "anonymous_method_expression", _LOCAL_FUNCTION})
#: Wrappers whose value is one of their children's.
_TRANSPARENT = frozenset(
    {
        "parenthesized_expression",
        "await_expression",
        "postfix_unary_expression",  # ``x!``
        "implicit_array_creation_expression",
        "initializer_expression",
    }
)
# LINQ calls whose result is what their last argument, a selector, returns.
_SELECTS = frozenset({"Select", "SelectMany", "Aggregate"})
# The same over several sources: the selector's parameters follow them in order.
_PAIRS = frozenset({"Join", "GroupJoin", "Zip"})
# Calls keyed by their first selector, holding the source's elements unless a
# second selector replaces them.
_GROUPS = frozenset({"GroupBy", "ToDictionary", "ToLookup"})
# Types whose static methods take the values they hand on as first argument.
_STATIC_SOURCES = frozenset({"Enumerable", "Queryable", "Task", "ValueTask"})
# Calls whose result is no element of their source.
_MEASURES = frozenset(
    {
        "All", "Any", "Average", "Contains", "ContainsKey", "Count", "Equals", "GetHashCode",
        "IndexOf", "LongCount", "Max", "Min", "Remove", "SequenceEqual", "Sum", "ToString",
        "TryGetValue",
    }
)  # fmt: skip


class LocalFunctionUse(NamedTuple):
    """One use of a local function: its name, the line, the line declaring the
    function, and whether a ``Func`` / ``Action`` parameter could carry it."""

    name: str
    line: int
    declared_at: int
    delegable: bool


class AnonymousLocal(NamedTuple):
    """A local of an anonymous type and the lines of the block it lives in:
    another block can use the name for another variable."""

    name: str
    start_line: int
    end_line: int


def anonymous_locals(fn_node: Node) -> tuple[AnonymousLocal, ...]:
    """The ``var`` locals of *fn_node* whose type is anonymous or built on one
    (``List`` of it). A nested function's locals are its own."""
    found: list[tuple[str, Node]] = []
    for node in _walk(fn_node, skip=_NESTED):
        typ = node.child_by_field_name("type")
        if typ is None or typ.type != "implicit_type":
            continue
        for name, value in _bindings(node):
            at = name.start_byte
            names = {n for n, scope in found if scope.start_byte <= at < scope.end_byte}
            if _anonymous(value, names):
                found.append((node_text(name), _scope(node)))
    return tuple(
        AnonymousLocal(n, scope.start_point[0] + 1, scope.end_point[0] + 1) for n, scope in found
    )


def _scope(declaration: Node) -> Node:
    """The node a local of *declaration* lives in: its block, or the ``for``,
    ``foreach`` or ``using`` whose header declares it."""
    if declaration.type == "foreach_statement":
        return declaration
    scope = declaration.parent
    # The sections of a ``switch`` share one scope.
    while scope.type in ("local_declaration_statement", "switch_section"):
        scope = scope.parent
    return scope


def _bindings(node: Node) -> list[tuple[Node, Node]]:
    """Each name ``var`` declaration or ``foreach`` *node* binds, with the
    value it is taken from."""
    if node.type == "foreach_statement":
        pairs = [(node.child_by_field_name("left"), node.child_by_field_name("right"))]
    else:
        pairs = [
            (d.child_by_field_name("name"), d.named_children[-1])
            for d in node.named_children
            if d.type == "variable_declarator"
        ]
    return [(n, v) for n, v in pairs if n is not None and v is not None]


def local_function_uses(fn_node: Node) -> tuple[LocalFunctionUse, ...]:
    """Every name in *fn_node* that is one of its local functions', called or
    passed on, where that function is in scope."""
    declared: dict[str, list[Node]] = {}
    for fn in _walk(fn_node):
        if fn.type == _LOCAL_FUNCTION:
            declared.setdefault(node_text(fn.child_by_field_name("name")), []).append(fn)
    if not declared:
        return ()
    return tuple(
        LocalFunctionUse(
            node_text(node), node.start_point[0] + 1, fn.start_point[0] + 1, _delegable(fn)
        )
        for node in _walk(fn_node)
        if node.type == "identifier" and not _is_member(node)
        for fn in declared.get(node_text(node), ())
        if fn.parent.start_byte <= node.start_byte < fn.parent.end_byte
        and fn.child_by_field_name("name") != node
    )


def _delegable(fn: Node) -> bool:
    """Whether ``Func`` / ``Action`` can spell local function *fn*'s signature:
    neither holds a type parameter, a ``ref`` result, a ``ref`` / ``out`` /
    ``params`` modifier or an optional parameter."""
    params = fn.child_by_field_name("parameters")
    returns = fn.child_by_field_name("type")
    if fn.child_by_field_name("type_parameters") is not None or returns.type == "ref_type":
        return False
    return not any(
        c.type in ("modifier", "=", "params") for p in params.children for c in (p, *p.children)
    )


def _walk(root: Node, skip: frozenset[str] = frozenset()) -> Iterator[Node]:
    """*root* and every named node under it in source order, not entering a
    node below it of a *skip* kind."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(c for c in reversed(node.named_children) if c.type not in skip)


def _is_member(node: Node) -> bool:
    """Whether *node* names a member or a parameter, not a variable: the ``F``
    of ``x.F``, ``new { F = 1 }``, ``new T { F = 1 }`` and ``Call(F: 1)``."""
    parent = node.parent
    if parent.type in ("member_access_expression", "member_binding_expression", "argument"):
        return parent.child_by_field_name("name") == node
    follower = node.next_sibling
    if follower is None or follower.type != "=":
        return False
    return parent.type == "anonymous_object_creation_expression" or (
        parent.type == "assignment_expression" and parent.parent.type == "initializer_expression"
    )


def _anonymous(node: Node, names: set[str]) -> bool:
    """Whether the value of *node* has an anonymous type or one built on it,
    given the *names* already known to."""
    t = node.type
    if t == "anonymous_object_creation_expression":
        return True
    if t == "identifier":
        return node_text(node) in names
    if t in _TRANSPARENT:
        return any(_anonymous(c, names) for c in node.named_children)
    if t == "conditional_expression":  # ``a ? b : c``: the condition is not its value
        return any(_anonymous(c, names) for c in node.named_children[1:])
    if t == "element_access_expression":
        return _anonymous(node.named_children[0], names)
    if t == "query_expression":
        return _query(node, names)
    return t == "invocation_expression" and _call(node, names)


def _call(node: Node, names: set[str]) -> bool:
    """:func:`_anonymous` for a call ``source.Name(...)`` / ``source?.Name(...)``."""
    callee = node.child_by_field_name("function")
    if callee.type not in ("member_access_expression", "conditional_access_expression"):
        return False
    source, method = callee.named_children[0], callee.named_children[-1]
    if method.type == "member_binding_expression":
        method = method.named_children[-1]
    name = node_text(method).removesuffix("Async")
    if method.type == "generic_name" or name in _MEASURES:
        return False  # ``Cast<Row>()`` writes its type
    args = node.child_by_field_name("arguments")
    values = [a.named_children[-1] for a in args.named_children if a.named_children]
    lambdas = [v for v in values if v.type == _LAMBDA]
    sources = [v for v in values if v.type != _LAMBDA]
    if node_text(source) not in _STATIC_SOURCES:
        sources.insert(0, source)
    return _result(name, lambdas, [_anonymous(v, names) for v in sources] or [False], names)


def _result(name: str, lambdas: list[Node], holds: list[bool], names: set[str]) -> bool:
    """:func:`_call` for method *name*, by which of its sources hold an
    anonymous type (*holds*) and what its *lambdas* return."""
    if name in _PAIRS:
        return _selected(lambdas[-1], names, holds) if lambdas else any(holds)
    # A later argument can be keys (``ExceptBy``), not elements.
    held = holds[0]
    selected = [_selected(v, names, [held]) for v in lambdas]
    if name == "SelectMany" and len(lambdas) == 2:  # its second takes what the first returns
        return _selected(lambdas[1], names, [held, selected[0]])
    if name in _SELECTS:
        return selected[-1:] == [True]
    if name in _GROUPS:
        return any(selected) or (held and len(selected) < 2)
    return held


def _selected(selector: Node, names: set[str], held: list[bool]) -> bool:
    """Whether lambda *selector* returns an anonymous value. Its parameters are
    elements of sources that hold them or not (*held*, the last one repeated)."""
    params = selector.child_by_field_name("parameters")
    body = selector.child_by_field_name("body")
    if body is None:
        return False
    inner = set(names)
    for i, param in enumerate((params.named_children or [params]) if params is not None else ()):
        taken = {
            node_text(n) for n in _walk(param) if n.type in ("identifier", "implicit_parameter")
        }
        inner = inner | taken if held[min(i, len(held) - 1)] else inner - taken
    if body.type != "block":
        return _anonymous(body, inner)
    return any(
        _anonymous(value, inner)
        for st in _walk(body, skip=_NESTED)
        if st.type == "return_statement"
        for value in st.named_children
    )


def _query(node: Node, names: set[str]) -> bool:
    """:func:`_anonymous` for ``from x in xs ... select e``: each clause binds
    a range variable, and the last ``select`` or ``group`` gives the type."""
    scope, result = set(names), False
    for clause in node.named_children:
        parts = clause.named_children
        if clause.type in ("from_clause", "let_clause") and parts:
            # ``from Row x in xs`` writes the type of ``x``.
            held = clause.child_by_field_name("type") is None and _anonymous(parts[-1], scope)
            _bind(scope, clause.child_by_field_name("name") or parts[0], held)
        elif clause.type == "join_clause":
            typ = clause.child_by_field_name("type")
            name, source = [p for p in parts if p != typ][:2]
            held = typ is None and _anonymous(source, scope)
            _bind(scope, name, held)
            if parts[-1].type == "join_into_clause":
                _bind(scope, parts[-1].named_children[0], held)
        elif clause.type in ("select_clause", "group_clause"):
            result = any(_anonymous(p, scope) for p in parts)
        elif clause.type == "identifier":  # ``into g`` carries the result on
            _bind(scope, clause, result)
    return result


def _bind(scope: set[str], name: Node, held: bool) -> None:
    (scope.add if held else scope.discard)(node_text(name))
