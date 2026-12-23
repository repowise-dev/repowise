"""Same-file symbol-reference extraction for Python.

The dead-code analyzer's unused-export pass treats a public symbol as live
when something imports it (cross-file ``imports`` edge naming it) or a
``calls`` / ``type_use`` / heritage edge lands on it. Neither signal fires
for a top-level function or class that is only *referenced within its own
module* in a non-call position:

* passed as a first-class callable argument to a higher-order helper
  (``_score_dimension(results, maintainability_weight, ...)`` — the
  function is never invoked by name, so no ``calls`` edge exists);
* used as a default value, named in a decorator expression, or stored as a
  dict/list value;
* used purely as a **type annotation** — the canonical case being a
  Pydantic ``BaseModel`` used only as a FastAPI request-body parameter
  type, which FastAPI instantiates at runtime (no constructor call lands in
  user code).

Python can only reach a name from another module through an ``import``, so
a *cross-file* reference almost always carries the name on an ``imports``
edge and is handled — the one residual cross-file gap is a namespace import
(``import mymod``) used only as a qualified annotation (``x: mymod.Thing``),
where the edge names ``mymod`` rather than ``Thing``; that is out of scope
here. The dominant blind spot, and the one this module closes, is
*same-file* usage. This module computes, per Python file, the set of
top-level symbol names that are referenced elsewhere in the same file,
which the analyzer stamps on the file node (``local_refs``) and consults to
rescue them.

A symbol's *own body* does not count as a use — otherwise a function that
is dead from the rest of the codebase would rescue itself through its own
recursive call. Mutual recursion between two otherwise-dead top-level
symbols is a known residual gap (each rescues the other); resolving it
would need strongly-connected-component analysis and is deliberately not
done — under-reporting a dead recursive cluster is the safe error for a
dead-code tool, where the failure to avoid is a confident *false positive*.

We use the stdlib :mod:`ast` rather than enumerating tree-sitter capture
patterns: the host language is Python, ``ast`` already backs the
Django/pytest dynamic hints, and it distinguishes ``Load`` from ``Store``
context and walks annotation subtrees — including quoted forward-reference
annotations — reliably.
"""

from __future__ import annotations

import ast
from bisect import bisect_right
from collections.abc import Collection, Iterator
from collections.abc import Set as AbstractSet
from typing import NamedTuple

from repowise.core.pyparse import parse_python

__all__ = [
    "LocalDefinition",
    "extract_python_local_refs",
    "local_ref_key",
    "local_refs_from_tree",
    "parse_python_module",
]


def extract_python_local_refs(
    source: str,
    defined_names: frozenset[str] | set[str],
    nested_classes: AbstractSet[tuple[str, str]] = frozenset(),
) -> frozenset[str]:
    """Return the subset of *defined_names* referenced elsewhere in *source*.

    A name counts as referenced when it appears in any ``Load`` position
    (call argument, default value, decorator expression, collection value,
    assignment RHS, type annotation, …) anywhere in the module — including
    inside a quoted/postponed forward-reference annotation such as
    ``Optional["Foo"]``.

    *defined_names* should be the file's top-level symbol names (methods
    excluded — they are reached through their class, never imported by
    name). Restricting to defined names keeps the result a small rescue set
    and bounds the walk's bookkeeping.

    *nested_classes* holds the ``(outer, inner)`` pairs of classes declared in
    another class's body. Each one the module reaches is returned as
    ``"outer.inner"`` (see ``_nested_class_refs``).

    Returns an empty set when there are no candidate names or the source is
    not parseable as Python 3 (Python 2 source, syntax tree-sitter
    tolerated but ``ast`` rejects, etc.) — a missed rescue simply falls
    back to the analyzer's prior behaviour, never a false negative on a
    genuinely-dead symbol elsewhere.
    """
    tree = parse_python_module(source) if defined_names else None
    if tree is None:
        return frozenset()
    return local_refs_from_tree(tree, defined_names, nested_classes)


def parse_python_module(source: str) -> ast.Module | None:
    """*source* as an ``ast`` module, or ``None`` when Python 3 cannot parse it."""
    try:
        return parse_python(source)
    except (SyntaxError, ValueError):
        return None


class LocalDefinition(NamedTuple):
    """A function or class that a function defines."""

    #: How the result names it (:func:`local_ref_key`).
    key: str
    name: str
    lines: tuple[int, int]
    #: The outermost function around it, the only code that can name it.
    scope: tuple[int, int]


def local_ref_key(owner: str | None, name: str) -> str:
    """How a file's local refs name what the function *owner* defines as *name*."""
    return f"{owner}::{name}"


