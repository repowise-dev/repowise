"""Eloquent queries: ``User::where(...)->get()``, ``User::create([...])``, ``$user->save()``.

A consumer of the model's table for every statement a file sends through a model class,
through ``$this`` in a model, or through a variable, a parameter or a property that holds
a model or a query of one. The table is read from the model as Eloquent names it: its own
``$table`` or that of a class it extends, else the snake-case plural of its name.

Ceilings: a relation (``$user->posts()->delete()``, ``with('posts')``) names no class and
is not read, nor is a model of a package or code inside a string. A query a function only
builds reads here. A table named by a trait's ``getTable`` is not seen.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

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
    after_arguments,
    blanked,
    lineage,
)
from .names import plural_rules, pluralize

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


_PLURALS = plural_rules(
    "advice|aircraft|art|audio|baggage|butter|cattle|chassis|clothes|clothing|coal|compensation|"
    "corps|cotton|data|debris|deer|education|emoji|equipment|evidence|feedback|fish|flour|food|"
    "furniture|gold|headquarters|homework|information|innings|jeans|knowledge|leather|love|"
    "luggage|management|metadata|money|music|news|nexus|nutrition|offspring|oil|pants|patience|"
    "pokemon|police|polish|proceedings|progress|rain|recommended|related|research|rice|salmon|"
    "sand|scissors|series|sheep|silk|sms|soap|spam|species|staff|sugar|talent|traffic|travel|"
    "trivia|trousers|weather|wheat|wood|wool|[a-z]*ware|[a-z]*media",
    (r"((?:^|_)(?:atlas|canvas|gas|iris|lens))$", r"\1es"),
    (r"(alumn|bacill|cact|foc|fung|nucle|radi|stimul|syllab|termin)us$", r"\1i"),
    (r"(^|_)genus$", r"\1genera"),
    (r"us$", "uses"),
    (r"(buffal|her|potat|tomat|volcan|ech|domin|mott|tornad)o$", r"\1oes"),
    (r"criterion$", "criteria"),
    (r"(^|_)foot$", r"\1feet"),
    (r"(^|_)tooth$", r"\1teeth"),
    (r"((?:^|_)(?:lea|loa|thie))f$", r"\1ves"),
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

# No alternative can fail once its first character matched, so nothing is read twice.
_LITERAL_RE = re.compile(
    r"//[^\n]*|\#(?!\[)[^\n]*|/\*.*?(?:\*/|\Z)"
    r"|\"(?:[^\"\\]|\\.)*+(?:\"|\Z)|'(?:[^'\\]|\\.)*+(?:'|\Z)"
    r"|<<<[ \t]*([\"']?)(\w+)\1\n.*?(?:^[ \t]*\2\b|\Z)",
    re.DOTALL | re.MULTILINE,
)

GRAMMAR = ModelGrammar(
    link=re.compile(r"\s*(?:\?->|->|::)\s*(?P<name>[A-Za-z_]\w*)(?:\s*(?=\())?"),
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
    literals=_LITERAL_RE,
    comments=("//", "#", "/*"),
)

_NAMESPACE_RE = re.compile(r"^[ \t]*namespace\s+([\w\\]+)\s*[;{]", re.MULTILINE)
_USE_RE = re.compile(r"^use\s+(?!function\b|const\b)([\w\\]+)(?:\s+as\s+(\w+))?\s*;", re.MULTILINE)
_USE_GROUP_RE = re.compile(r"^use\s+([\w\\]+)\\\{([^}]{0,4000})\}", re.MULTILINE)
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
    r"(?=[$\\A-Z\[acefilnst])(?:"
    # A variable: read, given a value, or a property of the object.
    r"\$(?:this->(?P<held>\w+)(?=\s*(?:\?->|->|as\s))"
    r"|(?<!->\$)(?<!::\$)(?P<assigned>\w+)\s*(?:\?\?)?=(?![=>])\s*\(?(?:clone\s+)?"
    r"|(?P<var>\w+)(?=\s*(?:\?->|->|\s+as\s)))"
    # A class: the type of a parameter or property, or what a method is called on.
    rf"|(?<![\w\\$>:|&])(?:(?P<ref>{_REF})(?:(?:\|null)?\s+&?\$(?P<typed>\w+)|{_CALLED})"
    rf"|(?P<own>self|static){_CALLED}|new\s+(?P<new>{_REF}|self|static)\b"
    r"|(?P<function>function|fn)\b\s*&?\s*\w*\s*(?=\()"
    # `foreach (... as $k => $x)`, and `[$a, $b] =` or `list($a, $b) =`.
    r"|as\s+(?P<each>(?=[$\[&])[^){;]{1,200})\)"
    r"|(?:\[|list\s*\()(?P<several>[\[\]()\s\w$,=>&]{0,300}?)[\])]\s*=(?![=>])"
    r"|(?:class|trait|interface|enum)\s+(?P<cls>\w+)(?=(?:\s*:\s*\w+)?(?:\s+extends\s+[\w\\]+)?"
    r"(?:\s+implements\s+[\w\\,\s]+)?\s*\{)))"
)
_PROPERTY_RE = re.compile(r"\b(?:public|protected|private|readonly)\s+\??$")
_NAME_RE = re.compile(r"\$(\w+)")
_EACH_RE = re.compile(r"(?:\$\w+\s*=>\s*)?&?\$(\w+)\s*$")
_BODY_RE = re.compile(r"\s*(?:use\s*\((?P<use>[^)]*)\)\s*)?(?::[\w\\|&?\s]+)?(?=\{)")
_VALUE_END_RE = re.compile(r"[,;()\[\]{}]")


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


def _classes(text: str, code: str, names: _Names) -> dict[str, ModelClass]:
    """The classes of *code*. *text* has its strings, at the same offsets."""
    out: dict[str, ModelClass] = {}
    heads = list(_CLASS_RE.finditer(code))
    for i, head in enumerate(heads):
        if head.group("kind") != "class":
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(code)
        body = code[head.end() : end]
        parent = head.group("parent")
        table = TABLE_ATTRIBUTE_RE.search(text, heads[i - 1].end() if i else 0, head.start())
        table = table or _TABLE_RE.search(text, head.end(), end)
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
    cls_name = name.rsplit("\\", 1)[-1]
    return conventional_table(cls_name) if root in _MODEL_ROOTS else _pivot_table(cls_name)


def conventional_table(cls: str) -> str:
    """Laravel's table of a class that names none."""
    return pluralize(_snake(cls), _PLURALS)


