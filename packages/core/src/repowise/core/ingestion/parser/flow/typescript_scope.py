"""The names of TypeScript and JavaScript code, while it is read in order."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from ...type_engine.facts import Expr, Param
from .definitions import Ids, State, Unit

#: The nodes that open a function's scope.
FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "generator_function",
        "arrow_function",
        "method_definition",
        "class_static_block",
    }
)


def text(node: Any) -> str:
    written: str = node.text.decode("utf-8", "replace")
    return written


def literal_text(node: Any) -> str | None:
    """The text of a string written out in full."""
    if node.type not in ("string", "template_string") or any(
        c.type == "template_substitution" for c in node.named_children
    ):
        return None
    return text(node)[1:-1]


def named(node: Any) -> list[Any]:
    return [c for c in node.named_children if c.type != "comment"]


class Var:
    """One variable, whatever other scopes call by its name."""

    __slots__ = ("captured", "declared", "fixed", "held", "key", "mutable", "shared")

    def __init__(self, key: str, mutable: bool, shared: bool) -> None:
        #: What :class:`State` knows it by: its name, numbered where one hides another.
        self.key = key
        #: Whether anything assigns it after its declaration.
        self.mutable = mutable
        #: Whether a function inside the one that declares it does, at any time.
        self.shared = shared
        #: Every definition of it.
        self.held: list[int] = []
        #: The type written for it.
        self.declared: Expr = None
        #: What an import binds it to, the same wherever it is read.
        self.fixed: Expr = None
        #: The definition that stands for every value it ever has.
        self.captured: int | None = None


class Function:
    """A function while its body is read. The statements of a module are one too."""

    __slots__ = ("breaks", "continues", "expected", "returns", "start", "state", "this", "yields")

    def __init__(self, start: int, this: Expr = None, state: State | None = None) -> None:
        self.start = start
        self.this = this
        self.state = state or State()
        #: The type a value it returns is taken for.
        self.expected: Expr = None
        self.returns: list[Expr] = []
        self.yields: list[Expr] = []
        self.breaks: list[list[State]] = []
        self.continues: list[list[State]] = []


class Block:
    """The names declared between two braces, or by one list of parameters."""

    __slots__ = ("end", "function", "names", "place", "start", "types", "unit", "up")

    def __init__(self, unit: TsUnit, function: Function, up: Block | None, node: Any) -> None:
        self.unit = unit
        self.function = function
        self.up = up
        self.names: dict[str, Var] = {}
        #: What a type name means here: a type parameter, or a type of the block.
        self.types: dict[str, Expr] = {}
        #: The object that holds the names of a namespace.
        self.place: str | None = None
        self.start, self.end = node.start_byte, node.end_byte


class Record:
    """A function nested in a body, or one that other files see."""

    __slots__ = ("bounds", "id", "line", "mods", "params", "ret", "symbol", "value")

    def __init__(self, id_: str | None, mods: tuple[str, ...], symbol: str | None, line: int) -> None:
        #: Its id behind the file's path, None while no header names it.
        self.id = id_
        self.mods = mods
        self.symbol = symbol
        self.line = line
        self.params: tuple[Param, ...] = ()
        #: ``(name, bound, default)`` of each type parameter.
        self.bounds: tuple[tuple[str, Expr, Expr], ...] = ()
        self.ret: Expr = None
        #: ``("returned", returned, yielded)`` where no type is written.
        self.value: Expr = None


class TsUnit(Unit):
    """A body with the functions and object literals written in it, by number."""

    def __init__(self, place: str) -> None:
        super().__init__()
        #: The name of the declaration it belongs to, "" for the module.
        self.place = place
        self.functions: list[Record] = []
        #: The members of each object literal, or the name a header has for it.
        self.objects: list[tuple[Any, ...] | str] = []
        #: What the module around asks of its functions, cut out of its own body.
        self.outer: list[Expr] = []
        self.captured: list[Var] = []
        #: Every assignment so far, as ``(key, definition)``.
        self.log: list[tuple[str, int]] = []
        #: Whether a state knows more of an attribute (``a.b``) than its declaration.
        self.dotted = False
        self._keys: dict[str, int] = {}

    def key(self, name: str) -> str:
        count = self._keys.get(name, 0)
        self._keys[name] = count + 1
        return f"{name}@{count}" if count else name

    def closed(self) -> None:
        """Fill the definitions that stand for whole variables."""
        for var in self.captured:
            number = var.captured
            assert number is not None
            if var.declared is not None:
                self.defs[number] = ("typed", var.declared)
            else:
                self.defs[number] = ("use", tuple(sorted(i for i in var.held if i != number)))


class Assigned:
    """Where the names of a file are assigned after their declaration."""

    def __init__(self, nodes: Iterable[Any]) -> None:
        self._at: dict[str, list[tuple[int, int]]] = {}
        for node in nodes:
            around = node.parent
            while around is not None and around.type not in FUNCTIONS:
                around = around.parent
            start = around.start_byte if around is not None else -1
            self._at.setdefault(text(node), []).append((node.start_byte, start))

    def var(self, name: str, block: Block, key: str) -> Var:
        """The variable *name* of *block*."""
        inside = [f for at, f in self._at.get(name, ()) if block.start <= at < block.end]
        return Var(key, bool(inside), any(f != block.function.start for f in inside))

    def names_in(self, node: Any) -> list[str]:
        """The names assigned in *node*."""
        start, end = node.start_byte, node.end_byte
        return [n for n, held in self._at.items() if any(start <= at < end for at, _ in held)]


def merged(state: State, since: Iterable[tuple[str, int]]) -> State:
    """*state*, where any of the assignments *since* may have run."""
    after = State({n: i for n, i in state.names.items() if "." not in n}, state.live)
    found: dict[str, set[int]] = {}
    for key, number in since:
        found.setdefault(key, set()).add(number)
    for key, numbers in found.items():
        ids: Ids = tuple(sorted({*after.names.get(key, ()), *numbers}))
        after.names[key] = ids
    return after
