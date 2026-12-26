"""Literal, regex and file-name search over each repository's checkout.

The wiki search (``/api/search``) reads generated pages; this reads the code
itself, the way a person reaches for ``grep`` or Sourcegraph. In a git
checkout, ``git grep`` and ``git ls-files`` do the work, so only tracked files
are read (an untracked ``.env`` never is); a directory without git is walked
instead. Either way the repo's exclusion rules, ``.git/``, ``.repowise/`` and
credential-bearing file names are left out, as on the file-content endpoint.

Every search is bounded: a cap on files, on lines shown per file, on line
length and on wall time. ``truncated`` says when one of them cut the answer.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Mode = Literal["content", "path"]

# A displayed line is cut to this many characters, around its first match.
MAX_LINE_CHARS = 400
_LEAD_CHARS = 80
# Files the non-git walk will open; larger ones are skipped.
_MAX_SCAN_BYTES = 1_000_000
# Bytes of one ``git grep`` output record kept; the rest of a longer line (a
# minified bundle) is read and dropped rather than failing the whole repo.
_MAX_RECORD_BYTES = 1_000_000
_ELLIPSIS = "…"

_SKIPPED_ROOTS = (".git", ".repowise")
# Credential-bearing file names refused wherever they appear in a path, here
# and on the file-content endpoint: ``config/.env`` is as sensitive as ``.env``.
_CREDENTIAL_FILE_NAMES = frozenset(
    {
        ".env",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "secrets.yml",
        "secrets.yaml",
        "secrets.json",
    }
)


# A content search without git matches with Python's ``re``, not PCRE.
_NO_PCRE_WITHOUT_GIT = (
    "This checkout has no git, so the regex runs with Python's re, which cannot read it"
)


class InvalidQueryError(ValueError):
    """The query cannot be compiled (a malformed regular expression)."""


@dataclass(frozen=True)
class SearchOptions:
    query: str
    mode: Mode = "content"
    regex: bool = False
    case_sensitive: bool = False
    whole_word: bool = False
    # Glob limiting which paths are searched, e.g. ``*.py`` or ``src/**``.
    path_glob: str | None = None
    max_files: int = 100
    max_lines_per_file: int = 10


@dataclass
class FileHit:
    file_path: str
    path_ranges: list[tuple[int, int]] = field(default_factory=list)
    # ``(line number, displayed text, highlight ranges)``
    lines: list[tuple[int, str, list[tuple[int, int]]]] = field(default_factory=list)
    more_lines: bool = False
    # Every matching line in the file; ``lines`` keeps at most
    # ``max_lines_per_file`` of them.
    match_count: int = 0


@dataclass
class RepoOutcome:
    hits: list[FileHit] = field(default_factory=list)
    truncated: bool = False
    error: str | None = None
    # Something the caller should know about an answer that did not fail,
    # e.g. the regex ran as POSIX ERE because git lacks PCRE.
    notice: str | None = None

    @property
    def match_count(self) -> int:
        return sum(h.match_count or 1 for h in self.hits)


# ---------------------------------------------------------------------------
# Filters and highlighting
# ---------------------------------------------------------------------------


def is_credential_file_name(name: str) -> bool:
    """``.env``, any ``.env.*`` variant, or a known secrets file, in any case.

    Case-insensitive file systems (Windows, macOS) open ``.ENV`` as ``.env``.
    """
    folded = name.casefold()
    return folded in _CREDENTIAL_FILE_NAMES or folded.startswith(".env.")


def is_hidden_path(rel_path: str) -> bool:
    """True for a path search must never return, whatever the rules say."""
    segments = [s for s in rel_path.replace("\\", "/").split("/") if s]
    if not segments:
        return True
    if segments[0].casefold() in _SKIPPED_ROOTS:
        return True
    return any(is_credential_file_name(s) for s in segments)


def compile_matcher(opts: SearchOptions, *, strict: bool = True) -> re.Pattern[str] | None:
    """The Python regex that finds (and highlights) what the query names.

    With ``strict=False`` a query Python cannot compile gives ``None`` (no
    highlighting) instead of an error: ``git grep -P`` runs PCRE, which
    accepts syntax ``re`` does not (``(?<name>…)``, ``\\K``, ``\\Q…\\E``), so git
    decides whether the query is valid there.
    """
    body = opts.query if opts.regex else re.escape(opts.query)
    if opts.whole_word:
        # As ``git grep -w``: no word character on either side. ``\b`` would
        # also demand one *inside* the edge, missing ``.foo`` in `` .foo``.
        body = rf"(?<!\w)(?:{body})(?!\w)"
    flags = 0 if opts.case_sensitive else re.IGNORECASE
    try:
        return re.compile(body, flags)
    except re.error as exc:
        if not strict:
            return None
        raise InvalidQueryError(f"Invalid regular expression: {exc}") from exc


def _ranges(matcher: re.Pattern[str] | None, text: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    if matcher is None:
        return out
    for m in matcher.finditer(text):
        if m.end() > m.start():
            out.append((m.start(), m.end()))
        if len(out) >= 50:
            break
    return out


def clip_line(text: str, ranges: list[tuple[int, int]]) -> tuple[str, list[tuple[int, int]]]:
    """Cut a long line to ``MAX_LINE_CHARS`` around its first match."""
    text = text.rstrip("\r\n")
    if len(text) <= MAX_LINE_CHARS:
        return text, [r for r in ranges if r[1] <= len(text)]
    first = ranges[0][0] if ranges else 0
    start = max(0, first - _LEAD_CHARS)
    end = min(len(text), start + MAX_LINE_CHARS)
    prefix = _ELLIPSIS if start > 0 else ""
    suffix = _ELLIPSIS if end < len(text) else ""
    shift = len(prefix) - start
    clipped = [
        (max(a, start) + shift, min(b, end) + shift) for a, b in ranges if b > start and a < end
    ]
    return prefix + text[start:end] + suffix, clipped


def _glob_matches(rel_path: str, glob: str | None) -> bool:
    # Normalised as in ``_pathspec``: a leading ``/`` anchors at the root.
    pattern = (glob or "").strip().lstrip("/")
    if not pattern:
        return True
    if "/" not in pattern:
        return fnmatch.fnmatch(rel_path.rsplit("/", 1)[-1], pattern)
    return fnmatch.fnmatch(rel_path, pattern) or fnmatch.fnmatch(
        rel_path, pattern.rstrip("/") + "/*"
    )


def _pathspec(glob: str | None) -> list[str]:
    """The git pathspec for ``path_glob``; a bare name matches at any depth."""
    if not glob or not glob.strip():
        return []
    pattern = glob.strip().lstrip("/")
    if "/" not in pattern:
        return [f":(glob)**/{pattern}"]
    return [f":(glob){pattern}", f":(glob){pattern.rstrip('/')}/**"]


# ---------------------------------------------------------------------------
# Per-repo search
# ---------------------------------------------------------------------------


def is_git_checkout(root: Path) -> bool:
    return (root / ".git").exists()


async def _run_git(root: Path, args: list[str]):
    """Spawn ``git -C root <args>``; the caller streams stdout."""
    return await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.quotePath=false",
        "-C",
        str(root),
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
    )


async def _read_record(stream: asyncio.StreamReader) -> bytes:
    """One newline-terminated record, cut to ``_MAX_RECORD_BYTES``.

    ``readline`` raises once a line passes the stream limit (64 KiB); read
    such a line in pieces, keep its head and drop the rest.
    """
    head = bytearray()

    def keep(chunk: bytes) -> None:
        room = _MAX_RECORD_BYTES - len(head)
        if room > 0:
            head.extend(chunk[:room])

    while True:
        try:
            keep(await stream.readuntil(b"\n"))
        except asyncio.IncompleteReadError as exc:
            keep(exc.partial)
        except asyncio.LimitOverrunError as exc:
            keep(await stream.read(max(1, exc.consumed)))
            continue
        return bytes(head)


async def _kill(proc) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    with contextlib.suppress(Exception):
        await proc.wait()


def _grep_args(opts: SearchOptions, *, pcre: bool) -> list[str]:
    """``git grep`` arguments for ``opts``: one record per matching line."""
    syntax = ("-P" if pcre else "-E") if opts.regex else "-F"
    # No ``-m``: every matching line is counted, only the first few are kept.
    args = ["grep", "-n", "-I", "--no-color", "-z", syntax]
    if not opts.case_sensitive:
        args.append("-i")
    if opts.whole_word:
        args.append("-w")
    return [*args, "-e", opts.query, "--", *_pathspec(opts.path_glob)]


class _GrepCollector:
    """Folds ``git grep -z`` records (``path\\0line\\0text``) into file hits."""

    def __init__(self, opts: SearchOptions, matcher: re.Pattern[str] | None, accept) -> None:
        self.opts = opts
        self.matcher = matcher
        self.accept = accept
        self.outcome = RepoOutcome()
        self._path: str | None = None
        self._hit: FileHit | None = None

    def add(self, raw: bytes) -> bool:
        """Take one record; ``False`` once the file cap says to stop reading."""
        parts = raw.decode("utf-8", errors="replace").split("\0", 2)
        if len(parts) != 3:
            return True
        path, lineno, text = parts
        hit = self._hit_for(path)
        if hit is None:
            return not self.outcome.truncated
        hit.match_count += 1
        if len(hit.lines) >= self.opts.max_lines_per_file:
            hit.more_lines = True
        elif lineno.isdigit():
            shown, ranges = clip_line(text, _ranges(self.matcher, text.rstrip("\r\n")))
            hit.lines.append((int(lineno), shown, ranges))
        return True

    def _hit_for(self, path: str) -> FileHit | None:
        """The hit collecting ``path``'s lines; ``None`` for a refused file or past the cap."""
        if path == self._path:
            return self._hit
        self._path, self._hit = path, None
        if not self.accept(path):
            return None
        if len(self.outcome.hits) >= self.opts.max_files:
            self.outcome.truncated = True
            return None
        self._hit = FileHit(file_path=path)
        self.outcome.hits.append(self._hit)
        return self._hit


