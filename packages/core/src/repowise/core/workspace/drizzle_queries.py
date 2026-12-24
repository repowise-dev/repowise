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
#: ``(module spec, imported name, namespace)`` for one local import binding.
_ImportRef = tuple[str, str | None, bool]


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


def _identifier_text(file: _File, node: Any) -> str | None:
    """*node*'s text when it is an identifier, else ``None``."""
    if node is not None and node.type == "identifier":
        return file.text(node)
    return None


def _is_named(file: _File, node: Any, name: str) -> bool:
    """Whether *node* is the identifier *name*."""
    return node is not None and node.type == "identifier" and file.text(node) == name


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


def _matching_declarators(decls: list[Any], file: _File, name: str) -> list[Any]:
    """The declarators in *decls* that bind *name*."""
    return [d for d in decls if name in _declarator_names(file, d)]


def _enclosing_declarators(file: _File, node: Any, name: str) -> tuple[list[Any], bool]:
    """The declarators binding *name* in the nearest enclosing block.

    Returns ``(decls, shadowed)``: *shadowed* says a parameter in an enclosing
    function hides *name*; an empty *decls* that is not shadowed means the name
    reads at module level.
    """
    scope = node.parent
    while scope is not None:
        if scope.type in _FUNCTIONS and name in _param_names(scope, file):
            return [], True
        if scope.type in _BLOCKS:
            decls = _matching_declarators(_scope_declarators(scope), file, name)
            if decls:
                return decls, False
        if scope.type == "program":
            break
        scope = scope.parent
    return [], False


