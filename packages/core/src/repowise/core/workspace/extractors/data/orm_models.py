"""ORM provider dialects: entity classes that declare (or imply) a table.

The ORM model is the provider side of an app-to-database contract: it declares
which table the repo owns. Consumers of the model are already visible through
the import graph, so this module never scans for model *usage*; it only emits
the declaration.

Explicit names (``__tablename__``, ``@Table(name=...)``,
``self.table_name``, ``db_table``) are extracted verbatim at high confidence.
Convention-derived names (JPA entity class, ActiveRecord class) are emitted at
lower confidence: a wrong guess costs a missed link (the key just never
matches), not a false one.
"""

from __future__ import annotations

import ast
import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

from ....pyparse import parse_python
from ..base import ScanContext, line_at
from ..langs import JAVA, KOTLIN, PYTHON, RUBY
from ..strings import call_arguments
from .ddl import ddl_targets
from .dialect import _Found, dedup_emit, found_names
from .names import normalize_table_name, pluralize, snake_case

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract


class SqlAlchemyDjangoDialect:
    """Python ORMs and migrations: SQLAlchemy ``__tablename__``, Django
    ``Meta.db_table``, SQLModel ``table=True`` classes (default table = class
    name lower-cased), and Alembic ``op.create_table``."""

    name = "python-orm"
    extensions = PYTHON
    # `__tablename__`, `db_table`, `op.create_table`, `op.execute` and `table=True` hold it.
    requires = ("table", "Table", "op.execute")

    _TABLENAME_RE = re.compile(r"^\s*__tablename__\s*[:=]\s*.*?['\"](\S+?)['\"]", re.MULTILINE)
    _DB_TABLE_RE = re.compile(r"^\s*db_table\s*=\s*['\"](\S+?)['\"]\s*(?:#.*)?$", re.MULTILINE)
    _CREATE_TABLE_RE = re.compile(r"\bop\.create_table\s*\(")
    _EXECUTE_RE = re.compile(r"\bop\.execute\s*\(")
    # The first string literal inside an ``op.execute`` argument: the SQL
    # itself, or the one inside ``sa.text("...")``. Inner bodies only.
    _SQL_LITERAL_RE = re.compile(
        r'"""(?P<a>.*?)"""'
        r"|'''(?P<b>.*?)'''"
        r'|"(?P<c>(?:[^"\\\n]|\\.)*)"'
        r"|'(?P<d>(?:[^'\\\n]|\\.)*)'",
        re.DOTALL,
    )
    _SQLMODEL_RE = re.compile(r"\bclass\s+(\w+)\([^)]*\btable\s*=\s*True[^)]*\)")
    _BARE_STRING_RE = re.compile(r"['\"](\w+)['\"]")
    _SCHEMA_KWARG_RE = re.compile(r"schema\s*=\s*['\"](\w+)['\"]")

    @staticmethod
    def _is_call(node: ast.AST, name: str) -> bool:
        match node:
            case ast.Call(func=ast.Name(id=target) | ast.Attribute(attr=target)):
                return target == name
            case _:
                return False

    @staticmethod
    def _literal_name(node: ast.expr) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    def _table_name(self, call: ast.Call) -> str | None:
        """Only direct Column arguments establish ownership of a Table."""
        if not call.args or not any(self._is_call(arg, "Column") for arg in call.args[1:]):
            return None
        table = self._literal_name(call.args[0])
        if table is None:
            return None
        for keyword in call.keywords:
            if keyword.arg == "schema":
                schema = self._literal_name(keyword.value)
                return normalize_table_name(f"{schema}.{table}") if schema is not None else None
        return normalize_table_name(table)

    def _declared_tables(self, content: str) -> list[_Found]:
        try:
            tree = parse_python(content)
        except (SyntaxError, ValueError, RecursionError):
            return []

        found: list[_Found] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and self._is_call(node, "Table"):
                raw = self._table_name(node)
                if raw is not None:
                    found.append((raw, ContractOrigin.EXPLICIT_TABLE, node.lineno))
        return found

    def _model_schemas(self, content: str) -> dict[int, str]:
        """The schema a model's ``__table_args__`` names, by the line of its ``__tablename__``."""
        try:
            tree = parse_python(content)
        except (SyntaxError, ValueError, RecursionError):
            return {}
        out: dict[int, str] = {}
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            members = {
                target.id: stmt.value
                for stmt in node.body
                if isinstance(stmt, ast.Assign)
                for target in stmt.targets
                if isinstance(target, ast.Name)
            }
            table, options = members.get("__tablename__"), members.get("__table_args__")
            if isinstance(options, ast.Tuple) and options.elts:
                options = options.elts[-1]
            if table is None or not isinstance(options, ast.Dict):
                continue
            for key, value in zip(options.keys, options.values, strict=True):
                if key is not None and self._literal_name(key) == "schema":
                    schema = self._literal_name(value)
                    if schema is not None:
                        out[table.lineno] = schema
        return out

    def _created_tables(self, content: str) -> list[_Found]:
        r"""The tables each ``op.create_table`` call declares, schema-qualified.

        Alembic takes the target schema as a ``schema=`` keyword that usually
        trails the column list, so the call's first string literal is the bare
        table name and the qualifier has to come from the keyword: a
        schema-qualified migration would otherwise be recorded as ``owners``
        where its SQL consumers say ``core.owners``, and the two keys would
        never meet. The argument list is split at top level
        (:func:`..strings.call_arguments`) so a ``schema=`` belonging to a
        later statement, or one on a nested call inside the argument list,
        cannot lend its schema to this table. The qualified token goes through
        :func:`normalize_table_name` so the case folding - and the default
        schema drop - is the SQL consumer side's own.
        """
        found: list[_Found] = []
        for m in self._CREATE_TABLE_RE.finditer(content):
            args = call_arguments(content, m.end() - 1)  # m.end()-1 is the '('
            if not args:
                continue
            name = self._BARE_STRING_RE.fullmatch(args[0])
            if name is None:
                continue
            table = name.group(1)
            for arg in args[1:]:
                schema = self._SCHEMA_KWARG_RE.fullmatch(arg)
                if schema is not None:
                    table = f"{schema.group(1)}.{table}"
                    break
            raw = normalize_table_name(table)
            if raw is not None:
                found.append((raw, ContractOrigin.DDL, line_at(content, m.start())))
        return found

    def _executed_tables(self, content: str) -> list[tuple[str, str, int]]:
        r"""``(raw_name, schema, line)`` for each relation an ``op.execute`` call declares.

        Migrations also create and alter relations through ``op.execute`` with
        raw SQL (``op.execute("CREATE VIEW ...")``, ``op.execute(sa.text(...))``),
        which ``op.create_table`` never sees. Only the first argument's first
        string literal is read, and only when it parses to a ``CREATE`` of a
        relation kind or an ``ALTER TABLE``; DML and ``CREATE INDEX`` stay
        silent, as in the ``.sql`` dialect. ``psql_meta_commands`` is off:
        this SQL is embedded in Python, where a backslash is not a psql command.
        """
        found: list[tuple[str, str, int]] = []
        for m in self._EXECUTE_RE.finditer(content):
            args = call_arguments(content, m.end() - 1)  # m.end()-1 is the '('
            if not args:
                continue
            literal = self._SQL_LITERAL_RE.search(args[0])
            if literal is None:
                continue
            sql = next(g for g in literal.groups() if g is not None)
            for raw, schema in ddl_targets(sql, psql_meta_commands=False):
                table = normalize_table_name(raw)
                if table is not None:
                    found.append((table, schema, line_at(content, m.start())))
        return found

    def extract(self, ctx: ScanContext) -> list[Contract]:
        # A migration's `create_table` defines the schema; the rest model it.
        # Each pattern runs only where its literal is: the `^\s*` ones have no
        # literal prefix for the regex engine to skip ahead by.
        content = ctx.content
        seen: set[str] = set()
        # The argument scan reads quotes and brackets, so a comment must not hold any.
        created = (
            self._created_tables(ctx.uncommented) if ctx.has_any(("op.create_table",)) else []
        )
        out = dedup_emit(ctx, self.name, created, schema="create", seen=seen)
        executed = self._executed_tables(ctx.uncommented) if ctx.has_any(("op.execute",)) else []
        for schema_kind in ("create", "alter"):
            rows = [
                (raw, ContractOrigin.DDL, line)
                for raw, schema, line in executed
                if schema == schema_kind
            ]
            out += dedup_emit(ctx, self.name, rows, schema=schema_kind, seen=seen)
        found: list[tuple[str, ContractOrigin, int]] = []
        if "Table" in content and "Column" in content:
            found += self._declared_tables(content)
        if ctx.has_any(("__tablename__",)):
            schemas = self._model_schemas(content) if ctx.has_any(("__table_args__",)) else {}
            found += [
                (f"{schemas[line]}.{raw}" if line in schemas else raw, origin, line)
                for raw, origin, line in found_names(
                    self._TABLENAME_RE, content, ContractOrigin.EXPLICIT_TABLE
                )
            ]
        if ctx.has_any(("db_table",)):
            found += found_names(self._DB_TABLE_RE, content, ContractOrigin.EXPLICIT_TABLE)
        if ctx.has_any(("True",)):
            found += found_names(
                self._SQLMODEL_RE, content, ContractOrigin.NAME_CONVENTION, str.lower
            )
        return out + dedup_emit(ctx, self.name, found, seen=seen)


