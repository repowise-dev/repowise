"""Members that PHP frameworks give a class and no code declares."""

from __future__ import annotations

from ...definitions import join
from ...types import NULL, Type
from .program import Found, Program
from .values import full_name

_ELOQUENT = "~|illuminate\\database\\eloquent"
_MODEL = f"{_ELOQUENT}.model"
_RELATION = f"{_ELOQUENT}\\relations.relation"
#: Relations to one model at most. Any other gives a collection of them.
_TO_ONE = frozenset(
    f"{_ELOQUENT}\\relations.{name}"
    for name in ("hasone", "belongsto", "morphone", "morphto", "hasonethrough")
)
_HAS_FACTORY = "illuminate\\database\\eloquent\\factories\\hasfactory"


def magic(program: Program, t: Type, name: str) -> Type | None:
    """The member *name* that a framework gives a *t* without a declaration of it."""
    if name.startswith("$"):
        return _related(program, t, name) if program.as_ancestor(t, _MODEL) is not None else None
    if name == "factory()":
        made = _factory(program, program.seen(t))
        return ("f", None, made, False, None) if made is not None else None
    return None


def _related(program: Program, t: Type, name: str) -> Type | None:
    """A relation of a model, read as a property: what its query gives."""
    found = program.find(t, f"{name[1:].lower()}()")
    if not isinstance(found, Found):
        return None
    relation = program.result(found, t)
    above = program.as_ancestor(relation, _RELATION)
    if relation is None or above is None or not above[2] or above[2][0] is None:
        return None
    if relation[1] in _TO_ONE:
        return join([above[2][0], NULL])
    return ("c", f"{_ELOQUENT}.collection", (None, above[2][0]))


def _factory(program: Program, t: Type) -> Type:
    """The factory of a model with the trait for it: the one its docblock names, or the
    class Laravel looks for by the model's name."""
    chain = program.index.ancestors(t).chain
    used = next((a.type for a in chain if a.type is not None and a.type[1] == _HAS_FACTORY), None)
    if t is None or used is None:
        return None
    if used[2]:
        return used[2][0]  # type: ignore[no-any-return]
    model = full_name(t[1])
    below = model.partition("models\\")[2] or model.rpartition("\\")[2]
    made = program.named(f"database\\factories\\{below}factory", ())
    return made if made is not None and made[0] == "c" else None
