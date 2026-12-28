"""What a source file says about values: small expressions, and where each is assigned.

A reader per language (:mod:`.python_reader`) lowers a file to this, so
:mod:`.values` and :mod:`.resolver` hold no language's syntax. What a text or a
table can do has one name here, Python's, which a reader gives its language's
own: ``startswith``, ``rstrip``, ``slice``, ``get``, ``values``.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class Text:
    text: str


@dataclass(frozen=True, slots=True)
class Name:
    name: str


@dataclass(frozen=True, slots=True)
class This:
    """The object a method runs on: ``self``, ``this``, and its class in a class method."""

    #: Written ``super()``: what a base of the method's class declares.
    above: bool = False


@dataclass(frozen=True, slots=True)
class Member:
    of: Expr
    name: str


@dataclass(frozen=True, slots=True)
class Item:
    """``of[key]``."""

    of: Expr
    key: Expr


@dataclass(frozen=True, slots=True)
class Each:
    """What a loop over *of* takes: a value of a list, a key of a table."""

    of: Expr


@dataclass(frozen=True, slots=True)
class Table:
    """A dict, list or tuple as written, each value with its key, None in a list."""

    entries: tuple[tuple[Expr | None, Expr], ...]


@dataclass(frozen=True, slots=True)
class Joined:
    """Parts written one after another: an f-string, or ``a + b``."""

    parts: tuple[Expr, ...]


@dataclass(frozen=True, slots=True)
class Choice:
    """``a if test else b``. Without options, no value at all: ``None``."""

    options: tuple[Expr, ...]
    test: Expr | None = None


@dataclass(frozen=True, slots=True)
class Either:
    """The first of these that is set: ``a or b``."""

    options: tuple[Expr, ...]


@dataclass(frozen=True, slots=True)
class Equal:
    """``left == right``."""

    left: Expr
    right: Expr


@dataclass(frozen=True, slots=True)
class Unread:
    """Anything else. *label* names it in a template."""

    label: str


@dataclass(frozen=True, eq=False, slots=True)
class Call:
    """A call; *lines* are the first and last it is written on.

    *handed*: the callee is given to something that calls it, ``to_thread(callee, *args)``.
    *makes* is that call on the one it is given to, when that gives back what it returns.
    """

    callee: Expr
    args: tuple[Expr, ...]
    keywords: dict[str, Expr]
    lines: tuple[int, int]
    handed: bool = False
    makes: Call | None = None

    @property
    def name(self) -> str:
        return self.callee.name if isinstance(self.callee, (Name, Member)) else ""


Expr = (
    Text
    | Name
    | This
    | Member
    | Item
    | Each
    | Table
    | Joined
    | Choice
    | Either
    | Equal
    | Unread
    | Call
)


def within(expr: Expr) -> Iterator[Expr]:
    """*expr* and each expression in it."""
    waiting = [expr]
    while waiting:
        yield (found := waiting.pop())
        match found:
            case Member(of=of) | Each(of=of):
                waiting.append(of)
            case Item(of=of, key=key):
                waiting += (of, key)
            case Table(entries=entries):
                waiting += [x for entry in entries for x in entry if x is not None]
            case Joined(parts=parts) | Choice(options=parts) | Either(options=parts):
                waiting += parts
            case Equal(left=left, right=right):
                waiting += (left, right)
            case Call(callee=callee, args=args, keywords=keywords):
                waiting += [callee, *args, *keywords.values()]


@dataclass(frozen=True, slots=True)
class Assigned:
    """A value given on *line*: to a name, or back to the caller."""

    line: int
    value: Expr


@dataclass(frozen=True, slots=True)
class Given:
    """A value an attribute is given on *line* of the method *fn*; None in the class body."""

    fn: Function | None
    line: int
    value: Expr


@dataclass(frozen=True, slots=True)
class Arm:
    """The lines of one way through a :class:`Branch`. *leaves*: it ends in a return or an error."""

    start: int
    end: int
    leaves: bool


@dataclass(frozen=True, slots=True)
class Branch:
    """Code of which one arm runs. *total*: one of them always does."""

    arms: tuple[Arm, ...]
    total: bool
    #: What has to hold for the first arm to run, or must not when *negated*.
    test: Expr | None = None
    negated: bool = False


#: The arms a line is in, outermost first: which branch of its function, and which arm of it.
Block = tuple[tuple[int, int], ...]


@dataclass(eq=False, slots=True, repr=False)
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
    #: By name, and by ``.name`` for an attribute of the method's own object.
    assigned: dict[str, list[Assigned]] = field(default_factory=dict)
    returns: list[Assigned] = field(default_factory=list)
    calls: list[Call] = field(default_factory=list)
    #: In the order they are written, so one inside another comes after it.
    branches: list[Branch] = field(default_factory=list)
    #: Local name -> (module, the name taken from it or None).
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    #: It makes an object of *owner*: ``__init__``, ``constructor``.
    constructs: bool = False
    #: The lines where :meth:`block` changes, with what it is from each one on.
    _blocks: tuple[list[int], list[Block]] | None = None

    def bind(self, call: Call) -> dict[str, Expr]:
        """The argument *call* gives each parameter it names, or may give in a ``*`` or ``**``."""
        positional = list(self.params)[: self.positional]
        given = dict(zip(positional, call.args, strict=False))
        given |= {k: v for k, v in call.keywords.items() if k in self.params}
        # A constructor's `**` holds settings; another function's is mostly passed on as it came.
        spread = [*(positional if "*" in call.keywords else ())]
        spread += self.params if self.constructs and "**" in call.keywords else ()
        return {name: Unread(name) for name in spread if name not in given} | given

    def around(self) -> set[Function]:
        """This function and those it is nested in."""
        fn: Function | None = self
        out: set[Function] = set()
        while fn is not None:
            out.add(fn)
            fn = fn.outer
        return out

    def block(self, line: int) -> Block:
        """The arms around *line*. Asked for once the whole function is read."""
        if self._blocks is None:
            self._blocks = self._read_blocks()
        starts, blocks = self._blocks
        return blocks[bisect_right(starts, line)]

    def _read_blocks(self) -> tuple[list[int], list[Block]]:
        changes: dict[int, set[tuple[int, int]]] = defaultdict(set)
        for b, branch in enumerate(self.branches):
            for a, arm in enumerate(branch.arms):
                if arm.start <= arm.end:
                    changes[arm.start] ^= {(b, a)}
                    changes[arm.end + 1] ^= {(b, a)}
        starts, blocks, around = sorted(changes), [()], set[tuple[int, int]]()
        for line in starts:
            around ^= changes[line]
            blocks.append(tuple(sorted(around)))
        return starts, blocks

    def reaching(
        self, name: str, line: int, spend: Callable[[int], None]
    ) -> tuple[list[Assigned], bool]:
        """What *name* can hold at *line*, last assignment first, and whether it always holds one.

        An assignment ends the ones before it in its own arm, and those before
        the branch once every arm that goes on has one. *spend* is told of the arms gone through.
        """
        here, out = self.block(line), list[Assigned]()
        inside = dict(here)
        read = Member(This(), name[1:]) if name.startswith(".") else Name(name)
        settled: set[Block] = set()
        for a in reversed(self.assigned.get(name, ())):
            before = a.line < line or (a.line == line and read not in within(a.value))
            at = self.block(a.line)
            spend(10 + len(at))
            if not before or not self._leads(at, inside):
                continue
            spend(len(at) * len(at) // 5)
            if any(at[:n] in settled for n in range(len(at) + 1)):
                continue
            out.append(a)
            settled.add(at)
            while at and at[-1] not in here:
                spend(len(at) + len(self.branches[at[-1][0]].arms))
                if not self._covered(at, settled):
                    break
                at = at[:-1]
                settled.add(at)
            if at == here[: len(at)]:
                return out, True
        return out, False

    def _leads(self, at: Block, inside: dict[int, int]) -> bool:
        """Whether code in *at* can run before code further down, in the arms *inside*."""
        return all(
            inside[b] == a if b in inside else not self.branches[b].arms[a].leaves for b, a in at
        )

    def _covered(self, at: Block, settled: set[Block]) -> bool:
        b, branch = at[-1][0], self.branches[at[-1][0]]
        return branch.total and all(
            arm.leaves or (*at[:-1], (b, a)) in settled for a, arm in enumerate(branch.arms)
        )


@dataclass(eq=False, slots=True, repr=False)
class Class:
    name: str
    path: str
    bases: tuple[Expr, ...] = ()
    #: Attribute -> each value it is given.
    fields: dict[str, list[Given]] = field(default_factory=dict)
    methods: dict[str, Function] = field(default_factory=dict)
    #: Its fields are the arguments of its constructor, in the order they are written.
    is_dataclass: bool = False
    #: What the environment puts in front of its fields' names; None when it gives them no value.
    setting_prefix: str | None = None


@dataclass(eq=False, slots=True)
class Module:
    """One file."""

    path: str
    top: Function
    functions: list[Function] = field(default_factory=list)
    classes: dict[str, Class] = field(default_factory=dict)
    #: ``app.config["URL"] = x`` as ``URL`` -> where, and what.
    config: dict[str, list[tuple[Function, Expr]]] = field(default_factory=dict)
