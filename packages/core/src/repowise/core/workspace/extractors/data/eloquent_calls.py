"""Eloquent queries: ``User::where(...)->get()``, ``User::create([...])``, ``$user->save()``.

A consumer of the model's table for every statement a file sends through a model class,
through ``$this`` in a model, or through a variable, a parameter or a property that holds
a model or a query of one. The table is read from the model as Eloquent names it: its own
``$table`` or that of a class it extends, else the snake-case plural of its name.

Ceilings: a relation (``$user->posts()->delete()``, ``with('posts')``) names no class and
is not read, nor is a model of a package. A query a function only builds reads here.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from repowise.core.ingestion.framework_routes import match_paren

from ..langs import PHP
from .model_calls import (
    FileReader,
    Held,
    ModelClass,
    ModelGrammar,
    ModelPass,
    ModelUse,
    Uses,
    Variable,
    lineage,
)
from .names import pluralize

if TYPE_CHECKING:
    from repowise.core.workspace.contracts import Contract

    from ..base import ScanContext

_MODEL_ROOTS = frozenset(
    {"Illuminate\\Database\\Eloquent\\Model", "Illuminate\\Foundation\\Auth\\User"}
)
# A pivot's table is named in the singular.
_PIVOT_ROOTS = frozenset(
    {
        "Illuminate\\Database\\Eloquent\\Relations\\Pivot",
        "Illuminate\\Database\\Eloquent\\Relations\\MorphPivot",
    }
)


# Words Laravel leaves as they are and Rails does not (the likely ones for a table).
_UNCOUNTABLE = frozenset(
    [
        "audio",
        "clothing",
        "education",
        "emoji",
        "equipment",
        "evidence",
        "feedback",
        "furniture",
        "headquarters",
        "homework",
        "knowledge",
        "luggage",
        "management",
        "music",
        "nutrition",
        "offspring",
        "progress",
        "recommended",
        "related",
        "research",
        "sms",
        "software",
        "spam",
        "staff",
        "traffic",
        "training",
        "travel",
        "weather",
    ]
)


def _all(held: Held, names: str) -> dict[str, Held]:
    return dict.fromkeys(names.split(), held)


_READS = {
    **_all(
        Held.MODEL,
        "find findOrFail findOr findOrNew first firstOrFail firstWhere firstOr firstOrNew sole",
    ),
    **_all(Held.MANY, "get all findMany cursor lazy lazyById lazyByIdDesc paginate"),
    **_all(Held.MANY, "simplePaginate cursorPaginate"),
    **_all(Held.OTHER, "count exists doesntExist sum avg average min max value valueOrFail"),
    **_all(Held.OTHER, "soleValue rawValue pluck implode chunk chunkById chunkMap each eachById"),
}
_WRITES = {
    **{
        name: ("insert", Held.MODEL)
        for name in [
            "create",
            "createQuietly",
            "createOrFirst",
            "firstOrCreate",
            "forceCreate",
            "forceCreateQuietly",
        ]
    },
    **{
        name: ("insert", Held.OTHER)
        for name in [
            "insert",
            "insertGetId",
            "insertOrIgnore",
            "insertUsing",
            "insertOrIgnoreUsing",
            "fillAndInsert",
            "fillAndInsertOrIgnore",
            "fillAndInsertGetId",
            "upsert",
        ]
    },
    **{name: ("update", Held.MODEL) for name in ("updateOrCreate", "incrementOrCreate")},
    **{
        name: ("update", Held.OTHER)
        for name in [
            "update",
            "updateOrInsert",
            "restore",
            "increment",
            "decrement",
            "incrementEach",
            "decrementEach",
            "touch",
        ]
    },
    **{
        name: ("delete", Held.OTHER)
        for name in ["delete", "forceDelete", "destroy", "forceDestroy", "truncate"]
    },
}
_RECORD_WRITES = {
    **dict.fromkeys(
        [
            "save",
            "saveOrFail",
            "saveQuietly",
            "update",
            "updateOrFail",
            "updateQuietly",
            "restore",
            "restoreQuietly",
            "touch",
            "touchQuietly",
            "increment",
            "incrementQuietly",
            "decrement",
            "decrementQuietly",
        ],
        "update",
    ),
    **dict.fromkeys(
        ["delete", "deleteOrFail", "deleteQuietly", "forceDelete", "forceDeleteQuietly"], "delete"
    ),
}
# `where...`, `with...`: the builder's own methods, and the columns `whereEmail` names.
_QUERY_RE = re.compile(
    r"(?:where|orWhere|with|without|select|order|having|group|join|leftJoin|rightJoin)"
    r"(?:[A-Z]\w*)?$"
)
_QUERY = frozenset(
    [
        "query",
        "newQuery",
        "newModelQuery",
        "newQueryWithoutScopes",
        "newQueryWithoutRelationships",
        "on",
        "onWriteConnection",
        "has",
        "orHas",
        "doesntHave",
        "orDoesntHave",
        "addSelect",
        "distinct",
        "latest",
        "oldest",
        "inRandomOrder",
        "reorder",
        "limit",
        "take",
        "skip",
        "offset",
        "forPage",
        "crossJoin",
        "joinSub",
        "leftJoinSub",
        "union",
        "unionAll",
        "lockForUpdate",
        "sharedLock",
        "when",
        "unless",
        "tap",
        "onlyTrashed",
        "scopes",
        "toBase",
        "from",
    ]
)
# Static methods that run a callback or change the class, with a query method's prefix.
_NOT_QUERY = frozenset(
    [
        "withoutEvents",
        "withoutTimestamps",
        "withoutTimestampsOn",
        "withoutTouching",
        "withoutTouchingOn",
        "withoutBroadcasting",
        "withoutSyncingToSearch",
    ]
)

# White space and comments. Each comment has one possible end, so a failed match never
# retries a shorter one (which is exponential in the comment's length).
_GAP = r"(?:\s|(?://|\#)[^\n]*\n|/\*(?:[^*]|\*(?!/))*\*/)*"


def _after_call(text: str, pos: int) -> int:
    if text[pos - 1] != "(":
        return pos
    end = match_paren(text, pos - 1, hash_comments=True)
    return len(text) if end == -1 else end + 1


GRAMMAR = ModelGrammar(
    link=re.compile(_GAP + r"(?:\?->|->|::)\s*(?P<name>[A-Za-z_]\w*)(?:\s*\()?"),
    is_query=lambda name: (
        name in _QUERY or (name not in _NOT_QUERY and _QUERY_RE.match(name) is not None)
    ),
    reads=_READS,
    writes=_WRITES,
    record_writes=_RECORD_WRITES,
    record_reads=frozenset({"refresh", "fresh"}),
    record_query=re.compile(r"(?:newQuery|newModelQuery|query|where[A-Z]?\w*|with|select)$"),
    record_same=frozenset(
        [
            "fill",
            "forceFill",
            "setAttribute",
            "setRelation",
            "load",
            "loadMissing",
            "makeHidden",
            "makeVisible",
            "setConnection",
            "syncOriginal",
        ]
    ),
    builds=frozenset({"make"}),
    after_call=_after_call,
)

_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w\\]+)\s*[;{]", re.MULTILINE)
_USE_RE = re.compile(r"^use\s+(?!function\b|const\b)([\w\\]+)(?:\s+as\s+(\w+))?\s*;", re.MULTILINE)
_USE_GROUP_RE = re.compile(r"^use\s+([\w\\]+)\\\{([^}]*)\}", re.MULTILINE)
_CLASS_RE = re.compile(
    r"^[ \t]*(?P<mods>(?:(?:final|abstract|readonly)\s+)*)(?P<kind>class|trait|interface|enum)\s+"
    r"(?P<name>\w+)(?:\s*:\s*\w+)?(?:\s+extends\s+(?P<parent>[\w\\]+))?",
    re.MULTILINE,
)
_TABLE_RE = re.compile(
    r"\b(?:protected|public)\s+(?:\??string\s+)?\$table\s*=\s*(?:['\"]([\w.]+)['\"]\s*;)?"
)
#: ``#[Table('posts')]`` or ``#[Table(name: 'posts')]`` on a model.
TABLE_ATTRIBUTE_RE = re.compile(
    r"#\[\\?(?:\w+\\)*Table\((?:[^)]*?\bname\s*:)?\s*['\"]([\w.]+)['\"]"
)
_SETS_TABLE_RE = re.compile(r"\bfunction\s+getTable\s*\(|\$this->table\s*=|\$this->setTable\s*\(")
_SCOPE_RE = re.compile(
    r"\bfunction\s+scope(?P<named>[A-Z]\w*)\s*\("
    r"|\#\[\\?(?:\w+\\)*Scope\]\s*(?:\w+\s+)*?function\s+(?P<marked>\w+)\s*\("
    r"|\bstatic\s+function\s+(?P<built>\w+)\s*\([^)]*\)\s*:\s*\??[\w\\]*Builder\b"
)
_STATIC_RE = re.compile(r"\bstatic\s+function\s+(\w+)\s*\(")
_BUILDER_CLASS_RE = re.compile(r"\bclass\s+\w+\s+extends\s+[\w\\]*Builder\b")
_PUBLIC_RE = re.compile(r"\bpublic\s+function\s+(\w+)\s*\(")

_REF = r"\\?[A-Z]\w*(?:\\\w+)*"
_CALLED = r"(?=::[A-Za-z_]\w*\s*\()"
# Tried at every character of a file, so it opens with the characters an event can start with.
_EVENT_RE = re.compile(
    r"(?=[$\\A-Zcefinst])(?:"
    # A variable: read, given a value, or a property of the object.
    r"\$(?:this->(?P<held>\w+)(?=\s*(?:\?->|->|as\s))"
    r"|(?<!->\$)(?<!::\$)(?P<assigned>\w+)\s*=(?![=>])\s*\(?(?:clone\s+)?"
    r"|(?P<var>\w+)(?=\s*(?:\?->|->|\s+as\s)))"
    # A class: the type of a parameter or property, or what a method is called on.
    rf"|(?<![\w\\$>:|&])(?:(?P<ref>{_REF})(?:(?:\|null)?\s+&?\$(?P<typed>\w+)|{_CALLED})"
    rf"|(?P<own>self|static){_CALLED}|new\s+(?P<new>{_REF}|self|static)\b"
    r"|function\s+&?(?P<function>\w+)\s*\("
    r"|(?:class|trait|interface|enum)\s+(?P<cls>\w+)(?=(?:\s*:\s*\w+)?(?:\s+extends\s+[\w\\]+)?"
    r"(?:\s+implements\s+[\w\\,\s]+)?\s*\{)))"
)
_PROPERTY_RE = re.compile(r"\b(?:public|protected|private|readonly)\s+\??$")
_AS_RE = re.compile(r"\s*as\s+(?:\$\w+\s*=>\s*)?\$(\w+)")


class _Names:
    """What a class name written in one file means."""

    def __init__(self, text: str) -> None:
        found = _NAMESPACE_RE.search(text)
        self._space = found.group(1) + "\\" if found else ""
        self._used: dict[str, str] = {}
        for full, alias in _USE_RE.findall(text):
            self._used[alias or full.rsplit("\\", 1)[-1]] = full.lstrip("\\")
        for prefix, names in _USE_GROUP_RE.findall(text):
            for item in names.split(","):
                full, _, alias = (part.strip() for part in item.partition(" as "))
                if full:
                    self._used[alias or full.rsplit("\\", 1)[-1]] = (
                        f"{prefix.lstrip(chr(92))}\\{full}"
                    )

    def full(self, name: str) -> str:
        if name.startswith("\\"):
            return name[1:]
        first, sep, rest = name.partition("\\")
        if first in self._used:
            return self._used[first] + sep + rest
        return self._space + name


def _classes(text: str, names: _Names) -> dict[str, ModelClass]:
    out: dict[str, ModelClass] = {}
    heads = list(_CLASS_RE.finditer(text))
    for i, head in enumerate(heads):
        if head.group("kind") != "class":
            continue
        before = text[heads[i - 1].end() if i else 0 : head.start()]
        body = text[head.end() : heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        parent = head.group("parent")
        table = TABLE_ATTRIBUTE_RE.search(before) or _TABLE_RE.search(body)
        out[names.full(head.group("name"))] = ModelClass(
            parents=(names.full(parent),) if parent else (),
            table=table.group(1) if table else None,
            unread_table=(table is not None and table.group(1) is None)
            or _SETS_TABLE_RE.search(body) is not None,
            abstract="abstract" in head.group("mods"),
            scopes=frozenset(_scope_names(body)),
            own=frozenset(_STATIC_RE.findall(body)),
        )
    return out


def _scope_names(text: str) -> Iterator[str]:
    for m in _SCOPE_RE.finditer(text):
        named = m.group("named")
        yield named[0].lower() + named[1:] if named else m.group("marked") or m.group("built")


def _shared_scopes(ctx: ScanContext) -> Iterator[str]:
    """The query methods a trait or a builder class of the repo gives to models."""
    if ctx.has_any(("trait ",)):
        yield from _scope_names(ctx.content)
    if ctx.has_any(("Builder",)) and _BUILDER_CLASS_RE.search(ctx.content):
        yield from _PUBLIC_RE.findall(ctx.content)


def table_of(name: str, classes: Mapping[str, ModelClass]) -> str | None:
    """The table Eloquent gives the class *name*, or ``None`` when it is not a model."""
    family = [classes[n] for n in lineage(name, classes)]
    root = family[-1].parents[0] if family[-1].parents else None
    if family[0].abstract or root not in _MODEL_ROOTS | _PIVOT_ROOTS:
        return None
    for cls in family:
        if cls.unread_table:
            return None
        if cls.table:
            return cls.table
    return conventional_table(name.rsplit("\\", 1)[-1], plural=root in _MODEL_ROOTS)


def conventional_table(cls: str, *, plural: bool = True) -> str:
    """Laravel's table of a class that names none: every capital starts a word."""
    snake = re.sub(r"(.)(?=[A-Z])", r"\1_", cls).lower()
    if not plural or snake.rsplit("_", 1)[-1] in _UNCOUNTABLE:
        return snake
    return pluralize(snake)


