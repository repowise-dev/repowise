"""Queries sent through a model class: ``User::where(...)->first()``, ``$user->save()``.

The table is the model's, and the model is usually declared in another file, so a file is
read once (:meth:`ModelPass.scan`) for the classes it declares and the calls it makes, and
the calls are named when every class is known (:meth:`ModelPass.finish`). A call on a class
that is not a model of the repo gives nothing.

What a language contributes is a :class:`ModelGrammar`: its method names and how its
chains are written. The rules here are the libraries' common ones. A query that chains no
write reads. One held in a variable is followed inside its function.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, ClassVar

from .dialect import dedup_consumers

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext


class Held(Enum):
    """What an expression of a model's query holds."""

    QUERY = "query"  # not sent yet
    MODEL = "model"  # one record
    NEW = "new"  # one record that is not stored yet
    EITHER = "either"  # one record, stored or not
    MANY = "many"  # loaded records
    OTHER = "other"  # a count, a boolean, a value of another class


@dataclass(frozen=True)
class ModelClass:
    """One class of the repo, as its file declares it."""

    #: The names its parent may have, the likeliest first.
    parents: tuple[str, ...] = ()
    table: str | None = None
    #: The class sets its table in a way that cannot be read: its name says nothing.
    unread_table: bool = False
    abstract: bool = False
    #: Methods that return a query of this model.
    scopes: frozenset[str] = frozenset()
    #: Its other class methods. Each sends its own statements, whatever its name.
    own: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ModelUse:
    """One statement sent through a class, whose table is not known yet."""

    #: The names the class may have, the likeliest first.
    models: tuple[str, ...]
    verb: str
    offset: int
    line: int
    #: The class method the chain starts with, and whether the library has it.
    first: str | None = None
    known: bool = True
    joined: str | None = None


@dataclass(frozen=True)
class ModelGrammar:
    """The method names of one library, and its links."""

    #: One link of a chain at a position: groups ``name`` and ``call``.
    link: re.Pattern[str]
    #: Whether a method opens or extends a query.
    is_query: Callable[[str], bool]
    #: Methods that send a query, with what they give back.
    reads: Mapping[str, Held]
    #: Methods of a query that write, with their verb and what they give back.
    writes: Mapping[str, tuple[str, Held]]
    #: Methods of one record that write.
    record_writes: Mapping[str, str]
    #: Methods of one record that read its row again.
    record_reads: frozenset[str]
    #: Methods of one record that open a query of its model.
    record_query: re.Pattern[str]
    #: Methods of one record that return it.
    record_same: frozenset[str]
    #: Class methods that build a record without storing it.
    builds: frozenset[str]
    #: Methods that store a record: an insert when it is a new one.
    stores: frozenset[str]
    #: What stands between a value and the one taken when it is empty.
    or_else: frozenset[str]
    #: Methods after which a query or a record is on a table that is not the model's.
    leaves: frozenset[str]
    #: The comments and the strings of the language. A match that starts with one of
    #: ``comments`` is a comment.
    literals: re.Pattern[str]
    comments: tuple[str, ...]
    joins: Mapping[str, re.Pattern[str]] = field(default_factory=dict)


def blanked(text: str, grammar: ModelGrammar, *, strings: bool = True) -> str:
    """*text* with its comments (and *strings*) blanked, at the same offsets."""

    def blank(m: re.Match[str]) -> str:
        if not strings and not m.group().startswith(grammar.comments):
            return m.group()
        return _NOT_NEWLINE.sub(" ", m.group())

    return grammar.literals.sub(blank, text)


_NOT_NEWLINE = re.compile(r"[^\n]")
_BRACKET_RE = re.compile(r"[()\[\]{}]")
_OPENS = {")": "(", "]": "[", "}": "{"}


def closing_brackets(code: str) -> dict[int, int]:
    """Where each bracket of *code* closes. One that never does is left out."""
    closes: dict[int, int] = {}
    held: list[tuple[str, int]] = []
    for m in _BRACKET_RE.finditer(code):
        opener = _OPENS.get(m.group())
        if opener is None:
            held.append((m.group(), m.start()))
        elif held and held[-1][0] == opener:
            closes[held.pop()[1]] = m.start()
    return closes


@dataclass(frozen=True)
class Chain:
    """What a chain of calls did: its verbs, what it holds and where it ends."""

    verbs: tuple[str, ...]
    held: Held
    end: int
    #: The first method, on the class itself, and whether the library has it.
    first: str | None = None
    known: bool = True
    #: It went on to another table.
    left: bool = False
    joins: tuple[tuple[str, int], ...] = ()

    def joined(self, text: str, grammar: ModelGrammar) -> Iterator[tuple[str, int]]:
        """Each table it joins by name, and where. *text* is the file with its strings."""
        for name, at in self.joins:
            if m := grammar.joins[name].match(text, at):
                yield m.group("table"), at


