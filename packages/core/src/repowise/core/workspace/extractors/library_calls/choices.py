"""Whether two values are chosen together: the host and the prefix that one ``if`` sets.

Each is read alone, so every way to put the two in one URL would hold pairs
that no run of the code makes.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Iterator
from itertools import combinations
from typing import TYPE_CHECKING

from .expressions import Choice, Expr, Function, Member, Name, This, within

if TYPE_CHECKING:
    from .project import Project
    from .values import Frame

_END = 1 << 30
# Assignments followed from one name to the names in its value.
_MAX_STEPS = 6


def go_together(project: Project, values: Iterable[tuple[Expr, Frame]]) -> bool:
    """Whether two of *values* come from one loop, branch, assignment or parameter."""
    sources = [set(_sources(project, expr, frame, _MAX_STEPS, set())) for expr, frame in values]
    return any(a & b for a, b in combinations(sources, 2))


def _sources(
    project: Project, expr: Expr, frame: Frame, steps: int, seen: set[Hashable]
) -> Iterator[Hashable]:
    """The places that choose what *expr* is, read in *frame*, but for the names in *seen*."""
    for found in within(expr) if steps > 0 else ():
        project.budget.spend()
        if isinstance(found, Choice) and found.test is not None:
            yield from _sources(project, found.test, frame, steps, seen)
        elif isinstance(found, Name) and (frame.fn, found.name, frame.line) not in seen:
            seen.add((frame.fn, found.name, frame.line))
            yield from _of_name(project, found.name, frame, steps, seen)
        elif isinstance(found, Member) and isinstance(found.of, This):
            owner = frame.fn.owner
            for given in owner.fields.get(found.name, ()) if owner is not None else ():
                if given.fn is not None:
                    yield from _at(project, frame.at(given.fn, given.line), 0, steps, seen)


def _of_name(
    project: Project, name: str, frame: Frame, steps: int, seen: set[Hashable]
) -> Iterator[Hashable]:
    fn: Function | None = frame.fn
    while fn is not None:
        line = frame.line if fn is frame.fn else _END
        live, settled = project.budget.reaching(fn, name, line)
        for given in live:
            at = frame.at(fn, given.line)
            yield from _at(project, at, line, steps, seen)
            yield from _sources(project, given.value, at, steps - 1, seen)
        if settled:
            return
        if fn is frame.fn and name in frame.args:
            yield from _sources(project, *frame.args[name], steps - 1, seen)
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


def _at(
    project: Project, at: Frame, read: int, steps: int, seen: set[Hashable]
) -> Iterator[Hashable]:
    """The assignment at *at*, the branches it is in that the reader on *read* is not, and what
    their tests ask."""
    fn, here = at.fn, at.fn.block(read)
    project.budget.spend(1 + len(here) * len(fn.block(at.line)) // 100)
    yield fn, at.line
    for b, a in fn.block(at.line):
        if (b, a) not in here:
            yield fn, "branch", b
            branch = fn.branches[b]
            if branch.test is not None:
                start = at.at(fn, branch.arms[0].start)
                yield from _sources(project, branch.test, start, steps - 1, seen)
