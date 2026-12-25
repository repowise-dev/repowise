"""The names of one Python scope, while its body is read in order."""

from __future__ import annotations

from ...type_engine.facts import Expr
from .definitions import Ids, State


class Scope:
    """The names of a module, a class body or a function."""

    def __init__(self, kind: str, up: Scope | None = None, owner: str | None = None) -> None:
        self.kind = kind
        self.up = up
        #: The class a method belongs to, or the class whose body this is.
        self.owner = owner
        self.state = State()
        #: Every definition of each name, for a function that captures it.
        self.held: dict[str, list[int]] = {}
        #: Names a captured use was numbered for: ``{name: definition}``.
        self.captured: dict[str, int] = {}
        #: Its own type parameters (``class A[T]``).
        self.tparams: dict[str, Expr] = {}
        #: What a name is annotated as, whatever it is assigned.
        self.declared: dict[str, Expr] = {}
        #: The ``@overload`` lines of each function not implemented yet.
        self.overloads: dict[str, tuple[str, ...]] = {}
        #: How many comprehensions and lambdas are being read, whose names stay theirs.
        self.transient = 0
        #: What a class body had bound when the outermost of those began: they do not see it.
        self.unseen: dict[str, Ids] = {}
        #: Names that a function inside assigns through ``nonlocal``, at any time.
        self.shared: frozenset[str] = frozenset()
        #: What a lambda reads from the function around it, as ``(definition, name, how
        #: many definitions the name had)``: it runs later, so later ones count too.
        self.late: list[tuple[int, str, int]] = []
        #: Names declared ``global`` or ``nonlocal``.
        self.elsewhere: dict[str, str] = {}
        #: The first parameter of a method, which stands for its object.
        self.receiver: str | None = None
        self.returns: list[Expr] = []
        self.yields: list[Expr] = []
        self.breaks: list[list[State]] = []
        self.continues: list[list[State]] = []
