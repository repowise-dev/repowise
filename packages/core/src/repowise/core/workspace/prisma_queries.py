"""Statement sites of Prisma Client calls and literal SQL in TypeScript and JavaScript.

A Prisma query is one call on a model's delegate: ``prisma.user.findMany({...})``
(any receiver: ``this.prisma``, a transaction's ``tx``, ``ctx.db``). The call
sends its statements where it runs, so its sites sit in the function holding
it. What a statement will say is read off the argument object, against the
schema (:mod:`.prisma_models`), in the text Prisma 5, 6 and 7 write:

* a find selects every scalar column (``select`` / ``omit`` narrow it,
  ``_count`` makes it a call), ``WHERE`` tests the columns ``where`` names
  (a relation filter tests other tables: unread), plus Prisma's own ``1=1``;
* ``count`` and ``aggregate`` select through a subquery
  (``SELECT COUNT(*) FROM (SELECT ... WHERE ...) AS "sub"``), ``groupBy``
  selects calls;
* each relation ``include`` / ``select`` loads loads its target in a statement
  of its own (``WHERE target.fk IN (...)``), through the join table for an
  implicit many-to-many: sites on those tables in the same function;
* a write sends its own statement, may read its row's keys first, and with
  ``relationMode = "prisma"`` reads and writes the related rows itself.

A filter's columns are a closed set of what *may* be tested (a value
``undefined`` at run time drops its condition). An argument held in a
parameter is read at each caller of the function (up to three calls up), a
model held in one (``client[model].findMany``) too. What the reader cannot
read whole leaves open sites (``via="open"``) on every table the call may
reach, so those statements stay ambiguous, never named wrong: an argument
object built elsewhere, an ``include`` it cannot see, a nested write.

Literal SQL in these files (``$queryRaw`` tagged templates, ``$queryRawUnsafe``
text, and any SQL string or template in a function) is read as Python's
literal SQL is (:func:`.statement_sites.holed_sql_site`): whole only when the
send takes it as it is and no interpolation follows its table.
"""

from __future__ import annotations

import math
import posixpath
import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache, lru_cache, partial
from typing import Any

from repowise.core.evidence.statement_join import Clauses, Columns, StatementSite
from repowise.core.file_facts import text_digest

from .kept_sites import Asked, FileSites, KeptRead, Listener, SiteReads
from .prisma_models import PrismaModel, PrismaSchema, read_prisma_schema
from .unread_files import UnreadFiles

#: The files read for calls.
SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
#: Delegate methods and what each sends.
_OPS = {
    "findMany": "find",
    "findFirst": "find",
    "findFirstOrThrow": "find",
    "findUnique": "find",
    "findUniqueOrThrow": "find",
    "count": "count",
    "aggregate": "aggregate",
    "groupBy": "group",
    "create": "create",
    "createMany": "createMany",
    "createManyAndReturn": "createMany",
    "update": "update",
    "updateMany": "updateMany",
    "updateManyAndReturn": "updateMany",
    "upsert": "upsert",
    "delete": "delete",
    "deleteMany": "deleteMany",
}
_RAW_TAGGED = frozenset({"$queryRaw", "$executeRaw"})
_RAW_TEXT = frozenset({"$queryRawUnsafe", "$executeRawUnsafe"})
#: A file worth parsing: a delegate call, a raw query or SQL text.
PREFILTER_RE = re.compile(
    r"\.\s*(?:" + "|".join(sorted(_OPS)) + r")\s*\(|\$(?:query|execute)Raw"
    # A select list may hold quoted aliases (``as "id"``) and interpolations.
    r"|(?i:\bSELECT\s[\s\S]{0,4000}?\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\S+\s+SET\b|\bDELETE\s+FROM\b)"
)
_SQL_TEXT_RE = re.compile(
    r"(?i)^\s*\(*\s*(?:SELECT\s[\s\S]*\bFROM\b|INSERT\s+INTO\b|UPDATE\s+\S+\s+SET\b|DELETE\s+FROM\b)"
)
_FUNCTIONS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "function_expression",
        "function",
        "arrow_function",
        "method_definition",
        "generator_function",
    }
)
_WRAPPERS = frozenset(
    {
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "await_expression",
        "type_assertion",
    }
)
#: Up to this many children are listed rather than searched.
_FEW_CHILDREN = 8
#: Nodes kept with one file at most (:meth:`_File.holding`); past it they are looked for again.
_MAX_KEPT = 50_000
_MAX_HOPS = 3
_MAX_SCOPES = 64
#: A helper whose name more files than this hold is not followed to its
#: callers (``get``, ``list``): its arguments stay unknown. Ceiling: such a
#: helper's sites stay open instead of reading each caller.
_MAX_NAME_FILES = 200
#: Names looked for in every file before the words of all files are listed.
_FEW_NAMES = 20
#: Files whose words are listed on their own rather than with those of all files.
_FEW_FILES = 50
_UNREAD = "?"  # statement_join.UNREAD_FILTER


# ---------------------------------------------------------------------------
# Values: what an argument expression holds, as far as the code says
# ---------------------------------------------------------------------------


class _Unknown:
    def __repr__(self) -> str:
        return "UNKNOWN"


UNKNOWN: Any = _Unknown()


@dataclass
class Obj:
    """An object literal: its keys, the ones that may be missing, and whether
    keys the code does not show may be there too (``open``)."""

    props: dict[str, Any] = field(default_factory=dict)
    maybe: set[str] = field(default_factory=set)
    open: bool = False

    def get(self, key: str) -> Any:
        """The value at *key*: None when it is surely absent, UNKNOWN when it may be anything."""
        if key in self.props:
            return self.props[key]
        return UNKNOWN if self.open else None


@dataclass(frozen=True)
class Lit:
    value: object


@dataclass
class Arr:
    items: list[Any] | None  # None: elements the code does not show


# ---------------------------------------------------------------------------
# Files, functions and scopes
# ---------------------------------------------------------------------------


class _File:
    def __init__(self, path: str, text: str) -> None:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser.grammars import _get_language

        tag = "tsx" if path.lower().endswith((".tsx", ".jsx")) else "typescript"
        language = _get_language(tag) or _get_language("typescript")
        self.path = path
        self.source = text.encode("utf-8", "replace")
        self._language = language
        self.root = Parser(language).parse(self.source).root_node if language else None
        self._function_names: list[str | None] | None = None
        self._holding: dict[tuple[int, str], list[Any]] = {}
        self._kept = 0

    def text(self, node: Any) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def walk(self, names: Iterable[str] | None = None) -> Iterator[Any]:
        """The file's nodes in source order; with *names*, only those one of
        them starts in."""
        if self.root is None:
            return
        starts = self.starts(names, self.root) if names is not None else None
        yield from _holders(self.root, starts)

    def sql_literals(self) -> Iterator[Any]:
        """The nodes, in source order, that hold a word a SQL text starts with."""
        if self.root is not None:
            yield from _holders(self.root, [m.start() for m in _SQL_WORD_RE.finditer(self.source)])

    def starts(self, names: Iterable[str], within: Any) -> list[int] | None:
        """Where the bytes of *names* start in *within*, in order. Names are
        compared as the source writes them (:meth:`text`), so a node that names
        one spans such a place. None for an empty name (a node the parser filled
        in), which has no bytes to look for."""
        out: list[int] = []
        for name in names:
            if not name:
                return None
            word = name.encode("utf-8", "replace")
            at = self.source.find(word, within.start_byte, within.end_byte)
            while at >= 0:
                out.append(at)
                at = self.source.find(word, at + 1, within.end_byte)
        return sorted(out)

    def holding(self, name: str, within: Any) -> list[Any]:
        """The nodes under *within* that hold *name* (:func:`_walk`), looked for once."""
        key = (within.id, name)
        if (found := self._holding.get(key)) is None:
            found = list(_walk(within, self.starts((name,), within)))
            if self._kept + len(found) <= _MAX_KEPT:
                self._kept += len(found)
                self._holding[key] = found
        return found

    def function_names(self) -> list[str | None]:
        """The name of each function (:func:`_function_name`), read once: it may
        sit outside the function (``const list = () => ...``)."""
        if self._function_names is None:
            self._function_names = [_function_name(n, self) for n in self._functions()]
        return self._function_names

    def _functions(self) -> list[Any]:
        """Every function of the file, in no set order."""
        from tree_sitter import QueryCursor

        if self.root is None:
            return []
        query = _functions_query(self._language)
        return QueryCursor(query).captures(self.root).get("function", [])


@dataclass(frozen=True)
class _Scope:
    """Where an expression is read: its file, the function whose parameters
    *env* binds (``name -> (argument node, the caller's scope)``), or None
    when they are unknown."""

    file: _File
    fn: Any
    env: Mapping[str, tuple[Any, _Scope] | None] | None = None
    hops: int = 0


def _unwrap(node: Any) -> Any:
    while node is not None and node.type in _WRAPPERS:
        inner = [
            c
            for c in node.named_children
            if not c.type.endswith("type") and c.type != "type_identifier"
        ]
        node = inner[0] if inner else None
    return node


def _function_of(node: Any) -> Any:
    node = node.parent
    while node is not None and node.type not in _FUNCTIONS:
        node = node.parent
    return node


def _named_function_of(node: Any, file: _File) -> Any:
    """The innermost function holding *node* that callers can name: an
    anonymous callback (``$transaction(async (tx) => ...)``) runs inside it."""
    fn = _function_of(node)
    while fn is not None and _function_name(fn, file) is None:
        fn = _function_of(fn)
    return fn


def _function_name(fn: Any, file: _File) -> str | None:
    """A function's name as callers write it: its declaration, the variable or
    property it is assigned to, or its method name."""
    name = fn.child_by_field_name("name")
    if name is not None and fn.type != "function_expression":
        return file.text(name)
    parent = fn.parent
    while parent is not None and parent.type in _WRAPPERS:
        parent = parent.parent
    if parent is None:
        return file.text(name) if name is not None else None
    if parent.type == "variable_declarator":
        target = parent.child_by_field_name("name")
        return file.text(target) if target is not None and target.type == "identifier" else None
    if parent.type in ("pair", "public_field_definition", "field_definition"):
        key = parent.child_by_field_name("key") or parent.child_by_field_name("name")
        return file.text(key) if key is not None else None
    return file.text(name) if name is not None else None


def _params(fn: Any, file: _File) -> list[str | None]:
    """*fn*'s parameter names in the order calls pass them (None for a pattern)."""
    return [name for name, _default in _param_list(fn, file)]


def _param_list(fn: Any, file: _File) -> list[tuple[str | None, Any]]:
    """``(name, default value node)`` per parameter in call order; a pattern's
    name is None (TypeScript's ``this`` parameter and comments take no argument)."""
    params = fn.child_by_field_name("parameters")
    if params is None:
        single = fn.child_by_field_name("parameter")
        return [(file.text(single), None)] if single is not None else []
    out: list[tuple[str | None, Any]] = []
    for p in params.named_children:
        if p.type == "comment":
            continue
        target = p.child_by_field_name("pattern") if p.type.endswith("_parameter") else p
        default = p.child_by_field_name("value") if p.type.endswith("_parameter") else None
        if target is not None and target.type == "this":
            continue
        if target is not None and target.type == "assignment_pattern":
            default = target.child_by_field_name("right")
            target = target.child_by_field_name("left")
        name = file.text(target) if target is not None and target.type == "identifier" else None
        out.append((name, default))
    return out


