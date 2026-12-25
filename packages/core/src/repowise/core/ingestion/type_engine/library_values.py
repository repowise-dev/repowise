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
from .facts import Expr, Member
from .index import MemberInfo, TypeInfo
from .reads import Key
from .types import NO_IMPORT, NULL, Type

#: Forms that hand on the value of one part, to its place in the form.
_SAME_VALUE = {"await": 1, "enter": 1, "nonnull": 1, "narrow": 1, "assigned": 2, "held": 2}
#: Forms that have the value of one of their parts, to the place of the first.
_ONE_OF = {"choice": 1, "bool": 2, "logic": 2}
#: Forms that hold their values in one tuple.
_LISTS = frozenset({"any", "first", "returned"})
_NAMES = frozenset({"global", "import", "attr"})
#: How many parts of one expression a value is followed through.
_MAX_HOPS = 30
#: Steps one body may take here, apart from those of its own answers.
_MAX_STEPS = 50_000
#: ``None`` or ``null``: it has no members, so whatever else the name holds is meant.
_EMPTY = Receiver("", "")
#: What is certain to have no type here, such as a library's own name
#: (``vscode.ExtensionMode.Production``), which is no value of that type.
_NO_TYPE = Receiver("", "none")


class Given(NamedTuple):
    """The values that something is given where it is declared."""

    #: What it is, the same for whoever asks.
    key: Key
    #: The file whose names *values* use.
    path: str
    values: Sequence[Expr]


#: Several places may decide the value, so it has no type, whatever its expression shows.
UNCERTAIN = Given(("",), "", ())


def is_annotated(decl: Member) -> bool:
    """Whether the type of what *decl* holds is written there."""
    return decl.value is not None and decl.value[0] == "annotated"


class LibraryValues(Definitions):
    """Says which library type the receiver of a call has."""

    def made_by(self, target: Any, new: bool) -> Receiver | None:
        """What calling the library's *target* gives, with ``new`` or without; None where
        that is not certain."""
        raise NotImplementedError

    def given_to(self, expr: Any, env: Frame) -> Given | None:
        """What the name or attribute *expr* is given, None where that is not all known,
        :data:`UNCERTAIN` where it may be something else."""
        raise NotImplementedError

    def returned_by(self, function: Any) -> Given | None:
        """What the repo's *function* hands back, as :meth:`given_to` says it."""
        raise NotImplementedError

    def members_of(self, t: Any) -> Type:
        """The class whose members *t* has: that of ``self``, the one behind ``super()``."""
        raise NotImplementedError

    def stands_for_another(self, name: str) -> bool:
        """Whether reading an attribute declared as the library type *name* gives something
        else."""
        return False

    def enters_another(self, name: str) -> bool:
        """Whether a ``with`` on a value of the library type *name* gives something else."""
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
            if on is not None and on.type and not self.stands_for_another(on.type):
                answers[site] = answer.on(on)
        return answers

    def _receiver_type(self, expr: Any, answer: Answer, env: Frame) -> Receiver | None:
        if answer.unknown == "receiver":
            return self._library_type(expr[1], env)
        name = _type_called(answer.outside, expr[2])
        value = [arm for arm in arms(self.value(expr[1], env)) if arm != NULL] if name else []
        held = {arm and arm[0] for arm in value}
        if name is None or not held:
            return None
        if held <= {"c", "v", "s"}:
            only = all(self._derives_from_one(arm) for arm in value)
            return Receiver(name, "inherited") if only else None
        return self._outside_value(expr[1], name, env) if held == {"x"} and is_type(name) else None

    def _outside_value(self, expr: Any, name: str, env: Frame) -> Receiver | None:
        """The type *name* of *expr*, by what made it where that gives the same."""
        made = self._library_type(expr, env)
        if made is not None and (made == _NO_TYPE or made.type == name):
            return made
        return Receiver(name, "declared")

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
            made = self._library_type(expr[_SAME_VALUE[form]], env, hops)
            return None if form == "enter" and made and self.enters_another(made.type) else made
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
            made = made or self._type_given(self.returned_by(target))
            return made or self._written_type(expr, env)
        given = self.given_to(expr, env) if form in _NAMES else None
        made = self._type_given(given) or self._written_type(expr, env)
        named = made is not None and given is None and self._names(expr, made.type, env)
        return _NO_TYPE if named else made

    def _names(self, expr: Any, name: str, env: Frame) -> bool:
        """Whether *expr* is what the library calls *name*, not a value of that type."""
        if expr[0] != "attr":
            return expr[0] in _NAMES
        on: Any = self.read(expr[1], env)
        on = on[1] if on is not None and on[0] == "y" else on
        return on is not None and on[0] == "x" and name == f"{on[1]}.{expr[2]}"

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
            if made is None or made == _NO_TYPE:
                return made
            if made is not _EMPTY and held is not _EMPTY and made.type != held.type:
                return None
            held = made if held is _EMPTY else held
        return held

    def given_again(self, t: Any, name: str, owner: TypeInfo) -> bool:
        """Whether a type of the repo below *t* declares the *name* that *t* has from
        *owner*, as a method or as an attribute: the value may be of that type."""
        info = self.index.types.get(t[1])
        plain = name.removesuffix("()")
        declaring = {one.key for n in (plain, f"{plain}()") for one in self.index.declaring(n)}
        if info is None or declaring <= {owner.key}:
            return False
        for below in self.index.below(t, self.index.lang.spelled(info)):
            line = [at.info.key for at in self.index.ancestors(below).chain if at.info is not None]
            if next((key for key in line if key in declaring), owner.key) != owner.key:
                return True
        return False

    def runs_another(self, function: MemberInfo) -> bool:
        """Whether a call of the method *function* may run that of a type below its own."""
        owner = function.owner
        if owner is None:
            return False
        return self.given_again(self.index.instance(owner), function.name, owner)

    def _type_given(self, given: Given | None) -> Receiver | None:
        if given is None or given is UNCERTAIN:
            return None if given is None else _NO_TYPE

        def compute() -> Receiver | None:
            reader = self.reader_of(given.path)
            try:
                return reader._same_type(given.values, Frame(reader.member.place), 0)
            except LimitError:
                return None

        return self.index.answer(("made", *given.key), compute, None)


def _type_called(outside: Sequence[str], member: str) -> str | None:
    """The library type whose *member* is the one callee in *outside*."""
    if len(outside) != 1 or outside[0].startswith(NO_IMPORT):
        return None
    name = outside[0].removesuffix(f".{member}")
    return name if name != outside[0] else None


def is_type(name: str) -> bool:
    """Whether a library's *name* can be a type: by its case, for nobody read it. A
    constant of a class (``Color.RED``) is none. ``Color.Red`` may be a nested class like
    ``Knex.QueryBuilder``: :meth:`LibraryValues._names` refuses it where the expression shows
    that it is read, not written as a type. Ceiling: read in a loop, an object literal or a
    default value it still passes. To close that, a type value would have to say which it is."""
    around, _, last = name.rpartition(".")
    last = last.lstrip("_")
    if name.startswith(NO_IMPORT):
        return False
    if last == "default":
        return True
    of_class = around.rpartition(".")[2].lstrip("_")[:1].isupper()
    return bool(around) and last[:1].isupper() and not (of_class and last.isupper())