def read_chain(
    text: str, pos: int, held: Held | None, grammar: ModelGrammar, closes: Mapping[int, int]
) -> Chain:
    """The chain at *pos* on a value that holds *held*, or on the class itself (``None``)."""
    verbs: list[str] = []
    joins: list[tuple[str, int]] = []
    first, known = None, True
    while held is not Held.OTHER and (link := grammar.link.match(text, pos)):
        name = link.group("name")
        if name in grammar.leaves and text.startswith("(", link.end()):
            return Chain(
                tuple(verbs), Held.OTHER, link.end(), first, known, left=True, joins=tuple(joins)
            )
        if held is None:
            first, known, held = name, _known(name, grammar), Held.QUERY
        if held is Held.QUERY and name in grammar.joins:
            joins.append((name, link.end()))
        if known or name != first:
            if held is Held.EITHER and name in grammar.stores:
                verbs.append("insert")
            verb, held = _step(name, held, grammar)
            if verb:
                verbs.append(verb)
        pos = after_arguments(text, link.end(), closes)
    return Chain(tuple(verbs), held or Held.OTHER, pos, first, known, joins=tuple(joins))


def after_arguments(text: str, pos: int, closes: Mapping[int, int]) -> int:
    """The position after the arguments that open at *pos*, *pos* when none do."""
    if text[pos : pos + 1] != "(":
        return pos
    return closes.get(pos, len(text)) + 1


_RECORD = (Held.MODEL, Held.NEW, Held.EITHER)


def _known(name: str, grammar: ModelGrammar) -> bool:
    return (
        name in grammar.reads
        or name in grammar.writes
        or name in grammar.builds
        or grammar.is_query(name)
    )


def _step(name: str, held: Held, grammar: ModelGrammar) -> tuple[str | None, Held]:
    """``(verb sent, what is held then)`` of the method *name* on a value that holds *held*."""
    if held in _RECORD:
        return _record_step(name, held, grammar)
    if held is Held.MANY:
        if name == "each":
            return None, Held.MODEL
        return None, Held.MODEL if grammar.reads.get(name) is Held.MODEL else Held.OTHER
    if name in grammar.builds:
        return None, Held.NEW
    if name in grammar.writes:
        return grammar.writes[name]
    if name in grammar.reads:
        return "select", grammar.reads[name]
    return None, Held.QUERY


def _record_step(name: str, held: Held, grammar: ModelGrammar) -> tuple[str | None, Held]:
    if held is Held.NEW and name in grammar.stores:
        return "insert", Held.OTHER
    if name in grammar.record_writes:
        return grammar.record_writes[name], Held.OTHER
    if name in grammar.record_reads:
        return "select", Held.MODEL
    if name in grammar.record_same:
        return None, held
    return None, Held.QUERY if grammar.record_query.match(name) else Held.OTHER


@dataclass
class Variable:
    models: tuple[str, ...]
    held: Held
    #: The class method it came from (:class:`ModelUse`).
    first: str | None = None
    known: bool = True
    #: The use that builds the query it holds, a read until something sends it.
    pending: int | None = None
    #: The block it was given its value in, and what it held before that block.
    block: int | None = None
    before: Variable | None = None


@dataclass
class Uses:
    """The statements of one file, and what its variables hold at the current position."""

    #: The file with its comments and strings blanked.
    code: str
    text: str
    grammar: ModelGrammar
    variables: dict[str, Variable] = field(default_factory=dict)
    closes: dict[int, int] = field(init=False)
    _found: list[ModelUse | None] = field(default_factory=list)
    _lines: list[int] = field(init=False)

    def __post_init__(self) -> None:
        self.closes = closing_brackets(self.code)
        self._lines = [m.start() for m in re.finditer("\n", self.code)]

    @property
    def found(self) -> list[ModelUse]:
        return [use for use in self._found if use is not None]

    def on_class(self, models: tuple[str, ...], at: int, pos: int) -> tuple[Variable, int]:
        """Read the chain at *pos* on the class *models*, named at *at*."""
        chain = read_chain(self.code, pos, None, self.grammar, self.closes)
        value = Variable(models, chain.held, chain.first, chain.known)
        self._record(value, chain, at)
        return value, chain.end

    def on_value(self, held: Variable, at: int, pos: int) -> tuple[Variable, int]:
        """Read the chain at *pos* on what *held* holds."""
        chain = read_chain(self.code, pos, held.held, self.grammar, self.closes)
        if held.pending is not None and (chain.verbs or chain.left):
            # The query is sent here, so where it was built sends nothing.
            self._found[held.pending] = None
        if chain.left:
            held.held = Held.OTHER
        value = Variable(held.models, chain.held, held.first, held.known, held.pending)
        self._record(value, chain, at)
        return value, chain.end

    def _record(self, value: Variable, chain: Chain, at: int) -> None:
        line = self._line(at)
        uses = [
            ModelUse(value.models, verb, at, line, value.first, value.known)
            for verb in chain.verbs or ("select",)
        ]
        if chain.verbs:
            self._found.extend(uses)
        elif chain.held is Held.QUERY and value.pending is None:
            value.pending = len(self._found)
            self._found.append(uses[0])
        self._found.extend(
            ModelUse(value.models, "join", at, self._line(at), value.first, value.known, table)
            for table, at in chain.joined(self.text, self.grammar)
        )

    def _line(self, at: int) -> int:
        return bisect_left(self._lines, at) + 1


