"""How much work the library calls of one file may take."""

from __future__ import annotations

from collections import defaultdict

from .expressions import Assigned, Function

# The steps spent on all the calls of one file: five times the most that one takes
# in the nine open repos it was measured on.
MAX_FILE_STEPS = 500_000


class OutOfStepsError(Exception):
    """A file's calls take more steps than :data:`MAX_FILE_STEPS`."""


class Budget:
    """The steps that each file has left. A step takes some microseconds."""

    def __init__(self) -> None:
        self._left: dict[str, int] = defaultdict(lambda: MAX_FILE_STEPS)
        self._path = ""

    def start(self, path: str) -> None:
        """Spend on the calls of the file at *path* from here on."""
        self._path = path

    def spend(self, steps: int = 1) -> None:
        self._left[self._path] -= steps
        if self._left[self._path] < 0:
            raise OutOfStepsError

    def reaching(self, fn: Function, name: str, line: int) -> tuple[list[Assigned], bool]:
        """:meth:`.Function.reaching`, which looks through every value that *name* is given."""
        given = fn.assigned.get(name, ())
        if len(given) > 3:
            depth = max(len(fn.block(a.line)) for a in given)
            self.spend(len(given) * (1 + depth * depth // 300) // 4)
        return fn.reaching(name, line)
