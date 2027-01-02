"""Every site an agent edits to rename one symbol or update all its callers.

The graph says where to look (the definition, importers of its file, call
edges with their lines); the live files say what is there now. Each candidate
file is scanned for the symbol's bare name on a word boundary and every hit is
classified, so a stale graph line is dropped instead of served, and a hit the
graph never saw is still listed. ``complete`` is true only when nothing the
scan could not see may hold another site.
"""

from __future__ import annotations

import ast
import asyncio
import io
import json
import keyword
import logging
import os
import posixpath
import re
import tokenize
from collections import Counter
from collections.abc import Iterable
from functools import cached_property
from itertools import islice
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from repowise.core.code_origin import UNMAINTAINED_ORIGINS, path_origin
from repowise.core.fs_walk import PRUNED_DIRS, iter_glob
from repowise.core.ingestion.celery_jobs import START_METHODS
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.resolution_basis import GUESS_PHRASE, is_guess
from repowise.core.ingestion.symbol_identity import file_of_symbol, id_segment_name
from repowise.core.persistence.batches import chunked
from repowise.core.persistence.models import GraphEdge, GraphNode, Repository, WikiSymbol
from repowise.core.private_paths import NOT_SEARCHED, is_private_path
from repowise.core.pyparse import parse_python
from repowise.core.support_paths import DOC_EXTENSIONS, classification_token
from repowise.server._test_flags import FileTestFlags, file_test_flags
from repowise.server.mcp_server import _state
from repowise.server.mcp_server._budget import OmissionCollector, effective_char_budget
from repowise.server.mcp_server._c_masks import c_family_masks
from repowise.server.mcp_server._edit_sites_go import go_judge, go_target
from repowise.server.mcp_server._edit_sites_twins import Twin, Twins, sibling_twins
from repowise.server.mcp_server._enclosing import enclosing_at, enclosing_ranges
from repowise.server.mcp_server._helpers import (
    filter_edge_rows,
    filter_path_list,
    is_excluded,
    read_repo_file_text,
)
from repowise.server.mcp_server._meta import (
    _changed_files_between,
    _working_tree_dirty_paths,
    read_live_head,
    uncommitted_targets,
)
from repowise.server.mcp_server._search_scope import searched
from repowise.server.mcp_server._verify import _MIN_GATE_NAME_LEN, name_at_line, relocate_symbol

MAX_SITES = 200
MAX_TEXT_CHARS = 160
# Plain mentions kept per file when a collector can hold the rest: a mock-heavy
# test can name a symbol hundreds of times and bury its real callers.
MAX_REFERENCES_PER_FILE = 3
# A set this small comes back whole: the per-file cuts only keep one busy file
# from crowding out the rest of a large set.
SMALL_SET_LINES = 20
# Ceiling on files read per call, counted after the candidates are narrowed
# to those holding the name; past it the set is reported incomplete rather
# than read without bound.
MAX_FILES = 1000
# Ceiling on files the unscanned-name check reads; past it the holders it
# did not read are counted in a reason rather than read without bound.
_MAX_UNSCANNED_FILES = 100
# Ceiling on files the importer walk collects from the index (nothing is read).
MAX_IMPORTERS = 5000
# Share of the response budget one edit set may fill; the card keeps the rest.
_BLOCK_SHARE = 0.6
# The order a file lists its kinds in.
_BLOCK_KINDS = (
    "definition", "import", "call", "alias", "reference", "string", "reexport", "prose", "same_name",
    "doc",
)
_MAX_FILE_BYTES = 2_000_000
_MIN_CALL_CONFIDENCE = 0.7
_MEMBER_KINDS = frozenset({"method", "constructor", "property", "field"})
# Languages where using a symbol from another file takes an import naming that
# file or the symbol, so importers are every file that can use it. Elsewhere
# (same-package or namespace visibility) sites are listed but never complete,
# except in the directory-package languages below and in Rust, whose other
# uses are paths ending in the name.
_IMPORT_SCOPED_LANGUAGES = frozenset({"python", "typescript", "javascript"})
# Languages whose same-package files are found and scanned too, so the set
# can be complete: Go's package is its directory, a JVM package is every file
# declaring it (any of these languages can share it).
_DIRECTORY_PACKAGE_LANGUAGES = frozenset({"go", "java", "kotlin"})
_JVM = ("java", "kotlin", "scala", "groovy")
_JVM_EXTENSIONS = REGISTRY.extensions_for(_JVM)
# Where a binary name stands without its package too: a build file's test list.
_BARE_BINARY_NAME_EXTENSIONS = _JVM_EXTENSIONS | {".xml"}
# Folders that hold a file of any package, or of none.
_SOURCE_ROOTS = frozenset({"", "src", *_JVM})
_JVM_TYPE_KINDS = frozenset({"class", "interface", "enum", "record", "object", "trait"})
_PACKAGE_LINE = re.compile(r"^\s*package\s+([\w.]+)")
_JVM_NAME = re.compile(r'^\s*@file\s*:\s*JvmName\s*\(\s*"(\w+)"')
_PYTHON_EXTENSIONS = REGISTRY.extensions_for(("python",))
# A statement that brings a name into a file, in the languages the graph
# resolves imports for. Continuation lines are found by bracket balance.
_IMPORT_START = re.compile(
    r"^\s*(?:from\s+\S+\s+import\b|import\b|export\s.*\bfrom\b|export\s*\{|using\b|use\b"
    r"|#\s*include\b|(?:const|let|var)\s.*\brequire\s*\()"
)
# A statement that can hand a local name to other files: export lists, default
# exports, CommonJS export assignments and Python ``__all__``.
_EXPORT_START = re.compile(
    r"^\s*(?:export\s*(?:\{|\*|default\b)|(?:module\.)?exports\b|__all__\b)"
)
_CJS_EXPORT = re.compile(r"\bmodule\.exports\b|(?<![\w$.])exports\.")
_EXPORT_LINE = re.compile(r"^\s*export\b")
_CALL_AFTER = re.compile(r"\s*(?:\?\.)?\(")
# Uses of a name that cannot hand its binding on: a call, a member access,
# ``new name`` and a JSX tag.
_LOCAL_USE_AFTER = re.compile(r"\s*(?:\(|\?\.|\.(?!\.))")
_LOCAL_USE_BEFORE = re.compile(r"(?:\bnew\s+|</?)$")
# The call forms of the indexed languages, so a line that only mentions a
# callee (prose, a field, a type) is not served as its call. Brackets or type
# arguments after it (``f(``, ``f?.(``, ``f!(``, ``f[``, ``f {``, ``f<T>(``), a
# reference, decorator or Lisp form before it (``T::f``, ``@f``, ``(f``), or a
# bracketless command call at the head of an expression (``run "$x"``).
_CALL_FORM_AFTER = re.compile(r"\s*(?:\?\.|[?!])?\s*[(\[{]|(?:::)?<")
_CALL_FORM_BEFORE = re.compile(r"(?:::|[@(])$")
# Ceiling: a bracketless call on a receiver (Ruby ``obj.foo arg``) is not read
# as a call, so its call line is dropped; widen here if that gap shows up.
_COMMAND_HEAD = re.compile(
    r"(?:^|[=;&|,>!`]|\$\(|\b(?:if|then|do|else|elif|while|until|return|exec|perform))\s*$",
    re.IGNORECASE,
)
_COMMAND_ARGS = re.compile(r"\s+[^\s=:;,.)\]}|&<>+*/%-]|\s*[;.]?\s*$")

_log = logging.getLogger("repowise.mcp.references")


def _bare_name(node: GraphNode) -> str:
    return id_segment_name((node.name or node.node_id).split("::")[-1].split(".")[-1])


def _import_lines(lines: list[str], start: re.Pattern[str] = _IMPORT_START) -> set[int]:
    """1-based line numbers that belong to a statement opening with *start*."""
    out: set[int] = set()
    i = 0
    while i < len(lines):
        if not start.match(lines[i]):
            i += 1
            continue
        depth = 0
        while i < len(lines):
            text = lines[i]
            out.add(i + 1)
            depth += sum(text.count(c) for c in "({[") - sum(text.count(c) for c in ")}]")
            i += 1
            if depth <= 0 and not text.rstrip().endswith("\\"):
                break
    return out


# The module a statement imports from: a quoted path, a Python ``from``
# module, or a bare ``import`` / ``use`` target.
_IMPORT_SOURCE = re.compile(
    r"""\bfrom\s+["'`]([^"'`\n]+)["'`]|\brequire\s*\(\s*["'`]([^"'`\n]+)["'`]"""
    r"""|^\s*from\s+([\w.]+)\s+import\b|^\s*import\s+["'`]([^"'`\n]+)["'`]"""
)


#: How far from an import site its statement's head and module line are looked for.
_IMPORT_SCAN_LINES = 200


def _import_source(lines: list[str], n: int) -> str | None:
    """The module the multi-line import statement holding line *n* names.

    ``None`` when line *n* names it already (the reader sees it) or the
    statement names no module.
    """
    if _IMPORT_SOURCE.search(lines[n - 1]):
        return None
    floor = max(-1, n - _IMPORT_SCAN_LINES)
    head = next((i for i in range(n - 1, floor, -1) if _IMPORT_START.match(lines[i])), None)
    return None if head is None else _statement_module(lines, head, n)


def _statement_module(lines: list[str], head: int, n: int) -> str | None:
    """The module named by the statement opening at index *head* and holding line *n*."""
    depth = 0
    for i in range(head, min(len(lines), n + _IMPORT_SCAN_LINES)):
        if i > head and i >= n and _IMPORT_START.match(lines[i]):
            return None  # the next statement: an unbalanced bracket never closed this one
        if m := _IMPORT_SOURCE.search(lines[i]):
            return next(g for g in m.groups() if g)
        depth += sum(lines[i].count(c) for c in "({[") - sum(lines[i].count(c) for c in ")}]")
        if depth <= 0 and i >= n - 1:
            return None
    return None


def _site(rel: str, n: int, kind: str, lines: list[str]) -> dict[str, Any]:
    """One edit site; a wrapped import line also names the module it imports from."""
    site: dict[str, Any] = {"path": rel, "line": n, "kind": kind, "text": lines[n - 1].strip()[:MAX_TEXT_CHARS]}
    if kind == "import" and (source := _import_source(lines, n)):
        site["from"] = source
    return site


def _read_lines(root: Path, rel: str) -> list[str] | None:
    try:
        abs_path = (root / rel).resolve()
        abs_path.relative_to(root.resolve())
        if abs_path.stat().st_size > _MAX_FILE_BYTES:
            return None
    except (OSError, ValueError):
        return None
    text = read_repo_file_text(root, rel, allow_extracted=False)
    if text is None:
        return None
    # A byte order mark is no part of the first line: it hides an import there.
    text = text.removeprefix("\ufeff")
    # Only a newline ends a line: splitlines() also splits on form feeds and
    # other separators, which would shift every line number after them.
    return [line.removesuffix("\r") for line in text.removesuffix("\n").split("\n")]


#: What a caller row says of the lines its call stands on.
CALL_LINE_FIELDS = ("call_line", "call_lines_total")


def call_line_fields(lines_json: str | None) -> dict[str, int]:
    """``call_line``, the earliest line in an edge's ``call_lines_json``, and
    ``call_lines_total`` where the caller calls on several; empty when it records none."""
    try:
        lines = {n for n in map(int, json.loads(lines_json or "[]")) if n > 0}
    except (TypeError, ValueError):
        return {}
    if not lines:
        return {}
    several = {"call_lines_total": len(lines)} if len(lines) > 1 else {}
    return {"call_line": min(lines), **several}


def drop_call_line(row: dict[str, Any]) -> None:
    """Take back what *row* says of its call lines, where the live file was not read or moved."""
    for key in CALL_LINE_FIELDS:
        row.pop(key, None)


def _word(name: str) -> re.Pattern[str]:
    """*name* as a whole identifier."""
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")


class _Spelling(NamedTuple):
    """How live files spell a symbol's name."""

    #: In the languages that write a binary name without its package.
    source: re.Pattern[str]
    #: In every other file.
    other: re.Pattern[str]

    def of(self, rel: str) -> re.Pattern[str]:
        bare = PurePosixPath(rel).suffix in _BARE_BINARY_NAME_EXTENSIONS
        return self.source if bare else self.other


def _spelling(node: GraphNode) -> _Spelling:
    """*node*'s name as a whole identifier and, for a JVM type, as its part of a
    binary name (``pkg.Outer$Inner``, ``pkg.Outer$*``), which reflection configs,
    shrinker rules and ``Class.forName`` write.

    A nested type is read only behind its own outer type. ``Outer$name`` is also a
    variable in a shell or PHP string and a name in JavaScript, so outside JVM
    source the outer type must follow its package, read as the folder it is in, or
    a wildcard. In JVM source, where Kotlin has such strings, a bare one must stand
    before a name shaped like a type, a wildcard or a number.
    """
    name = _bare_name(node)
    word = _word(name)
    path = PurePosixPath(node.file_path)
    if node.kind not in _JVM_TYPE_KINDS or path.suffix not in _JVM_EXTENSIONS:
        return _Spelling(word, word)
    n = re.escape(name)
    # Kotlin strings and regexes escape the dollar, regexes the dot too.
    package = r"\w" if path.parent.name in _SOURCE_ROOTS else rf"\b{re.escape(path.parent.name)}"
    after = [before + dot for before in (package, r"\*") for dot in (r"[./]", r"\\\.")]
    dollar = r"\\{0,2}\$"
    other = [word.pattern, *(rf"(?<={a}){n}(?={dollar}[\w*$\"'])" for a in after)]
    source = [rf"(?<![\w$]){n}(?={dollar}(?:[A-Z]\w*[a-z]|\*|\d))"]
    owners = node.node_id.split("::")[1:-1]
    if owners:
        owner = re.escape(id_segment_name(owners[-1]))
        for dollar in (r"\$", r"\\\$", r"\\\\\$"):
            other += [rf"(?<={a}{owner}{dollar}){n}(?!\w)" for a in (*after, r"\w\$")]
            source.append(rf"(?<=\b{owner}{dollar}){n}(?!\w)")
    return _Spelling(re.compile("|".join(other + source)), re.compile("|".join(other)))


