"""GORM statement sites from model structs and the calls that send them.

GORM names a table from its model type: a literal ``TableName()``, else the
type name in snake case and plural (``User`` -> ``users``). A call reaches a
table through ``Model(&T{})`` with its finisher, or through ``Find`` /
``First`` / ``Create`` / ``Save`` / ``Delete`` on a variable whose type the
function shows. ``Model`` wins over a variable's type, also when an earlier
line put it on the handle (``q := db.Model(&T{})``).

Sites name the function's table and never claim a production statement, so
every one is ``via="open"``. The bar is no wrong rows: a custom
``NamingStrategy``, a computed ``TableName()``, a type or finisher that cannot
be read, and a default that is not certain (``APIKey``, ``Person``) give
nothing.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from typing import Any

from repowise.core.evidence.statement_join import StatementSite

from .go_queries import _File, _module_texts, _modules, _repo
from .unread_files import UnreadFiles

#: A go.mod that requires GORM makes its module's calls worth reading.
_GORM_MODULES = ("gorm.io/gorm", "github.com/jinzhu/gorm")
#: A Go file that may name a GORM call, model or custom naming: a change to it
#: (or a new one) can move which tables a module reads.
PREFILTER_RE = re.compile(
    r"\bgorm\b|NamingStrategy|\.\s*(?:Model|Find|First|Last|Take|Create|Save|Delete|Update)\s*\("
)
#: A call that finishes a statement and names its verb (reads default to ``select``).
_VERBS = {
    "Create": "insert",
    "Update": "update",
    "Updates": "update",
    "Save": "update",
    "Delete": "delete",
}
_FINISHERS = frozenset(
    {
        "Find",
        "First",
        "Last",
        "Take",
        "Scan",
        "Count",
        "Pluck",
        "Row",
        "Rows",
        "Create",
        "Update",
        "Updates",
        "Save",
        "Delete",
    }
)
#: A computed ``TableName()`` (a value, a call, a field) cannot be read.
_UNCERTAIN = "\0"
#: Words whose plural GORM's inflector does not match a naive one, so the
#: default name is not certain.
_IRREGULAR = frozenset(
    {
        "person",
        "child",
        "man",
        "woman",
        "mouse",
        "goose",
        "foot",
        "tooth",
        "ox",
        "datum",
        "criterion",
        "phenomenon",
        "analysis",
        "basis",
        "crisis",
        "thesis",
        "axis",
        "index",
        "matrix",
        "vertex",
        "leaf",
        "life",
        "knife",
        "wife",
        "half",
        "shelf",
        "wolf",
        "self",
        "calf",
        "loaf",
        "thief",
        "species",
        "series",
        "fish",
        "sheep",
        "deer",
        "news",
        "police",
        "equipment",
        "information",
        "money",
        "rice",
    }
)
_IDENT = re.compile(r"^[a-z_][a-z0-9_]*$")
_TYPE_NODES = ("type_identifier", "qualified_type")


def _text(file: _File, node: Any) -> str:
    return file.text(node) if node is not None else ""


def _default_table(name: str) -> str | None:
    """GORM's default table for a struct name, or None when it is not certain."""
    if not name or re.search(r"[A-Z]{2,}", name):
        return None  # an initialism (APIKey, URL) snakes ambiguously
    from .extractors.data.names import pluralize, snake_case

    snake = snake_case(name)
    if snake.rsplit("_", 1)[-1] in _IRREGULAR:
        return None  # a plural the naive inflector gets wrong
    table = pluralize(snake)
    return table if _IDENT.match(table) else None


def _type_ref(file: _File, node: Any) -> tuple[str, str] | None:
    """``(package directory, type name)`` for a type node, or None when unread.

    A bare ``T`` is the file's own package; ``pkg.T`` follows the file's
    imports to the package's directory. Slice, pointer, array and generic
    types are read by their element type.
    """
    if node is None:
        return None
    if node.type == "type_identifier":
        return file.package_dir, file.text(node)
    if node.type == "qualified_type":
        package = node.child_by_field_name("package")
        name = node.child_by_field_name("name")
        directory = file.imports.get(_text(file, package)) if package is not None else None
        return (directory, file.text(name)) if directory is not None and name is not None else None
    for child in node.named_children:
        found = _type_ref(file, child)
        if found is not None:
            return found
    return None


def _first_arg(arguments: Any) -> Any:
    if arguments is None:
        return None
    return next((c for c in arguments.named_children if c.type != "comment"), None)


