"""Special handlers for non-tree-sitter file formats.

These parsers use plain text/regex/YAML parsing rather than tree-sitter because
the formats are simple enough (Dockerfile, Makefile) or require domain-specific
libraries (OpenAPI via PyYAML).

Each handler produces a fully-populated ParsedFile — the same output model as
the tree-sitter parsers — so the rest of the pipeline treats them identically.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from functools import lru_cache
from pathlib import Path

import structlog

from .cobol.bms import parse_bms_file
from .cobol.csd import parse_csd_file
from .cobol.jcl import parse_jcl_file
from .models import FileInfo, Import, ParsedFile, Symbol
from .salesforce_flow import parse_flow_file
from .salesforce_schema import parse_object_metadata
from .salesforce_soql import parse_soql_file
from .symbol_identity import make_symbol_id

log = structlog.get_logger(__name__)


# Language tags routed to parse_special by the parser. Kept here, next to
# the handler table, so the two can't drift apart.
SPECIAL_HANDLER_LANGUAGES = frozenset(
    {
        "openapi",
        "dockerfile",
        "makefile",
        "sql",
        "salesforce_flow",
        "salesforce_object",
        "soql",
        "jcl",
        "bms",
        "csd",
    }
)


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def parse_special(file_info: FileInfo, source: bytes, lang: str) -> ParsedFile:
    """Route to the correct special handler based on language tag."""
    handler: Callable[[FileInfo, bytes], ParsedFile] = {
        "openapi": _parse_openapi,
        "dockerfile": _parse_dockerfile,
        "makefile": _parse_makefile,
        "sql": _parse_sql,
        "salesforce_flow": parse_flow_file,
        "salesforce_object": parse_object_metadata,
        "soql": parse_soql_file,
        "jcl": parse_jcl_file,
        "bms": parse_bms_file,
        "csd": parse_csd_file,
    }.get(lang, _parse_unknown)
    try:
        return handler(file_info, source)
    except Exception as exc:
        log.warning("Special handler failed", path=file_info.path, error=str(exc))
        return _empty(file_info, parse_errors=[str(exc)])


# ---------------------------------------------------------------------------
# OpenAPI handler
# ---------------------------------------------------------------------------


def _parse_openapi(file_info: FileInfo, source: bytes) -> ParsedFile:
    """Parse OpenAPI 2 / 3 YAML or JSON specs."""
    try:
        import yaml  # pyyaml, already in dependencies
    except ImportError:
        return _empty(file_info, parse_errors=["pyyaml not installed"])

    try:
        data = yaml.safe_load(source.decode("utf-8", errors="replace"))
    except Exception as exc:
        return _empty(file_info, parse_errors=[f"YAML parse error: {exc}"])

    if not isinstance(data, dict):
        return _empty(file_info, parse_errors=["Not a YAML mapping"])

    # Confirm it's an OpenAPI/Swagger spec
    if "openapi" not in data and "swagger" not in data:
        return _empty(file_info, parse_errors=["Not an OpenAPI/Swagger spec"])

    symbols: list[Symbol] = []
    _title = (data.get("info") or {}).get("title", file_info.path)

    paths = data.get("paths") or {}
    for path, methods in paths.items():
        if not isinstance(methods, dict):
            continue
        for method, spec in methods.items():
            if method.lower() in ("get", "post", "put", "patch", "delete", "head", "options"):
                op_id = (spec or {}).get("operationId", f"{method.upper()} {path}")
                summary = (spec or {}).get("summary")
                symbols.append(
                    Symbol(
                        id=f"{file_info.path}::{op_id}",
                        name=op_id,
                        qualified_name=op_id,
                        kind="function",
                        signature=f"{method.upper()} {path}",
                        start_line=1,
                        end_line=1,
                        docstring=summary,
                        visibility="public",
                        language="openapi",
                    )
                )

    # Components / schemas as type symbols
    components = (data.get("components") or {}).get("schemas") or (data.get("definitions") or {})
    for schema_name in components:
        symbols.append(
            Symbol(
                id=f"{file_info.path}::{schema_name}",
                name=schema_name,
                qualified_name=schema_name,
                kind="type_alias",
                signature=f"schema {schema_name}",
                start_line=1,
                end_line=1,
                docstring=None,
                visibility="public",
                language="openapi",
            )
        )

    return ParsedFile(
        file_info=file_info,
        symbols=symbols,
        imports=[],
        exports=[s.name for s in symbols],
        docstring=str(data.get("info", {}).get("description", "")) or None,
        parse_errors=[],
    )


# ---------------------------------------------------------------------------
# Dockerfile handler
# ---------------------------------------------------------------------------

_FROM_RE = re.compile(r"^\s*FROM\s+([^\s]+)", re.IGNORECASE)
_COPY_RE = re.compile(r"^\s*COPY\s+", re.IGNORECASE)
_RUN_RE = re.compile(r"^\s*RUN\s+", re.IGNORECASE)
_ENTRYPOINT_RE = re.compile(r"^\s*(?:ENTRYPOINT|CMD)\s+(.+)", re.IGNORECASE)
_EXPOSE_RE = re.compile(r"^\s*EXPOSE\s+(\d+)", re.IGNORECASE)
_ENV_RE = re.compile(r"^\s*ENV\s+(\w+)", re.IGNORECASE)
_ARG_RE = re.compile(r"^\s*ARG\s+(\w+)", re.IGNORECASE)
# ``FROM [--platform=...] image AS name``: the name ``docker build --target`` takes.
_STAGE_RE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*\S+\s+AS\s+(\S+)", re.IGNORECASE)


def iter_docker_stages(text: str) -> Iterator[str]:
    """Yield the named build stages a Dockerfile declares, in order.

    The Dockerfile counterpart of :func:`iter_make_targets`: the names a reader
    can pass to ``docker build --target``. An unnamed ``FROM`` declares none.
    """
    for line in text.splitlines():
        m = _STAGE_RE.match(line)
        if m:
            yield m.group(1)


def _parse_dockerfile(file_info: FileInfo, source: bytes) -> ParsedFile:
    text = source.decode("utf-8", errors="replace")
    lines = text.splitlines()
    imports: list[Import] = []
    symbols: list[Symbol] = []

    for lineno, line in enumerate(lines, start=1):
        line_stripped = line.strip()
        if not line_stripped or line_stripped.startswith("#"):
            continue

        # FROM → import
        m = _FROM_RE.match(line)
        if m:
            image = m.group(1)
            imports.append(
                Import(
                    raw_statement=line.strip(),
                    module_path=image,
                    imported_names=[image],
                    is_relative=False,
                    resolved_file=None,
                )
            )
            continue

        # ENTRYPOINT / CMD → entry-point symbol
        m = _ENTRYPOINT_RE.match(line)
        if m:
            name = "entrypoint" if "ENTRYPOINT" in line.upper() else "cmd"
            symbols.append(
                Symbol(
                    id=make_symbol_id(file_info.path, name),
                    name=name,
                    qualified_name=name,
                    kind="function",
                    signature=line.strip(),
                    start_line=lineno,
                    end_line=lineno,
                    docstring=None,
                    visibility="public",
                    language="dockerfile",
                )
            )
            continue

        # EXPOSE → constant
        m = _EXPOSE_RE.match(line)
        if m:
            port = m.group(1)
            symbols.append(
                Symbol(
                    id=f"{file_info.path}::EXPOSE_{port}",
                    name=f"EXPOSE_{port}",
                    qualified_name=f"port_{port}",
                    kind="constant",
                    signature=line.strip(),
                    start_line=lineno,
                    end_line=lineno,
                    docstring=None,
                    visibility="public",
                    language="dockerfile",
                )
            )

    return ParsedFile(
        file_info=file_info,
        symbols=symbols,
        imports=imports,
        exports=[],
        docstring=None,
        parse_errors=[],
    )


# ---------------------------------------------------------------------------
# Makefile handler
# ---------------------------------------------------------------------------

# Matches: target_name: [prerequisites...]
#
# The colon is followed by a negative lookahead rather than a consumed
# non-``=`` character. Consuming one required something to follow the
# colon on the same line, so a target declared with no prerequisites ---
# ``build:`` on its own line, the commonest form there is --- matched
# nothing and never became a symbol. The lookahead still rejects the
# ``:=`` assignment operator, which is all the character was there for.
_TARGET_RE = re.compile(r"^([a-zA-Z0-9_][a-zA-Z0-9_\-./ \t]*?)\s*:(?!=)")

# One rule may declare several targets: ``test lint:`` is valid and common.
# The capture above is non-greedy and admits spaces, so the whole left-hand
# side arrives here to be split.
_TARGET_SEP_RE = re.compile(r"[ \t]+")
_INCLUDE_RE = re.compile(r"^include\s+(.+)", re.IGNORECASE)
_PHONY_RE = re.compile(r"^\.PHONY\s*:\s*(.+)")


def iter_make_targets(text: str) -> Iterator[tuple[str, int]]:
    """Yield ``(target name, 1-indexed line)`` for every target *text* declares.

    Public because the target vocabulary of a Makefile is asked for in more
    than one place: this handler turns them into graph symbols, and the
    documentation drift detector checks a documented ``make <target>`` against
    them. A second regex would drift --- the character class here deliberately
    admits ``.``, ``-`` and ``/``, so a directory-style target like
    ``docs/build`` is a target rather than an unrecognised string.

    One rule may declare several targets (``test lint:``); each is yielded
    separately. Dot-prefixed directives (``.PHONY``, ``.SUFFIXES``) are not
    targets and are skipped, as are comments and blank lines.
    """
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _TARGET_RE.match(line)
        if not m:
            continue
        for name in _TARGET_SEP_RE.split(m.group(1).strip()):
            # Dot-prefixed directives (``.PHONY``, ``.SUFFIXES``) are not
            # targets.
            if name and not name.startswith("."):
                yield name, lineno


def _parse_makefile(file_info: FileInfo, source: bytes) -> ParsedFile:
    text = source.decode("utf-8", errors="replace")
    lines = text.splitlines()
    symbols: list[Symbol] = []
    imports: list[Import] = []
    phony_targets: set[str] = set()

    # First pass: collect .PHONY targets
    for line in lines:
        m = _PHONY_RE.match(line)
        if m:
            phony_targets.update(m.group(1).split())

    for target, lineno in iter_make_targets(text):
        symbols.append(
            Symbol(
                id=make_symbol_id(file_info.path, target),
                name=target,
                qualified_name=target,
                kind="function",
                signature=f"{target}:",
                start_line=lineno,
                end_line=lineno,
                docstring=None,
                visibility="public",
                language="makefile",
            )
        )

    # Includes are scanned separately: a line is either a target or an
    # include, and ``iter_make_targets`` already skipped the ones it claimed.
    for line in lines:
        if _TARGET_RE.match(line):
            continue

        m = _INCLUDE_RE.match(line)
        if m:
            include_path = m.group(1).strip()
            imports.append(
                Import(
                    raw_statement=line.strip(),
                    module_path=include_path,
                    imported_names=[],
                    is_relative=True,
                    resolved_file=None,
                )
            )

    return ParsedFile(
        file_info=file_info,
        symbols=symbols,
        imports=imports,
        exports=[s.name for s in symbols],
        docstring=None,
        parse_errors=[],
    )


# ---------------------------------------------------------------------------
# SQL handler (sqlglot)
# ---------------------------------------------------------------------------

# sqlglot Create.kind → repowise SymbolKind. Tables and views are the
# "classes" of a schema (columns in the signature); routines are functions.
# INDEX / TRIGGER / SCHEMA / DATABASE are deliberately not symbols.
_SQL_SYMBOL_KINDS = {
    "TABLE": "class",
    "VIEW": "class",
    "MATERIALIZED VIEW": "class",
    "FUNCTION": "function",
    "PROCEDURE": "function",
    # sqlglot's tsql reader keeps the short form as the Create kind.
    "PROC": "function",
}

# T-SQL batch separator: a line holding only GO, an optional repeat count
# (``GO 2``), and an optional comment, as sqlcmd accepts. GO is client-tool
# syntax, not a statement, and sqlglot does not split on it.
_TSQL_GO_RE = re.compile(r"^\s*GO(?:\s+\d+)?\s*(?:--.*)?$", re.IGNORECASE)

# Head of a routine definition sqlglot reduced to a generic Command (an
# ALTER PROCEDURE, or a CREATE whose body it could not fully parse). The
# command text still starts with the definition head, so the routine's
# symbol can be recovered from it: keyword, then a possibly
# schema-qualified, possibly bracket-quoted name.
_SQL_ROUTINE_HEAD_RE = re.compile(
    r"^\s*(?:CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?(PROC|PROCEDURE|FUNCTION)\s+"
    r"((?:(?:\[[^\]]+\]|[^\s.\[\](;]+)\s*\.\s*)*(?:\[[^\]]+\]|[^\s.\[\](;]+))",
    re.IGNORECASE,
)

_SIGNATURE_MAX = 300


def _parse_sql(file_info: FileInfo, source: bytes) -> ParsedFile:
    """Parse .sql files: dbt ref()/source() imports plus DDL symbols.

    Imports come from the same regex extractor the lightweight tier uses,
    so dbt lineage survives even when sqlglot can't parse the file (dbt
    models are Jinja templates, so sqlglot failure is the expected case
    there, and models carry no DDL symbols anyway). Symbol extraction is
    best-effort: any parse problem degrades to the pre-handler passthrough
    behaviour (no symbols), never a crash.
    """
    text = source.decode("utf-8", errors="replace")

    from .lightweight_imports.sql import extract_dbt_imports

    imports = extract_dbt_imports(text)
    symbols, parse_errors = _extract_sql_symbols(file_info, text)

    return ParsedFile(
        file_info=file_info,
        symbols=symbols,
        imports=imports,
        exports=[s.name for s in symbols],
        docstring=None,
        parse_errors=parse_errors,
    )


def _tsql_line_end_state(line: str, state: str, block_depth: int) -> tuple[str, int]:
    """Lexical state at the end of one T-SQL *line*, given the state it
    started in: ``normal``, ``string``, ``bracket``/``quote`` (quoted
    identifiers), or ``block`` (a /* */ comment, which nests in T-SQL).
    Only enough of the lexer to know whether the next line is code."""
    i = 0
    while i < len(line):
        pair = line[i : i + 2]
        if state == "normal":
            if pair == "--":
                break  # line comment: the rest is not code
            if pair == "/*":
                state, block_depth, i = "block", 1, i + 2
            elif line[i] == "'":
                state, i = "string", i + 1
            elif line[i] == "[":
                state, i = "bracket", i + 1
            elif line[i] == '"':
                state, i = "quote", i + 1
            else:
                i += 1
        elif state == "block":
            if pair == "/*":
                block_depth, i = block_depth + 1, i + 2
            elif pair == "*/":
                block_depth, i = block_depth - 1, i + 2
                if block_depth == 0:
                    state = "normal"
            else:
                i += 1
        else:
            closer = {"string": "'", "bracket": "]", "quote": '"'}[state]
            if pair == closer * 2:  # '' / ]] / "" is an escaped closer
                i += 2
            elif line[i] == closer:
                state, i = "normal", i + 1
            else:
                i += 1
    return state, block_depth


def _split_tsql_batches(text: str) -> list[tuple[str, int, int]]:
    """Split a T-SQL script on ``GO`` batch-separator lines.

    Returns ``(batch text, first line, last non-blank line)`` per batch,
    line numbers 1-indexed in the whole file, so symbol lines stay right
    when each batch is parsed on its own. Parsed whole, a script whose
    first batch sqlglot cannot read (a drop guard, say) comes back as one
    generic Command swallowing every later batch, and no CREATE in the
    file becomes a symbol. A ``GO`` line inside a string literal or block
    comment is content, not a separator, and does not split.
    """
    batches: list[tuple[str, int, int]] = []
    lines: list[str] = []
    first_line = 1
    last_content_line = 1
    state, block_depth = "normal", 0
    # Split only on \n: splitlines also breaks on \f, U+2028 etc.,
    # which would drift batch line numbers from the file's real lines.
    raw_lines = text.split("\n")
    for lineno, raw in enumerate(raw_lines, start=1):
        if lineno == len(raw_lines) and not raw:
            break  # trailing newline: no extra line
        line = raw + "\n" if lineno < len(raw_lines) else raw
        if state == "normal" and _TSQL_GO_RE.match(line.rstrip("\r\n")):
            if lines:
                batches.append(("".join(lines), first_line, last_content_line))
                lines = []
            first_line = lineno + 1
            last_content_line = first_line
            continue
        lines.append(line)
        if line.strip():
            last_content_line = lineno
        state, block_depth = _tsql_line_end_state(line, state, block_depth)
    if lines:
        batches.append(("".join(lines), first_line, last_content_line))
    return batches


def _routine_head_symbol(
    file_info: FileInfo,
    stmt: object,
    batch_text: str,
    first_line: int,
    end_line: int | None,
    cursor: int,
) -> tuple[Symbol, int] | None:
    """Recover a routine symbol from a CREATE/ALTER Command's head.

    sqlglot has no ALTER PROCEDURE/FUNCTION node, and a CREATE whose body
    it cannot fully parse is likewise reduced to a generic Command. The
    command text still opens with the definition head, which is all a
    symbol needs. Anything else returns None.
    """
    from sqlglot import exp

    if not isinstance(stmt, exp.Command):
        return None
    verb = (stmt.this or "").upper() if isinstance(stmt.this, str) else ""
    if verb not in ("CREATE", "ALTER"):
        return None
    rest = stmt.args.get("expression")
    if not isinstance(rest, str):
        return None
    match = _SQL_ROUTINE_HEAD_RE.match(f"{verb}{rest}")
    if match is None:
        return None
    parts = [p.strip().strip('[]"`') for p in match.group(2).split(".")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    name = parts[-1]
    qualified = ".".join(parts[-2:])
    line, cursor = _locate_line(batch_text, name, cursor)
    start_line = first_line + line - 1
    return (
        Symbol(
            id=make_symbol_id(file_info.path, qualified),
            name=name,
            qualified_name=qualified,
            kind="function",
            signature=f"{match.group(1).upper()} {qualified}"[:_SIGNATURE_MAX],
            start_line=start_line,
            # None outside T-SQL: no batch bounds the body, so the head's
            # own line is all that is known.
            end_line=end_line if end_line is not None else start_line,
            docstring=None,
            visibility="public",
            language="sql",
        ),
        cursor,
    )


def _extract_sql_symbols(file_info: FileInfo, text: str) -> tuple[list[Symbol], list[str]]:
    try:
        from sqlglot import exp
    except ImportError:
        return [], ["sqlglot not installed"]

    from .sql_parse import parse_sql

    dialect = _sql_dialect_for(file_info)
    # Only T-SQL scripts are GO-separated; every other dialect keeps the
    # whole-file parse (and end_line = start_line) it had.
    batches = _split_tsql_batches(text) if dialect == "tsql" else [(text, 1, text.count("\n") + 1)]

    symbols: list[Symbol] = []
    parse_errors: list[str] = []
    for batch_text, first_line, batch_last_line in batches:
        if not batch_text.strip():
            continue
        try:
            statements = parse_sql(batch_text, dialect=dialect)
        except Exception as exc:
            # Tokenizer errors and dialect-specific syntax sqlglot can't
            # recover from: degrade this batch to passthrough behaviour
            # without losing the batches around it.
            parse_errors.append(f"SQL parse error: {exc}")
            continue

        cursor = 0
        for stmt in statements:
            if not isinstance(stmt, exp.Create):
                # A routine CREATE/ALTER sqlglot reduced to a Command
                # still yields its symbol from the definition head. Its
                # body runs to the batch's last line (a CREATE PROCEDURE
                # must be the first statement in its batch).
                recovered = _routine_head_symbol(
                    file_info,
                    stmt,
                    batch_text,
                    first_line,
                    batch_last_line if dialect == "tsql" else None,
                    cursor,
                )
                if recovered is not None:
                    symbol, cursor = recovered
                    symbols.append(symbol)
                continue
            kind = _SQL_SYMBOL_KINDS.get((stmt.kind or "").upper())
            if kind is None:
                continue

            target = stmt.this
            schema_node = target if isinstance(target, exp.Schema) else None
            name_node = schema_node.this if schema_node is not None else target
            if isinstance(name_node, exp.UserDefinedFunction):
                name_node = name_node.this  # CREATE FUNCTION wraps a Table node
            name = getattr(name_node, "name", "") or ""
            if not name:
                continue
            db = getattr(name_node, "db", "") or ""
            qualified = f"{db}.{name}" if db else name

            columns = (
                [c.name for c in schema_node.expressions if isinstance(c, exp.ColumnDef)]
                if schema_node is not None
                else []
            )
            kind_text = (stmt.kind or "").upper()
            signature = f"{kind_text} {qualified}"
            if columns:
                signature = f"{signature}({', '.join(columns)})"

            line, cursor = _locate_line(batch_text, name, cursor)
            start_line = first_line + line - 1
            # A routine's body runs to the end of its T-SQL batch; other
            # kinds keep end_line = start_line, as before.
            end_line = batch_last_line if dialect == "tsql" and kind == "function" else start_line
            symbols.append(
                Symbol(
                    id=make_symbol_id(file_info.path, qualified),
                    name=name,
                    qualified_name=qualified,
                    kind=kind,  # type: ignore[arg-type]
                    signature=signature[:_SIGNATURE_MAX],
                    start_line=start_line,
                    end_line=end_line,
                    docstring=None,
                    visibility="public",
                    language="sql",
                )
            )

    return symbols, parse_errors


def _locate_line(text: str, name: str, cursor: int) -> tuple[int, int]:
    """Best-effort line number: first whole-word occurrence of *name* at or
    after *cursor* (statements arrive in source order, so the cursor only
    moves forward). Falls back to line 1, matching the OpenAPI handler."""
    pattern = re.compile(rf"\b{re.escape(name)}\b")
    match = pattern.search(text, cursor) or pattern.search(text)
    if match is None:
        return 1, cursor
    return text.count("\n", 0, match.start()) + 1, match.end()


@lru_cache(maxsize=64)
def _read_sql_dialect(repo_root: str) -> str | None:
    """``sql_dialect`` from .repowise/config.yaml, validated against
    sqlglot's dialect registry. None → sqlglot's permissive default."""
    try:
        from ..repo_config import load_repo_config

        value = load_repo_config(Path(repo_root)).get("sql_dialect")
        if not value:
            return None
        from sqlglot.dialects.dialect import Dialect

        if Dialect.get(str(value).lower()) is None:
            log.warning("Unknown sql_dialect in config.yaml, ignoring", sql_dialect=value)
            return None
        return str(value).lower()
    except Exception:
        return None


def _sql_dialect_for(file_info: FileInfo) -> str | None:
    abs_posix = file_info.abs_path.replace("\\", "/")
    if abs_posix.endswith("/" + file_info.path):
        return _read_sql_dialect(abs_posix[: -len(file_info.path) - 1])
    return None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_unknown(file_info: FileInfo, source: bytes) -> ParsedFile:
    return _empty(file_info, parse_errors=[f"No special handler for {file_info.language}"])


def _empty(file_info: FileInfo, parse_errors: list[str] | None = None) -> ParsedFile:
    return ParsedFile(
        file_info=file_info,
        symbols=[],
        imports=[],
        exports=[],
        docstring=None,
        parse_errors=parse_errors or [],
    )
