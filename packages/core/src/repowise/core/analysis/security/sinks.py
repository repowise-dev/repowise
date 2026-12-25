"""Risky calls read from the syntax tree: built SQL, shell commands, deserialization, TLS.

One engine for every language in :data:`.sink_specs.SINK_SPECS`. Each rule
reports only what the file itself shows: a string put together from a value that
is not a constant, a reader of untyped objects, a check that accepts every peer.
A value whose origin the file does not show is left alone.

Ceiling: SQL grown in a ``StringBuilder``, a statement returned by another
method and a command in a field set elsewhere are not followed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from itertools import takewhile
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from .sink_specs import SINK_SPECS, SinkSpec
from .sink_tree import Piece, SourceTree, children

if TYPE_CHECKING:
    from tree_sitter import Node

#: A finding's kind, with the first and last lines of the code it is on.
Sink = tuple[str, int, int]

# -- SQL -------------------------------------------------------------------------

_HOLE = "\x00"
# A string that opens with a statement's verb: a file without one sends no SQL
# text. The words alone are looked for first, which most files end at.
_SQL_WORDS = ("select", "insert", "update", "delete", "merge", "replace into", "exec", "call ")
_SQL_TEXT = re.compile(
    r"""["']\s*\(?\s*(?:SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|MERGE|REPLACE\s+INTO|WITH|EXEC"""
    r"""(?:UTE)?|CALL)\s""",
    re.I,
)
# That string put together: added to, or holding an interpolation or format slot.
_BUILT_TEXT = re.compile(r"""["'][^"]*(?:"{1,3}\s*\+|[{%])""")
_STATEMENT = re.compile(
    r"\s*\(?\s*(?:SELECT\b.*\bFROM|INSERT\s+INTO|UPDATE\b.*\bSET|DELETE\s+FROM|MERGE\s+INTO"
    r"|REPLACE\s+INTO|WITH\b.*\bSELECT|EXEC(?:UTE)?\s|CALL\s)",
    re.I | re.S,
)
# Where a bound parameter belongs: after a comparison, or in a list of values.
_COMPARED = re.compile(r"(?:[=<>]|\b(?:LIKE|ILIKE|BETWEEN))\s*\(?\s*\Z", re.I)
_QUOTED = re.compile(r"(?:[=<>(,|+]|\b(?:LIKE|ILIKE|BETWEEN|AND|SELECT))\s*N?'%*\Z", re.I)
# Values that cannot carry SQL: escaped, hashed, or a number by the call's name.
_SAFE_CALL = re.compile(
    r"(?i)escape|quote|sanit|encode|hash|\A(?:size|length|count|ordinal|name|hashcode|nameof"
    r"|parse(?:int|long)|(?:get|next|to)?(?:int|long|u?int\d*|double|decimal|boolean|date\w*|time\w*)"
    r"(?:value|exact)?|currenttimemillis|getid|join|nanotime|randomuuid|newguid|getclass|format)\Z"
)
_SAFE_MEMBER = re.compile(r"(?i)\A(?:count|length|now|utcnow|today|id|ticks|year|month|day|value)\Z")
# A name that says the text is a piece of SQL, which has no bound form.
_FRAGMENT_NAME = re.compile(
    r"(?i)sql|clause|expr|column|\bcol\b|table|alias|placeholder|param|cond|where|query|func|field"
    r"|schema|order|limit|offset|default|sequence|operator|filter|mark"
)


def _sql_value(tree: SourceTree, hole: Node, before: str, after: str) -> bool:
    """Whether *hole* puts a text value into a statement between *before* and *after*."""
    quoted = _QUOTED.search(before) is not None and after.lstrip("%").startswith("'")
    if not quoted and (not _COMPARED.search(before) or re.match(r"[\w.($]", after)):
        return False
    if tree.is_constant(hole):
        return False
    kind = _value_type(tree, hole)
    if kind in tree.spec.inert_types:
        return False
    if quoted:
        return kind in tree.spec.text_types or _may_hold_text(tree, hole)
    return kind in tree.spec.text_types and not _FRAGMENT_NAME.search(tree.text(hole))