def _renames(
    lines: list[str], name: str, imports: set[int], python: bool
) -> tuple[set[str], set[str]]:
    """``(every name *name* is renamed to, those bound by an import)`` in this file."""
    esc = re.escape(name)
    word = _word(name)
    as_rename = re.compile(rf"(?<![\w$.]){esc}\s+as\s+([\w$]+)")
    # ``{ name: other } = require(...)`` or a destructured import; a ternary's
    # ``name : other`` is excluded, anything else colon-shaped counts.
    colon_rename = re.compile(rf"(?<![\w$.?]){esc}\s*:\s*([A-Za-z_$][\w$]*)")
    ternary = re.compile(rf"\?[^:]*(?<![\w$]){esc}\s*:")
    aliases: set[str] = set()
    # Aliases bound by an import; a rename anywhere else is always a hole.
    imported: set[str] = set()
    for n, text in enumerate(lines, 1):
        if not word.search(text):
            continue
        found = [m.group(1) for m in as_rename.finditer(text)] if n in imports else []
        if not python and not ternary.search(text):
            found += [m.group(1) for m in colon_rename.finditer(text)]
        aliases.update(found)
        if n in imports:
            imported.update(found)
    # ``name as default`` is a default export, and ``name as name`` keeps the name.
    aliases.discard("default")
    aliases.discard(name)
    return aliases, aliases & imported


#: What follows a task's name where it is queued: ``sync_users.delay(1)``.
_JOB_START_AFTER = re.compile(rf"\.(?:{'|'.join(sorted(START_METHODS))})\s*\(")


def _starts(text: str, name: str) -> bool:
    """Whether *text* queues *name* as a job."""
    return any(_JOB_START_AFTER.match(text, m.end()) for m in _word(name).finditer(text))


def _calls(text: str, name: str) -> bool:
    """Whether *text* uses *name* in one of the call forms above."""
    return any(
        _CALL_FORM_AFTER.match(text, m.end())
        or _CALL_FORM_BEFORE.search(text, 0, m.start())
        or _LOCAL_USE_BEFORE.search(text, 0, m.start())
        or (_COMMAND_HEAD.search(text, 0, m.start()) and _COMMAND_ARGS.match(text, m.end()))
        for m in _word(name).finditer(text)
    )


def _call_texts(
    root: Path,
    wanted: dict[str, set[tuple[Any, ...]]],
    defs: dict[str, set[tuple[Any, ...]]],
) -> tuple[dict[tuple[str, int, str, bool], str], set[tuple[str, int, str]]]:
    """``(file, line, name, starts) -> text`` for each line that still calls *name* or
    its import alias (queues it as a job where *starts*), and the *defs*
    ``(file, line, name)`` whose live line no longer defines *name*. A file that cannot
    be read answers neither."""
    out: dict[tuple[str, int, str, bool], str] = {}
    moved: set[tuple[str, int, str]] = set()
    for rel in wanted.keys() | defs.keys():
        lines = _read_lines(root, rel)
        if lines is None:
            continue
        moved.update(
            (rel, n, name) for n, name in defs.get(rel, ()) if not name_at_line(lines, name, n)
        )
        imports: set[int] | None = None
        for n, name, starts in wanted.get(rel, ()):
            if not 0 < n <= len(lines):
                continue
            text = lines[n - 1]
            runs = _starts if starts else _calls
            if not runs(text, name):
                if imports is None:
                    imports = _import_lines(lines)
                python = Path(rel).suffix in _PYTHON_EXTENSIONS
                _, local = _renames(lines, name, imports, python)
                if not any(runs(text, a) for a in local):
                    continue
            out[(rel, n, name, starts)] = text.strip()[:MAX_TEXT_CHARS]
    return out, moved


def _leaf(symbol_id: str) -> str:
    return id_segment_name(symbol_id.split("::")[-1].split(".")[-1])


def _row_checks(
    rows: list[dict[str, Any]], callee_id: str | None
) -> tuple[dict[int, tuple[str, int, str, bool]], dict[int, tuple[str, int, str]]]:
    """Per row index, ``(file, call_line, callee, starts)`` and ``(file, line, caller)`` to
    check live."""
    asks: dict[int, tuple[str, int, str, bool]] = {}
    defs: dict[int, tuple[str, int, str]] = {}
    for i, row in enumerate(rows):
        if not row.get("file"):
            continue
        callee = row.get("via_wrapper") or row.get("target") or callee_id
        if row.get("call_line") and callee:
            starts = row.get("edge_type") == "starts_job"
            asks[i] = (row["file"], row["call_line"], _leaf(callee), starts)
        caller = row.get("symbol_id") or row.get("caller") or ""
        # A name too short to tell apart on a line is left unchecked, as in get_symbol.
        name = _leaf(caller) if "::" in caller else ""
        if row.get("line") and len(name) >= _MIN_GATE_NAME_LEN:
            defs[i] = (row["file"], row["line"], name)
    return asks, defs


def _by_file(keys: Iterable[tuple[Any, ...]]) -> dict[str, set[tuple[Any, ...]]]:
    out: dict[str, set[tuple[Any, ...]]] = {}
    for rel, *rest in keys:
        out.setdefault(rel, set()).add(tuple(rest))
    return out


async def attach_call_text(
    repo_root: str | Path | None, rows: list[dict[str, Any]], callee_id: str | None = None
) -> None:
    """Add ``text``, the live source at ``call_line``, where that line still calls the callee.

    The callee is the row's ``via_wrapper``, else its ``target``, else
    *callee_id*. A line that no longer calls it (the file moved under the
    index), or a file that cannot be read, loses ``call_line`` too, so no
    stale line is served. The caller's definition ``line`` is checked the
    same way: when the live line no longer defines the caller the row loses
    ``line`` and ``call_line``. One read per distinct file, off the event loop.
    """
    asks, defs = _row_checks(rows, callee_id)
    if not asks and not defs:
        return
    texts: dict[tuple[str, int, str, bool], str] = {}
    moved: set[tuple[str, int, str]] = set()
    if repo_root:
        texts, moved = await asyncio.to_thread(
            _call_texts,
            Path(repo_root).resolve(),
            _by_file(asks.values()),
            _by_file(defs.values()),
        )
    for i, key in defs.items():
        if key in moved:
            rows[i].pop("line", None)
            asks.pop(i, None)
            drop_call_line(rows[i])
    for i, key in asks.items():
        if text := texts.get(key):
            rows[i]["text"] = text
        else:
            drop_call_line(rows[i])


#: A runtime load: ``import(...)``, ``importlib.import_module(...)``, ``__import__(...)``.
_DYNAMIC_LOAD = re.compile(r"(?<![\w$.])(?:import|__import__)\s*\(|\bimport_module\s*\(")
#: Stems too common to name one file: the quoted path must also carry the parent.
_GENERIC_STEMS = frozenset(
    {"index", "utils", "util", "types", "main", "helpers", "constants", "config", "mod",
     "__init__"}
)


def _module_spec(module_path: str) -> re.Pattern[str]:
    """A quoted module path ending in *module_path*'s stem, or its parent and stem when generic."""
    path = PurePosixPath(module_path)
    tail = re.escape(path.stem)
    if path.stem in _GENERIC_STEMS and path.parent.name:
        tail = rf"{re.escape(path.parent.name)}[/.]{tail}"
    return re.compile(rf"""["'`](?:[^"'`\n]*[/.])?{tail}(?:\.[A-Za-z]+)?["'`]""")


def _import_sites(
    root: Path, files: list[str], module_path: str
) -> dict[str, tuple[int, str, bool]]:
    """``file -> (line, text, dynamic)`` for the quoted path naming *module_path*.

    A line that imports, exports or loads it wins over an earlier plain mention.
    """
    spec = _module_spec(module_path)
    out: dict[str, tuple[int, str, bool]] = {}
    for rel in files:
        lines = _read_lines(root, rel) or []
        mention: int | None = None
        statements: set[int] | None = None
        for n, text in enumerate(lines, 1):
            if not spec.search(text):
                continue
            if statements is None:
                statements = _import_lines(lines)
            # ``import(`` may sit alone on the line above a wrapped path.
            wrapped = n > 1 and lines[n - 2].rstrip().endswith("import(")
            if wrapped or n in statements or _DYNAMIC_LOAD.search(text):
                mention = n
                break
            mention = mention or n
        if mention is not None:
            text = lines[mention - 1]
            dynamic = bool(_DYNAMIC_LOAD.search(text)) or (
                mention > 1 and lines[mention - 2].rstrip().endswith("import(")
            )
            out[rel] = (mention, text.strip()[:MAX_TEXT_CHARS], dynamic)
    return out


async def import_sites(
    repo_root: str | Path | None, files: list[str], module_path: str
) -> dict[str, tuple[int, str, bool]]:
    """Where each of *files* names *module_path* by a quoted path, and whether it loads it at runtime.

    Unquoted imports (a dotted Python ``from`` line) are not found; those files are absent.
    """
    if not repo_root or not files:
        return {}
    return await asyncio.to_thread(_import_sites, Path(repo_root).resolve(), files, module_path)


# C and C++ are masked here: the workspace extractors' masker covers neither.
_C_FAMILY_EXTENSIONS = REGISTRY.extensions_for(("c", "cpp"))


class _ProseLines:
    """Which hit lines of one file name the symbol only in prose.

    Prose is a comment, a docstring or a sentence in a string: a rename does
    not have to touch it. A string holding nothing but the name, or a path or
    dotted name ending in it (``__all__``, a mock target), is a site of its own
    kind, ``string``.
    Python is read by its own tokenizer; other syntaxes by the comment and
    string masks. Either is read once, on the first line that needs it. A
    file that does not tokenize, or whose syntax has no mask, never reads as
    prose.
    """

    def __init__(self, rel: str, lines: list[str], name: str) -> None:
        self._suffix = PurePosixPath(rel).suffix.lower()
        self._lines = lines
        self._name = name
        # Lines that name it in code or as a whole string, or the two masks.
        self._read_once: tuple[Any, Any] | None = None

    def _python(
        self, text: str
    ) -> tuple[set[int], set[int], set[tuple[int, int]], set[tuple[int, int, int]]] | None:
        word = _word(self._name)
        code: set[int] = set()
        strings: set[int] = set()
        at: set[tuple[int, int]] = set()
        # ``(line, start, end)`` of one-line, non-f strings that spell the name as code.
        named: set[tuple[int, int, int]] = set()
        # The two tokens before the current one, past line continuations and comments.
        before: tuple[str, str] = ("", "")
        # Open brackets, innermost last; ``s[`` opens a subscript, ``[`` a list.
        opened: list[str] = []
        # The bracket depth of each open ``lambda`` header.
        lambdas: list[int] = []
        # Whether the token before is the ``:`` that ends a ``lambda`` header.
        lambda_colon = False
        try:
            for t in tokenize.generate_tokens(io.StringIO(text).readline):
                if t.type in (tokenize.NL, tokenize.COMMENT):
                    continue
                prev, before = before, (before[1], t.string)
                after_lambda, lambda_colon = lambda_colon, False
                if t.type == tokenize.OP and t.string in "([{":
                    opened.append("s[" if t.string == "[" and _subscripts(prev[1]) else t.string)
                elif t.type == tokenize.OP and t.string in ")]}" and opened:
                    opened.pop()
                elif t.type == tokenize.NAME and t.string == "lambda":
                    lambdas.append(len(opened))
                elif t.string == ":" and lambdas and lambdas[-1] == len(opened):
                    lambdas.pop()
                    lambda_colon = True
                if t.type == tokenize.NAME and t.string == self._name:
                    code.add(t.start[0])
                    at.add(t.start)
                elif (
                    t.type == tokenize.STRING
                    and (m := _PY_STRING.match(t.string))
                    and word.search(m.group(3))
                ):
                    fstring = "f" in m.group(1).lower()
                    # Before 3.12 an f-string is one token: its fields may be code.
                    if fstring or _code_string(m.group(3)):
                        strings.add(t.start[0])
                    if (
                        not fstring
                        and _NAMED_BODY.fullmatch(m.group(3))
                        and t.start[0] == t.end[0]
                        and not _annotation_slot(prev, opened[-1] if opened else "", after_lambda)
                    ):
                        named.add((t.start[0], t.start[1], t.end[1]))
        except (tokenize.TokenError, SyntaxError):
            return None
        return code, strings, at, named

    def _read(self) -> tuple[Any, Any]:
        text = "\n".join(self._lines)
        if self._suffix in _PYTHON_EXTENSIONS:
            return ("tokens", self._python(text))
        from repowise.core.workspace.extractors.base import _comment_mask

        full = _comment_mask(self._suffix, text, strings=True)
        comments = _comment_mask(self._suffix, text, strings=False)
        if full is None and self._suffix in _C_FAMILY_EXTENSIONS:
            full, comments = c_family_masks(text)
        if full is None or comments is None:
            return ("mask", None)
        return ("mask", (full.split("\n"), comments.split("\n")))

    def _once(self) -> tuple[Any, Any]:
        if self._read_once is None:
            self._read_once = self._read()
        return self._read_once

    @property
    def unreadable(self) -> bool:
        """Whether nothing can be told: the file does not tokenize or has no mask."""
        return self._once()[1] is None

    def is_code(self, n: int, m: re.Match[str]) -> bool:
        """Whether hit *m* on line *n* is the name as code; false when nothing can be told."""
        how, read = self._once()
        if read is None:
            return False
        if how == "tokens":
            return (n, m.start()) in read[2]
        return read[0][n - 1][m.start()] != " " or bool(
            _TAG_BEFORE.search(self._lines[n - 1], 0, m.start())
        )

    def __call__(self, n: int, hits: list[re.Match[str]]) -> bool:
        how, read = self._once()
        if read is None:  # nothing can be told
            return False
        if how == "tokens":
            code, strings, _at, _named = read
            return n not in code and n not in strings
        full, comments = read[0][n - 1], read[1][n - 1]
        text = self._lines[n - 1]
        for m in hits:
            # A blanked character was masked, so one left standing is code; a JSX
            # tag is code even where text before it (``Don't``) fooled the mask.
            if full[m.start()] != " " or _TAG_BEFORE.search(text, 0, m.start()):
                return False
            in_comment = comments[m.start()] == " "
            if (
                not in_comment
                and _NAMED_STRING.match(text[: m.start()][::-1])
                and _NAMED_TAIL.match(text, m.end())
            ):
                return False
        return True

    def in_string(self, n: int, hits: list[re.Match[str]]) -> bool:
        """Whether every hit on line *n* spells the name inside a string, as a
        mock target, ``getattr`` name or ``__all__`` entry does, and none in code.

        A string subscript (``obj["name"]``) is a member access, so it is code.
        """
        how, read = self._once()
        if read is None or not hits:
            return False
        text = self._lines[n - 1]
        if how == "tokens":
            spans = [(a, b) for line, a, b in read[3] if line == n]
            return all(
                (n, m.start()) not in read[2]
                and any(a < m.start() < b and not _subscript(text, a, b) for a, b in spans)
                for m in hits
            )
        full, comments = read[0][n - 1], read[1][n - 1]
        return all(_masked_string_hit(text, full, comments, m) for m in hits)


