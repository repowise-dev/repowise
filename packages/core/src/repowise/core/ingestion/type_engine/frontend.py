"""What a language supplies to the engine, and where a name is read.

A front end may not read source text, trees or files, log a read, keep state between
files or make an edge. A rule two languages need moves into the core.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Protocol

from .facts import Body, Expr, TRef
from .types import Type

if TYPE_CHECKING:
    from .evaluate import Answer, Evaluator
    from .index import Ancestors, Index, MemberInfo, TypeInfo
    from .relate import Relations
    from .values import Value

#: The path a declaration of the bundled library stubs has, or how it starts where a
#: language keeps them in several files.
LIBRARY = "~"

#: How many files' import tables a front end holds. One is quick to read again, and the
#: tables of every file take as much memory as the parsed imports they come from.
TABLES_HELD = 1024

#: ``converts`` leaves the question to the core.
UNDECIDED = -1


#: No type parameters. Most places have none, so they share one.
NO_PARAMS: Mapping[str, Type] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Place:
    """Where a name is read."""

    path: str
    #: A line the file's scope is asked at. Every name inside one outer type shares it.
    line: int = 0
    #: The namespace or module path around it.
    space: str = ""
    #: The type around it.
    owner: TypeInfo | None = None
    #: The type parameters in scope, by name.
    params: Mapping[str, Type] = field(default_factory=lambda: NO_PARAMS)
    #: Implicit receivers, innermost first.
    receivers: tuple[Type, ...] = ()


class BodyReader(Protocol):
    def walk(self, body: Body) -> dict[int, Answer]:
        """The answer of each site of *body*."""


class FrontEnd(Protocol):
    #: The instance type every other one converts to, and the type of "no value".
    root: Type
    void: Type
    #: The type of a test.
    truth: Type
    #: The members that ``x[i]`` and an element of a collection initializer call.
    indexer: str
    adder: str

    def reader(self, index: Index, member: MemberInfo) -> BodyReader:
        """What reads the body of *member*: an :class:`~.evaluate.Evaluator` with the
        language's kind of statements."""

    def lookup(self, name: str, targs: tuple[Type, ...], at: Place, index: Index) -> Value:
        """What a free *name* that is no variable means, in the language's scoping order."""

    def within(
        self, space: str, name: str, targs: tuple[Type, ...], at: Place, index: Index
    ) -> Value:
        """What *name* means in the namespace *space* as written at *at*."""

    def member_imports(self, at: Place, index: Index) -> tuple[Type, ...]:
        """The types whose static members are free names at *at* (``using static``)."""

    def type_named(self, ref: tuple[Any, ...], at: Place, index: Index) -> Type:
        """The type a written name (``("n", ...)``) means."""

    def type_of(self, ref: TRef, at: Place, index: Index) -> Type:
        """The type *ref* writes, in a form only this language has."""

    def aliased(self, ref: tuple[Any, ...], at: Place, index: Index) -> Value:
        """What an alias declared at *at* for *ref* stands for: a type or a namespace."""

    def optional(self, t: Type, index: Index) -> Type:
        """The type ``("opt", ...)`` writes over *t*."""

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        """What an array of *elem* derives from."""

    def visible(self, extension: MemberInfo, at: Place, index: Index) -> bool:
        """Whether *extension* is imported at *at*."""

    def called(self, names: set[str]) -> Iterable[str]:
        """What each of the declared *names* and a call of it have in common, for a language
        that keeps functions apart by name (``save()``) or ignores case. All at once, for
        the reason in :meth:`~.index.Index.own_names`."""

    def spelled(self, info: TypeInfo) -> str:
        """The name a type derived from *info* writes for it, as :func:`~.index.head` gives it."""

    # What a type declares

    def type_parameters(self, info: TypeInfo, index: Index) -> tuple[Type, ...]:
        """The type parameters of *info*: ``info.all_params``, or worked out where the
        language does not write them (:meth:`Index.answer`)."""

    def parameter_type(self, member: MemberInfo, position: int, index: Index) -> Type:
        """The type of a parameter that writes none."""

    def ancestors(self, t: Type, index: Index) -> Ancestors | None:
        """*t* and what it derives from in the language's own order, None for the
        core's: level by level, as written."""

    def constructors(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        """The members a construction of *info* may run."""

    def conversions(self, info: TypeInfo, index: Index) -> Sequence[MemberInfo]:
        """The conversions *info* declares that need no cast, one parameter each."""

    def is_value_type(self, t: Type, index: Index) -> bool:
        """Whether a *t* is held by value, so that its conversions make a new one."""

    def undeclared(self, t: Type, name: str, index: Index) -> Value:
        """The member *name* the language gives a *t* that nothing declares, such as an
        element of a tuple."""

    def taken_apart(self, t: Type, count: int, index: Index) -> tuple[Type, ...] | None:
        """The *count* values an assignment to several names gets from a *t*, which is
        no tuple."""

    def captured(self, member: MemberInfo, index: Index) -> Mapping[str, Type]:
        """The names the type around *member* puts in scope in its body."""

    def distinct(self, members: Sequence[MemberInfo]) -> Sequence[MemberInfo]:
        """*members* without a declaration of a function another of them is."""

    # What its types are for

    def callable_member(self, info: TypeInfo, index: Index) -> MemberInfo | None:
        """The member a call on a value of *info* runs, None when it is no function type."""

    def unwrapped(self, t: Type) -> Type:
        """The function type a wrapper around one holds (an expression tree), else *t*."""

    def converts(self, a: Type, p: Type, relations: Relations) -> int | None:
        """The language's own conversions, :data:`UNDECIDED` where it has none for these."""

    def fits_constant(self, value: int, p: Type, index: Index) -> int | None:
        """The score of passing the written integer *value* where a *p* is wanted, for
        what its type alone does not convert to."""

    def awaited(self, t: Type) -> Type:
        """What waiting for a *t* gives."""

    def element(self, t: Type, index: Index) -> Type:
        """What a loop over a *t* gives."""

    def receiver(self, t: Type, name: str) -> Type:
        """The type whose member *name* is read on a value of *t* (a nullable's own)."""

    def fits_lambda(self, expr: tuple[Any, ...], wanted: Type) -> bool:
        """Whether the shape of a lambda's body can give what *wanted* says."""

    def fits_list(self, t: Type, index: Index) -> bool:
        """Whether a list of values written out (``[a, b]``) can be a *t*."""

    def lambda_result(
        self, expr: tuple[Any, ...], result: Type, has_value: bool, wanted: Type
    ) -> Type:
        """What calling a lambda gives, whose body gives *result* (a task, if it waits)."""

    def binary(self, op: str, left: Type, right: Type, evaluator: Evaluator) -> Type:
        """The value of an operator, None where an operand decides nothing."""

    def may_have(
        self, t: Type, name: str, arguments: int | None, index: Index, *, static: bool = False
    ) -> bool:
        """Whether a *t* may have a function *name* that nobody has read, one that takes
        that many *arguments* if they are given. *static*: static members count too."""

    def may_be_function(self, t: Type) -> bool:
        """Whether *t*, which says nothing of what a function takes and gives, may still
        be one: a type nobody read, or one that any function is."""

    def is_universal(self, name: str, arguments: int | None = None) -> bool:
        """Whether every value has a member *name*, so that it proves nothing."""

    def read(self, expr: Expr, env: Any, evaluator: Any) -> Value:
        """An expression form only this language has. *env* and *evaluator* are those of its
        own :meth:`reader`."""