def _value_type(tree: SourceTree, node: Node) -> str:
    """The declared type of the name *node* reads, else ``""``."""
    if node.type != "identifier":
        return ""
    bound = tree.binding(node, tree.text(node))
    return bound.type if bound is not None else ""


def _may_hold_text(tree: SourceTree, node: Node, read: frozenset[int] = frozenset()) -> bool:
    """Whether *node*, of no known type, can be text from outside.

    An enum member, a type's own member (``Tables.Users``), an escaped value and
    a number by its name cannot. *read* holds the variables on the way here: one
    set from itself is of no known text.
    """
    if node.type == "identifier":
        bound = tree.binding(node, tree.text(node))
        if bound is None or bound.type in tree.spec.text_types:
            return bound is not None
        # ``var``: what its first value is. A loop's variable is an element.
        value = bound.value if bound.node.type == "variable_declarator" else None
        if bound.node.id in read:
            return False
        return (
            bound.type == "var"
            and value is not None
            and value.type != "identifier"
            and _may_hold_text(tree, value, read | {bound.node.id})
        )
    if node.type in tree.spec.calls:
        receiver, name = tree.callee(node)
        if name in ("toString", "ToString", "trim", "Trim", "toLowerCase", "ToLower") and receiver:
            return _value_type(tree, receiver) not in tree.spec.inert_types and _may_hold_text(
                tree, receiver, read
            )
        return receiver is not None and not _SAFE_CALL.search(name)
    if node.type in tree.spec.members:
        owner = children(node)[0]
        while owner.type in tree.spec.members:  # ``Constants.Aliases.Label``
            owner = children(owner)[0]
        name = tree.text(node.child_by_field_name("name") or node.child_by_field_name("field"))
        is_static = owner.type == "identifier" and tree.text(owner)[:1].isupper()
        return not is_static and not _SAFE_MEMBER.search(name)
    return False


def _built_sql(tree: SourceTree, node: Node) -> Node | None:
    """The expression that puts a value into the SQL text *node* holds."""
    pieces = tree.pieces(node)
    if not pieces or all(piece.hole is None for piece in pieces):
        return None
    texts = [piece.text if piece.hole is None else _HOLE for piece in pieces]
    if not _STATEMENT.match("".join(texts)):
        return None
    for i, piece in enumerate(pieces):
        if piece.hole is not None and _sql_value(
            tree, piece.hole, "".join(texts[:i]), "".join(texts[i + 1 :])
        ):
            return piece.origin
    return None


def _sql_texts(tree: SourceTree) -> Iterator[Node]:
    """Every expression handed to the database as a statement."""
    spec = tree.spec
    for node in tree.of(*spec.calls, *spec.creations, "assignment_expression"):
        if node.type in spec.calls:
            receiver, name = tree.callee(node)
            if receiver is not None and name in spec.sql_calls:
                yield from tree.arguments(node)[:1]
        elif node.type in spec.creations and spec.sql_types is not None:
            if spec.sql_types.fullmatch(tree.type_name(node.child_by_field_name("type"))):
                yield from tree.arguments(node)[:1]
        elif node.type == "assignment_expression" and spec.sql_property is not None:
            left, right = (node.child_by_field_name(f) for f in ("left", "right"))
            if _property(tree, left) == spec.sql_property and right is not None:
                yield right


def _property(tree: SourceTree, left: Node | None) -> str:
    """The property an assignment sets (``cmd.CommandText``, or bare in an initializer)."""
    return tree.text(left).rpartition(".")[2]


def _sql_sinks(tree: SourceTree) -> Iterator[tuple[str, Node]]:
    for statement in _sql_texts(tree):
        built = _built_sql(tree, statement)
        if built is not None:
            yield "concat_sql", built


# -- Processes ---------------------------------------------------------------------

_SHELL = re.compile(
    r"(?i)(?:.*[/\\])?(?:(?:ba|z|k|da|c)?sh|cmd(?:\.exe)?|powershell(?:\.exe)?|pwsh(?:\.exe)?)"
)
_SHELL_FLAG = re.compile(r"(?i)-[li]*c|/[ck]|-command")