def local_refs_from_tree(
    tree: ast.Module,
    defined_names: frozenset[str] | set[str],
    nested_classes: AbstractSet[tuple[str, str]] = frozenset(),
    local_definitions: Collection[LocalDefinition] = (),
) -> frozenset[str]:
    """:func:`extract_python_local_refs` over a tree the caller already parsed, with the
    key of each of *local_definitions* the code around it reads."""
    if not defined_names:
        return frozenset()
    referenced: set[str] = set()
    # Walk each top-level statement separately so a definition can be told
    # apart from its own body: the name a top-level ``def``/``class`` binds
    # (``owner``) is excluded while walking that statement's subtree, so a
    # recursive self-call is not mistaken for an external use.
    for stmt in tree.body:
        owner = _bound_name(stmt)
        _collect_refs(stmt, defined_names, owner, referenced)
    if nested_classes:
        referenced |= _nested_class_refs(tree, nested_classes)
    if local_definitions:
        referenced |= _local_definition_refs(tree, local_definitions)

    return frozenset(referenced)


def _bound_name(stmt: ast.stmt) -> str | None:
    """Return the symbol name a top-level def/class/type alias binds, else ``None``."""
    if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return stmt.name
    type_alias_cls = getattr(ast, "TypeAlias", None)
    if type_alias_cls is not None and isinstance(stmt, type_alias_cls):
        name_node = getattr(stmt, "name", None)
        if isinstance(name_node, ast.Name):
            return name_node.id
    if (
        isinstance(stmt, ast.AnnAssign)
        and _is_type_alias_annotation(stmt.annotation)
        and isinstance(stmt.target, ast.Name)
    ):
        return stmt.target.id
    return None


def _collect_refs(
    node: ast.AST,
    defined_names: frozenset[str] | set[str],
    owner: str | None,
    out: set[str],
) -> None:
    """Record defined-name references inside *node*, excluding ``owner`` itself."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name):
            # ``Store``/``Del`` Names are (re)definitions, not uses; only a
            # ``Load`` of a defined name (other than the enclosing symbol's
            # own name) is evidence the symbol is consumed elsewhere.
            if (
                isinstance(sub.ctx, ast.Load)
                and sub.id != owner
                and sub.id in defined_names
            ):
                out.add(sub.id)
            continue

        # Quoted / postponed forward-reference annotations are string
        # constants in the AST; their inner names are invisible to the
        # ``Name`` walk above. Re-parse each annotation's string literals
        # and collect any defined name they reference.
        for expr in _type_expressions_of(sub):
            _collect_forward_refs(expr, defined_names, owner, out)


def _annotation_of(node: ast.AST) -> ast.expr | None:
    """Return the annotation expression carried by *node*, if any."""
    exprs = _type_expressions_of(node)
    return exprs[0] if exprs else None


def _is_type_alias_annotation(expr: ast.expr) -> bool:
    """Whether *expr* represents typing.TypeAlias or TypeAlias."""
    if isinstance(expr, ast.Name):
        return expr.id == "TypeAlias"
    if isinstance(expr, ast.Attribute):
        return expr.attr == "TypeAlias"
    return False


def _type_expressions_of(node: ast.AST) -> list[ast.expr]:
    """Return type or annotation expressions carried by *node*."""
    type_alias_cls = getattr(ast, "TypeAlias", None)
    if type_alias_cls is not None and isinstance(node, type_alias_cls):
        val = getattr(node, "value", None)
        return [val] if isinstance(val, ast.expr) else []
    if isinstance(node, ast.AnnAssign):
        exprs: list[ast.expr] = [node.annotation]
        if node.value is not None and _is_type_alias_annotation(node.annotation):
            exprs.append(node.value)
        return exprs
    if isinstance(node, ast.arg):
        return [node.annotation] if node.annotation else []
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return [node.returns] if node.returns else []
    if isinstance(node, ast.ClassDef):
        return [b for b in node.bases if isinstance(b, ast.expr)]
    return []


def _collect_forward_refs(
    annotation: ast.expr,
    defined_names: frozenset[str] | set[str],
    owner: str | None,
    out: set[str],
) -> None:
    """Parse quoted forward refs inside *annotation* and record defined names.

    Handles a quoted forward ref anywhere in the annotation —
    ``"Foo"``, ``Optional["Foo"]``, ``dict[str, "Bar"]`` — by re-parsing
    each string-constant leaf as a type expression. ``owner`` is excluded so
    a self-referential annotation (``class Node: next: "Node"``) does not
    rescue an otherwise-dead class.
    """
    for ref, _ in _forward_ref_nodes(annotation):
        if isinstance(ref, ast.Name) and ref.id != owner and ref.id in defined_names:
            out.add(ref.id)


def _non_type_string_nodes(expr: ast.expr) -> set[int]:
    """Return ids of string Constant nodes that represent values, not types."""
    ignored: set[int] = set()
    for node in ast.walk(expr):
        if isinstance(node, ast.Subscript):
            val = node.value
            name = val.id if isinstance(val, ast.Name) else getattr(val, "attr", None)
            if name == "Literal":
                for sub in ast.walk(node.slice):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        ignored.add(id(sub))
        elif isinstance(node, ast.Call):
            for arg in node.args:
                for sub in ast.walk(arg):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        ignored.add(id(sub))
            for kw in node.keywords:
                for sub in ast.walk(kw.value):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                        ignored.add(id(sub))
    return ignored


def _forward_ref_nodes(annotation: ast.expr) -> Iterator[tuple[ast.AST, int]]:
    """Each node of each quoted forward ref in *annotation*, with the quote's line."""
    ignored = _non_type_string_nodes(annotation)
    for sub in ast.walk(annotation):
        if not (isinstance(sub, ast.Constant) and isinstance(sub.value, str)):
            continue
        if id(sub) in ignored:
            continue
        try:
            inner = parse_python(sub.value, mode="eval")
        except (SyntaxError, ValueError):
            continue
        for ref in ast.walk(inner):
            yield ref, sub.lineno