async def _drain(proc, collector: _GrepCollector, deadline: float) -> bool:
    """Feed ``proc``'s records to ``collector``; ``True`` when time ran out."""
    assert proc.stdout is not None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        try:
            raw = await asyncio.wait_for(_read_record(proc.stdout), timeout=remaining)
        except TimeoutError:
            return True
        if not raw or not collector.add(raw):
            return False


async def _stderr_text(proc) -> str:
    stderr = b""
    if proc.stderr is not None:
        with contextlib.suppress(Exception):
            stderr = await proc.stderr.read()
    return stderr.decode("utf-8", errors="replace").strip()


def _failure_message(message: str) -> str:
    """git's last stderr line, or :class:`InvalidQueryError` for a bad pattern.

    git reports a pattern it cannot compile as
    ``fatal: -e option, '<query>': <reason>``.
    """
    last = message.splitlines()[-1]
    if "-e option" in last:
        reason = last.rsplit(":", 1)[-1].strip()
        raise InvalidQueryError(f"Invalid regular expression: {reason}")
    return last[:300]


async def _git_grep(
    root: Path,
    opts: SearchOptions,
    matcher: re.Pattern[str] | None,
    accept,
    deadline: float,
    *,
    pcre: bool = True,
) -> RepoOutcome:
    proc = await _run_git(root, _grep_args(opts, pcre=pcre))
    collector = _GrepCollector(opts, matcher, accept)
    try:
        if await _drain(proc, collector, deadline):
            collector.outcome.truncated = True
    finally:
        await _kill(proc)

    outcome = collector.outcome
    if _grep_succeeded(proc.returncode, outcome):
        return outcome
    message = await _stderr_text(proc)
    if pcre and _lacks_pcre(opts, message):
        return await _ere_fallback(root, opts, matcher, accept, deadline)
    if message:
        outcome.error = _failure_message(message)
    return outcome