def _annotation_slot(prev: tuple[str, str], bracket: str, after_lambda: bool) -> bool:
    """Whether a string after tokens *prev*, inside open *bracket*, is a type
    written as a string, a forward reference (``u: "User"``, ``-> "User"``,
    ``Union["User", None]``, ``bound="User"``, ``cast("User", x)``), which uses
    the type in code. A subscript key (``obj["name"]``) is code too.

    A dict value (``{"k": "User"}``), a list item or a ``lambda`` body is no annotation.
    """
    if bracket == "s[":
        return True
    if prev[1] == ":":
        return bracket in ("", "(") and not after_lambda
    return prev[1] == "->" or prev in (("bound", "="), ("cast", "("))


def _subscripts(token: str) -> bool:
    """Whether a ``[`` after *token* subscripts it, rather than opening a list."""
    return token in (")", "]") or (token.isidentifier() and not keyword.iskeyword(token))


def _masked_string_hit(text: str, full: str, comments: str, m: re.Match[str]) -> bool:
    """Whether hit *m* sits in a string that spells the name, by the masks of its line."""
    at = m.start()
    if full[at] != " " or comments[at] == " " or _TAG_BEFORE.search(text, 0, at):
        return False
    head = _NAMED_STRING.match(text[:at][::-1])
    tail = _NAMED_TAIL.match(text, m.end())
    return bool(head and tail) and not _subscript(text, at - head.end(), tail.end())


def _subscript(text: str, start: int, end: int) -> bool:
    """Whether the string at ``text[start:end]`` is a subscript key: ``obj["name"]``,
    not a one-item list (``__all__ = ["name"]``)."""
    before = text[:start].rstrip()
    return (
        before.endswith("[")
        # Touching the bracket, so ``return ["name"]`` stays a list.
        and bool(_SUBSCRIPTED.search(before[:-1]))
        and text[end:].lstrip().startswith("]")
    )


# The end of an expression a ``[`` subscripts: a name, a call, another subscript
# or an optional chain (``obj?.["name"]``).
_SUBSCRIPTED = re.compile(r"(?:[\w$)\]]|\?\.)$")


_TAG_BEFORE = re.compile(r"</?$")
# Reversed text before a hit: optional path or dotted-name characters, then a
# quote; after it, an optional dotted tail, then a quote (``"pkg.Name.attr"``). A
# Kotlin string escapes the dollar of a binary name (``"pkg.Outer\$Inner"``).
_NAMED_STRING = re.compile(r"(?:[\w./@:-]|\$\\{0,2})*[\"'`]")
_NAMED_TAIL = re.compile(r"(?:[\w.]|\\{0,2}\$)*[\"'`]")
# The whole body of such a string: a name, path or dotted name, not a type
# expression (``"Optional[Name]"`` is a type use and stays a reference).
_NAMED_BODY = re.compile(r"[\w./@:$-]+")
# A Python string token: prefix, opening quotes, body.
_PY_STRING = re.compile(r"(?s)([rRbBuUfF]*)(\"\"\"|'''|\"|')(.*)\2")
# A string that reads as code, not a sentence: a dotted or path target
# (``"pkg.mod.Name.attr"``) or a type written as a string (``"Optional[Name]"``).
_CODE_STRING = re.compile(r"[\w.:/@$\[\]|,-]+")


def _code_string(body: str) -> bool:
    return bool(_CODE_STRING.fullmatch(re.sub(r"\s*([|,])\s*", r"\1", body.strip())))


#: Languages where a file reaches another file's symbol only through an import.
_IMPORT_BOUND_EXTENSIONS = REGISTRY.extensions_for(("python", "typescript", "javascript"))
_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_PY_STAR_IMPORT = re.compile(r"\bimport\s+\*(?!\s*as\b)")
_ON_OBJECT = re.compile(r"\??\.\s*$")
# The first name of the object a use sits on: ``a`` in ``a.b.name``; none for
# ``f().name`` or ``x[0].name``.
_OBJECT_ROOT = re.compile(r"(?<![\w$.)\]])([A-Za-z_$][\w$]*)(?:\s*\??\.\s*[A-Za-z_$][\w$]*)*\s*\??\.\s*$")
_ARGUMENT_BEFORE = re.compile(r"[(,]\s*$")
_KEYWORD_AFTER = re.compile(r"\s*=(?!=)")
_SLOT_BEFORE = re.compile(r"(?:^|[{(,])\s*$")
# ``class C[NAME: int]``, which Python 3.11 does not parse.
_TYPE_PARAMETER = getattr(ast, "TypeVar", ast.arg)
# What a Python field or parameter follows, for a file that does not parse.
_DECLARED_BEFORE = re.compile(r"(?:^|[{(,;*])\s*$")
_SLOT_AFTER = re.compile(r"\s*:(?!:)")
# Object roots that are the caller's own instance or class, never a module.
_OWN_RECEIVERS = frozenset({"self", "cls", "this"})


def _declared_slots(lines: list[str]) -> set[tuple[int, int]] | None:
    """``(line, byte column)`` of each parameter, annotated variable, ``case`` capture
    and type parameter; ``None`` when the file does not parse. Every other ``NAME:``
    of a Python file is a use: a dict key, a slice bound, the end of a header."""
    try:
        # A lone carriage return ends a line for the parser and not for *lines*.
        tree = parse_python("\n".join(lines).replace("\r", " "))
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    slots: set[tuple[int, int]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign):
            slots.add((node.target.lineno, node.target.col_offset))
        elif isinstance(node, ast.arg | _TYPE_PARAMETER):
            slots.add((node.lineno, node.col_offset))
        elif isinstance(node, ast.MatchAs) and node.name:
            # ``case NAME`` and ``case int() as NAME`` both end in the name.
            slots.add((node.end_lineno, node.end_col_offset - len(node.name.encode())))
    return slots


class _Foreign:
    """Uses in one importing file that name something other than the symbol.

    In Python, TypeScript and JavaScript a file reaches another file's
    symbol only through an import, so in a file other than the definition's:

    - a bare use is not the symbol when no import line there names it and no
      ``from x import *`` could bring it in: it is a local binding;
    - a use on an object is not the symbol unless the object's first name
      comes from an import (a module): ``self.name``, ``ctx.name``,
      ``f().name`` are another object's attribute;
    - in Python, a keyword argument (``f(name=1)``) and a field or
      parameter (``name: str``) name a slot, a dict key (``{NAME: 1}``) does
      not. In a file that does not parse they read the same: the use is kept
      and ``undecided`` set. A TypeScript or JavaScript
      object key is kept: a module mock (``vi.mock(p, () => ({ name }))``)
      spells the export by it.

    Only uses the tokenizer or mask reads as code are judged. Ceiling: a
    module bound without an import (``m = importlib.import_module(...)``,
    ``m = load()`` or ``load()`` returning one, ``const m = ns``) reads as a
    plain object. The dynamic-use reason marks the first; for the rest, a use
    on such an object sets ``on_object``, and the caller asks whether the
    file hands on, as a module object, one that holds the name.
    """

    def __init__(
        self, lines: list[str], imports: set[int], name: str, prose: _ProseLines, python: bool
    ):
        self._python = python
        self._words = {w for n in imports for w in _IDENT.findall(lines[n - 1])}
        self._bare = name in self._words or any(
            _PY_STAR_IMPORT.search(lines[n - 1]) for n in imports
        )
        self._prose = prose
        self._lines = lines
        self.on_object = False
        self.undecided = False

    @cached_property
    def _slots(self) -> set[tuple[int, int]] | None:
        return _declared_slots(self._lines)

    def _declares(self, n: int, before: str) -> bool:
        """Whether the ``name:`` after *before* on line *n* declares a field or parameter."""
        if not self._bare:
            return True  # no import names it, so it is a slot or a local's use
        if self._slots is None:
            self.undecided |= bool(_DECLARED_BEFORE.search(before))
            return False
        return (n, len(before.encode())) in self._slots

    def __call__(self, n: int, text: str, m: re.Match[str]) -> bool:
        if not self._prose.is_code(n, m):
            self.undecided |= self._python and self._prose.unreadable
            return False
        before, after = text[: m.start()], text[m.end() :]
        if _ON_OBJECT.search(before):
            root = _OBJECT_ROOT.search(before)
            if root is not None and root.group(1) in self._words:
                return False
            # ``load().name`` has no root name: a call's result is mostly a
            # value (``Path(p).resolve()``), so the caller counts it only in a
            # file that hands a module object on.
            if root is None or root.group(1) not in _OWN_RECEIVERS:
                self.on_object = True
            return True
        if self._python and _SLOT_AFTER.match(after):
            return self._declares(n, before)
        if _SLOT_BEFORE.search(before) and _SLOT_AFTER.match(after):
            return False
        if self._python and _ARGUMENT_BEFORE.search(before) and _KEYWORD_AFTER.match(after):
            return True
        return not self._bare


def _own_member_lines(lines: list[str], name: str, python: bool) -> set[int]:
    """Lines of a file that define a method or function of its own named *name*."""
    esc = re.escape(name)
    if python:
        own = re.compile(rf"^\s*(?:async\s+)?def\s+{esc}\s*\(")
    else:
        own = re.compile(
            rf"^\s*(?:(?:public|private|protected|static|async|override)\s+)*{esc}\s*"
            rf"(?:<[^>]*>)?\(.*\)\s*(?::[^{{=]*)?\{{\s*$"
        )
    return {n for n, t in enumerate(lines, 1) if own.match(t)}


_SELF_BEFORE = re.compile(r"\b(?:self|this|cls)\s*\??\.\s*$")


class _OwnMember:
    """Uses in a file whose own class defines a member of the same name: its
    definition and calls on ``self``/``this`` are that member, not the symbol.
    A call on any other receiver may be either and is kept."""

    def __init__(self, own: set[int]):
        self._own = own

    def __call__(self, n: int, text: str, m: re.Match[str]) -> bool:
        return n in self._own or bool(_SELF_BEFORE.search(text, 0, m.start()))


def _header(lines: list[str], start: int) -> str:
    """A class's header from its first line: through ``{`` or a closing ``:``."""
    out = []
    for t in lines[start - 1 : start + 5]:
        out.append(t)
        if "{" in t or t.rstrip().endswith(":"):
            break
    return " ".join(out)


