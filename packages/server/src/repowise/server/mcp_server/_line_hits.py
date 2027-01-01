"""The source lines a search for one identifier or literal names.

An identifier that resolves to one to three indexed symbols gets their edit
sets (definition, imports, calls, references) from :mod:`_edit_sites`, plus
the name's definitions in files the index never parsed (generated code). A
single-token query naming no indexed symbol (a number, a quoted string, an
unindexed name) is scanned for in every file git lists (tracked and
untracked, ignore rules applied), so config and docs the indexer never parsed
are read too. git grep narrows that list to the files holding the token;
without it the scan reads source files first. ``complete`` is true only when
nothing was skipped or capped, so the lines are every match.
"""

from __future__ import annotations

import asyncio
import codecs
import contextlib
import fnmatch
import logging
import os
import re
import stat
import subprocess
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Container, Generator, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from itertools import islice
from pathlib import Path
from typing import Any

from sqlalchemy import select

from repowise.core.code_origin import ship_rank
from repowise.core.fs_walk import PRUNED_DIRS, walk_repo
from repowise.core.ingestion.symbol_identity import make_symbol_id
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode
from repowise.core.private_paths import NOT_SEARCHED, is_private_path, servable_path
from repowise.core.repo_config import load_repo_config
from repowise.core.support_paths import file_population, is_doc_or_config_path
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._budget import OmissionCollector, register_post_enforce
from repowise.server.mcp_server._edit_sites import (
    _MAX_FILE_BYTES,
    MAX_REFERENCES_PER_FILE,
    MAX_TEXT_CHARS,
    SMALL_SET_LINES,
    _bare_name,
    _cap_references_per_file,
    _leaf,
    _read_lines,
    incomplete_hint,
    reference_edit_set,
)
from repowise.server.mcp_server._enclosing import enclosing_ranges, mark_enclosing
from repowise.server.mcp_server._federation import Federation
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import (
    NO_SOURCE_PREFIX,
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    is_excluded,
    no_source_reason,
    read_repo_file_text,
    serves_no_source,
)
from repowise.server.mcp_server._meta import EXHAUSTIVE_SWEEP_HINT, served_root
from repowise.server.mcp_server._query_shape import (
    _MAX_ALTERNATIVES,
    _NL_QUESTION_TOKENS,
    NOT_THE_NAMED_SYMBOL,
    _canonical_symbol_query,
    _identifier_candidates,
    _qual_norm,
    branch_literals,
    query_pattern,
    required_literal,
)
from repowise.server.mcp_server._search_scope import scope_phrase, search_scope, searched
from repowise.server.mcp_server._symbol_lookup import symbol_id_variants
from repowise.server.mcp_server._verify import name_at_line

_log = logging.getLogger("repowise.mcp.search")

MAX_LINES = 50
# A multi-word query's page rows already rank files, so its lines are a short
# lead-in (production first).
MAX_LINES_MIXED = 15
# Top directories a capped scan names as not scanned.
MAX_OMITTED_FILES = 5
OVER_LINES_MIXED = f"over {MAX_LINES_MIXED} lines for a multi-word query; search one name for more"
MAX_LINES_PER_FILE = 5
MAX_SYMBOLS = 3
MAX_SCAN_FILES = 20_000
MAX_SCAN_BYTES = 32_000_000
# Wall-clock ceiling on the literal scan; past it the lines are marked incomplete.
MAX_SCAN_SECONDS = 0.5
# Files a scan reads at once, and how many it reads before their turn. Opening a
# file can take longer than matching it (a virus scanner on access), so read one
# after another they spend the whole time budget.
_SCAN_READERS = 8
_READ_AHEAD = 16
# Past this git grep is abandoned for the Python scan.
_GIT_GREP_SECONDS = 5.0
_SNIFF_BYTES = 8192
# A file past the whole-read cap is streamed instead: a binary for the token, a
# text file for its lines. Past this neither is read; it is reported as skipped.
_MAX_STREAM_BYTES = 64_000_000
OVER_LINES = f"over {MAX_LINES} lines"
_KIND_ORDER = {"definition": 0, "import": 1, "call": 2, "reference": 3, "string": 4, "match": 5}
# Under the short mixed-query cap, call sites say more than imports.
_MIXED_KIND_ORDER = {
    "definition": 0, "call": 1, "import": 2, "reference": 3, "string": 3, "match": 3
}
_QUOTED = re.compile(r"""^(["'`])(.+)\1$""")
# One token: a name, a dotted name, a flag or hyphenated name
# (``--max-file-pages``, ``tree-sitter-c-sharp``), a suffix (``.pyi``) or a
# keyword argument (``response_model=``).
_TOKEN = re.compile(r"^(?:--?[A-Za-z_$]|\.?[A-Za-z0-9_$])[\w$.\-]*=?$")
# A token a symbol may be named by: a name or a dotted name.
_NAME_TOKEN = re.compile(r"[\w$][\w$.]*")
# Any letter opens a name, as ``\w`` in the hint's regex reads it (``été``).
_IDENTIFIER = re.compile(r"(?:[^\W\d]|\$)[\w$]*")
# Code punctuation: a leading decorator ``@``, an identifier glued to an opening
# ``(`` or ``{`` (``send(``), or a glued ``=`` (``path="/x"``). Prose such as
# ``Add (optional) support`` has a space before its parenthesis and matches none.
_CODE_PUNCT = re.compile(r"^@\w|[\w)\]][({]|\S=\S")
_DECL_WORDS = r"def|class|function|const|let|var|fn|func|type|interface|struct|enum"


def _literal(query: str) -> tuple[str, bool] | None:
    """``(needle, word_bounded)`` for a single-token or code-shaped query, else ``None``."""
    q = query.strip()
    if _QUOTED.match(q):
        # Kept quoted: :func:`_scan_listed` reads it as the exact text.
        return q, False
    if len(q) >= 2 and _TOKEN.match(q) and not q.endswith("."):
        return q, True
    if len(q) >= 2 and "/" in q and q.strip("./") and not any(char.isspace() for char in q):
        return q, False
    if _is_code_shaped(q):
        return q, False
    return None


def _is_code_shaped(q: str) -> bool:
    """A one-line, non-question query carrying code punctuation, scanned as-is."""
    if len(q) < 3 or "\n" in q or q.endswith("?"):
        return False
    words = q.split()
    if words[0].lower().rstrip(",.;:") in _NL_QUESTION_TOKENS:
        return False
    return _CODE_PUNCT.search(q) is not None


def _definition_re(needle: str, word: bool) -> re.Pattern[str]:
    """A line declaring *needle* as a name, or assigning it as a value."""
    esc = re.escape(needle)
    tail = r"(?![\w$])" if word else ""
    as_name = (
        rf"^\s*(?:[\w$.]+\.)?{esc}\s*=(?![=>])"
        rf"|^\s*[\"']?{esc}[\"']?\s*:"
        rf"|\b(?:{_DECL_WORDS})\s+{esc}{tail}"
    )
    as_value = (
        r"^\s*(?:[A-Za-z_$][\w$]*\s+)*[\"']?[A-Za-z_$][\w$.\-]*[\"']?"
        rf"(?:\s*:\s*[\w.\[\]<>| ]+)?\s*[:=]\s*[\"'`]?{esc}{tail}"
        r"[\"'`]?\s*[,;]?\s*(?:(?://|#).*)?$"
    )
    return re.compile(f"{as_name}|{as_value}" if word else as_value)


def _matching_lines(text: str, pattern: re.Pattern[str]) -> list[tuple[int, str]]:
    """``(line number, line)`` for up to one past the small-set size."""
    out: list[tuple[int, str]] = []
    line_no, counted_to, last_start = 1, 0, -1
    for m in pattern.finditer(text):
        start = text.rfind("\n", 0, m.start()) + 1
        if start == last_start:
            continue
        line_no += text.count("\n", counted_to, start)
        counted_to = last_start = start
        end = text.find("\n", start)
        out.append((line_no, text[start : end if end >= 0 else len(text)]))
        if len(out) > max(SMALL_SET_LINES, MAX_LINES_PER_FILE):
            break
    return out


# A regex query reads each line on its own, as grep does, and skips lines
# longer than this (minified bundles), where a search can run quadratic.
MAX_REGEX_LINE_CHARS = 4_000


def _regex_lines(
    lines: Any, pattern: re.Pattern[str], deadline: float
) -> tuple[list[tuple[int, str]], int] | None:
    """``(matching lines, long lines skipped)`` from an iterable of text
    lines; ``None`` when the deadline passes first."""
    out: list[tuple[int, str]] = []
    skipped = 0
    for n, line in enumerate(lines, 1):
        if n % 2_000 == 0 and time.monotonic() > deadline:
            return None
        if len(line) > MAX_REGEX_LINE_CHARS:
            skipped += 1
        elif pattern.search(line):
            out.append((n, line))
            if len(out) > max(SMALL_SET_LINES, MAX_LINES_PER_FILE):
                break
    return out, skipped


def _inside(rel: str) -> bool:
    """A relative path that cannot step out of the repo root."""
    p = Path(rel)
    return bool(rel) and not (p.is_absolute() or p.drive or p.root or ".." in p.parts)


def _resolves_inside(root: Path, rel: str) -> bool:
    """Whether *rel* resolves under *root*, symlinks followed."""
    try:
        return (root / rel).resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _looks_binary(head: bytes) -> bool:
    """A NUL or invalid UTF-8 in the first bytes: a document or archive, not text."""
    if b"\x00" in head:
        return True
    try:
        codecs.getincrementaldecoder("utf-8")().decode(head)
    except UnicodeDecodeError:
        return True
    return False