def _is_dynamic(tree: SourceTree, node: Node) -> bool:
    """Whether *node* is text the file shows comes from outside the call's method."""
    pieces = tree.pieces(node)
    if pieces is None:
        pieces = [Piece("", node, node)]
    return any(piece.hole is not None and _is_outside_text(tree, piece.hole) for piece in pieces)


def _is_outside_text(tree: SourceTree, node: Node) -> bool:
    if tree.is_constant(node) or _value_type(tree, node) in tree.spec.inert_types:
        return False
    if node.type == "identifier":
        return tree.binding(node, tree.text(node)) is not None
    return _may_hold_text(tree, node)


def _constant_text(tree: SourceTree, node: Node) -> str | None:
    pieces = tree.pieces(node)
    if pieces is None or any(piece.hole is not None for piece in pieces):
        return None
    return "".join(piece.text for piece in pieces)


def _elements(tree: SourceTree, node: Node) -> list[Node] | None:
    """The elements of an argument list written as an array, a list call or a local of either."""
    if node.type == "identifier":
        bound = tree.binding(node, tree.text(node))
        if bound is None or bound.parameter or bound.value is None or bound.function is None:
            return None
        node = bound.value
    if node.type in tree.spec.arrays:
        inner = [c for c in children(node) if c.type in ("array_initializer", "initializer_expression")]
        return children(inner[0]) if inner else children(node)
    if node.type in tree.spec.calls:
        receiver, name = tree.callee(node)
        if f"{tree.text(receiver)}.{name}" in tree.spec.list_calls:
            return tree.arguments(node)
    return None


def _runs_shell_text(tree: SourceTree, argv: list[Node]) -> bool:
    """``sh -c <text>`` with a text that is not a constant, as separate arguments."""
    if not argv or not _SHELL.fullmatch(_constant_text(tree, argv[0]) or ""):
        return False
    for i, argument in enumerate(argv[1:], start=1):
        if _SHELL_FLAG.fullmatch(_constant_text(tree, argument) or ""):
            return any(_is_dynamic(tree, rest) for rest in argv[i + 1 :])
    return False


def _leading_text(pieces: list[Piece]) -> str:
    """The constant text before the first value, however many literals it is written in."""
    return "".join(p.text for p in takewhile(lambda p: p.hole is None, pieces))


def _runs_shell_line(tree: SourceTree, program: Node, line: Node) -> bool:
    """``cmd`` with the arguments ``"/c " + text``, as one string."""
    pieces = tree.pieces(line)
    if not pieces or not _SHELL.fullmatch(_constant_text(tree, program) or ""):
        return False
    flag = _leading_text(pieces).split(maxsplit=1)
    return bool(flag) and _SHELL_FLAG.fullmatch(flag[0]) is not None and _is_dynamic(tree, line)


def _is_built_command_line(tree: SourceTree, node: Node) -> bool:
    """A program name written out, then an argument added to the same string."""
    pieces = tree.pieces(node)
    return bool(pieces) and " " in _leading_text(pieces).lstrip() and _is_dynamic(tree, node)


def _is_shell_start(tree: SourceTree, node: Node, arguments: list[Node]) -> bool:
    argv = _elements(tree, arguments[0]) if len(arguments) == 1 else None
    if tree.spec.process_command_line:
        if argv is None and len(arguments) == 1:
            # Only a call splits the line; ``new ProcessBuilder(path)`` names a program.
            return node.type in tree.spec.calls and _is_built_command_line(tree, arguments[0])
        return _runs_shell_text(tree, argv or arguments)
    return len(arguments) > 1 and _runs_shell_line(tree, arguments[0], arguments[1])


