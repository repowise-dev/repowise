"""Special handlers for non-tree-sitter file formats.

These parsers use plain text/regex/YAML parsing rather than tree-sitter because
the formats are simple enough (Dockerfile, Makefile) or require domain-specific
libraries (OpenAPI via PyYAML).

Each handler produces a fully-populated ParsedFile — the same output model as
the tree-sitter parsers — so the rest of the pipeline treats them identically.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Sequence
from functools import lru_cache
from pathlib import Path

import structlog

from .models import FileInfo, Import, ParsedFile, Symbol

log = structlog.get_logger(__name__)


# Language tags routed to parse_special by the parser. Kept here, next to
# the handler table, so the two can't drift apart.
SPECIAL_HANDLER_LANGUAGES = frozenset({"openapi", "dockerfile", "makefile", "sql"})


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
                    id=f"{file_info.path}::{name}",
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
                id=f"{file_info.path}::{target}",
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
    "PROC": "function",  # sqlglot's tsql reader keeps the short form as the kind
}

# In T-SQL, GO is a client-side batch separator (sqlcmd accepts an optional
# repeat count), not a statement, and sqlglot does not split on it. A leading
# IF ... DROP guard then parses as one generic Command that swallows the rest
# of the file, so a GO-separated script yields zero symbols (issue #7631).
_TSQL_GO_LINE = re.compile(r"(?im)^\s*go(?:\s+\d+)?\s*$")

# A routine body sqlglot cannot fully parse still degrades to a Command whose
# text starts with the routine's head, so the symbol can come from the head.
# Name parts may be bracketed (the form SSMS generates, [dbo].[usp_x]) and
# qualified with up to three parts (database.schema.name).
_TSQL_NAME_PART = r"(?:\[[^\]\n]+\]|[A-Za-z_][\w$#]*)"
_TSQL_ROUTINE_HEAD = re.compile(
    r"^\s*CREATE\s+(?:OR\s+ALTER\s+)?(PROC|PROCEDURE|FUNCTION)\s+"
    rf"({_TSQL_NAME_PART}(?:\.{_TSQL_NAME_PART}){{0,2}})",
    re.IGNORECASE,
)


def _tsql_unquote_name(part: str) -> str:
    """Strip the SSMS bracket quoting from one name part."""
    if len(part) >= 2 and part.startswith("[") and part.endswith("]"):
        return part[1:-1]
    return part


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


def _tsql_batches(text: str) -> list[tuple[str, int, int]]:
    """Split *text* on GO separator lines into (batch, start_line, end_line)
    tuples. Returns [] when the text holds no GO line, so the caller keeps its
    single-script path. Empty segments (the text between two adjacent GOs)
    are dropped."""
    if not _TSQL_GO_LINE.search(text):
        return []
    batches: list[tuple[str, int, int]] = []
    start = 0
    start_line = 1
    for match in _TSQL_GO_LINE.finditer(text):
        segment = text[start : match.start()]
        if segment.strip():
            batches.append((segment, start_line, _segment_end_line(segment, start_line)))
        start = match.end()
        start_line = text.count("\n", 0, start) + 1
    tail = text[start:]
    if tail.strip():
        batches.append((tail, start_line, _segment_end_line(tail, start_line)))
    return batches


def _segment_end_line(segment: str, start_line: int) -> int:
    """The line number of the segment's last content line (its trailing
    newline belongs to the separator that follows, not to the segment)."""
    lines = segment.count("\n")
    if segment.endswith("\n"):
        lines -= 1
    return start_line + lines


def _extract_sql_symbols(file_info: FileInfo, text: str) -> tuple[list[Symbol], list[str]]:
    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        return [], ["sqlglot not installed"]

    # sqlglot warns per statement it falls back to a generic Command for
    # (procedural bodies, vendor syntax); routine here, so keep it quiet.
    import logging

    logging.getLogger("sqlglot").setLevel(logging.ERROR)

    dialect = _sql_dialect_for(file_info)
    symbols: list[Symbol] = []
    segments: Sequence[tuple[str, int, int | None]]
    try:
        if dialect == "tsql":
            # GO-separated scripts parse batch by batch; a lone script is one
            # segment so its routines also get a real end_line.
            segments = _tsql_batches(text) or [(text, 1, _segment_end_line(text, 1))]
        else:
            segments = [(text, 1, None)]
        for segment, seg_start_line, seg_end_line in segments:
            statements = sqlglot.parse(
                segment,
                read=dialect,
                error_level=sqlglot.ErrorLevel.IGNORE,
            )
            cursor = 0
            for stmt in statements:
                if isinstance(stmt, exp.Create):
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
                elif isinstance(stmt, exp.Command):
                    # An unparseable routine body degrades to a Command whose
                    # text still starts with the CREATE head: recover the
                    # routine's symbol from that head (tsql only).
                    if dialect != "tsql":
                        continue
                    head = _TSQL_ROUTINE_HEAD.match(stmt.sql())
                    if head is None:
                        continue
                    kind_text = head.group(1).upper()
                    kind = _SQL_SYMBOL_KINDS.get(kind_text)
                    if kind is None:
                        continue
                    parts = [_tsql_unquote_name(p) for p in head.group(2).split(".")]
                    name = parts[-1]
                    qualified = ".".join(parts)
                    signature = f"{kind_text} {qualified}"
                else:
                    continue

                # Locate inside the segment: a name the earlier batches
                # mention (a drop guard, a comment) must not capture the
                # symbol's line.
                line, cursor = _locate_line(segment, name, cursor)
                start_line = seg_start_line + line - 1
                # Only routines span to their batch's last line; tables and
                # views are single statements, so end == start keeps their
                # spans from overlapping in a multi-statement batch.
                end_line = (
                    seg_end_line if seg_end_line is not None and kind == "function" else start_line
                )
                symbols.append(
                    Symbol(
                        id=f"{file_info.path}::{qualified}",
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
    except Exception as exc:
        # Tokenizer errors and dialect-specific syntax sqlglot can't
        # recover from: degrade the file to passthrough behaviour.
        return [], [f"SQL parse error: {exc}"]

    return symbols, []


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
