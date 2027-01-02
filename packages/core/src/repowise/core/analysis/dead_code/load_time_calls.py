"""Unused exports whose declaration runs a call when the module loads.

``export const actionZoom = register({...})`` is never named again, yet
deleting the line removes what ``register`` did at import time (an entry in a
registry that is looked up by string). No reference search can see that, so
such a finding keeps its confidence but is never safe to delete: the deletion
gate reads :attr:`DeadCodeFindingData.runs_at_load`.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from pathlib import Path
from typing import Any

from ...ingestion.models import EXTENSION_TO_LANGUAGE
from .dynamic_markers import read_source_text
from .models import DeadCodeFindingData, DeadCodeKind

#: Kinds whose declaration can carry an initializer.
_VALUE_KINDS = frozenset({"constant", "variable"})

#: Languages whose declaration is read as a tree, so a call deeper in it counts:
#: ``on && register()``, ``[register()]``, a class's ``static`` block or field.
_TREE_LANGUAGES = frozenset({"javascript", "typescript", "python"})

#: The ones whose class or enum can run a call by being declared. A Python class body is
#: full of calls that only describe a field (``Column()``, ``field()``).
_STATIC_MEMBER_LANGUAGES = frozenset({"javascript", "typescript"})

_CALL_NODES = frozenset({"call_expression", "new_expression", "call"})

#: What is stored or registered and not run when its declaration is. A decorator
#: is judged by its own rule (:mod:`.decorator_rules`).
_NOT_RUN_NODES = frozenset(
    {
        "arrow_function",
        "function_expression",
        "function_declaration",
        "generator_function",
        "generator_function_declaration",
        "method_definition",
        "function_definition",
        "lambda",
        "decorator",
    }
)
_CLASS_FIELD_NODES = frozenset({"public_field_definition", "field_definition"})
#: The parts of those that do run with the declaration: a member's computed name
#: (``[register()]() {}``) and a lambda's default values.
_RUN_PARTS = frozenset({"computed_property_name", "lambda_parameters"})

#: The assignment of a declaration: one ``=`` that is not part of ``==``,
#: ``=>``, ``<=``, ``!=`` or ``:=``. A ``>=`` is kept: ``Map<K, V>=new Map()``
#: closes a type argument right before its ``=``.
_ASSIGN_RE = re.compile(r"(?<![=!<:])=(?![=>])")

#: An initializer that starts by calling something: ``f(``, ``a.b(``,
#: ``Lazy::new(``, ``a?.b(``, ``new X(``, ``await f(``, ``f<T>(``. Function and
#: arrow literals do not run their body, so ``function``, ``async`` and
#: ``func`` heads are not calls.
_CALL_RE = re.compile(
    r"(?:await\s+)?(?:new\s+)?"
    r"(?!(?:function|async|func|fun|lambda)\b)"
    r"[A-Za-z_$][\w$]*(?:\s*(?:\.|::|\?\.)\s*[A-Za-z_$][\w$]*)*\s*(?:<[^()=;]*>)?\s*\("
)

#: A function literal's head (``function (``, ``async function* name(``,
#: Go's ``func(``). Its body runs only when the literal is called right away.
_FUNCTION_HEAD_RE = re.compile(r"(?:async\s+)?(?:function|func)\b")

#: Comments between the ``=`` and the initializer (``/* @__PURE__ */ make()``).
_LEADING_COMMENT_RE = re.compile(r"\s*(?:/\*.*?\*/|//[^\n]*)", re.DOTALL)

#: What follows a parenthesized head when the head is called: ``(...)(`` (an
#: IIFE) or ``(...).name(``.
_CALLED_AFTER_PAREN_RE = re.compile(r"\s*(?:\(|\.\s*[A-Za-z_$][\w$]*\s*\()")

#: How much of the declaration to read: the initializer starts on its first lines.
_HEAD_CHARS = 600


def mark_load_time_calls(
    findings: list[DeadCodeFindingData],
    source_map: dict[str, bytes],
    repo_root: Path | str | None = None,
) -> list[DeadCodeFindingData]:
    """Set ``runs_at_load`` on unused exports whose declaration runs a call.

    A file missing from *source_map* is read from *repo_root*; one that cannot
    be read at all is marked, since nothing proves its initializer is inert.
    Mutates in place and returns the same list.
    """
    call_rows: dict[str, list[int] | None] = {}
    for finding in findings:
        if not (finding.kind is DeadCodeKind.UNUSED_EXPORT and finding.is_spanned_symbol):
            continue
        is_value = finding.symbol_kind in _VALUE_KINDS
        if is_value and _initialized_by_call(finding, source_map, repo_root):
            finding.runs_at_load = True
        # Only what the gate could still pass is worth a parse of its file.
        elif finding.safe_to_delete and _read_as_tree(finding, is_value):
            finding.runs_at_load = _runs_a_call(finding, source_map, repo_root, call_rows)
    return findings


def _read_as_tree(finding: DeadCodeFindingData, is_value: bool) -> bool:
    language = _language(finding.file_path)
    if is_value:
        return language in _TREE_LANGUAGES
    return finding.symbol_kind in ("class", "enum") and language in _STATIC_MEMBER_LANGUAGES


def _language(path: str) -> str | None:
    return EXTENSION_TO_LANGUAGE.get(Path(path).suffix.lower())


def _runs_a_call(
    finding: DeadCodeFindingData,
    source_map: dict[str, bytes],
    repo_root: Path | str | None,
    call_rows: dict[str, list[int] | None],
) -> bool:
    """Whether a call inside the finding's lines runs when its file loads.

    Each file is parsed and walked once, whatever it declares. Another statement
    on a line of the declaration counts too: that only withholds.
    """
    path = finding.file_path
    if path not in call_rows:
        root = _parse(path, source_map, repo_root)
        call_rows[path] = None if root is None else _load_time_call_rows(root)
    rows = call_rows[path]
    if rows is None:
        return True
    at = bisect_left(rows, (finding.start_line or 0) - 1)
    return at < len(rows) and rows[at] <= (finding.end_line or 0) - 1


def _load_time_call_rows(root: Any) -> list[int]:
    """The 0-based rows holding a part of a call that runs when the file loads."""
    rows: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if node.type in _CALL_NODES:
            rows.update(range(node.start_point[0], node.end_point[0] + 1))
        elif node.type in _NOT_RUN_NODES or _is_instance_field(node):
            stack.extend(c for c in node.children if c.type in _RUN_PARTS)
        else:
            stack.extend(node.children)
    return sorted(rows)


def _is_instance_field(node: Any) -> bool:
    return node.type in _CLASS_FIELD_NODES and all(c.type != "static" for c in node.children)


def _parse(path: str, source_map: dict[str, bytes], repo_root: Path | str | None) -> Any | None:
    """The syntax tree of *path*, or None when it cannot be read."""
    # Deferred: the ingestion package imports analysis modules at load time.
    from tree_sitter import Parser

    from ...ingestion.parser import _get_language
    from ...ingestion.parser.grammars import grammar_tag_for

    grammar = _get_language(grammar_tag_for(_language(path) or "", path))
    abs_path = str(Path(repo_root) / path) if repo_root is not None else ""
    try:
        source = read_source_text(path, abs_path, source_map)
    except OSError:
        return None
    return Parser(grammar).parse(source.encode()).root_node if grammar is not None else None


def _initialized_by_call(
    finding: DeadCodeFindingData,
    source_map: dict[str, bytes],
    repo_root: Path | str | None,
) -> bool:
    if finding.start_line is None or finding.end_line is None:
        return False
    abs_path = str(Path(repo_root) / finding.file_path) if repo_root is not None else ""
    try:
        source = read_source_text(finding.file_path, abs_path, source_map)
    except OSError:
        return True
    lines = source.splitlines()
    declaration = "\n".join(lines[finding.start_line - 1 : finding.end_line])
    head = declaration[:_HEAD_CHARS]
    name = re.search(rf"(?<![\w$]){re.escape(finding.symbol_name or '')}(?![\w$])", head)
    if name is None:
        return False
    assign = _top_level_assignment(head, name.end())
    if assign is None:
        return False
    value = _skip_leading_comments(declaration[assign:])
    if value.startswith("("):
        return _group_is_called(value, 0, "(", ")")
    if _FUNCTION_HEAD_RE.match(value):
        body = value.find("{")
        return body != -1 and _group_is_called(value, body, "{", "}")
    return _CALL_RE.match(value) is not None


def _skip_leading_comments(value: str) -> str:
    while (match := _LEADING_COMMENT_RE.match(value)) is not None:
        value = value[match.end() :]
    return value.lstrip()


def _group_is_called(value: str, start: int, opener: str, closer: str) -> bool:
    """Whether the group opening at *start* is called once it closes.

    ``(() => {...})()`` and ``function () {...}()`` are; an arrow head
    (``(a) =>``), a grouped expression (``(60 * 1000)``) and a function literal
    that is only stored are not. A group that does not close within the
    declaration is read as called: wrongly withholding one costs a
    deletion-ready row, wrongly passing one costs a broken program.
    """
    depth = 0
    for i in range(start, len(value)):
        if value[i] == opener:
            depth += 1
        elif value[i] == closer:
            depth -= 1
            if depth == 0:
                return _CALLED_AFTER_PAREN_RE.match(value, i + 1) is not None
    return True


def _top_level_assignment(head: str, start: int) -> int | None:
    """The offset just past the declaration's ``=``, skipping any inside brackets.

    ``x: Map<K = string> = make()`` carries a default type argument; only the
    ``=`` at depth 0 starts the initializer. The ``>`` of a ``=>`` in a type
    annotation closes nothing.
    """
    for match in _ASSIGN_RE.finditer(head, start):
        between = head[start : match.start()]
        opened = sum(between.count(c) for c in "<([{")
        closed = sum(between.count(c) for c in ")]}") + between.count(">") - between.count("=>")
        if opened == closed:
            return match.end()
    return None


__all__ = ["mark_load_time_calls"]