def _pattern_names(fn: Any, file: _File) -> set[str]:
    """Names *fn*'s destructured parameters bind (``function f({ where })``)."""
    params = fn.child_by_field_name("parameters")
    out: set[str] = set()
    for p in params.named_children if params is not None else ():
        target = p.child_by_field_name("pattern") if p.type.endswith("_parameter") else p
        if target is not None and target.type in (
            "object_pattern",
            "array_pattern",
            "assignment_pattern",
        ):
            out |= {
                file.text(n)
                for n in _walk(target)
                if n.type in ("identifier", "shorthand_property_identifier_pattern")
            }
    return out


def _never_runs(fn: Any, file: _File, name: str, found: list[tuple[_File, Any]]) -> bool:
    """Whether *fn*, called by none of *found*, never runs in production."""
    # Called nowhere and handed on nowhere: production code never runs
    # it, unless a framework does (a route handler, a server action, a
    # default export, a method).
    dead = not found and fn.type != "method_definition" and not _entry(fn, file, name)
    return dead and fn.parent is not None and fn.parent.type != "pair"


def _arg_values(call: Any) -> list[Any] | None:
    """*call*'s argument nodes in order; None when it has none to read or spreads one."""
    args = call.child_by_field_name("arguments")
    if args is None or any(a.type == "spread_element" for a in args.named_children):
        return None
    return [a for a in args.named_children if a.type != "comment"]


def _env(
    params: list[str | None], values: list[Any], outer: _Scope
) -> dict[str, tuple[Any, _Scope] | None]:
    """Each named parameter's argument, read in *outer* (None when not passed)."""
    return {
        p: ((values[i], outer) if i < len(values) else None)
        for i, p in enumerate(params)
        if p is not None
    }


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


