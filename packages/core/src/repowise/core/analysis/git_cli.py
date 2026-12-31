"""The git helpers every change reader shares: split a revspec, run git, filter
changed paths, list the untracked files and the managed files only repowise edited.

A leaf (only the owned-path list beside it), so a caller that only needs the
diff shape (changed lines, the drift gate's scope) does not load change risk's
baseline and, through it, GitPython.
"""

from __future__ import annotations

import contextlib
import contextvars
import functools
import os
import subprocess
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import TypeVar

import pathspec

from ..owned_paths import MANAGED_FILES, OWNED_PATTERNS, only_repowise_differs

# Generous ceiling: even a 200-commit numstat walk finishes in seconds. The
# point is that a stuck git (lock contention, network filesystem) must fail
# loud instead of hanging the caller's thread forever.
GIT_TIMEOUT_SECONDS = 60

#: How every reader starts git: by default it writes a path with a non-ASCII
#: character quoted and octal-escaped (``"caf\303\251.py"``), which matches no
#: file, suffix or filter.
GIT = ("git", "-c", "core.quotepath=off")


def split_revspec(revspec: str) -> tuple[str, str, str] | None:
    """Split ``base..head`` / ``base...head`` into ``(base, sep, head)``.

    ``None`` for a single revision. An empty side means ``HEAD``, as in git. Three dots
    keep their git meaning (diff from the merge-base), so every reader of a
    range measures the same change.
    """
    sep = "..." if "..." in revspec else ".." if ".." in revspec else None
    if sep is None:
        return None
    base, _, head = revspec.partition(sep)
    return base or "HEAD", sep, head or "HEAD"


def path_filter(
    extensions: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    include_paths: tuple[str, ...] = (),
) -> Callable[[str], bool]:
    """Whether a changed path counts under a caller's suffix, include and exclude filters.

    One rule for every reader of a change (the score, its baseline, the changed
    lines, the health delta), so they agree on which files the change touches.
    Patterns are gitignore-style; an empty filter keeps everything.
    """
    exts = tuple(e if e.startswith(".") else f".{e}" for e in extensions)
    drop = (
        pathspec.PathSpec.from_lines("gitwildmatch", exclude_patterns) if exclude_patterns else None
    )
    keep = pathspec.PathSpec.from_lines("gitwildmatch", include_paths) if include_paths else None

    def counts(path: str) -> bool:
        if exts and not path.endswith(exts):
            return False
        if keep is not None and not keep.match_file(path):
            return False
        return drop is None or not drop.match_file(path)

    return counts