def _nested_class_refs(tree: ast.Module, nested: AbstractSet[tuple[str, str]]) -> set[str]:
    """``"Outer.Inner"`` for each nested class the module uses outside its own body.

    A use is ``Outer.Inner`` (or ``pkg.Outer.Inner``) anywhere in the module,
    or ``Inner`` / ``self.Inner`` / ``cls.Inner`` inside ``Outer``, in code or
    in a quoted annotation. Another module's ``Outer.Inner`` carries only
    ``Outer`` on its import edge and is not seen here; that ceiling would need
    attribute chains on import edges.
    """
    spans = [
        (outer.name, inner.name, _lines(outer), _lines(inner))
        for outer in ast.walk(tree)
        if isinstance(outer, ast.ClassDef)
        for inner in outer.body
        if isinstance(inner, ast.ClassDef) and (outer.name, inner.name) in nested
    ]
    found: set[str] = set()
    for ref, line in _loaded_refs(tree):
        found.update(
            f"{outer}.{inner}"
            for outer, inner, outer_lines, inner_lines in spans
            if not _within(line, inner_lines)
            and _names_nested(ref, outer, inner, _within(line, outer_lines))
        )
    return found


def _local_definition_refs(
    tree: ast.Module, definitions: Collection[LocalDefinition]
) -> set[str]:
    """The keys of *definitions* that are read outside their own bodies.

    Names are not told apart by scope, so a namesake in the same outermost function
    counts as a use: the error that keeps code.
    """
    named: dict[tuple[int, str], list[LocalDefinition]] = {}
    for definition in definitions:
        named.setdefault((definition.scope[0], definition.name), []).append(definition)
    # Outermost functions do not overlap, so a line is in the last one opened before it.
    starts = sorted({definition.scope[0] for definition in definitions})
    found: set[str] = set()
    for ref, line in _loaded_refs(tree):
        name = ref.id if isinstance(ref, ast.Name) else getattr(ref, "attr", "")
        at = bisect_right(starts, line)
        near = named.get((starts[at - 1], name), ()) if at else ()
        held = [d for d in near if _within(line, d.scope)]
        if any(_within(line, d.lines) for d in held):
            continue  # inside the definition itself, or inside one it replaces
        found.update(d.key for d in held)
    return found


def _lines(node: ast.stmt) -> tuple[int, int]:
    return node.lineno, node.end_lineno or node.lineno


def _within(line: int, lines: tuple[int, int]) -> bool:
    return lines[0] <= line <= lines[1]


def _loaded_refs(tree: ast.Module) -> Iterator[tuple[ast.AST, int]]:
    """Each loaded name or attribute with its line, quoted annotations included."""
    for sub in ast.walk(tree):
        if isinstance(sub, (ast.Name, ast.Attribute)) and isinstance(sub.ctx, ast.Load):
            yield sub, sub.lineno
        for expr in _type_expressions_of(sub):
            yield from _forward_ref_nodes(expr)


def _names_nested(ref: ast.AST, outer: str, inner: str, in_outer: bool) -> bool:
    """Whether *ref* names the class *inner* nested in *outer*."""
    if isinstance(ref, ast.Name):
        return in_outer and ref.id == inner
    if not isinstance(ref, ast.Attribute) or ref.attr != inner:
        return False
    head = ref.value
    head_name = head.id if isinstance(head, ast.Name) else getattr(head, "attr", None)
    return head_name == outer or (in_outer and head_name in ("self", "cls"))