class _Reader:
    def __init__(
        self, schema: PrismaSchema, texts: Mapping[str, str], unread: Sequence[str] = ()
    ) -> None:
        self.schema = schema
        self.texts = texts
        #: The text of the files left out: one that says a helper's name may call it.
        self.unread = unread
        #: What each file's sites rest on in other files. Everything the reader looks up
        #: outside the file at hand goes through :meth:`file`, :meth:`holding`,
        #: :meth:`defined` or :meth:`callers`, which tell it.
        self.heard = Listener()
        self.files: dict[str, _File] = {}
        self.receivers: set[str] = set()
        #: The files each name looked for stands in (:meth:`holding`).
        self.looked_for: dict[str, list[str]] = {}
        self._words: dict[str, list[str]] | None = None
        self._modules: dict[tuple[str, str], list[str] | None] = {}
        self._stems = [(p, _stem(p)) for p in texts]
        self.tables = frozenset(m.table.lower() for m in schema.models.values() if m is not None)
        #: Whether the client runs code around its queries (:func:`_hooks`), in any file.
        self.hooked = any(map(_hooks, unread))

    def file(self, path: str) -> _File:
        self.heard.asked.files.add(path)
        if path not in self.files:
            self.files[path] = _File(path, self.texts[path])
        return self.files[path]

    # -- functions and callers ------------------------------------------------

    def holding(self, name: str) -> list[str]:
        """The code files that hold *name* as a word."""
        self.heard.asked.names.add(name)
        if name not in self.looked_for:
            # For a few names, looking through every file costs less than listing all words.
            if self._words is None and len(self.looked_for) < _FEW_NAMES:
                listed: Iterable[str] = self.texts
            else:
                # Every file that holds it is listed under it; a longer word (``éname``) may be too.
                listed = self.words().get(name, ()) if _WORD_RE.fullmatch(name) else self.texts
            self.looked_for[name] = [p for p in listed if _holds(self.texts[p], name)]
        return self.looked_for[name]

    def words(self) -> dict[str, list[str]]:
        """The code files each word stands in, in the order of the files."""
        if self._words is None:
            self._words = {}
            for path, text in self.texts.items():
                for word in set(_WORD_RE.findall(text)):
                    self._words.setdefault(word, []).append(path)
        return self._words

    def held(self, path: str, names: Collection[str]) -> set[str]:
        """Those of *names* the file at *path* holds, as :meth:`holding` finds them."""
        text = self.texts[path]
        listed = {name for name in names if not _WORD_RE.fullmatch(name)}
        listed |= names & set(_WORD_RE.findall(text))
        return {name for name in listed if _holds(text, name)}

    def saying(self, names: Iterable[str], paths: Collection[str]) -> set[str]:
        """Those of *paths* that hold one of *names*, as :meth:`words` splits them."""
        wanted = set(names)
        if self._words is None and len(paths) <= _FEW_FILES:
            return {p for p in paths if wanted & set(_WORD_RE.findall(self.texts[p]))}
        return {p for name in wanted for p in self.words().get(name, ())} & set(paths)

    def defined(self, name: str) -> list[str]:
        """The files of the functions called *name*, once per function."""
        return self.heard.once(("defined", name), lambda: self._defined(name))

    def _defined(self, name: str) -> list[str]:
        found: list[str] = []
        for path in self.holding(name):
            found += [path] * self.file(path).function_names().count(name)
        return found

    def _imported_from(
        self, file: _File, name: str, seen: frozenset[str] = frozenset()
    ) -> str | None:
        """The module spec *file* imports *name* from (named, default or
        namespace), or the one of the import a ``const { name } = mod``
        destructures; None when it does not import it, or when the names lead
        back to one of *seen*, those already followed (``const { Q } = Q``)."""
        if file.root is None or name in seen:
            return None
        for stmt in file.root.named_children:
            if stmt.type == "import_statement":
                spec = _import_spec(file, stmt, name)
                if spec is not None:
                    return spec
            elif stmt.type == "lexical_declaration":
                module = _destructured_from(file, stmt, name)
                if module is not None:
                    return self._imported_from(file, module, seen | {name})
        return None

    def _resolves(self, importer: str, spec: str, target: str, depth: int = 0) -> bool:
        """Whether module *spec* imported in *importer* is *target*'s file, or a
        file re-exporting from it (``export * from './x'``, one barrel deep each)."""
        if depth > 3:
            return False
        # Every call of a helper asks again for the same few modules.
        key = (posixpath.dirname(importer), spec)
        if key not in self._modules:
            self._modules[key] = self._module_files(*key)
        files = self._modules[key]
        if files is None:
            return False  # a package
        return any(path == target or self._reexports(path, target, depth) for path in files)

    def _module_files(self, folder: str, spec: str) -> list[str] | None:
        """The files module *spec* imported in *folder* may name; None for a package."""
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(folder, spec))
            return [p for p, stem in self._stems if stem in (base, f"{base}/index")]
        # A path alias (``@/lib/prisma``, ``~/server/db``): the files it may name.
        rest = re.sub(r"^[@~#][^/]*/", "", spec)
        if rest == spec and not spec.startswith(("src/", "app/", "lib/")):
            return None
        return [
            p
            for p, stem in self._stems
            if stem.endswith((f"/{rest}", f"/{rest}/index")) or stem == rest
        ]

    def _reexports(self, path: str, target: str, depth: int) -> bool:
        """Whether *path* re-exports from a module that is *target*'s file."""
        file = self.file(path)
        if file.root is None:
            return False
        for stmt in file.root.named_children:
            source = stmt.child_by_field_name("source") if stmt.type == "export_statement" else None
            if source is not None and self._resolves(
                path, file.text(source)[1:-1], target, depth + 1
            ):
                return True
        return False

    def _calls_it(
        self, file: _File, call: Any, name: str, target: str, method: bool
    ) -> bool | None:
        """Whether *call* (by the name of the function in *target*) calls that
        function: True, False (another one), None (it cannot tell). A module
        function is reached through an import (or in its own file); *method*:
        the function is a method, which any receiver may hold."""
        callee = _unwrap(call.child_by_field_name("function"))
        if callee.type == "member_expression":
            root = _unwrap(callee.child_by_field_name("object"))
            if root is not None and root.type == "this":
                return file.path == target
            spec = (
                self._imported_from(file, file.text(root))
                if root is not None and root.type == "identifier"
                else None
            )
            if spec is None:
                return None if method else False
            # An instance a module exports may hold the method: never "another one".
            return True if self._resolves(file.path, spec, target) else (None if method else False)
        spec = self._imported_from(file, name)
        if spec is None:
            return file.path == target
        return self._resolves(file.path, spec, target)

    def callers(self, name: str) -> list[tuple[_File, Any]] | None:
        """The calls of helper *name* in production code (``name(...)``,
        ``x.name(...)``, or an alias it is imported under); None when the code
        also hands it on by reference (``wrap(name)``, ``{ run: name }``),
        so it may run with arguments no call shows."""
        self.heard.asked.helpers.add(name)
        return self.heard.once(("callers", name), lambda: self._find_callers(name))

    def _find_callers(self, name: str) -> list[tuple[_File, Any]] | None:
        if any(name in text for text in self.unread):
            return None
        found: list[tuple[_File, Any]] = []
        for path in self.holding(name):
            file = self.file(path)
            names = {name} | _aliases(file, name)
            for node in file.walk(names):
                if node.type == "call_expression":
                    if _called_name(node, file) in names:
                        found.append((file, node))
                elif _references(node, file, names):
                    return None
        return found

    def scopes(self, file: _File, fn: Any, hops: int = 0) -> list[_Scope]:
        """The ways *fn*'s parameters may be bound: one per call of it (each in
        its caller's own scopes); one unknown scope when a call cannot be read,
        the function has no readable callers, or the hops run out."""
        unknown = [_Scope(file, fn, None, hops)]
        named = self._named_callers(file, fn, hops)
        if named is None:
            return unknown
        name, defined, found = named
        calls = self._placed_calls(file, fn, name, defined, found)
        if calls is None or defined.count(file.path) > 1:
            return unknown
        if not calls:
            return [] if _never_runs(fn, file, name, found) else unknown
        return self._bound_scopes(file, fn, calls, hops) or unknown

    def _named_callers(
        self, file: _File, fn: Any, hops: int
    ) -> tuple[str, list[str], list[tuple[_File, Any]]] | None:
        """``(name, files defining it, calls of it)`` for *fn*; None when its
        callers are not followed (no name, too common a name, out of hops,
        handed on by reference)."""
        if fn is None or hops >= _MAX_HOPS:
            return None
        name = _function_name(fn, file)
        if not name or len(self.holding(name)) > _MAX_NAME_FILES:
            return None
        defined = self.defined(name)
        found = self.callers(name)
        if not defined or found is None:
            return None
        return name, defined, found

    def _placed_calls(
        self,
        file: _File,
        fn: Any,
        name: str,
        defined: list[str],
        found: list[tuple[_File, Any]],
    ) -> list[tuple[_File, Any]] | None:
        """The calls in *found* that call *fn*; None when one it cannot place
        may be *fn*'s."""
        method = fn.type == "method_definition" or (
            fn.parent is not None and fn.parent.type in ("pair", "public_field_definition")
        )
        calls = []
        for caller_file, call in found:
            member = _unwrap(call.child_by_field_name("function")).type == "member_expression"
            # A unique name places a plain call; ``x.name(...)`` reaches a module
            # function only through an import (``db.name``), never a method of x.
            unsure = len(defined) > 1 or (member and not method)
            ours = self._calls_it(caller_file, call, name, file.path, method) if unsure else True
            if ours is None and defined.count(file.path) == 1:
                return None  # a call it cannot place may be this function's
            if ours:
                calls.append((caller_file, call))
        return calls

    def _bound_scopes(
        self, file: _File, fn: Any, calls: list[tuple[_File, Any]], hops: int
    ) -> list[_Scope] | None:
        """One scope per way each of *calls* binds *fn*'s parameters; None when
        a call's arguments cannot be read or the scopes run over the cap."""
        params = _params(fn, file)
        out: list[_Scope] = []
        for caller_file, call in calls:
            values = _arg_values(call)
            if values is None:
                return None
            for outer in self._outer_scopes(caller_file, call, values, hops):
                out.append(_Scope(file, fn, _env(params, values, outer), hops))
                if len(out) > _MAX_SCOPES:
                    return None
        return out

    def _outer_scopes(
        self, caller_file: _File, call: Any, values: list[Any], hops: int
    ) -> list[_Scope]:
        """The scopes *call*'s arguments are read in: its caller's own, once
        an argument depends on the caller's parameters."""
        caller = _named_function_of(call, caller_file)
        outers = [_Scope(caller_file, caller, None, hops + 1)]
        if any(_depends(self.value(v, outers[0])) for v in values):
            outers = self.scopes(caller_file, caller, hops + 1)
        return outers

    # -- values -----------------------------------------------------------------

    def value(self, node: Any, scope: _Scope, depth: int = 0) -> Any:
        node = _unwrap(node)
        if node is None or depth > 12:
            return UNKNOWN
        kind = node.type
        if kind == "object":
            return self._object(node, scope, depth)
        if kind in ("string", "number", "true", "false", "null", "undefined"):
            return Lit(_literal(node, scope.file))
        if kind == "template_string":
            subs = [c for c in node.named_children if c.type == "template_substitution"]
            return Lit(scope.file.text(node)[1:-1]) if not subs else UNKNOWN
        if kind == "array":
            items = []
            for c in node.named_children:
                if c.type == "spread_element":
                    return Arr(None)
                items.append(self.value(c, scope, depth + 1))
            return Arr(items)
        if kind == "identifier":
            return self._name(node, scope, depth)
        if kind == "member_expression":
            base = self.value(node.child_by_field_name("object"), scope, depth + 1)
            prop = node.child_by_field_name("property")
            if isinstance(base, Obj) and prop is not None:
                got = base.get(scope.file.text(prop))
                return Lit(None) if got is None else got
            return UNKNOWN
        return UNKNOWN

    def _object(self, node: Any, scope: _Scope, depth: int) -> Obj:
        out = Obj()
        for child in node.named_children:
            if child.type == "pair":
                key = _key(child.child_by_field_name("key"), scope.file)
                if key is None:
                    out.open = True
                    continue
                out.props[key] = self.value(child.child_by_field_name("value"), scope, depth + 1)
                out.maybe.discard(key)
            elif child.type == "shorthand_property_identifier":
                key = scope.file.text(child)
                out.props[key] = self._name(child, scope, depth)
                out.maybe.discard(key)
            elif child.type == "spread_element":
                inner = child.named_children[0] if child.named_children else None
                _spread(out, self._spread_value(inner, scope, depth), optional=False)
            elif child.type == "method_definition":
                name = child.child_by_field_name("name")
                if name is not None:
                    out.props[scope.file.text(name)] = UNKNOWN
            elif child.type != "comment":
                out.open = True
        return out

    def _spread_value(self, node: Any, scope: _Scope, depth: int) -> Any:
        """A spread's value; ``cond && {...}`` and ``cond ? {...} : {...}`` give
        their objects as optional (a list of alternatives)."""
        node = _unwrap(node)
        if node is None:
            return UNKNOWN
        if node.type == "binary_expression":
            op = node.child_by_field_name("operator")
            if op is not None and scope.file.text(op) in ("&&", "||", "??"):
                right = self.value(node.child_by_field_name("right"), scope, depth + 1)
                if scope.file.text(op) == "&&":
                    return [right]
                return [self.value(node.child_by_field_name("left"), scope, depth + 1), right]
        if node.type == "ternary_expression":
            return [
                self.value(node.child_by_field_name("consequence"), scope, depth + 1),
                self.value(node.child_by_field_name("alternative"), scope, depth + 1),
            ]
        return self.value(node, scope, depth + 1)

    def _name(self, node: Any, scope: _Scope, depth: int) -> Any:
        """An identifier's value: a parameter of the scope's function (from the
        caller), else a ``const`` (or a ``let`` never assigned again) declared
        in an enclosing function or the module before it is read."""
        name = scope.file.text(node)
        if name == "undefined":
            return Lit(None)
        fn = _function_of(node)
        while True:
            if fn is not None:
                if name in _pattern_names(fn, scope.file):
                    return UNKNOWN
                params = dict(_param_list(fn, scope.file))
                if name in params:
                    return self._param(fn, name, params[name], scope, depth)
            declared = _declaration(
                fn if fn is not None else scope.file.root, name, scope.file, node
            )
            if declared is _ASSIGNED:
                return UNKNOWN
            if declared is not None:
                return self._declared(declared, scope, depth)
            if fn is None:
                return UNKNOWN
            fn = _function_of(fn)

    def _param(self, fn: Any, name: str, default: Any, scope: _Scope, depth: int) -> Any:
        """Parameter *name*'s value: the caller's argument when *scope* binds
        *fn*'s parameters, else UNKNOWN."""
        if fn != scope.fn or scope.env is None:
            return UNKNOWN
        bound = scope.env.get(name)
        if bound is None:
            # Not passed: its default, else undefined.
            return self.value(default, scope, depth + 1) if default is not None else Lit(None)
        arg, outer = bound
        return self.value(arg, outer, depth + 1)

    def _declared(self, declared: Any, scope: _Scope, depth: int) -> Any:
        """A declaration's value, with the keys later set on it as optional."""
        value_node, added = declared
        value = self.value(value_node, scope, depth + 1)
        if not added:
            return value
        if not isinstance(value, Obj):
            return UNKNOWN
        value = Obj(dict(value.props), set(value.maybe), value.open)
        for key, assigned in added:
            _spread(value, [Obj({key: self.value(assigned, scope, depth + 1)})], optional=True)
        return value

    # -- calls ------------------------------------------------------------------

    def model_call(self, node: Any, file: _File) -> tuple[Any, str, Any] | None:
        """``(delegate expression, op, receiver)`` for ``recv.<delegate>.<op>(...)``."""
        callee = _unwrap(node.child_by_field_name("function"))
        if callee is None or callee.type != "member_expression":
            return None
        prop = callee.child_by_field_name("property")
        op = file.text(prop) if prop is not None else ""
        holder = _unwrap(callee.child_by_field_name("object"))
        if op not in _OPS or holder is None:
            return None
        if holder.type == "member_expression":
            delegate = holder.child_by_field_name("property")
            if delegate is None or not self.schema.delegate(file.text(delegate))[0]:
                return None
            return delegate, op, holder.child_by_field_name("object")
        if holder.type == "subscript_expression":
            return holder.child_by_field_name("index"), op, holder.child_by_field_name("object")
        return None

    def calls(self, path: str) -> list[tuple[Any, tuple[Any, str, Any]]]:
        """The delegate calls of the file at *path*."""
        file = self.file(path)
        return [
            (node, call)
            for node in file.walk(_OPS)
            if node.type == "call_expression" and (call := self.model_call(node, file)) is not None
        ]

    def taught(self, path: str, calls: list[tuple[Any, tuple[Any, str, Any]]]) -> frozenset[str]:
        """The receivers of the named delegates among a file's *calls*
        (``prisma``, ``tx``, ``this.prisma``): each is a client."""
        file = self.file(path)
        return frozenset(
            file.text(receiver)
            for _, (delegate, _op, receiver) in calls
            if delegate.type == "property_identifier"
        )

    def sites(
        self, path: str, calls: list[tuple[Any, tuple[Any, str, Any]]]
    ) -> list[StatementSite]:
        """The file's sites, once every file's :meth:`calls` taught the receivers."""
        file = self.file(path)
        out: list[StatementSite] = []
        whole_texts: set[int] = set()
        for node in file.walk(_RAW_TAGGED | _RAW_TEXT):
            if node.type == "call_expression":
                out.extend(self._raw(node, file, whole_texts))
        for node, (delegate, op, recv) in calls:
            if delegate.type != "property_identifier" and file.text(recv) not in self.receivers:
                continue  # ``handlers[kind].create(...)``: not a client's
            out.extend(self._model_sites(node, file, delegate, op))
        out.extend(self._sql_texts(file, whole_texts))
        return out

    def _model_sites(self, node: Any, file: _File, delegate: Any, op: str) -> list[StatementSite]:
        line = node.start_point[0] + 1
        args = node.child_by_field_name("arguments")
        first = (
            next((a for a in args.named_children if a.type != "comment"), None) if args else None
        )
        out: list[StatementSite] = []
        for scope in self._call_scopes(node, file, delegate, first):
            out.extend(self._scope_sites(file, line, delegate, op, first, scope))
        # The helper holds the sites of every caller's model, and one run sends one of them.
        if delegate.type == "property_identifier" or not _depends(
            self.value(delegate, _Scope(file, _named_function_of(node, file), None))
        ):
            return out
        return [replace(s, via="passed") if s.via == "model" else s for s in out]

    def _call_scopes(self, node: Any, file: _File, delegate: Any, first: Any) -> list[_Scope]:
        """The scopes a call is read in: its function's own, or one per caller
        when its model or arguments depend on the function's parameters."""
        base = _Scope(file, _named_function_of(node, file), None)
        named = delegate.type == "property_identifier"
        probe_model = self.value(delegate, base) if not named else Lit(file.text(delegate))
        probe_args = self.value(first, base) if first is not None else Obj()
        if _depends(probe_model) or _depends(probe_args):
            return self.scopes(file, base.fn)
        return [base]

    def _scope_sites(
        self, file: _File, line: int, delegate: Any, op: str, first: Any, scope: _Scope
    ) -> list[StatementSite]:
        """A call's sites with its model and arguments read in *scope*."""
        named = delegate.type == "property_identifier"
        model_val = Lit(file.text(delegate)) if named else self.value(delegate, scope)
        args_val = self.value(first, scope) if first is not None else Obj()
        model = None
        if isinstance(model_val, Lit) and isinstance(model_val.value, str):
            known, model = self.schema.delegate(model_val.value)
            if not known:
                return []  # not a model of this schema: not a Prisma call
        if model is None:
            return [_open(file.path, line, None, None, "select" if _OPS[op] in _READS else None)]
        return _Call(self.schema, model, file.path, line, self.hooked).sites(_OPS[op], args_val)

    def escapes(self, path: str) -> list[StatementSite]:
        """``recv.<delegate>`` handed on, not called (``repo = prisma.user``),
        or destructured (``const { user } = prisma``): any query on what it
        reaches may come from here."""
        file = self.file(path)
        out: list[StatementSite] = []
        for node in file.walk(self.receivers):
            if node.type == "variable_declarator":
                out += self._destructured(file, node)
            elif node.type == "member_expression":
                out += self._handed_on(file, node)
        return out

    def _destructured(self, file: _File, node: Any) -> list[StatementSite]:
        """Open sites of the delegates ``const { user } = prisma`` takes out."""
        pattern = node.child_by_field_name("name")
        value = _unwrap(node.child_by_field_name("value"))
        if (
            pattern is None
            or pattern.type != "object_pattern"
            or value is None
            or file.text(value) not in self.receivers
        ):
            return []
        line = node.start_point[0] + 1
        out: list[StatementSite] = []
        for key in _walk(pattern):
            if key.type not in ("shorthand_property_identifier_pattern", "property_identifier"):
                continue
            known, model = self.schema.delegate(file.text(key))
            if known:
                out += self._delegate_opens(file.path, line, model)
        return out

    def _handed_on(self, file: _File, node: Any) -> list[StatementSite]:
        """Open sites of ``recv.<delegate>`` read but not called."""
        prop = node.child_by_field_name("property")
        recv = node.child_by_field_name("object")
        if prop is None or recv is None or file.text(recv) not in self.receivers:
            return []
        known, model = self.schema.delegate(file.text(prop))
        if not known or _calls_op(node, file) or _in_type(node):
            return []
        return self._delegate_opens(file.path, node.start_point[0] + 1, model)

    def _delegate_opens(
        self, path: str, line: int, model: PrismaModel | None
    ) -> list[StatementSite]:
        """Open sites of any query a delegate may send (any table for a model
        two files declare differently)."""
        if model is None:
            return [_open(path, line, None, None)]
        return _opens(self.schema, model, path, line, reads=True, writes=True)

    def _raw(self, node: Any, file: _File, whole_texts: set[int]) -> list[StatementSite]:
        callee = _unwrap(node.child_by_field_name("function"))
        if callee is None or callee.type != "member_expression":
            return []
        prop = callee.child_by_field_name("property")
        name = file.text(prop) if prop is not None else ""
        args = node.child_by_field_name("arguments")
        if args is None:
            return []
        if name in _RAW_TAGGED and args.type == "template_string":
            whole_texts.add(args.id)
            site = _text_site(file, args, whole=True, tables=self.tables)
            return [site] if site is not None else []
        if name in _RAW_TEXT:
            first = next((a for a in args.named_children if a.type != "comment"), None)
            first = _unwrap(first)
            if first is not None and first.type in ("string", "template_string"):
                whole_texts.add(first.id)
                site = _text_site(file, first, whole=True, tables=self.tables)
                return [site] if site is not None else []
        return []

    def v8_chains(self, path: str) -> list[StatementSite]:
        """Prisma 8's query builder (``db.orm.public.User.where(...).all()``,
        ``db.sql.public.user``): its text (one statement per read, includes
        joined in) is not read, so each chain leaves the tables its model
        reaches open and none of its statements is named."""
        file = self.file(path)
        out: list[StatementSite] = []
        lines: set[int] = set()
        for node in file.walk(_V8_ROOTS):
            if node.type != "member_expression" or _in_type(node):
                continue
            model = self._v8_model(node, file)
            line = node.start_point[0] + 1
            if model is not None and line not in lines:
                lines.add(line)
                out += _opens(self.schema, model, file.path, line, reads=True, writes=True)
        return out

    def _v8_model(self, node: Any, file: _File) -> PrismaModel | None:
        """The model of ``<x>.orm.<namespace>.<Model>`` (or ``.sql.<ns>.<table>``)."""
        prop = node.child_by_field_name("property")
        ns = _unwrap(node.child_by_field_name("object"))
        if prop is None or ns is None or ns.type != "member_expression":
            return None
        root = _unwrap(ns.child_by_field_name("object"))
        kind = (
            root.child_by_field_name("property")
            if root is not None and root.type == "member_expression"
            else None
        )
        if kind is None or file.text(kind) not in _V8_ROOTS:
            return None
        name = file.text(prop)
        for model in self.schema.models.values():
            if model is not None and name in (model.name, model.table):
                return model
        return None

    def constants(self, unread: UnreadFiles) -> list[StatementSite]:
        """SQL held in a module-level constant (``const Q = `SELECT ...```):
        a site where a function of its module, or one importing it, reads it."""
        out: list[StatementSite] = []
        for name, places in sorted(self._sql_constants(unread).items()):
            for path in self.holding(name):
                with unread.reading(path):
                    out += self._constant_reads(path, name, places)
        return out

    def _sql_constants(self, unread: UnreadFiles) -> dict[str, list[tuple[str, Any]]]:
        """``name -> [(path, string node)]`` of the module-level string constants."""
        held: dict[str, list[tuple[str, Any]]] = {}
        for path, text in self.texts.items():
            if not _SQL_CONST_RE.search(text):
                continue
            with unread.reading(path):
                file = self.file(path)
                for stmt in file.root.named_children if file.root is not None else ():
                    for name, value in _string_constants(file, stmt):
                        held.setdefault(name, []).append((path, value))
        return held

    def _constant_reads(
        self, path: str, name: str, places: list[tuple[str, Any]]
    ) -> list[StatementSite]:
        """A site per read of constant *name* inside a function of file *path*,
        where it sees exactly one of its *places*."""
        file = self.file(path)
        held = self._held_value(file, name, places)
        if held is None:
            return []
        out: list[StatementSite] = []
        source = self.file(held[0])
        for node in file.walk((name,)):
            if node.type != "identifier" or file.text(node) != name or _function_of(node) is None:
                continue
            site = _text_site(source, held[1], whole=False, tables=self.tables)
            if site is not None:
                out.append(
                    replace(site, file_path=path, line=node.start_point[0] + 1, via="constant")
                )
        return out

    def _held_value(
        self, file: _File, name: str, places: list[tuple[str, Any]]
    ) -> tuple[str, Any] | None:
        """``(path, string node)`` of the one constant *name* in *file* reads:
        the one it imports, else its own; None when that is not exactly one."""
        spec = self._imported_from(file, name)
        if spec is None:
            values = [v for p, v in places if p == file.path]
        else:
            values = [v for p, v in places if self._resolves(file.path, spec, p)]
        if len(values) != 1:
            return None
        return next((p, v) for p, v in places if v is values[0])

    def _sql_texts(self, file: _File, whole_texts: set[int]) -> list[StatementSite]:
        """SQL in a string or template literal inside a function: what it sends at least."""
        out = []
        for node in file.sql_literals():
            if node.type not in ("string", "template_string") or node.id in whole_texts:
                continue
            if _function_of(node) is None:
                continue
            site = _text_site(file, node, whole=False, tables=self.tables)
            if site is not None:
                out.append(site)
        return out


