"""The answers of one pass: each file's lines, worked out when the file is asked for."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

import structlog

from ..function_blame import BlameIndex, blamed_author
from ._changes import Commit
from ._scratch import Hunk
from ._trace import Edge, Step

#: Changed blocks gone through at most for one file, about a second. A file
#: of so many edits is left to git blame.
_MAX_STEPS = 3_000_000
#: Lines a file has at most: each gets an entry of its own.
_MAX_LINES = 200_000

logger = structlog.get_logger(__name__)

#: ``(line at HEAD, line in the version at hand, count)``.
_Run = tuple[int, int, int]


def to_bytes(path: str) -> bytes:
    """*path* as git prints it."""
    return path.encode("utf-8", "surrogateescape")


class LineHistory:
    """What ``git blame HEAD`` says of each traced file. Read-only, so threads may share it."""

    def __init__(
        self,
        *,
        commits: Sequence[Commit],
        roots: Collection[int],
        first: Mapping[bytes, Step],
        edges: Mapping[Step, Sequence[Edge]],
        hunks: Sequence[Sequence[Hunk]],
        line_counts: Mapping[bytes, int],
    ) -> None:
        self._commits = commits
        self._roots = roots
        self._first = first
        self._edges = edges
        self._hunks = hunks
        self._line_counts = line_counts
        #: Commits whose lines blame passes on to an earlier author (an ignore-revs file).
        self.ignored: frozenset[str] = frozenset()

    def paths(self) -> list[str]:
        return [path.decode("utf-8", "surrogateescape") for path in self._first]

    def blame(self, file_path: str) -> BlameIndex | None:
        """The file's :class:`BlameIndex`, or ``None`` when only ``git blame`` can tell."""
        try:
            return self._blame(to_bytes(file_path))
        except Exception as exc:
            logger.debug("line_history_failed", path=file_path, reason=repr(exc))
            return None

    def _blame(self, path: bytes) -> BlameIndex | None:
        if path not in self._first:
            return None
        runs = self._owners(path)
        if runs is None:
            return None
        out = BlameIndex()
        boundary: set[str] = set()
        entries: dict[int, tuple[str, int]] = {}
        for start, count, position in runs:
            if position not in entries:
                commit = self._commits[position]
                author = blamed_author(commit.name, commit.email)
                if author is None or not _plain_time(commit.time) or commit.sha in self.ignored:
                    return None
                entries[position] = (commit.sha, int(commit.time))
                out.authors[commit.sha] = author
                if position in self._roots:
                    boundary.add(commit.sha)
            out.lines.update(dict.fromkeys(range(start, start + count), entries[position]))
        out.boundary_shas = frozenset(boundary)
        return out

    def _owners(self, path: bytes) -> list[tuple[int, int, int]] | None:
        """``(first line, count, commit)`` runs in line order; ``None`` when a chain is unknown."""
        lines = self._line_counts[path]
        if lines > _MAX_LINES:
            return None
        waiting: list[tuple[Step, list[_Run]]] = [(self._first[path], [(1, 1, lines)])]
        owned: list[tuple[int, int, int]] = []
        steps = 0
        while waiting and lines:
            step, runs = waiting.pop()
            for older, pair in self._edges[step]:
                steps += len(runs) + (0 if pair is None else len(self._hunks[pair]))
                if older is None or steps > _MAX_STEPS:
                    return None
                passed, runs = (runs, []) if pair is None else _pass_on(runs, self._hunks[pair])
                if passed:
                    waiting.append((older, passed))
                if not runs:
                    break
            owned += [(line, count, step[1]) for line, _, count in runs]
        return sorted(owned)


def _plain_time(time: bytes) -> bool:
    """Whether every build of git blame prints this time: some read only 32 bits of it."""
    return time.isdigit() and int(time) < 1 << 32


def _pass_on(runs: list[_Run], hunks: Sequence[Hunk]) -> tuple[list[_Run], list[_Run]]:
    """Split *runs* into the lines the older version has (under its numbers) and the new ones."""
    passed: list[_Run] = []
    kept: list[_Run] = []
    at = shift = 0
    for line, start, count in sorted(runs, key=lambda run: run[1]):
        end, here = start + count, start
        while here < end:
            while at < len(hunks) and hunks[at][0] + hunks[at][1] <= here:
                first, added, after = hunks[at]
                shift = after - first - added
                at += 1
            if at == len(hunks) or hunks[at][0] >= end:
                passed.append((line + here - start, here + shift, end - here))
                break
            first, added, _ = hunks[at]
            if first > here:
                passed.append((line + here - start, here + shift, first - here))
                here = first
            upto = min(first + added, end)
            if upto > here:
                kept.append((line + here - start, here, upto - here))
                here = upto
    return passed, kept