def _grep_succeeded(returncode: int | None, outcome: RepoOutcome) -> bool:
    """1 = no match; -9 = killed by us once a cap was reached."""
    return returncode in (0, 1, None, -9) or bool(outcome.hits) or outcome.truncated


def _lacks_pcre(opts: SearchOptions, message: str) -> bool:
    """git was built without PCRE: a regex search should retry as ERE."""
    return opts.regex and "not compiled" in message.lower()


async def _ere_fallback(
    root: Path, opts: SearchOptions, matcher: re.Pattern[str] | None, accept, deadline: float
) -> RepoOutcome:
    outcome = await _git_grep(root, opts, matcher, accept, deadline, pcre=False)
    if outcome.error is None:
        outcome.notice = (
            "git here lacks PCRE: the regex ran as POSIX extended "
            "(no \\d, lookarounds or lazy quantifiers)"
        )
    return outcome


async def _git_ls_files(root: Path, deadline: float) -> list[str] | None:
    proc = await _run_git(root, ["ls-files", "-z", "--cached"])
    try:
        out, _ = await asyncio.wait_for(
            proc.communicate(), timeout=max(0.1, deadline - time.monotonic())
        )
    except TimeoutError:
        await _kill(proc)
        return None
    if proc.returncode != 0:
        return None
    return [p for p in out.decode("utf-8", errors="replace").split("\0") if p]