def _process_sinks(tree: SourceTree) -> Iterator[tuple[str, Node]]:
    spec = tree.spec
    for node in tree.of(*spec.calls, *spec.creations, "assignment_expression"):
        if node.type in spec.calls:
            receiver, name = tree.callee(node)
            written = tree.text(receiver)
            starts = any(name == m and p.search(written) for p, m in spec.process_calls)
        elif node.type in spec.creations:
            starts = tree.type_name(node.child_by_field_name("type")) in spec.process_types
        elif node.type == "assignment_expression" and spec.process_properties is not None:
            if _sets_shell_arguments(tree, node, *spec.process_properties):
                yield "exec_call", node
            continue
        else:
            continue
        arguments = tree.arguments(node)
        if starts and arguments and _is_shell_start(tree, node, arguments):
            yield "exec_call", node


def _sets_shell_arguments(tree: SourceTree, node: Node, program: str, arguments: str) -> bool:
    """``info.Arguments = "/c " + text`` beside ``info.FileName = "cmd.exe"``."""
    left, right = (node.child_by_field_name(f) for f in ("left", "right"))
    if _property(tree, left) != arguments or right is None:
        return False
    sibling = tree.text(left)[: -len(arguments)] + program
    scope = tree.enclosing(node, tree.spec.functions | {"initializer_expression"})
    return scope is not None and any(
        _runs_shell_line(tree, value, right)
        for _node, operator, value in tree.assignments(scope, sibling)
        if operator == "="
    )


# -- Deserialization ---------------------------------------------------------------


def _deserialize_sinks(tree: SourceTree) -> Iterator[tuple[str, Node]]:
    """A reader that rebuilds any type its stream names, with no filter on them."""
    spec = tree.spec
    for node in tree.of(*(spec.calls if spec.deserialize_calls else spec.creations)):
        if spec.deserialize_calls:
            receiver, name = tree.callee(node)
            found = name in spec.deserialize_calls and _built_type(tree, receiver) in spec.deserializers
        else:
            # A subclass written in place narrows ``resolveClass``.
            found = (
                tree.type_name(node.child_by_field_name("type")) in spec.deserializers
                and not any(c.type == "class_body" for c in children(node))
            )
        if found and not spec.deserialize_guard.search(
            tree.text(tree.enclosing(node, spec.functions) or tree.root)
        ):
            yield "unsafe_deserialization", node


def _built_type(tree: SourceTree, node: Node | None) -> str:
    """The type *node* constructs, or the one its name is declared as."""
    if node is None:
        return ""
    node = children(node)[0] if node.type == "parenthesized_expression" else node
    if node.type in tree.spec.creations:
        return tree.type_name(node.child_by_field_name("type"))
    if node.type != "identifier":
        return ""
    bound = tree.binding(node, tree.text(node))
    if bound is None:
        return ""
    created = bound.value is not None and bound.value.type in tree.spec.creations
    return _built_type(tree, bound.value) if created else bound.type


# -- TLS ---------------------------------------------------------------------------


def _accepts_all(tree: SourceTree, node: Node) -> bool:
    """Whether *node* is a check written to return true, as a lambda or a method of this file."""
    if node.type in tree.spec.creations:  # ``new Callback(check)``
        arguments = tree.arguments(node)
        return len(arguments) == 1 and _accepts_all(tree, arguments[0])
    if node.type in tree.spec.lambdas:
        return tree.is_accepted_everywhere(node.child_by_field_name("body") or children(node)[-1])
    if node.type == "cast_expression":  # ``(TrustStrategy) (chain, type) -> true``
        return _accepts_all(tree, children(node)[-1])
    if node.type != "identifier" or tree.binding(node, tree.text(node)) is not None:
        return False
    methods = [
        m
        for m in tree.of(*tree.spec.functions)
        if tree.text(m.child_by_field_name("name")) == tree.text(node)
    ]
    return len(methods) == 1 and tree.is_accepted_everywhere(methods[0].child_by_field_name("body"))