def _in_type(node: Any) -> bool:
    """Whether *node* sits in a type (``typeof prisma.user``), which sends nothing."""
    parent = node.parent
    while parent is not None:
        if "type" in parent.type and parent.type not in ("as_expression", "satisfies_expression"):
            return True
        if parent.type in _FUNCTIONS or parent.type.endswith("statement"):
            return False
        parent = parent.parent
    return False


def _calls_op(node: Any, file: _File) -> bool:
    """Whether ``recv.<delegate>`` *node* is followed by a delegate method (``.findMany``)."""
    parent = node.parent
    if parent is None or parent.type != "member_expression":
        return False
    outer = parent.child_by_field_name("property")
    return outer is not None and file.text(outer) in _OPS


def _called_name(call: Any, file: _File) -> str | None:
    callee = _unwrap(call.child_by_field_name("function"))
    if callee is None:
        return None
    if callee.type == "identifier":
        return file.text(callee)
    if callee.type == "member_expression":
        prop = callee.child_by_field_name("property")
        return file.text(prop) if prop is not None else None
    return None


def _aliases(file: _File, name: str) -> set[str]:
    """The names *file* imports *name* under (``import { list as ls }``)."""
    out = set()
    for node in file.walk((name,)):
        if node.type == "import_specifier":
            orig = node.child_by_field_name("name")
            alias = node.child_by_field_name("alias")
            if orig is not None and alias is not None and file.text(orig) == name:
                out.add(file.text(alias))
    return out


def _string_constants(file: _File, stmt: Any) -> list[tuple[str, Any]]:
    """``(name, string node)`` per string constant module statement *stmt*
    declares (exported or not)."""
    decl = stmt.child_by_field_name("declaration") if stmt.type == "export_statement" else stmt
    if decl is None or decl.type != "lexical_declaration":
        return []
    out = []
    for d in decl.named_children:
        name, value = d.child_by_field_name("name"), _unwrap(d.child_by_field_name("value"))
        if name is not None and value is not None and value.type in ("string", "template_string"):
            out.append((file.text(name), value))
    return out


def _import_spec(file: _File, stmt: Any, name: str) -> str | None:
    """The module spec import statement *stmt* binds *name* from (named,
    default or namespace); None when it does not bind it."""
    source = stmt.child_by_field_name("source")
    clause = next((c for c in stmt.named_children if c.type == "import_clause"), None)
    if source is None or clause is None:
        return None
    for node in _walk(clause):
        if _binds(node, file, name):
            return file.text(source)[1:-1]
    return None


def _binds(node: Any, file: _File, name: str) -> bool:
    """Whether import clause part *node* binds *name*."""
    if node.type == "import_specifier":
        bound = node.child_by_field_name("alias") or node.child_by_field_name("name")
        return bound is not None and file.text(bound) == name
    return (
        node.type == "identifier"
        and node.parent.type in ("import_clause", "namespace_import")
        and file.text(node) == name
    )


def _destructured_from(file: _File, stmt: Any, name: str) -> str | None:
    """The identifier a ``const { name } = mod`` in *stmt* destructures *name* from."""
    for decl in stmt.named_children:
        pattern = decl.child_by_field_name("name")
        value = _unwrap(decl.child_by_field_name("value"))
        if pattern is None or pattern.type != "object_pattern" or value is None:
            continue
        if value.type == "identifier" and any(file.text(c) == name for c in pattern.named_children):
            return file.text(value)
    return None


#: Where a name is declared, imported, exported or destructured, not handed on.
_BINDING_PARENTS = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "method_definition",
        "import_specifier",
        "export_specifier",
        "namespace_import",
        "import_clause",
        "public_field_definition",
        "field_definition",
        "method_signature",
        "abstract_method_signature",
    }
)


def _references(node: Any, file: _File, names: set[str]) -> bool:
    """Whether *node* reads one of *names* other than to call it: a value handed
    on. A declaration, an import or export, a destructuring, a type, an object
    the module exports (``export default { pagedQuery }``) or a key are not."""
    if node.type not in ("identifier", "property_identifier", "shorthand_property_identifier"):
        return False
    if file.text(node) not in names:
        return False
    parent = node.parent
    if parent is None or parent.type in _BINDING_PARENTS or _in_type(node):
        return False
    if _declared_name(node, parent):
        return False
    return _passed_on(node, parent)


def _declared_name(node: Any, parent: Any) -> bool:
    """Whether *node* is the name a declarator declares or a pair's key."""
    if parent.type == "variable_declarator" and parent.child_by_field_name("name") == node:
        return True
    return parent.type == "pair" and parent.child_by_field_name("key") == node


def _passed_on(node: Any, parent: Any) -> bool:
    """Whether *node*, under *parent*, is a value handed on rather than called
    or a key of an object the module exports."""
    if parent.type == "member_expression" and parent.child_by_field_name("property") == node:
        call = parent.parent
        # ``x.name`` read, not called
        return not (
            call is not None
            and call.type == "call_expression"
            and call.child_by_field_name("function") == parent
        )
    if parent.type == "call_expression" and parent.child_by_field_name("function") == node:
        return False
    if node.type == "shorthand_property_identifier":
        return not _exported_object(parent)
    return True


def _exported_object(obj: Any) -> bool:
    """Whether object *obj* is what an ``export`` statement exports."""
    holder = obj.parent if obj is not None else None
    while holder is not None and holder.type in _WRAPPERS:
        holder = holder.parent
    return holder is not None and holder.type == "export_statement"


#: Names frameworks call by convention (Next.js, Remix, SvelteKit, handlers).
_ENTRY_NAMES = frozenset(
    {
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "HEAD",
        "OPTIONS",
        "handler",
        "loader",
        "action",
        "middleware",
        "load",
        "getServerSideProps",
        "getStaticProps",
        "getStaticPaths",
        "generateMetadata",
        "generateStaticParams",
        "default",
        "main",
    }
)
#: Files whose exports a framework runs (routes, pages, server actions, API handlers).
_ENTRY_FILE_RE = re.compile(
    r"(?:^|/)(?:pages|api|routes|actions)/|(?:^|/)(?:route|page|layout|middleware|actions?)\.[cm]?[jt]sx?$"
)


