"""Every version of every code file: one ``git log --raw`` over the whole history."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import NamedTuple

from .._constants import _CODE_EXTENSIONS
from ._git import Git, GiveUpError, chunks

#: Commits, versions, deletions and links kept at most, about half a kilobyte each. A
#: longer history is blamed file by file.
_MAX_KEPT = 500_000

_FORMAT = "%x01%H%x02%P%x02%at%x02%aN%x02%aE"
_CODE_SUFFIXES = tuple(ext.encode() for ext in sorted(_CODE_EXTENSIONS))
_NO_FILE = b"000000"
_LOG_OPTIONS = (
    # Settings of the user's that would change what the log prints.
    *("-c", "log.showRoot=true", "-c", "log.showSignature=false"),
    *("log", "--raw", "-z", "--no-abbrev", "--no-color", "--no-notes", "--no-relative"),
    # ``-c`` lists a merge's file only where it differs from every parent:
    # everywhere else blame passes the whole file to the parent that has it.
    *("--no-renames", "-c"),
)


class Commit(NamedTuple):
    sha: str
    time: bytes
    name: bytes
    email: bytes


@dataclass
class Changes:
    """The history's file versions; a commit is its position in :attr:`commits`, newest first."""

    commits: list[Commit] = field(default_factory=list)
    parents: list[tuple[int, ...]] = field(default_factory=list)
    #: ``(path, blob)`` -> the commits that made this version, where no parent had it.
    makers: dict[tuple[bytes, bytes], list[int]] = field(default_factory=dict)
    #: ``(path, commit)`` -> the version each parent had, ``None`` where it had
    #: no such file. Empty when the path was something else before (a link).
    before: dict[tuple[bytes, int], tuple[bytes | None, ...]] = field(default_factory=dict)
    #: commit -> the regular files it deleted: what a file it added may be renamed from.
    deleted: dict[int, list[tuple[bytes, bytes]]] = field(default_factory=dict)
    #: Paths that were a link or a submodule at some point.
    mixed: set[bytes] = field(default_factory=set)


def is_file(mode: bytes) -> bool:
    return mode.startswith(b"100")


def read_changes(git: Git, head: str) -> Changes:
    """The versions behind *head*. Raises :class:`GiveUpError` on anything unexpected."""
    reader = _Reader()
    with git.open(*_LOG_OPTIONS, f"--format={_FORMAT}", head, "--") as log:
        for chunk in chunks(log, b"\0"):
            reader.feed(chunk)
    return reader.finish()


class _Reader:
    def __init__(self) -> None:
        self.out = Changes()
        self._parent_shas: list[list[bytes]] = []
        self._row: list[bytes] | None = None  # a raw row whose path comes next
        self._adds = False  # whether the commit at hand adds a code file
        self._deletions = 0
        # One object per path and blob: each is named by several rows.
        self._same: dict[bytes, bytes] = {}

    def feed(self, chunk: bytes) -> None:
        for token in chunk.split(b"\0")[:-1]:
            if self._row is not None:
                row, self._row = self._row, None
                self._file(row, token)
                continue
            token = token.lstrip(b"\n")
            if token.startswith(b"\x01"):
                self._commit(token[1:].split(b"\x02"))
            elif token.startswith(b":"):
                self._row = token.split(b" ")
            elif token:
                raise GiveUpError("unexpected log output")
        out = self.out
        pending = len(out.deleted.get(len(out.commits) - 1, ()))
        kept = len(out.commits) + len(out.before) + len(out.mixed)
        if kept + self._deletions + pending > _MAX_KEPT:
            raise GiveUpError("too long a history")

    def finish(self) -> Changes:
        self._end_commit()
        out = self.out
        position = {commit.sha.encode(): i for i, commit in enumerate(out.commits)}
        try:
            out.parents = [tuple(position[p] for p in shas) for shas in self._parent_shas]
        except KeyError as exc:
            raise GiveUpError("a parent commit is missing") from exc
        if self._row is not None or not out.commits:
            raise GiveUpError("the log ended early")
        return out

    def _commit(self, fields: list[bytes]) -> None:
        if len(fields) != 5:
            raise GiveUpError("unexpected log output")
        self._end_commit()
        sha, parents, time, name, email = fields
        self.out.commits.append(Commit(sha.decode("ascii"), time, name, email))
        self._parent_shas.append(parents.split())

    def _end_commit(self) -> None:
        """Forget what the last commit deleted when it added no file that could be a rename."""
        last = len(self.out.commits) - 1
        if self._adds:
            self._deletions += len(self.out.deleted.get(last, ()))
        else:
            self.out.deleted.pop(last, None)
        self._adds = False

    def _file(self, row: list[bytes], path: bytes) -> None:
        """File one raw row: ``:modes... blobs... status``, one mode and blob per parent and one after."""
        parents = len(row[0]) - len(row[0].lstrip(b":"))
        if len(row) != 2 * parents + 3 or not self.out.commits:
            raise GiveUpError("unexpected log output")
        row[0] = row[0][parents:]
        modes, blobs = row[: parents + 1], row[parents + 1 : -1]
        commit = len(self.out.commits) - 1
        if not all(is_file(mode) or mode == _NO_FILE for mode in modes):
            self.out.mixed.add(path)
        if parents == 1 and row[-1] == b"D":
            if is_file(modes[0]):
                self.out.deleted.setdefault(commit, []).append((path, blobs[0]))
            return
        if is_file(modes[-1]) and path.lower().endswith(_CODE_SUFFIXES):
            self._version(path, modes, blobs, new_kind=row[-1] == b"T")

    def _version(
        self, path: bytes, modes: list[bytes], blobs: list[bytes], *, new_kind: bool
    ) -> None:
        """File a version of a code file, with the ones its commit's parents had."""
        commit = len(self.out.commits) - 1
        before = tuple(b if is_file(m) else None for m, b in zip(modes, blobs[:-1], strict=False))
        if blobs[-1] in before:
            return  # only the mode changed
        # Only now, so that files nobody asks for leave nothing behind.
        version = (self._one(path), self._one(blobs[-1]))
        before = tuple(blob and self._one(blob) for blob in before)
        if new_kind:
            before = ()
        self._adds |= before == (None,)
        self.out.before[version[0], commit] = before
        self.out.makers.setdefault(version, []).append(commit)

    def _one(self, value: bytes) -> bytes:
        return self._same.setdefault(value, value)


def head_versions(git: Git, head: str, paths: Collection[bytes]) -> dict[bytes, bytes]:
    """``{path: blob}`` of the regular files at *head* among *paths*."""
    out: dict[bytes, bytes] = {}
    with git.open("ls-tree", "-r", "-z", "--full-tree", head) as listing:
        for chunk in chunks(listing, b"\0"):
            for line in chunk.split(b"\0")[:-1]:
                entry, _, path = line.partition(b"\t")
                mode, _kind, blob = entry.split(b" ")
                if path in paths and is_file(mode):
                    out[path] = blob
    return out
