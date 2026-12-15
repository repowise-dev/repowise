"""Where the bytes of a revision come from.

The comparison engine depends only on :class:`RevisionSource`, so a hosted
GitHub or artifact adapter can be added without touching matching or
attribution. The local adapter reads Git object content directly and never
checks out, resets, or writes to the caller's tree.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Protocol

from ...pytest_roots import PYTEST_CONFIG_NAMES, PytestRoots, read_pytest_roots
from ..changed_lines import FileDiff, is_shallow_root, parse_unified_diff, untracked_diffs
from ..git_cat_file import cat_file_batch
from ..git_cli import path_filter, run_git, split_revspec, untracked_paths

GIT_TIMEOUT_SECONDS = 120

#: Git's rename similarity threshold, as a percentage.
_RENAME_SIMILARITY = 50

#: The empty tree, for diffing a root commit that has no parent.
_EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


@dataclass(frozen=True, slots=True)
class FileChange:
    """One path's transition across the change."""

    head_path: str | None
    base_path: str | None
    status: str  # added | modified | deleted | renamed
    diff: FileDiff | None = None
    # Why there is no parsed diff, when the provider knows. ``None`` means it
    # did not say, and :attr:`diff_reliability` infers from ``diff`` instead.
    # A provider that serves truncated patches (a size-capped API page) or
    # binary blobs sets this so a consumer can tell "no lines changed" apart
    # from "the line-level view of this change was never available".
    diff_status: str | None = None  # parsed | unavailable | truncated | binary

    @property
    def is_new(self) -> bool:
        return self.status == "added"

    @property
    def is_rename(self) -> bool:
        return self.status == "renamed"

    @property
    def is_deleted(self) -> bool:
        return self.status == "deleted"

    @property
    def path(self) -> str:
        """The one path that names this change.

        The head side where there is one, falling back to the base side for a
        deletion. Every change has exactly one of these, which is what keyed
        collections and per-file evidence lanes need.
        """
        path = self.head_path or self.base_path
        if not path:  # pragma: no cover - a change with neither side is malformed
            raise ValueError("FileChange has neither a head_path nor a base_path")
        return path

    @property
    def diff_reliability(self) -> str:
        """``parsed`` | ``unavailable`` | ``truncated`` | ``binary``.

        An explicit *diff_status* wins; otherwise the presence of a parsed diff
        is the answer. A deletion legitimately has no new-side lines, so an
        empty :attr:`added_lines` is never on its own evidence of an unreliable
        diff -- read this instead.
        """
        if self.diff_status:
            return self.diff_status
        return "parsed" if self.diff is not None else "unavailable"

    @property
    def diff_reliable(self) -> bool:
        return self.diff_reliability == "parsed"

    @property
    def added_lines(self) -> set[int]:
        return self.diff.new_lines if self.diff else set()


@dataclass(slots=True)
class RevisionPair:
    """The two sides of a change and the paths that differ between them."""

    base_ref: str
    head_ref: str
    base_sha: str
    head_sha: str
    working_tree: bool
    changes: list[FileChange] = field(default_factory=list)

    @property
    def head_paths(self) -> list[str]:
        return [c.head_path for c in self.changes if c.head_path]

    def rename_map(self) -> dict[str, str]:
        """``{base_path: head_path}`` for renamed files."""
        return {
            c.base_path: c.head_path
            for c in self.changes
            if c.is_rename and c.base_path and c.head_path
        }


class RevisionSource(Protocol):
    """Reads revision content and change shape without mutating a checkout."""

    def resolve(self, revspec: str | None) -> RevisionPair:
        """Identify both sides and the paths that differ."""
        ...

    def read(self, sha: str, paths: list[str]) -> dict[str, bytes]:
        """Bulk-read *paths* as they exist at *sha*. Missing paths are absent."""
        ...

    def read_working_tree(self, paths: list[str]) -> dict[str, bytes]:
        """Bulk-read *paths* from the uncommitted tree."""
        ...

    def config_paths(
        self,
        sha: str | None = None,
        *,
        working_tree: bool = False,
        names: frozenset[str] = PYTEST_CONFIG_NAMES,
    ) -> list[str]:
        """Collect paths of configuration files matching *names* at *sha* or in the working tree."""
        ...


def _git(args: list[str], repo_path: str, *, check: bool = True) -> str:
    proc = run_git(["-C", repo_path, *args], timeout=GIT_TIMEOUT_SECONDS)
    if check and proc.returncode != 0:
        raise ValueError((proc.stderr or "").strip() or f"git {args[0]} failed")
    return proc.stdout


def _status_word(code: str) -> str:
    return {"A": "added", "D": "deleted", "R": "renamed", "M": "modified"}.get(code[:1], "modified")