def _param_names(fn: Any, file: _File) -> set[str]:
    params = fn.child_by_field_name("parameters")
    if params is None:
        single = fn.child_by_field_name("parameter")
        return _pattern_names(single, file) if single is not None else set()
    out: set[str] = set()
    for param in params.named_children:
        target = (
            param.child_by_field_name("pattern") if param.type.endswith("_parameter") else param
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


def _is_collection_ctor(file: _File, value: Any) -> bool:
    """Whether a ``new`` expression constructs a ``Map``/``Set``/``Array``."""
    ctor = _unwrap(value.child_by_field_name("constructor"))
    return ctor is not None and ctor.type == "identifier" and file.text(ctor) in _COLLECTION_CTORS


def _collection_value(file: _File, node: Any) -> bool:
    """Whether a declarator's value is an array literal or a collection constructor."""
    value = _unwrap(node.child_by_field_name("value"))
    if value is None:
        return False
    if value.type == "array":
        return True
    return value.type == "new_expression" and _is_collection_ctor(file, value)


def _collection_declarator(file: _File, node: Any) -> bool:
    if node is None or node.type != "variable_declarator":
        return False
    if _collection_value(file, node):
        return True
    annotation = node.child_by_field_name("type")
    return annotation is not None and bool(_COLLECTION_TYPE_RE.search(file.text(annotation)))


_DRIZZLE_HANDLE_RE = re.compile(
    r"\b(?:Drizzle\w*|(?:NodePg|PostgresJs|Neon|VercelPg|Pg|MySql2?|PlanetScale|SQLite|"
    r"LibSQL|Turso|SingleStore)\w*Database)\b"
)


def _drizzle_import_names(file: _File) -> set[str]:
    """Local names *file* imports from a Drizzle module."""
    if file.root is None:
        return set()
    names: set[str] = set()
    for stmt in file.root.named_children:
        if stmt.type != "import_statement":
            continue
        spec = _import_source(stmt, file)
        clause = _import_clause(stmt)
        if clause is None or spec is None or "drizzle-orm" not in spec:
            continue
        names |= _import_local_names(file, clause)
    return names


def _import_local_names(file: _File, clause: Any) -> set[str]:
    names: set[str] = set()
    for child in clause.named_children:
        if child.type == "identifier":
            names.add(file.text(child))
        elif child.type == "namespace_import":
            names.update(file.text(n) for n in child.named_children if n.type == "identifier")
        elif child.type == "named_imports":
            names.update(_named_import_locals(file, child))
    return names


def _named_import_locals(file: _File, named: Any) -> set[str]:
    names: set[str] = set()
    for item in named.named_children:
        if item.type != "import_specifier":
            continue
        bound = item.child_by_field_name("alias") or item.child_by_field_name("name")
        if bound is not None:
            names.add(file.text(bound))
    return names


def _is_drizzle_type(file: _File, annotation: Any, imports: set[str]) -> bool:
    """Whether *annotation* names a Drizzle database type."""
    if annotation is None:
        return False
    text = file.text(annotation)
    if _DRIZZLE_HANDLE_RE.search(text):
        return True
    tokens = set(re.findall(r"[A-Za-z_$][\w$]*", text))
    return bool(tokens & imports)


def _is_drizzle_call(file: _File, value: Any, imports: set[str]) -> bool:
    """Whether *value* is a ``drizzle(...)`` call or imported Drizzle factory."""
    value = _unwrap(value)
    if value is None or value.type != "call_expression":
        return False
    fn = _identifier_text(file, value.child_by_field_name("function"))
    return fn is not None and (fn in imports or fn == "drizzle")


def _enclosing_class(node: Any) -> Any:
    scope = node.parent
    while scope is not None:
        if scope.type in {"class_declaration", "class", "abstract_class_declaration"}:
            return scope
        scope = scope.parent
    return None


def _constructor_param(file: _File, method: Any, name: str) -> Any:
    params = method.child_by_field_name("parameters")
    if params is None:
        return None
    for param in params.named_children:
        if _is_named(file, param.child_by_field_name("pattern"), name):
            return param
    return None


def _child_text(file: _File, node: Any, field: str) -> str | None:
    child = node.child_by_field_name(field)
    return file.text(child) if child is not None else None


def _class_member(file: _File, node: Any, name: str) -> Any:
    cls = _enclosing_class(node)
    if cls is None:
        return None
    body = cls.child_by_field_name("body")
    if body is None:
        return None
    for member in body.named_children:
        if member.type in {"public_field_definition", "field_definition"}:
            if _child_text(file, member, "name") == name:
                return member
        elif (
            member.type == "method_definition"
            and _child_text(file, member, "name") == "constructor"
        ):
            param = _constructor_param(file, member, name)
            if param is not None:
                return param
    return None


def _is_drizzle_member_handle(file: _File, node: Any, receiver: Any) -> bool:
    """Whether ``this.<name>`` names a typed or imported Drizzle handle."""
    if receiver is None or receiver.type != "member_expression":
        return False
    obj = _unwrap(receiver.child_by_field_name("object"))
    prop = receiver.child_by_field_name("property")
    if obj is None or obj.type != "this" or prop is None:
        return False
    member = _class_member(file, node, file.text(prop))
    if member is None:
        return False
    imports = _drizzle_import_names(file)
    if _is_drizzle_type(file, member.child_by_field_name("type"), imports):
        return True
    return _is_drizzle_call(file, member.child_by_field_name("value"), imports)


def _without_suffix(spec: str) -> str:
    """*spec* without a script extension."""
    for suffix in SUFFIXES:
        if spec.lower().endswith(suffix):
            return spec[: -len(suffix)]
    return spec


def _matches_module(path: str, rest: str) -> bool:
    """Whether *path* names module *rest*, on a path-segment boundary."""
    stem = _stem(path)
    return stem.endswith((f"/{rest}", f"/{rest}/index")) or stem in (rest, f"{rest}/index")


def _import_source(stmt: Any, file: _File) -> str | None:
    source = stmt.child_by_field_name("source")
    return _string(source, file) if source is not None else None


def _import_clause(stmt: Any) -> Any:
    return next((c for c in stmt.named_children if c.type == "import_clause"), None)


def _named_import_refs(file: _File, spec: str, named: Any, local: str) -> list[_ImportRef]:
    """``{ a as local }`` bindings of *local* in one ``named_imports`` node."""
    refs: list[_ImportRef] = []
    for item in named.named_children:
        if item.type != "import_specifier":
            continue
        orig = item.child_by_field_name("name")
        bound = item.child_by_field_name("alias") or orig
        if orig is not None and bound is not None and file.text(bound) == local:
            refs.append((spec, file.text(orig), False))
    return refs


def _clause_refs(file: _File, spec: str, clause: Any, local: str) -> list[_ImportRef]:
    """How *clause* binds *local*: one entry per binding."""
    refs: list[_ImportRef] = []
    for child in clause.named_children:
        if _is_named(file, child, local):
            refs.append((spec, "default", False))
        elif child.type == "namespace_import":
            if any(_is_named(file, n, local) for n in child.named_children):
                refs.append((spec, None, True))
        elif child.type == "named_imports":
            refs.extend(_named_import_refs(file, spec, child, local))
    return refs


def _schema_declaration(file: _File, decl: Any) -> tuple[str, str] | None:
    """``(name, schema)`` for a top-level ``pgSchema('x')`` declaration."""
    name = _identifier_text(file, decl.child_by_field_name("name"))
    init = _unwrap(decl.child_by_field_name("value"))
    if name is None or init is None or init.type != "call_expression":
        return None
    fn = _identifier_text(file, init.child_by_field_name("function"))
    if fn not in SCHEMA_FUNCS:
        return None
    args = _arg_values(init)
    schema = _string(args[0], file) if args else None
    return (name, schema) if schema else None


def _exported_name(file: _File, item: Any) -> tuple[str, str] | None:
    """``(original, exported)`` names of one ``export_specifier``."""
    orig = item.child_by_field_name("name")
    if orig is None:
        return None
    alias = item.child_by_field_name("alias")
    exported = file.text(alias) if alias is not None else file.text(orig)
    return file.text(orig), exported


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
            found = _schema_declaration(file, decl)
            if found is not None:
                out[found[0]] = found[1]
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
        return self._named_table(file, path, fn, table)

    def _named_table(self, file: _File, path: str, fn: Any, table: str) -> _Table | None:
        """The table a ``fn('name', ...)`` call declares, when *fn* names one."""
        if fn.type == "identifier":
            return _Table(table.lower()) if file.text(fn) in TABLE_FUNCS else None
        if fn.type == "member_expression":
            return self._member_table(file, path, fn, table)
        return None

    def _member_table(self, file: _File, path: str, member: Any, table: str) -> _Table | None:
        """``auth.table('users', ...)``: *table* in the schema *member* names."""
        obj = _identifier_text(file, member.child_by_field_name("object"))
        prop = member.child_by_field_name("property")
        if obj is None or prop is None or file.text(prop) != "table":
            return None
        schema = self.schemas(path).get(obj)
        return _Table(table.lower(), schema.lower()) if schema else None

    # -- module and export resolution ----------------------------------------

    def _module_files(self, importer: str, spec: str) -> list[str] | None:
        spec = _without_suffix(spec)
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
            return [p for p in self.texts if _stem(p) in (base, f"{base}/index")]
        rest = re.sub(r"^[@~#][^/]*/", "", spec)
        if rest == spec and not spec.startswith(("src/", "app/", "lib/")):
            return None
        return [p for p in self.texts if _matches_module(p, rest)]

    def _import_refs(self, file: _File, local: str) -> list[_ImportRef]:
        """``(module spec, imported name, namespace)`` for each binding of *local*."""
        if file.root is None:
            return []
        refs: list[_ImportRef] = []
        for stmt in file.root.named_children:
            if stmt.type != "import_statement":
                continue
            spec = _import_source(stmt, file)
            clause = _import_clause(stmt)
            if spec is None or clause is None:
                continue
            refs.extend(_clause_refs(file, spec, clause, local))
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

    def _spec_tables(self, path: str, spec: str, name: str, depth: int) -> tuple[set[_Table], bool]:
        """Tables *name* exports under *spec*, and whether a module went unread."""
        files = self._module_files(path, spec)
        if not files:
            return set(), True
        out: set[_Table] = set()
        for target in files:
            out |= self._resolve_export(target, name, depth + 1)
        return out, False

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
            if stmt.type == "export_statement":
                out |= self._exported(path, file, stmt, name, depth, stack)
        return out

    def _exported(
        self, path: str, file: _File, stmt: Any, name: str, depth: int, stack: frozenset
    ) -> set[_Table]:
        """The tables *stmt* exports under *name*."""
        decl = stmt.child_by_field_name("declaration")
        if decl is not None:
            return self._exported_declaration(path, file, decl, name, depth)
        value = stmt.child_by_field_name("value")
        if value is not None:
            if name != "default":
                return set()
            table = self._init_table(path, None, value, depth)
            return {table} if table is not None else set()
        clause = next((c for c in stmt.named_children if c.type == "export_clause"), None)
        source = stmt.child_by_field_name("source")
        if clause is not None:
            spec = _string(source, file) if source is not None else None
            return self._exported_clause(path, file, clause, spec, name, depth, stack)
        return self._exported_star(path, file, stmt, source, name, depth, stack)

    def _exported_declaration(
        self, path: str, file: _File, decl: Any, name: str, depth: int
    ) -> set[_Table]:
        """``export const name = ...`` in *decl*."""
        out: set[_Table] = set()
        for decl_node in _declarators_in_declaration(decl):
            if not _is_named(file, decl_node.child_by_field_name("name"), name):
                continue
            table = self._init_table(path, decl_node, decl_node.child_by_field_name("value"), depth)
            if table is not None:
                out.add(table)
        return out

    def _exported_clause(
        self,
        path: str,
        file: _File,
        clause: Any,
        spec: str | None,
        name: str,
        depth: int,
        stack: frozenset,
    ) -> set[_Table]:
        """``export { a as name } [from './spec']`` in *clause*."""
        out: set[_Table] = set()
        for item in clause.named_children:
            if item.type != "export_specifier":
                continue
            names = _exported_name(file, item)
            if names is None or names[1] != name:
                continue
            out |= self._exported_target(path, spec, names[0], depth, stack)
        return out

    def _exported_target(
        self,
        path: str,
        spec: str | None,
        orig: str,
        depth: int,
        stack: frozenset,
    ) -> set[_Table]:
        """What a re-exported name *orig* resolves to, from *spec* or locally."""
        if spec is not None:
            return self._resolve_from_spec(path, spec, orig, depth, stack)
        tables, other = self._resolve_name(path, orig, depth + 1)
        return set() if other else tables

    def _exported_star(
        self,
        path: str,
        file: _File,
        stmt: Any,
        source: Any,
        name: str,
        depth: int,
        stack: frozenset,
    ) -> set[_Table]:
        """``export * from './spec'`` re-exports *name*."""
        if source is None or name == "default":
            return set()
        if any(c.type == "namespace_export" for c in stmt.named_children):
            return set()
        spec = _string(source, file)
        return set() if spec is None else self._resolve_from_spec(path, spec, name, depth, stack)

    def _init_table(self, path: str, decl: Any, init: Any, depth: int) -> _Table | None:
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
            return self._identifier_table(path, file, decl, init, depth)
        if init.type == "member_expression":
            return self._resolve_member(path, init, depth + 1)
        return None

    def _identifier_table(
        self, path: str, file: _File, decl: Any, init: Any, depth: int
    ) -> _Table | None:
        """An identifier initialiser: a name, unless the declaration rebinds itself."""
        name = file.text(init)
        if decl is not None and _is_named(file, decl.child_by_field_name("name"), name):
            return None
        tables, other = self._resolve_name_at(path, init, name, depth + 1)
        return self._single(tables, other)

    def _namespace_imports(self, file: _File, local: str) -> list[str]:
        """The module specs *file* imports as namespace *local*."""
        return [spec for spec, _imported, namespace in self._import_refs(file, local) if namespace]

    def _resolve_member(self, path: str, node: Any, depth: int) -> _Table | None:
        file = self.file(path)
        obj = _identifier_text(file, node.child_by_field_name("object"))
        prop = node.child_by_field_name("property")
        if obj is None or prop is None:
            return None
        specs = self._namespace_imports(file, obj)
        if not specs:
            return None
        tables: set[_Table] = set()
        other = False
        for spec in specs:
            got, missing = self._spec_tables(path, spec, file.text(prop), depth)
            tables |= got
            other = other or missing
        return self._single(tables, other)

    def _decl_tables(self, path: str, decls: list[Any], depth: int) -> tuple[set[_Table], bool]:
        """The tables *decls* initialise, and whether one did not resolve."""
        tables: set[_Table] = set()
        other = False
        for decl in decls:
            table = self._init_table(path, decl, decl.child_by_field_name("value"), depth)
            if table is None:
                other = True
            else:
                tables.add(table)
        return tables, other

    def _import_tables(
        self, path: str, refs: list[_ImportRef], depth: int
    ) -> tuple[set[_Table], bool]:
        """The tables *refs* resolve to, and whether any binding is unread."""
        tables: set[_Table] = set()
        other = False
        for spec, imported, namespace in refs:
            if namespace or imported is None:
                other = True
                continue
            got, missing = self._spec_tables(path, spec, imported, depth)
            if missing or not got:
                other = True
            tables |= got
        return tables, other

    def _resolve_name(self, path: str, name: str, depth: int = 0) -> tuple[set[_Table], bool]:
        file = self.file(path)
        decls = _matching_declarators(_top_declarators(file), file, name)
        if decls:
            return self._decl_tables(path, decls, depth)
        refs = self._import_refs(file, name)
        if refs:
            return self._import_tables(path, refs, depth)
        return set(), False

    def _resolve_name_at(
        self, path: str, node: Any, name: str, depth: int
    ) -> tuple[set[_Table], bool]:
        if depth > 12:
            return set(), True
        file = self.file(path)
        decls, shadowed = _enclosing_declarators(file, node, name)
        if shadowed:
            return set(), True
        if decls:
            return self._decl_tables(path, decls, depth + 1)
        return self._resolve_name(path, name, depth + 1)

    def _resolve_argument(self, path: str, call: Any, node: Any, depth: int = 0) -> _Table | None:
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
        name = _identifier_text(file, receiver)
        if name is None:
            return not _is_drizzle_member_handle(file, node, receiver)
        if name in {"Array", "Object"}:
            return True
        decls, shadowed = _enclosing_declarators(file, node, name)
        if shadowed:
            return False
        if not decls:
            decls = _matching_declarators(_top_declarators(file), file, name)
        return bool(decls) and all(_collection_declarator(file, d) for d in decls)


def _site_table(
    reader: _Reader, file: _File, path: str, call: Any, receiver: Any, op: str
) -> _Table | None:
    """The one table the query chain *call* names, or ``None``."""
    if op not in _MEMBER_OPS:
        return None
    args = _arg_values(call)
    if args is None or len(args) != 1:
        return None
    if op == "from":
        if not _has_select_call(receiver, file):
            return None
    elif reader._is_collection_receiver(path, call, receiver):
        return None
    return reader._resolve_argument(path, call, args[0])


def _site(file: _File, path: str, call: Any, op: str, table: _Table) -> StatementSite:
    fn = call.child_by_field_name("function")
    prop = fn.child_by_field_name("property")
    line = prop.start_point[0] + 1 if prop is not None else call.start_point[0] + 1
    return StatementSite(
        path,
        line,
        "sql",
        "table",
        table.name,
        "select" if op == "from" else op,
        "model",
        schema=table.schema,
    )


def _sites(reader: _Reader, path: str) -> Iterator[StatementSite]:
    file = reader.file(path)
    for call in file.walk():
        member = _call_member(call, file)
        if member is None:
            continue
        receiver, op = member
        table = _site_table(reader, file, path, call, receiver, op)
        if table is not None:
            yield _site(file, path, call, op, table)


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