def _pivot_table(cls: str) -> str | None:
    """The table of a pivot class: singular, so a plural name is not read."""
    snake = _snake(cls)
    return snake if not snake.endswith("s") or snake.endswith("ss") else None


def _snake(cls: str) -> str:
    """Every capital starts a word."""
    return re.sub(r"(.)(?=[A-Z])", r"\1_", cls).lower()


@dataclass
class _Reader(FileReader):
    """Reads one PHP file."""

    event_re = _EVENT_RE
    statement_end = ";"

    names: _Names
    cls: tuple[str, ...] = ()
    props: dict[str, Variable] = field(default_factory=dict)
    #: The functions around the position: where each ends, and the variables outside it.
    _functions: list[tuple[int, dict[str, Variable]]] = field(default_factory=list)

    def _event(self, m: re.Match[str]) -> Variable | None:
        while self._functions and self._functions[-1][0] < m.start():
            self.uses.variables = self._functions.pop()[1]
        if m.group("cls"):
            self.cls = (self.names.full(m.group("cls")),)
            self.uses.variables.clear()
            self.props.clear()
        elif m.group("function"):
            self._enter(m)
        elif m.group("each"):
            item = _EACH_RE.match(m.group("each"))
            self._forget(m.group("each"))
            if item:
                self._bind(item.group(1), self._looped(m.start()))
        elif m.group("several") is not None:
            self._forget(m.group("several"))
        elif m.group("typed"):
            self._typed(m)
        else:
            return self._expression(m)
        return None

    def _forget(self, names: str) -> None:
        for name in _NAME_RE.findall(names):
            self._bind(name, None)

    def _enter(self, m: re.Match[str]) -> None:
        """Go into a function: its variables are its own, but for what a closure takes."""
        code, closes, outer = self.uses.code, self.uses.closes, self.uses.variables
        after = closes.get(m.end(), len(code)) + 1
        params = set(_NAME_RE.findall(code, m.end(), after))
        if m.group("function") == "fn":
            end, taken = self._value_end(after), set(outer)
        else:
            body = _BODY_RE.match(code, after)
            end = closes.get(body.end(), len(code)) if body else after
            taken = set(_NAME_RE.findall(body.group("use") or "")) if body else set()
        self._functions.append((end, outer))
        self.uses.variables = {n: v for n, v in outer.items() if n in taken - params}

    def _value_end(self, pos: int) -> int:
        """Where the expression at *pos* ends."""
        code, closes = self.uses.code, self.uses.closes
        while m := _VALUE_END_RE.search(code, pos):
            if m.group() not in "([{":
                return m.start()
            pos = closes.get(m.start(), len(code)) + 1
        return len(code)

    def _typed(self, m: re.Match[str]) -> None:
        value = Variable((self.names.full(m.group("ref")),), Held.MODEL)
        self.uses.variables[m.group("typed")] = value
        if _PROPERTY_RE.search(self.uses.code, max(0, m.start() - 24), m.start()):
            self.props[m.group("typed")] = value

    def _expression(self, m: re.Match[str]) -> Variable | None:
        at = m.start()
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
        self._last = value, end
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
        text = self.uses.code
        pos = after_arguments(text, pos, self.uses.closes)
        before = text[max(0, at - 2) : at]
        wrapped = before.endswith("(") and not re.match(r"[\w)]", before)
        if wrapped and text[pos : pos + 1] == ")":
            pos += 1
        return pos


def _read(ctx: ScanContext) -> tuple[dict[str, ModelClass], list[ModelUse]]:
    code = blanked(ctx.content, GRAMMAR)
    names = _Names(code)
    text = blanked(ctx.content, GRAMMAR, strings=False)
    return _classes(text, code, names), _Reader(Uses(code, GRAMMAR), names).read()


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
