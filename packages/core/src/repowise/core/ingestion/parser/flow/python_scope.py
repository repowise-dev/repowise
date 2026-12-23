"""Which definitions reach each use of a name, while one Python body is read in order.

A body's definitions stand in one table. A use of a local name is ``("use", numbers)``:
the definitions that reach it, joined where branches met. So the engine needs no walk
of its own: it looks up what a name was, and a loop is a definition made of two others.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...type_engine.facts import Expr, SiteKey

#: A value that needs more definitions than this is not kept for other files.
_MAX_SLICE = 300
#: Where more definitions than this meet, they become one, so that a long run of
#: branches does not list all of them again at every use.
_MAX_MET = 16

Ids = tuple[int, ...]


def ref(ids: Iterable[int]) -> Expr:
    return ("use", tuple(sorted(set(ids))))


class State:
    """What each name holds at one point. A dotted path (``self.x``) is a name too,
    for as long as an assignment or a test says more than its declaration does."""

    __slots__ = ("live", "names")

    def __init__(self, names: dict[str, Ids] | None = None, live: bool = True) -> None:
        self.names = names if names is not None else {}
        #: False behind a ``return``. Its names stay: calls written there are read too.
        self.live = live

    def copy(self) -> State:
        return State(dict(self.names), self.live)

    def bind(self, name: str, ids: Ids) -> None:
        self.forget_paths(name)
        self.names[name] = ids

    def forget_paths(self, name: str) -> None:
        """Drop what is known below *name*, which now holds something else."""
        dotted = name + "."
        for path in [n for n in self.names if n.startswith(dotted)]:
            del self.names[path]


def _join(states: Iterable[State]) -> State:
    """The state where *states* meet. One that has ended adds nothing."""
    every = list(states)
    arms = [s for s in every if s.live]
    if not arms:
        return every[0].copy()
    if len(arms) == 1:
        return arms[0].copy()
    met: dict[str, Ids] = {}
    for name in dict.fromkeys(n for s in arms for n in s.names):
        held = [s.names[name] for s in arms if name in s.names]
        if "." in name and len(held) < len(arms):
            continue
        same = all(ids == held[0] for ids in held)
        met[name] = held[0] if same else tuple(sorted({i for ids in held for i in ids}))
    return State(met)


class Unit:
    """The definitions and call sites of one body, nested functions included."""

    def __init__(self) -> None:
        #: How deep the expression being read is nested.
        self.depth = 0
        self.defs: list[Expr] = []
        #: ``{start byte: (line, expression)}`` of each name called or handed over, and
        #: ``{(symbol id, name): ...}`` of each decorator on a symbol.
        self.sites: dict[SiteKey, tuple[int, Expr]] = {}
        #: What ``name := value`` bound, in order.
        self.walruses: list[tuple[str, int]] = []

    def join(self, states: Iterable[State]) -> State:
        """The state where *states* meet."""
        met = _join(states)
        for name, ids in met.names.items():
            if len(ids) > _MAX_MET:
                met.names[name] = (self.define(("use", ids)),)
        return met

    def keep_walruses(self, state: State, first: int) -> None:
        """Add to *state* what the walruses since *first* may have bound."""
        for name, number in self.walruses[first:]:
            state.forget_paths(name)
            state.names[name] = tuple(sorted({*state.names.get(name, ()), number}))

    def define(self, expr: Expr) -> int:
        self.defs.append(expr)
        return len(self.defs) - 1

    def slice(self, root: Expr) -> Expr:
        """*root* with just the definitions it needs, numbered anew, so that it is equal
        wherever it stands. None where it needs too many to keep."""
        order: dict[int, int] = {}
        pending = [root]
        while pending:
            for i in _ids_in(pending.pop()):
                if i not in order:
                    order[i] = len(order)
                    pending.append(self.defs[i])
        if not order:
            return root
        if len(order) > _MAX_SLICE:
            return None
        return (
            "slice",
            tuple(_renumbered(self.defs[i], order) for i in order),
            _renumbered(root, order),
        )


def _ids_in(expr: Any) -> Iterable[int]:
    if not isinstance(expr, tuple) or not expr:
        return ()
    if expr[0] == "use":
        ids: Ids = expr[1]
        return ids
    return [i for part in expr if isinstance(part, tuple) for i in _ids_in(part)]


def _renumbered(expr: Any, order: dict[int, int]) -> Any:
    if not isinstance(expr, tuple) or not expr:
        return expr
    if expr[0] == "use":
        return ref(order[i] for i in expr[1])
    return tuple([_renumbered(p, order) if isinstance(p, tuple) else p for p in expr])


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