def _expr_model(
    file: _File, node: Any, env: Mapping[str, tuple[str, str] | None]
) -> tuple[str, str] | None:
    """The model a ``&T{}`` / ``T{}`` / typed-name expression names."""
    if node is None:
        return None
    if node.type == "unary_expression":
        return _expr_model(file, node.child_by_field_name("operand"), env)
    if node.type == "composite_literal":
        return _type_ref(file, node.child_by_field_name("type"))
    if node.type == "identifier":
        return env.get(file.text(node))
    return None


def _receiver_model(
    file: _File,
    node: Any,
    bindings: Mapping[str, tuple[str, str] | None],
    env: Mapping[str, tuple[str, str] | None],
) -> tuple[str, str] | None:
    """The model a call chain reaches: a ``.Model(...)`` on it, or a handle bound to one.

    ``Model(&T{})`` and ``Model(&u)`` (a variable of a model type) both resolve.
    A ``Model(...)`` whose argument is unreadable yields ``None`` like a chain
    with no ``Model`` at all; the caller must not fall back to the finisher's
    argument when a ``Model`` is present, since that names a different table.
    """
    while node is not None:
        if node.type == "call_expression":
            function = node.child_by_field_name("function")
            if function is None or function.type != "selector_expression":
                return None
            method = _text(file, function.child_by_field_name("field"))
            if method == "Model":
                return _expr_model(file, _first_arg(node.child_by_field_name("arguments")), env)
            node = function.child_by_field_name("operand")
            continue
        if node.type == "identifier":
            return bindings.get(file.text(node))
        return None
    return None


def _has_model(file: _File, node: Any) -> bool:
    """Whether the call chain starting at *node* carries a ``.Model(...)`` call."""
    while node is not None and node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            return False
        if _text(file, function.child_by_field_name("field")) == "Model":
            return True
        node = function.child_by_field_name("operand")
    return False


def _has_table(file: _File, node: Any) -> bool:
    """Whether the call chain starting at *node* carries a ``.Table(...)`` call.

    ``Table("name")`` replaces the table the model would name, so the model's
    table is not the one the statement reaches.
    """
    while node is not None and node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            return False
        if _text(file, function.child_by_field_name("field")) == "Table":
            return True
        node = function.child_by_field_name("operand")
    return False


def _gorm_package_names(file: _File) -> set[str]:
    """The names *file* imports GORM under (``gorm`` or an alias)."""
    names: set[str] = set()
    for node in file.walk():
        if node.type != "import_spec":
            continue
        path_node = node.child_by_field_name("path")
        if path_node is None:
            continue
        path = file.text(path_node).strip('"`')
        if path not in _GORM_MODULES:
            continue
        name_node = node.child_by_field_name("name")
        alias = file.text(name_node) if name_node is not None else None
        if alias not in ("_", "."):
            names.add(alias or path.rsplit("/", 1)[-1])
    return names


def _is_gorm_handle_type(file: _File, node: Any, packages: set[str]) -> bool:
    """Whether a type node is ``gorm.DB`` or a pointer to it."""
    if node is None:
        return False
    text = file.text(node).lstrip("*")
    return any(text == f"{package}.DB" for package in packages)


def _is_gorm_handle(file: _File, node: Any, handles: set[str]) -> bool:
    """Whether *node* is a GORM handle: a ``*gorm.DB`` variable or a call on one."""
    while node is not None and node.type == "call_expression":
        function = node.child_by_field_name("function")
        if function is None or function.type != "selector_expression":
            return False
        node = function.child_by_field_name("operand")
    return node is not None and node.type == "identifier" and file.text(node) in handles


def _receiver_type(file: _File, method: Any) -> str | None:
    """The type name of a method's receiver (``AuditLog`` for ``func (AuditLog) ...``)."""
    receiver = method.child_by_field_name("receiver")
    for param in receiver.named_children if receiver is not None else ():
        if param.type == "parameter_declaration":
            found = _type_ref(file, param.child_by_field_name("type"))
            return found[1] if found is not None else None
    return None


def _table_literal(file: _File, method: Any) -> str | None:
    """The string a ``TableName()`` returns, ``_UNCERTAIN`` when it is not a literal."""
    body = method.child_by_field_name("body")
    returns = [n for n in file.walk(body) if n.type == "return_statement"] if body else []
    if len(returns) != 1:
        return _UNCERTAIN
    value = _first_arg(returns[0].named_children[0] if returns[0].named_children else None)
    if value is None or value.type not in ("interpreted_string_literal", "raw_string_literal"):
        return _UNCERTAIN
    text = file.text(value)
    return text[1:-1] if len(text) >= 2 else _UNCERTAIN


