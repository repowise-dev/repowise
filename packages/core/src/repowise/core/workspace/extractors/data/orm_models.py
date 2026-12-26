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

import re
from typing import TYPE_CHECKING

from repowise.core.workspace.origins import ContractOrigin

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
    requires = ("table", "op.execute")

    _TABLENAME_RE = re.compile(r"^\s*__tablename__\s*[:=]\s*.*?['\"](\S+?)['\"]", re.MULTILINE)
    _DB_TABLE_RE = re.compile(r"^\s*db_table\s*=\s*['\"](\S+?)['\"]", re.MULTILINE)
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
    _BARE_NAME_RE = re.compile(r"[A-Za-z_]\w*")
    _DEF_RE = re.compile(
        r"^(?P<indent>[ \t]*)(?:async[ \t]+)?def[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*\(",
        re.MULTILINE,
    )
    _KEYWORD_ARG_RE = re.compile(r"(?P<name>[A-Za-z_]\w*)\s*=\s*(?P<value>.+)", re.DOTALL)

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
            schema = None
            schema_param = None
            schema_other = False
            for arg in args[1:]:
                keyword = self._KEYWORD_ARG_RE.fullmatch(arg)
                if keyword is None or keyword.group("name") != "schema":
                    continue
                value = keyword.group("value")
                literal = self._BARE_STRING_RE.fullmatch(value)
                if literal is not None:
                    schema = literal.group(1)
                elif self._BARE_NAME_RE.fullmatch(value):
                    schema_param = value
                else:
                    schema_other = True
                break
            name = self._BARE_STRING_RE.fullmatch(args[0])
            if name is not None and schema_param is None:
                tables = [(name.group(1), schema, m.start())]
            elif name is not None or self._BARE_NAME_RE.fullmatch(args[0]):
                # A helper such as ``def _make(name): op.create_table(name)``
                # declares whatever its callers pass, so the literal
                # arguments at the helper's same-file call sites are the
                # tables. The same goes for a ``schema=`` handed in as a
                # parameter: trace it from the same call site rather than
                # recording the table unqualified. A name that cannot be
                # traced that way (a module variable, an imported helper, a
                # non-literal argument) stays skipped, as does a helper
                # whose schema is some other expression.
                if schema_other:
                    continue
                params = [args[0]] if name is None else []
                if schema_param is not None:
                    params.append(schema_param)
                tables = []
                for values, pos in self._helper_call_values(content, params, m.start()):
                    table = name.group(1) if name is not None else values[0]
                    traced = values[-1] if schema_param is not None else schema
                    tables.append((table, traced, pos))
            else:
                continue
            for table, table_schema, pos in tables:
                if table_schema is not None:
                    table = f"{table_schema}.{table}"
                raw = normalize_table_name(table)
                if raw is not None:
                    found.append((raw, ContractOrigin.DDL, line_at(content, pos)))
        return found

    def _helper_call_values(
        self, content: str, params: list[str], call_pos: int
    ) -> list[tuple[list[str], int]]:
        """Literal values passed for ``params`` at same-file call sites.

        Each param is a bare name handed to ``op.create_table`` (as the
        table name or the ``schema=`` value) inside a function defined in
        this file. The enclosing function's parameter positions (and names,
        for keyword calls) pick the arguments out of each call to that
        function. A call site only counts when every param resolves to a
        string literal there, so a table and its schema always come from
        the same call.
        """
        enclosing = self._enclosing_function(content, params, call_pos)
        if enclosing is None:
            return []
        func_name, positional = enclosing
        rows: list[tuple[list[str], int]] = []
        call_re = re.compile(rf"(?<![\w.]){re.escape(func_name)}\s*\(")
        for m in call_re.finditer(content):
            if content[: m.start()].rstrip().endswith("def"):
                continue  # the definition itself, not a call
            args = call_arguments(content, m.end() - 1) or []
            values = []
            for param in params:
                literal = None
                keyword_seen = False
                for arg in args:
                    keyword = self._KEYWORD_ARG_RE.fullmatch(arg)
                    if keyword is not None and keyword.group("name") == param:
                        keyword_seen = True
                        literal = self._BARE_STRING_RE.fullmatch(keyword.group("value"))
                        break
                if not keyword_seen and param in positional:
                    index = positional.index(param)
                    if index < len(args):
                        literal = self._BARE_STRING_RE.fullmatch(args[index])
                if literal is None:
                    break
                values.append(literal.group(1))
            else:
                rows.append((values, m.start()))
        return rows

    def _enclosing_function(
        self, content: str, params: list[str], call_pos: int
    ) -> tuple[str, list[str]] | None:
        """The innermost same-file function around ``call_pos`` taking ``params``.

        Returns the function name and its positional parameter names in
        order, or ``None`` when no enclosing definition declares every
        param. A function's body runs until the first non-blank line after
        its signature that is dedented to (or past) the ``def`` line's
        indentation.
        """
        best: tuple[int, str, list[str]] | None = None
        lines = content.splitlines(keepends=True)
        offsets = []
        pos = 0
        for line in lines:
            offsets.append(pos)
            pos += len(line)
        for m in self._DEF_RE.finditer(content):
            if m.start() > call_pos:
                break
            declared: set[str] = set()
            positional: list[str] = []
            keyword_only = False
            for arg in call_arguments(content, m.end() - 1) or []:
                stripped = arg.strip()
                if stripped == "*":
                    keyword_only = True
                    continue
                if stripped.startswith("*") and not stripped.startswith("**"):
                    keyword_only = True
                    continue
                name = re.split(r"[:=]", stripped, maxsplit=1)[0].strip().lstrip("*")
                if not name or name == "/":
                    continue
                declared.add(name)
                if not keyword_only:
                    positional.append(name)
            if not set(params) <= declared:
                continue
            indent = len(m.group("indent"))
            signature_line = self._signature_end_line(content, m.end() - 1)
            body_end = len(content)
            for i in range(signature_line + 1, len(lines)):
                line = lines[i]
                if not line.strip():
                    continue
                if len(line) - len(line.lstrip()) <= indent:
                    body_end = offsets[i]
                    break
            if m.start() <= call_pos < body_end and (
                best is None or m.start() > best[0]
            ):
                best = (m.start(), m.group("name"), positional)
        if best is None:
            return None
        return best[1], best[2]

    @staticmethod
    def _signature_end_line(content: str, open_paren: int) -> int:
        """Line index of the colon ending the signature at ``open_paren``.

        The body scan has to start after that colon, not after the ``def``
        line: a multi-line signature closes with ``):`` at the ``def``
        indentation, which would otherwise read as the end of the body.
        Strings and comments are skipped so brackets or colons inside
        defaults and annotations do not count.
        """
        depth = 0
        i = open_paren
        while i < len(content):
            char = content[i]
            if char == "#":
                newline = content.find("\n", i)
                if newline == -1:
                    break
                i = newline
            elif char in "'\"":
                quote = char * 3 if content.startswith(char * 3, i) else char
                i += len(quote)
                while i < len(content) and not content.startswith(quote, i):
                    i += 2 if content[i] == "\\" else 1
                i += len(quote)
            elif char in "([{":
                depth += 1
                i += 1
            elif char in ")]}":
                depth -= 1
                i += 1
            elif char == ":" and depth == 0:
                return content.count("\n", 0, i)
            else:
                i += 1
        return content.count("\n", 0, open_paren)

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
        created = self._created_tables(content) if ctx.has_any(("op.create_table",)) else []
        out = dedup_emit(ctx, self.name, created, schema="create", seen=seen)
        executed = self._executed_tables(content) if ctx.has_any(("op.execute",)) else []
        for schema_kind in ("create", "alter"):
            rows = [
                (raw, ContractOrigin.DDL, line)
                for raw, schema, line in executed
                if schema == schema_kind
            ]
            out += dedup_emit(ctx, self.name, rows, schema=schema_kind, seen=seen)
        found: list[tuple[str, ContractOrigin, int]] = []
        if ctx.has_any(("__tablename__",)):
            found += found_names(self._TABLENAME_RE, content, ContractOrigin.EXPLICIT_TABLE)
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
