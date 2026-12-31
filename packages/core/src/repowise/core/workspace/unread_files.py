"""The files a statement site reader fails on: each costs its own sites, no other's.

A file that does not parse is left out where it is read. Readers also cross files
(a helper's callers, an imported constant), so a failure there leaves half-read
state behind: the pass goes on to find every other file that fails, and the read
starts again without them. Their text is still known, so a call one may hold
counts as one nobody placed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Container, Iterator
from contextlib import contextmanager, nullcontext
from typing import Any, TypeVar

from repowise.core.gc_pause import cyclic_gc_paused

_log = logging.getLogger(__name__)

T = TypeVar("T")

#: Reads before a reader is given up. Any number of files that fail on their own
#: code take one more read; a further one needs a failure the last read hid.
_MAX_READS = 10


class UnreadFiles:
    """The files of *paths* left out of a read, and why."""

    def __init__(self, paths: Container[str] = ()) -> None:
        self._paths = paths
        #: Files that do not parse.
        self.unparsed: set[str] = set()
        #: Files that parse and that a reader failed on.
        self.failed: set[str] = set()
        #: This read's failures: (the file whose turn it was, the file being read), and the last one.
        self._failures: list[tuple[str | None, str]] = []
        #: The files whose turn ended without one.
        self._turned: set[str] = set()
        self._last: Exception | None = None

    def __contains__(self, path: object) -> bool:
        return path in self.unparsed or path in self.failed

    def __iter__(self) -> Iterator[str]:
        return iter(sorted(self.unparsed | self.failed))

    @contextmanager
    def reading(self, path: str) -> Iterator[None]:
        """*path*'s turn: a failure is noted, and the read goes on with the next file."""
        try:
            yield
        except Exception as exc:
            self._note(path, _file_being_read(exc, self._paths) or path, exc)
        else:
            self._turned.add(path)

    def read(self, read: Callable[[], T]) -> T:
        """What *read* returns once it runs without the files it fails on.

        Raises the failure when no file explains it.
        """
        doubted: set[str] = set()
        for turn in range(_MAX_READS):
            # A failed read leaves a repo of cyclic trees behind: the next one collects them.
            with nullcontext() if turn else cyclic_gc_paused():
                found = self._run(read)
            if not self._failures:
                return self._with_doubted_back(read, found, doubted)
            # A file that fails on its own code is the cause. Without one, the failure
            # came up in a file another one led to: the other one's, if this one's
            # own turn went well.
            sure = {turn for turn, at in self._failures if turn == at}
            dropped = {
                path
                for path in sure or map(self._likely_cause, self._failures)
                if path is not None and path not in self.failed
            }
            if not dropped:
                break
            if not sure:
                doubted |= dropped
            self.failed |= dropped
        assert self._last is not None
        raise self._last

    def attempt(self, read: Callable[[], T]) -> T | None:
        """What *read* returns; None when it fails on any file."""
        try:
            found = self._run(read)
        except Exception:  # no file explains it: :meth:`read` meets it again and says so
            return None
        return None if self._failures else found

    def _likely_cause(self, failure: tuple[str | None, str]) -> str:
        turn, at = failure
        own = at in self._turned and all(t != at for t, _ in self._failures)
        return turn if turn is not None and (own or at in self.failed) else at

    def _with_doubted_back(self, read: Callable[[], T], found: T, doubted: set[str]) -> T:
        """*found*, read again with those of *doubted* that turn out not to fail.

        Together they failed, so each half goes back as one and is halved again when it
        fails. Ceiling: ``_MAX_READS`` tries; a good file among very many bad may stay out.
        """
        groups = _halves(sorted(doubted)) or ([sorted(doubted)] if doubted else [])
        for _ in range(_MAX_READS):
            if not groups:
                break
            group = groups.pop(0)
            self.failed.difference_update(group)
            again = self._run(read)
            if not self._failures:
                found = again
                continue
            self.failed.update(group)
            groups += _halves(group)
        if self._failures:
            # A read notes what it used as it goes: the last one must be a whole one.
            found = self._run(read)
            if self._failures:
                assert self._last is not None
                raise self._last
        return found

    def _run(self, read: Callable[[], T]) -> T:
        self._failures = []
        self._turned = set()
        _drop_frames(self._last)
        try:
            return read()
        except Exception as exc:
            path = _file_being_read(exc, self._paths)
            if path is None:
                raise
            self._note(None, path, exc)
            return None  # type: ignore[return-value]  # never used: the read failed

    def _note(self, turn: str | None, path: str, exc: Exception) -> None:
        self._failures.append((turn, path))
        self._last = exc
        _log.debug("statement sites: reading %s failed", path, exc_info=exc)


def _drop_frames(failure: BaseException | None) -> None:
    """Let go of the read *failure* stopped, which its frames and those of what led to it hold."""
    pending, seen = [failure], set()
    while pending:
        exc = pending.pop()
        if exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            exc.__traceback__ = None
            pending += (exc.__cause__, exc.__context__)


def _halves(group: list[str]) -> list[list[str]]:
    half = len(group) // 2
    return [group[:half], group[half:]] if half else []


def _file_being_read(exc: Exception, paths: Container[str]) -> str | None:
    """The file of *paths* the innermost frame of *exc* that names one works on."""
    found = None
    trace = exc.__traceback__
    while trace is not None:
        found = next((p for p in _files_in(trace.tb_frame.f_locals) if p in paths), found)
        trace = trace.tb_next
    return found


def _files_in(names: dict[str, Any]) -> Iterator[str]:
    """The paths a frame's variables hold: a path, or a reader's file, module or function."""
    for value in names.values():
        if isinstance(value, str):
            yield value
            continue
        for holder in (value, *(getattr(value, a, None) for a in ("mod", "module", "file"))):
            path = getattr(holder, "path", None)
            if isinstance(path, str):
                yield path


__all__ = ["UnreadFiles"]