def _walk_files(root: Path, deadline: float) -> tuple[list[str], bool]:
    from repowise.core.fs_walk import walk_repo

    files: list[str] = []
    for dirpath, dirnames, filenames in walk_repo(root):
        if time.monotonic() > deadline:
            return files, True
        dirnames[:] = [d for d in dirnames if d not in _SKIPPED_ROOTS]
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        for name in filenames:
            files.append(name if rel_dir == "." else f"{rel_dir}/{name}")
    files.sort()
    return files, False


def _path_hits(
    paths: list[str], opts: SearchOptions, matcher: re.Pattern[str], accept
) -> RepoOutcome:
    """File-name search: the query matched against each path."""
    scored: list[tuple[int, int, str, list[tuple[int, int]]]] = []
    for path in paths:
        if not _glob_matches(path, opts.path_glob) or not accept(path):
            continue
        ranges = _ranges(matcher, path)
        if not ranges:
            continue
        base_start = path.rfind("/") + 1
        # A match in the file name beats one in a directory; then shorter paths.
        in_base = any(a >= base_start for a, _ in ranges)
        scored.append((0 if in_base else 1, len(path), path, ranges))
    scored.sort()
    outcome = RepoOutcome()
    for _, _, path, ranges in scored[: opts.max_files]:
        outcome.hits.append(FileHit(file_path=path, path_ranges=ranges))
    outcome.truncated = len(scored) > opts.max_files
    return outcome


def _read_text_file(root: Path, path: str) -> str | None:
    """A small, non-binary file's text, inside ``root`` (resolved); ``None`` to skip it.

    A link anywhere on the path (the file or a directory above it) that leads
    out of the checkout is refused, as on the file-content endpoint.
    """
    full = root / path
    try:
        if not full.resolve().is_relative_to(root) or full.stat().st_size > _MAX_SCAN_BYTES:
            return None
        data = full.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def _match_lines(
    path: str, text: str, opts: SearchOptions, matcher: re.Pattern[str]
) -> FileHit | None:
    """The file's matching lines, capped; ``None`` when nothing matches.

    Lines end at ``\n`` only, as ``git grep -n`` counts them: ``splitlines``
    would also break at a form feed or U+2028 and shift every later number.
    """
    hit = FileHit(file_path=path)
    for number, line in enumerate(text.split("\n"), 1):
        ranges = _ranges(matcher, line)
        if not ranges:
            continue
        hit.match_count += 1
        if len(hit.lines) >= opts.max_lines_per_file:
            hit.more_lines = True
            continue
        shown, clipped = clip_line(line, ranges)
        hit.lines.append((number, shown, clipped))
    return hit if hit.lines else None