def _headers_relate(lines: list[str], twin: Twin) -> bool:
    """Whether either class's header names the other's: related, so kept."""
    (its_head, own_head), (its_class, own_class) = twin.heads, twin.names
    if its_head and _word(own_class).search(_header(lines, its_head)):
        return True
    return bool(own_head and _word(its_class).search(_header(lines, own_head)))


# A Python class header with a positional base (``class A(B):``); ``object`` and
# keyword arguments alone (``metaclass=M``) declare none.
_PY_BASE = re.compile(
    r"\bclass\s+\w+\s*(?:\[[^\]]*\])?\s*\(\s*(?!object\s*\))(?![A-Za-z_]\w*\s*=(?!=))[A-Za-z_]"
)
# Elsewhere ``extends``/``implements``, or a ``:`` (Kotlin, C#, Swift, C++).
_OTHER_BASE = re.compile(r"\b(?:extends|implements)\b|:")


def _base_unresolved(lines: list[str], twin: Twin, python: bool) -> bool:
    """Whether either class's header declares a base the index holds no edge
    for: its inheritance is unknown, so the twin is kept."""
    declares = (_PY_BASE if python else _OTHER_BASE).search
    for head, resolved in zip(twin.heads, twin.resolved, strict=True):
        if head and not resolved and declares(_header(lines, head)):
            return True
    return False


def _kept(lines: list[str], twin: Twin, python: bool) -> bool:
    """Whether *twin* may be related to the symbol, so none of its uses are judged."""
    return _headers_relate(lines, twin) or _base_unresolved(lines, twin, python)


def _def_line(lines: list[str], word: re.Pattern[str], span: tuple[int, int]) -> int:
    """The first line of *span* naming *word*, decorators left out; 0 for none."""
    first, last = span
    for n in range(first, min(last, len(lines)) + 1):
        if not lines[n - 1].lstrip().startswith("@") and word.search(lines[n - 1]):
            return n
    return 0


class _SiblingMember:
    """Uses in the definition file of a member that are another, unrelated
    class's member of the same name: its definition line, and calls on
    ``self``/``this`` inside that class but outside the symbol's own. A
    class whose header names the other's, or declares a base the index does
    not hold, counts as related and is kept. A twin whose class holds a nested
    class has no body here: that class's ``self`` may be the symbol's."""

    def __init__(self, lines: list[str], name: str, twins: Twins, python: bool):
        word = _word(name)
        self._own = twins.own_body
        # Only a twin inside a class body is judged: there its calls are told
        # apart too (``self`` in its class). A Go receiver's or a twin whose
        # class holds another keeps its definition, so a rename stays whole.
        unrelated = [
            t for t in twins.members if t.body and t.body != self._own and not _kept(lines, t, python)
        ]
        self._defs = {n for t in unrelated if (n := _def_line(lines, word, t.span))}
        self._bodies = [t.body for t in unrelated]

    def __call__(self, n: int, text: str, m: re.Match[str]) -> bool:
        if n in self._defs:
            return True
        if not _SELF_BEFORE.search(text, 0, m.start()):
            return False
        if self._own and self._own[0] <= n <= self._own[1]:
            return False
        return any(s <= n <= e for s, e in self._bodies)


class _Judge(NamedTuple):
    """Which judge, if any, reads one file's uses."""

    member: bool
    own: set[int]
    # The symbol's own spellings in the file (:func:`_spelling`).
    word: re.Pattern[str]
    # A Go target's package (:class:`GoTarget`): import-qualified uses are judged.
    go: Any = None
    # The definition file's unrelated same-named members, for a member.
    twins: Twins | None = None

    def for_file(
        self,
        rel: str,
        lines: list[str],
        imports: set[int],
        name: str,
        prose: _ProseLines,
        live: bool,
        def_path: str,
    ) -> Any:
        if self.own:
            return _OwnMember(self.own)
        # Set only when the definition file has no edits.
        if self.twins and rel == def_path:
            python = PurePosixPath(rel).suffix in _PYTHON_EXTENSIONS
            return _SiblingMember(lines, name, self.twins, python)
        suffix = PurePosixPath(rel).suffix
        # An edit in progress may use the name before importing it: not judged.
        if self.member or live or rel == def_path or suffix not in _IMPORT_BOUND_EXTENSIONS:
            return None
        return _Foreign(lines, imports, name, prose, suffix in _PYTHON_EXTENSIONS)


class _Scope(NamedTuple):
    """What decides which uses in a file are the symbol's."""

    member: bool
    spelling: _Spelling
    # Files holding a base method the symbol answers for, or an override of it.
    kin: frozenset[str]
    go: Any = None
    twins: Twins | None = None


def _scan(
    root: Path,
    files: list[str],
    name: str,
    definition: tuple[str, int, int],
    call_lines: dict[str, set[int]],
    dirty: frozenset[str],
    scope: _Scope,
) -> tuple[
    list[dict[str, Any]],
    list[str],
    int,
    set[str],
    bool,
    dict[str, set[str]],
    dict[str, str],
    list[str],
    list[str],
    list[str],
]:
    """``(sites, unreadable, stale call lines, files renaming it, default-exported,
    local import aliases per Python file, package declared per file, files
    defining a member of their own by the name, Python files naming it on an
    object no import binds, files whose ``name:`` could not be told apart)``.

    In a *dirty* file the graph's lines predate the edit, so a call is read
    from the text (the name followed by ``(``) instead. A plain reference
    that only an import alias spells carries ``alias``; one naming it only in
    a comment, docstring or sentence carries ``prose``.
    """
    word = _word(name)
    sites: list[dict[str, Any]] = []
    unreadable: list[str] = []
    stale = 0
    renamed: set[str] = set()
    python_aliases: dict[str, set[str]] = {}
    packages: dict[str, str] = {}
    own: list[str] = []
    on_object: list[str] = []
    unparsed: list[str] = []
    is_default = False
    for rel in files:
        lines = _read_lines(root, rel)
        if lines is None:
            unreadable.append(rel)
            continue
        imports = _import_lines(lines)
        python = Path(rel).suffix in _PYTHON_EXTENSIONS
        if not python and (declared := _declared_package(lines)):
            packages[rel] = declared
        aliases, local = _renames(lines, name, imports, python)
        if aliases - local or _aliases_leave(rel, lines, local, imports):
            renamed.add(rel)
        elif python and local:
            python_aliases[rel] = local
        if rel == definition[0] and not python and _default_exported(lines, word):
            is_default = True
        live = rel in dirty
        graph_calls = set() if live else call_lines.get(rel, set())
        own_lines = (
            _own_member_lines(lines, name, python)
            if scope.member and rel != definition[0] and rel not in scope.kin
            else set()
        )
        if own_lines:
            own.append(rel)
        found, missed, foreign = _file_sites(
            rel, lines, imports, name, local, definition, graph_calls, live,
            _Judge(scope.member, own_lines, scope.spelling.of(rel), scope.go, scope.twins),
        )
        sites += found
        stale += missed
        if foreign and foreign.on_object:
            on_object.append(rel)
        if foreign and foreign.undecided:
            unparsed.append(rel)
    return (
        sites, unreadable, stale, renamed, is_default, python_aliases, packages, own, on_object,
        unparsed,
    )


# Bound under any name by its importers, so no spelling can be scanned for.
_DEFAULT_EXPORT = re.compile(r"\bexport\s+default\b|\bas\s+default\b")


def _default_exported(lines: list[str], word: re.Pattern[str]) -> bool:
    """Whether the definition file hands the name on under any name importers pick."""
    # A CommonJS module's exports can rename on any line, so any use counts.
    if any(_CJS_EXPORT.search(t) for t in lines):
        return True
    return any(_DEFAULT_EXPORT.search(t) and word.search(t) for t in lines)


def _file_sites(
    rel: str,
    lines: list[str],
    imports: set[int],
    name: str,
    local: set[str],
    definition: tuple[str, int, int],
    graph_calls: set[int],
    live: bool,
    judge: _Judge,
) -> tuple[list[dict[str, Any]], int, _Foreign | None]:
    """``(sites, stale graph call lines, the judge of an importing file)`` of one read file.

    Uses that name something else are left out, except on the graph's call
    lines: for a symbol that is not a member, what an importing file binds
    itself (:class:`_Foreign`); for a member, another class's own member of
    that name (:class:`_OwnMember`).
    """
    word = judge.word
    # A rename outside an import already marks the file; its spelling is
    # not listed, since an object key (``{ name: vi.fn() }``) reads the same.
    spellings = [word] + [_word(a) for a in local]
    def_path, def_start, def_end = definition
    def_seen = rel != def_path
    prose = _ProseLines(rel, lines, name)
    foreign = judge.for_file(rel, lines, imports, name, prose, live, def_path)
    # Read on the graph's call lines too: a call the graph bound by name alone
    # (``mg.Deps(...)`` for ``UI.Deps``) is still another package's.
    go_foreign = go_judge(rel, lines, imports, judge.go, member=judge.member)

    def judged(n: int, text: str, hits: list[re.Match[str]]) -> list[re.Match[str]]:
        """The hits on line *n* that the import, Go and foreign judges keep."""
        if n in imports:
            return _outside_module(text, hits)
        if go_foreign is not None:
            hits = [h for h in hits if not (prose.is_code(n, h) and go_foreign(text, h))]
        if foreign is not None and n not in graph_calls:
            hits = [h for h in hits if not foreign(n, text, h)]
        return hits

    sites: list[dict[str, Any]] = []
    stale = 0
    for n, text in enumerate(lines, 1):
        hits = [m for s in spellings for m in s.finditer(text)]
        if n in graph_calls and not hits:
            stale += 1
            continue
        hits = judged(n, text, hits)
        if not hits:
            continue
        is_def = not def_seen and def_start <= n <= def_end
        def_seen = def_seen or is_def
        calls = _calls_here(text, hits, n, graph_calls, live) or (
            # Where the file's own class defines that member, a call may be either.
            judge.member
            and not judge.own
            and not is_def
            and _member_call(text, hits, n, prose, PurePosixPath(rel).suffix in _SCOPED_EXTENSIONS)
        )
        kind = _line_kind(is_def, n in imports, calls)
        if kind == "import" and prose(n, hits):
            kind = "reference"  # ``import`` opening a docstring sentence
        elif kind == "reference" and prose.in_string(n, hits):
            # ``patch("pkg.mod.name")``: a rename edits it, but it uses nothing.
            kind = "string"
        site = _site(rel, n, kind, lines)
        _flag(site, word, text, prose(n, hits) if kind == "reference" else False)
        # Where a rename edits: the name's own spellings that survived the judges.
        site["cols"] = [h.start() for h in hits if h.re is word]
        site["source"] = text
        sites.append(site)
    return sites, stale, foreign if isinstance(foreign, _Foreign) else None


def _calls_here(
    text: str, hits: list[re.Match[str]], n: int, graph_calls: set[int], live: bool
) -> bool:
    """Whether line *n* calls the name: from the text in an edited file, else the graph."""
    if live:
        return any(_CALL_AFTER.match(text, m.end()) for m in hits)
    return n in graph_calls


# A member named on a receiver: ``obj.name``, ``obj?.name``, ``ptr->name``; not the
# last dot of a spread (``...name``) or a range (``..name``).
_RECEIVER_BEFORE = re.compile(r"(?:\?\.|(?<!\.)\.|->)\s*$")
# ``Type::name`` in a language whose ``::`` is a scope operator; not a bare
# ``::name`` (C++ global scope).
_SCOPED_BEFORE = re.compile(r"(?<=[\w>)\]])::\s*$")
#: Languages whose ``::`` scopes a name; elsewhere it is a slice step
#: (``rows[n::name(2)]``) or a method reference, never a receiver.
_SCOPED_EXTENSIONS = REGISTRY.extensions_for(("c", "cpp", "rust", "php", "ruby", "perl"))


def _member_call(
    text: str, hits: list[re.Match[str]], n: int, prose: _ProseLines, scoped: bool
) -> bool:
    """Whether line *n* calls the member on a receiver, in code; a ``::``
    receiver counts only where *scoped*.

    The graph binds a method call only when it can type the receiver, so a
    call on a parameter, fixture or attribute of unknown type has no call
    line; the line is in the set already, and the text shows the call.
    """
    return any(
        (
            _RECEIVER_BEFORE.search(text, 0, m.start())
            or (scoped and _SCOPED_BEFORE.search(text, 0, m.start()))
        )
        and _CALL_AFTER.match(text, m.end())
        and not _DEFINED_BEFORE.search(text, 0, m.start())
        and prose.is_code(n, m)
        for m in hits
    )


# A definition written on a receiver: ``def self.name(``, ``fun <T> List<T>.name(``,
# where only a type follows the keyword, so ``for sub in subs: sub.name(`` is a call.
_DEFINED_BEFORE = re.compile(
    r"\b(?:def|fun|func|function|fn|sub)\s+(?:<[^>]*>\s*)?(?:<[^>]*>|[\w$.?*&\[\]:>])*$"
)


def _line_kind(is_def: bool, is_import: bool, in_graph: bool) -> str:
    if is_def:
        return "definition"
    if is_import:
        return "import"
    return "call" if in_graph else "reference"


def _flag(site: dict[str, Any], word: re.Pattern[str], text: str, prose: bool) -> None:
    """Mark a use only an import alias spells, else a mention only in prose."""
    if site["kind"] in ("call", "reference") and not word.search(text):
        site["alias"] = True
    elif prose:
        site["prose"] = True