class GitRevisionSource:
    """Local adapter over a Git checkout."""

    def __init__(self, repo_path: str, *, hunks: bool = True) -> None:
        self.repo_path = repo_path
        # False for callers that read only which paths changed, not the lines.
        self.hunks = hunks

    # -- resolution ---------------------------------------------------------

    def resolve(self, revspec: str | None) -> RevisionPair:
        if not revspec:
            return self._resolve_working_tree()
        if (parts := split_revspec(revspec)) is not None:
            return self._resolve_range(*parts)
        return self._resolve_commit(revspec)

    def commit_sha(self, ref: str) -> str:
        out = _git(
            ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            self.repo_path,
            check=False,
        ).strip()
        if not out:
            raise ValueError(f"Could not resolve {ref!r} to a commit.")
        return out

    def _resolve_working_tree(self) -> RevisionPair:
        head = self.commit_sha("HEAD")
        # Untracked files are part of the uncommitted change, as change risk
        # and the changed lines count them.
        if self.hunks:
            untracked = untracked_diffs(self.repo_path)
        else:
            untracked = dict.fromkeys(untracked_paths(self.repo_path))
        return RevisionPair(
            "HEAD",
            "WORKTREE",
            head,
            "",
            True,
            self._changes(["diff", f"-M{_RENAME_SIMILARITY}%", "HEAD"])
            + [
                FileChange(head_path=path, base_path=None, status="added", diff=diff)
                for path, diff in untracked.items()
            ],
        )

    def _resolve_commit(self, ref: str) -> RevisionPair:
        head = self.commit_sha(ref)
        parent = _git(
            ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}^"],
            self.repo_path,
            check=False,
        ).strip()
        if not parent and is_shallow_root(self.repo_path, ref):
            # A shallow boundary's parents are cut off, not absent; the empty
            # tree would make every line of the snapshot read as changed.
            raise ValueError(f"{ref!r} has no parent in this shallow clone; fetch more history")
        base = parent or _EMPTY_TREE
        return RevisionPair(
            f"{ref}^" if parent else _EMPTY_TREE,
            ref,
            base,
            head,
            False,
            self._changes(["diff", f"-M{_RENAME_SIMILARITY}%", base, head]),
        )

    def _resolve_range(self, base: str, sep: str, head: str) -> RevisionPair:
        base_sha = self.commit_sha(base)
        head_sha = self.commit_sha(head)
        if sep == "...":
            # Same meaning as change risk and changed lines: no merge-base (a
            # shallow clone) is an error, not a silent two-dot diff.
            base_sha = _git(["merge-base", base, head], self.repo_path, check=False).strip()
            if not base_sha:
                raise ValueError(f"No merge-base between {base!r} and {head!r}.")
        return RevisionPair(
            base,
            head,
            base_sha,
            head_sha,
            False,
            self._changes(["diff", f"-M{_RENAME_SIMILARITY}%", base_sha, head_sha]),
        )

    # -- change shape -------------------------------------------------------

    def _changes(self, diff_args: list[str]) -> list[FileChange]:
        name_status = _git([*diff_args, "--name-status", "-z"], self.repo_path)
        diffs = (
            parse_unified_diff(_git([*diff_args, "--unified=0", "--format="], self.repo_path))
            if self.hunks
            else {}
        )
        changes: list[FileChange] = []
        for code, base_path, head_path in _iter_name_status(name_status):
            status = _status_word(code)
            key = head_path or base_path
            changes.append(
                FileChange(
                    head_path=None if status == "deleted" else head_path,
                    base_path=None if status == "added" else base_path,
                    status=status,
                    diff=diffs.get(key) if key else None,
                )
            )
        return changes

    # -- content ------------------------------------------------------------

    def read(self, sha: str, paths: list[str]) -> dict[str, bytes]:
        """Read every path at *sha* in one ``git cat-file --batch`` pass."""
        if not paths:
            return {}
        return _cat_file_batch(self.repo_path, sha, paths)

    def read_working_tree(self, paths: list[str]) -> dict[str, bytes]:
        root = Path(self.repo_path)
        out: dict[str, bytes] = {}
        for path in paths:
            try:
                out[path] = (root / path).read_bytes()
            except OSError:
                continue
        return out

    def config_paths(
        self,
        sha: str | None = None,
        *,
        working_tree: bool = False,
        names: frozenset[str] = PYTEST_CONFIG_NAMES,
    ) -> list[str]:
        if working_tree:
            out = _git(
                ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                self.repo_path,
                check=False,
            )
            return sorted(p for p in out.split("\0") if p and PurePosixPath(p).name in names)
        if sha:
            out = _git(
                ["ls-tree", "-r", "-z", "--name-only", f"{sha}^{{tree}}"],
                self.repo_path,
                check=False,
            )
            return sorted(p for p in out.split("\0") if p and PurePosixPath(p).name in names)
        return []


def pytest_roots_at(repo_path: str, revision: str | None = None) -> PytestRoots:
    """Read pytest config files from one revision or the working tree."""
    source = GitRevisionSource(repo_path, hunks=False)
    paths = source.config_paths(revision, working_tree=revision is None)
    texts = source.read_working_tree(paths) if revision is None else source.read(revision, paths)
    return read_pytest_roots(
        (path, data.decode("utf-8", errors="replace")) for path, data in texts.items()
    )


