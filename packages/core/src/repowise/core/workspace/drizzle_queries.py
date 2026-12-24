"""Drizzle statement sites from table declarations and direct query chains.

A table is a variable declared with ``pgTable('orders', ...)`` (or the MySQL,
SQLite, Singlestore or schema-qualified forms) and can be imported, aliased or
re-exported. ``.select(...).from(t)``, ``.insert(t)``, ``.update(t)`` and
``.delete(t)`` are read when ``t`` resolves to exactly one table. Columns and
filters stay unread in this first step.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from repowise.core.evidence.statement_join import StatementSite

from .prisma_queries import SUFFIXES, _arg_values, _File, _stem, _unwrap
from .unread_files import UnreadFiles

TABLE_FUNCS = frozenset({"pgTable", "mysqlTable", "sqliteTable", "singlestoreTable"})
SCHEMA_FUNCS = frozenset({"pgSchema", "mysqlSchema", "singlestoreSchema"})
#: A file that declares a Drizzle table or schema object.
TABLE_RE = re.compile(
    r"(?:pg|mysql|sqlite|singlestore)Table\s*\(|(?:pg|mysql|singlestore)Schema\s*\("
)
#: A file worth parsing for calls: a query chain or an importable fragment.
PREFILTER_RE = re.compile(r"\.\s*(?:select|insert|update|delete|from)\s*\(")
_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "arrow_function",
        "method_definition",
        "generator_function",
    }
)
_BLOCKS = frozenset(
    {"statement_block", "for_statement", "for_in_statement", "catch_clause", "switch_body"}
)
_COLLECTION_CTORS = frozenset({"Map", "Set", "WeakMap", "WeakSet", "Array"})
_COLLECTION_TYPE_RE = re.compile(r"\b(?:Map|Set|WeakMap|WeakSet|Array)\b")
_MEMBER_OPS = frozenset({"from", "insert", "update", "delete"})


@dataclass(frozen=True)
class _Table:
    name: str
    schema: str | None = None


def _string(node: Any, file: _File) -> str | None:
    node = _unwrap(node)
    if node is None or node.type not in {"string", "template_string"}:
        return None
    if node.type == "template_string" and any(
        c.type == "template_substitution" for c in node.named_children
    ):
        return None
    raw = file.text(node)
    if len(raw) < 2 or "\\" in raw:
        return None
    return raw[1:-1]


def _call_member(call: Any, file: _File) -> tuple[Any, str] | None:
    if call is None or call.type != "call_expression":
        return None
    fn = call.child_by_field_name("function")
    if fn is None or fn.type != "member_expression":
        return None
    obj = fn.child_by_field_name("object")
    prop = fn.child_by_field_name("property")
    if obj is None or prop is None:
        return None
    return obj, file.text(prop)


def _declarators_in_declaration(decl: Any) -> list[Any]:
    if decl is None:
        return []
    if decl.type == "variable_declarator":
        return [decl]
    return [c for c in decl.named_children if c.type == "variable_declarator"]


def _top_declarators(file: _File) -> list[Any]:
    if file.root is None:
        return []
    out: list[Any] = []
    for stmt in file.root.named_children:
        if stmt.type in {"lexical_declaration", "variable_declaration"}:
            out.extend(_declarators_in_declaration(stmt))
        elif stmt.type == "export_statement":
            out.extend(_declarators_in_declaration(stmt.child_by_field_name("declaration")))
    return out


def _pattern_names(node: Any, file: _File) -> set[str]:
    if node is None:
        return set()
    kind = node.type
    if kind in {"identifier", "shorthand_property_identifier_pattern"}:
        return {file.text(node)}
    if kind == "assignment_pattern":
        left = node.child_by_field_name("left") or (
            node.named_children[0] if node.named_children else None
        )
        return _pattern_names(left, file)
    if kind in {"pair", "pair_pattern"}:
        return _pattern_names(node.child_by_field_name("value"), file)
    if kind in {
        "object_pattern",
        "array_pattern",
        "rest_pattern",
        "required_parameter",
        "optional_parameter",
        "formal_parameters",
    }:
        out: set[str] = set()
        for child in node.named_children:
            if child.type in {"type_annotation", "comment"}:
                continue
            out |= _pattern_names(child, file)
        return out
    return set()


def _declarator_names(file: _File, decl: Any) -> set[str]:
    if decl is None:
        return set()
    return _pattern_names(decl.child_by_field_name("name"), file)


def _scope_declarators(scope: Any) -> list[Any]:
    out: list[Any] = []
    for child in scope.named_children:
        if child.type in {"lexical_declaration", "variable_declaration"}:
            out.extend(_declarators_in_declaration(child))
        elif child.type == "export_statement":
            out.extend(_declarators_in_declaration(child.child_by_field_name("declaration")))
    return out


def _param_names(fn: Any, file: _File) -> set[str]:
    params = fn.child_by_field_name("parameters")
    if params is None:
        single = fn.child_by_field_name("parameter")
        return _pattern_names(single, file) if single is not None else set()
    out: set[str] = set()
    for param in params.named_children:
        target = (
            param.child_by_field_name("pattern")
            if param.type.endswith("_parameter")
            else param
        )
        out |= _pattern_names(target, file)
    return out


def _has_select_call(node: Any, file: _File) -> bool:
    if node is None:
        return False
    if node.type == "call_expression":
        member = _call_member(node, file)
        if member is not None:
            obj, prop = member
            return (
                True
                if prop in {"select", "selectDistinct", "selectDistinctOn"}
                else _has_select_call(obj, file)
            )
    return False


def _collection_declarator(file: _File, node: Any) -> bool:
    if node is None or node.type != "variable_declarator":
        return False
    value = _unwrap(node.child_by_field_name("value"))
    if value is not None:
        if value.type == "array":
            return True
        if value.type == "new_expression":
            ctor = _unwrap(value.child_by_field_name("constructor"))
            if ctor is not None and ctor.type == "identifier" and file.text(ctor) in _COLLECTION_CTORS:
                return True
    annotation = node.child_by_field_name("type")
    return bool(annotation is not None and _COLLECTION_TYPE_RE.search(file.text(annotation)))


class _Reader:
    def __init__(self, texts: Mapping[str, str]) -> None:
        self.texts = texts
        self.files: dict[str, _File] = {}
        self.parsed: set[str] = set()
        self._schemas_cache: dict[str, dict[str, str]] = {}

    def file(self, path: str) -> _File:
        if path not in self.files:
            self.files[path] = _File(path, self.texts[path])
            self.parsed.add(path)
        return self.files[path]

    def schemas(self, path: str) -> dict[str, str]:
        if path in self._schemas_cache:
            return self._schemas_cache[path]
        file = self.file(path)
        out: dict[str, str] = {}
        for decl in _top_declarators(file):
            name = decl.child_by_field_name("name")
            init = _unwrap(decl.child_by_field_name("value"))
            if name is None or name.type != "identifier" or init is None:
                continue
            if init.type != "call_expression":
                continue
            fn = init.child_by_field_name("function")
            args = _arg_values(init)
            if fn is None or fn.type != "identifier" or file.text(fn) not in SCHEMA_FUNCS:
                continue
            schema = _string(args[0], file) if args else None
            if schema:
                out[file.text(name)] = schema
        self._schemas_cache[path] = out
        return out

    def table_call(self, file: _File, path: str, node: Any) -> _Table | None:
        node = _unwrap(node)
        if node is None or node.type != "call_expression":
            return None
        fn = node.child_by_field_name("function")
        args = _arg_values(node)
        if fn is None or not args:
            return None
        table = _string(args[0], file)
        if not table:
            return None
        if fn.type == "identifier":
            if file.text(fn) in TABLE_FUNCS:
                return _Table(table.lower())
            return None
        if fn.type == "member_expression":
            obj = fn.child_by_field_name("object")
            prop = fn.child_by_field_name("property")
            if obj is None or prop is None or obj.type != "identifier":
                return None
            if file.text(prop) != "table":
                return None
            schema = self.schemas(path).get(file.text(obj))
            if schema:
                return _Table(table.lower(), schema.lower())
        return None

    # -- module and export resolution ----------------------------------------

    def _module_files(self, importer: str, spec: str) -> list[str] | None:
        for suffix in SUFFIXES:
            if spec.lower().endswith(suffix):
                spec = spec[: -len(suffix)]
                break
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
            return [p for p in self.texts if _stem(p) in (base, f"{base}/index")]
        rest = re.sub(r"^[@~#][^/]*/", "", spec)
        if rest == spec and not spec.startswith(("src/", "app/", "lib/")):
            return None
        return [
            p
            for p in self.texts
            if _stem(p).endswith((f"/{rest}", f"/{rest}/index")) or _stem(p) in (
                rest,
                f"{rest}/index",
            )
        ]

    def _import_refs(self, file: _File, local: str) -> list[tuple[str, str | None, bool]]:
        """``(module spec, imported name, namespace)`` for each binding of *local*."""
        if file.root is None:
            return []
        refs: list[tuple[str, str | None, bool]] = []
        for stmt in file.root.named_children:
            if stmt.type != "import_statement":
                continue
            source = stmt.child_by_field_name("source")
            spec = _string(source, file) if source is not None else None
            if spec is None:
                continue
            clause = next((c for c in stmt.named_children if c.type == "import_clause"), None)
            if clause is None:
                continue
            for child in clause.named_children:
                if child.type == "identifier" and file.text(child) == local:
                    refs.append((spec, "default", False))
                elif child.type == "namespace_import":
                    if any(
                        n.type == "identifier" and file.text(n) == local
                        for n in child.named_children
                    ):
                        refs.append((spec, None, True))
                elif child.type == "named_imports":
                    for item in child.named_children:
                        if item.type != "import_specifier":
                            continue
                        orig = item.child_by_field_name("name")
                        alias = item.child_by_field_name("alias")
                        bound = alias or orig
                        if orig is not None and bound is not None and file.text(bound) == local:
                            refs.append((spec, file.text(orig), False))
        return refs

    def _single(self, tables: set[_Table], other: bool) -> _Table | None:
        if other or len(tables) != 1:
            return None
        return next(iter(tables))

    def _resolve_from_spec(
        self, importer: str, spec: str, exported: str, depth: int, stack: frozenset
    ) -> set[_Table]:
        files = self._module_files(importer, spec)
        if not files:
            return set()
        out: set[_Table] = set()
        for path in files:
            out |= self._resolve_export(path, exported, depth + 1, stack)
        return out

    def _resolve_export(
        self, path: str, name: str, depth: int = 0, stack: frozenset = frozenset()
    ) -> set[_Table]:
        key = (path, name)
        if key in stack or depth > 8 or path not in self.texts:
            return set()
        file = self.file(path)
        if file.root is None:
            return set()
        stack = stack | {key}
        out: set[_Table] = set()
        for stmt in file.root.named_children:
            if stmt.type != "export_statement":
                continue
            decl = stmt.child_by_field_name("declaration")
            source = stmt.child_by_field_name("source")
            value = stmt.child_by_field_name("value")
            if decl is not None:
                for decl_node in _declarators_in_declaration(decl):
                    decl_name = decl_node.child_by_field_name("name")
                    if (
                        decl_name is None
                        or decl_name.type != "identifier"
                        or file.text(decl_name) != name
                    ):
                        continue
                    table = self._init_table(path, decl_node, decl_node.child_by_field_name("value"), depth)
                    if table is not None:
                        out.add(table)
                continue
            if value is not None:
                if name == "default":
                    table = self._init_table(path, None, value, depth)
                    if table is not None:
                        out.add(table)
                continue
            clause = next((c for c in stmt.named_children if c.type == "export_clause"), None)
            spec = _string(source, file) if source is not None else None
            if clause is not None:
                for item in clause.named_children:
                    if item.type != "export_specifier":
                        continue
                    orig = item.child_by_field_name("name")
                    alias = item.child_by_field_name("alias")
                    if orig is None:
                        continue
                    exported = file.text(alias) if alias is not None else file.text(orig)
                    if exported != name:
                        continue
                    if spec is not None:
                        out |= self._resolve_from_spec(path, spec, file.text(orig), depth, stack)
                    else:
                        tables, other = self._resolve_name(path, file.text(orig), depth + 1)
                        if not other:
                            out |= tables
                continue
            if source is not None and name != "default" and not any(
                c.type == "namespace_export" for c in stmt.named_children
            ):
                spec = _string(source, file)
                if spec is not None:
                    out |= self._resolve_from_spec(path, spec, name, depth, stack)
        return out

    def _init_table(
        self, path: str, decl: Any, init: Any, depth: int
    ) -> _Table | None:
        if depth > 8:
            return None
        file = self.file(path)
        init = _unwrap(init)
        if init is None:
            return None
        table = self.table_call(file, path, init)
        if table is not None:
            return table
        if init.type == "identifier":
            name = file.text(init)
            if decl is not None:
                own = decl.child_by_field_name("name")
                if own is not None and own.type == "identifier" and file.text(own) == name:
                    return None
            tables, other = self._resolve_name_at(path, init, name, depth + 1)
            return self._single(tables, other)
        if init.type == "member_expression":
            return self._resolve_member(path, init, depth + 1)
        return None

    def _resolve_member(self, path: str, node: Any, depth: int) -> _Table | None:
        file = self.file(path)
        obj = node.child_by_field_name("object")
        prop = node.child_by_field_name("property")
        if obj is None or prop is None or obj.type != "identifier":
            return None
        tables: set[_Table] = set()
        other = False
        matched = False
        for spec, _imported, namespace in self._import_refs(file, file.text(obj)):
            if not namespace:
                continue
            matched = True
            files = self._module_files(path, spec)
            if not files:
                other = True
                continue
            for target in files:
                tables |= self._resolve_export(target, file.text(prop), depth + 1)
        return self._single(tables, other) if matched else None

    def _resolve_name(
        self, path: str, name: str, depth: int = 0
    ) -> tuple[set[_Table], bool]:
        file = self.file(path)
        decls = [d for d in _top_declarators(file) if name in _declarator_names(file, d)]
        if decls:
            tables: set[_Table] = set()
            other = False
            for decl in decls:
                table = self._init_table(path, decl, decl.child_by_field_name("value"), depth)
                if table is None:
                    other = True
                else:
                    tables.add(table)
            return tables, other
        refs = self._import_refs(file, name)
        if refs:
            tables = set()
            other = False
            for spec, imported, namespace in refs:
                if namespace or imported is None:
                    other = True
                    continue
                files = self._module_files(path, spec)
                if not files:
                    other = True
                    continue
                got: set[_Table] = set()
                for target in files:
                    got |= self._resolve_export(target, imported, depth + 1)
                if not got:
                    other = True
                tables |= got
            return tables, other
        return set(), False

    def _resolve_name_at(
        self, path: str, node: Any, name: str, depth: int
    ) -> tuple[set[_Table], bool]:
        if depth > 12:
            return set(), True
        file = self.file(path)
        scope = node.parent
        while scope is not None:
            if scope.type in _FUNCTIONS and name in _param_names(scope, file):
                return set(), True
            if scope.type in _BLOCKS:
                decls = [
                    d for d in _scope_declarators(scope) if name in _declarator_names(file, d)
                ]
                if decls:
                    tables: set[_Table] = set()
                    other = False
                    for decl in decls:
                        table = self._init_table(
                            path, decl, decl.child_by_field_name("value"), depth + 1
                        )
                        if table is None:
                            other = True
                        else:
                            tables.add(table)
                    return tables, other
            if scope.type == "program":
                break
            scope = scope.parent
        return self._resolve_name(path, name, depth + 1)

    def _resolve_argument(
        self, path: str, call: Any, node: Any, depth: int = 0
    ) -> _Table | None:
        file = self.file(path)
        node = _unwrap(node)
        if node is None:
            return None
        if node.type == "identifier":
            tables, other = self._resolve_name_at(path, node, file.text(node), depth)
            return self._single(tables, other)
        if node.type == "member_expression":
            return self._resolve_member(path, node, depth)
        return None

    def _is_collection_receiver(self, path: str, node: Any, receiver: Any) -> bool:
        file = self.file(path)
        receiver = _unwrap(receiver)
        if receiver is None:
            return False
        if receiver.type != "identifier":
            return False
        name = file.text(receiver)
        if name in {"Array", "Object"}:
            return True
        scope = node.parent
        while scope is not None:
            if scope.type in _FUNCTIONS and name in _param_names(scope, file):
                return False
            if scope.type in _BLOCKS:
                decls = [
                    d for d in _scope_declarators(scope) if name in _declarator_names(file, d)
                ]
                if decls:
                    return all(_collection_declarator(file, d) for d in decls)
            if scope.type == "program":
                break
            scope = scope.parent
        decls = [
            d for d in _top_declarators(file) if name in _declarator_names(file, d)
        ]
        if decls:
            return all(_collection_declarator(file, d) for d in decls)
        return False


def _sites(reader: _Reader, path: str) -> Iterator[StatementSite]:
    file = reader.file(path)
    for call in file.walk():
        member = _call_member(call, file)
        if member is None:
            continue
        receiver, op = member
        if op not in _MEMBER_OPS:
            continue
        args = _arg_values(call)
        if args is None or len(args) != 1:
            continue
        if op == "from":
            if not _has_select_call(receiver, file):
                continue
        elif reader._is_collection_receiver(path, call, receiver):
            continue
        table = reader._resolve_argument(path, call, args[0])
        if table is None:
            continue
        fn = call.child_by_field_name("function")
        prop = fn.child_by_field_name("property")
        line = prop.start_point[0] + 1 if prop is not None else call.start_point[0] + 1
        yield StatementSite(
            path,
            line,
            "sql",
            "table",
            table.name,
            "select" if op == "from" else op,
            "model",
            schema=table.schema,
        )


def read_drizzle_sites(
    texts: Mapping[str, str],
    inputs: dict[str, list[str]] | None = None,
    unread: UnreadFiles | None = None,
) -> list[StatementSite]:
    """Read Drizzle table declarations and query chains in TypeScript/JavaScript.
    The files of *unread* are left out."""
    if unread is None:
        unread = UnreadFiles(texts)
    code = {p: t for p, t in texts.items() if p.lower().endswith(SUFFIXES) and p not in unread}
    if not any(TABLE_RE.search(text) for text in code.values()):
        return []
    reader = _Reader(code)
    sites: list[StatementSite] = []
    for path, text in code.items():
        if not PREFILTER_RE.search(text):
            continue
        with unread.reading(path):
            sites.extend(_sites(reader, path))
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *reader.parsed})
        inputs["drizzle"] = ["tables"]
    return sites


__all__ = ["PREFILTER_RE", "SUFFIXES", "TABLE_RE", "read_drizzle_sites"]