def _outside_module(text: str, hits: list[re.Match[str]]) -> list[re.Match[str]]:
    """*hits* on an import line, less those inside the module it names: in
    ``from pkg.name import x`` the module is not the symbol."""
    spans = [m.span(m.lastindex or 0) for m in _IMPORT_SOURCE.finditer(text)]
    return [h for h in hits if not any(a <= h.start() < b for a, b in spans)]


def _aliases_leave(rel: str, lines: list[str], aliases: set[str], imports: set[int]) -> bool:
    """True unless every use of an import alias in *rel* is one that cannot hand it on.

    Only a call, ``new``, a JSX tag or a member access counts as local; any
    value use (argument, assignment, export, ``extends``) may pass the binding
    to another file. A plain Python module's alias is also checked against its
    importers by the caller.
    """
    if not aliases:
        return False
    if Path(rel).name == "__init__.py":
        return True
    exports = _import_lines(lines, _EXPORT_START)
    alt = "|".join(re.escape(a) for a in sorted(aliases))
    spelled = re.compile(rf"(?<![\w$])(?:{alt})(?![\w$])")
    for n, text in enumerate(lines, 1):
        if n in imports and n not in exports:
            continue
        # On an export line only a call stays local: ``b.bind(null)`` hands on a copy.
        handed = n in exports or _EXPORT_LINE.match(text) or _CJS_EXPORT.search(text)
        for m in spelled.finditer(text):
            if handed:
                if not _CALL_AFTER.match(text, m.end()):
                    return True
            elif not (
                _LOCAL_USE_AFTER.match(text, m.end())
                or _LOCAL_USE_BEFORE.search(text, 0, m.start())
            ):
                return True
    return False


# Served after the code sites: other symbols' definitions, then documentation.
_TRAILING_KINDS = {"same_name": 1, "doc": 2}


def _cap_references_per_file(sites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*sites* with plain references and strings past the per-file cap dropped;
    other kinds always stay, and a set of at most ``SMALL_SET_LINES`` rows stays whole."""
    if len(sites) <= SMALL_SET_LINES:
        return sites
    seen: Counter[tuple[str | None, str]] = Counter()
    kept: list[dict[str, Any]] = []
    for site in sites:
        if site["kind"] in ("reference", "string"):
            # A workspace search's rows name their repo: one path in two repos is two files.
            key = (site.get("repo"), site["path"])
            seen[key] += 1
            if seen[key] > MAX_REFERENCES_PER_FILE:
                continue
        kept.append(site)
    return kept


def _unseen_dirty_files(root: Path, local_path: str) -> list[str] | None:
    """Uncommitted files the index has not seen; ``None`` when git cannot say."""
    dirty = _working_tree_dirty_paths(local_path)
    if dirty is None:
        return None
    candidates = [d for d in dirty if d.split("/", 1)[0] not in PRUNED_DIRS]
    out: list[str] = []
    for rel in uncommitted_targets(local_path, candidates):
        path = root / rel
        if path.is_dir():
            found = (f for f in iter_glob(path, "*") if f.is_file())
            out.extend(f.relative_to(root).as_posix() for f in islice(found, MAX_FILES + 1))
        elif path.is_file():
            out.append(rel)
    return out


def _committed_since_index(
    root: Path, local_path: str, row_commit: str | None
) -> tuple[list[str], list[str]]:
    """``(files, reasons)``: live files committed since the indexed commit, and
    why that set cannot be told. Nothing to say outside a git checkout."""
    from repowise.core.workspace.update.state import resolve_indexed_commit

    head = read_live_head(local_path)
    if head is None:
        return [], []
    indexed = resolve_indexed_commit(Path(local_path), row_commit)
    if indexed.sha is None:
        return [], ["indexed commit unknown"] if indexed.problem else []
    if indexed.sha == head:
        return [], []
    changed = _changed_files_between(local_path, indexed.sha, head)
    if changed is None:
        return [], ["the index is behind HEAD and git cannot list what changed"]
    return sorted(f for f in changed if (root / f).is_file()), []


def _declared_package(lines: list[str]) -> str | None:
    declared = next(filter(None, map(_PACKAGE_LINE.match, lines)), None)
    return declared.group(1) if declared else None


def _package_scope(
    root: Path, node: GraphNode, language: str
) -> tuple[list[str], str | None, list[str]]:
    """``(files, package, reasons)``: live files that may use *node* without an
    import, its file's package, and why the edit set cannot be complete."""
    if language in _IMPORT_SCOPED_LANGUAGES:
        return [], None, []
    if language == "rust":
        files, reasons = _rust_path_files(root, node)
        return files, None, reasons
    if language not in _DIRECTORY_PACKAGE_LANGUAGES:
        return [], None, [f"{language or 'unknown language'}: same-package use is not scanned"]
    def_file = node.file_path
    def_lines = _read_lines(root, def_file) or []
    package = _declared_package(def_lines)
    if not package:
        return [], None, [f"{language}: no package declaration"]
    parent = PurePosixPath(def_file).parent
    if language == "go":
        # The package is the directory: list it live, so a file the index
        # skipped (generated, build-tagged, oversize) is scanned too.
        exts = REGISTRY.extensions_for(("go",))
        try:
            names = sorted(e.name for e in os.scandir(root / parent) if e.is_file())
        except OSError:
            return [], package, ["go: package directory unreadable"]
        return [(parent / n).as_posix() for n in names if PurePosixPath(n).suffix in exts], package, []
    files, reasons = _jvm_package_files(root, node, def_lines, package, language)
    return files, package, reasons


def _rust_path_files(root: Path, node: GraphNode) -> tuple[list[str], list[str]]:
    """``(files, reasons)``: Rust files that may name *node* through a path.

    Another file reaches a Rust item through a ``use`` (an importer, already
    scanned) or a path ending in ``::name`` (``crate::m::name``,
    ``super::name``, ``m::Type::name``), which needs no ``use``; the module
    itself is one file. Ceiling: a path split across lines before the name
    is missed.
    """
    from repowise.server.mcp_server._line_hits import _files_holding

    needle = f"::{_bare_name(node)}"
    held = _files_holding(root, needle)
    if held is None:
        return [], [f"rust: could not search for {needle}"]
    exts = REGISTRY.extensions_for(("rust",))
    return sorted(f for f in held if PurePosixPath(f).suffix in exts), []


def _jvm_package_files(
    root: Path, node: GraphNode, def_lines: list[str], package: str, language: str
) -> tuple[list[str], list[str]]:
    """``(files, reasons)``: JVM files that declare *package* or name the symbol in it.

    A JVM package can span directories (src/main and src/test) or sit off its
    path, and another package can name the symbol fully qualified with no
    import, which the graph records no edge for: both are found by text.
    Ceilings: the needles are literal, so ``package  a.b`` with odd spacing is
    missed, and gitignored sources (build/generated) are not searched, by design.
    """
    from repowise.server.mcp_server._line_hits import _files_holding

    def_file = node.file_path
    exts = _JVM_EXTENSIONS
    top = id_segment_name(node.node_id.split("::")[1]) if "::" in node.node_id else _bare_name(node)
    needles = [f"package {package}", f"{package}.{top}"]
    if PurePosixPath(def_file).suffix == ".kt":
        # Java reaches a top-level Kotlin declaration through the file's facade
        # class, ``UtilKt`` or its ``@file:JvmName``, never by the bare name.
        facade = next(filter(None, map(_JVM_NAME.match, def_lines)), None)
        stem = facade.group(1) if facade else f"{PurePosixPath(def_file).stem}Kt"
        needles.append(f"{package}.{stem}")
    files: set[str] = set()
    reasons: list[str] = []
    for needle in needles:
        held = _files_holding(root, needle)
        if held is None:
            reasons.append(f"{language}: could not search for {needle}")
        else:
            files.update(f for f in held if PurePosixPath(f).suffix in exts)
    return sorted(files), reasons


def _live_definition(root: Path, node: GraphNode, name: str, language: str) -> tuple[int, int]:
    """*node*'s bounds re-parsed from its edited file; ``(0, 0)`` when it is not found."""
    text = read_repo_file_text(root, node.file_path, allow_extracted=False)
    if text is None:
        return (0, 0)
    row = WikiSymbol(
        file_path=node.file_path,
        symbol_id=node.node_id,
        name=name,
        language=language,
        # Holds the parser's parent name; the id match is tried first anyway.
        parent_name=node.parent_symbol_id,
        start_line=node.start_line or 0,
        end_line=node.end_line or 0,
    )
    return (relocate_symbol(row, text) if text is not None else None) or (0, 0)


def _edge_names(raw: str | None) -> list[str]:
    """The JSON name list on an edge column; empty when absent or malformed."""
    try:
        return [str(n) for n in json.loads(raw or "[]")]
    except (TypeError, ValueError):
        return []


class _EdgeFacts(NamedTuple):
    """What the edges into the symbol say about its call sites."""

    call_lines: dict[str, set[int]]
    uncertain: bool
    guessed: bool
    dynamic: bool
    unlined: bool


class _ScanResult(NamedTuple):
    """The fields :func:`_scan` returns, by name."""

    sites: list[dict[str, Any]]
    unreadable: list[str]
    stale: int
    renamed_in: set[str]
    is_default: bool
    python_aliases: dict[str, set[str]]
    packages: dict[str, str]
    own_member: list[str]
    on_object: list[str]
    unparsed: list[str]


async def _edges_into(session: AsyncSession, repo_id: str, node: GraphNode) -> list[Any]:
    """Edges targeting *node*, plus dynamic uses of its file."""
    cols = (
        GraphEdge.source_node_id,
        GraphEdge.target_node_id,
        GraphEdge.edge_type,
        GraphEdge.imported_names_json,
        GraphEdge.call_lines_json,
        GraphEdge.confidence,
        GraphEdge.resolution_origin,
    )
    return (
        await session.execute(
            select(*cols).where(
                GraphEdge.repository_id == repo_id,
                or_(
                    GraphEdge.target_node_id == node.node_id,
                    (GraphEdge.target_node_id == node.file_path)
                    & (GraphEdge.edge_type == "dynamic_uses"),
                ),
            )
        )
    ).all()


async def _importer_files(
    session: AsyncSession,
    repo_id: str,
    def_file: str,
    name: str,
    edges: list[Any],
    exclude_spec: Any = None,
) -> tuple[set[str], set[str], bool]:
    """``(files, holders, cut)``: the definition file, its importers, and files
    re-exporting the name onward; *holders* the files the walk followed (the
    definition and each file that may bind the name); *cut* when the walk
    stopped at its ceiling. An importer *exclude_spec* matches is neither a
    candidate nor a hop onward."""
    # A package barrel's own importers are scanned too.
    files: set[str] = {def_file}
    files.update(row[0] for row in edges if row[2] == "imports")
    frontier, seen = [def_file], {def_file}
    while frontier and len(files) <= MAX_IMPORTERS:
        rows: list[Any] = []
        for batch in chunked(frontier):
            rows += (
                await session.execute(
                    select(GraphEdge.source_node_id, GraphEdge.imported_names_json).where(
                        GraphEdge.repository_id == repo_id,
                        GraphEdge.edge_type == "imports",
                        GraphEdge.target_node_id.in_(batch),
                    )
                )
            ).all()
        frontier = []
        for src, names_json in filter_edge_rows(rows, exclude_spec, lambda r: (r[0],)):
            files.add(src)
            names = _edge_names(names_json)
            # Unknown names may carry this one onward, so they are followed too.
            if src not in seen and (not names or name in names or "*" in names):
                seen.add(src)
                frontier.append(src)
    return files, seen, bool(frontier)


def _edge_facts(edges: list[Any], node: GraphNode, name: str, files: set[str]) -> _EdgeFacts:
    """Call lines per file from the call edges; adds each calling file to *files*."""
    call_lines: dict[str, set[int]] = {}
    uncertain = guessed = dynamic = unlined = False
    for src, tgt, etype, names_json, lines_json, conf, origin in edges:
        if etype == "dynamic_uses":
            names = _edge_names(names_json)
            if tgt == node.node_id or not names or name in names:
                dynamic = True
            continue
        if tgt != node.node_id or etype in ("imports", "defines"):
            continue
        src_file = file_of_symbol(src)
        lines = {int(n) for n in _edge_names(lines_json) if n.isdigit()}
        if etype == "calls" and not lines:
            unlined = True
        if not lines:
            continue
        files.add(src_file)
        call_lines.setdefault(src_file, set()).update(lines)
        if (conf or 0) < _MIN_CALL_CONFIDENCE:
            uncertain = True
        if is_guess(origin, src):
            guessed = True
    return _EdgeFacts(call_lines, uncertain, guessed, dynamic, unlined)


async def _node_language(session: AsyncSession, repo_id: str, node: GraphNode) -> str:
    """*node*'s language, else its file node's, lower-cased."""
    language = node.language or await session.scalar(
        select(GraphNode.language).where(
            GraphNode.repository_id == repo_id, GraphNode.node_id == node.file_path
        )
    )
    return (language or "").lower()


def _holds(root: Path, rel: str, name: str) -> bool:
    """Whether *rel* holds *name*; an unreadable file is kept for the scan to report."""
    if _state.request_context() is not None:
        text = read_repo_file_text(root, rel, allow_extracted=False)
        return text is None or name in text
    try:
        return name.encode() in (root / rel).read_bytes()
    except OSError:
        return True


def _capped_candidates(
    root: Path,
    name: str,
    files: set[str],
    unseen: list[str],
    held: set[str] | None,
    def_file: str,
    reasons: list[str],
) -> tuple[list[str], list[str]]:
    """Indexed and unindexed candidate files, together at most ``MAX_FILES``.

    *held* (the files git grep finds holding the name, ``None`` when git
    cannot say) narrows both lists first: a file without the name has no
    site. An indexed file git grep does not search (ignored, or binary to
    git) is kept when its bytes hold the name.
    """
    unindexed = sorted(set(unseen) - files)
    ordered = sorted(files)
    if held is not None:
        ordered = [f for f in ordered if f in held or f == def_file or _holds(root, f, name)]
        unindexed = [f for f in unindexed if f in held]
    over = len(ordered) + len(unindexed) - MAX_FILES
    if over > 0:
        reasons.append(
            f"over {MAX_FILES} candidate files: {over} not read, and sites_total counts only those read"
        )
        ordered = ordered[:MAX_FILES]
        unindexed = unindexed[: max(0, MAX_FILES - len(ordered))]
    return ordered, unindexed


def _unread_call_lines(
    call_lines: dict[str, set[int]], read: list[str], dirty: frozenset[str]
) -> int:
    """Graph call lines in files left out for not holding the name: stale, like
    any graph line the scan finds no name on."""
    kept = set(read) | dirty
    return sum(len(lines) for f, lines in call_lines.items() if f not in kept)


async def _definition_span(
    root: Path, node: GraphNode, name: str, language: str, dirty: frozenset[str]
) -> tuple[str, int, int]:
    """``(file, start, end)`` of the definition, re-parsed when its file has edits."""
    def_file = node.file_path
    if def_file in dirty:
        # Indexed bounds predate the edit; re-parse as get_symbol does.
        return (def_file, *await asyncio.to_thread(_live_definition, root, node, name, language))
    return (def_file, node.start_line or 0, node.end_line or node.start_line or 0)


def _module_names(path: str) -> set[str]:
    """Names an import of the module at *path* spells: its stem, its package's
    for a Python ``__init__``, and also its directory's for a JavaScript ``index``."""
    p = PurePosixPath(path)
    python = p.suffix in _PYTHON_EXTENSIONS
    if p.stem == "__init__" and python:
        return {p.parent.name}
    if p.stem == "index" and not python:
        return {p.parent.name, p.stem}
    return {p.stem}


# ``import * as ns from "./m"``, ``const ns = require("./m")`` and TypeScript's
# ``import ns = require("./m")``: a whole module bound. A ``require`` must end
# the value: ``require("./m").helper`` binds a member, not the module.
_JS_NAMESPACE = re.compile(
    r"\*\s*as\s+([A-Za-z_$][\w$]*)"
    r"|(?:const|let|var|import)\s+([A-Za-z_$][\w$]*)\s*=\s*require\s*\(\s*"
    r"""["'`][^"'`\n]+["'`]\s*\)\s*(?:[;,]|//|$)"""
)


def _js_import_targets(path: str) -> set[str]:
    """Paths a relative import of the JavaScript module at *path* resolves from:
    the file without its extension, and its directory for an ``index``."""
    stem, _ = posixpath.splitext(path)
    if posixpath.basename(stem) != "index":
        return {stem}
    return {stem, posixpath.dirname(stem) or "."}


def _js_namespaces(text: str, rel: str, module_paths: set[str], stems: set[str]) -> set[str]:
    """Names one JavaScript or TypeScript import line in *rel* binds to a whole
    module of *module_paths* (spelled by one of *stems*).

    A relative specifier is resolved against *rel*'s directory; a package
    specifier is matched by its last segment.
    """
    source = _IMPORT_SOURCE.search(text)
    spec = (source.group(1) or source.group(2)) if source is not None else None
    if not spec:
        return set()
    if spec.startswith("."):
        target = posixpath.normpath(posixpath.join(posixpath.dirname(rel), spec))
        # ``./user.service`` and ``./a.js`` both name their module file.
        named = {target, posixpath.splitext(target)[0]}
        if not any(named & _js_import_targets(p) for p in module_paths):
            return set()
    else:
        path = PurePosixPath(spec)
        # ``pkg/index`` names the package by its directory, as ``pkg`` does.
        base = path.parent.name if path.stem == "index" else path.name
        if not base or not {base, PurePosixPath(base).stem} & stems:
            return set()
    return {m.group(1) or m.group(2) for m in _JS_NAMESPACE.finditer(text)}


def _module_bindings(
    lines: list[str], imports: set[int], rel: str, module_paths: set[str], python: bool
) -> set[str]:
    """Local names the import lines of *rel* bind to a whole module of *module_paths*.

    Python binds a module by ``import`` (its name or an ``as`` alias);
    JavaScript and TypeScript by ``import * as ns`` or ``require``.
    """
    stems = {s for p in module_paths for s in _module_names(p)}
    local: set[str] = set()
    for n in imports:
        text = lines[n - 1]
        if not python:
            local |= _js_namespaces(text, rel, module_paths, stems)
            continue
        for stem in stems:
            esc = re.escape(stem)
            local.update(m.group(1) for m in re.finditer(rf"(?<!\w){esc}\s+as\s+(\w+)", text))
            plain = list(re.finditer(rf"(?<![\w.]){esc}(?![\w.])(?!\s+as\b)", text))
            if _outside_module(text, plain):
                local.add(stem)
    return local


def _hands_on_module(root: Path, rel: str, module_paths: set[str]) -> bool:
    """Whether *rel* binds one of *module_paths* as a module object and hands
    that binding on as a whole value: ``return mod``, ``yield mod``, ``m = mod``,
    or in a JavaScript literal (``{ ns }``).

    Ceiling: ``import pkg.mod`` binds ``pkg``, which is not followed; nor is
    ``f(mod)``, which tests write for every ``monkeypatch.setattr(mod, ...)``.
    """
    lines = _read_lines(root, rel)
    if lines is None:
        return False
    imports = _import_lines(lines)
    python = Path(rel).suffix in _PYTHON_EXTENSIONS
    local = _module_bindings(lines, imports, rel, module_paths, python)
    if not local:
        return False
    alt = "|".join(re.escape(a) for a in sorted(local))
    # A Python keyword argument (``patch.object(target=mod, ...)``) stays
    # out, as ``f(mod)`` does; JavaScript ends the value at more tokens.
    # A JavaScript ``!`` ends it as a non-null assertion, not as ``!=``.
    end = r"\s*(?:#|;|$)" if python else r"(?:\s*(?:[;}),]|!(?!=)|//|$)|\s+(?:as|satisfies)\b)"
    # A JavaScript literal holding it hands it on too: ``{ ns }``, ``[x, ns]``,
    # ``{ k: ns }``; a comma counts only inside an open ``{`` or ``[``, so
    # ``f(a, ns, b)`` stays out. A Python one stays out: tests patch
    # ``{"m": mod}`` into ``sys.modules`` as they pass ``f(mod)``.
    # Ceiling: an element alone on its line is not read.
    literal = (
        ""
        if python
        else rf"|(?:[{{\[](?:[^(){{}}\[\]]*,)?|:)\s*(?:{alt})\s*[,}}\]]"
    )
    handed = re.compile(
        rf"(?:\b(?:return|yield|export\s+default)\s+|(?<![=!<>])=>?\s*)(?:{alt}){end}{literal}"
    )
    return any(handed.search(t) for n, t in enumerate(lines, 1) if n not in imports)


async def _module_object_reasons(
    session: AsyncSession,
    repo_id: str,
    root: Path,
    on_object: list[str],
    holders: set[str],
    exclude_spec: Any = None,
) -> list[str]:
    """Why uses on an object no import binds may be the symbol's.

    A file that imports a module holding the name as a module object and
    hands that object on (``def load(): import mod; return mod``, then
    ``m = load(); m.name()``) reaches the symbol through a binding neither
    the graph nor the scan follows, so such a use was left out.
    """
    if not on_object or not holders:
        return []
    rows = (
        await session.execute(
            select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.edge_type == "imports",
                GraphEdge.source_node_id.in_(on_object),
                GraphEdge.target_node_id.in_(list(holders)),
            )
        )
    ).all()
    rows = filter_edge_rows(rows, exclude_spec, lambda r: (r[0], r[1]))
    imported: dict[str, set[str]] = {}
    for src, tgt in rows:
        imported.setdefault(src, set()).add(tgt)
    files = [
        rel
        for rel in sorted(imported)
        if await asyncio.to_thread(_hands_on_module, root, rel, imported[rel])
    ]
    if not files:
        return []
    return [f"may be called through a module object outside an import: {', '.join(files[:3])}"]