def _tls_sinks(tree: SourceTree) -> Iterator[tuple[str, Node]]:
    spec = tree.spec
    for node in tree.of(
        *spec.calls, *spec.creations, *spec.members, *spec.types,
        "assignment_expression", "variable_declarator",
    ):  # fmt: skip
        checks: list[Node] = []
        if node.type in spec.calls and tree.callee(node)[1] in spec.tls_calls:
            checks = tree.arguments(node)
        elif node.type in spec.creations:
            if tree.type_name(node.child_by_field_name("type")) in spec.tls_types:
                checks = tree.arguments(node)
        elif node.type == "assignment_expression":
            right = node.child_by_field_name("right")
            if _property(tree, node.child_by_field_name("left")) in spec.tls_properties and right:
                checks = [right]
        elif node.type == "variable_declarator" and node.parent is not None:
            if tree.type_name(node.parent.child_by_field_name("type")) in spec.tls_types:
                checks = children(node)[1:]
        elif node.type in spec.members and spec.tls_accept_all.fullmatch(tree.text(node)):
            yield "tls_verify_false", node
            continue
        for check in checks:
            if _accepts_all(tree, check):
                yield "tls_verify_false", check
        if spec.tls_checks and (checker := _checker_that_accepts(tree, node)) is not None:
            yield "tls_verify_false", checker


def _checker_that_accepts(tree: SourceTree, node: Node) -> Node | None:
    """The method of a trust manager or host name verifier class that rejects nobody."""
    if node.type in tree.spec.creations:
        body = next((c for c in children(node) if c.type == "class_body"), None)
        supertypes = tree.text(node.child_by_field_name("type"))
    elif node.type in tree.spec.types:
        body = node.child_by_field_name("body")
        supertypes = " ".join(
            tree.text(node.child_by_field_name(f)) for f in ("superclass", "interfaces")
        )
    else:
        return None
    if body is None:
        return None
    for word in re.findall(r"\w+", supertypes):
        if word not in tree.spec.tls_checks:
            continue
        name, returns = tree.spec.tls_checks[word]
        methods = [
            m
            for m in children(body)
            if m.type in tree.spec.functions
            and tree.text(m.child_by_field_name("name")) == name
            and m.child_by_field_name("body") is not None
        ]
        if methods and all(_rejects_nobody(tree, m, returns) for m in methods):
            return methods[0]
    return None


def _rejects_nobody(tree: SourceTree, method: Node, returns: bool) -> bool:
    body = method.child_by_field_name("body")
    if body is None:
        return False
    if returns:
        return tree.is_accepted_everywhere(body)
    return all(tree.text(c).rstrip(" ;") == "return" for c in children(body))


# -- Entry point -------------------------------------------------------------------

_CALL_RULES = (_process_sinks, _deserialize_sinks, _tls_sinks)


def sink_spec(file_path: str) -> SinkSpec | None:
    """The rules *file_path*'s language has, if any."""
    return SINK_SPECS.get(PurePosixPath(file_path.replace("\\", "/")).suffix.lower())


def _builds_sql(source: str) -> bool:
    """Whether *source* may put SQL text together, read without parsing it."""
    lowered = source.lower()
    if not any(word in lowered for word in _SQL_WORDS):
        return False
    grows = "+=" in source
    return any(
        grows or _BUILT_TEXT.match(source, text.start()) for text in _SQL_TEXT.finditer(source)
    )


def find_sinks(spec: SinkSpec, source: str) -> list[Sink]:
    """The risky calls in *source*, by line. Empty when it does not parse."""
    rules = _CALL_RULES if any(word in source for word in spec.prefilter) else ()
    if _builds_sql(source):
        rules = (_sql_sinks, *rules)
    if not rules:
        return []
    # Imported here: ingestion imports the analysis packages.
    from tree_sitter import Parser

    from repowise.core.ingestion.parser.grammars import _get_language

    grammar = _get_language(spec.grammar)
    if grammar is None:
        return []
    raw = source.encode("utf-8", "replace")
    tree = SourceTree(spec, Parser(grammar).parse(raw).root_node, raw)
    found: dict[tuple[str, int], Sink] = {}
    for rule in rules:
        for kind, node in rule(tree):
            # A method is on its name's line, not its annotation's.
            named = node.child_by_field_name("name") if node.type in spec.functions else None
            line = (named or node).start_point[0] + 1
            found.setdefault((kind, line), (kind, line, node.end_point[0] + 1))
    return sorted(found.values(), key=lambda sink: sink[1])
