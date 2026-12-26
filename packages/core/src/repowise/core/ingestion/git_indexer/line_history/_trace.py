"""The chain of versions behind each file, by the rules ``git blame`` walks history with.

Blame stands at a commit with a version of a path and passes the whole file to
the first parent that has the same version. So it stops at a commit that *made*
the version. There it diffs against each parent's version in turn: lines a
parent has go to that parent, what is left is the commit's own.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Iterable

from ._attributes import DiffAttributes
from ._changes import Changes
from ._git import Git, GiveUpError
from ._scratch import Pair, Scratch, Source

#: A version of a path, named by the commit that made it.
Step = tuple[bytes, int]
#: Where a step's lines go next: the older step, and which pair to diff
#: (``None``: the same version, all lines go). A ``None`` step is unknown.
Edge = tuple[Step | None, int | None]

#: Merges looked at to tell which of several makers of one version a file
#: descends from, for one version and for all of them (one question each).
_MAX_MERGES_WALKED = 300
_MAX_ASKED = 200_000
#: Comparisons one commit's rename search may take: git's own default limit.
_MAX_COMPARED = 1_000_000
#: Git takes a deleted file with the same name first from this similarity on
#: (since 2.31), even when another file is closer.
_SAME_NAME_FIRST = 75


class Tracer:
    def __init__(
        self, git: Git, scratch: Scratch, changes: Changes, attributes: DiffAttributes
    ) -> None:
        self._git = git
        self._scratch = scratch
        self._changes = changes
        self._attributes = attributes
        self._version_at: dict[tuple[int, bytes], bytes] = {}
        self._stretches: _Stretches | None = None
        self._todo: list[tuple[Step, bytes]] = []
        self.pairs: dict[Pair, int] = {}
        #: Each step's edges in the order blame asks the parents.
        self.edges: dict[Step, list[Edge]] = {}

    def trace(self, files: Iterable[tuple[bytes, bytes]]) -> dict[bytes, Step]:
        """The first step of each ``(path, blob)`` at HEAD; fills :attr:`edges` and :attr:`pairs`."""
        files = list(files)
        self._attributes.load(path for path, _ in files)
        with self._git.open("cat-file", "--batch-check=%(objectname)", talks=True) as self._ask:
            first = {path: self._reach(path, blob, 0) for path, blob in files}
            while added := self._follow():
                self._find_renames(added)
        return {path: step for path, step in first.items() if step is not None}

    def _reach(self, path: bytes, blob: bytes, commit: int) -> Step | None:
        """The step for *blob* at *path* as seen from *commit*, queued when new."""
        if self._attributes.converted(path):
            return None
        maker = self._maker(path, blob, commit)
        if maker is None:
            return None
        step = (path, maker)
        if step not in self.edges:
            self.edges[step] = []
            self._todo.append((step, blob))
        return step

    def _maker(self, path: bytes, blob: bytes, commit: int) -> int | None:
        makers = self._changes.makers.get((path, blob))
        if makers is None or len(makers) == 1:
            return makers[0] if makers else None
        if path in self._changes.mixed:
            # Ceiling: a parent may have the same bytes as a link, which blame
            # passes nothing to and the walk below cannot tell from the file.
            return None
        # The same version made twice (a revert, a cherry-pick): walk as blame
        # does, to the first parent that has it, until one of the makers.
        if self._stretches is None:
            self._stretches = _Stretches(self._changes.parents)
        merges = 0
        while True:
            self._git.left()
            found, end = self._stretches.first_of((path, blob), makers, commit)
            if found is not None:
                return found
            older = self._changes.parents[end]
            if len(older) > 1:
                merges += 1
                older = tuple(p for p in older if self._blob_at(p, path) == blob)
            if not older or merges > _MAX_MERGES_WALKED or len(self._version_at) > _MAX_ASKED:
                return None
            commit = older[0]

    def _blob_at(self, commit: int, path: bytes) -> bytes:
        key = (commit, path)
        if key not in self._version_at:
            if b"\n" in path:
                raise GiveUpError("a path with a line break")
            sha = self._changes.commits[commit].sha.encode("ascii")
            self._ask.stdin.write(sha + b":" + path + b"\n")  # type: ignore[union-attr]
            self._ask.stdin.flush()  # type: ignore[union-attr]
            answer = self._ask.stdout.readline()  # type: ignore[union-attr]
            if not answer.endswith(b"\n"):
                raise GiveUpError("cat-file stopped answering")
            self._version_at[key] = answer.rstrip(b"\n")  # "<rev> missing" equals no blob
        return self._version_at[key]

    def _pair(self, old: bytes, new: bytes) -> int:
        return self.pairs.setdefault((old, new), len(self.pairs))

    def _follow(self) -> dict[int, list[tuple[bytes, bytes]]]:
        """Settle every queued step; returns the files added by a commit that
        also deleted some, which may be renames: ``{commit: [(path, blob)]}``."""
        maybe_renamed: dict[int, list[tuple[bytes, bytes]]] = {}
        while self._todo:
            step, blob = self._todo.pop()
            path, commit = step
            before = self._changes.before[step]
            if len(before) == 1 and before[0] is None:
                if commit in self._changes.deleted:
                    maybe_renamed.setdefault(commit, []).append((path, blob))
                continue
            edges = self.edges[step]
            for parent, old in zip(self._changes.parents[commit], before, strict=False):
                if old is None:
                    # Ceiling: blame looks for a rename from this one parent,
                    # which the merge's own row does not list.
                    edges.append((None, None))
                else:
                    edges.append((self._reach(path, old, parent), self._pair(old, blob)))
        return maybe_renamed

    def _find_renames(self, added: dict[int, list[tuple[bytes, bytes]]]) -> None:
        asks = []
        for commit, files in added.items():
            deleted = sorted(self._changes.deleted[commit])
            if len(deleted) * len(files) > _MAX_COMPARED:
                for path, _ in files:
                    self.edges[path, commit] = [(None, None)]
                continue
            asks.append((commit, deleted, files))
        if not asks:
            return
        self._attributes.load(p for _, *sides in asks for side in sides for p, _ in side)
        answers = self._scratch.renames([self._sources(d, f) for _, d, f in asks])
        for (commit, deleted, files), answer in zip(asks, answers, strict=True):
            names = Counter(_name(path) for path, _ in deleted)
            for i, (path, blob) in enumerate(files):
                if i not in answer:
                    continue  # a new file: every line left is this commit's
                source, similarity = answer[i]
                old_path, old = deleted[source]
                self.edges[path, commit] = [
                    (None, None)
                    if old != blob
                    and similarity >= _SAME_NAME_FIRST
                    and names[_name(path)] == 1
                    and _name(old_path) != _name(path)
                    else (
                        self._reach(old_path, old, self._changes.parents[commit][0]),
                        None if old == blob else self._pair(old, blob),
                    )
                ]

    def _sources(
        self, deleted: list[tuple[bytes, bytes]], added: list[tuple[bytes, bytes]]
    ) -> tuple[list[Source], list[Source]]:
        number: dict[bytes, int] = {}

        def side(files: list[tuple[bytes, bytes]]) -> list[Source]:
            return [
                Source(blob, number.setdefault(_name(p), len(number)), self._attributes.text(p))
                for p, blob in files
            ]

        return side(deleted), side(added)


class _Stretches:
    """History cut into runs of commits with one parent, so a walk takes a run in one step."""

    def __init__(self, parents: list[tuple[int, ...]]) -> None:
        self._place: list[tuple[int, int]] = [(-1, 0)] * len(parents)
        #: The last commit of each run: a merge, a root, or one whose parent is
        #: inside another run.
        self._end: list[int] = []
        for start in range(len(parents)):
            commit, at = start, 0
            if self._place[commit][0] >= 0:
                continue
            while True:
                self._place[commit] = (len(self._end), at)
                older = parents[commit]
                if len(older) != 1 or self._place[older[0]][0] >= 0:
                    break
                commit, at = older[0], at + 1
            self._end.append(commit)
        #: version -> run -> its makers there as ``(position in the run, commit)``, in order.
        self._makers: dict[tuple[bytes, bytes], dict[int, list[tuple[int, int]]]] = {}

    def first_of(
        self, version: tuple[bytes, bytes], makers: Iterable[int], commit: int
    ) -> tuple[int | None, int]:
        """The first of a *version*'s *makers* from *commit* to the end of its run, and that end."""
        runs = self._makers.get(version)
        if runs is None:
            runs = self._makers[version] = defaultdict(list)
            for run, at, maker in sorted((*self._place[m], m) for m in makers):
                runs[run].append((at, maker))
        run, at = self._place[commit]
        here = runs.get(run, [])
        i = bisect_left(here, (at, -1))
        return here[i][1] if i < len(here) else None, self._end[run]


def _name(path: bytes) -> bytes:
    return path.rpartition(b"/")[2]
