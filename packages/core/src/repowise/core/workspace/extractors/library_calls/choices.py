"""Whether two values are chosen together: the host and the prefix that one ``if`` sets.

Each is read alone, so every way to put the two in one URL would hold pairs
that no run of the code makes.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Iterator
from itertools import combinations
from typing import TYPE_CHECKING

from .expressions import Expr, Function, Member, Name, This, within

if TYPE_CHECKING:
    from .project import Project
    from .values import Frame

_END = 1 << 30
# Assignments followed from one name to the names in its value.
_MAX_STEPS = 6


def go_together(project: Project, values: Iterable[tuple[Expr, Frame]]) -> bool:
    """Whether two of *values* come from one loop, branch, assignment or parameter."""
    sources = [set(_sources(project, expr, frame, _MAX_STEPS)) for expr, frame in values]
    return any(a & b for a, b in combinations(sources, 2))


def _sources(project: Project, expr: Expr, frame: Frame, steps: int) -> Iterator[Hashable]:
    """The places that choose what *expr* is, read in *frame*."""
    for found in within(expr) if steps > 0 else ():
        if isinstance(found, Name):
            yield from _of_name(project, found.name, frame, steps)
        elif isinstance(found, Member) and isinstance(found.of, This):
            owner = frame.fn.owner
            for given in owner.fields.get(found.name, ()) if owner is not None else ():
                if given.fn is not None:
                    yield from _at(given.fn, given.line, 0)


def _of_name(project: Project, name: str, frame: Frame, steps: int) -> Iterator[Hashable]:
    fn: Function | None = frame.fn
    while fn is not None:
        line = frame.line if fn is frame.fn else _END
        live, settled = fn.reaching(name, line)
        for given in live:
            yield from _at(fn, given.line, line)
            yield from _sources(project, given.value, frame.at(fn, given.line), steps - 1)
        if settled:
            return
        if fn is frame.fn and name in frame.args:
            yield from _sources(project, *frame.args[name], steps - 1)
            return
        if name in fn.params:
            yield fn, name
            return
        if name in fn.imports:
            yield fn.imports[name][0]
            return
        fn = fn.outer or _top(project, fn)


def _top(project: Project, fn: Function) -> Function | None:
    module = project.module(fn.path) if fn.name else None
    return module.top if module is not None else None


def _at(fn: Function, line: int, read: int) -> Iterator[Hashable]:
    """An assignment on *line* of *fn*, and the branches it is in that the reader on *read* is not."""
    yield fn, line
    here = fn.block(read)
    yield from ((fn, "branch", b) for b, a in fn.block(line) if (b, a) not in here)