class JpaDialect:
    """JPA/Jakarta entities: ``@Table(name=...)``, defaulting to the class name."""

    name = "jpa"
    extensions = JAVA | KOTLIN
    requires = ("@Table", "@Entity")

    _TABLE_RE = re.compile(r"@Table\s*\(\s*name\s*=\s*\"([^\"]+)\"")
    # @Entity (optionally parameterized) followed by its class declaration.
    _ENTITY_CLASS_RE = re.compile(
        r"@Entity\b(?:\s*\([^)]*\))?[\s\S]{0,200}?\bclass\s+(\w+)",
    )

    def extract(self, ctx: ScanContext) -> list[Contract]:
        found = found_names(self._TABLE_RE, ctx.content, ContractOrigin.EXPLICIT_TABLE)
        if not found:
            # Only fall back to the class-name convention when no explicit
            # @Table names the table (one entity per file is the JPA norm).
            found = found_names(
                self._ENTITY_CLASS_RE, ctx.content, ContractOrigin.NAME_CONVENTION, snake_case
            )
        return dedup_emit(ctx, self.name, found)


class ActiveRecordDialect:
    """Rails ActiveRecord: explicit ``self.table_name`` or the class convention."""

    name = "activerecord"
    extensions = RUBY
    requires = ("table_name", "ApplicationRecord", "ActiveRecord::Base")

    _TABLE_NAME_RE = re.compile(r"self\.table_name\s*=\s*['\"](\w+)['\"]")
    _MODEL_CLASS_RE = re.compile(
        r"^\s*class\s+(\w+)\s*<\s*(?:ApplicationRecord|ActiveRecord::Base)\b", re.MULTILINE
    )

    def extract(self, ctx: ScanContext) -> list[Contract]:
        found = found_names(self._TABLE_NAME_RE, ctx.content, ContractOrigin.EXPLICIT_TABLE)
        if not found:
            found = found_names(
                self._MODEL_CLASS_RE,
                ctx.content,
                ContractOrigin.NAME_CONVENTION,
                lambda m: pluralize(snake_case(m)),
            )
        return dedup_emit(ctx, self.name, found)