async def _python_alias_exports(
    session: AsyncSession,
    repo_id: str,
    python_aliases: dict[str, set[str]],
    renamed_in: set[str],
    exclude_spec: Any = None,
) -> None:
    """Add to *renamed_in* each file whose Python alias another file, not one
    *exclude_spec* matches, imports."""
    if not python_aliases:
        return
    # Any module-level Python name is importable, so an alias another file
    # imports (or may, by unknown names or ``*``) leaves its file.
    rows = await session.execute(
        select(
            GraphEdge.source_node_id, GraphEdge.target_node_id, GraphEdge.imported_names_json
        ).where(
            GraphEdge.repository_id == repo_id,
            GraphEdge.edge_type == "imports",
            GraphEdge.target_node_id.in_(list(python_aliases)),
        )
    )
    for _src, tgt, names_json in filter_edge_rows(rows.all(), exclude_spec, lambda r: (r[0],)):
        names = _edge_names(names_json)
        if not names or "*" in names or python_aliases[tgt] & set(names):
            renamed_in.add(tgt)


def _evidence_reasons(scan: _ScanResult, facts: _EdgeFacts) -> list[str]:
    """Why the scan and the graph edges leave the set incomplete."""
    reasons: list[str] = []
    if scan.unreadable:
        reasons.append(f"unreadable: {', '.join(scan.unreadable[:3])}")
    if scan.unparsed:
        reasons.append(
            f"does not parse as Python, so a listed line may be no use: {', '.join(scan.unparsed[:3])}"
        )
    if scan.stale:
        reasons.append(f"stale: {scan.stale} graph call lines no longer name it")
    if facts.unlined:
        reasons.append("call edges without line numbers")
    if facts.uncertain:
        reasons.append("low-confidence call edges")
    if facts.guessed:
        reasons.append(f"a call {GUESS_PHRASE}")
    if facts.dynamic:
        reasons.append("dynamic use of the symbol or its file")
    return reasons


def _foreign_package_files(
    package_files: list[str],
    scanned: set[str],
    packages: dict[str, str],
    package: str | None,
    language: str,
) -> list[str]:
    """Go files in the definition's directory that declare another package."""
    # The directory is not the package then. Its external test package
    # ``<name>_test`` imports it like any other.
    return [
        f
        for f in package_files
        if language == "go" and f in scanned and packages.get(f) not in (package, f"{package}_test")
    ]


def _scope_reasons(
    node: GraphNode, scan: _ScanResult, foreign: list[str], language: str, unindexed: set[str]
) -> list[str]:
    """Why renames, default exports, members or unindexed edits leave the set incomplete."""
    reasons: list[str] = []
    if foreign:
        reasons.append(f"{language}: another package shares its directory: {', '.join(foreign[:3])}")
    if scan.renamed_in:
        reasons.append(f"renamed on import or export: {', '.join(sorted(scan.renamed_in)[:3])}")
    if scan.is_default:
        reasons.append("default export: importers may rename it")
    if scan.own_member:
        reasons.append(
            "another class defines its own member of that name, whose uses are not listed: "
            + ", ".join(scan.own_member[:3])
        )
    touched = sorted({s["path"] for s in scan.sites if s["path"] in unindexed})
    if touched:
        reasons.append(f"unindexed edits name it: {', '.join(touched[:3])}")
    has_definition = any(s["kind"] == "definition" for s in scan.sites)
    if not has_definition and node.file_path not in scan.unreadable:
        reasons.append("definition not found at its indexed line")
    return reasons


def _language_family(language: str) -> tuple[str, ...]:
    """The languages whose files can call a member *language* defines."""
    if language in ("typescript", "javascript"):
        return ("typescript", "javascript")
    return _JVM if language in _JVM else (language,)


# ``{ a: b } = await import(...)`` and ``export { a as b } from``, on one line or several.
_FOREIGN_NAMES = re.compile(
    r"\{([^{}]*)\}\s*(?:from\b|=\s*(?:await\s+)?(?:require|import)\b)"
)


def _imports_renamed(rel: str, lines: list[str], name: str) -> bool:
    """Whether this file takes *name* from another file under another name."""
    python = Path(rel).suffix in _PYTHON_EXTENSIONS
    imports = _import_lines(lines) - _import_lines(lines, _EXPORT_START)
    if _renames(lines, name, imports, python)[1]:
        return True
    esc = re.escape(name)
    other = re.compile(rf"(?<![\w$.]){esc}\s*(?::|\bas\b)\s*(?!{esc}\b)[\w$]")
    return any(other.search(m[1]) for m in _FOREIGN_NAMES.finditer("\n".join(lines)))