def _collect_models(files: list[_File], custom_naming: bool) -> dict[tuple[str, str], str | None]:
    """``(package, type) -> table`` for every struct, None where the table is not certain."""
    structs: set[tuple[str, str]] = set()
    named: dict[tuple[str, str], str] = {}
    for file in files:
        _scan_types(file, structs, named)
    tables: dict[tuple[str, str], str | None] = {}
    for key in structs:
        if key in named:
            tables[key] = None if named[key] == _UNCERTAIN else named[key]
        else:
            tables[key] = None if custom_naming else _default_table(key[1])
    return tables


def _scan_types(
    file: _File, structs: set[tuple[str, str]], named: dict[tuple[str, str], str]
) -> None:
    """Add *file*'s structs to *structs* and its literal ``TableName()``s to *named*."""
    for node in file.walk():
        if node.type == "type_spec":
            _add_struct(file, node, structs)
        elif node.type == "method_declaration":
            _add_table_name(file, node, named)


def _add_struct(file: _File, node: Any, structs: set[tuple[str, str]]) -> None:
    name = node.child_by_field_name("name")
    if name is not None and any(c.type == "struct_type" for c in node.named_children):
        structs.add((file.package_dir, file.text(name)))


def _add_table_name(file: _File, node: Any, named: dict[tuple[str, str], str]) -> None:
    if _text(file, node.child_by_field_name("name")) != "TableName":
        return
    owner = _receiver_type(file, node)
    if owner is not None:
        named[(file.package_dir, owner)] = _table_literal(file, node)


def _scope(
    file: _File, function: Any
) -> tuple[
    dict[str, tuple[str, str] | None],
    dict[str, tuple[str, str] | None],
    set[str],
]:
    """``(type env, model bindings, GORM handles)`` of one function's locals and parameters."""
    scope = _Scope()
    packages = _gorm_package_names(file)
    for holder in (
        function.child_by_field_name("receiver"),
        function.child_by_field_name("parameters"),
    ):
        _scan_params(file, holder, scope, packages)
    body = function.child_by_field_name("body")
    for node in file.walk(body) if body is not None else ():
        if node.type == "var_spec":
            _scan_var(file, node, scope, packages)
        elif node.type in ("short_var_declaration", "assignment_statement"):
            _scan_assign(file, node, scope)
        elif node.type == "range_clause":
            _scan_range(file, node, scope)
    for name, count in scope.seen.items():
        if count > 1:  # written twice: which one a call sees is not certain
            scope.env.pop(name, None)
            scope.bindings.pop(name, None)
            scope.handles.discard(name)
    return scope.env, scope.bindings, scope.handles


class _Scope:
    """The type environment, model bindings, handles and write count of one function."""

    __slots__ = ("bindings", "env", "handles", "seen")

    def __init__(self) -> None:
        self.env: dict[str, tuple[str, str] | None] = {}
        self.bindings: dict[str, tuple[str, str] | None] = {}
        #: Names declared as a GORM handle (``*gorm.DB``).
        self.handles: set[str] = set()
        self.seen: dict[str, int] = {}

    def note(self, name: str) -> None:
        self.seen[name] = self.seen.get(name, 0) + 1


def _scan_params(file: _File, holder: Any, scope: _Scope, packages: set[str]) -> None:
    for param in holder.named_children if holder is not None else ():
        if param.type != "parameter_declaration":
            continue
        typed = _type_ref(file, param.child_by_field_name("type"))
        handle = _is_gorm_handle_type(file, param.child_by_field_name("type"), packages)
        for name in param.children_by_field_name("name"):
            scope.env[file.text(name)] = typed
            if handle:
                scope.handles.add(file.text(name))
            scope.note(file.text(name))


def _scan_var(file: _File, node: Any, scope: _Scope, packages: set[str]) -> None:
    typed = _type_ref(file, node.child_by_field_name("type"))
    handle = _is_gorm_handle_type(file, node.child_by_field_name("type"), packages)
    if typed is None:
        typed = _expr_model(file, _first_arg(node.child_by_field_name("value")), scope.env)
    for name in node.children_by_field_name("name"):
        scope.env[file.text(name)] = typed
        if handle:
            scope.handles.add(file.text(name))
        scope.note(file.text(name))