def run_git(
    args: Sequence[str],
    cwd: str | Path | None = None,
    *,
    text: bool = True,
    input: str | bytes | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = GIT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    """One ``git`` call with output captured and the exit code left to the caller.

    ``text`` decodes as utf-8 with replacement (git writes utf-8; the locale
    codec fails on Windows); ``text=False`` returns bytes. stdin is DEVNULL
    unless *input* is given: on MCP stdio transport a child that inherits the
    JSON-RPC pipe can wedge the session. Spawn errors and timeouts propagate.
    """
    reads = _SHARED_READS.get() if input is None and env is None else None
    key = _read_key(args, cwd, text) if reads is not None else None
    if reads is not None and key in reads:
        return reads[key]
    decode = {"text": True, "encoding": "utf-8", "errors": "replace"} if text else {}
    proc = subprocess.run(
        [*GIT, *args],
        cwd=cwd,
        input=input,
        stdin=None if input is not None else subprocess.DEVNULL,
        capture_output=True,
        env=env,
        timeout=timeout,
        check=False,
        **decode,
    )
    # A failed read may be a transient lock; the next asker runs it again.
    if reads is not None and key is not None and proc.returncode == 0:
        reads[key] = proc
    return proc


#: Answers of the read-only git commands run inside :func:`shared_git_reads`.
_SHARED_READS: contextvars.ContextVar[dict[tuple, subprocess.CompletedProcess] | None] = (
    contextvars.ContextVar("repowise_shared_git_reads", default=None)
)

#: Subcommands that only read. ``config`` reads too, but only as ``config <key>``
#: or with ``--get``; see :func:`_read_key`.
_READ_COMMANDS = frozenset(
    {
        "cat-file",
        "diff",
        "for-each-ref",
        "log",
        "ls-files",
        "merge-base",
        "rev-list",
        "rev-parse",
        "show",
        "status",
        "symbolic-ref",
    }
)


def _read_key(args: Sequence[str], cwd: str | Path | None, text: bool) -> tuple | None:
    """The memo key of a read-only git call, ``None`` for anything else.

    ``-C <dir>`` is folded into the directory, so the same read spelled either
    way is one entry.
    """
    rest = list(args)
    where = str(cwd or "")
    if rest[:1] == ["-C"] and len(rest) > 1:
        where = str(Path(where, rest[1]))
        rest = rest[2:]
    if not _reads_only(rest):
        return None
    # git's own toplevel (C:/a/b) and a caller's path (C:\a\b) name one directory.
    return (_same_dir(where), tuple(rest), text)


def _reads_only(rest: list[str]) -> bool:
    """Whether git *rest* (the subcommand and its arguments) only reads."""
    if rest[:1] == ["config"]:
        return "--get" in rest or len(rest) == 2
    return bool(rest) and rest[0] in _READ_COMMANDS


@functools.lru_cache(maxsize=64)
def _same_dir(path: str) -> str:
    return os.path.normcase(os.path.realpath(path)) if path else ""


@contextlib.contextmanager
def shared_git_reads() -> Iterator[None]:
    """Run each identical read-only git command once inside the block.

    One review of a change asks git the same questions from several readers
    (the score, the changed lines, the health delta, the test selection): is
    the tree dirty, which files are untracked, what is the diff against
    ``HEAD``. Inside this block the first answer is reused, so the readers also
    agree with each other. Threads and tasks started inside it share the same
    answers (``asyncio.to_thread`` and task creation copy the context).

    Ceiling: answers are kept for the whole block, so an edit made while it
    runs is not seen by a later read in it. Use it around one review, never
    around work that writes and then reads back.
    """
    token = _SHARED_READS.set({})
    try:
        yield
    finally:
        _SHARED_READS.reset(token)


#: Calendar days between writing and landing past which a date names both
#: (one day absorbs a timezone apart).
AUTHORED_GAP_DAYS = 1


def landed_apart(landed: str, authored: str | None) -> bool:
    """Whether *authored* (ISO) falls more than :data:`AUTHORED_GAP_DAYS` from *landed*."""
    if not authored:
        return False
    gap = date.fromisoformat(landed[:10]) - date.fromisoformat(authored[:10])
    return abs(gap.days) > AUTHORED_GAP_DAYS


def landing_date(
    repo_path: str, sha: str, committed: str, timeout: float, head: str = "HEAD"
) -> str | None:
    """When the change holding *sha* reached *head*'s branch, as git's ISO
    committer date; ``None`` when git cannot tell.

    That is the committer date of the oldest first-parent commit descending
    from *sha*: the merge that brought its branch in, or *sha* itself (its
    committer date *committed*) when it is *head* or sits on the first-parent
    line (a squash, rebase or direct commit, whose committer date is when it
    was applied). Ceiling: a fast-forward of an unrebased branch leaves no
    record of when it happened in the history, so it keeps the commit's own
    committer date; only the reflog of the machine that ran it knows more.
    """
    try:
        proc = run_git(
            ["log", "--first-parent", "--ancestry-path", "--format=%H %P%x09%cI", f"{sha}..{head}"],
            repo_path,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    lines = [ln for ln in proc.stdout.splitlines() if "\t" in ln]
    if not lines:
        return committed  # *sha* is *head*
    ids, when = lines[-1].split("\t", 1)
    return committed if ids.split()[1:2] == [sha] else when.strip()


def _git(args: list[str], cwd: str, *, check: bool = True) -> str:
    # check=True so a bad revspec raises instead of yielding empty stdout,
    # which used to score as a zero-feature "low risk" change.
    proc = run_git(args, cwd)
    if check and proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, proc.args, output=proc.stdout, stderr=proc.stderr
        )
    return proc.stdout


_V = TypeVar("_V")


def checkout_relative(repo_path: str, by_path: Mapping[str, _V]) -> dict[str, _V]:
    """*by_path*, keyed by git's top-level paths, re-keyed relative to *repo_path*.

    The index names files from the checkout it was built in, which can sit
    below the git top level. A path outside that checkout keeps a ``../`` form
    no index path has, so a reader that must not miss a change still sees one
    it cannot place. Raises as :func:`_git` does when *repo_path* is not in a
    repository.
    """
    prefix = _git(["rev-parse", "--show-prefix"], repo_path).strip()
    if not prefix:
        return dict(by_path)
    up = "../" * prefix.count("/")
    return {p[len(prefix) :] if p.startswith(prefix) else up + p: v for p, v in by_path.items()}


def untracked_paths(
    repo_path: str,
    exclude_patterns: tuple[str, ...] = (),
    *,
    pathspecs: Sequence[str] = (":/",),
) -> list[str]:
    """Untracked, not-ignored files, root-relative like ``git diff``'s paths.

    The one source of untracked files for every working-tree reader (the score,
    the changed lines, the health delta), so they agree on the file set. Paths
    repowise writes whole are left out here, before anything reads them: an
    unignored index directory holds thousands of files. *exclude_patterns*
    (gitignore-style) drops a caller's excluded paths at the same point.
    *pathspecs* narrows the listing (the whole repo by default).
    """
    listing = _git(
        ["ls-files", "--others", "--exclude-standard", "-z", "--full-name", "--", *pathspecs],
        repo_path,
        check=False,
    )
    skip = pathspec.PathSpec.from_lines("gitwildmatch", OWNED_PATTERNS + exclude_patterns)
    return [path for path in listing.split("\0") if path and not skip.match_file(path)]


def clean_blobs(repo_path: str, pathspecs: Sequence[str]) -> dict[str, str]:
    """``{path: blob id}`` of the tracked files under *pathspecs* unchanged on disk.

    A content key for a file that is too large to read on every run. Paths are
    relative to *repo_path*. Empty when git cannot answer: the caller then reads the files.
    Left out are links, and files git was told not to compare (``assume-unchanged``,
    ``skip-worktree``).
    """
    try:
        listed = run_git(["ls-files", "-s", "-v", "-z", "--", *pathspecs], repo_path)
        changed = run_git(["diff", "--name-only", "--relative", "-z", "--", *pathspecs], repo_path)
    except (OSError, subprocess.SubprocessError):
        return {}
    if listed.returncode or changed.returncode:
        return {}
    blobs: dict[str, str] = {}
    for record in listed.stdout.split("\0"):
        meta, _, path = record.partition("\t")
        # ``<tag> <mode> <blob> <stage>``; a stage above 0 is an unresolved merge.
        if path and meta.startswith("H 100") and meta.endswith(" 0"):
            blobs[path] = meta.split()[2]
    for path in changed.stdout.split("\0"):
        blobs.pop(path, None)
    return blobs


def blobs_on_disk(repo_path: str) -> dict[str, tuple[str, int]]:
    """``{path: (blob id, size)}`` of the clean tracked files no filter rewrites.

    A file on disk of that very size holds the blob's bytes: git calls a file
    clean when it differs in line endings only, but undoing that takes bytes away.
    A size is only a proof there, so a file with a ``filter`` or a
    ``working-tree-encoding`` is left out.
    """
    blobs = clean_blobs(repo_path, ())
    paths = "\0".join(blobs)
    if not blobs:
        return {}
    try:
        attributes = run_git(
            ["check-attr", "-z", "--stdin", "filter", "working-tree-encoding"],
            repo_path,
            input=paths + "\0",
        )
        sizes = run_git(
            ["cat-file", "--batch-check=%(objectsize)"],
            repo_path,
            input="\n".join(blobs.values()) + "\n",
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    lines = sizes.stdout.splitlines()
    if attributes.returncode or sizes.returncode or len(lines) != len(blobs):
        return {}
    fields = attributes.stdout.split("\0")
    rewritten = {
        path
        for path, value in zip(fields[::3], fields[2::3], strict=False)
        if value != "unspecified"
    }
    return {
        path: (blob, int(size))
        for (path, blob), size in zip(blobs.items(), lines, strict=True)
        if size.isdigit() and path not in rewritten
    }


def generated_worktree_paths(repo_path: str) -> tuple[str, ...]:
    """Root-anchored patterns for managed files whose uncommitted change is repowise's alone.

    A file is compared at ``HEAD`` and on disk with repowise's block or entry
    removed, so a refreshed CLAUDE.md block or a newly written ``.mcp.json``
    drops out while any edit of the user's own text keeps the file in.
    """
    root = _git(["rev-parse", "--show-toplevel"], repo_path, check=False).strip()
    if not root:
        return ()
    # --no-renames: a rename entry carries a second path, which would misparse.
    status = ["status", "--porcelain", "-z", "--no-renames", "--untracked-files=all"]
    listing = _git(
        [*status, "--", *MANAGED_FILES],
        root,
        check=False,
    )
    out: list[str] = []
    for path in sorted({entry[3:] for entry in listing.split("\0") if len(entry) > 3}):
        try:
            new = (Path(root) / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            new = ""
        old = _git(["show", f"HEAD:{path}"], root, check=False)
        if only_repowise_differs(path, old, new):
            out.append(f"/{path}")
    return tuple(out)