def _defines_own(lines: list[str], name: str) -> bool:
    """Whether *lines* define a symbol of their own called *name*.

    Such a file's uses are that symbol's, not this one's (a mirrored
    constant, another package's class of the same name), so it is no
    evidence of a missed site, unless it also imports the name under another
    (:func:`_imports_renamed`). A declaration keyword, a typed method
    header, or a plain assignment of the name counts. An assignment only
    counts outside any open bracket: ``name=name`` inside an open call is
    a keyword argument, which is a use, so bracket depth is tracked (a
    plain count, as for import statements) and the line must open at
    depth zero.
    """
    esc = re.escape(name)
    own = re.compile(
        r"^\s*(?:(?:export|public|private|protected|static|final|abstract|sealed|open|"
        r"pub(?:\([^)]*\))?)\s+)*"
        rf"(?:(?:async\s+)?(?:def|fn|func|function|sub)\s+(?:\([^)]*\)\s*)?{esc}\s*[(<]"
        rf"|(?:class|interface|enum|struct|trait|protocol|record|object|type)\s+{esc}\b"
        rf"|(?:const|let|var|val)\s+{esc}\b"
        rf"|(?!(?:return|if|while|for|new|throw|yield|await|case|else|default|do|typeof|delete)\b)[\w<>\[\].?]+\s+{esc}"
        rf"\s*\([^)]*\)\s*(?:throws\s+[\w.,\s]+)?[{{;])"
    )
    assign = re.compile(rf"^\s*{esc}\s*(?::[^=]+)?=(?!=)")
    depth = 0
    for text in lines:
        if own.match(text) or (depth == 0 and assign.match(text)):
            return True
        depth = max(
            0, depth + sum(text.count(c) for c in "({[") - sum(text.count(c) for c in ")}]")
        )
    return False


def _unscanned_hits(
    root: Path, node: GraphNode, candidates: list[str], member_exts: frozenset[str] | None
) -> tuple[str | None, list[str], int]:
    """``(first same-family file, other files, unverified rest)`` among
    *candidates* that name *node*.

    *member_exts* is the member's language-family extensions, or ``None``
    for a symbol that is not a member. A same-family file naming a member
    is reported even when it defines its own symbol of the name: it may
    still reach the target through an untyped receiver, so the same-name
    carve-out applies only outside the family (and to non-members).
    Same-family files are read first, so the member answer is settled
    before other languages spend the read ceiling; reading stops once
    three other files are named or ``_MAX_UNSCANNED_FILES`` files have
    been read. The rest are only known to hold the name as text, and are
    counted, not read.
    """
    name, spelling = _bare_name(node), _spelling(node)
    if member_exts is not None:
        candidates = sorted(
            candidates, key=lambda rel: PurePosixPath(rel).suffix not in member_exts
        )
    member_hit: str | None = None
    others: list[str] = []
    for i, rel in enumerate(candidates):
        if len(others) >= 3 or i >= _MAX_UNSCANNED_FILES:
            return member_hit, others, len(candidates) - i
        lines = _read_lines(root, rel)
        word = spelling.of(rel)
        if lines is not None and not any(word.search(t) for t in lines):
            continue
        if member_exts is not None and PurePosixPath(rel).suffix in member_exts:
            # The first such file is enough to say why, and keeps the reason short.
            member_hit = member_hit or rel
        elif (
            lines is not None
            and _defines_own(lines, name)
            and not _imports_renamed(rel, lines, name)
        ):
            continue
        else:
            others.append(rel)
    return member_hit, others, 0


def _unscanned_reasons(
    root: Path,
    node: GraphNode,
    language: str,
    scanned: set[str],
    held: set[str] | None,
) -> list[str]:
    """Why files outside the scan may hold sites the list does not show.

    The scan reads the definition's importers (and its package). A file
    that never imports it can still name the symbol: a member through a
    receiver of unknown type, and any symbol as a string key, a dotted
    path in config, or a template name. So a file git grep finds holding
    the name, outside the scan, that names it as a word may hold another
    site, whatever its language. Documents are left out: naming it there
    is the wider ``doc`` kind, and release notes record history. So are
    vendored and generated files (a lockfile, a bundle, a generator's
    output): nobody edits them by hand, so they hold no site to change. A file
    defining its own symbol of the name is left out too, except a
    same-family file naming a member, which may still call the target's.
    A file outside the running search's scope is left out as well: the
    lines are complete for the scope, not for the repository.
    """
    member = node.kind in _MEMBER_KINDS or node.node_id.count("::") > 1
    exts = REGISTRY.extensions_for(_language_family(language)) if member else ()
    if member and (not exts or held is None):
        return ["member: calls through untyped receivers are not scanned"]
    if held is None:
        return []
    candidates = [rel for rel in sorted(held - scanned) if _may_hold_a_site(rel) and searched(rel)]
    member_hit, others, more = _unscanned_hits(root, node, candidates, exts if member else None)
    return _unscanned_phrases(member_hit, others, more)


def _may_hold_a_site(rel: str) -> bool:
    """Whether an unscanned file holding the name could hold a site to edit:
    not a document, and not vendored or generated (see ``_unscanned_reasons``)."""
    return (
        classification_token(rel) not in DOC_EXTENSIONS
        and path_origin(rel) not in UNMAINTAINED_ORIGINS
    )


def _unscanned_phrases(member_hit: str | None, others: list[str], more: int) -> list[str]:
    """The reasons :func:`_unscanned_hits`'s answer gives."""
    reasons: list[str] = []
    if member_hit is not None:
        reasons.append(f"member: an unscanned file names it: {member_hit}")
    if others:
        reason = f"an unscanned file names it: {', '.join(others[:3])}"
        if more:
            reason += f" and {more} more unscanned files hold the name"
        reasons.append(reason)
    elif more:
        # The read ceiling stopped the check before these could be
        # cleared, so the set cannot answer complete on their account.
        reasons.append(f"{more} more unscanned files hold the name")
    return reasons


async def _dispatch_kin(
    session: AsyncSession, repo_id: str, node: GraphNode, exclude_spec: Any = None
) -> tuple[list[str], list[str]]:
    """``(base methods, overriding methods)`` *node* is joined to by ``dispatches_to``,
    leaving out those in files *exclude_spec* matches."""
    rows = (
        await session.execute(
            select(GraphEdge.source_node_id, GraphEdge.target_node_id).where(
                GraphEdge.repository_id == repo_id,
                GraphEdge.edge_type == "dispatches_to",
                GraphEdge.confidence >= _MIN_CALL_CONFIDENCE,
                or_(
                    GraphEdge.target_node_id == node.node_id,
                    GraphEdge.source_node_id == node.node_id,
                ),
            )
        )
    ).all()
    rows = filter_edge_rows(rows, exclude_spec, lambda r: (r[0], r[1]))
    bases = sorted({src for src, tgt in rows if tgt == node.node_id and src != node.node_id})
    overrides = sorted({tgt for src, tgt in rows if src == node.node_id and tgt != node.node_id})
    return bases, overrides


def _dispatch_reasons(bases: list[str], overrides: list[str]) -> list[str]:
    """Why a method that answers for a base method, or is overridden, has sites
    the name scan cannot attribute: calls written against the base type, and
    the overriding definitions a rename or signature change also reaches."""
    reasons: list[str] = []
    if bases:
        reasons.append(f"calls through the base method are not listed: {', '.join(bases[:3])}")
    if overrides:
        reasons.append(
            f"{len(overrides)} overriding methods are not listed: {', '.join(overrides[:3])}"
        )
    return reasons


def _site_order(site: dict[str, Any], flags: FileTestFlags) -> tuple[Any, ...]:
    """The definition first, code before other definitions and documents,
    production before tests."""
    return (
        site["kind"] != "definition",
        _TRAILING_KINDS.get(site["kind"], 0),
        flags.is_test_material(site["path"]),
        site["path"],
        site["line"],
    )


def _served_sites(sites: list[dict[str, Any]], reasons: list[str]) -> dict[str, Any]:
    """Cap the ordered *sites* into the flat reply search_codebase merges."""
    for site in sites:
        # Facts the edit-set block reads; a flat row keeps its structural kind.
        site.pop("alias", None)
        site.pop("prose", None)
        site.pop("cols", None)
        site.pop("source", None)
    if len(sites) > MAX_SITES:
        reasons.append(f"over {MAX_SITES} sites")
    out: dict[str, Any] = {"sites": sites[:MAX_SITES], "complete": not reasons}
    if len(sites) > MAX_SITES:
        out["sites_omitted"] = len(sites) - MAX_SITES
    if reasons:
        out["reasons"] = reasons
    return out


def _holding(root: Path, name: str) -> set[str] | None:
    """The files whose text holds *name*; ``None`` when git cannot say."""
    from repowise.server.mcp_server._line_hits import _files_holding

    held = _files_holding(root, name)
    return None if held is None else set(held)


