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
import io
import re
import tokenize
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
    _BARE_NAME_RE = re.compile(r"[A-Za-z_]\w*")
    _DEF_RE = re.compile(
        r"^(?P<indent>[ \t]*)(?:async[ \t]+)?def[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*\(",
        re.MULTILINE,
    )
    _KEYWORD_ARG_RE = re.compile(r"(?P<name>[A-Za-z_]\w*)\s*=\s*(?P<value>.+)", re.DOTALL)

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
            schema, schema_param, unresolved = self._schema_argument(content, args, m.start())
            if unresolved:
                # A schema that cannot be read must not be dropped: the
                # unqualified name would never meet its qualified consumers.
                continue
            for table, pos in self._create_table_names(content, args[0], m.start(), schema_param):
                if schema is not None:
                    table = f"{schema}.{table}"
                raw = normalize_table_name(table)
                if raw is not None:
                    found.append((raw, ContractOrigin.DDL, line_at(content, pos)))
        return found

    def _schema_argument(
        self, content: str, args: list[str], call_pos: int
    ) -> tuple[str | None, str | None, bool]:
        """``(schema, schema_param, unresolved)`` from a ``schema=`` keyword.

        A literal schema is returned as-is and ``schema=None`` as no schema.
        A bare name is a helper parameter to trace at its call sites, or a
        module constant read from the same file (``SCHEMA = "core"``). A
        bare name that can be read neither way keeps the unqualified table
        main recorded for it, rather than dropping the table. Anything else
        is unresolved.
        """
        for arg in args[1:]:
            keyword = self._KEYWORD_ARG_RE.fullmatch(arg)
            if keyword is None or keyword.group("name") != "schema":
                continue
            value = keyword.group("value").strip()
            literal = self._BARE_STRING_RE.fullmatch(value)
            if value == "None":
                return None, None, False
            if literal is not None:
                return literal.group(1), None, False
            if self._BARE_NAME_RE.fullmatch(value):
                if self._enclosing_function(content, {value}, call_pos) is not None:
                    return None, value, False
                _, constant = self._module_constant(content, value, call_pos)
                return constant, None, False
            return None, None, True
        return None, None, False

    def _create_table_names(
        self, content: str, first_arg: str, call_pos: int, schema_param: str | None
    ) -> list[tuple[str, int]]:
        """The table names one ``op.create_table`` call declares.

        A literal name declares itself, qualified by a traced schema when
        the schema is a helper parameter. A bare name is a helper such as
        ``def _make(name): op.create_table(name)``: it declares whatever
        its callers pass, so the literal arguments at the helper's
        same-file call sites are the tables, each keeping the schema
        traced at the same call. A name that cannot be traced that way
        (a module variable, an imported helper, a non-literal argument)
        stays skipped.
        """
        name = self._BARE_STRING_RE.fullmatch(first_arg)
        literal = name.group(1) if name is not None else None
        if literal is None and self._BARE_NAME_RE.fullmatch(first_arg):
            found, constant = self._module_constant(content, first_arg, call_pos)
            if found:
                literal = constant
        if literal is not None and schema_param is None:
            return [(literal, call_pos)]
        if literal is not None:
            return [
                (f"{traced}.{literal}" if traced else literal, pos)
                for traced, pos in self._helper_call_tables(content, schema_param, call_pos)
            ]
        if self._BARE_NAME_RE.fullmatch(first_arg):
            return self._helper_call_tables(content, first_arg, call_pos, schema_param)
        return []

    def _helper_call_tables(
        self,
        content: str,
        param: str,
        call_pos: int,
        schema_param: str | None = None,
    ) -> list[tuple[str, int]]:
        """Literal tables passed for ``param`` at same-file call sites.

        ``param`` is the bare name handed to ``op.create_table`` inside a
        function defined in this file. The enclosing function's parameter
        position (and name, for keyword calls) picks the argument out of
        each call to that function; only string literals count. When the
        schema is also a parameter, it is read from the same call and
        qualifies that call's table; a call whose schema cannot be read
        declares nothing rather than an unqualified name. With no
        ``schema_param`` the traced values themselves are returned, which
        is how a literal table name picks up a traced schema.
        """
        needed = {param} | ({schema_param} if schema_param else set())
        enclosing = self._enclosing_function(content, needed, call_pos)
        if enclosing is None:
            return []
        func_name, params, defaults = enclosing
        tables: list[tuple[str, int]] = []
        name_offsets = self._name_token_offsets(content, func_name)
        call_re = re.compile(rf"(?<![\w.]){re.escape(func_name)}\s*\(")
        for m in call_re.finditer(content):
            table = self._call_table(
                content, m, name_offsets, param, schema_param, params, defaults
            )
            if table is not None:
                tables.append((table, m.start()))
        return tables

    def _call_table(
        self,
        content: str,
        match: re.Match[str],
        name_offsets: set[int] | None,
        param: str,
        schema_param: str | None,
        params: list[str],
        defaults: dict[str, str],
    ) -> str | None:
        """The qualified table one helper call site declares, or ``None``."""
        if name_offsets is not None and match.start() not in name_offsets:
            return None  # an example in a string or comment, not a call
        if content[: match.start()].rstrip().endswith("def"):
            return None  # the definition itself, not a call
        args = call_arguments(content, match.end() - 1) or []
        table = self._call_literal(content, args, param, params, defaults, match.start())
        if table is None or schema_param is None:
            return table
        schema = self._call_literal(content, args, schema_param, params, defaults, match.start())
        return self._qualify(table, schema)

    @staticmethod
    def _qualify(table: str, schema: str | None) -> str | None:
        """``table`` under a traced schema; ``None`` schema declares nothing."""
        if schema is None:
            return None
        return f"{schema}.{table}" if schema else table

    def _call_literal(
        self,
        content: str,
        args: list[str],
        param: str,
        params: list[str],
        defaults: dict[str, str],
        call_pos: int,
    ) -> str | None:
        """The literal passed for ``param`` in one call, or ``None``.

        Keyword and positional arguments both count, and a bare name counts
        when it is a module constant holding a string in the same file. An
        argument that is present but cannot be read that way, or absent
        with no literal (or ``None``) default to fall back on, is
        unresolved: ``None`` here means "declare nothing", while an empty
        string is a traced ``None``, i.e. deliberately unqualified.
        """
        value = self._argument_value(args, param, params)
        if value is None and any(arg.strip().startswith("**") for arg in args):
            return None  # a ``**kwargs`` call may override any default
        if value is None:
            value = defaults.get(param)
        return self._literal_value(content, value, call_pos) if value is not None else None

    def _argument_value(self, args: list[str], param: str, params: list[str]) -> str | None:
        """The raw argument text passed for ``param``, keyword or positional."""
        for arg in args:
            keyword = self._KEYWORD_ARG_RE.fullmatch(arg)
            if keyword is not None and keyword.group("name") == param:
                return keyword.group("value").strip()
        if param in params and params.index(param) < len(args):
            candidate = args[params.index(param)].strip()
            if self._KEYWORD_ARG_RE.fullmatch(candidate) is None:
                return candidate
        return None

    def _literal_value(self, content: str, value: str, call_pos: int) -> str | None:
        """A raw argument read as a literal, a traced ``None`` as ``""``."""
        if value == "None":
            return ""
        literal = self._BARE_STRING_RE.fullmatch(value)
        if literal is not None:
            return literal.group(1)
        if self._BARE_NAME_RE.fullmatch(value):
            found, constant = self._module_constant(content, value, call_pos)
            if found:
                return constant or ""
        return None

    def _module_constant(
        self, content: str, name: str, call_pos: int
    ) -> tuple[bool, str | None]:
        """``(readable, value)`` for a module-level ``name = "core"``.

        Only a plain assignment at column zero holding a string literal (or
        ``None``) counts, and the last assignment before the call wins, so a
        reassignment further down the file cannot rewrite an earlier table;
        an assignment to anything else before the call makes the name
        unreadable. A name an enclosing function takes as a parameter, or
        assigns locally before the call, is not the module constant and is
        unreadable here.
        """
        if self._enclosing_function(content, {name}, call_pos) is not None:
            return False, None
        if self._locally_assigned(content, name, call_pos):
            return False, None
        assignment_re = re.compile(
            rf"^{re.escape(name)}[ \t]*(?::[^=\n]+)?[ \t]*=(?!=)[ \t]*"
            rf"(?P<value>[^\n#]+?)[ \t]*(?:#.*)?$",
            re.MULTILINE,
        )
        augmented_re = re.compile(rf"^{re.escape(name)}[ \t]*\+=", re.MULTILINE)
        events = [
            (m.start(), m.group("value").strip())
            for m in assignment_re.finditer(content)
            if m.start() < call_pos
        ]
        events += [
            (m.start(), None) for m in augmented_re.finditer(content) if m.start() < call_pos
        ]
        if not events:
            return False, None
        value = max(events)[1]
        if value == "None":
            return True, None
        literal = self._BARE_STRING_RE.fullmatch(value) if value is not None else None
        if literal is not None:
            return True, literal.group(1)
        return False, None

    def _locally_assigned(self, content: str, name: str, call_pos: int) -> bool:
        """Whether an enclosing function assigns ``name`` before the call."""
        assigned_re = re.compile(
            rf"(?m)^[ \t]+{re.escape(name)}[ \t]*(?::[^=\n]+)?[ \t]*=(?!=)"
            rf"|\bfor[ \t]+{re.escape(name)}\b"
            rf"|\bas[ \t]+{re.escape(name)}\b"
            rf"|\b{re.escape(name)}[ \t]*:="
        )
        for m in self._DEF_RE.finditer(content):
            if m.start() > call_pos:
                break
            signature_end = self._signature_end(content, m.end() - 1)
            if call_pos >= self._body_end(content, signature_end, len(m.group("indent"))):
                continue
            if assigned_re.search(content, signature_end, call_pos):
                return True
        return False

    @staticmethod
    def _name_token_offsets(content: str, name: str) -> set[int] | None:
        """Offsets where ``name`` is a real Python name token.

        ``None`` when the file does not tokenize, so the caller keeps the
        plain text matches rather than losing the tables.
        """
        line_starts = [0]
        for line in content.splitlines(keepends=True):
            line_starts.append(line_starts[-1] + len(line))
        offsets: set[int] = set()
        try:
            tokens = tokenize.generate_tokens(io.StringIO(content).readline)
            for token in tokens:
                if token.type == tokenize.NAME and token.string == name:
                    row, column = token.start
                    offsets.add(line_starts[row - 1] + column)
        except (tokenize.TokenError, IndentationError, SyntaxError):
            return None
        return offsets

    def _enclosing_function(
        self, content: str, needed: set[str], call_pos: int
    ) -> tuple[str, list[str], dict[str, str]] | None:
        """The innermost same-file function around ``call_pos`` taking ``needed``.

        Returns the function name, its positional parameter names in order
        and any parameter defaults, or ``None`` when no enclosing
        definition declares every needed parameter.
        """
        best: tuple[int, str, list[str], dict[str, str]] | None = None
        for m in self._DEF_RE.finditer(content):
            if m.start() > call_pos:
                break
            candidate = self._enclosing_candidate(content, m, needed, call_pos)
            if candidate is not None and (best is None or candidate[0] > best[0]):
                best = candidate
        if best is None:
            return None
        return best[1], best[2], best[3]

    def _enclosing_candidate(
        self, content: str, match: re.Match[str], needed: set[str], call_pos: int
    ) -> tuple[int, str, list[str], dict[str, str]] | None:
        """One ``def`` as an enclosing candidate, when it wraps the call."""
        params, defaults, declared = self._function_params(content, match.end() - 1)
        if not needed <= declared:
            return None
        signature_end = self._signature_end(content, match.end() - 1)
        if call_pos < signature_end:
            return None
        body_end = self._body_end(content, signature_end, len(match.group("indent")))
        if call_pos >= body_end:
            return None
        return match.start(), match.group("name"), params, defaults

    @staticmethod
    def _function_params(
        content: str, open_paren: int
    ) -> tuple[list[str], dict[str, str], set[str]]:
        """Positional parameter names, defaults and every declared name."""
        params: list[str] = []
        defaults: dict[str, str] = {}
        declared: set[str] = set()
        keyword_only = False
        for arg in call_arguments(content, open_paren) or []:
            stripped = arg.strip()
            if stripped.startswith("*") and not stripped.startswith("**"):
                keyword_only = True
                continue
            name, default = SqlAlchemyDjangoDialect._param_parts(stripped)
            if name is None:
                continue
            declared.add(name)
            if default is not None:
                defaults[name] = default
            if not keyword_only:
                params.append(name)
        return params, defaults, declared

    @staticmethod
    def _param_parts(stripped: str) -> tuple[str | None, str | None]:
        """``(name, default)`` for one parameter, ``name`` None to skip it."""
        name, sep, default = stripped.partition("=")
        name = name.split(":", 1)[0].strip().lstrip("*")
        if not name or name == "/":
            return None, None
        return name, default.strip() if sep else None

    @staticmethod
    def _body_end(content: str, signature_end: int, indent: int) -> int:
        """Where a function body ends, given its signature's closing colon.

        The body starts after that colon - a multi-line signature ends
        with ``):`` at the ``def`` indentation, which is not the end of
        the body - and runs until the first non-blank line dedented to
        (or past) the ``def`` indentation. Comment lines and lines inside
        a triple-quoted string do not end it, wherever they sit.
        """
        lines = content.splitlines(keepends=True)
        offsets = SqlAlchemyDjangoDialect._line_offsets(lines)
        triple = None
        for i in range(content.count("\n", 0, signature_end) + 1, len(lines)):
            line = lines[i]
            if triple is not None:
                triple = None if triple in line else triple
                continue
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if len(line) - len(line.lstrip()) <= indent:
                return offsets[i]
            triple = SqlAlchemyDjangoDialect._opening_triple(line)
        return len(content)

    @staticmethod
    def _line_offsets(lines: list[str]) -> list[int]:
        """The character offset each line starts at."""
        offsets = []
        pos = 0
        for line in lines:
            offsets.append(pos)
            pos += len(line)
        return offsets

    @staticmethod
    def _opening_triple(line: str) -> str | None:
        """The triple quote a line opens without closing, if any."""
        return next((quote for quote in ('"""', "'''") if line.count(quote) % 2), None)

    @classmethod
    def _signature_end(cls, content: str, open_paren: int) -> int:
        """The offset just past a ``def`` signature's closing colon.

        Brackets, strings and comments are skipped, so a default or
        annotation holding ``):`` cannot end the signature early. Falls
        back to the opening paren when no colon is found.
        """
        depth = 0
        i = open_paren
        while i < len(content):
            char = content[i]
            if char in "\"'":
                i = cls._string_end(content, i)
                continue
            if char == "#":
                newline = content.find("\n", i)
                i = len(content) if newline == -1 else newline
                continue
            depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(char, 0)
            if char == ":" and depth == 0:
                return i + 1
            i += 1
        return open_paren

    @staticmethod
    def _string_end(content: str, start: int) -> int:
        """The offset just past the string literal starting at ``start``."""
        quote = (
            content[start] * 3 if content.startswith(content[start] * 3, start) else content[start]
        )
        i = start + len(quote)
        while i < len(content) and not content.startswith(quote, i):
            i += 2 if content[i] == "\\" else 1
        return i + len(quote)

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
