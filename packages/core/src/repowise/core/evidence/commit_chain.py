"""The files each commit of an index's first-parent history changed, for a host with no checkout.

A run's code is checked against the indexed commit by asking git which files
differ between the two (``evidence.add``): a frame in a changed file joins
nothing. A host that keeps the index but not the clone (hosted Repowise) has
no git to ask. :func:`read_commit_chain` records, where the clone is (the
indexer), the indexed commit's first-parent history with the files each of
those commits changed against its first parent; :meth:`CommitChain.paths_between`
answers the same question from that record, with no checkout.

For two commits on one first-parent chain, every file whose text differs
between them was changed by some commit between them on that chain, so the
union of those commits' files holds every file ``git diff --name-only`` would
name (and may name more: a file changed and changed back). It never names
fewer, so a frame that joins through the record would join through git. A
commit off the chain (a branch never merged as the first parent, a commit
newer than the index) is unknown, as is any commit past the record's end, and
the caller reads it as a commit git cannot read here.

Bounded: at most *max_commits* commits and *max_paths* file names in all. The
record ends at the first commit whose files do not fit or do not decode, and
that commit's own files are never needed (a sample at the record's last commit
is compared through the commits after it).
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from repowise.core.git_sha import is_full_sha

__all__ = [
    "COMMIT_CHAIN_VERSION",
    "CommitChain",
    "read_commit_chain",
]

#: The record's shape; a reader refuses any other.
COMMIT_CHAIN_VERSION = 1
#: Commits recorded back from the indexed one.
MAX_COMMITS = 1000
#: File names recorded over every commit, counted once per commit that changed them.
MAX_PATHS = 100_000
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


@dataclass(frozen=True)
class CommitChain:
    """The first-parent history of :attr:`head`, newest first.

    ``changes[i]`` is the files ``commits[i]`` changed against its first
    parent, for every commit but the last (whose own files no comparison
    reads).
    """

    commits: tuple[str, ...]
    changes: tuple[frozenset[str], ...]

    def __post_init__(self) -> None:
        if not self.commits or len(self.changes) != len(self.commits) - 1:
            raise ValueError("a commit chain needs its commits and one file set fewer")
        if len(set(self.commits)) != len(self.commits) or not all(map(is_full_sha, self.commits)):
            raise ValueError("a commit chain holds distinct full commit ids")

    @property
    def head(self) -> str:
        """The indexed commit the chain was read back from."""
        return self.commits[0]

    def paths_between(self, base: str, commit: str) -> frozenset[str] | None:
        """The files that may differ between *base* and *commit*, or None when
        either is not on the chain (the caller reads it as unreadable)."""
        at = {sha: i for i, sha in enumerate(self.commits)}
        if base not in at or commit not in at:
            return None
        lo, hi = sorted((at[base], at[commit]))
        return frozenset().union(*self.changes[lo:hi])

    def to_json(self) -> dict[str, Any]:
        """The record as JSON-ready data, each file name written once."""
        names = sorted(frozenset().union(*self.changes))
        index = {name: i for i, name in enumerate(names)}
        return {
            "version": COMMIT_CHAIN_VERSION,
            "commits": list(self.commits),
            "paths": names,
            "changes": [sorted(index[p] for p in files) for files in self.changes],
        }

    @classmethod
    def from_json(cls, data: Any) -> CommitChain:
        """The record :meth:`to_json` wrote. Raises ValueError for any other shape."""
        version = data.get("version") if isinstance(data, Mapping) else None
        if type(version) is not int or version != COMMIT_CHAIN_VERSION:
            raise ValueError("not a commit chain record of a version this engine reads")
        commits, names, changes = data.get("commits"), data.get("paths"), data.get("changes")
        if not (_list_of(commits, str) and _list_of(names, str) and _list_of(changes, list)):
            raise ValueError("a commit chain record holds lists of commits, paths and changes")
        if len(commits) > MAX_COMMITS or sum(map(len, changes)) > MAX_PATHS:
            raise ValueError("a commit chain record is larger than any the indexer writes")
        if not all(map(_path_name, names)):
            raise ValueError("a commit chain record names a file no index holds")
        files: list[frozenset[str]] = []
        for entry in changes:
            if not all(type(i) is int and 0 <= i < len(names) for i in entry):
                raise ValueError("a commit chain change names a path the record does not hold")
            files.append(frozenset(names[i] for i in entry))
        return cls(tuple(commits), tuple(files))


def _list_of(value: Any, kind: type) -> bool:
    return isinstance(value, list) and all(isinstance(v, kind) for v in value)


def read_commit_chain(
    root: Path,
    head: str,
    *,
    max_commits: int = MAX_COMMITS,
    max_paths: int = MAX_PATHS,
) -> CommitChain | None:
    """The first-parent history of *head* in the clone at *root*, or None when
    git cannot read it (no such commit, a git too old for
    ``--diff-merges=first-parent``). File names are relative to *root* and only
    those under it are recorded, as ``git diff --relative`` names them for an
    index of a subdirectory of the repository."""
    from repowise.core.analysis.git_cli import run_git

    if not is_full_sha(head) or max_commits < 1:
        return None
    try:
        proc = run_git(
            [
                "log",
                "--first-parent",
                "--diff-merges=first-parent",
                "--name-only",
                "--no-renames",
                "--relative",
                "-z",
                "--format=%x00%x00%H",
                f"--max-count={max_commits}",
                head,
                "--",
            ],
            root,
            text=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    records = _records(proc.stdout)
    if records is None or not records or records[0][0] != head:
        return None
    return _bounded(records, max_paths)


def _records(out: bytes) -> list[tuple[str, list[bytes]]] | None:
    """``(commit, files)`` per commit of ``git log -z --format=%x00%x00%H --name-only``.

    Git writes each commit as two empty fields, its id, then its file names,
    the first after a newline. A file name is never empty, so exactly two
    empty fields start a commit. None when the output is not of that shape.
    """
    records: list[tuple[str, list[bytes]]] = []
    empty = 0
    for field in out.split(b"\0"):
        if not field:
            empty += 1
            continue
        if empty == 2:
            sha = field.decode("ascii", errors="replace")
            if not is_full_sha(sha):
                return None
            records.append((sha, []))
        elif empty or not records:
            return None
        else:
            names = records[-1][1]
            if not names:
                if not field.startswith(b"\n") or field == b"\n":
                    return None
                field = field[1:]
            names.append(field)
        empty = 0
    return records if empty <= 1 else None


def _path_name(name: str) -> bool:
    """A file name as the index spells one: not empty, no control character
    (git keeps a carriage return the index's reads may not)."""
    return bool(name) and not _CONTROL.search(name)


def _bounded(records: Sequence[tuple[str, list[bytes]]], max_paths: int) -> CommitChain:
    """The chain over *records*, ending at the first commit whose files do not
    fit in *max_paths*, or do not decode as UTF-8 to plain names (that commit kept as the last,
    since its own files are never read)."""
    commits: list[str] = []
    changes: list[frozenset[str]] = []
    total = 0
    for sha, names in records:
        commits.append(sha)
        try:
            files = frozenset(n.decode("utf-8") for n in names)
        except UnicodeDecodeError:
            break
        if not all(map(_path_name, files)):
            break
        total += len(files)
        if total > max_paths:
            break
        changes.append(files)
    return CommitChain(tuple(commits), tuple(changes[: len(commits) - 1]))