def _scan_assign(file: _File, node: Any, scope: _Scope) -> None:
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    lefts = list(left.named_children) if left is not None else []
    rights = list(right.named_children) if right is not None else []
    for index, target in enumerate(lefts):
        if target.type != "identifier":
            continue
        name = file.text(target)
        value = rights[index] if index < len(rights) else None
        model = _receiver_model(file, value, scope.bindings, scope.env)
        if model is not None:
            scope.bindings[name] = model
        else:
            scope.bindings.pop(name, None)
            scope.env[name] = _expr_model(file, value, scope.env)
        scope.handles.discard(name)
        scope.note(name)


def _scan_range(file: _File, node: Any, scope: _Scope) -> None:
    """A range clause's key and value names: their element type is not read here,
    so record them as unknown and drop any earlier binding of the same name."""
    left = node.child_by_field_name("left")
    for target in left.named_children if left is not None else ():
        if target.type != "identifier":
            continue
        name = file.text(target)
        scope.bindings.pop(name, None)
        scope.env[name] = None
        scope.handles.discard(name)
        scope.note(name)


def _sites(file: _File, tables: Mapping[tuple[str, str], str | None]) -> Iterator[StatementSite]:
    for function in file.walk():
        if function.type not in ("function_declaration", "method_declaration", "func_literal"):
            continue
        body = function.child_by_field_name("body")
        if body is None:
            continue
        env, bindings, handles = _scope(file, function)
        for call in _calls(body):
            yield from _call_site(file, call, env, bindings, handles, tables)


def _calls(body: Any) -> Iterator[Any]:
    """The ``call_expression``s under *body*, not descending into a nested closure.

    A closure gets its own ``_sites`` pass, so reading its body here would yield
    a call inside it twice (once per enclosing pass and once for the closure).
    """
    stack = [body]
    while stack:
        node = stack.pop()
        if node.type == "func_literal":
            continue
        if node.type == "call_expression":
            yield node
        stack.extend(node.named_children)


def _call_site(
    file: _File,
    call: Any,
    env: Mapping[str, tuple[str, str] | None],
    bindings: Mapping[str, tuple[str, str] | None],
    handles: set[str],
    tables: Mapping[tuple[str, str], str | None],
) -> Iterator[StatementSite]:
    function_node = call.child_by_field_name("function")
    if function_node is None or function_node.type != "selector_expression":
        return
    method = _text(file, function_node.child_by_field_name("field"))
    if method not in _FINISHERS:
        return
    operand = function_node.child_by_field_name("operand")
    if _has_table(file, operand):
        return  # Table("name") names a table the model does not.
    model = _receiver_model(file, operand, bindings, env)
    if model is None and not _has_model(file, operand):
        # No `Model(...)` on the chain: the finisher's argument names the type,
        # but only when the call is made on a GORM handle.
        if not _is_gorm_handle(file, operand, handles):
            return
        model = _expr_model(file, _first_arg(call.child_by_field_name("arguments")), env)
    if model is None:
        return
    table = tables.get(model)
    if table is None:
        return
    verb = _VERBS.get(method, "select")
    yield StatementSite(file.path, call.start_point[0] + 1, "sql", "table", table, verb, "open")


def _requires_gorm(texts: Mapping[str, str], root: str) -> bool:
    go_mod = texts.get(posixpath.join(root, "go.mod") if root else "go.mod", "")
    return any(module in go_mod for module in _GORM_MODULES)


def read_gorm_sites(
    texts: Mapping[str, str],
    inputs: dict[str, list[str]] | None,
    unread: UnreadFiles,
) -> list[StatementSite]:
    """Every GORM table a function of a GORM module reads or writes, ``via="open"``.

    *inputs*, when given, gains the files read. Only a module whose ``go.mod``
    requires GORM is read; a repository without one yields nothing. The files of
    *unread* are left out."""
    modules = _modules(texts)
    roots = [root for root in modules if _requires_gorm(texts, root)]
    if not roots:
        return []
    repo = _repo(texts, modules)
    by_module, _sql = _module_texts(texts, modules)
    out: list[StatementSite] = []
    read: list[str] = []
    for root in roots:
        code = {p: t for p, t in by_module.get(root, {}).items() if p not in unread}
        if not code:
            continue
        files = [_File(path, text, repo) for path, text in sorted(code.items())]
        custom_naming = any("NamingStrategy" in text for text in code.values())
        tables = _collect_models(files, custom_naming)
        if not tables:
            continue
        for file in files:
            out.extend(_sites(file, tables))
            read.append(file.path)
        read.append(posixpath.join(root, "go.mod") if root else "go.mod")
    if inputs is not None and read:
        inputs["files"] = sorted({*inputs.get("files", ()), *read})
        inputs["gorm"] = ["models"]
    return out


__all__ = ["read_gorm_sites"]