def _entry(fn: Any, file: _File, name: str) -> bool:
    """Whether a framework may run *fn* with no call in the code: it is
    exported from a route, page or server-action file, under a name
    frameworks call, or as the module's default."""
    node = fn.parent
    while node is not None and node.type in (
        *_WRAPPERS,
        "variable_declarator",
        "lexical_declaration",
        "variable_declaration",
    ):
        node = node.parent
    if node is None or node.type != "export_statement":
        return False
    head = file.source[:200].decode("utf-8", "replace")
    return (
        name in _ENTRY_NAMES
        or file.text(node).startswith("export default")
        or bool(_ENTRY_FILE_RE.search(file.path))
        or "use server" in head
    )


def _walk(node: Any, starts: list[int] | None = None) -> Iterator[Any]:
    """*node* and what is under it; with *starts*, only nodes that hold one."""
    stack = [node] if starts is None or _next_start(starts, node.start_byte) < node.end_byte else []
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.named_children if starts is None else _children_holding(node, starts))


def _holders(root: Any, starts: list[int] | None) -> Iterator[Any]:
    """:func:`_walk` in source order."""
    stack = [root] if starts is None or _next_start(starts, root.start_byte) < root.end_byte else []
    while stack:
        node = stack.pop()
        yield node
        children = node.named_children if starts is None else _children_holding(node, starts)
        stack.extend(reversed(children))


def _next_start(starts: list[int], at: int) -> float:
    """The first of *starts* (:meth:`_File.starts`) not before *at*."""
    i = bisect_left(starts, at)
    return starts[i] if i < len(starts) else math.inf


def _children_holding(node: Any, starts: list[int]) -> list[Any]:
    """The named children of *node* that hold one of *starts*. Of a long list only
    those are built: most of a file's time went into the children passed over."""
    count = node.named_child_count
    if count <= _FEW_CHILDREN:
        return [c for c in node.named_children if _next_start(starts, c.start_byte) < c.end_byte]
    out: list[Any] = []
    end = node.end_byte
    at = _next_start(starts, node.start_byte)
    i = 0
    while at < end:
        # The first child that ends after *at*: siblings stand in source order.
        i = bisect_right(range(count), at, lo=i, key=lambda n: node.named_child(n).end_byte)
        if i == count:
            break
        child = node.named_child(i)
        if child.start_byte <= at:
            out.append(child)
            i += 1
            at = _next_start(starts, child.end_byte)
        else:
            at = _next_start(starts, child.start_byte)
    return out


@cache
def _functions_query(language: Any) -> Any:
    from tree_sitter import Query

    kinds = [k for k in sorted(_FUNCTIONS) if language.id_for_node_kind(k, True)]
    return Query(language, "[" + " ".join(f"({k})" for k in kinds) + "] @function")


def _stem(path: str) -> str:
    """*path* without its script extension."""
    for suffix in SUFFIXES:
        if path.endswith(suffix):
            return path[: -len(suffix)]
    return path


def _depends(value: Any) -> bool:
    """Whether a query's arguments, read with unknown parameters, may say more
    at the callers: an unread part that moves its statement (the object, its
    ``select`` / ``include`` / ``omit``, ``where``'s keys, ``data``'s shape).
    A value compared or written (``{ id: userId }``) moves nothing."""
    if value is UNKNOWN or (isinstance(value, Obj) and value.open):
        return True
    if not isinstance(value, Obj):
        return False
    for key, inner in value.props.items():
        if key in ("select", "include", "omit"):
            if inner is UNKNOWN or (
                isinstance(inner, Obj)
                and (
                    inner.open
                    or any(
                        v is UNKNOWN or (isinstance(v, Obj) and _depends(v))
                        for v in inner.props.values()
                    )
                )
            ):
                return True
        elif key in ("where", "cursor"):
            if _where_depends(inner):
                return True
        elif key in ("data", "create", "update"):
            items = inner.items if isinstance(inner, Arr) else [inner]
            if items is None or any(
                i is UNKNOWN
                or (
                    isinstance(i, Obj)
                    and (i.open or any(isinstance(v, Obj) and v.open for v in i.props.values()))
                )
                for i in items
            ):
                return True
    return False


def _where_depends(where: Any) -> bool:
    if where is UNKNOWN or (isinstance(where, Obj) and where.open):
        return True
    if not isinstance(where, Obj):
        return False
    for key, inner in where.props.items():
        if key in ("AND", "OR", "NOT"):
            parts = inner.items if isinstance(inner, Arr) else [inner]
            if parts is None or any(_where_depends(p) for p in parts):
                return True
    return False


def _literal(node: Any, file: _File) -> object:
    text = file.text(node)
    if node.type == "string":
        return text[1:-1]
    if node.type == "number":
        return text
    return {"true": True, "false": False}.get(node.type)


def _key(node: Any, file: _File) -> str | None:
    if node is None:
        return None
    if node.type in ("property_identifier", "identifier", "number"):
        return file.text(node)
    if node.type == "string":
        return file.text(node)[1:-1]
    return None


def _spread(out: Obj, value: Any, optional: bool) -> None:
    if isinstance(value, list):
        for alt in value:
            _spread(out, alt, optional=True)
        return
    if isinstance(value, Lit) and value.value in (None, False, ""):
        return
    if not isinstance(value, Obj):
        out.open = True
        return
    for key, val in value.props.items():
        if optional and key in out.props and out.props[key] != val:
            out.props[key] = UNKNOWN
        else:
            out.props[key] = val
        if optional or key in value.maybe:
            out.maybe.add(key)
        else:
            out.maybe.discard(key)
    out.open |= value.open


#: Methods that change the object or array they are called on.
_MUTATORS = frozenset(
    {
        "push",
        "unshift",
        "splice",
        "pop",
        "shift",
        "set",
        "add",
        "delete",
        "clear",
        "sort",
        "reverse",
        "fill",
        "assign",
    }
)
#: Calls known not to change what they are handed.
_PURE_CALLS = re.compile(r"^(?:console\.\w+|JSON\.stringify|String|Number|Boolean)$")


def _declaration(within: Any, name: str, file: _File, use: Any) -> Any:
    """``(value node, [(key, value node)])`` for the ``const`` / ``let`` *name*
    declared in *within*'s own body before *use*, in a block that holds *use*
    (the nearest such), with the keys later set on it (``data.userId = ...``,
    which may or may not run); None when there is none, :data:`_ASSIGNED` when
    it may hold something else: assigned again, changed in place
    (``where.push``, ``delete args.select``, handed to a call that may change
    it), bound by a loop or a ``catch``, or declared bare."""
    if within is None:
        return None
    found = None
    added: list[tuple[str, Any]] = []
    # Whatever declares or changes *name* writes it, so only nodes holding it count.
    for node in file.holding(name, within):
        if node == within:
            continue
        if node.type == "variable_declarator":
            declares = _declares(node, within, name, file, use)
            if declares is _ASSIGNED:
                return _ASSIGNED
            if declares:
                found = _later(found, node)
            continue
        change = _change(node, name, file, use)
        if change is _ASSIGNED:
            return _ASSIGNED
        if change is not None:
            added.append(change)
    return _declared_value(found, added)


def _later(found: Any, node: Any) -> Any:
    """``(declarator, value node)``: *node*'s when it comes after *found*'s."""
    if found is None or node.start_byte > found[0].start_byte:
        return (node, node.child_by_field_name("value"))
    return found


def _declared_value(found: Any, added: list[tuple[str, Any]]) -> Any:
    if found is None:
        return None
    return (found[1], added) if found[1] is not None else _ASSIGNED


def _declares(node: Any, within: Any, name: str, file: _File, use: Any) -> Any:
    """Whether declarator *node* declares *name* for *use* in *within*'s own
    body before it; :data:`_ASSIGNED` when it destructures *name* there."""
    target = node.child_by_field_name("name")
    if target is None or node.start_byte > use.start_byte or _function_of(node) != _own(within):
        return False
    if target.type != "identifier":
        bound = {
            file.text(n)
            for n in _walk(target)
            if n.type in ("identifier", "shorthand_property_identifier_pattern")
        }
        if name in bound and _in_block(node, use):
            return _ASSIGNED  # destructured: its value is part of another's
        return False
    return file.text(target) == name and _in_block(node, use)


def _change(node: Any, name: str, file: _File, use: Any) -> Any:
    """What *node* does to *name*: ``(key, value node)`` for a key set on it,
    :data:`_ASSIGNED` when it may make it hold something else, else None."""
    kind = node.type
    if kind in ("for_in_statement", "catch_clause"):
        return _ASSIGNED if _loop_binds(node, name, file) else None
    if kind in ("assignment_expression", "augmented_assignment_expression"):
        return _assignment(node, name, file)
    if kind in ("update_expression", "unary_expression"):
        return _ASSIGNED if _updates(node, name, file) else None
    if kind == "call_expression":
        return _ASSIGNED if _may_change(node, name, file, use) else None
    return None


def _loop_binds(node: Any, name: str, file: _File) -> bool:
    """Whether loop or ``catch`` *node* binds *name*."""
    left = node.child_by_field_name("left") or node.child_by_field_name("parameter")
    return left is not None and name in {
        file.text(n) for n in _walk(left) if n.type == "identifier"
    }


def _assignment(node: Any, name: str, file: _File) -> Any:
    """``(key, value node)`` for ``name.key = value``, :data:`_ASSIGNED` for an
    assignment to *name* or into it, else None."""
    left = _unwrap(node.child_by_field_name("left"))
    if node.type == "assignment_expression":
        key = _set_key(node, left, name, file)
        if key is not None:
            return key
    return _ASSIGNED if _root_name(left, file) == name else None


def _set_key(node: Any, left: Any, name: str, file: _File) -> tuple[str, Any] | None:
    """``(key, value node)`` when assignment *node* (target *left*) is ``name.key = value``."""
    if left is None or left.type != "member_expression":
        return None
    obj = _unwrap(left.child_by_field_name("object"))
    if obj is None or obj.type != "identifier" or file.text(obj) != name:
        return None
    prop = left.child_by_field_name("property")
    if prop is None or prop.type != "property_identifier":
        return None
    return file.text(prop), node.child_by_field_name("right")


def _updates(node: Any, name: str, file: _File) -> bool:
    """Whether ``name++`` or ``delete name.key`` *node* changes *name*."""
    if node.type == "update_expression":
        return _root_name(node.named_children[0] if node.named_children else None, file) == name
    return (
        file.text(node).startswith("delete")
        and _root_name(node.child_by_field_name("argument"), file) == name
    )


def _may_change(call: Any, name: str, file: _File, use: Any) -> bool:
    """Whether *call* may change *name* in place: a mutator called on it
    (``where.push``), or handed it as an argument (unless the call reads it at
    *use*, or is known not to change it)."""
    callee = _unwrap(call.child_by_field_name("function"))
    if _mutates(callee, name, file):
        return True
    args = call.child_by_field_name("arguments")
    if args is None or (args.start_byte <= use.start_byte < args.end_byte):
        return False  # the call that reads it
    if callee is not None and _PURE_CALLS.match(file.text(callee)):
        return False
    # Handed to code that may change it.
    return any(
        _unwrap(a) is not None and _unwrap(a).type == "identifier" and file.text(_unwrap(a)) == name
        for a in args.named_children
    )


def _mutates(callee: Any, name: str, file: _File) -> bool:
    """Whether *callee* is a mutator method on *name* (``name.push``)."""
    if callee is None or callee.type != "member_expression":
        return False
    prop = callee.child_by_field_name("property")
    return (
        prop is not None
        and file.text(prop) in _MUTATORS
        and _root_name(callee.child_by_field_name("object"), file) == name
    )