def _scan_files(
    root: Path,
    paths: list[str],
    opts: SearchOptions,
    matcher: re.Pattern[str],
    accept,
    deadline: float,
) -> RepoOutcome:
    """Content search without git: read each file and match line by line."""
    outcome = RepoOutcome()
    real_root = root.resolve()
    for path in paths:
        if time.monotonic() > deadline:
            outcome.truncated = True
            break
        if not _glob_matches(path, opts.path_glob) or not accept(path):
            continue
        text = _read_text_file(real_root, path)
        hit = _match_lines(path, text, opts, matcher) if text is not None else None
        if hit is None:
            continue
        if len(outcome.hits) >= opts.max_files:
            outcome.truncated = True
            break
        outcome.hits.append(hit)
    return outcome


async def search_repo(root: Path, opts: SearchOptions, deadline: float) -> RepoOutcome:
    """Search one checkout.

    Raises :class:`InvalidQueryError` on a regex git rejects, or one Python
    rejects in path mode (which the route checks up front). A content search of
    a checkout without git matches with Python's ``re``: a regex only PCRE
    reads is that repo's ``error``, not a failure of the whole search.
    """
    use_git = is_git_checkout(root)
    git_grep = opts.mode == "content" and use_git
    # git grep validates its own (PCRE) regex; Python only highlights there.
    matcher = compile_matcher(opts, strict=opts.mode == "path")
    if not root.is_dir():
        return RepoOutcome(error="Checkout not found on disk")
    accept = _path_filter(root)
    if git_grep:
        return await _git_grep(root, opts, matcher, accept, deadline)
    if matcher is None:
        # Content search without git; path mode compiles strictly.
        return RepoOutcome(error=_NO_PCRE_WITHOUT_GIT)
    return await _search_listed(root, opts, matcher, accept, deadline, use_git=use_git)


def _path_filter(root: Path) -> Callable[[str], bool]:
    """Accepts a repo-relative path unless it is hidden or excluded.

    A failure to read the exclusion rules propagates: searching without them
    could surface files the user excluded, so the repo reports an error instead.
    """
    from repowise.core.exclusion import build_exclude_spec, is_excluded

    spec = build_exclude_spec(root)

    def accept(path: str) -> bool:
        return not is_hidden_path(path) and not is_excluded(path, spec)

    return accept


async def _search_listed(
    root: Path,
    opts: SearchOptions,
    matcher: re.Pattern[str],
    accept: Callable[[str], bool],
    deadline: float,
    *,
    use_git: bool,
) -> RepoOutcome:
    """Path search, or content search without git, over the checkout's files."""
    paths: list[str] | None = await _git_ls_files(root, deadline) if use_git else None
    walk_truncated = False
    if paths is None:
        paths, walk_truncated = await asyncio.to_thread(_walk_files, root, deadline)

    if opts.mode == "path":
        outcome = _path_hits(paths, opts, matcher, accept)
    else:
        outcome = await asyncio.to_thread(_scan_files, root, paths, opts, matcher, accept, deadline)
    outcome.truncated = outcome.truncated or walk_truncated
    return outcome


def env_timeout_seconds(default: float = 10.0) -> float:
    """``REPOWISE_CODE_SEARCH_TIMEOUT`` in seconds; the default when unset or not positive."""
    try:
        seconds = float(os.environ.get("REPOWISE_CODE_SEARCH_TIMEOUT", default))
    except ValueError:
        return default
    return seconds if seconds > 0 else default
