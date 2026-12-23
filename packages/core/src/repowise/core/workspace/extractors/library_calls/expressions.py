"""What a source file says about values: small expressions, and where each is assigned.

A reader per language (:mod:`.python_reader`) lowers a file to this, so
:mod:`.values` and :mod:`.resolver` hold no language's syntax.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class Name:
    name: str


@dataclass(frozen=True)
class Member:
    of: Expr
    name: str


@dataclass(frozen=True)
class Item:
    """``of[key]``; *key* is None unless a string is written there."""

    of: Expr
    key: str | None


@dataclass(frozen=True)
class Joined:
    """Parts written one after another: an f-string, or ``a + b``."""

    parts: tuple[Expr, ...]


@dataclass(frozen=True)
class Choice:
    """One of these at run time: ``a if x else b``, ``a or b``."""

    options: tuple[Expr, ...]


@dataclass(frozen=True)
class Unread:
    """Anything else. *label* names it in a template."""

    label: str


@dataclass(frozen=True, eq=False)
class Call:
    """A call; *lines* are the first and last it is written on."""

    callee: Expr
    args: tuple[Expr, ...]
    keywords: dict[str, Expr]
    lines: tuple[int, int]

    @property
    def name(self) -> str:
        return self.callee.name if isinstance(self.callee, (Name, Member)) else ""


Expr = Text | Name | Member | Item | Joined | Choice | Unread | Call


@dataclass(frozen=True)
class Assigned:
    """One assignment. *settled*: it is not inside a branch or a loop, so it always runs."""

    line: int
    settled: bool
    value: Expr


@dataclass(eq=False)
class Function:
    """A function, or a file's top level (*name* is empty)."""

    path: str
    name: str
    owner: Class | None = None
    outer: Function | None = None
    start: int = 0
    end: int = 0
    #: Each parameter with its default. A method's own object is left out.
    params: dict[str, Expr | None] = field(default_factory=dict)
    #: How many of them, from the first, a call can fill without naming them.
    positional: int = 0
    #: The type written on a parameter, without ``Optional`` or ``| None`` around it.
    types: dict[str, Expr] = field(default_factory=dict)
    assigned: dict[str, list[Assigned]] = field(default_factory=dict)
    returns: list[Expr] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)

    def bind(self, call: Call) -> dict[str, Expr]:
        """The argument *call* gives each parameter it names."""
        named = {k: v for k, v in call.keywords.items() if k in self.params}
        return dict(zip(list(self.params)[: self.positional], call.args, strict=False)) | named


@dataclass(eq=False)
class Class:
    name: str
    path: str
    bases: tuple[Expr, ...] = ()
    #: Attribute -> each value it is given, with the method that gives it (None in the body).
    fields: dict[str, list[tuple[Function | None, Expr]]] = field(default_factory=dict)


@dataclass(eq=False)
class Module:
    """One file. *imports*: local name -> (module, the name taken from it or None)."""

    path: str
    top: Function
    functions: list[Function] = field(default_factory=list)
    classes: dict[str, Class] = field(default_factory=dict)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    #: ``app.config["URL"] = x`` as ``URL`` -> where, and what.
    config: dict[str, list[tuple[Function, Expr]]] = field(default_factory=dict)
