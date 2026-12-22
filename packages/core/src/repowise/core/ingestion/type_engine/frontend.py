"""What a language supplies to the engine, and where a name is read.

A front end may not read source text, trees or files, log a read, keep state between
files or make an edge. A rule two languages need moves into the core.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from .facts import Expr
from .types import Type

if TYPE_CHECKING:
    from .index import Index, MemberInfo, TypeInfo
    from .relate import Relations
    from .values import Value
    from .walk import Env, Walker

#: The path a declaration of the bundled library stubs has.
LIBRARY = "~"

#: ``converts`` leaves the question to the core.
UNDECIDED = -1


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
    params: Mapping[str, Type] = field(default_factory=dict)
    #: Implicit receivers, innermost first.
    receivers: tuple[Type, ...] = ()


class FrontEnd(Protocol):
    #: The instance type every other one converts to, and the type of "no value".
    root: Type
    void: Type
    #: The type of a test.
    truth: Type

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

    def aliased(self, ref: tuple[Any, ...], at: Place, index: Index) -> Value:
        """What an alias declared at *at* for *ref* stands for: a type or a namespace."""

    def optional(self, t: Type, index: Index) -> Type:
        """The type ``("opt", ...)`` writes over *t*."""

    def array_bases(self, elem: Type) -> tuple[Type, ...]:
        """What an array of *elem* derives from."""

    def visible(self, extension: MemberInfo, at: Place, index: Index) -> bool:
        """Whether *extension* is imported at *at*."""

    def callable_member(self, info: TypeInfo) -> MemberInfo | None:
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

    def binary(self, op: str, left: Type, right: Type, walker: Walker) -> Type:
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

    def read(self, expr: Expr, env: Env, walker: Walker) -> Value:
        """An expression form only this language has."""
