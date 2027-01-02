"""The JavaScript and TypeScript modules an importer uses whole, so it may read any export.

``require('./acts')[name]()``, ``run(require('./acts'))`` and ``import * as acts``
followed by ``acts[name]`` use an export they never write. ``acts.used``,
``require('./acts').init()`` and ``require('./acts')(app)`` show what they use.
:mod:`.module_reads` applies it.

Names are not told apart by scope: a local that shares a module's name and is handed
on holds that module too, which only keeps a finding for review.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any

from ...ingestion.extractors.imports.ts_js import _string_value
from ...ingestion.sfc_source import prepare_source
from .load_time_calls import _parse

if TYPE_CHECKING:
    from tree_sitter import Node

_NAME_RE = re.compile(rb"[\w$\x80-\xff]+")

#: Around an expression, these leave its value as it is.
_WRAPPERS = frozenset(
    {"parenthesized_expression", "non_null_expression", "as_expression", "satisfies_expression"}
)

#: The parents that write the name they take, run the module itself, drop it, or
#: give the name rather than read it.
_SHOWN_BY = frozenset(
    {
        "member_expression",
        "nested_identifier",
        "nested_type_identifier",
        "if_statement",
        "while_statement",
        "do_statement",
        "unary_expression",
        "namespace_import",
        "import_require_clause",
        "formal_parameters",
    }
)

#: The same, for the child in this field only.
_SHOWN_IN = {
    "call_expression": "function",
    "new_expression": "constructor",
    "assignment_expression": "left",
    "required_parameter": "pattern",
    "optional_parameter": "pattern",
    "arrow_function": "parameter",
    "ternary_expression": "condition",
}


def js_handed_on(importer: Any, source: bytes | None) -> set[str]:
    """The files *importer* uses other than by a written name, all it binds as a
    module when it cannot be read."""
    modules = _bound_modules(importer)
    if not modules and b"require" not in (source or b""):
        return set()
    path = importer.file_info.path
    root = None
    if source is not None:
        # A component's script and markup expressions, at the same offsets.
        code = prepare_source(importer.file_info.language, source, path=path)
        root = _parse(path, {path: code}, None)
    if root is None:
        return set().union(*modules.values())

    loads = {i.module_path: i.resolved_file for i in importer.imports if i.resolved_file}
    found: set[str] = set()
    for node in _written_names(root, ("require", *modules)):
        name = node.text.decode()
        if name == "require":
            loaded = loads.get(_required(node))
            if loaded and _is_handed_on(node.parent, modules):
                found.add(loaded)
        elif _is_handed_on(node, modules):
            found |= modules[name]
    return found


def _bound_modules(importer: Any) -> dict[str, set[str]]:
    """The files each name of *importer* stands for as a whole."""
    modules: dict[str, set[str]] = defaultdict(set)
    for imported in importer.imports:
        for binding in imported.bindings:
            if binding.source_file and binding.is_module_alias:
                modules[binding.local_name].add(binding.source_file)
    return modules


def _written_names(root: Node, names: Iterable[str]) -> Iterator[Node]:
    """Each place the code of *root* writes one of *names* as a name of its own."""
    wanted = {name.encode() for name in names}
    for match in _NAME_RE.finditer(root.text or b""):
        if match[0] not in wanted:
            continue
        start, end = (root.start_byte + at for at in match.span())
        node = root.descendant_for_byte_range(start, end)
        if (
            node is not None
            and node.type in ("identifier", "shorthand_property_identifier")
            and node.text == match[0]
        ):
            yield node


def _required(name: Node) -> str:
    """The path the ``require`` call of *name* writes, ``""`` for anything else."""
    call = name.parent
    if call is None or call.type != "call_expression" or call.child_by_field_name("function") != name:
        return ""
    args = call.child_by_field_name("arguments")
    given = [arg for arg in args.named_children if arg.type != "comment"] if args is not None else []
    return (_string_value(given[0], "") or "") if given else ""


def _is_handed_on(module: Node, modules: dict[str, set[str]], value: Node | None = None) -> bool:
    """Whether the expression *module* is used other than by a written name of it.

    *value* is the expression around it that may give it on: ``ready && module``.
    """
    node = value or module
    user = node.parent
    while user is not None and user.type in _WRAPPERS:
        node, user = user, user.parent
    if user is None or user.type in _SHOWN_BY:
        return False
    if user.type in _SHOWN_IN:
        return user.child_by_field_name(_SHOWN_IN[user.type]) != node
    if user.type == "expression_statement":
        # A name alone is an expression of a component's markup: ``:api="acts"``.
        return module.type == "identifier"
    if user.type == "binary_expression":
        return _operator_gives(user, node) and (
            user.child_by_field_name("operator").type == "in"
            or _is_handed_on(module, modules, user)
        )
    if user.type == "subscript_expression":
        index = user.child_by_field_name("index")
        # An escape (``'st\x61rt'``) hides the name from a search for it.
        return index is None or index.type != "string" or b"\\" in index.text
    if user.type == "variable_declarator":
        given = user.child_by_field_name("name")
        return given != node and not _takes_written_names(given, modules)
    return True


def _operator_gives(expression: Node, module: Node) -> bool:
    """Whether *expression* may have *module* as its value, or look in it for any name."""
    operator = expression.child_by_field_name("operator").type
    left = expression.child_by_field_name("left")
    if operator == "&&":
        return left != module
    return operator in ("||", "??") or (operator == "in" and left.type != "string")


def _takes_written_names(given: Node | None, modules: dict[str, set[str]]) -> bool:
    """Whether a declaration of *given* takes written names, or a name followed here."""
    if given is None or given.type != "object_pattern":
        return given is not None and given.text.decode() in modules and not _is_exported(given)
    return not any(
        part.type == "rest_pattern"
        or ((key := part.child_by_field_name("key")) is not None
        and key.type == "computed_property_name")
        for part in given.named_children
    )


def _is_exported(name: Node) -> bool:
    """Whether *name* is declared by ``export const name = ..``."""
    statement = name.parent.parent.parent
    return statement is not None and statement.type == "export_statement"


__all__ = ["js_handed_on"]
