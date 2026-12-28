"""Eloquent queries: ``User::where(...)->get()``, ``User::create([...])``, ``$user->save()``.

A consumer of the model's table for every statement a file sends through a model class,
through ``$this`` in a model, or through a variable, a parameter or a property that holds
a model or a query of one. The table is read from the model as Eloquent names it: its own
``$table`` or that of a class it extends, else the snake-case plural of its name. A table
the query joins by name is a consumer of its own, with the verb ``join``.

Ceilings: a relation (``$user->posts()->delete()``, ``with('posts')``) names no class and
is not read, nor is a model of a package or code inside a string. A query a function only
builds reads here. A record a parameter holds is taken for a stored one, and a new one that
is saved twice is only inserted. A variable given a different model on each branch keeps
at most the last one. A table named by a trait's ``getTable`` is not seen. A join is read
on a model whose own table is, and only when a plain string names what it joins.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import cache
from typing import TYPE_CHECKING

from repowise.core.ingestion.languages.php_same_namespace import php_name_qualifier

from ..langs import PHP
from .laravel_names import conventional_table, snake_studly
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
    either,
    lineage,
)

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


def _all(held: Held, names: str) -> dict[str, Held]:
    return dict.fromkeys(names.split(), held)


_READS = {
    **_all(Held.MODEL, "find findOrFail findOr first firstOrFail firstWhere firstOr sole"),
    **_all(Held.EITHER, "findOrNew firstOrNew"),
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

# A comment or string that never ends runs to the end of the file, so nothing is read twice.
_LITERAL_RE = re.compile(
    r"//[^\n]*|\#(?!\[)[^\n]*|/\*.*?(?:\*/|\Z)"
    r"|\"(?:[^\"\\]|\\.?)*+(?:\"|\Z)|'(?:[^'\\]|\\.?)*+(?:'|\Z)"
    r"|<<<[ \t]*([\"']?)(\w+)\1\n.*?(?:^[ \t]*\2\b|\Z)",
    re.DOTALL | re.MULTILINE,
)

_JOINED = r"\(\s*(?P<q>['\"])(?P<table>[\w.]+)(?:\s+as\s+\w+)?(?P=q)\s*"
_JOIN_RE = re.compile(_JOINED + ",", re.IGNORECASE)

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
    stores=frozenset({"save", "saveOrFail", "saveQuietly"}),
    or_else=frozenset({"??", "?:"}),
    leaves=frozenset(
        ["from", "fromSub", "fromRaw", "setTable", "setModel", "getConnection", "table"]
    ),
    literals=_LITERAL_RE,
    comments=("//", "#", "/*"),
    joins={
        **dict.fromkeys(("join", "leftJoin", "rightJoin"), _JOIN_RE),
        "crossJoin": re.compile(_JOINED + "[,)]", re.IGNORECASE),
    },
)

_CLASS_RE = re.compile(
    r"^[ \t]*(?P<mods>(?:(?:final|abstract|readonly)\s+){0,3})(?P<kind>class|trait|interface|enum)\s+"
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
    r"|(?<!->\$)(?<!::\$)(?P<assigned>(?:this->)?\w+)\s*(?:\?\?)?=(?![=>])\s*\(?(?:clone\s+)?"
    r"|(?P<var>\w+)(?=\s*(?:\?->|->|\s+as\s)))"
    # A class: the type of a parameter or property, or what a method is called on.
    rf"|(?<![\w\\$>:|&])(?:(?P<ref>{_REF})(?:(?:\|null)?\s+&?\$(?P<typed>\w+)|{_CALLED})"
    rf"|(?P<own>self|static){_CALLED}|new\s+(?P<new>{_REF}|self|static)\b"
    r"|(?P<function>function|fn)\b\s*+&?\s*+\w*+\s*+(?=\()"
    # `foreach (... as $k => $x)`, and `[$a, $b] =` or `list($a, $b) =`.
    r"|as\s+(?P<each>(?=[$\[&])[^){;]{1,200})\)"
    r"|(?:\[|list\s*\()(?P<several>[\[\]()\s\w$,=>&]{0,300}?)[\])]\s*=(?![=>])"
    r"|(?P<unnamed>(?<!:)class)(?=\s*[({]|\s+(?:extends|implements)\b)"
    r"|(?:class|trait|interface|enum)\s+(?P<cls>\w+)(?=(?:\s*:\s*\w+)?(?:\s+extends\s+[\w\\]+)?"
    r"(?:\s+implements\s[\w\\,\s]{1,1000})?\s*\{)))"
)
_PROPERTY_RE = re.compile(r"\b(?:public|protected|private|readonly)\s+\??$")
_NAME_RE = re.compile(r"\$(\w+)")
_EACH_RE = re.compile(r"(?:\$\w+\s*=>\s*)?&?\$(\w+)\s*$")
_BODY_RE = re.compile(r"\s*(?:use\s*\((?P<use>[^)]*)\)\s*)?(?::[\w\\|&?\s]+)?(?=\{)")
_ARGUMENTS_RE = re.compile(r"\s*(?=\()")
_VALUE_END_RE = re.compile(r"[,;()\[\]{}]")


def _classes(text: str, code: str, full: Callable[[str], str]) -> dict[str, ModelClass]:
    """The classes of *code*. *text* has its strings, at the same offsets."""
    out: dict[str, ModelClass] = {}
    heads = list(_CLASS_RE.finditer(code))
    for i, head in enumerate(heads):
        if head.group("kind") != "class":
            continue
        end = heads[i + 1].start() if i + 1 < len(heads) else len(code)
        body = code[head.end() : end]
        parent = head.group("parent")
        table = _TABLE_RE.search(text, head.end(), end) or TABLE_ATTRIBUTE_RE.search(
            text, heads[i - 1].end() if i else 0, head.start()
        )
        out[full(head.group("name"))] = ModelClass(
            parents=(full(parent),) if parent else (),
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


def _pivot_table(cls: str) -> str | None:
    """The table of a pivot class: singular, so a plural name is not read."""
    snake = snake_studly(cls)
    return snake if not snake.endswith("s") or snake.endswith("ss") else None


def _qualifier(ctx: ScanContext, code: str) -> Callable[[str], str]:
    """The full name of a class as this file writes it; the header is parsed on first use."""
    qualify = cache(lambda: php_name_qualifier(ctx.rel_path, code))
    return lambda name: qualify()(name)


@dataclass
class _Reader(FileReader):
    """Reads one PHP file."""

    event_re = _EVENT_RE
    statement_end = ";"
    keeps_re = re.compile(r"\$?[\w>-]+\s*\?\?=")

    #: The full name of a class the file writes.
    full: Callable[[str], str]
    cls: tuple[str, ...] = ()
    props: dict[str, Variable] = field(default_factory=dict)
    #: The functions and unnamed classes around the position: where each ends, and the
    #: variables, the class and its properties outside it.
    _around: list[tuple[int, dict[str, Variable], tuple[str, ...], dict[str, Variable]]] = field(
        default_factory=list
    )

    def _event(self, m: re.Match[str]) -> Variable | None:
        while self._around and self._around[-1][0] < m.start():
            _, self.uses.variables, self.cls, self.props = self._around.pop()
        if m.group("cls"):
            self.cls = (self.full(m.group("cls")),)
            self.uses.variables, self.props = {}, {}
        elif m.group("unnamed"):
            self._unnamed(m.end())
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

    def _set(self, name: str, at: int, value: Variable | None) -> None:
        prop = name.removeprefix("this->")
        if prop == name:
            super()._set(name, at, value)
        elif value is not None and prop in self.props:
            # It keeps the type it is declared with, and any method may have stored it.
            now = either(self.props[prop], value)
            if now is not None and now.held is Held.EITHER:
                self.props[prop] = now

    def _go_into(self, end: int, variables: dict[str, Variable]) -> None:
        self._around.append((end, self.uses.variables, self.cls, self.props))
        self.uses.variables = variables

    def _unnamed(self, pos: int) -> None:
        """Go into ``new class (...) extends X {``: no table of the repo is its own."""
        self._assign(None)
        code, closes = self.uses.code, self.uses.closes
        head = _ARGUMENTS_RE.match(code, pos)
        body = code.find("{", after_arguments(code, head.end(), closes) if head else pos)
        self._go_into(closes.get(body, len(code)), {})
        self.cls, self.props = (), {}

    def _enter(self, m: re.Match[str]) -> None:
        """Go into a function: its variables are its own, but for what a closure takes."""
        self._assign(None)
        code, closes, outer = self.uses.code, self.uses.closes, self.uses.variables
        after = closes.get(m.end(), len(code)) + 1
        params = set(_NAME_RE.findall(code, m.end(), after))
        if m.group("function") == "fn":
            end, inner = self._value_end(after), dict(outer)
        else:
            body = _BODY_RE.match(code, after)
            end = closes.get(body.end(), len(code)) if body else after
            taken = set(_NAME_RE.findall(body.group("use") or "")) if body else set()
            inner = {name: outer[name] for name in taken & outer.keys()}
        for name in params & inner.keys():
            del inner[name]
        self._go_into(end, inner)

    def _value_end(self, pos: int) -> int:
        """Where the expression at *pos* ends."""
        code, closes = self.uses.code, self.uses.closes
        while m := _VALUE_END_RE.search(code, pos):
            if m.group() not in "([{":
                return m.start()
            pos = closes.get(m.start(), len(code)) + 1
        return len(code)

    def _typed(self, m: re.Match[str]) -> None:
        value = Variable((self.full(m.group("ref")),), Held.MODEL)
        self.uses.variables[m.group("typed")] = value
        if _PROPERTY_RE.search(self.uses.code, max(0, m.start() - 24), m.start()):
            self.props[m.group("typed")] = value

    def _expression(self, m: re.Match[str]) -> Variable | None:
        at = m.start()
        if cls := m.group("ref") or m.group("own"):
            value, end = self.uses.on_class(self._model(cls), at, m.end())
        elif new := m.group("new"):
            value = Variable(self._model(new), Held.NEW)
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
        return self._variable(m.group("var"), m.start())

    def _model(self, ref: str) -> tuple[str, ...]:
        return self.cls if ref in ("self", "static") else (self.full(ref),)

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
    full = _qualifier(ctx, code)
    text = blanked(ctx.content, GRAMMAR, strings=False)
    return _classes(text, code, full), _Reader(Uses(code, text, GRAMMAR), full).read()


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
