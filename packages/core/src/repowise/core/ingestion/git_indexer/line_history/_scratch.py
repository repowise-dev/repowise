"""A throwaway repository where git compares many file versions in one call.

Git diffs trees, so the versions to compare are put in two trees under made-up
names. Those trees have to be stored somewhere: here, in an empty repository in
the temp directory that reads the real one's objects through ``alternates``.
Nothing is written to the user's repository, and none of its (or the user's)
settings apply here.
"""

from __future__ import annotations

import os
import re
import tempfile
import weakref
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import NamedTuple

from .._folders import remove_tree
from ._git import Git, GiveUpError, chunks

#: ``(old blob, new blob)``.
Pair = tuple[bytes, bytes]
#: ``(first line, line count, line of the old version that follows)`` of one changed block.
Hunk = tuple[int, int, int]

#: Changed blocks kept at most, about 150 bytes each.
_MAX_HUNKS = 2_000_000
_PER_FOLDER = 200
#: More than any line of a diff that says where a block or a file starts.
_HEADER = 4096
_FILE = b"100644"
_DIFF_OPTIONS = (
    *("--text", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color"),
    # Blame's own: it takes neither an algorithm nor a driver from the settings.
    "--diff-algorithm=myers",
)
#: Numbered versions are all text, as blame takes them; ``--numstat`` would not
#: count the lines of one with a NUL byte. Rename sources say it in their path.
_ATTRIBUTES = "/[0-9]*/* diff\n**/set/* diff\n**/unset/* -diff\n"
_HUNK_OR_FILE = re.compile(
    rb"^(?:@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@|diff --git a/(\d+)/(\d+) )", re.MULTILINE
)


class Source(NamedTuple):
    """A file to compare for a rename. Git weighs only whether two names are equal."""

    blob: bytes
    name: int
    #: The ``diff`` attribute as git reads it: ``set``, ``unset`` or ``auto``.
    text: str


class Scratch:
    def __init__(self, objects: Path, sha256: bool, git: Git) -> None:
        try:
            folder = tempfile.mkdtemp(prefix="repowise-lines-")
        except OSError as exc:
            raise GiveUpError(f"no scratch folder: {exc}") from exc
        # Also when a run is cancelled or the interpreter exits. A killed
        # process leaves the folder (a few MB) to the system's temp cleanup.
        self._remove = weakref.finalize(self, remove_tree, folder)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "XDG_"))}
        env.update(GIT_DIR=folder, HOME=folder, GIT_CONFIG_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1")
        self._git = Git(folder, git.deadline, env, git.stop, git.program)
        try:
            kind = ["--object-format=sha256"] if sha256 else []
            self._git.run("init", "-q", "--bare", "--template=", *kind, folder)
            info = Path(folder, "objects", "info")
            info.mkdir(parents=True, exist_ok=True)
            (info / "alternates").write_bytes(os.fsencode(objects.as_posix()) + b"\n")
            with Path(folder, "config").open("a", encoding="ascii") as config:
                config.write("[fastimport]\n\tunpackLimit = 1\n")  # one pack, no loose files
            info = Path(folder, "info")
            info.mkdir(exist_ok=True)
            (info / "attributes").write_text(_ATTRIBUTES, encoding="ascii")
        except OSError as exc:
            self.close()
            raise GiveUpError(f"no scratch repository: {exc}") from exc
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._remove()

    def _store(self, trees: Sequence[Iterable[tuple[bytes, bytes]]]) -> list[str]:
        """A commit per tree of ``(path, blob)`` files."""
        out: list[bytes] = []
        for tree in trees:
            out.append(b"commit refs/heads/x\nmark :%d\ncommitter x <x> 0 +0000\n" % (len(out) + 1))
            out.append(b"data 0\ndeleteall\n")
            out.append(b"".join(b"M %s %s %s\n" % (_FILE, blob, path) for path, blob in tree))
        marks = [b"get-mark :%d\n" % i for i in range(1, len(out), 3)]
        commits = self._git.run(
            *("fast-import", "--quiet", "--done", "--force"),
            given=b"".join([*out, *marks, b"done\n"]),
        ).split()
        if len(commits) != len(trees):
            raise GiveUpError("fast-import answered another number of trees")
        return [commit.decode("ascii") for commit in commits]

    def line_counts(self, blobs: Sequence[bytes]) -> list[int]:
        """How many lines blame numbers in each blob."""
        empty, full = self._store([(), _numbered(blobs)])
        counts = [0] * len(blobs)
        for line in self._git.run(
            "diff-tree", "-r", "--numstat", *_DIFF_OPTIONS, empty, full
        ).splitlines():
            added, _deleted, path = line.split(b"\t")
            counts[_number(*path.split(b"/"))] = int(added)
        return counts

    def hunks(self, pairs: Sequence[Pair], *, indent_heuristic: bool) -> list[Sequence[Hunk]]:
        """Each pair's changed blocks, in line order, as blame's own diff finds them."""
        out: list[Sequence[Hunk]] = [()] * len(pairs)
        if not pairs:
            return out
        trees = self._store([_numbered([p[0] for p in pairs]), _numbered([p[1] for p in pairs])])
        current: list[Hunk] | None = None
        kept = 0
        with self._git.open(
            *("diff-tree", "-r", "-p", "-U0", "--inter-hunk-context=0", *_DIFF_OPTIONS),
            *("--src-prefix=a/", "--dst-prefix=b/"),
            "--indent-heuristic" if indent_heuristic else "--no-indent-heuristic",
            *trees,
        ) as diff:
            for chunk in chunks(diff, b"\n", keep=_HEADER):
                for match in _HUNK_OR_FILE.finditer(chunk):
                    old, old_n, new, new_n, folder, name = match.groups()
                    if folder is not None:
                        out[_number(folder, name)] = current = []
                    elif current is None:
                        raise GiveUpError("unexpected diff output")
                    else:
                        current.append(_hunk(old, old_n, new, new_n))
                        kept += 1
                if kept > _MAX_HUNKS:
                    raise GiveUpError("too many changed blocks")
        if not all(out):  # two different blobs always differ somewhere
            raise GiveUpError("a pair of versions was not compared")
        return out

    def renames(
        self, asks: Sequence[tuple[Sequence[Source], Sequence[Source]]]
    ) -> list[dict[int, tuple[int, int]]]:
        """For each ``(deleted, added)``: ``{added: (deleted, similarity %)}`` by position.

        Blame asks for one added file at a time, so every deleted file is open
        to each. The deleted files stay in both trees for that: git then counts
        them as already used and matches all added files by similarity alone.
        """
        trees: list[Iterable[tuple[bytes, bytes]]] = []
        for deleted, added in asks:
            old = [(_source_path(b"s", i, s), s.blob) for i, s in enumerate(deleted)]
            trees += [
                old,
                [*old, *((_source_path(b"t", i, s), s.blob) for i, s in enumerate(added))],
            ]
        commits = self._store(trees)
        # ``<commit> <parent>``: the older tree goes second.
        given = "".join(f"{commits[i + 1]} {commits[i]}\n" for i in range(0, len(commits), 2))
        raw = self._git.run(
            *("diff-tree", "--stdin", "-r", "-z", "--raw", "--no-ext-diff", "--no-textconv"),
            *("-C50%", "--find-copies-harder", "-l32000"),
            given=given.encode("ascii"),
        )
        found = _parse_renames(raw)
        if len(found) != len(asks):
            raise GiveUpError("unexpected rename output")
        return found


def _numbered(blobs: Sequence[bytes]) -> list[tuple[bytes, bytes]]:
    # Folders, because fast-import looks a name up by reading its whole folder.
    return [(b"%05d/%03d" % divmod(i, _PER_FOLDER), blob) for i, blob in enumerate(blobs)]


def _number(folder: bytes, name: bytes) -> int:
    return int(folder) * _PER_FOLDER + int(name)


def _source_path(side: bytes, i: int, source: Source) -> bytes:
    """A path that sorts by *i*: git settles a tie by the order of the paths."""
    folder = b"%05d/%03d" % divmod(i, _PER_FOLDER)
    return b"%s/%s/%s/n%d" % (side, folder, source.text.encode("ascii"), source.name)


def _hunk(old: bytes, old_n: bytes | None, new: bytes, new_n: bytes | None) -> Hunk:
    """A side with no lines names the line before it."""
    removed = 1 if old_n is None else int(old_n)
    added = 1 if new_n is None else int(new_n)
    after = int(old) + removed + (removed == 0)
    return int(new) + (added == 0), added, after


def _parse_renames(raw: bytes) -> list[dict[int, tuple[int, int]]]:
    out: list[dict[int, tuple[int, int]]] = []
    tokens = iter(raw.split(b"\0"))
    for token in tokens:
        if not token.startswith(b":"):
            # The commit's own line, which the first row may follow directly.
            commit, _, row = token.partition(b"\n")
            if not commit:
                continue
            out.append({})
            if not row:
                continue
            token = row
        status = token.rpartition(b" ")[2]
        source = next(tokens, b"")
        if status[:1] in (b"C", b"R"):
            target = next(tokens, b"").split(b"/")
            old = source.split(b"/")
            if not out or len(target) != 5 or len(old) != 5:
                raise GiveUpError("unexpected rename output")
            out[-1][_number(*target[1:3])] = (_number(*old[1:3]), int(status[1:]))
    return out