def _own(within: Any) -> Any:
    """The function whose body *within* is (None for the module)."""
    return within if within.type in _FUNCTIONS else None


def _in_block(declarator: Any, use: Any) -> bool:
    """Whether *use* sits in the block *declarator*'s ``let`` / ``const`` is
    scoped to (a ``var``'s scope is its function: always)."""
    decl = declarator.parent
    if decl is not None and decl.type == "variable_declaration":
        return True
    block = decl.parent if decl is not None else None
    while (
        block is not None
        and block.type not in ("statement_block", "program", "switch_body")
        and block.type not in _FUNCTIONS
    ):
        if block.type in ("for_statement", "for_in_statement"):
            break
        block = block.parent
    return block is None or block.start_byte <= use.start_byte < block.end_byte


def _root_name(node: Any, file: _File) -> str | None:
    """The identifier a member chain starts from (``where.AND`` -> ``where``)."""
    node = _unwrap(node)
    while node is not None and node.type in ("member_expression", "subscript_expression"):
        node = _unwrap(node.child_by_field_name("object"))
    return file.text(node) if node is not None and node.type == "identifier" else None


#: A name assigned after its declaration: its value is not the declared one.
_ASSIGNED: Any = object()


#: A ClickHouse query parameter (``{name:Type}``).
_CLICKHOUSE_PARAM_RE = re.compile(r"\{\w+:\s*[A-Z]\w*")
#: A table name glued to an interpolation (``level${n}``): its literal start.
_GLUED_RE = re.compile(r"(?i)\b(?:FROM|JOIN|INTO|UPDATE)\s+\"?(\w+?)repowise_hole")


def _text_site(
    file: _File, node: Any, *, whole: bool, tables: frozenset[str] = frozenset()
) -> StatementSite | None:
    """*node*'s SQL text as a site. A table built by gluing an interpolation
    onto a start no table of the schema (*tables*) has (``level${n}``, a CTE)
    is none of them: it sends nothing a model's statement could be."""
    from .statement_sites import _HOLE, holed_sql_site

    if node.type == "string":
        text = file.text(node)[1:-1]
    else:
        parts = []
        for child in node.children:
            if child.type == "string_fragment":
                parts.append(file.text(child))
            elif child.type == "template_substitution":
                parts.append(_HOLE)
            elif child.type == "escape_sequence":
                parts.append(" ")
        text = "".join(parts)
    if not _SQL_TEXT_RE.match(text) or _CLICKHOUSE_PARAM_RE.search(text):
        return None  # not SQL, or ClickHouse's (``{websiteId:UUID}``), which PostgreSQL never runs
    site = holed_sql_site(file.path, text, node.start_point[0] + 1, whole=whole)
    if site is not None and site.name is None and tables:
        glued = _GLUED_RE.search(text)
        if glued and not any(t.startswith(glued.group(1).lower()) for t in tables):
            return None
    return site


_READS = frozenset({"find", "count", "aggregate", "group"})
_V8_ROOTS = ("orm", "sql")
#: Prisma 8's query builder: ``<client>.orm.<namespace>.<Model>`` or ``.sql.<namespace>.<table>``.
_V8_CHAIN_RE = re.compile(r"\.(?:orm|sql)\.[A-Za-z_$][\w$]*\.[A-Za-z_$]")
#: A module-level constant that may hold SQL.
_SQL_CONST_RE = re.compile(
    r"(?im)^(?:export\s+)?const\s+[\w$]+\s*=\s*[`'\"]\s*(?:SELECT|INSERT|UPDATE|DELETE|WITH)\b"
)
#: What a SQL text starts with (:data:`_SQL_TEXT_RE`), before a space, an escape for one or
#: an interpolation. That pattern takes ``\u017f`` for ``s``, ``\u0130`` and ``\u0131`` for ``i``.
_SQL_WORD_RE = re.compile(
    rb"(?i)(?:(?:S|\xc5\xbf)ELECT|(?:I|\xc4\xb0|\xc4\xb1)N(?:S|\xc5\xbf)ERT|UPDATE|DELETE)"
    rb"(?![\w:;,.?!=()\[\]{}'\"`])"
)
_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
#: ``$extends`` helpers that change no statement's text (read replicas, Accelerate's cache).
_PLAIN_EXTENSIONS = frozenset({"readReplicas", "withAccelerate", "withOptimize", "withPulse"})
_EXTENDS_RE = re.compile(r"\$extends\(\s*(\{|[\w$.]+\s*\(|[\w$.]+)")


def _holds(text: str, name: str) -> bool:
    """Whether *text* holds *name* as a word."""
    return name in text and _word(name).search(text) is not None