@dataclass
class _Reader(FileReader):
    """Reads one PHP file."""

    event_re = _EVENT_RE
    statement_end = ";"

    names: _Names
    cls: tuple[str, ...] = ()
    props: dict[str, Variable] = field(default_factory=dict)

    def _event(self, m: re.Match[str]) -> Variable | None:
        if m.group("cls"):
            self.cls = (self.names.full(m.group("cls")),)
            self.uses.variables.clear()
            self.props.clear()
        elif m.group("function"):
            self.uses.variables.clear()
        elif m.group("typed"):
            self._typed(m)
        else:
            return self._expression(m)
        return None

    def _typed(self, m: re.Match[str]) -> None:
        value = Variable((self.names.full(m.group("ref")),), Held.MODEL)
        self.uses.variables[m.group("typed")] = value
        if _PROPERTY_RE.search(self.ctx.content, max(0, m.start() - 24), m.start()):
            self.props[m.group("typed")] = value

    def _expression(self, m: re.Match[str]) -> Variable | None:
        text, at = self.ctx.content, m.start()
        if cls := m.group("ref") or m.group("own"):
            value, end = self.uses.on_class(self._model(cls), at, m.end())
        elif new := m.group("new"):
            value = Variable(self._model(new), Held.MODEL)
            value, end = self.uses.on_value(value, at, self._after_new(at, m.end()))
        else:
            held = self._held(m)
            if held is None:
                return None
            value, end = self.uses.on_value(held, at, m.end())
        if item := _AS_RE.match(text, end):
            loaded = value.held in (Held.MANY, Held.QUERY)
            self._bind(item.group(1), Variable(value.models, Held.MODEL) if loaded else None)
        return value

    def _held(self, m: re.Match[str]) -> Variable | None:
        if name := m.group("held"):
            return self.props.get(name)
        if m.group("var") == "this":
            return Variable(self.cls, Held.MODEL)
        return self.uses.variables.get(m.group("var"))

    def _model(self, ref: str) -> tuple[str, ...]:
        return self.cls if ref in ("self", "static") else (self.names.full(ref),)

    def _after_new(self, at: int, pos: int) -> int:
        """The position a chain on ``new X(...)`` starts at, past a ``(new X)``."""
        text = self.ctx.content
        if text[pos : pos + 1] == "(":
            pos = _after_call(text, pos + 1)
        before = text[max(0, at - 2) : at]
        wrapped = before.endswith("(") and not re.match(r"[\w)]", before)
        if wrapped and text[pos : pos + 1] == ")":
            pos += 1
        return pos


def _read(ctx: ScanContext) -> tuple[dict[str, ModelClass], list[ModelUse]]:
    names = _Names(ctx.content)
    reader = _Reader(ctx, Uses(ctx, GRAMMAR), names)
    return _classes(ctx.content, names), reader.read()


class EloquentCallsDialect:
    """Queries sent through a model of the repo."""

    name = "eloquent-calls"
    extensions = PHP
    requires = ("::", "->", " extends ")  # a call, or a model

    def repo_pass(self) -> ModelPass:
        return ModelPass("eloquent", _read, table_of, _shared_scopes)

    def extract(self, ctx: ScanContext) -> list[Contract]:
        """One file on its own (the extractor uses :meth:`repo_pass` instead)."""
        repo_pass = self.repo_pass()
        repo_pass.scan(ctx)
        return repo_pass.finish()
