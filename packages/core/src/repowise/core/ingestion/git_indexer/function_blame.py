"""Per-line blame index for function-level git signals.

``BlameIndex`` is an in-memory map ``line_no -> (commit_sha, author_unix_time)``
materialised once per file from a single ``git blame --line-porcelain`` call.
Two biomarkers consume it:

* ``function_hotspot`` — projects each function's line range into the set of
  distinct shas touching those lines.
* ``code_age_volatility`` — uses per-line author timestamps to compute median
  age and recent-modification counts over a function's line range.

Sharing one blame invocation across both biomarkers is critical to the 30s
analysis budget; running ``git blame`` twice on the same file doubles the
dominant per-file cost.

The dataclass is in-memory only — it never round-trips through the database.
The indexer attaches it under ``git_meta["blame_index"]`` so the health
engine can pick it up when building each ``FileContext``.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog

from repowise.core.author_identity import clean_git_text
from repowise.core.git_sha import is_full_sha

from ._constants import _MAX_BLAME_SIZE_BYTES

if TYPE_CHECKING:
    from repowise.core.author_identity import IdentityResolver

    from .line_history import LineHistory

logger = structlog.get_logger(__name__)

__all__ = [
    "BlameIndex",
    "blame_as_of",
    "blame_ignore_revs_file",
    "blamed_author",
    "build_blame_index",
    "distinct_commits_in_range",
    "median_author_time_in_range",
    "owner_in_range",
    "parse_blame",
    "recent_commits_in_range",
    "recent_distinct_commits_in_range",
    "top_blame_identity",
]

# Files with fewer than this many total commits have no useful signal — the
# per-function mod counts cannot exceed file mod counts, and noise dominates.
_MIN_COMMITS_FOR_BLAME = 5

# GitHub's and git's own convention: a repo-root file listing bulk/formatting
# commits whose lines blame should skip past to the real prior author (#3056).
_BLAME_IGNORE_REVS_FILENAME = ".git-blame-ignore-revs"


@dataclass
class BlameIndex:
    """``line_no (1-indexed) -> (commit_sha, author_unix_time)``.

    Empty index (``lines == {}``) is the documented "no signal" outcome —
    consumers must no-op cleanly when they see it.

    ``authors`` carries the ``sha -> (author_name, author_email)`` mapping
    extracted from the same porcelain pass. This lets the file-level
    ownership computation share one ``git blame`` invocation with the
    function-level biomarkers instead of running blame twice per file.
    """

    lines: dict[int, tuple[str, int]] = field(default_factory=dict)
    authors: dict[str, tuple[str, str]] = field(default_factory=dict)
    # The indexer's history anchor (unix seconds), so line ages are measured
    # from the indexed commit like every other git window.
    as_of_ts: int | None = None
    # Shas git marks ``boundary`` in the porcelain output: the oldest commit
    # it can see on each line's history. On a full clone this is the true
    # root commit; on a shallow clone it is the fetch boundary, and every
    # line older than it is misattributed to whoever happened to touch it
    # last before the cutoff (#3055). Ownership excludes these shas only
    # when ``is_shallow`` is set, since a full clone's true root author is a
    # real signal, not an artifact.
    boundary_shas: frozenset[str] = field(default_factory=frozenset)
    is_shallow: bool = False
    # The people resolver owners are keyed on: the repo's, set by the indexer,
    # else built once from this file's own blame authors on first use.
    resolve: IdentityResolver | None = field(default=None, repr=False, compare=False)


def blame_as_of(idx: BlameIndex) -> int:
    """Reference 'now' for *idx*: its anchor, or wall clock when built without one."""
    return idx.as_of_ts if idx.as_of_ts is not None else int(time.time())


def _resolver(idx: BlameIndex) -> IdentityResolver:
    if idx.resolve is None:
        from repowise.core.author_identity import build_identity_resolver

        idx.resolve = build_identity_resolver(idx.authors.values())
    return idx.resolve


def _tally(idx: BlameIndex, line_nos: Iterable[int]) -> tuple[Counter[str], dict[str, str]]:
    """Blamed lines per identity, and the first name each identity was seen under."""
    excluded = idx.boundary_shas if idx.is_shallow else frozenset()
    resolve = _resolver(idx)
    shas: Counter[str] = Counter()
    for ln in line_nos:
        entry = idx.lines.get(ln)
        if entry is not None and entry[0] not in excluded:
            shas[entry[0]] += 1
    counts: Counter[str] = Counter()
    names: dict[str, str] = {}
    for sha, n in shas.items():
        name, email = idx.authors.get(sha, ("unknown", ""))
        key = resolve(name, email)
        counts[key] += n
        names.setdefault(key, name)
    return counts, names


def top_blame_identity(idx: BlameIndex, line_nos: Iterable[int]) -> tuple[str | None, float | None]:
    """``(identity key, share)`` of the person who wrote most of *line_nos*.

    Lines are credited to people, not display names (see :attr:`BlameIndex.resolve`),
    so one person's two names or emails never split their share. Shallow-clone
    boundary lines are left out; ``(None, None)`` when no line is attributable.
    """
    counts, _names = _tally(idx, line_nos)
    if not counts:
        return None, None
    key, top_count = counts.most_common(1)[0]
    return key, top_count / sum(counts.values())


def _blame_owner(
    idx: BlameIndex, line_nos: Iterable[int]
) -> tuple[str | None, str | None, float | None]:
    counts, names = _tally(idx, line_nos)
    if not counts:
        return None, None, None
    key, top_count = counts.most_common(1)[0]
    resolve = _resolver(idx)
    share = top_count / sum(counts.values())
    return resolve.display_name(key, names[key]), resolve.email(key), share


def ownership_from_blame(idx: BlameIndex) -> tuple[str | None, str | None, float | None]:
    """Derive primary owner from a :class:`BlameIndex`.

    Returns ``(name, email, share)`` where ``share`` is the fraction of
    blamed lines authored by the top author. ``None``s when the index is
    empty, or when every blamed line is a shallow-clone boundary line (no
    attributable signal) — the caller falls back to the commit-based owner.
    """
    if not idx.lines:
        return None, None, None
    return _blame_owner(idx, idx.lines)


def owner_in_range(
    idx: BlameIndex, start_line: int, end_line: int
) -> tuple[str | None, str | None, float | None]:
    """Top blame author over ``[start_line, end_line]`` (inclusive).

    Returns ``(name, email, share)`` where ``share`` is the fraction of blamed
    lines in the range authored by the top author. ``None``s when the range has
    no blame coverage. Scoped variant of :func:`ownership_from_blame`, reused by
    the per-function blame rollup.
    """
    if not idx.lines or start_line > end_line:
        return None, None, None
    name, email, share = _blame_owner(idx, range(start_line, end_line + 1))
    return name, email or None, share


def _author_name(text: str) -> str:
    return clean_git_text(text.strip()) or "unknown"


def _author_email(text: str) -> str:
    return (clean_git_text(text.strip()) or "").strip("<>")


def blamed_author(name: bytes, email: bytes) -> tuple[str, str] | None:
    """A commit's author as :func:`parse_blame` reads it off blame's output.

    ``None`` for a text that would not survive there as one line.
    """
    texts = [part.decode("utf-8", "surrogateescape") for part in (name, email)]
    if any(len(text.splitlines()) > 1 for text in texts):
        return None
    return _author_name(texts[0]), _author_email(f"<{texts[1]}>")


def parse_blame(raw: str) -> BlameIndex:
    """The :class:`BlameIndex` of ``git blame --line-porcelain`` output."""
    lines, authors, boundary_shas = _parse_porcelain(raw)
    return BlameIndex(lines=lines, authors=authors, boundary_shas=boundary_shas)


def _parse_porcelain(
    raw: str,
) -> tuple[dict[int, tuple[str, int]], dict[str, tuple[str, str]], frozenset[str]]:
    """Parse ``git blame --line-porcelain`` output into the line index.

    Porcelain format per line block::

        <sha> <orig-line> <final-line> [<num-lines>]
        author Name
        author-time 1700000000
        boundary
        ... other headers ...
        \t<source line>

    ``boundary`` marks the oldest commit git can see for that line — the true
    root on a full clone, the fetch cutoff on a shallow one. It is a plain
    keyword line with no value, emitted once per sha like the other headers.
    """
    out: dict[int, tuple[str, int]] = {}
    authors: dict[str, tuple[str, str]] = {}
    boundary_shas: set[str] = set()
    current_sha: str | None = None
    current_final: int | None = None
    current_author_time: int = 0
    current_author_name: str | None = None
    current_author_email: str | None = None
    # Cache author-time per sha — porcelain only emits headers the first
    # time a sha appears; subsequent blocks repeat sha + line numbers only.
    sha_author_time: dict[str, int] = {}
    # One shared ``(sha, time)`` tuple per commit instead of a fresh tuple,
    # sha string and int per line: the index stays alive from the git stage
    # until health finishes, and per-line copies tripled its size.
    entries: dict[tuple[str, int], tuple[str, int]] = {}

    for line in raw.splitlines():
        if not line:
            continue
        if line.startswith("\t"):
            if current_sha is not None and current_final is not None:
                t = current_author_time or sha_author_time.get(current_sha, 0)
                entry = (current_sha, t)
                out[current_final] = entries.setdefault(entry, entry)
                if current_sha not in authors and current_author_name:
                    authors[current_sha] = (
                        current_author_name,
                        current_author_email or "",
                    )
            current_sha = None
            current_final = None
            current_author_time = 0
            current_author_name = None
            current_author_email = None
            continue
        if line.startswith("author-time "):
            try:
                current_author_time = int(line.split(" ", 1)[1])
            except (ValueError, IndexError):
                current_author_time = 0
            if current_sha is not None and current_author_time:
                sha_author_time[current_sha] = current_author_time
            continue
        if line.startswith("author "):
            current_author_name = _author_name(line[len("author ") :])
            continue
        if line.startswith("author-mail "):
            current_author_email = _author_email(line[len("author-mail ") :])
            continue
        if line == "boundary":
            if current_sha is not None:
                boundary_shas.add(current_sha)
            continue
        # Header lines are space-separated; only the very first header of a
        # block starts with a full hex sha. Other headers start with
        # alphabetic keywords (author, committer, summary, previous, filename).
        head, _, _rest = line.partition(" ")
        if is_full_sha(head):
            parts = line.split(" ")
            current_sha = parts[0]
            if len(parts) >= 3:
                try:
                    current_final = int(parts[2])
                except ValueError:
                    current_final = None
            current_author_time = sha_author_time.get(current_sha, 0)
    return out, authors, frozenset(boundary_shas)


def build_blame_index(
    repo: Any,
    file_path: str,
    *,
    repo_path: Path | None = None,
    commit_count_total: int = 0,
    max_size_bytes: int = _MAX_BLAME_SIZE_BYTES,
    line_history: LineHistory | None = None,
) -> BlameIndex:
    """Build a :class:`BlameIndex` for *file_path*.

    *line_history* answers without a git process where it can (see
    :mod:`.line_history`); every other file is blamed.

    Skip / no-op rules (the same ones that gate ownership blame):

    * file size exceeds *max_size_bytes* (:data:`_MAX_BLAME_SIZE_BYTES`)
    * ``commit_count_total < _MIN_COMMITS_FOR_BLAME`` — too sparse for signal
    * any subprocess error — returns an empty index, never raises

    Returns an empty :class:`BlameIndex` on any skip path. Callers must
    treat empty indexes as the "no signal" outcome and produce zero findings.
    """
    if commit_count_total and commit_count_total < _MIN_COMMITS_FOR_BLAME:
        return BlameIndex()
    if repo_path is not None:
        try:
            size = (repo_path / file_path).stat().st_size
            if size > max_size_bytes:
                return BlameIndex()
        except OSError:
            return BlameIndex()
    known = line_history.blame(file_path) if line_history is not None else None
    if known is not None:
        return known
    ignore_revs_args = _blame_ignore_revs_args(repo, repo_path)
    raw = _run_blame(repo, file_path, ignore_revs_args)
    if not raw:
        return BlameIndex()
    index = parse_blame(raw)
    if index.boundary_shas and repo_path is not None:
        from repowise.core.git_refs import is_shallow

        index.is_shallow = is_shallow(str(repo_path))
        if index.is_shallow:
            logger.info(
                "blame_shallow_clone_boundary_excluded",
                path=file_path,
                boundary_commits=len(index.boundary_shas),
            )
    return index


def _run_blame(repo: Any, file_path: str, ignore_revs_args: list[str]) -> str | None:
    """Run ``git blame --line-porcelain``, retrying once without
    *ignore_revs_args* on failure.

    A malformed ``.git-blame-ignore-revs`` line that is not a valid object
    name makes git exit 128 (#3056); retrying once without the flag lets a
    bad ignore-revs file degrade to ordinary blame instead of losing the
    signal entirely. Returns ``None`` (never raises) on any subprocess
    error, same as every other ``repo.git`` call site in this module.
    """
    try:
        # ``repo.git.blame`` invokes the git binary directly (shell=False).
        # ``--line-porcelain`` repeats headers on every line which makes the
        # parser robust to out-of-order line emission from --incremental.
        return repo.git.blame("--line-porcelain", *ignore_revs_args, "HEAD", "--", file_path)
    except Exception as exc:
        if not ignore_revs_args:
            logger.debug("blame_index_failed", path=file_path, error=str(exc))
            return None
        try:
            return repo.git.blame("--line-porcelain", "HEAD", "--", file_path)
        except Exception as retry_exc:
            logger.debug("blame_index_failed", path=file_path, error=str(retry_exc))
            return None


def blame_ignore_revs_file(repo_path: Path | None) -> Path | None:
    """The ``.git-blame-ignore-revs`` file at *repo_path*, when there is one."""
    if repo_path is None:
        return None
    ignore_file = repo_path / _BLAME_IGNORE_REVS_FILENAME
    return ignore_file if ignore_file.is_file() else None


def _blame_ignore_revs_args(repo: Any, repo_path: Path | None) -> list[str]:
    """``["--ignore-revs-file", path]`` when a ``.git-blame-ignore-revs`` file
    exists at the repo root and nothing already configures one, else ``[]``.

    A repo whose ``blame.ignoreRevsFile`` is already set in git config applies
    it automatically on every blame call; adding our own flag on top of that
    would be redundant, not wrong, but checking first avoids the extra
    subprocess work being pointless.
    """
    ignore_file = blame_ignore_revs_file(repo_path)
    if ignore_file is None:
        return []
    try:
        configured = repo.git.config("--get", "blame.ignoreRevsFile")
    except Exception:
        configured = ""
    if configured.strip():
        return []
    return ["--ignore-revs-file", str(ignore_file)]


def distinct_commits_in_range(idx: BlameIndex, start_line: int, end_line: int) -> set[str]:
    """Set of commit shas touching ``[start_line, end_line]`` (inclusive)."""
    if not idx.lines or start_line > end_line:
        return set()
    out: set[str] = set()
    for ln in range(start_line, end_line + 1):
        entry = idx.lines.get(ln)
        if entry is not None:
            out.add(entry[0])
    return out


def recent_distinct_commits_in_range(
    idx: BlameIndex, start_line: int, end_line: int, *, limit: int
) -> list[str]:
    """The *limit* most recent distinct shas touching the range, newest first.

    Recency is the blame author time; ties break on the sha so the cut is
    deterministic. Empty when the range has no blame coverage.
    """
    if not idx.lines or start_line > end_line or limit <= 0:
        return []
    times: dict[str, int] = {}
    for ln in range(start_line, end_line + 1):
        entry = idx.lines.get(ln)
        if entry is not None:
            times[entry[0]] = max(entry[1], times.get(entry[0], 0))
    return sorted(times, key=lambda sha: (-times[sha], sha))[:limit]


def median_author_time_in_range(idx: BlameIndex, start_line: int, end_line: int) -> int | None:
    """Median ``author_time`` (unix seconds) over the given line range.

    Returns ``None`` when no blame entries cover the range.
    """
    if not idx.lines or start_line > end_line:
        return None
    times = [
        idx.lines[ln][1]
        for ln in range(start_line, end_line + 1)
        if ln in idx.lines and idx.lines[ln][1] > 0
    ]
    if not times:
        return None
    times.sort()
    n = len(times)
    mid = n // 2
    if n % 2:
        return times[mid]
    return (times[mid - 1] + times[mid]) // 2


def recent_commits_in_range(
    idx: BlameIndex,
    start_line: int,
    end_line: int,
    *,
    since_unix_ts: int,
) -> set[str]:
    """Distinct shas touching the range whose ``author_time >= since_unix_ts``."""
    if not idx.lines or start_line > end_line:
        return set()
    out: set[str] = set()
    for ln in range(start_line, end_line + 1):
        entry = idx.lines.get(ln)
        if entry is None:
            continue
        sha, ts = entry
        if ts >= since_unix_ts:
            out.add(sha)
    return out
