"""Elixir's call-shaped syntax, read off tree-sitter-elixir nodes.

``defmodule``, ``def``, ``case``, ``if``, ``test "..."`` and an ordinary call
are all one ``call`` node, told apart only by the text of its ``target``
identifier. The ``LanguageNodeMap`` gates the shared node type into each role
with target-text sets (``languages.py``); this module is the other half: what
a definition's name, parameters and body look like once the role is known.

Pure functions over nodes, so ``languages.py`` can name them in the map and
every other walker module can import them without a cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tree_sitter import Node

#: Attributes whose string is documentation, the Elixir docstring.
DOC_ATTRIBUTES = frozenset({"doc", "moduledoc", "typedoc"})
#: Heads of an operator definition: ``def a + b`` and ``def not value``.
OPERATOR_HEADS = frozenset({"binary_operator", "unary_operator"})
#: Calls that open a module, the scope a definition's name is local to.
MODULE_TARGETS = frozenset({"defmodule", "defprotocol", "defimpl"})


def _text(node: Node) -> str:
    return (node.text or b"").decode("utf-8", errors="replace")


def call_target_text(node: Node) -> str | None:
    """The callee text of a ``call`` whose target is a plain identifier.

    ``None`` for a remote call (``Foo.bar``, a ``dot`` target), a ``do``
    keyword or any other shape, so a text set never matches what it cannot
    name.
    """
    target = node.child_by_field_name("target")
    if target is None or target.type != "identifier" or target.text is None:
        return None
    return _text(target)


def arguments(node: Node) -> Node | None:
    """The ``arguments`` child of a ``call``, or ``None``."""
    return next((c for c in node.children if c.type == "arguments"), None)


def has_body(node: Node) -> bool:
    """A ``def``/``test`` call that carries its body.

    ``do ... end`` is a ``do_block`` child and ``do: expr`` a keyword pair in
    the arguments. Without either the call is a signature only: a protocol's
    ``def encode(value)``, a clause head that fixes defaults, or a plain call
    to a function that happens to be named ``test``.
    """
    if any(c.type == "do_block" for c in node.children):
        return True
    args = arguments(node)
    if args is None:
        return False
    for kw in (c for c in args.children if c.type == "keywords"):
        for pair in kw.children:
            key = pair.child_by_field_name("key")
            if key is not None and _text(key).strip() == "do:":
                return True
    return False


def definition_head(node: Node) -> Node | None:
    """What a ``def``/``defp``/``defmacro``/``test`` call defines.

    The first argument that is not the keyword list: the nested call ``f(a,
    b)``, a bare identifier (``def f``), an operator definition (``def a + b``)
    or, for ExUnit, the test's name string. A guarded head ``f(x) when g(x)``
    is a ``when`` operator whose left side is the head.
    """
    args = arguments(node)
    if args is None:
        return None
    head = next((c for c in args.children if c.is_named and c.type != "keywords"), None)
    while head is not None and head.type == "binary_operator" and _operator(head) == "when":
        head = head.child_by_field_name("left")
    return head


def _operator(node: Node) -> str:
    op = node.child_by_field_name("operator")
    return _text(op).strip() if op is not None else ""


def definition_name(node: Node) -> str | None:
    """The name of a ``def``-family or ``test`` call.

    ``f`` for ``def f(a)`` and ``def f``, the operator for ``def a + b`` or
    ``def not a`` and,
    for an ExUnit test, ``test "adds"`` -- or ``test "math adds"`` inside
    ``describe "math"``, the full name the runner reports and the one that
    keeps same-named tests of different groups apart. ``None`` when the name
    is computed (``def unquote(name)(x)``).
    """
    head = definition_head(node)
    if head is None:
        return None
    if head.type == "call":
        return call_target_text(head)
    if head.type == "identifier":
        return _text(head)
    if head.type in OPERATOR_HEADS:
        return _operator(head) or None
    if head.type in ("string", "charlist"):
        label = _literal(head)
        group = _describe_label(node)
        return f'{call_target_text(node)} "{group + " " if group else ""}{label}"'
    return None


def _literal(node: Node) -> str:
    """A string's text without its quotes."""
    return _text(node).strip().strip("\"'").strip()


def _describe_label(node: Node) -> str | None:
    """The ``describe "..."`` string a test sits in, within its own module."""
    scope = node.parent
    while scope is not None:
        if scope.type == "call":
            target = call_target_text(scope)
            if target == "describe":
                head = definition_head(scope)
                return _literal(head) if head is not None and head.type == "string" else None
            if target in MODULE_TARGETS:
                return None
        scope = scope.parent
    return None