async def _edit_set(
    session: AsyncSession,
    repo_id: str,
    repo_root: str | Path,
    node: GraphNode,
    *,
    wider: bool,
    exclude_spec: Any = None,
    flags: FileTestFlags | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(sites, reasons)``: every live site naming *node*, uncapped, and why
    the list may not be all of them.

    A file *exclude_spec* matches is never read, listed or named in a reason,
    and its graph rows decide nothing: the index can keep rows for a file
    excluded after it was built.
    """
    root = Path(repo_root).resolve()
    name = _bare_name(node)
    reasons: list[str] = []
    spec = exclude_spec

    edges = filter_edge_rows(await _edges_into(session, repo_id, node), spec)
    files, holders, cut = await _importer_files(session, repo_id, node.file_path, name, edges, spec)
    if cut:
        reasons.append(f"over {MAX_IMPORTERS} importing files")
    facts = _edge_facts(edges, node, name, files)

    unseen = await asyncio.to_thread(_unseen_dirty_files, root, str(repo_root))
    if unseen is None:
        reasons.append("working tree status unknown")
        unseen = []
    unseen = filter_path_list(unseen, spec)
    row_commit = await session.scalar(
        select(Repository.head_commit).where(Repository.id == repo_id)
    )
    committed, why = await asyncio.to_thread(
        _committed_since_index, root, str(repo_root), row_commit
    )
    reasons += why
    # Committed since the index or edited since: either way the graph's lines
    # predate the file, so it is read like an uncommitted edit.
    unseen = sorted(set(unseen) | set(filter_path_list(committed, spec)))
    unseen = [f for f in unseen if not is_private_path(f)]
    dirty = frozenset(unseen)

    language = await _node_language(session, repo_id, node)
    package_files, package, why = await asyncio.to_thread(_package_scope, root, node, language)
    package_files = filter_path_list(package_files, spec)
    files.update(package_files)
    reasons += why

    held = await asyncio.to_thread(_holding, root, name)
    if held is not None and spec:
        held = set(filter_path_list(sorted(held), spec))
    ordered, unindexed = await asyncio.to_thread(
        _capped_candidates, root, name, files, unseen, held, node.file_path, reasons
    )
    definition = await _definition_span(root, node, name, language, dirty)
    bases, overrides = await _dispatch_kin(session, repo_id, node, spec)
    scope = _Scope(
        node.kind in _MEMBER_KINDS or node.node_id.count("::") > 1,
        _spelling(node),
        frozenset(file_of_symbol(i) for i in bases + overrides),
        await asyncio.to_thread(_go_scope, root, node, language),
        await sibling_twins(
            session, repo_id, node, name, {*bases, *overrides}, dirty, exclude_spec=spec
        ),
    )
    scan = _ScanResult(
        *await asyncio.to_thread(
            _scan, root, ordered + unindexed, name, definition, facts.call_lines, dirty, scope
        )
    )
    # Past the file cap the left-out files are said already; none is stale for it.
    if held is not None and len(ordered) + len(unindexed) < MAX_FILES:
        scan = scan._replace(
            stale=scan.stale + _unread_call_lines(facts.call_lines, ordered, dirty)
        )
    await _python_alias_exports(session, repo_id, scan.python_aliases, scan.renamed_in, spec)
    reasons += await _module_object_reasons(session, repo_id, root, scan.on_object, holders, spec)

    reasons += _evidence_reasons(scan, facts)
    scanned = set(ordered) - set(scan.unreadable)
    foreign = _foreign_package_files(package_files, scanned, scan.packages, package, language)
    reasons += _scope_reasons(node, scan, foreign, language, set(unindexed))
    reasons += await asyncio.to_thread(
        _unscanned_reasons,
        root,
        node,
        language,
        scanned | set(unindexed) | set(scan.unreadable),
        held,
    )
    reasons += _dispatch_reasons(bases, overrides)
    if wider:
        reasons += await _widen(
            session, repo_id, root, node, name, ordered + unindexed, scan.sites, spec
        )
    if flags is None:
        flags = await file_test_flags(session, repo_id, (s["path"] for s in scan.sites))
    scan.sites.sort(key=lambda site: _site_order(site, flags))
    return scan.sites, reasons


def _go_scope(root: Path, node: GraphNode, language: str) -> Any:
    """A Go symbol's package, which judges the qualified uses in each file."""
    if language != "go":
        return None
    return go_target(root, node.file_path, _read_lines(root, node.file_path) or [])


async def reference_edit_set(
    session: AsyncSession,
    repo_id: str,
    repo_root: str | Path,
    node: GraphNode,
    *,
    wider: bool = False,
    exclude_spec: Any = None,
    flags: FileTestFlags | None = None,
) -> dict[str, Any]:
    """Every live site naming *node*, classified, with a completeness verdict.

    Returns ``{"sites": [{"path", "line", "kind", "text"}], "complete": bool}``
    plus ``reasons`` when incomplete and ``sites_omitted`` past the cap. Kinds:
    definition | import | call | reference | string (the name spelled inside a
    string, such as a mock patch target), and with *wider* also reexport |
    same_name | doc (see :mod:`._edit_sites_wider`). search_codebase serves
    these rows; get_context serves :func:`edit_set_block`.
    """
    sites, reasons = await _edit_set(
        session, repo_id, repo_root, node, wider=wider, exclude_spec=exclude_spec, flags=flags
    )
    return _served_sites(sites, reasons)


def _block_kind(site: dict[str, Any]) -> str:
    if site.get("prose"):
        return "prose"
    return "alias" if site.get("alias") else site["kind"]


def _file_lines(
    sites: list[dict[str, Any]], prose: bool
) -> tuple[dict[str, dict[str, list[int]]], int]:
    """``(lines by kind per file, prose lines left out)``, files in serving order."""
    by_file: dict[str, dict[str, list[int]]] = {}
    left_out = 0
    for site in sites:
        kind = _block_kind(site)
        if kind == "prose" and not prose:
            left_out += 1
            continue
        # A document row stands for every line of it naming the symbol.
        by_file.setdefault(site["path"], {}).setdefault(kind, []).extend(
            site.get("lines") or [site["line"]]
        )
    return {
        path: {k: sorted(set(kinds[k])) for k in _BLOCK_KINDS if k in kinds}
        for path, kinds in by_file.items()
    }, left_out


async def edit_set_block(
    session: AsyncSession,
    repo_id: str,
    repo_root: str | Path,
    node: GraphNode,
    collector: OmissionCollector | None = None,
    *,
    prose: bool = False,
    exclude_spec: Any = None,
    rename_to: str | None = None,
) -> dict[str, Any]:
    """get_context's ``references`` block: the edit set, one entry per file.

    ``files`` maps each path to its line numbers by kind, plus ``in`` (each
    enclosing symbol's lines, served files only): definition |
    import | call | alias (a use through an import alias) | reference | string |
    reexport | same_name (another symbol of that name) | doc, and with
    *prose* also prose (a comment, docstring or sentence naming it; counted
    in ``prose_lines`` otherwise). ``sites_total`` counts every listed line.
    Past the block's share of the response budget the leading files are
    served and the rest go to *collector*, with ``files_total`` and
    ``complete: false``: nothing is left out without its count. With
    *rename_to* each served file also carries ``edits`` (see :func:`_rename_edits`).
    """
    from repowise.server.mcp_server._line_hits import line_read_memo

    # The candidate files and the document rows grep the same name: one git
    # grep serves both, as search_codebase's edit sets already share theirs.
    with line_read_memo():
        sites, reasons = await _edit_set(
            session, repo_id, repo_root, node, wider=True, exclude_spec=exclude_spec
        )
    by_file, left_out = _file_lines(sites, prose)
    budget = int(effective_char_budget() * _BLOCK_SHARE)
    # ``in`` only adds bytes, so the files that fit with it are a prefix of
    # those that fit without it: name the symbols there, then fit again.
    shown = {path: dict(kinds) for path, kinds in _fit(by_file, budget).items()}
    try:
        # A savepoint: the session is shared with the other get_context
        # sections, and on Postgres a failed statement poisons the transaction.
        async with session.begin_nested():
            ranges = await enclosing_ranges(session, repo_id, shown.keys())
        _name_enclosing(shown, ranges)
    except SQLAlchemyError:
        _log.warning("references: enclosing symbols failed for %s", node.node_id, exc_info=True)
    shown = _fit(shown, budget)
    left: dict[str, Any] = {}
    if rename_to:
        editable = [s for s in sites if s["path"] in shown and _editable(s, prose)]
        edits = await asyncio.to_thread(
            _rename_edits, Path(repo_root).resolve(), editable, node, rename_to
        )
        left = _attach_edits(shown, edits, budget)
        _report_left(collector, node.node_id, "references.edits", left)
    cut = len(shown) < len(by_file)
    if cut:
        where = "the rest are under _meta.omitted" if collector is not None else "the rest are not shown"
        reasons.append(f"{len(shown)} of {len(by_file)} files shown to fit the response; {where}")
        rest = {p: k for p, k in by_file.items() if p not in shown}
        _report_left(collector, node.node_id, "references.files", rest)
    out: dict[str, Any] = {
        "complete": not reasons,
        "not_searched": NOT_SEARCHED,
        "sites_total": sum(len(n) for kinds in by_file.values() for n in kinds.values()),
    }
    if cut:
        out["files_total"] = len(by_file)
    if left:
        out["edits_omitted"] = list(left)
    if left_out:
        out["prose_lines"] = left_out
    if reasons:
        out["reasons"] = reasons
        # The budget cut names its own way back; any other reason means lines
        # the set may have missed, which a text search lists.
        if len(reasons) > cut:
            out["hint"] = incomplete_hint(_bare_name(node))
    out["files"] = shown
    return out


# Lines that do not spell the name itself: another symbol's, an import alias's, a re-export's.
_NO_EDIT_KINDS = frozenset({"alias", "same_name", "reexport"})


def _editable(site: dict[str, Any], prose: bool) -> bool:
    """Whether a rename edits *site*'s lines; prose only when *prose* is served."""
    kind = _block_kind(site)
    return kind not in _NO_EDIT_KINDS and (prose or kind != "prose")


def _module_path_re(def_path: str, name: str) -> re.Pattern[str]:
    """The spellings of *def_path*'s own module path (``pkg.name.x``, ``pkg/name``,
    ``./name``, ``name.py``, ``name.name``): a rename does not move a file."""
    mod = PurePosixPath(def_path)
    python = mod.suffix in (".py", ".pyi")
    if mod.stem == ("__init__" if python else "index"):
        mod = mod.parent  # a package's module is its folder
    stem, parent = re.escape(mod.stem), re.escape(mod.parent.name)
    paths_of = [rf"(?:{parent}|\.)/{stem}" if parent else rf"\./{stem}"]
    if mod.suffix:
        paths_of.append(rf"{stem}{re.escape(mod.suffix)}(?![\w$])")
    if python:
        # Dotted paths name Python modules; elsewhere (a Java class is its file) the symbol.
        paths_of += [
            rf"(?<![\w.]){stem}(?=\.{re.escape(name)}(?![\w$]))",
            r"^\s*import\s+\w+(?:\.\w+)+",
        ]
        if parent:
            # Only with a dot after: ``pkg.name(...)`` may call a package re-export.
            paths_of.append(rf"{parent}\.{stem}(?=\.)")
    return re.compile("|".join(paths_of))


def _site_lines(
    root: Path, site: dict[str, Any], read: dict[str, list[str]]
) -> list[tuple[int, str]]:
    """``(n, raw line)`` for each line *site* lists: its scanned text, else
    the file's, read once into *read*."""
    numbers = site.get("lines") or [site["line"]]
    source = site.get("source")
    if source is not None:
        return [(n, source) for n in numbers]
    path = site["path"]
    if path not in read:
        read[path] = _read_lines(root, path) or []
    lines = read[path]
    return [(n, lines[n - 1]) for n in numbers if n <= len(lines)]


def _kept_cols(
    old: str, cols: list[int] | None, word: re.Pattern[str], module: re.Pattern[str]
) -> list[int]:
    """The columns of *cols* (every whole word when ``None``) outside a module
    path or an import's module on *old*."""
    if cols is None:
        cols = [m.start() for m in word.finditer(old)]
    spans = [m.span() for m in module.finditer(old)]
    spans += [m.span(m.lastindex or 0) for m in _IMPORT_SOURCE.finditer(old)]
    return [c for c in cols if not any(a <= c < b for a, b in spans)]


def _replace_at(text: str, cols: list[int], width: int, new: str) -> str:
    """*text* with *width* characters at each of *cols* replaced by *new*."""
    for col in reversed(cols):
        text = text[:col] + new + text[col + width :]
    return text


def _rename_edits(
    root: Path, sites: list[dict[str, Any]], node: GraphNode, new: str
) -> dict[str, list[dict[str, Any]]]:
    """``{path: [{"line", "old", "new"}]}`` for each line of *sites* (already
    passed by :func:`_editable`): the raw line, and it with each spelling of
    *node*'s name replaced by *new*.

    A scanned site carries its line and the columns its judges kept; a document
    row is read again, every whole-word name on its lines replaced. Either way
    a spelling inside *node*'s own module path (:func:`_module_path_re`) or
    inside any import's module stays.
    """
    name = _bare_name(node)
    spelling, module = _spelling(node), _module_path_re(node.file_path, name)
    read: dict[str, list[str]] = {}
    out: dict[str, list[dict[str, Any]]] = {}
    for site in sites:
        for n, old in _site_lines(root, site, read):
            cols = _kept_cols(old, site.get("cols"), spelling.of(site["path"]), module)
            if cols:
                edit = {"line": n, "old": old, "new": _replace_at(old, cols, len(name), new)}
                out.setdefault(site["path"], []).append(edit)
    return {path: sorted(edits, key=lambda e: e["line"]) for path, edits in out.items()}


def _attach_edits(
    shown: dict[str, dict[str, Any]], edits: dict[str, list[dict[str, Any]]], budget: int
) -> dict[str, list[dict[str, Any]]]:
    """Give each served file its *edits* while the JSON fits *budget*; the
    edits left out, by file. Edits fill the room the served files leave; they
    never cost a file its lines."""
    left: dict[str, list[dict[str, Any]]] = {}
    used = len(json.dumps(shown, separators=(",", ":")))
    for path in shown:
        if path not in edits:
            continue
        cost = len(json.dumps({"edits": edits[path]}, separators=(",", ":")))
        if used + cost > budget:
            left[path] = edits[path]
            continue
        shown[path]["edits"] = edits[path]
        used += cost
    return left


def _report_left(
    collector: OmissionCollector | None, node_id: str, label: str, rest: dict[str, Any]
) -> None:
    """Record *rest* under ``_meta.omitted`` when there is any and a collector."""
    if rest and collector is not None:
        collector.add(f"{node_id} :: {label} not shown", rest)


def _fit(by_file: dict[str, dict[str, Any]], budget: int) -> dict[str, dict[str, Any]]:
    """The leading files of *by_file* whose JSON fits *budget* (at least one)."""
    shown: dict[str, dict[str, Any]] = {}
    used = 0
    for path, kinds in by_file.items():
        cost = len(json.dumps({path: kinds}, separators=(",", ":")))
        if shown and used + cost > budget:
            break
        shown[path] = kinds
        used += cost
    return shown


# Kinds that are a symbol's own line (or a document's), not a use inside another.
_NOT_ENCLOSED_KINDS = frozenset({"definition", "same_name", "doc"})


def _name_enclosing(by_file: dict[str, dict[str, Any]], ranges: dict[str, Any]) -> None:
    """Add ``in`` to each file's kinds: the lines inside each indexed symbol,
    each line counted once. Definitions, same-name definitions, documents and
    module-level lines are in no listed symbol."""
    for path, kinds in by_file.items():
        held: dict[str, list[int]] = {}
        for kind, lines in kinds.items():
            if kind in _NOT_ENCLOSED_KINDS:
                continue
            for n in lines:
                if name := enclosing_at(ranges, path, n):
                    held.setdefault(name, []).append(n)
        if held:
            kinds["in"] = {name: sorted(set(ns)) for name, ns in held.items()}


def incomplete_hint(name: str) -> str:
    """What to do when an edit set of *name* is not complete: the text search
    that lists every live line naming it, whatever the graph missed."""
    return (
        "Not every site is listed. Before answering, run "
        f'search_codebase(query="{_word_regex(name)}") for every line naming it.'
    )


def _word_regex(name: str) -> str:
    """A search_codebase regex query matching *name* as a whole word."""
    head = r"\b" if re.match(r"\w", name) else ""
    tail = r"\b" if re.search(r"\w$", name) else ""
    return f"{head}{re.escape(name)}{tail}"


async def _widen(
    session: AsyncSession,
    repo_id: str,
    root: Path,
    node: GraphNode,
    name: str,
    files: list[str],
    sites: list[dict[str, Any]],
    exclude_spec: Any = None,
) -> list[str]:
    """Add re-export, same-name and doc sites to *sites*, none in a file
    *exclude_spec* matches; why the docs may be short."""
    from repowise.server.mcp_server import _edit_sites_wider as wide

    seen = {(s["path"], s["line"]) for s in sites}
    found = await asyncio.to_thread(wide.reexport_sites, root, files, node.file_path)
    found += await wide.same_name_sites(session, repo_id, root, node, name)
    docs, reasons = await asyncio.to_thread(wide.doc_sites, root, name, _spelling(node).other)
    for site in found + docs:
        if is_excluded(site["path"], exclude_spec):
            continue
        if (site["path"], site["line"]) not in seen:
            seen.add((site["path"], site["line"]))
            sites.append(site)
    return reasons
