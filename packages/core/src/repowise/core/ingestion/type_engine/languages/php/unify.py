"""What an argument says of the type parameters in the parameter it goes to."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ...definitions import NEVER, arms, join
from ...types import NULL, Type, mentions

if TYPE_CHECKING:
    from .program import Program


def unify(wanted: Type, given: Type, owner: str, found: dict[Any, Type], program: Program) -> None:
    """Add to *found* what the type parameters of *owner* in *wanted* are when a *given*
    goes there. A parameter that two places fix is either."""
    if wanted is None or given is None or given == NEVER or not mentions(wanted, owner):
        return
    if wanted[0] == "v":
        t = join([arm for arm in arms(given) if arm != NULL])
        found[wanted] = join([found[wanted], t]) if wanted in found else t
        return
    if wanted[0] == "u":
        for arm in wanted[1]:
            unify(arm, given, owner, found, program)
        return
    for arm in arms(given):
        _one(wanted, arm, owner, found, program)


def _one(wanted: Any, given: Type, owner: str, found: dict[Any, Type], program: Program) -> None:
    if given is None or given == NULL:
        return
    if wanted[0] == "y":
        if given[0] == "y":
            unify(wanted[1], given[1], owner, found, program)
    elif wanted[0] == "a":
        unify(wanted[1], program.element(given), owner, found, program)
    elif wanted[0] == "f":
        if given[0] == "f":
            unify(wanted[2], given[2], owner, found, program)
    elif wanted[0] == "c":
        above = program.as_ancestor(given, wanted[1])
        if above is not None:
            for inner, t in zip(wanted[2], above[2], strict=False):
                unify(inner, t, owner, found, program)
        elif given[0] in ("a", "t") and wanted[2]:  # ``iterable<T>``, and what takes one
            unify(wanted[2][-1], program.element(given), owner, found, program)