def parameter_holder(node: Node) -> Node | None:
    """The node whose named children are the definition's parameters.

    The head call's ``arguments`` for ``def f(a, b)``; the operator node for
    ``def a + b``; ``None`` for a bare head (``def f``) and for ``test "x"``
    (a test's second argument is its context, not a signature).
    """
    head = definition_head(node)
    if head is None:
        return None
    if head.type == "call":
        return arguments(head)
    if head.type in OPERATOR_HEADS:
        return head
    return None


def condition_nodes(node: Node) -> list[Node]:
    """The condition operands of an ``if``/``unless``/``with``/``for`` call.

    Everything in the arguments but the ``do:``/``else:`` keyword list; the
    ``do_block`` is the body, not the condition.
    """
    args = arguments(node)
    if args is None:
        return []
    return [c for c in args.children if c.is_named and c.type != "keywords"]


def _is_step(node: Node, operator: str) -> bool:
    return node.type == "binary_operator" and _operator(node) == operator


def inline_decisions(node: Node) -> int:
    """Decision points in a ``with``/``for`` head beyond the construct's own.

    A ``with`` step ``pattern <- expr`` that fails to match leaves for the
    ``else``, so each refutable step is a decision; the construct already
    counts one, so the rest add one each. A bare variable (``x <- f()``)
    always matches and a ``x = f()`` binding never branches. In a ``for``,
    every operand that is not a generator (``x <- xs``, ``<<c <- bin>>``) or
    a binding is a filter, one decision each.
    """
    target = call_target_text(node)
    operands = condition_nodes(node)
    if target == "with":
        steps = 0
        for operand in operands:
            if _is_step(operand, "<-"):
                left = operand.child_by_field_name("left")
                steps += left is not None and left.type != "identifier"
        return max(steps - 1, 0)
    if target == "for":
        return sum(
            1
            for operand in operands
            if not (
                _is_step(operand, "<-") or _is_step(operand, "=") or operand.type == "bitstring"
            )
        )
    return 0


def module_name(node: Node) -> str | None:
    """The name of a ``defmodule``/``defprotocol``/``defimpl`` call.

    The dotted alias in its first argument. A ``defimpl`` is named for the
    module the compiler generates, ``Proto.Type`` -- the name the symbol
    extractor gives it, so a finding on the row finds its symbol. A file holds
    one per type, and they would otherwise all carry the protocol's name. The
    ``for:``-less form, legal only inside a module, is for that module.
    """
    args = arguments(node)
    first = next((c for c in (args.children if args else []) if c.is_named), None)
    if first is None or first.text is None:
        return None
    name = _text(first)
    if call_target_text(node) != "defimpl":
        return name
    for_type = _keyword_value(args, "for:") or _enclosing_module_name(node)
    return f"{name}.{for_type}" if for_type else name


def _keyword_value(args: Node | None, key_text: str) -> str | None:
    """The value text of the first ``key_text`` pair in *args*' keyword list."""
    for kw in (c for c in (args.children if args else []) if c.type == "keywords"):
        for pair in kw.children:
            key = pair.child_by_field_name("key")
            value = pair.child_by_field_name("value")
            if key is not None and value is not None and _text(key).strip() == key_text:
                return _text(value).strip() or None
    return None


def _enclosing_module_name(node: Node) -> str | None:
    """The alias of the nearest enclosing ``defmodule`` / ``defprotocol``."""
    scope = node.parent
    while scope is not None:
        if scope.type == "call" and call_target_text(scope) in ("defmodule", "defprotocol"):
            args = arguments(scope)
            first = next((c for c in (args.children if args else []) if c.is_named), None)
            return _text(first).strip() if first is not None and first.type == "alias" else None
        scope = scope.parent
    return None


def is_doc_attribute(node: Node) -> bool:
    """``@doc``, ``@moduledoc`` and ``@typedoc``: documentation.

    The Elixir counterpart of a Python docstring, kept out of NLOC the same
    way.
    """
    if node.type != "unary_operator" or _operator(node) != "@":
        return False
    operand = node.child_by_field_name("operand")
    return (
        operand is not None
        and operand.type == "call"
        and call_target_text(operand) in DOC_ATTRIBUTES
    )


def is_catch_all_condition(arm: Node) -> bool:
    """A ``cond`` arm that always matches: ``true -> ...`` (or ``:else``).

    It is the ``else`` of the chain, not a decision.
    """
    left = arm.child_by_field_name("left")
    if left is None:
        return False
    return _text(left).strip() in ("true", ":else", ":otherwise")


def is_cond(node: Node) -> bool:
    """A ``cond do`` call: an ``if`` / ``else if`` chain, not a dispatch on a value."""
    return node.type == "call" and call_target_text(node) == "cond"
