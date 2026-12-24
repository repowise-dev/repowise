"""The library type of what a call is on, where no code of the repo runs.

``self.c = httpx.Client()`` leaves ``self.c`` without a type: nobody read the class, so no
edge may rest on it. What made the value is still known, and that is told here, beside the
answers of a body and never in them. A value that may come from two places that differ, or
from one that nobody can tell, has no type here.

A front end adds what only its language knows: what calling a library's name gives
(:meth:`LibraryValues.made_by`), and which values a name, an attribute or a function has
(:meth:`LibraryValues.given_to`, :meth:`LibraryValues.returned_by`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, NamedTuple

from ...code_origin import path_origin
from .definitions import Definitions, Frame, arms
from .evaluate import MAX_STEPS, Answer, LimitError, Receiver
from .facts import Expr
from .reads import Key
from .types import NULL, Type

#: Forms that hand on the value of one part, to its place in the form.
_SAME_VALUE = {"await": 1, "enter": 1, "nonnull": 1, "narrow": 1, "assigned": 2, "held": 2}
#: Forms that have the value of one of their parts, to the place of the first.
_ONE_OF = {"choice": 1, "bool": 2, "logic": 2}
#: Forms that hold their values in one tuple.
_LISTS = frozenset({"any", "first", "returned"})
_NAMES = frozenset({"global", "import", "attr"})
#: In front of a name that no import binds, so that it is not taken for a library's.
NO_IMPORT = "(global)."
#: How many parts of one expression a value is followed through.
_MAX_HOPS = 30
#: Steps one body may take here, apart from those of its own answers.
_MAX_STEPS = 50_000
#: ``None`` or ``null``: it has no members, so whatever else the name holds is meant.
_EMPTY = Receiver("", "")


class Given(NamedTuple):
    """The values that something is given where it is declared."""

    #: What it is, the same for whoever asks.
    key: Key
    #: The file whose names *values* use.
    path: str
    values: Sequence[Expr]


class LibraryValues(Definitions):
    """Says which library type the receiver of a call has."""

    def made_by(self, target: Any, new: bool) -> Receiver | None:
        """What calling the library's *target* gives, with ``new`` or without; None where
        that is not certain."""
        raise NotImplementedError

    def given_to(self, expr: Any, env: Frame) -> Given | None:
        """What the name or attribute *expr* is given, None where that is not all known."""
        raise NotImplementedError

    def returned_by(self, function: Any) -> Given | None:
        """What the repo's *function* hands back, None where that is not all known."""
        raise NotImplementedError

    def members_of(self, t: Any) -> Type:
        """The class whose members *t* has: that of ``self``, the one behind ``super()``."""
        raise NotImplementedError

    def stands_for_another(self, name: str) -> bool:
        """Whether reading an attribute declared as the library type *name* gives something
        else."""
        return False

    def reader_of(self, path: str) -> LibraryValues:
        """The reader of what the header of the file *path* says."""
        raise NotImplementedError

    def with_receivers(
        self, answers: dict[int, Answer], sites: Sequence[Any], env: Frame
    ) -> dict[int, Answer]:
        """*answers*, each call on a library's type with that type. Test files go without:
        they have most of these calls, and nothing that reads the types looks there."""
        if path_origin(env.at.path) == "test":
            return answers
        self._steps = MAX_STEPS - _MAX_STEPS
        for site, expr in enumerate(sites):
            answer = answers[site]
            if answer.symbols or answer.candidates or expr is None or expr[0] != "attr":
                continue
            try:
                on = self._receiver_type(expr, answer, env)
            except (LimitError, RecursionError):
                break  # The answers stand, the rest of the body goes without.
            if on is not None and on is not _EMPTY and not self.stands_for_another(on.type):
                answers[site] = answer.on(on)
        return answers

    def _receiver_type(self, expr: Any, answer: Answer, env: Frame) -> Receiver | None:
        if answer.unknown == "receiver":
            return self._library_type(expr[1], env)
        if len(answer.outside) != 1 or answer.outside[0].startswith(NO_IMPORT):
            return None
        value = arms(self.value(expr[1], env))
        held = {arm and arm[0] for arm in value if arm != NULL}
        name = answer.outside[0].removesuffix(f".{expr[2]}")
        if not held or name == answer.outside[0]:
            return None
        if held <= {"c", "v", "s"}:
            only = all(self._derives_from_one(arm) for arm in value if arm != NULL)
            return Receiver(name, "inherited") if only else None
        if held != {"x"} or not is_type(name):
            return None
        if expr[1][0] in ("global", "import") and self.given_to(expr[1], env) is None:
            return None  # What an import binds, no value of that type.
        made = self._library_type(expr[1], env)
        return made if made is not None and made.type == name else Receiver(name, "declared")

    def _derives_from_one(self, t: Any) -> bool:
        """Whether just one library type is above *t*: nobody read them, so of two either
        may have the member."""
        line = self.index.ancestors(self.members_of(t))
        above = {at.type[1] for at in line.chain if at.type is not None and at.type[0] == "x"}
        return not line.unknown and len(above) == 1

    def _library_type(self, expr: Any, env: Frame, hops: int = 0) -> Receiver | None:
        """The library type of *expr*, by what it is written to be or what made it."""
        self.spend(1)
        if expr is None or hops > _MAX_HOPS:
            return None
        form, hops = expr[0], hops + 1
        if form in ("none", "null"):
            return _EMPTY
        if form in _SAME_VALUE:
            return self._library_type(expr[_SAME_VALUE[form]], env, hops)
        if form == "slice":
            return self._library_type(expr[2], Frame(env.at, expr[1], env.given), hops)
        if form == "use":
            return self._same_type([env.defs[number] for number in expr[1]], env, hops)
        if form in _LISTS:
            return self._same_type(expr[1], env, hops)
        if form in _ONE_OF:
            # What is falsy has no members to call.
            first = 3 if expr[1] in ("and", "&&") else _ONE_OF[form]
            return self._same_type(expr[first:], env, hops)
        if form == "declared" and expr[1] is None:
            return self._library_type(expr[2], env, hops)
        if form == "new" or form == "call":
            target = self.read(expr[1], env)
            made = self.made_by(target, form == "new") if target is not None else None
            return made or self._written_type(expr, env) or self._type_given(self.returned_by(target))
        given = self._type_given(self.given_to(expr, env)) if form in _NAMES else None
        return given or self._written_type(expr, env)

    def _written_type(self, expr: Any, env: Frame) -> Receiver | None:
        """The library type that is written for *expr*."""
        each = [arm for arm in arms(self.value(expr, env)) if arm != NULL]
        named = {arm[1] if arm is not None and arm[0] == "x" else None for arm in each}
        name = named.pop() if len(named) == 1 else None
        return Receiver(name, "declared") if name is not None and is_type(name) else None

    def _same_type(self, given: Iterable[Expr], env: Frame, hops: int) -> Receiver | None:
        """The type that everything in *given* has."""
        held = _EMPTY
        for expr in given:
            made = self._library_type(expr, env, hops)
            if made is None or (made is not _EMPTY and held is not _EMPTY and made.type != held.type):
                return None
            held = made if held is _EMPTY else held
        return held

    def _type_given(self, given: Given | None) -> Receiver | None:
        if given is None:
            return None

        def compute() -> Receiver | None:
            reader = self.reader_of(given.path)
            try:
                return reader._same_type(given.values, Frame(reader.member.place), 0)
            except LimitError:
                return None

        return self.index.answer(("made", *given.key), compute, None)


def is_type(name: str) -> bool:
    """Whether a library's *name* can be a type: by its case, for nobody read it. A
    constant of a class (``Color.RED``) is none."""
    around, _, last = name.rpartition(".")
    last = last.lstrip("_")
    if name.startswith(NO_IMPORT):
        return False
    if last == "default":
        return True
    of_class = around.rpartition(".")[2].lstrip("_")[:1].isupper()
    return bool(around) and last[:1].isupper() and not (of_class and last.isupper())