@lru_cache(maxsize=256)
def _word(name: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")


def _hooks(text: str) -> bool:
    """Whether *text* makes the client run code around its queries: ``$use``
    middleware, a ``$extends`` with a ``query`` component (or one the reader
    cannot see), or a ``new PrismaClient`` with a global ``omit``."""
    if "$use(" in text or re.search(r"new\s+PrismaClient\s*\(\s*\{[^)]{0,2000}?\bomit\s*:", text):
        return True
    for m in _EXTENDS_RE.finditer(text):
        head = m.group(1)
        if head == "{":
            if re.search(r"\bquery\s*:", text[m.end() : m.end() + 4000]):
                return True
        elif head.rstrip("( \t\n").split(".")[-1] not in _PLAIN_EXTENSIONS:
            return True
    return False


def _open(
    path: str,
    line: int,
    table: str | None,
    schema: str | None,
    verb: str | None = None,
    columns: Columns | None = None,
    clauses: Clauses | None = None,
) -> StatementSite:
    """A site any statement on *table* (any table, None) of *verb* (any, None),
    *columns* and *clauses* may come from: it names no function."""
    return StatementSite(
        path,
        line,
        "sql",
        "table",
        table,
        verb,
        "open",
        schema=schema,
        columns=columns,
        clauses=clauses,
    )


def _opens(
    schema: PrismaSchema, model: PrismaModel, path: str, line: int, *, reads: bool, writes: bool
) -> list[StatementSite]:
    """Open sites on every table a call on *model* may reach: any select
    (*reads*: an include the reader cannot see); any write and the key reads a
    nested write sends (*writes*: data the reader cannot see)."""
    out = []
    for table, owner_schema, keys in schema.reach(model):
        if reads:
            out.append(_open(path, line, table, owner_schema, "select"))
        elif writes:
            # A nested write reads keys: plain columns, never a call.
            plain = Clauses(derived=False, computed=False)
            out.append(
                _open(
                    path,
                    line,
                    table,
                    owner_schema,
                    "select",
                    Columns(frozenset(), keys, True),
                    plain,
                )
            )
        if writes:
            out += [
                _open(path, line, table, owner_schema, verb)
                for verb in ("insert", "update", "delete")
            ]
    return out


# ---------------------------------------------------------------------------
# One call: the sites a delegate method's statements match
# ---------------------------------------------------------------------------


@dataclass
class _Call:
    schema: PrismaSchema
    model: PrismaModel
    path: str
    line: int
    #: The client runs code of the repo's around each query (``$use``, a
    #: ``$extends`` query component, a global ``omit``): its columns and
    #: filters may be other than the call's.
    hooked: bool = False

    def site(
        self,
        model: PrismaModel,
        verb: str,
        columns: Columns | None = None,
        filters: Columns | None = None,
        clauses: Clauses | None = None,
        table: str | None = None,
    ) -> StatementSite:
        if self.hooked:
            columns = filters = None
            if clauses is not None:
                clauses = Clauses(derived=clauses.derived, computed=clauses.computed)
        return StatementSite(
            self.path,
            self.line,
            "sql",
            "table",
            (table or model.table).lower(),
            verb,
            "model",
            schema=model.schema,
            columns=columns,
            filters=filters,
            clauses=clauses,
        )

    def reach(self, model: PrismaModel, *, writes: bool = False) -> list[StatementSite]:
        """What a call that loads what the reader cannot see may send (and
        *writes*: one that writes it too)."""
        return _opens(self.schema, model, self.path, self.line, reads=True, writes=writes)

    def written(self, model: PrismaModel) -> list[StatementSite]:
        """What a nested write the reader cannot see may send under *model*."""
        return _opens(self.schema, model, self.path, self.line, reads=False, writes=True)

    def sites(self, kind: str, args: Any) -> list[StatementSite]:
        if not isinstance(args, Obj):
            if isinstance(args, Lit) and args.value is None:
                args = Obj()
            else:
                return self.reach(self.model, writes=kind not in _READS)
        return getattr(self, f"_{kind.lower()}")(args)

    # -- reads -------------------------------------------------------------------

    def _find(self, args: Obj) -> list[StatementSite]:
        sel = _Selection.read(self, self.model, args)
        if sel is None:
            return self.reach(self.model)
        filters = _filters(
            self.model, args.get("where"), extra=_cursor(self.model, args.get("cursor"))
        )
        out = [self.site(self.model, "select", sel.columns, filters, sel.clauses)]
        return out + sel.loads

    def _count(self, args: Obj) -> list[StatementSite]:
        if args.open:
            return self.reach(self.model)
        filters = _filters(
            self.model, args.get("where"), extra=_cursor(self.model, args.get("cursor"))
        )
        return [
            self.site(self.model, "select", None, filters, Clauses(derived=True, computed=True))
        ]

    _aggregate = _count

    def _group(self, args: Obj) -> list[StatementSite]:
        if args.open:
            return self.reach(self.model)
        filters = _filters(self.model, args.get("where"))
        return [self.site(self.model, "select", None, filters, Clauses(derived=False))]

    # -- writes ------------------------------------------------------------------

    def _create(self, args: Obj) -> list[StatementSite]:
        return self._insert(args.get("data"), args)

    def _insert(self, data: Any, args: Obj, rows: bool = False) -> list[StatementSite]:
        written = _Written.read(self, self.model, data, insert=True)
        out = [self.site(self.model, "insert", written.columns)]
        out += written.related
        if written.nested or args.open or "select" in args.props or "include" in args.props:
            out += self._reread(args)
        if self.schema.emulated_relations:
            out += self._key_reads(self.model)
        return out

    def _createmany(self, args: Obj) -> list[StatementSite]:
        data = args.get("data")
        if isinstance(data, Arr) and data.items is not None and data.items:
            parts = [_Written.read(self, self.model, item, insert=True) for item in data.items]
            columns = None
            if all(p.columns is not None and p.columns.closed for p in parts):
                columns = Columns(
                    optional=frozenset().union(*(p.columns.optional for p in parts if p.columns))
                )
        elif isinstance(data, Obj):
            columns = _Written.read(self, self.model, data, insert=True).columns
        else:
            columns = None
        out = [self.site(self.model, "insert", columns)]
        if "select" in args.props or "include" in args.props or args.open:
            out += self._reread(args)
        if self.schema.emulated_relations:
            out += self._key_reads(self.model)
        return out

    def _update(self, args: Obj) -> list[StatementSite]:
        written = _Written.read(self, self.model, args.get("data"), insert=False)
        filters = _filters(self.model, args.get("where"), extra=self._ids())
        out = [self.site(self.model, "update", written.columns, filters)]
        out += written.related + self._key_select(args.get("where"))
        if written.nested or args.open or "select" in args.props or "include" in args.props:
            out += self._reread(args)
        if self.schema.emulated_relations:
            out += self._key_reads(self.model)
            if written.columns is None or written.columns.optional & self._ids():
                out += self._emulated_children(self.model, deletes=False)
        return out

    _updatemany = _update

    def _upsert(self, args: Obj) -> list[StatementSite]:
        out = self._insert(args.get("create"), args)
        out += self._update(Obj({"where": args.get("where"), "data": args.get("update")}))
        out += self._reread(args)
        return out

    def _delete(self, args: Obj) -> list[StatementSite]:
        filters = _filters(self.model, args.get("where"), extra=self._ids())
        out = [self.site(self.model, "delete", None, filters)]
        out += self._key_select(args.get("where"))
        if args.open or "select" in args.props or "include" in args.props:
            out += self._reread(args)
        if self.schema.emulated_relations:
            out += self._emulated_children(self.model, deletes=True)
        return out

    _deletemany = _delete

    # -- what a write reads besides --------------------------------------------------

    def _ids(self) -> frozenset[str]:
        return frozenset(c for c in (self.model.column(i) for i in self.model.ids) if c)

    def _key_select(self, where: Any) -> list[StatementSite]:
        """A write may read its rows' keys first: ``SELECT <ids> FROM t WHERE ...``."""
        ids = self._ids()
        if not ids:
            return []
        filters = _filters(self.model, where, extra=ids)
        return [
            self.site(
                self.model, "select", Columns(ids), filters, Clauses(derived=False, computed=False)
            )
        ]

    def _reread(self, args: Obj) -> list[StatementSite]:
        """The row read back by its key after the write, with its relation loads."""
        sel = _Selection.read(self, self.model, args)
        if sel is None:
            return self.reach(self.model)
        return [
            self.site(
                self.model,
                "select",
                sel.columns,
                _filters(self.model, None, extra=self._ids()),
                sel.clauses,
            ),
            *sel.loads,
        ]

    def _key_reads(self, model: PrismaModel) -> list[StatementSite]:
        """``relationMode = "prisma"``: a write checks the related rows' keys
        (``SELECT <ids> FROM related WHERE ...``) on each table it relates to."""
        out = []
        for rel in model.relations:
            target = self.schema.model(rel.relation.target) if rel.relation else None
            if target is None:
                out += self.reach(model, writes=True)
                continue
            ids = frozenset(c for c in (target.column(i) for i in target.ids) if c)
            keys = self.schema.key_columns(model, rel) or frozenset()
            out.append(
                self.site(
                    target,
                    "select",
                    Columns(ids, keys - ids),
                    _closed(ids | keys),
                    Clauses(derived=False, computed=False),
                )
            )
        return out

    def _emulated_children(
        self, model: PrismaModel, *, deletes: bool, seen: frozenset[str] = frozenset()
    ) -> list[StatementSite]:
        """``relationMode = "prisma"``: a delete (or a key change) of *model*'s rows
        reads, updates and deletes the rows that reference them, on and down."""
        out: list[StatementSite] = []
        for rel in model.relations:
            target = self.schema.model(rel.relation.target) if rel.relation else None
            if target is None:
                out += self.reach(model, writes=True)
                continue
            if rel.relation.fields or target.name in seen:
                continue  # the key sits on this side: no rows reference these
            keys = self.schema.key_columns(model, rel)
            if keys is None:
                out += self.reach(target, writes=True)
                continue
            ids = frozenset(c for c in (target.column(i) for i in target.ids) if c)
            out.append(
                self.site(
                    target,
                    "select",
                    Columns(ids | keys, frozenset(), True),
                    _closed(ids | keys),
                    Clauses(derived=False, computed=False),
                )
            )
            out.append(self.site(target, "update", Columns(frozenset(), keys), _closed(ids | keys)))
            out.append(self.site(target, "delete", None, _closed(ids | keys)))
            if deletes:
                out += self._emulated_children(target, deletes=True, seen=seen | {model.name})
        return out


def _closed(columns: frozenset[str]) -> Columns:
    """Filter columns a statement tests at most (Prisma's own ``1=1`` reads unread)."""
    return Columns(frozenset(), columns | {_UNREAD}, True)


def _cursor(model: PrismaModel, cursor: Any) -> frozenset[str] | None:
    if cursor is None:
        return frozenset()
    if not isinstance(cursor, Obj) or cursor.open:
        return None
    cols = [model.column(k) for k in cursor.props]
    return frozenset(c for c in cols if c) if all(cols) else None


def _filters(
    model: PrismaModel, where: Any, extra: frozenset[str] | None = frozenset()
) -> Columns | None:
    """The columns ``where`` may test (a closed set, Prisma's own ``1=1`` and
    an operator it writes on an expression read as unread); None when it may
    test what the code does not show."""
    cols = _where_columns(model, where)
    if cols is None or extra is None:
        return None
    return _closed(cols | extra)


def _where_columns(model: PrismaModel, where: Any, depth: int = 0) -> frozenset[str] | None:
    if where is None or (isinstance(where, Lit) and where.value is None):
        return frozenset()
    if not isinstance(where, Obj) or where.open or depth > 6:
        return None
    out: set[str] = set()
    for key, value in where.props.items():
        if not _add_key_columns(out, model, key, value, depth):
            return None
    return frozenset(out)


def _add_key_columns(out: set[str], model: PrismaModel, key: str, value: Any, depth: int) -> bool:
    """Add the columns one ``where`` key may test to *out*; False when it may
    test what the code does not show."""
    if key in ("AND", "OR", "NOT"):
        return _add_combined_columns(out, model, value, depth)
    column = model.column(key)
    if column is not None:
        out.add(column)
        return True
    if model.relation(key) is not None:
        return False  # a relation filter reads another table
    # A compound unique (``orgId_name: { orgId, name }``).
    if not isinstance(value, Obj) or value.open:
        return False
    cols = [model.column(k) for k in value.props]
    if not all(cols):
        return False
    out |= {c for c in cols if c is not None}
    return True


def _add_combined_columns(out: set[str], model: PrismaModel, value: Any, depth: int) -> bool:
    """Add the columns an ``AND`` / ``OR`` / ``NOT`` of filters may test to *out*."""
    parts = value.items if isinstance(value, Arr) else [value]
    if parts is None:
        return False
    for part in parts:
        got = _where_columns(model, part, depth + 1)
        if got is None:
            return False
        out |= got
    return True


@dataclass
class _Selection:
    """What a read selects from its table, and its relation loads' sites."""

    columns: Columns | None
    clauses: Clauses | None
    loads: list[StatementSite]

    @classmethod
    def read(cls, call: _Call, model: PrismaModel, args: Any) -> _Selection | None:
        """None when what it selects or loads may be anything (then the call's
        reach stays open)."""
        args = _read_args(args)
        if args is None:
            return None
        select, include, omit = (_shape_arg(args.get(k)) for k in ("select", "include", "omit"))
        if UNKNOWN in (select, include, omit):
            return None
        picked = (
            _selected(call, model, args, select)
            if isinstance(select, Obj)
            else _kept(call, model, omit, include)
        )
        if picked is None:
            return None
        columns, loads, computed = picked
        return cls(*_shaped(call, args, columns, loads, computed))


def _read_args(args: Any) -> Obj | None:
    """A read's arguments as an object (none, or ``true`` for a relation, is
    ``{}``); None when the code does not show them whole."""
    if args is None or (isinstance(args, Lit) and args.value in (None, True)):
        args = Obj()
    if not isinstance(args, Obj) or args.open:
        return None
    return args


def _shaped(
    call: _Call, args: Obj, columns: Columns, loads: list[StatementSite], computed: bool
) -> tuple[Columns | None, Clauses, list[StatementSite]]:
    """``(columns, clauses, loads)`` of a read: a call (``_count``) or a
    relation joined into the statement selects what the reader cannot list."""
    joined = loads and (call.schema.relation_joins or args.get("relationLoadStrategy") is not None)
    if computed or joined:
        return None, Clauses(derived=False, computed=True if computed else None), loads
    return columns, _plain_clauses(columns), loads


def _plain_clauses(columns: Columns) -> Clauses:
    """A plain select's clauses: its width when it selects a known column list."""
    exact = columns.closed and not columns.optional
    width = len(columns.required) if exact else None
    return Clauses(derived=False, computed=False, width=width, star=False)


def _selected(
    call: _Call, model: PrismaModel, args: Obj, select: Obj
) -> tuple[Columns, list[StatementSite], bool] | None:
    """``(columns, relation loads, counts relations)`` of a ``select``; None
    when a key is no field or a load cannot be read."""
    got = _relation_loads(call, model, select, skip_columns=True)
    if got is None:
        return None
    loads, computed, relations = got
    chosen, maybe = _picked_columns(model, select)
    # Prisma selects the id with any select (``select: { slug: true }``
    # reads ``share_id, slug``); one set to false may or may not be.
    ids = {c for c in (model.column(i) for i in model.ids) if c}
    if any(select.props.get(i) != Lit(False) for i in model.ids):
        chosen |= ids
    else:
        maybe |= ids
    # A distinct Prisma applies itself reads its fields too.
    maybe |= _distinct_columns(model, args.get("distinct"))
    if relations:
        return Columns(frozenset(chosen), model.columns - chosen, True), loads, computed
    return Columns(frozenset(chosen), frozenset(maybe - chosen), True), loads, computed


def _picked_columns(model: PrismaModel, select: Obj) -> tuple[set[str], set[str]]:
    """The columns a ``select`` surely picks, and the ones it may."""
    chosen: set[str] = set()
    maybe: set[str] = set()
    for key, value in select.props.items():
        column = model.column(key)
        if key == "_count" or column is None:
            continue
        if isinstance(value, Lit) and value.value in (False, None):
            continue  # false or undefined: not selected
        sure = isinstance(value, Lit) and value.value is True and key not in select.maybe
        (chosen if sure else maybe).add(column)
    return chosen, maybe


def _kept(
    call: _Call, model: PrismaModel, omit: Any, include: Any
) -> tuple[Columns, list[StatementSite], bool] | None:
    """``(columns, relation loads, counts relations)`` of a read with no
    ``select``: every column but those ``omit`` drops, and what ``include`` loads."""
    dropped, unsure = _omitted(model, omit)
    columns = Columns(frozenset(model.columns - dropped - unsure), frozenset(unsure), True)
    if not isinstance(include, Obj):
        return columns, [], False
    got = _relation_loads(call, model, include, skip_columns=False)
    if got is None:
        return None
    loads, computed, _loaded = got
    return columns, loads, computed


def _omitted(model: PrismaModel, omit: Any) -> tuple[set[str], set[str]]:
    """The columns an ``omit`` surely drops, and the ones it may."""
    dropped: set[str] = set()
    unsure: set[str] = set()
    if not isinstance(omit, Obj):
        return dropped, unsure
    for key, value in omit.props.items():
        column = model.column(key)
        if column is None:
            continue
        if isinstance(value, Lit) and value.value is True and key not in omit.maybe:
            dropped.add(column)
        elif not (isinstance(value, Lit) and value.value is False):
            unsure.add(column)
    return dropped, unsure


def _relation_loads(
    call: _Call, model: PrismaModel, shape: Obj, *, skip_columns: bool
) -> tuple[list[StatementSite], bool, bool] | None:
    """``(sites, counts relations, loads any)`` of the relations a ``select``
    (*skip_columns*: its scalar keys are columns) or ``include`` loads; None
    when a key is no relation or a load cannot be read."""
    loads: list[StatementSite] = []
    computed = loaded = False
    for key, value in shape.props.items():
        if key == "_count":
            computed = True
            continue
        if skip_columns and model.column(key) is not None:
            continue
        rel = model.relation(key)
        if rel is None:
            return None
        if isinstance(value, Lit) and value.value is False:
            continue
        loaded = True
        got = _load(call, model, rel, value)
        if got is None:
            return None
        loads += got
    return loads, computed, loaded


def _distinct_columns(model: PrismaModel, distinct: Any) -> set[str]:
    """The columns a ``distinct`` names (every column when the reader cannot read it)."""
    if distinct is None:
        return set()
    items = distinct.items if isinstance(distinct, Arr) else [distinct]
    if items is None or not all(isinstance(i, Lit) and isinstance(i.value, str) for i in items):
        return set(model.columns)
    return {c for c in (model.column(str(i.value)) for i in items) if c}


def _shape_arg(value: Any) -> Any:
    """``select`` / ``include`` / ``omit`` as read: None when absent, an object
    the code shows whole, else UNKNOWN."""
    if value is None or (isinstance(value, Lit) and value.value is None):
        return None
    return value if isinstance(value, Obj) and not value.open else UNKNOWN


def _load(call: _Call, owner: PrismaModel, rel: Any, value: Any) -> list[StatementSite] | None:
    """The sites of one relation's load (``include: { posts: {...} }``); None
    when the reader cannot say what it loads."""
    target = call.schema.model(rel.relation.target)
    keys = call.schema.key_columns(owner, rel)
    if target is None or keys is None:
        return None
    nested = _nested_args(value)
    if nested is None:
        return None
    sel = _Selection.read(call, target, nested)
    if sel is None:
        return None
    sel = _with_keys(sel, target, keys, nested)
    where = _where_columns(target, nested.get("where"))
    join = call.schema.join_table(owner, rel)
    out = list(sel.loads)
    if join is None:
        filters = _closed(keys | where) if where is not None else None
        out.append(call.site(target, "select", sel.columns, filters, sel.clauses))
        return out
    return out + _join_loads(call, owner, target, sel, keys, where, join)


def _nested_args(value: Any) -> Obj | None:
    """A relation load's own arguments (``true`` loads it plain); None when
    the code does not show them whole."""
    if isinstance(value, Lit) and value.value is True:
        return Obj()
    if isinstance(value, Obj) and not value.open:
        return value
    return None


def _with_keys(
    sel: _Selection, target: PrismaModel, keys: frozenset[str], nested: Obj
) -> _Selection:
    """*sel* with the keys its load joins on, which a nested select also reads."""
    if sel.columns is None or not (sel.columns.optional or "select" in nested.props):
        return sel
    ids = frozenset(c for c in (target.column(i) for i in target.ids) if c)
    extra = (ids | keys) - sel.columns.required
    return replace(
        sel,
        columns=Columns(sel.columns.required, sel.columns.optional | extra, True),
        clauses=replace(sel.clauses, width=None) if sel.clauses else None,
    )


def _join_loads(
    call: _Call,
    owner: PrismaModel,
    target: PrismaModel,
    sel: _Selection,
    keys: frozenset[str],
    where: frozenset[str] | None,
    join: Any,
) -> list[StatementSite]:
    """An implicit many-to-many load's sites: the join table's, then the target's."""
    pair = frozenset({join.a, join.b})
    # Prisma 5 and 6 read the join table, then the targets; 7 joins it in.
    through = call.site(
        owner,
        "select",
        Columns(pair),
        _closed(pair),
        Clauses(derived=False, computed=False, width=2),
        table=join.table,
    )
    columns = sel.columns
    if columns is not None:
        columns = Columns(columns.required, columns.optional | pair, True)
    clauses = replace(sel.clauses, width=None) if sel.clauses is not None else None
    filters = _closed(keys | pair | where) if where is not None else None
    return [through, call.site(target, "select", columns, filters, clauses)]


@dataclass
class _Written:
    """What a write's ``data`` writes: its columns (None: unknown), the sites
    of what it writes elsewhere, and whether it writes nested rows."""

    columns: Columns | None
    related: list[StatementSite]
    nested: bool

    @classmethod
    def read(cls, call: _Call, model: PrismaModel, data: Any, *, insert: bool) -> _Written:
        always = model.filled if insert else model.updated
        if not isinstance(data, Obj) or data.open:
            return cls(None, _all_reach(call, model), True)
        cols: set[str] = set(always)
        related: list[StatementSite] = []
        nested = False
        for key, value in data.props.items():
            column = model.column(key)
            if column is not None:
                cols.add(column)
                continue
            rel = model.relation(key)
            if rel is None:
                return cls(None, _all_reach(call, model), True)
            if _connect_only(rel, value):
                cols |= _key_fields(model, rel)
                related += _connect_check(call, rel)
                continue
            nested = True
            related += _rel_reach(call, rel)
            if rel.relation is not None and rel.relation.fields:
                cols |= _key_fields(model, rel)
        return cls(Columns(frozenset(), frozenset(cols), True), related, nested)


def _all_reach(call: _Call, model: PrismaModel) -> list[StatementSite]:
    """What a nested write through any of *model*'s relations may send."""
    return [s for rel in model.relations for s in _rel_reach(call, rel)]


def _connect_only(rel: Any, value: Any) -> bool:
    """Whether *value* only connects existing rows through a relation whose key sits on this side."""
    return bool(
        isinstance(value, Obj)
        and not value.open
        and set(value.props) <= {"connect"}
        and rel.relation is not None
        and rel.relation.fields
    )


def _key_fields(model: PrismaModel, rel: Any) -> set[str]:
    """The columns of *rel*'s key fields on *model*'s side."""
    return {c for c in (model.column(f) for f in rel.relation.fields) if c}


def _connect_check(call: _Call, rel: Any) -> list[StatementSite]:
    """The read a ``connect`` sends to check the row it connects exists."""
    target = call.schema.model(rel.relation.target)
    if target is None:
        return []
    # The check reads the referenced key (an id or another unique column).
    keys = {c for c in (target.column(r) for r in rel.relation.references) if c}
    ids = {c for c in (target.column(i) for i in target.ids) if c}
    return [
        call.site(
            target,
            "select",
            Columns(frozenset(), frozenset(keys | ids), True),
            None,
            Clauses(derived=False, computed=False),
        )
    ]


def _rel_reach(call: _Call, rel: Any) -> list[StatementSite]:
    """What a nested write through *rel* may send."""
    target = call.schema.model(rel.relation.target) if rel.relation else None
    if target is None:
        return [_open(call.path, call.line, None, None)]
    return call.written(target)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _read_files(
    reader: _Reader, unread: UnreadFiles, last: KeptRead, digests: dict[str, bytes]
) -> KeptRead:
    """What each file of *reader* holds: read, or as in *last* where nothing it rests on
    moved since. *digests*: each file's text; one without is read."""
    code = reader.texts
    changed = {p for p in code if p not in digests or digests[p] != last.texts.get(p)}
    now = KeptRead(digests)
    now.hooks = last.hooks - changed | {p for p in changed if _hooks(code[p])}
    reader.hooked = reader.hooked or bool(now.hooks)
    now.taught = {p: taught for p, taught in last.taught.items() if p not in changed}
    calls = {}
    for path in sorted(p for p in changed if PREFILTER_RE.search(code[p])):
        with unread.reading(path):
            calls[path] = reader.calls(path)
            now.taught[path] = reader.taught(path, calls[path])
    now.receivers = frozenset().union(*now.taught.values())
    reader.receivers = set(now.receivers)
    if now.receivers != last.receivers or bool(now.hooks) != bool(last.hooks):
        changed = set(code)  # every file's sites rest on these
    standing = last.standing(changed, reader.held)
    for path in sorted(now.taught):
        with unread.reading(path):
            now.queries[path] = standing.get(path) or _read_queries(reader, path, calls.get(path))
    now.holders = last.holders | {n: frozenset(files) for n, files in reader.looked_for.items()}
    asked = set().union(*(kept.asked.names for kept in now.queries.values()))
    now.holders = {name: files for name, files in now.holders.items() if name in asked}
    now.escapes = {p: sites for p, sites in last.escapes.items() if p not in changed}
    now.escapes |= _read_escapes(reader, unread, changed)
    return now


def _read_queries(reader: _Reader, path: str, calls: list[Any] | None) -> FileSites:
    """The sites of the file at *path*. *calls*: its delegate calls, when they are read."""
    found = reader.calls(path) if calls is None else calls
    sites, asked = reader.heard.hear(partial(reader.sites, path, found))
    return FileSites(tuple(dict.fromkeys(sites)), asked)


def _read_escapes(
    reader: _Reader, unread: UnreadFiles, paths: Collection[str]
) -> dict[str, tuple[StatementSite, ...]]:
    """The models those of *paths* hand on, and their query builder's chains. Either may
    be in a file with no query of its own."""
    handed = reader.saying({r.split(".")[0].split("[")[0] for r in reader.receivers}, paths)
    chained = {p for p in paths if _V8_CHAIN_RE.search(reader.texts[p])}
    found: dict[str, tuple[StatementSite, ...]] = {}
    for path in sorted(handed | chained):
        with unread.reading(path):
            found[path] = (
                *(reader.escapes(path) if path in handed else ()),
                *(reader.v8_chains(path) if path in chained else ()),
            )
    return found


def _read_whole(
    schema: PrismaSchema,
    code: Mapping[str, str],
    left_out: Iterable[str],
    unread: UnreadFiles,
    last: KeptRead,
    digests: dict[str, bytes],
) -> tuple[list[StatementSite], Asked, KeptRead | None]:
    """The sites of the files of *code*, what was read for them, and the read to keep
    (:func:`_read_files`), None when a file had no grammar to read it. *left_out*: the
    texts of the files *code* does not hold."""
    reader = _Reader(schema, code, left_out)
    now = _read_files(reader, unread, last, digests)
    asked = reader.heard.asked
    out: list[StatementSite] = []
    for kept in now.queries.values():
        out.extend(kept.sites)
        asked.add(kept.asked)
    for path, found in now.escapes.items():
        out.extend(found)
        asked.files.add(path)
    out.extend(reader.constants(unread))
    parsed = all(file.root is not None for file in reader.files.values())
    return out, asked, now if parsed else None


def read_prisma_sites(
    texts: Mapping[str, str],
    inputs: dict[str, list[str]] | None,
    unread: UnreadFiles,
    reads: SiteReads | None = None,
) -> list[StatementSite]:
    """Every Prisma and literal SQL statement site the TypeScript and
    JavaScript files of *texts* (``rel path -> source``) hold; none without a
    ``.prisma`` schema declaring a model. Pure; no ``symbol_id`` attached.
    *inputs*, when given, gains the files read and the helpers searched.
    The files of *unread* are left out. *reads*: what each file gave the last
    read, used again where it stands (:mod:`.kept_sites`)."""
    schema = read_prisma_schema(texts, unread)
    if schema is None:
        return []
    every = {p: t for p, t in texts.items() if p.lower().endswith(SUFFIXES)}
    code = {p: t for p, t in every.items() if p not in unread}
    left_out = [t for p, t in every.items() if p in unread]
    nothing = KeptRead({})
    if reads is None or list(unread):
        out, asked, _ = _read_whole(schema, code, left_out, unread, nothing, {})
    else:
        spelled = (t for path in schema.files for t in (path, texts[path]))
        key, last = reads.last("prisma", [*spelled, *sorted(code)])
        digests = {p: text_digest(t) for p, t in code.items()}
        read = None
        if last is not None:
            again = UnreadFiles(texts)
            read = again.attempt(lambda: _read_whole(schema, code, (), again, last, digests))
        # Which file a failure is laid on depends on every file's own turn: with one, or
        # with a file no grammar read, only a full read says what is there.
        if read is None or read[2] is None:
            read = _read_whole(schema, code, (), unread, nothing, digests)
        out, asked, now = read
        if now is not None:
            reads.keep(key, now)
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *schema.files, *asked.files})
        inputs["helpers"] = sorted({*inputs.get("helpers", ()), *asked.helpers})
        inputs["prisma"] = ["schema"]
    return out


__all__ = ["PREFILTER_RE", "SUFFIXES", "read_prisma_sites"]
