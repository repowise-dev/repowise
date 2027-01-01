"""Shared file-scanning primitives for contract extractors.

Both the HTTP and gRPC extractors walk a repository the same way and read each
candidate file as UTF-8. That traversal lives here once so the per-contract-type
orchestrators only declare *which* extensions they care about. Discovery is
delegated to the ingestion :class:`~repowise.core.ingestion.traverser.FileTraverser`
so the scanned file set respects ``.gitignore`` and nested-repo boundaries
(identical to the repo's actual index) instead of a raw ``os.walk`` that would
descend into sibling/vendored repos rooted under the workspace.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar

from repowise.core.test_paths import is_skippable_test_path

from .langs import APEX, CSHARP, GO, JAVA, JS_COMPONENTS, JS_TS, KOTLIN, PHP, PROTO, RUST

if TYPE_CHECKING:
    from repowise.core.workspace.repo_index import RepoIndex

_T = TypeVar("_T")

# Repowise's own contract-extractor sources. Their docstrings and comments spell
# out the syntax each dialect matches (``@app.get("/path")``, ``topic::orders``,
# ``AuthServiceStub``), so scanning them yields contracts for endpoints and
# queues that do not exist — on this repo, 14 of them. A match in a comment is
# dropped (see :meth:`ScanContext.in_comment`), but one in a docstring is a
# string to the mask; excluding the tree that is nothing *but* examples covers it.
_SELF_EXCLUDE_GLOBS = ("*/repowise/core/workspace/extractors/*",)


def line_at(content: str, offset: int) -> int:
    """The 1-indexed line of *content* holding character *offset*.

    Every regex dialect reports where it matched this way, which is what binds
    a contract to a symbol id (see :func:`..contracts.bind_symbol_ids`).
    """
    return content.count("\n", 0, offset) + 1


def make_exclude_predicate(
    extra_globs: tuple[str, ...] = (),
    *,
    exclude_tests: bool = True,
) -> Callable[[str], bool]:
    """Build a ``rel_path -> bool`` skip predicate for contract extraction.

    Skips test material per :func:`is_skippable_test_path` (unless
    *exclude_tests* is False): a route handler or topic publisher that exists
    only there is a fixture, not a real service contract. Also skips the
    extractors' own source tree (see :data:`_SELF_EXCLUDE_GLOBS`), plus any
    user-supplied ``extra_globs`` (matched against the full POSIX path and the
    bare filename).
    """
    globs = _SELF_EXCLUDE_GLOBS + tuple(extra_globs)

    def skip(rel_path: str) -> bool:
        if exclude_tests and is_skippable_test_path(rel_path):
            return True
        name = rel_path.rsplit("/", 1)[-1]
        return any(fnmatch(rel_path, g) or fnmatch(name, g) for g in globs)

    return skip


#: Where comments are ``//`` and ``/* */`` and ``#`` is code (a C# directive, a
#: Rust or PHP attribute). VB and SQL are left out. A match in an unmasked
#: file is never treated as commented out.
_SLASH_COMMENT_SUFFIXES = JAVA | KOTLIN | GO | CSHARP | RUST | PHP | APEX | PROTO | {".prisma"}
_XML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _comment_mask(suffix: str, content: str, strings: bool = False) -> str | None:
    """*content* with its comments (and strings, if *strings*) blanked and offsets kept.

    None for an unknown syntax.
    """
    from repowise.core.ingestion.source_mask import mask_source

    # The JS-aware masker reads regex literals and Python string prefixes.
    if suffix == ".py":
        return mask_source(content, suffix, strings=strings)
    if suffix in JS_TS:
        return mask_source(content, ".js", strings=strings)
    if suffix == ".rb":
        from repowise.core.analysis.security.masking import mask_comments_and_strings

        return mask_comments_and_strings(content, strings=strings, hash_comments=True)
    if suffix == ".xml":
        return _XML_COMMENT_RE.sub(lambda m: " " * len(m.group(0)), content)
    if suffix not in _SLASH_COMMENT_SUFFIXES:
        return None
    from repowise.core.analysis.security.masking import mask_comments_and_strings, mask_dialect

    return mask_comments_and_strings(
        content, strings=strings, hash_comments=False, **mask_dialect(suffix)
    )


class _FileMemo:
    """What one file's dialects share: each gate token's presence, the masks,
    the offsets of calls located but not named, what :meth:`ScanContext.once`
    read, and whether a dialect failed."""

    __slots__ = ("failed", "lines", "masks", "results", "tokens", "unread_verbs", "unresolved")

    def __init__(self) -> None:
        self.tokens: dict[str, bool] = {}
        # Keyed by whether strings are blanked too.
        self.masks: dict[bool, str | None] = {}
        self.lines: tuple[list[str], list[str]] | None = None
        self.unresolved: set[int] = set()
        self.unread_verbs: set[int] = set()
        self.results: dict[Callable[[ScanContext], Any], Any] = {}
        self.failed = False


@dataclass(frozen=True)
class ScanContext:
    """A single source file presented to a dialect.

    ``rel_path`` is POSIX-relative to the repo root; ``suffix`` is the
    lower-cased file extension (including the dot); ``content`` is the decoded
    file text. ``mounts`` is the repo-wide map the HTTP dialects collect
    before extraction: router mount prefixes, where each app serves its
    routes, and client instances other files import (see
    :mod:`.http.mounts`); empty for single-file extraction.

    ``index`` is the repo's read-only symbol table, when the repo has one.
    Every dialect may ignore it and read ``content`` exactly as before.

    ``imports`` says which file of the repo a JS or TS import, or a Rust path, names, from the
    importing file and the specifier as written; None for a package or a module nobody has.

    Gates and comments are read here once per file, however many dialects
    ask: :meth:`has_any` memoizes each token, and the comment mask is built
    the first time a match asks about it, so a file nothing matches in never
    pays for it.
    """

    repo_alias: str
    rel_path: str
    suffix: str
    content: str
    mounts: Mapping[str, str] = field(default_factory=dict)
    index: RepoIndex | None = None
    repo_root: Path | None = None
    sql_dialect: str | None = None
    imports: Callable[[str, str], str | None] | None = None
    _memo: _FileMemo = field(default_factory=_FileMemo, init=False, repr=False, compare=False)

    def has_any(self, tokens: tuple[str, ...]) -> bool:
        """Whether the file contains one of *tokens*, each searched for once per file."""
        seen = self._memo.tokens
        for token in tokens:
            found = seen.get(token)
            if found is None:
                found = seen[token] = token in self.content
            if found:
                return True
        return False

    def once(self, read: Callable[[ScanContext], _T]) -> _T:
        """What *read* makes of this file, read the first time a reader asks."""
        results = self._memo.results
        if read not in results:
            results[read] = read(self)
        return results[read]

    def note_unresolved(self, offset: int) -> None:
        """Record a call at *offset* whose destination this file cannot settle."""
        self._memo.unresolved.add(offset)

    def note_unread_verb(self, offset: int) -> None:
        """Record an HTTP call at *offset* whose verb this file does not settle."""
        self._memo.unread_verbs.add(offset)

    @property
    def unread_verbs(self) -> int:
        """Calls :meth:`note_unread_verb` recorded: one per site, however many readers met it."""
        return len(self._memo.unread_verbs)

    def note_failure(self) -> None:
        """Record that a dialect raised on this file, so what was read may be short."""
        self._memo.failed = True

    @property
    def failed(self) -> bool:
        return self._memo.failed

    @property
    def unresolved_calls(self) -> int:
        """Calls :meth:`note_unresolved` recorded: one per site, however many dialects read it."""
        return len(self._memo.unresolved)

    def _mask(self, strings: bool = False) -> str | None:
        masks = self._memo.masks
        if strings not in masks:
            masks[strings] = _comment_mask(self.suffix, self.content, strings)
        return masks[strings]

    def _masked_at(self, offset: int, strings: bool) -> bool:
        content = self.content
        end = len(content)
        while offset < end and content[offset] in " \t\n":
            offset += 1
        if offset >= end:
            return False
        mask = self._mask(strings)
        return mask is not None and mask[offset] != content[offset]

    @property
    def uncommented(self) -> str:
        """The content with its comments blanked at the same offsets."""
        return self._mask() or self.content

    def in_comment(self, offset: int) -> bool:
        """Whether a match at *offset* (leading whitespace skipped) sits in a comment."""
        return self._masked_at(offset, strings=False)

    def in_string(self, offset: int) -> bool:
        """Whether a match at *offset* (leading whitespace skipped) sits in a string literal."""
        return self._masked_at(offset, strings=True) and not self.in_comment(offset)

    def comment_only_line(self, line: int | None) -> bool:
        """Whether 1-based *line* holds a comment and nothing else."""
        if line is None or line < 1:
            return False
        mask = self._mask()
        if mask is None:
            return False
        memo = self._memo
        if memo.lines is None:
            memo.lines = (mask.split("\n"), self.content.split("\n"))
        code, source = memo.lines
        if line > len(code) or code[line - 1].strip():
            return False
        return bool(source[line - 1].strip())


# One scanned source file: ``(rel_path, suffix, content)``.
SourceFile = tuple[str, str, str]


def select_files(
    repo_path: Path,
    extensions: frozenset[str],
    exclude: Callable[[str], bool] | None,
    files: Sequence[SourceFile] | None,
) -> list[SourceFile]:
    """Filter an already-walked *files* list, or walk *repo_path* when it is None.

    Five extractors each used to walk the repo independently, so a repo was
    traversed and every matching file re-read once per extractor. The
    orchestrator now walks once and passes the result down; *files* being None
    keeps the standalone call (and every direct test) working unchanged.
    A component goes only to a caller whose *extensions* name it, not to all that read ``.ts``.
    """
    if files is None:
        return list(iter_source_files(repo_path, extensions, exclude))
    unasked = tuple(JS_COMPONENTS.keys() - extensions)
    return [f for f in files if f[1] in extensions and not f[0].lower().endswith(unasked)]


def iter_source_files(
    repo_root: Path,
    extensions: frozenset[str],
    exclude: Callable[[str], bool] | None = None,
    *,
    sql_contracts: bool = False,
) -> Iterator[tuple[str, str, str]]:
    """Yield ``(rel_path, suffix, content)`` for each scannable source file.

    File discovery is delegated to the ingestion :class:`FileTraverser`, the
    same gitignore- and nested-repo-aware walker the main index uses, rather
    than a raw ``os.walk``. This matters whenever a workspace repo's root
    physically contains *other* git repositories (sibling/vendored repos,
    benchmark clones, build worktrees) or large gitignored trees: a naive walk
    descends into all of them and scans hundreds of thousands of foreign files.
    That is not hypothetical: on a developer checkout whose root held nested
    repos, the old walk yielded **1.05M files** for a repo whose real source is
    ~2k, wedging contract extraction for tens of minutes. FileTraverser prunes
    nested git repos and honours ``.gitignore``, so the scanned set matches the
    repo's actual index.

    Only files whose lower-cased suffix is in *extensions* are yielded, a
    component file (``.vue``, ``.svelte``) with the suffix ``.ts``.
    Oversized, binary, generated, and ignored files are already excluded by the
    traverser. Unreadable files are silently skipped.

    Files are read as bytes and decoded with universal newlines. When
    *sql_contracts* is set, SQL dumps are compacted to DDL before retaining
    the shared file list, and a separate 8 MiB SQL ceiling applies.
    """
    limits = {".sql": 8 * 1024 * 1024} if sql_contracts else None
    sql_dialect = None
    if sql_contracts:
        from ..config import sql_dialects

        sql_dialect = sql_dialects({"repo": repo_root})["repo"]
    yield from read_source_files(
        walk_source_files(repo_root, extensions, unparsed_size_limits=limits),
        extensions,
        exclude,
        compact_sql=sql_contracts,
        sql_dialect=sql_dialect,
    )


def walk_source_files(
    repo_root: Path,
    extensions: frozenset[str],
    *,
    unparsed_size_limits: dict[str, int] | None = None,
) -> Iterator[Any]:
    """The traverser's files whose suffix is in *extensions*, parsed by a language or not.

    Every file :func:`iter_source_files` yields for a subset of *extensions*
    is here, in the same order: the extensions only add unparsed files, of
    their own suffix. So one walk serves several reads (:func:`read_source_files`).
    """
    from repowise.core.ingestion.traverser import FileTraverser

    root = Path(repo_root).resolve()
    if not root.is_dir():
        return
    # A contract format no language parses (`schema.prisma`) is still read here.
    for info in FileTraverser(
        root,
        keep_unparsed=extensions,
        unparsed_size_limits=unparsed_size_limits,
        js_test_configs=False,
    ).traverse():
        if os.path.splitext(info.path)[1].lower() in extensions:
            yield info


def _as_code(suffix: str, raw: bytes) -> tuple[str, bytes]:
    """The suffix and bytes a dialect reads: a component is TypeScript, its markup blanked in place."""
    language = JS_COMPONENTS.get(suffix)
    if language is None:
        return suffix, raw
    from repowise.core.ingestion.sfc_source import prepare_source

    return ".ts", prepare_source(language, raw)


def decoded_source(raw: bytes) -> str:
    """UTF-8 text with universal newlines, as ``read_text`` applied before this read moved
    to bytes. Dialect regexes are written against ``\\n``."""
    content = raw.decode("utf-8", errors="replace")
    if "\r" in content:
        content = content.replace("\r\n", "\n").replace("\r", "\n")
    return content


def held_source_files(
    root: Path,
    held: Mapping[str, bytes | None],
    extensions: frozenset[str],
    exclude: Callable[[str], bool] | None = None,
) -> Iterator[tuple[str, str, str]]:
    """:func:`iter_source_files` over the files another walk of *root* already found.

    *held* is ``{path: bytes}``; a file held without its bytes is read here.
    """
    for path, raw in held.items():
        suffix = os.path.splitext(path)[1].lower()
        if suffix not in extensions or (exclude is not None and exclude(path)):
            continue
        if raw is None:
            try:
                raw = (root / path).read_bytes()
            except OSError:
                continue
        suffix, raw = _as_code(suffix, raw)
        yield path, suffix, decoded_source(raw)


def read_source_files(
    infos: Iterable[Any],
    extensions: frozenset[str],
    exclude: Callable[[str], bool] | None = None,
    *,
    compact_sql: bool = False,
    sql_dialect: str | None = None,
) -> Iterator[tuple[str, str, str]]:
    """:func:`iter_source_files` over walked *infos* (:func:`walk_source_files`)."""
    for info in infos:
        suffix = os.path.splitext(info.path)[1].lower()
        if suffix not in extensions:
            continue
        if exclude is not None and exclude(info.path):
            continue
        try:
            raw = Path(info.abs_path).read_bytes()
        except OSError:
            continue
        suffix, raw = _as_code(suffix, raw)
        content = decoded_source(raw)
        if compact_sql and suffix == ".sql":
            from .data.dialect import compact_sql_source

            content = compact_sql_source(content, sql_dialect)
        yield info.path, suffix, content