@dataclass
class FileReader:
    """Reads one file's calls, in order: a language says what its events are."""

    #: What a file is searched for. Its group ``assigned`` names a variable and ends where
    #: the value starts.
    event_re: ClassVar[re.Pattern[str]]
    #: The text that ends a statement.
    statement_end: ClassVar[str]
    #: An assignment that gives a value only to a variable that has none.
    keeps_re: ClassVar[re.Pattern[str]]

    uses: Uses
    #: The variable an assignment just named, where it does, and where its value starts.
    _target: tuple[str, int, int] | None = field(default=None, init=False)
    #: The blocks still to come, the last first, and the ones around the position.
    _blocks: list[int] = field(init=False)
    _within: list[int] = field(default_factory=list, init=False)
    #: What the last chain gave and where it ended, for a loop over it.
    _last: tuple[Variable, int] | None = field(default=None, init=False)

    #: The variable last given the value of a chain, and that chain.
    _default: tuple[str, tuple[Variable, int] | None] = field(default=("", None), init=False)

    def __post_init__(self) -> None:
        code = self.uses.code
        self._blocks = sorted((at for at in self.uses.closes if code[at] == "{"), reverse=True)

    def _block(self, at: int) -> int | None:
        """Where the innermost block around *at* opens. Positions are asked for in order."""
        closes = self.uses.closes
        while self._blocks and self._blocks[-1] < at:
            opened = self._blocks.pop()
            while self._within and closes[self._within[-1]] < opened:
                self._within.pop()
            self._within.append(opened)
        while self._within and closes[self._within[-1]] < at:
            self._within.pop()
        return self._within[-1] if self._within else None

    def _variable(self, name: str, at: int) -> Variable | None:
        """What *name* holds at *at*. A block that has closed may not have run."""
        value = self.uses.variables.get(name)
        while value and value.block is not None and self.uses.closes[value.block] < at:
            before = value.before
            value = either(before, value) if before else replace(value, block=None)
            self._bind(name, value)
        return value

    def _set(self, name: str, at: int, value: Variable | None) -> None:
        """The assignment at *at* gives *name* its *value*."""
        old, block = self._variable(name, at), self._block(at)
        if value is not None and old is not None:
            # ``if (!$x) $x = ...`` and ``else $x = ...`` open no block, ``$x ??= ...`` has none.
            code = self.uses.code
            braceless = code[max(0, at - 200) : at].rstrip().endswith((")", "else"))
            if braceless or self.keeps_re.match(code, at):
                value = either(old, value)
            else:
                before = old.before if old.block == block else old
                value = replace(value, block=block, before=before)
        elif value is not None:
            value = replace(value, block=block)
        self._bind(name, value)

    def read(self) -> list[ModelUse]:
        text = self.uses.code
        for m in self.event_re.finditer(text):
            if self._target and text.find(self.statement_end, self._target[2], m.start()) != -1:
                self._assign(None)  # the statement ended on a value nothing here reads
            if self._target and m.start() != self._target[2]:
                self._assign(None)
            if name := m.group("assigned"):
                self._assign(None)
                self._target = (name, m.start(), m.end())
                continue
            before = self._last
            value = self._event(m)
            if self._target is not None:
                self._default = (self._target[0], self._last)
                self._assign(value)
            elif before is not None and self._default == (self._default[0], before):
                self._or_else(value, before[1], m.start())
        return self.uses.found

    def _or_else(self, value: Variable | None, end: int, at: int) -> None:
        """The variable just assigned holds *value* when what it was given is empty."""
        if value is not None and self.uses.code[end:at].strip() in self.uses.grammar.or_else:
            name = self._default[0]
            old = self._variable(name, at)
            self._bind(name, either(old, value) if old else None)

    def _event(self, m: re.Match[str]) -> Variable | None:
        """What the expression at *m* holds, None for an event that is none. One that goes
        into a scope of its own ends the assignment first."""
        raise NotImplementedError

    def _assign(self, value: Variable | None) -> None:
        if self._target is not None:
            name, at, _ = self._target
            self._target = None
            self._set(name, at, value)

    def _looped(self, at: int) -> Variable | None:
        """One record of the chain that ends at *at* (white space apart), if it gives several."""
        if self._last is None or self.uses.code[self._last[1] : at].strip():
            return None
        value = self._last[0]
        several = value.held in (Held.MANY, Held.QUERY)
        return Variable(value.models, Held.MODEL, value.first, value.known) if several else None

    def _bind(self, name: str, value: Variable | None) -> None:
        if value is None or value.held is Held.OTHER:
            self.uses.variables.pop(name, None)
        else:
            self.uses.variables[name] = value