def _stream_contains(fh: Any, raw: bytes, chunk: int = 1 << 20) -> bool:
    """Whether *fh* holds *raw* anywhere, read from the start in chunks."""
    fh.seek(0)
    tail = b""
    while block := fh.read(chunk):
        if raw in block or raw in tail + block[: len(raw) - 1]:
            return True
        # Keep enough to catch a needle split across two chunks.
        tail = block[-(len(raw) - 1) :] if len(raw) > 1 else b""
    return False


def _stream_matching_lines(
    fh: Any, raw: bytes | None, pattern: re.Pattern[str], deadline: float
) -> list[tuple[int, str]] | None:
    """:func:`_matching_lines` for a text file too big to read whole, line by
    line; ``None`` when the scan's deadline passes first."""
    fh.seek(0)
    out: list[tuple[int, str]] = []
    for n, line in enumerate(fh, 1):
        if n % 10_000 == 0 and time.monotonic() > deadline:
            return None
        if raw is not None and raw not in line:
            continue
        text = line.decode("utf-8", errors="replace").removesuffix("\n")
        if pattern.search(text):
            out.append((n, text))
            if len(out) > max(SMALL_SET_LINES, MAX_LINES_PER_FILE):
                break
    return out


def _is_utf8(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _git_output(
    root: Path, args: list[str], timeout: float, ok: tuple[int, ...], *, stdin: bytes | None = None
) -> str | None:
    """What a git command prints, or ``None`` on failure."""
    from repowise.server.mcp_server import _state

    if not _state.git_available():
        return None
    stdin_args: dict[str, Any] = (
        {"input": stdin} if stdin is not None else {"stdin": subprocess.DEVNULL}
    )
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            timeout=timeout,
            check=False,
            **stdin_args,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode not in ok:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def _git_paths(
    root: Path, args: list[str], timeout: float, ok: tuple[int, ...], *, stdin: bytes | None = None
) -> list[str] | None:
    """The NUL-separated paths a git command prints, without pruned dirs and private
    files, or ``None`` on failure."""
    printed = _git_output(root, args, timeout, ok, stdin=stdin)
    if printed is None:
        return None
    return [p for p in dict.fromkeys(printed.split("\0")) if p and not _pruned(p)]


def _pruned(path: str) -> bool:
    """Whether a line search leaves *path* out: in a pruned dir, or private."""
    return not PRUNED_DIRS.isdisjoint(path.split("/")[:-1]) or is_private_path(path)


def _listed_files(root: Path) -> list[str]:
    """Tracked and untracked files minus ignored ones, or a pruned walk without git."""
    args = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    listed = _git_paths(root, args, 10, (0,))
    if listed is not None:
        return listed
    walked = (
        (Path(d) / f).relative_to(root).as_posix() for d, _, names in walk_repo(root) for f in names
    )
    return [f for f in walked if not is_private_path(f)]


# One line search's git grep answers, so the edit set's grep of a name also
# serves the unindexed-definition lookup. Set only inside one repo's line
# read, so no answer outlives it.
_HOLDING_MEMO: ContextVar[dict[tuple[Any, ...], list[str] | None] | None] = ContextVar(
    "_holding_memo", default=None
)


def _files_holding(
    root: Path, needle: str, *, word: bool = False, globs: tuple[str, ...] = ()
) -> list[str] | None:
    """:func:`_git_files_holding`, answered once per key inside one line read."""
    memo = _HOLDING_MEMO.get()
    if memo is None:
        return _git_files_holding(root, needle, word=word, globs=globs)
    key = (str(root), needle, word, globs)
    if key not in memo:
        memo[key] = _git_files_holding(root, needle, word=word, globs=globs)
    return memo[key]


def _grep_patterns(needle: str) -> list[bytes] | None:
    """Byte spellings of one literal, or None if git grep cannot preserve it."""
    if "\n" in needle or "\0" in needle:
        return None
    patterns = [needle.encode()]
    if not needle.isascii():
        # Git strips the CR from a CRLF-terminated pattern read with -f.
        if needle.endswith("\r"):
            return None
        with contextlib.suppress(UnicodeEncodeError):
            patterns.append(needle.encode("latin-1"))
    return patterns


def _git_files_holding(
    root: Path, needle: str, *, word: bool = False, globs: tuple[str, ...] = ()
) -> list[str] | None:
    """The files :func:`_listed_files` would list whose bytes hold *needle*, via git grep.

    With *word*, only as a whole word; with *globs*, only files they match.
    Return ``None`` when git cannot answer in time or match the needle literally.
    Search for UTF-8 and, when possible, Latin-1 so the reader can report
    matching non-UTF-8 files it could not scan.
    """
    patterns = _grep_patterns(needle)
    if patterns is None:
        return None
    # Tracked files only: ``--untracked`` makes git walk and read the whole work
    # tree instead of the index, several times slower on a large checkout. The
    # untracked files are listed once (see :func:`_untracked_files`) and read here.
    args = ["-c", "grep.fullName=false", "grep", "-l", "-z", "--no-color", "-F"]
    if word:
        args += ["-w"]
    stdin = None
    if needle.isascii():
        args += ["-e", needle]
    else:
        # Windows argv cannot carry arbitrary Latin-1 bytes.
        args += ["-f", "-"]
        stdin = b"\n".join(patterns) + b"\n"
    if globs:
        args += ["--", *globs]
    # Exit 1 is "no file matched".
    tracked = _git_paths(root, args, _GIT_GREP_SECONDS, (0, 1), stdin=stdin)
    if tracked is None:
        return None
    untracked = _untracked_holding(root, patterns, word=word, globs=globs)
    return None if untracked is None else tracked + untracked


def files_holding_each(root: Path, names: list[str]) -> tuple[dict[str, set[str]], set[str]] | None:
    """The files writing each of *names* as a whole word, from one git grep for
    them all, and the names no file of the repository writes: none of them
    unless every file was read. ``None`` when it did not finish.
    """
    args = ["-c", "grep.fullName=false", "grep", "-zowFa", "--no-color"]
    args += [x for n in names for x in ("-e", n)]
    printed = _git_output(root, args, _GIT_GREP_SECONDS, (0, 1))
    untracked = _untracked_files(root)
    added = None if untracked is None else _matches_in(root, untracked, names)
    if printed is None or added is None:
        return None
    # ``path NUL match`` per line, once for every match.
    hits = {tuple(line.split("\0", 1)) for line in printed.split("\n") if "\0" in line} | added
    hits = {(f, m) for f, m in hits if not is_private_path(f)}
    held: dict[str, set[str]] = {n: set() for n in names}
    # A match can spell a shorter name too: ``Client`` in ``Client.get``.
    spelled = {
        m: [n for n in names if re.search(_word_bounded(n), m)] for m in {m for _f, m in hits}
    }
    for f, m in hits:
        if not _pruned(f):
            for n in spelled[m]:
                held[n].add(f)
    written = {n for found in spelled.values() for n in found}
    # Another encoding spells a non-ASCII name in other bytes.
    absent = {n for n in names if n not in written and n.isascii()}
    return held, absent if absent and _reads_every_file(root, untracked) else set()


def _matches_in(root: Path, files: list[str], names: list[str]) -> set[tuple[str, str]] | None:
    """``(file, match)`` for each of *names* in *files*, as git grep would print
    them: whole words, the longest of two that start together. ``None`` when one
    could not be read in time."""
    longest = b"|".join(re.escape(n.encode()) for n in sorted(names, key=len, reverse=True))
    word = re.compile(rb"(?<![A-Za-z0-9_])(?:" + longest + rb")(?![A-Za-z0-9_])")
    deadline = time.monotonic() + _GIT_GREP_SECONDS
    hits: set[tuple[str, str]] = set()
    for f in files:
        holds = _holds(root / f, word) if time.monotonic() <= deadline else None
        if holds is None:
            return None
        if holds:
            hits |= {(f, m.decode()) for m in word.findall((root / f).read_bytes())}
    return hits


def _reads_every_file(root: Path, untracked: list[str]) -> bool:
    """Whether git grep and *untracked* cover the repository: *root* is its top
    folder, and it has no submodule, nested repository or file a sparse checkout
    left out."""
    if not (root / ".git").exists() or (root / ".gitmodules").exists():
        return False
    if any(f.endswith("/") for f in untracked):
        return False
    tracked = _git_output(root, ["ls-files", "-tz"], _GIT_GREP_SECONDS, (0,))
    return tracked is not None and "\0S " not in f"\0{tracked}"


def _untracked_holding(
    root: Path, patterns: Sequence[bytes], *, word: bool, globs: tuple[str, ...]
) -> list[str] | None:
    """The untracked files git grep ``--untracked`` would add, matched in
    Python; ``None`` when they cannot all be read in the grep's time budget."""
    untracked = _untracked_files(root)
    if untracked is None:
        return None
    if globs:
        untracked = [f for f in untracked if any(fnmatch.fnmatchcase(f, g) for g in globs)]
    body = b"(?:" + b"|".join(re.escape(p) for p in patterns) + b")"
    held = re.compile(rb"(?<![A-Za-z0-9_])" + body + rb"(?![A-Za-z0-9_])" if word else body)
    # One pass per repo at a time, so each budget measures its own work and not
    # the prefetched passes it would share the interpreter with.
    with _untracked_lock(root):
        # The grep's own budget: a large untracked tree falls back as a slow grep did.
        deadline = time.monotonic() + _GIT_GREP_SECONDS
        found: list[str] = []
        for f in untracked:
            holds = _holds(root / f, held) if time.monotonic() <= deadline else None
            if holds is None:
                return None
            if holds:
                found.append(f)
    return found


def _holds(path: Path, needle: re.Pattern[bytes]) -> bool | None:
    """Whether the regular file's bytes match *needle*, as git grep reads them.

    A symlink does not (git greps its target path, not the file it names), nor
    does a file gone since the listing. ``None`` for a file this cannot read
    whole (unreadable, or past the stream cap): the caller's fallback scan reads
    it and says why it could not.
    """
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            return False
        if info.st_size > _MAX_STREAM_BYTES:
            return None
        return needle.search(path.read_bytes()) is not None
    except FileNotFoundError:
        return False
    except OSError:
        return None


# Per repo root: repos list and match their untracked files side by side.
_UNTRACKED_LOCKS: dict[str, threading.Lock] = {}


def _untracked_lock(root: Path) -> threading.Lock:
    return _UNTRACKED_LOCKS.setdefault(str(root), threading.Lock())


def _untracked_files(root: Path) -> list[str] | None:
    """Untracked files outside the ignore rules and the pruned directories
    (``.repowise/``, ``node_modules/``), or ``None`` when git cannot list them.
    Listed once inside :func:`line_read_memo`: the work tree walk is the costly
    part of a grep on a large checkout."""
    args = ["ls-files", "-z", "--others", "--exclude-standard"]
    memo = _HOLDING_MEMO.get()
    if memo is None:
        return _git_paths(root, args, 10, (0,))
    key = ("untracked", str(root))
    with _untracked_lock(root):
        if key not in memo:
            memo[key] = _git_paths(root, args, 10, (0,))
        return memo[key]


@contextlib.contextmanager
def line_read_memo() -> Iterator[None]:
    """Answer each git grep, and the untracked listing, once inside the block.

    For one tool call: its stages grep the same words, and nothing it caches
    outlives it.
    """
    if _HOLDING_MEMO.get() is not None:
        yield  # an enclosing block's answers serve this one too
        return
    token = _HOLDING_MEMO.set({})
    try:
        yield
    finally:
        _HOLDING_MEMO.reset(token)


async def prefetch_word_scans(root: Path, tokens: list[str]) -> None:
    """Run the git grep each :func:`word_scan` of *tokens* opens with, side by
    side, so scans run one after another inside :func:`line_read_memo` only
    read files. A no-op outside it, where no grep answer is kept."""
    if _HOLDING_MEMO.get() is None:
        return
    # A failed grep is the scan's to meet again, never the caller's.
    await asyncio.gather(
        *(asyncio.to_thread(_files_holding, root, t) for t in dict.fromkeys(tokens)),
        return_exceptions=True,
    )


# Synchronous scans run in worker threads. Keep their repo's flags local to
# the scan, including when a federated search reads several trees at once.
_SCAN_FLAGS: ContextVar[FileTestFlags | None] = ContextVar("scan_flags", default=None)


@contextlib.contextmanager
def scan_flags(flags: FileTestFlags) -> Iterator[None]:
    """Use the file projection for live scans within this block."""
    token = _SCAN_FLAGS.set(flags)
    try:
        yield
    finally:
        _SCAN_FLAGS.reset(token)


def _scan_rank(rel: str) -> int:
    """Production code first, then tests, examples, and docs or config."""
    flags = _SCAN_FLAGS.get() or FileTestFlags()
    population = file_population(rel, is_test=flags.is_test_material(rel))
    return ("production", "test", "example", "doc").index(population)


def _scan_listed(root: Path, needle: str, word: bool) -> tuple[list[dict[str, Any]], list[str]]:
    if m := _QUOTED.match(needle):
        return _scan_quoted(root, m.group(2))
    files, reasons = _scan_files(root, needle)
    rows, scan_reasons = scan_literal(root, files, needle, word)
    return rows, reasons + scan_reasons


def _scan_quoted(root: Path, inner: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Lines for a quoted query: a quoted token as a string literal in any quote
    style (``"cls"`` finds ``'cls'``), else as a whole word; a quoted phrase as
    that exact phrase, whole words at its ends."""
    files, reasons = _scan_files(root, inner)
    if not any(char.isspace() for char in inner):
        quoted = re.compile(r"([\"'`])" + re.escape(inner) + r"\1")
        definition = _definition_re(inner, False).search
        rows, why = _scan(root, files, quoted, definition, inner.encode("utf-8"))
        if rows:
            return rows, reasons + why
        # A reason (a file too large to read) stays with the fallback's.
        reasons = reasons + why
    rows, why = scan_literal(root, files, inner, True)
    if not rows:
        # A fragment that ends mid-name (``"self._cac"``): the text as typed.
        rows, why = scan_literal(root, files, inner, False)
    return rows, reasons + [r for r in why if r not in reasons]


def _order_and_filter_files(root: Path, files: list[str]) -> tuple[list[str], list[str]]:
    """Order *files* source-first and drop paths matching repo ``exclude_patterns``
    or outside the running search's scope."""
    files = [f for f in files if searched(f)]
    # Ordered so a scan that stops on a budget has read source before docs.
    ordered = sorted(files, key=lambda f: (_scan_rank(f), f))
    patterns = load_repo_config(root).get("exclude_patterns") or []
    reasons: list[str] = []
    if patterns:
        import pathspec

        spec = pathspec.PathSpec.from_lines("gitwildmatch", patterns)
        kept = [f for f in ordered if not spec.match_file(f)]
        if len(kept) < len(ordered):
            # A grep would still read these.
            reasons.append("excluded paths not scanned")
        ordered = kept
    return ordered, reasons


def _scan_files(root: Path, needle: str | None) -> tuple[list[str], list[str]]:
    """The listed files to scan (those holding *needle* when git can say), source
    first, and the reason excluded paths were left out."""
    held = _files_holding(root, needle) if needle else None
    files = _listed_files(root) if held is None else held
    return _order_and_filter_files(root, files)


def _scan_files_any(root: Path, needles: Sequence[str]) -> tuple[list[str], list[str]]:
    """The union of listed files holding any of *needles*, source first.

    Falls back to every listed file if ``_files_holding`` cannot narrow any
    branch, so no holder is silently dropped.
    """
    union: set[str] = set()
    for needle in dict.fromkeys(needles):
        held = _files_holding(root, needle)
        if held is None:
            return _order_and_filter_files(root, _listed_files(root))
        union.update(held)
    return _order_and_filter_files(root, list(union))


# Modifiers a declaration may open with, in C, Java and Kotlin as well.
_MODIFIERS = (
    r"public|private|protected|internal|static|final|abstract|override|open|sealed|data"
    r"|suspend|inline|extern|virtual|synchronized|native|transient|volatile|lateinit"
    r"|operator|infix|tailrec|external|inner|companion|annotation|enum|default|unsigned"
)
# A declaration's head: its keywords (``const enum``, ``const fn``) and the
# names it declares (``var x, y``, ``const { a, b }``, ``let Point { x, y }``,
# ``let (a, b)``), past a ``mut`` or a Go receiver (``func (s *S) Name``), which
# names a type it does not declare. ``let c = open_ro(p)`` heads at ``let c``.
_DECLARATION_HEAD = re.compile(
    rf"^\s*(?:export\s+|pub(?:\(\w+\))?\s+|async\s+|(?:{_MODIFIERS})\s+)*"
    rf"(?:(?:{_DECL_WORDS})\b(?:\s*\*\s*|\s+))+(?P<receiver>(?<=func\s)\([^)]*\)\s*)?(?:mut\s+)?"
    # A pattern holding a default (``{ a = load() }``) is not read: the default is a use.
    r"(?:(?:[\w$:]+\s*)?\{[^}=(]*\}|[\[(][^\])=(]*[\])]|[\w$]+(?:\s*,\s*[\w$]+)*)?"
)
# Type parameters, one level of nesting deep: ``<T : Comparable<T>>``.
_GENERICS = r"<(?:[^<>]|<[^<>]*>)*>"
# Kotlin's ``fun``, ``val`` and ``object`` heads: past type parameters and an
# extension receiver (``fun <T> List<T>.second()``), which names a type the
# function does not declare.
_KOTLIN_HEAD = re.compile(
    rf"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:{_MODIFIERS})\s+)*(?:fun|val|var|object)\s+"
    rf"(?P<receiver>(?:{_GENERICS}\s*)?(?:[\w$]+(?:{_GENERICS})?\??\.)?)(?P<names>[\w$]+)"
)
# A C or Java declaration led by its type: ``static int parse(``, ``public
# List<Foo> items =``, ``char *name;``. The name follows the type; a line led
# by a statement keyword (``return f(x);``) declares nothing. Two words alone
# (``if f(x):``, ``cd dir;``) are a declaration only where the first reads as
# a type: see ``_reads_as_type``.
_TYPED_HEAD = re.compile(
    rf"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(?:{_MODIFIERS}|const)\s+)*(?:{_GENERICS}\s*)?"
    r"(?!(?:return|new|else|throw|case|goto|delete|await|yield|sizeof|typeof|package|import"
    r"|go|defer|raise|assert|del|not|and|or|in|is|print|puts|echo|then|do)\b)"
    r"(?P<type>[A-Za-z_][\w.]*)(?P<shape>(?:\s*<[^;=(){}]*>)?(?:\s*\[\s*\])*[\s*&]+)"
    r"(?P<names>[A-Za-z_]\w*)\s*(?=[(=;,\[])"
)
_C_TYPE_WORDS = frozenset(
    {"void", "int", "char", "long", "short", "float", "double", "bool", "boolean", "byte",
     "signed", "unsigned", "auto", "var", "string", "size_t"}
)


_C_CONST_TYPE = re.compile(
    rf"^\s*(?:(?:{_MODIFIERS})\s+)*const\s+(?:{'|'.join(sorted(_C_TYPE_WORDS))})\b"
)


def _reads_as_type(head: re.Match[str], line: str) -> bool:
    """Whether a typed head's first word is a type, on a line that ends as a
    declaration does (prose such as ``Returns foo(x) when`` does not): one
    spelled with generics or an array, a pointer mark before the name
    (``char *p``), a builtin or ``_t`` name, or a capitalised name (``List``,
    ``java.util.Map``). ``a * f(x)``, ``a*f(x)`` and ``ok && f(x)`` are
    operators."""
    shape = head.group("shape")
    word = head.group("type").rsplit(".", 1)[-1]
    if not word or not line.rstrip().endswith(("{", ";", ")", ",")):
        return False
    if shape[:1] in ("<", "["):  # spelled on the type: ``List<T>``, ``int[]``
        return True
    marks = shape.strip()
    if marks and "&&" not in marks and shape[0].isspace() and not shape[-1].isspace():
        return True
    return (
        word in _C_TYPE_WORDS
        or word.endswith("_t")
        or (word[0].isupper() and any(c.islower() for c in word))
    )


def _declares(pattern: re.Pattern[str]) -> Callable[[str], bool]:
    """Whether a line declares what a regex query matched: a match starts
    inside the declaration's head, outside a Go receiver, so a call on a
    declaring line (``const x = f(1)``) is a match, not a definition of ``f``.
    A keyword glued to a parenthesis (``type(obj)``) declares nothing. A head
    led by a C or Java type, or by a Kotlin ``fun``, declares only its name."""

    def check(line: str) -> bool:
        # ``const char *name(`` leads with a type, not a ``const`` binding.
        head = None if _C_CONST_TYPE.match(line) else _DECLARATION_HEAD.match(line)
        if head is None:
            named = _KOTLIN_HEAD.match(line)
            if named is None:
                named = _TYPED_HEAD.match(line)
                if named is None or not _reads_as_type(named, line):
                    return False
            start, end = named.span("names")
            return any(start <= m.start() < end for m in pattern.finditer(line))
        start, end = head.span("receiver")
        for m in pattern.finditer(line):
            if m.start() >= head.end():
                return False
            if not start <= m.start() < end:
                return True
        return False

    return check


def _stopped_on_budget(reasons: list[str]) -> bool:
    """Whether *reasons* record a file-, byte-, or time-budget stop."""
    prefixes = (
        "time budget:",
        f"over {MAX_SCAN_BYTES // 1_000_000} MB:",
        f"over {MAX_SCAN_FILES} files",
    )
    return any(r.startswith(prefixes) for r in reasons)


def _unindexed_branch_reason(unindexed: list[str]) -> str:
    """Describe the alternation branches that forced a full scan."""
    shown = ", ".join(repr(part) for part in unindexed[:3])
    more = len(unindexed) - 3
    suffix = f" and {more} more" if more > 0 else ""
    noun = "alternative" if len(unindexed) == 1 else "alternatives"
    verb = "has" if len(unindexed) == 1 else "have"
    return f"full scan: {noun} {shown}{suffix} {verb} no required literal"


def _scan_listed_regex(root: Path, pattern: re.Pattern[str]) -> tuple[list[dict[str, Any]], list[str]]:
    """Lines matching a regex query in every listed file, declarations first.

    git grep narrows the files to those holding the pattern's required text
    when it has one, or the union across top-level alternation branches when
    every branch has its own required literal; otherwise every listed file is
    read, inside the scan's time budget, and the reasons say how far it got.
    """
    needle = required_literal(pattern)
    unindexed: list[str] = []
    raw: bytes | tuple[bytes, ...] | None = None
    if needle is not None:
        files, reasons = _scan_files(root, needle)
        raw = needle.encode("utf-8")
    elif branches := branch_literals(pattern):
        unindexed = [text for text, lit in branches if lit is None]
        if unindexed:
            files, reasons = _scan_files(root, None)
        else:
            needles = [lit for _, lit in branches if lit is not None]
            files, reasons = _scan_files_any(root, needles)
            raw = tuple(dict.fromkeys(lit.encode("utf-8") for lit in needles))
    else:
        files, reasons = _scan_files(root, None)
    rows, scan_reasons = _scan(root, files, pattern, _declares(pattern), raw, per_line=True)
    all_reasons = reasons + scan_reasons
    if unindexed and _stopped_on_budget(scan_reasons):
        all_reasons.append(_unindexed_branch_reason(unindexed))
    return rows, all_reasons


def word_scan(root: Path, token: str) -> tuple[list[dict[str, Any]], bool, list[str]]:
    """The word-bounded lines holding *token* in every listed file, from the
    same scan a literal search runs, whether that scan read them all, and the
    reasons naming files it never opened. For get_answer, which reads live
    lines the wiki never rendered (function bodies, string literals). A file
    cut at the per-file line cap still served rows, so it hides no file and
    leaves the scan complete."""
    rows, reasons = _scan_listed(root, token, True)
    # Kept in step with the reasons scan_literal and _scan_listed write for unread files.
    unread = (
        "skipped as too large",
        "unreadable",
        "time budget",
        f"over {MAX_SCAN_FILES} files",
        f"over {MAX_SCAN_BYTES // 1_000_000} MB",
    )
    complete = all(r.startswith(_per_file_cap_reason()) for r in reasons)
    return rows, complete, [r for r in reasons if r.startswith(unread)]


def _per_file_cap_reason() -> str:
    """The reason a scan gives for files it cut at the per-file line cap."""
    return f"over {MAX_LINES_PER_FILE} lines in"


def production_only(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows* in production files, without tests, examples and docs."""
    return [r for r in rows if _scan_rank(r["path"]) == 0]


def _hit_kinds(
    rel: str, found: list[tuple[int, str]], definition: Callable[[str], bool]
) -> list[tuple[int, str, str]]:
    """``(line number, line, kind)`` per hit in *rel*.

    A key in a data file or a doc line is not a definition, whatever its shape.
    """
    if is_doc_or_config_path(rel):
        return [(n, line, "match") for n, line in found]
    return [(n, line, "definition" if definition(line) else "match") for n, line in found]


def _line_row(rel: str, n: int, line: str, kind: str) -> dict[str, Any]:
    return {"path": rel, "line": n, "kind": kind, "text": line.strip()[:MAX_TEXT_CHARS]}


def _with_tails(
    rows: list[dict[str, Any]],
    tails: list[tuple[str, list[tuple[int, str]]]],
    definition: Callable[[str], bool],
    capped: int,
) -> tuple[list[dict[str, Any]], int]:
    """``(rows, files still cut)``: *rows* with each cut file's remaining lines
    after its own when every cut file served rows and the whole set holds at
    most ``SMALL_SET_LINES`` lines; else *rows* and *capped* unchanged."""
    extra = {rel: _hit_kinds(rel, tail, definition) for rel, tail in tails if tail}
    total = len(rows) + sum(map(len, extra.values()))
    if not extra or len(extra) != capped or total > SMALL_SET_LINES:
        return rows, capped
    out: list[dict[str, Any]] = []
    for i, row in enumerate(rows):
        out.append(row)
        last = i + 1 == len(rows) or rows[i + 1]["path"] != row["path"]
        if last and row["path"] in extra:
            out += [_line_row(row["path"], n, line, k) for n, line, k in extra.pop(row["path"])]
    return out, 0


def scan_literal(
    root: Path, files: list[str], needle: str, word: bool
) -> tuple[list[dict[str, Any]], list[str]]:
    """Matching lines in *files*, definitions first, and why they may not be all."""
    pattern = re.compile(_word_bounded(needle) if word else re.escape(needle))
    return _scan(root, files, pattern, _definition_re(needle, word).search, needle.encode("utf-8"))


#: Thai to Lao, Khmer, kana, Han and Hangul, as ranges of a character class.
_UNSPACED = "\\u0e00-\\u0eff\\u1780-\\u17ff\\u3040-\\u30ff\\u3400-\\u9fff\\uac00-\\ud7af"


def _word_bounded(needle: str) -> str:
    """*needle* as a whole word: a bound at an end that is a name character
    or a flag's dash, none before a dot (``.pyi`` ends ``foo.pyi``). After a
    hyphenated needle a hyphen continues the name (``tree-sitter-c`` is not in ``tree-sitter-c-sharp``);
    before one it may open a flag (``--no-distill-hook``). Prose in a script
    that sets no space around a name does not continue an ASCII one."""
    letter = rf"[^\W{_UNSPACED}]" if needle.isascii() else r"\w"
    if re.match(r"[\w$]", needle):
        head = rf"(?<!{letter})(?<!\$)"
    else:
        # A flag (``-x``) is not the tail of ``foo-x`` or ``--x``.
        head = rf"(?<!{letter})(?<![$\-])" if needle.startswith("-") else ""
    after = r"[$\-]" if "-" in needle else r"\$"
    tail = rf"(?!{letter}|{after})" if re.search(r"[\w$]$", needle) else ""
    return f"{head}{re.escape(needle)}{tail}"


def _unscanned(files: list[str]) -> str:
    """Where the files a scan never opened live, by top directory, largest first."""
    tops = Counter(f.split("/", 1)[0] + ("/" if "/" in f else "") for f in files)
    shown = ", ".join(f"{top} {n}" for top, n in tops.most_common(MAX_OMITTED_FILES))
    more = len(tops) - MAX_OMITTED_FILES
    return f"; not scanned: {shown}" + (f" and {more} more" if more > 0 else "")


def _bytes_contain_any(data: bytes, raw: bytes | tuple[bytes, ...]) -> bool:
    if isinstance(raw, bytes):
        return raw in data
    return any(r in data for r in raw)


def _has_non_ascii(raw: bytes | tuple[bytes, ...]) -> bool:
    if isinstance(raw, bytes):
        return not raw.isascii()
    return any(not r.isascii() for r in raw)


def _stream_contains_any(fh: Any, raw: bytes | tuple[bytes, ...]) -> bool:
    if isinstance(raw, bytes):
        return _stream_contains(fh, raw)
    return any(_stream_contains(fh, r) for r in raw)


def _scan(
    root: Path,
    files: list[str],
    pattern: re.Pattern[str],
    definition: Callable[[str], bool],
    raw: bytes | tuple[bytes, ...] | None,
    *,
    per_line: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lines of *files* matching *pattern*, definitions first, and why they may
    not be all. *raw* is bytes every match holds, read to skip a file cheaply;
    ``None`` reads every file's text. *per_line* searches each line on its own
    (a regex query), skipping over-long lines."""
    files = [f for f in files if not is_private_path(f)]
    run = _ScanRun(root, pattern, definition, raw, per_line)
    with contextlib.closing(_read_ahead(root, files[:MAX_SCAN_FILES])) as loads:
        for i, (rel, load) in enumerate(loads):
            found = run.read(rel, load) if time.monotonic() <= run.deadline else _STOP_TIME
            if found is _STOP_TIME:
                run.reasons.append(
                    f"time budget: scanned {i} of {len(files)} files{_unscanned(files[i:])}"
                )
                return run.finish()
            if found is _STOP_BYTES:
                run.reasons.append(
                    f"over {MAX_SCAN_BYTES // 1_000_000} MB: scanned {i} of {len(files)}"
                    f" files, source first{_unscanned(files[i:])}"
                )
                return run.finish()
            if found is not None:
                run.serve(rel, *found)
    if len(files) > MAX_SCAN_FILES:
        run.reasons.append(f"over {MAX_SCAN_FILES} files")
    return run.finish()


def _load(root: Path, rel: str) -> tuple[int, bytes | None]:
    """*rel*'s size and bytes; no bytes past the whole-read cap."""
    if not _inside(rel):
        raise PermissionError(rel)  # never opened; :meth:`_ScanRun.read` reports it
    with open(root / rel, "rb") as fh:
        size = os.fstat(fh.fileno()).st_size
        return size, None if size > _MAX_FILE_BYTES else fh.read()


def _read_ahead(
    root: Path, files: list[str]
) -> Generator[tuple[str, Future[tuple[int, bytes | None]]]]:
    """Each file with its pending :func:`_load`, in order, a few read at once."""
    queue = iter(files)
    waiting: deque[tuple[str, Future[tuple[int, bytes | None]]]] = deque()
    pool = ThreadPoolExecutor(_SCAN_READERS, thread_name_prefix="scan")
    try:
        while True:
            for rel in islice(queue, _READ_AHEAD - len(waiting)):
                waiting.append((rel, pool.submit(_load, root, rel)))
            if not waiting:
                return
            yield waiting.popleft()
    finally:
        # A stopped scan does not wait for a slow file it no longer needs.
        pool.shutdown(wait=False, cancel_futures=True)


# What :meth:`_ScanRun.read` returns when the scan must stop at a file.
_STOP_TIME = ("time",)
_STOP_BYTES = ("bytes",)


class _ScanRun:
    """One scan's budget, rows and the tallies its reasons are written from."""

    def __init__(
        self,
        root: Path,
        pattern: re.Pattern[str],
        definition: Callable[[str], bool],
        raw: bytes | tuple[bytes, ...] | None,
        per_line: bool = False,
    ) -> None:
        from repowise.core.ingestion.document_extractors import document_extractor_claims

        self.root, self.pattern, self.definition, self.raw = root, pattern, definition, raw
        self.claims = document_extractor_claims()
        self.deadline = time.monotonic() + MAX_SCAN_SECONDS
        self.reasons: list[str] = []
        self.rows: list[dict[str, Any]] = []
        self.tails: list[tuple[str, list[tuple[int, str]]]] = []
        self.oversized: list[str] = []
        self.unreadable: list[str] = []
        self.scanned = self.per_file_capped = self.overflow = self.defs = 0
        self.undecodable = self.binary_hits = self.long_lines = 0
        self.per_line = per_line

    def read(self, rel: str, load: Future[tuple[int, bytes | None]]) -> Any:
        """``(lines, streamed)`` matching in *rel*, ``None`` to skip it, or a stop marker."""
        from repowise.core.ingestion.document_extractors import is_extracted_document

        if not _inside(rel):
            self.unreadable.append(rel)
            return None
        try:
            size, data = load.result()
            if data is None:
                with open(self.root / rel, "rb") as fh:
                    return self._read_large(rel, fh, size)
            if self.scanned + size > MAX_SCAN_BYTES:
                return _STOP_BYTES
            self.scanned += size
        except FileNotFoundError:
            return None  # deleted since indexing: nothing to match
        except OSError:
            # A graph file node can name a package directory; it holds no text.
            if not (self.root / rel).is_dir():
                self.unreadable.append(rel)
            return None
        if is_extracted_document(self.root / rel, data, claims=self.claims):
            return None
        return self._text_lines(data)

    def _text_lines(self, data: bytes) -> Any:
        """:meth:`read` for a file read whole: its matching lines, or ``None`` for
        a binary or a file without the needle (counted when a grep would be)."""
        raw = self.raw
        if b"\x00" in data:
            # Binary: no lines to serve, but one holding the token is a match
            # a grep would report. UTF-16 text is not binary.
            if data.startswith((b"\xff\xfe", b"\xfe\xff")):
                self.undecodable += 1
            elif raw is not None and _bytes_contain_any(data, raw):
                self.binary_hits += 1
            return None
        if raw is not None and not _bytes_contain_any(data, raw):
            # An ASCII needle shows as the same bytes in any ASCII-compatible
            # encoding; a non-ASCII one is missed unless the file is UTF-8.
            if _has_non_ascii(raw) and not _is_utf8(data):
                self.undecodable += 1
            return None
        text = data.decode("utf-8", errors="replace")
        if self.per_line:
            # Lines end at "\n" only, as grep and the streamed reader count them.
            lines = text.removesuffix("\n").split("\n")
            return self._lines_each(line.removesuffix("\r") for line in lines)
        return _matching_lines(text, self.pattern), False

    def _lines_each(self, lines: Any, streamed: bool = False) -> Any:
        """Matching lines searched one at a time, or the time stop marker."""
        found = _regex_lines(lines, self.pattern, self.deadline)
        if found is None:
            return _STOP_TIME
        self.long_lines += found[1]
        return found[0], streamed

    def _read_large(self, rel: str, fh: Any, size: int) -> Any:
        """:meth:`read` for a file past the whole-read cap: streamed, or skipped."""
        from repowise.core.ingestion.document_extractors import is_extracted_document

        if size > _MAX_STREAM_BYTES:
            self.oversized.append(rel)
            return None
        head = fh.read(_SNIFF_BYTES)
        if _looks_binary(head):
            self.binary_hits += self.raw is not None and _stream_contains_any(fh, self.raw)
            return None
        # Text past the whole-read cap is often the file the index dropped on
        # size, so only this scan finds what it holds.
        if is_extracted_document(self.root / rel, head, claims=self.claims):
            return None
        if self.per_line:
            fh.seek(0)
            text = (line.decode("utf-8", errors="replace").rstrip("\r\n") for line in fh)
            return self._lines_each(text, streamed=True)
        raw = self.raw if isinstance(self.raw, bytes) else None
        streamed = _stream_matching_lines(fh, raw, self.pattern, self.deadline)
        return _STOP_TIME if streamed is None else (streamed, True)

    def serve(self, rel: str, found: list[tuple[int, str]], streamed: bool) -> None:
        """Add *rel*'s matching lines under the per-file and whole-scan caps."""
        tail = found[MAX_LINES_PER_FILE:]
        hits = _hit_kinds(rel, found[:MAX_LINES_PER_FILE], self.definition)
        dropped = 0
        if len(self.rows) >= MAX_LINES:
            # Full: only definitions still earn a row, as they sort first.
            kept = [h for h in hits if h[2] == "definition"] if self.defs < MAX_LINES else []
            dropped = len(hits) - len(kept)
            hits = kept
        if not hits:
            self.per_file_capped += bool(tail)
            self.overflow += dropped
            return
        # Only a file that serves lines pays for the guarded reader: its path
        # resolution is most of a scan's cost when paid for every file. A
        # streamed file gets the reader's path check without the read.
        if streamed:
            servable = servable_path(self.root, rel) is not None
        else:
            servable = read_repo_file_text(self.root, rel) is not None
        if not servable:
            # A link to a private file is left out like the file itself.
            if servable_path(self.root, rel) is not None or not _resolves_inside(self.root, rel):
                self.unreadable.append(rel)
            return
        self.per_file_capped += bool(tail)
        self.overflow += dropped
        self.defs += sum(h[2] == "definition" for h in hits)
        self.rows += [_line_row(rel, n, line, k) for n, line, k in hits]
        self.tails.append((rel, tail))

    def finish(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The rows, cut files' tails folded in when small, and every reason."""
        rows, per_file_capped = _with_tails(
            self.rows, self.tails, self.definition, self.per_file_capped
        )
        reasons = self.reasons
        if self.overflow:
            reasons.append(OVER_LINES)
        if self.oversized:
            reasons.append(f"skipped as too large: {', '.join(self.oversized[:3])}")
        if self.unreadable:
            reasons.append(f"unreadable: {', '.join(self.unreadable[:3])}")
        if self.undecodable:
            reasons.append(f"{self.undecodable} non-UTF-8 text files not scanned")
        if self.binary_hits:
            reasons.append(f"{self.binary_hits} binary files contain the token")
        if self.long_lines:
            reasons.append(
                f"{self.long_lines} lines over {MAX_REGEX_LINE_CHARS} characters not searched"
            )
        if per_file_capped:
            reasons.append(f"{_per_file_cap_reason()} {per_file_capped} files")
        return rows, reasons


async def _exact_symbols(session, repo_id: str, query: str, candidates: list[str]) -> list[GraphNode]:
    """Graph symbols the query names exactly: by id, by name, or by dotted qualified name."""
    plain = {c for c in candidates if "." not in c}
    dotted = {_qual_norm(c) for c in candidates if "." in c}
    if canonical := _canonical_symbol_query(query):
        clause = GraphNode.node_id.in_(symbol_id_variants(make_symbol_id(canonical[0], canonical[1])))
    else:
        clause = GraphNode.name.in_(plain | {d.rsplit(".", 1)[-1] for d in dotted})
    stmt = select(GraphNode).where(
        GraphNode.repository_id == repo_id, GraphNode.node_type == "symbol", clause
    )
    nodes = (await session.execute(stmt)).scalars().all()
    if canonical:
        return list(nodes)
    return [
        n
        for n in nodes
        if n.name in plain
        or any(
            q == d or q.endswith("." + d)
            for d in dotted
            for q in (_qual_norm(n.qualified_name), _qual_norm(n.node_id))
        )
    ]


def _merge(sets: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """One row per line across edit sets, keeping the most specific kind."""
    seen: dict[tuple[str, int], dict[str, Any]] = {}
    reasons: list[str] = []
    for s in sets:
        for site in s["sites"]:
            key = (site["path"], site["line"])
            if key not in seen or _KIND_ORDER[site["kind"]] < _KIND_ORDER[seen[key]["kind"]]:
                seen[key] = site
        reasons += [r for r in s.get("reasons", []) if r not in reasons]
    return list(seen.values()), reasons


async def attach_line_hits(
    response: dict,
    query: str,
    mode: str,
    names: Container[str] | None,
    repo: str | None,
    fed: Federation | None = None,
) -> None:
    """Add ``lines``/``complete``/``reasons`` for an identifier or literal query.

    With *fed* (``repo="all"``) every repo is read and each row names its
    ``repo``; the rows share one cap. Additive: a failure here leaves the
    search response as it was.
    """
    try:
        ctx = await _attach(response, query, mode, names, repo, fed)
    except Exception:
        _log.warning("search_codebase: line hits failed", exc_info=True)
        return
    if ctx is not None:
        await _name_enclosing(response.get("lines") or [], ctx)


async def _name_enclosing(rows: list[dict[str, Any]], ctx: Any) -> None:
    """Name each served line's enclosing symbol from the index of the repo it
    is in: *ctx*'s for untagged rows, each tagged row's ``repo`` otherwise."""
    ranges: dict[Any, dict[str, Any]] = {}
    for alias in dict.fromkeys(r.get("repo") for r in rows):
        paths = {r["path"] for r in rows if r.get("repo") == alias and r.get("kind") != "definition"}
        if not paths:
            continue
        try:
            repo_ctx = ctx if alias is None else await _resolve_repo_context(alias)
            async with get_session(repo_ctx.session_factory) as session:
                repo_id = (await _get_repo(session)).id
                ranges[alias] = await enclosing_ranges(session, repo_id, paths)
        except Exception:
            _log.warning("search_codebase: enclosing symbols failed for %s", alias, exc_info=True)
    mark_enclosing(rows, ranges)


async def _attach(
    response: dict,
    query: str,
    mode: str,
    names: Container[str] | None,
    repo: str | None,
    fed: Federation | None,
) -> Any:
    """The context the lines were served from, or None when none were."""
    if repo == "all" and fed is None:
        return None
    if mode != "path" and (shape := query_pattern(query)):
        return await _attach_pattern(response, query, shape, repo, fed)
    literal = _literal(query)
    if mode == "path" and (
        response.get("results") or literal is None or "/" not in literal[0]
    ):
        return None
    candidates = _identifier_candidates(query, mode, names)
    if literal and not (literal[1] and _NAME_TOKEN.fullmatch(literal[0])):
        # Code punctuation, a flag or quotes name the text itself: an
        # identifier inside it (``copy_with`` in ``copy_with(path="/x")``,
        # ``response_model`` in ``response_model=``) is not the question.
        candidates = []
    if not candidates and literal and literal[1] and _NAME_TOKEN.fullmatch(literal[0]):
        candidates = [literal[0]]
    if not candidates and not literal:
        return None
    found = await _served_rows(response, repo, fed, query, candidates, literal)
    if found is None:
        return None
    ctx, (rows, reasons, literal_scan) = found
    mixed = not literal and len(query.split()) > 1
    rows.sort(key=_row_order(mixed))
    kept = _capped_per_file(rows, reasons)
    cap, over = (MAX_LINES_MIXED, OVER_LINES_MIXED) if mixed else (MAX_LINES, OVER_LINES)
    if len(kept) > cap and over not in reasons:
        reasons.append(over)
    _serve_lines(response, query, ctx, rows, kept[:cap], reasons, mixed, literal_scan)
    return ctx


def _row_order(mixed: bool) -> Any:
    """Sort key: shipped code before tools and tests within each kind group,
    every kind for a mixed query, definitions against the rest otherwise."""
    order = _MIXED_KIND_ORDER if mixed else _KIND_ORDER
    return lambda r: (
        order[r["kind"]] if mixed else r["kind"] != "definition",
        ship_rank(r["path"], is_test=r.get("_is_test")),
        order[r["kind"]],
        r.get("repo") or "",
        r["path"],
        r["line"],
    )


def _capped_per_file(rows: list[dict[str, Any]], reasons: list[str]) -> list[dict[str, Any]]:
    """*rows* under the per-file reference cap, the cut counted in *reasons*."""
    kept = _cap_references_per_file(rows)
    if len(kept) < len(rows):
        reasons.append(
            f"{len(rows) - len(kept)} references past {MAX_REFERENCES_PER_FILE} per file"
            " not shown: lines_omitted counts them; the full list is under _meta.omitted"
        )
    return kept


def _serve_lines(
    response: dict,
    query: str,
    ctx: Any,
    rows: list[dict[str, Any]],
    shown: list[dict[str, Any]],
    reasons: list[str],
    mixed: bool,
    literal_scan: bool,
) -> None:
    """Serve *shown* as ``lines``, account for the rest of *rows*, and say
    whether the lines are every match."""
    for row in rows:
        row.pop("_is_test", None)
    response["lines"] = shown
    if len(shown) < len(rows):
        ids = {id(r) for r in shown}
        hidden = [r for r in rows if id(r) not in ids]
        collector = OmissionCollector("search_codebase", repo_root=ctx.path)
        collector.add(f"{query} :: lines not shown", hidden)
        collector.attach(response)
        # A count, not a per-file map: the rows are under _meta.omitted, and a
        # map of mostly test files stays in the caller's context unread.
        response["lines_omitted"] = len(hidden)
    if NO_SOURCE_PREFIX not in "".join(reasons):
        reasons += _spelled_in_another_case(response, query, empty=not (rows or mixed))
    response["complete"] = not reasons
    response["not_searched"] = NOT_SEARCHED
    if reasons:
        response["reasons"] = reasons
        # Lines from one name's edit set that may miss sites; the regex scan
        # reads every file. A cut to the line cap or naming _meta.omitted
        # already says where the rest is. The edit sets scan the symbol's own
        # name, also for a ``pkg.mod.name`` or ``path::name`` query.
        name = _leaf(query.strip())
        budget = (OVER_LINES, OVER_LINES_MIXED)
        missed = any("_meta.omitted" not in r and r not in budget for r in reasons)
        if missed and not literal_scan and not mixed and _IDENTIFIER.fullmatch(name):
            response.setdefault("hint", incomplete_hint(name))
    else:
        _drop_sweep_advice(response)
    _drop_pages_beside_definitions(response, every_page=not mixed)
    if shown:
        _reconcile_symbol_miss(response, literal_scan=literal_scan, query=query)


def _spelled_in_another_case(response: dict, query: str, *, empty: bool) -> list[str]:
    """Why a name without lines, *query* when *empty* or a part of it, is not
    settled: ``results`` hold it in another case.

    Symbols match case-blind and lines do not, so an empty list beside such a
    symbol is not the name's every use.
    """
    names = response.get("unmatched") or ([query] if empty else [])
    indexed = {
        str(r.get("name")).lower(): r["name"]
        for r in response.get("results") or ()
        if isinstance(r, dict) and r.get("type") == "symbol" and r.get("name")
    }
    asked = [(name, _leaf(name.strip())) for name in names]
    return [
        f"{name} is spelled {indexed[leaf.lower()]} in the index, and lines match case: search that"
        for name, leaf in asked
        if indexed.get(leaf.lower(), leaf) != leaf
    ]


def _drop_pages_beside_definitions(response: dict, *, every_page: bool) -> None:
    """Drop result pages once ``lines`` holds a definition; ``pages_omitted`` counts them.

    The definition rows answer where the names live, and pages around them are
    prose the caller does not follow. For an identifier, alternation or regex
    query (*every_page*) every page goes and symbol rows stay; for a
    multi-word question, whose pages rank the files it asks about, only the
    pages labelled as not the named symbol go.
    """
    if not any(row["kind"] == "definition" for row in response["lines"]):
        return
    results = response.get("results")
    if not isinstance(results, list):
        return
    kept = [
        r for r in results
        if not (
            isinstance(r, dict)
            and (r.get("type") == "page" if every_page else r.get("relation") == NOT_THE_NAMED_SYMBOL)
        )
    ]
    if len(kept) < len(results):
        response["pages_omitted"] = len(results) - len(kept)
        response["results"] = kept
        note = response.get("note")
        pages = f" Any page here is {NOT_THE_NAMED_SYMBOL}."
        if isinstance(note, str) and pages in note:
            response["note"] = note.replace(pages, "")


def _drop_sweep_advice(response: dict) -> None:
    """Remove the advice to Grep for every usage once ``lines`` lists every one.

    The advice exists for a search that could not be exhaustive. Beside
    ``complete: true`` it contradicts the response, and on an empty result it
    sends the agent to repeat a scan that already found nothing.
    """
    response.pop("grep_hint", None)
    note = response.get("note")
    if isinstance(note, str) and EXHAUSTIVE_SWEEP_HINT in note:
        rest = note.replace(EXHAUSTIVE_SWEEP_HINT, "").strip()
        if rest:
            response["note"] = rest
        else:
            del response["note"]


async def _attach_pattern(
    response: dict,
    query: str,
    shape: tuple[str, Any],
    repo: str | None,
    fed: Federation | None,
) -> Any:
    """``lines`` for a grep-shaped query: each alternative searched as its own
    query and served as its own group in query order, or a regex's matching
    lines. ``matched_as`` says which reading was used."""
    kind, value = shape
    if kind == "regex":
        found = await _regex_groups(response, repo, fed, value)
    else:
        found = await _alternation_groups(response, repo, fed, value)
    if found is None:
        return None
    ctx, rows, groups, reasons, literal_scan = found
    caps = _fair_caps([len(g) for g in groups], MAX_LINES)
    if any(len(g) > c for g, c in zip(groups, caps, strict=True)):
        reasons.append(OVER_LINES)
    # Tests leave each group's share after the caps, so no row takes their place.
    shown = [
        row
        for g in _without_tests_beside_shipped(
            [g[:c] for g, c in zip(groups, caps, strict=True)], reasons
        )
        for row in g
    ]
    response["matched_as"] = kind
    _serve_lines(response, query, ctx, rows, shown, reasons, False, literal_scan)
    return ctx


async def _regex_groups(
    response: dict, repo: str | None, fed: Federation | None, pattern: re.Pattern[str]
) -> tuple[Any, list[dict[str, Any]], list[list[dict[str, Any]]], list[str], bool] | None:
    """``(context, rows, [rows to show], reasons, literal_scan)`` for a regex query."""
    found = await _served(response, repo, fed, lambda ctx: _repo_regex_rows(ctx, pattern))
    if found is None:
        return None
    ctx, (rows, reasons, _scan_only) = found
    rows.sort(key=_row_order(False))
    return ctx, rows, [_capped_per_file(rows, reasons)], reasons, True


async def _alternation_groups(
    response: dict, repo: str | None, fed: Federation | None, parts: list[str]
) -> tuple[Any, list[dict[str, Any]], list[list[dict[str, Any]]], list[str], bool] | None:
    """As :func:`_regex_groups`, one group per alternative, each read as its own query."""
    ctx, rows, groups, reasons, literal_scan = None, [], [], [], True
    unmatched: list[str] = []
    if len(parts) > _MAX_ALTERNATIVES:
        reasons.append(f"only the first {_MAX_ALTERNATIVES} of {len(parts)} alternatives searched")
    for part in parts[:_MAX_ALTERNATIVES]:
        literal = _literal(part) or (part, False)
        found = await _served_rows(response, repo, fed, part, [part] if literal[1] else [], literal)
        part_rows, part_reasons, scan = ([], [], True) if found is None else found[1]
        ctx = ctx or (found[0] if found else None)
        part_rows.sort(key=_row_order(False))
        cut: list[str] = []
        groups.append(_capped_per_file(part_rows, cut))
        rows += part_rows
        for r in part_reasons + cut:
            # The no-source reason holds for every part: said once, untagged.
            tagged = r if r.startswith(NO_SOURCE_PREFIX) else f"{part}: {r}"
            if not (tagged is r and r in reasons):
                reasons.append(tagged)
        literal_scan = literal_scan and scan
        if not part_rows:
            unmatched.append(part)
    if ctx is None:
        return None
    if unmatched:
        # Read with ``complete``: true means these parts match nowhere.
        response["unmatched"] = unmatched
    return ctx, rows, groups, reasons, literal_scan


_ALL_BUT_TESTS = "every match outside tests is here, "


def _without_tests_beside_shipped(
    groups: list[list[dict[str, Any]]], reasons: list[str]
) -> list[list[dict[str, Any]]]:
    """Each group without its test rows when it has a row in shipped code.

    A grep-shaped query names code to read; its tests are counted in
    ``lines_omitted`` and kept under ``_meta.omitted``. A group found only in
    tests keeps them.
    """
    out: list[list[dict[str, Any]]] = []
    cut = 0
    for group in groups:
        ranks = [ship_rank(r["path"], is_test=r.get("_is_test")) for r in group]
        if 0 in ranks:
            kept = [r for r, rank in zip(group, ranks, strict=True) if rank != 2]
            cut += len(group) - len(kept)
            group = kept
        out.append(group)
    if cut:
        # With nothing else missing, say so: an agent reading code need not search again.
        lead = "" if reasons else _ALL_BUT_TESTS
        reasons.append(f"{lead}{cut} test lines left out: lines_omitted counts them")
    return out


def _fair_caps(sizes: list[int], cap: int) -> list[int]:
    """Rows each group may show: *cap* shared evenly, a small group's unused
    share passed on to the larger ones."""
    caps = [0] * len(sizes)
    left = cap
    while left > 0:
        open_ = [i for i, size in enumerate(sizes) if caps[i] < size]
        if not open_:
            break
        share = max(1, left // len(open_))
        for i in open_:
            add = min(share, sizes[i] - caps[i], left)
            caps[i] += add
            left -= add
    return caps


async def _repo_regex_rows(
    ctx: Any, pattern: re.Pattern[str]
) -> tuple[list[dict[str, Any]], list[str], bool]:
    """One repo's lines matching *pattern*, read from its live files."""
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        root = served_root(repository, ctx.path)
        if serves_no_source():
            return [], [no_source_reason()], True
        flags = await graph_file_tests(session, repository.id)
    with scan_flags(flags):
        rows, reasons = await asyncio.to_thread(_scan_listed_regex, Path(root), pattern)
    _stamp_tests(rows, flags)
    return rows, reasons, True


async def _served_rows(
    response: dict,
    repo: str | None,
    fed: Federation | None,
    query: str,
    candidates: list[str],
    literal: tuple[str, bool] | None,
) -> tuple[Any, tuple[list[dict[str, Any]], list[str], bool]] | None:
    """``(context, (rows, reasons, literal_scan))`` from *repo*, or from every repo
    with *fed* (the context is then the first repo's); ``None`` with nothing to read."""
    return await _served(
        response, repo, fed, lambda ctx: _repo_line_rows(ctx, query, candidates, literal, response)
    )


async def _served(
    response: dict, repo: str | None, fed: Federation | None, one: Any
) -> tuple[Any, tuple[list[dict[str, Any]], list[str], bool]] | None:
    """What *one* reads from *repo*, or from every repo with *fed*, as for
    :func:`_served_rows`."""
    if fed is None:
        ctx = await _resolve_repo_context(repo)
        served = await one(ctx)
        return None if served is None else (ctx, served)
    answered = await fed.run(one)
    served = _across_repos(answered, tag=fed.multi)
    # Before the early return: a repo that failed here is named even when no other had lines.
    fed.annotate(response, served[0] if served else ())
    if served is None:
        return None
    if response.get("repos_failed"):
        served[1].append("the repos in repos_failed were not read")
    return answered[0][0], served


async def _repo_line_rows(
    ctx: Any,
    query: str,
    candidates: list[str],
    literal: tuple[str, bool] | None,
    response: dict,
) -> tuple[list[dict[str, Any]], list[str], bool] | None:
    """One repo's ``(rows, reasons, literal_scan)``; ``literal_scan`` is true when
    no symbol's edit set gave the rows. ``None`` when there is nothing to read."""
    spec = _get_exclude_spec(ctx.path)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        found = await _exact_symbols(session, repository.id, query, candidates) if candidates else []
        nodes = [n for n in found if not is_excluded(n.file_path, spec)]
        if serves_no_source():
            # Where a checkout would have lines to read, say where they are.
            return ([], [no_source_reason()], True) if nodes or literal else None
        root = Path(served_root(repository, ctx.path))
        # Past MAX_SYMBOLS a name is too shared for one edit set per symbol.
        flags = await graph_file_tests(session, repository.id)
        sets, names, unindexed = await _symbol_sources(
            session, repository.id, root, nodes, spec, flags
        )
    with scan_flags(flags):
        served = await _line_rows(root, nodes, sets, literal, response, ctx.alias)
    if served is not None and unindexed:
        served = await _with_unindexed_definitions(served, root, names, unindexed)
    if served is not None and search_scope():
        with scan_flags(flags):
            served = await _in_scope_lines(served, root, candidates)
    if served is None:
        return None
    _stamp_tests(served[0], flags)
    return *served, not sets


def _stamp_tests(rows: list[dict], flags: FileTestFlags) -> None:
    """Keep each repo's flag through the cross-repo sort, until _serve_lines."""
    for row in rows:
        if row["path"] in flags:
            row["_is_test"] = flags[row["path"]]


async def _in_scope_lines(
    served: tuple[list[dict[str, Any]], list[str]], root: Path, candidates: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """*served* cut to the running search's scope, with the scope's files read.

    An edit set spans the repo, so a symbol's uses in the scope are kept
    wherever it is defined. It leaves out prose and other symbols of the name,
    so every line of the scope that spells one of *candidates* is added. That
    read settles none of the edit set's doubts, as a use may have another name.
    """
    rows = [r for r in served[0] if searched(r["path"])]
    reasons = [_SHARED_NAME.sub(r"\1: uses under another name are not searched", r) for r in served[1]]
    seen = {(r["path"], r["line"]) for r in rows}
    for name in candidates:
        found, why = await asyncio.to_thread(_scan_listed, root, name, True)
        rows += [r for r in found if (r["path"], r["line"]) not in seen]
        seen.update((r["path"], r["line"]) for r in found)
        reasons += [r for r in why if r not in reasons]
    return rows, reasons


#: What :func:`_ambiguous_rows` says, which is no longer so once the scope is read.
_SHARED_NAME = re.compile(r"(\d+ symbols share this name): definitions only.*")


async def _symbol_sources(
    session: Any, repo_id: str, root: Path, nodes: list[GraphNode], spec: Any, flags: FileTestFlags
) -> tuple[list[dict[str, Any]] | None, list[str], list[str]]:
    """``(edit sets, names, unindexed files holding them)`` for *nodes*; the
    sets are ``None`` past ``MAX_SYMBOLS``. One git grep per name serves both."""
    with line_read_memo():
        sets = (
            None
            if len(nodes) > MAX_SYMBOLS
            else [
                await reference_edit_set(session, repo_id, root, n, exclude_spec=spec, flags=flags)
                for n in nodes
            ]
        )
        names = sorted({_bare_name(n) for n in nodes})
        # A name past MAX_SYMBOLS serves definitions only and already says it
        # is not every match, so it pays for no extra grep.
        unindexed = await _unindexed_holders(root, names, spec, flags) if sets else []
    return sets, names, unindexed


async def _with_unindexed_definitions(
    served: tuple[list[dict[str, Any]], list[str]], root: Path, names: list[str], files: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """*served* with the definitions of *names* in the unindexed *files* added."""
    rows, reasons = served
    found, why = await asyncio.to_thread(_unindexed_definitions, root, names, files)
    seen = {(r["path"], r["line"]) for r in rows}
    rows += [r for r in found if (r["path"], r["line"]) not in seen]
    return rows, reasons + [r for r in why if r not in reasons]


async def _unindexed_holders(
    root: Path, names: list[str], spec: Any, indexed: FileTestFlags
) -> list[str]:
    """Source files holding one of *names* that the index never parsed.

    The indexer skips generated files (a ``DO NOT EDIT`` banner, a generated
    suffix), so a type such a file declares has no graph node and no edit set
    lists it. Doc and config files declare nothing, and excluded paths stay
    out as the graph's nodes do.
    """
    held: set[str] = set()
    for name in names:
        # Shortcut: without git there is no cheap list of the files holding the
        # name, so the lines stay the edit sets alone, as before. A walk of every
        # unindexed file under the scan budget is the upgrade path.
        # The edit set's own grep (resolved root, not word-bounded): a memo hit.
        found = await asyncio.to_thread(_files_holding, root.resolve(), name)
        held.update(found or ())
    files = sorted(f for f in held if not is_doc_or_config_path(f) and not is_excluded(f, spec))
    return [f for f in files if f not in indexed]


def _unindexed_definitions(
    root: Path, names: list[str], files: list[str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lines in *files* declaring one of *names*, as ``definition`` rows, and
    why they may not be all, under the literal scan's budget."""
    alternatives = "|".join(re.escape(n) for n in names)
    name = rf"(?:{alternatives})(?![\w$])"
    # A keyword declaration (``type X struct``, ``class X``, ``def x``), a Go
    # method past its receiver, or a top-level assignment (``X = ...``); an
    # indented ``x = ...`` is a local or a keyword argument. One line each.
    pattern = re.compile(
        rf"\b(?:{_DECL_WORDS})[ \t]+{name}|\bfunc[ \t]*\([^)\n]*\)[ \t]*{name}|^{name}[ \t]*=(?![=>])",
        re.M,
    )
    # No raw needle: a binary git grep listed is skipped, not counted as a match.
    return _scan(root, files, pattern, lambda _line: True, None)


def _across_repos(
    answered: list[tuple[Any, tuple[list[dict[str, Any]], list[str], bool] | None]],
    *,
    tag: bool,
) -> tuple[list[dict[str, Any]], list[str], bool] | None:
    """Every repo's rows, each naming its ``repo`` when *tag* (more than one repo,
    as ``results`` does); ``None`` when no repo had any to read."""
    served = [(ctx.alias, s) for ctx, s in answered if s is not None]
    if not served:
        return None
    rows: list[dict[str, Any]] = []
    reasons: list[str] = []
    for alias, (repo_rows, repo_reasons, _scan) in served:
        rows += [{"repo": alias, **r} if tag else r for r in repo_rows]
        reasons += [r for r in repo_reasons if r not in reasons]
    return rows, reasons, all(scan for _a, (_r, _rs, scan) in served)


async def _line_rows(
    root: Path,
    nodes: list[GraphNode],
    sets: list[dict[str, Any]] | None,
    literal: tuple[str, bool] | None,
    response: dict,
    alias: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]] | None:
    """``(rows, reasons)`` from the edit sets, a shared name's definitions, or a
    literal scan; ``None`` when there is nothing to read."""
    if sets is None:
        return await asyncio.to_thread(_ambiguous_rows, root, nodes, response, alias)
    if sets:
        return _merge(sets)
    if literal:
        return await asyncio.to_thread(_scan_listed, root, *literal)
    return None


def _ambiguous_rows(
    root: Path, nodes: list[GraphNode], response: dict, alias: str | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Definition rows for the *nodes* ``results`` does not show, and the reason saying so.

    Between them ``results`` and these rows name every definition, once. In a
    workspace search only *alias*'s results count: a row naming another repo
    is another file.
    """
    shown = {
        (r.get("path") or r.get("file"), r.get("start_line"))
        for r in response.get("results") or ()
        if isinstance(r, dict) and r.get("type") == "symbol" and r.get("repo", alias) == alias
    }
    rest = [n for n in nodes if (n.file_path, n.start_line) not in shown]
    reason = (
        f"{len(nodes)} symbols share this name: definitions only, {len(nodes) - len(rest)}"
        " in results and the rest here; search a path::Name id for one symbol's sites"
    )
    return _definition_rows(root, rest), [reason]


def _definition_rows(root: Path, nodes: list[GraphNode]) -> list[dict[str, Any]]:
    """A live ``definition`` row per node whose stored line still names it."""
    rows: list[dict[str, Any]] = []
    files: dict[str, list[str] | None] = {}
    for node in nodes[: MAX_LINES + 1]:
        rel, start = node.file_path, node.start_line or 0
        if rel not in files:
            files[rel] = _read_lines(root, rel)
        lines = files[rel]
        if lines and name_at_line(lines, _bare_name(node), start):
            text = lines[start - 1].strip()[:MAX_TEXT_CHARS]
            rows.append({"path": rel, "line": start, "kind": "definition", "text": text})
    return rows


def _reconcile_symbol_miss(response: dict, *, literal_scan: bool, query: str = "") -> None:
    """Keep the symbol stage's miss advice from contradicting the lines found.

    ``grep_hint`` and the no-exact-symbol ``note`` were written before any
    line was read, and tell the reader to recheck spelling or grep. With
    lines in hand both are wrong; ``exact_match: false`` still says no symbol
    has the name, so the note stays only to label fuzzy results.

    The symbol stage matches names case-blind. When the scan found the
    query's own spelling defined and no result carries it, the results are
    another name (``variantResponse`` for ``VariantResponse``), not a match.
    """
    response.pop("grep_hint", None)
    if literal_scan and response.get("exact_match") and _defined_in_another_case(response, query):
        response["exact_match"] = False
    if not literal_scan or response.get("exact_match") is not False:
        return
    if response.get("results"):
        response["note"] = (
            f"No indexed symbol{scope_phrase()} has this exact name: the results are other "
            "symbols, and `lines` are where the text occurs."
        )
    else:
        response.pop("note", None)


def _defined_in_another_case(response: dict, query: str) -> bool:
    """Whether ``lines`` define *query* as spelled while no result symbol is
    named so: the case-blind exact match is a different name."""
    name = query.strip()
    if not _IDENTIFIER.fullmatch(name):
        return False
    if not any(r.get("kind") == "definition" for r in response.get("lines") or ()):
        return False
    rows = [r for r in response.get("results") or () if isinstance(r, dict)]
    return not any(r.get("name") == name for r in rows)


def _lines_after_budget(result: dict[str, Any]) -> None:
    """The final budget guard cut or dropped ``lines``: they are no longer every match.

    Keyed on ``lines`` itself as well as the guard's ``lines_total`` stamp, so
    a drop is caught however the budgeter records it.
    """
    dropped = "lines" not in result and "complete" in result
    if "lines_total" not in result and not dropped:
        return
    result["complete"] = False
    result["not_searched"] = NOT_SEARCHED
    reasons = result.get("reasons") if isinstance(result.get("reasons"), list) else []
    result["reasons"] = [
        *(r.removeprefix(_ALL_BUT_TESTS) for r in reasons),
        "lines cut to fit the response budget",
    ]


register_post_enforce("search_codebase", _lines_after_budget)