class MappingRevisionSource:
    """A :class:`RevisionSource` over content the caller already holds.

    The comparison engine is synchronous and reads bytes in bulk, which suits a
    checkout and not a caller that has to fetch them. Such a caller collects the
    content first and hands it here; this source only serves what it was given
    and does no IO, so comparison, matching, and attribution stay unchanged.

    *base* and *head* map repository-relative path to bytes. A path absent from
    its side did not exist there -- the same thing :meth:`GitRevisionSource.read`
    reports by omitting it. So a deletion is a path in *base* and not in *head*;
    ``b""`` means the file existed and was empty, and the two are not the same.

    ``pair.working_tree`` decides what :meth:`read_working_tree` means: an
    uncommitted head side answers from its blobs, a commit has none and raises.
    """

    def __init__(
        self,
        pair: RevisionPair,
        base: dict[str, bytes],
        head: dict[str, bytes],
    ) -> None:
        self.pair = pair
        self._base = base
        self._head = head

    def resolve(self, revspec: str | None) -> RevisionPair:
        """Return the supplied pair.

        Nothing is derived here, so a *revspec* naming a different pair raises
        rather than silently answering a question nobody asked.
        """
        if revspec is not None and revspec not in self._spellings():
            raise ValueError(
                f"{revspec!r} does not name this revision pair "
                f"({self.pair.base_ref}..{self.pair.head_ref}); "
                "a supplied source cannot resolve a different revision."
            )
        return self.pair

    def _spellings(self) -> set[str]:
        base, head = self.pair.base_ref, self.pair.head_ref
        return {head, f"{base}..{head}", f"{base}...{head}"}

    def read(self, sha: str, paths: list[str]) -> dict[str, bytes]:
        """Serve *paths* from whichever supplied side *sha* names."""
        if not paths:
            return {}
        if sha == self.pair.base_sha:
            side = self._base
        elif sha == self.pair.head_sha:
            side = self._head
        else:
            raise ValueError(
                f"{sha!r} is neither side of this revision pair "
                f"({self.pair.base_sha!r}, {self.pair.head_sha!r})."
            )
        return {path: side[path] for path in paths if path in side}

    def read_working_tree(self, paths: list[str]) -> dict[str, bytes]:
        if not self.pair.working_tree:
            raise ValueError(
                "This revision pair compares two commits; it has no working tree to read."
            )
        return {path: self._head[path] for path in paths if path in self._head}

    def config_paths(
        self,
        sha: str | None = None,
        *,
        working_tree: bool = False,
        names: frozenset[str] = PYTEST_CONFIG_NAMES,
    ) -> list[str]:
        if working_tree or (sha is not None and sha == self.pair.head_sha):
            return sorted(p for p in self._head if PurePosixPath(p).name in names)
        if sha is not None and sha == self.pair.base_sha:
            return sorted(p for p in self._base if PurePosixPath(p).name in names)
        return []


def filter_changes(
    changes: list[FileChange],
    *,
    extensions: tuple[str, ...] = (),
    exclude_patterns: tuple[str, ...] = (),
    include_paths: tuple[str, ...] = (),
) -> list[FileChange]:
    """Drop the changes a caller's extension, inclusion and exclusion filters exclude.

    One implementation, because a change the health comparison counted and one
    the change manifest counted have to be the same change; two copies of this
    rule drift the moment either grows a case.
    """
    counts = path_filter(extensions, exclude_patterns, include_paths)
    # A deletion has no head path, so it is matched on the path it had.
    return [c for c in changes if (path := c.head_path or c.base_path) and counts(path)]


def _iter_name_status(raw: str) -> Iterator[tuple[str, str, str]]:
    """Yield ``(code, base_path, head_path)`` from ``--name-status -z`` output."""
    fields = [f for f in raw.split("\0") if f != ""]
    i = 0
    while i < len(fields):
        code = fields[i]
        if code.startswith("R") and i + 2 < len(fields):
            yield code, fields[i + 1], fields[i + 2]
            i += 3
        elif i + 1 < len(fields):
            yield code, fields[i + 1], fields[i + 1]
            i += 2
        else:
            break


def _cat_file_batch(repo_path: str, sha: str, paths: list[str]) -> dict[str, bytes]:
    """One batch read; an object missing at *sha* is omitted rather than raising."""
    read = read_blobs(repo_path, [(sha, path) for path in paths])
    return {path: blob for (_, path), blob in (read or {}).items()}


def read_blobs(repo_path: str, specs: list[tuple[str, str]]) -> dict[tuple[str, str], bytes] | None:
    """``{(rev, path): bytes}`` over one ``git cat-file --batch``; ``None`` if git failed.

    An object missing at its revision, or one that is not a file (a submodule),
    is omitted instead of raising.
    """
    req_specs = [f"{rev}:{path}" for rev, path in specs]
    read = cat_file_batch(repo_path, req_specs, on_missing="omit", timeout=GIT_TIMEOUT_SECONDS)
    if read is None:
        return None
    return {spec: blob for spec, (_, blob) in zip(specs, read, strict=True) if blob is not None}