def either(old: Variable, new: Variable) -> Variable | None:
    """What a variable holds that may have been given *new* and may still hold *old*."""
    if old.models != new.models:
        return None
    if old.held is not new.held and old.held in _RECORD and new.held in _RECORD:
        return Variable(new.models, Held.EITHER, block=old.block, before=old.before)
    return replace(new, block=old.block, before=old.before)


class ModelPass:
    """The classes and the calls of one repo (a :class:`..dialect.RepoPass`).

    *read* gives one file's classes, by full name, and its calls. *table_of* names the
    table of a class in the library's convention, from the classes of the repo.
    """

    def __init__(
        self,
        client: str,
        read: Callable[[ScanContext], tuple[dict[str, ModelClass], Iterable[ModelUse]]],
        table_of: Callable[[str, Mapping[str, ModelClass]], str | None],
        shared_scopes: Callable[[ScanContext], Iterable[str]] = lambda _ctx: (),
        reopens: bool = False,
    ) -> None:
        self._client = client
        self._read = read
        self._table_of = table_of
        self._shared = shared_scopes
        #: Whether a file can open a class again to add to it, and then names no parent.
        self._reopens = reopens
        self._classes: dict[str, ModelClass] = {}
        self._scopes: set[str] = set()
        self._uses: list[tuple[ScanContext, list[ModelUse]]] = []

    def scan(self, ctx: ScanContext) -> None:
        classes, uses = self._read(ctx)
        for name, found in classes.items():
            self._classes[name] = _merged(self._classes.get(name), found, self._reopens)
        self._scopes.update(self._shared(ctx))
        if uses := list(uses):
            self._uses.append((ctx, uses))

    def finish(self) -> list[Contract]:
        tables = {name: self._table_of(name, self._classes) for name in self._classes}
        out: list[Contract] = []
        for ctx, uses in self._uses:
            named = [
                (table, use.verb, use.line)
                for use in sorted(uses, key=lambda u: u.offset)
                if (table := self._table(use, tables))
            ]
            out.extend(dedup_consumers(ctx, self._client, named))
        return out

    def _table(self, use: ModelUse, tables: Mapping[str, str | None]) -> str | None:
        model = next((m for m in use.models if m in tables), None)
        if model is None or not self._is_query(model, use):
            return None
        table = tables[model]
        return use.joined if table and use.joined else table

    def _is_query(self, model: str, use: ModelUse) -> bool:
        """Whether the class method *use* starts with gives a query, not a value of its own."""
        if use.first is None:
            return True
        family = [self._classes[name] for name in lineage(model, self._classes)]
        if any(use.first in cls.scopes for cls in family):
            return True
        if any(use.first in cls.own for cls in family):
            return False
        return use.known or use.first in self._scopes


def _merged(old: ModelClass | None, new: ModelClass, reopens: bool) -> ModelClass:
    """One class declared in two files. Two apps of a repo can each have a ``User``."""
    if old is None:
        return new
    same = (old.parents, old.table) == (new.parents, new.table)
    if reopens and not (old.parents and new.parents):
        same = True
    return replace(
        new,
        parents=new.parents or old.parents,
        table=new.table or old.table,
        unread_table=not same or old.unread_table or new.unread_table,
        scopes=old.scopes | new.scopes,
        own=old.own | new.own,
    )


def lineage(name: str, classes: Mapping[str, ModelClass]) -> list[str]:
    """*name* and the classes of the repo it extends, nearest first."""
    out: list[str] = []
    current: str | None = name
    while current is not None and current not in out:
        out.append(current)
        current = next((p for p in classes[current].parents if p in classes), None)
    return out
