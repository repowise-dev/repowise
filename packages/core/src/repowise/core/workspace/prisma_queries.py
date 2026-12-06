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

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from repowise.core.evidence.statement_join import Clauses, Columns, StatementSite

from .prisma_models import PrismaModel, PrismaSchema, read_prisma_schema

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
_MAX_HOPS = 3
_MAX_SCOPES = 64
#: A helper whose name more files than this hold is not followed to its
#: callers (``get``, ``list``): its arguments stay unknown. Ceiling: such a
#: helper's sites stay open instead of reading each caller.
_MAX_NAME_FILES = 200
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
        self.root = Parser(language).parse(self.source).root_node if language else None

    def text(self, node: Any) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def walk(self) -> Iterator[Any]:
        if self.root is None:
            return
        stack = [self.root]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.named_children))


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


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


class _Reader:
    def __init__(self, schema: PrismaSchema, texts: Mapping[str, str]) -> None:
        self.schema = schema
        self.texts = texts
        self.files: dict[str, _File] = {}
        self.receivers: set[str] = set()
        self._defs: dict[str, list[str]] = {}
        self._callers: dict[str, list[tuple[_File, Any]] | None] = {}
        self._holding: dict[str, list[str]] = {}
        self.parsed: set[str] = set()
        self.tables = frozenset(m.table.lower() for m in schema.models.values() if m is not None)
        self.hooked = any(_hooks(t) for t in texts.values())

    def file(self, path: str) -> _File:
        if path not in self.files:
            self.files[path] = _File(path, self.texts[path])
            self.parsed.add(path)
        return self.files[path]

    # -- functions and callers ------------------------------------------------

    def holding(self, name: str) -> list[str]:
        """The code files that hold *name* as a word."""
        if name not in self._holding:
            word = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
            self._holding[name] = [p for p, t in self.texts.items() if word.search(t)]
        return self._holding[name]

    def defined(self, name: str) -> list[str]:
        """The files of the functions called *name*, once per function."""
        if name not in self._defs:
            found: list[str] = []
            for path in self.holding(name):
                file = self.file(path)
                found += [
                    path
                    for n in file.walk()
                    if n.type in _FUNCTIONS and _function_name(n, file) == name
                ]
            self._defs[name] = found
        return self._defs[name]

    def _imported_from(self, file: _File, name: str) -> str | None:
        """The module spec *file* imports *name* from (named, default or
        namespace), or the one of the import a ``const { name } = mod``
        destructures; None when it does not import it."""
        if file.root is None:
            return None
        for stmt in file.root.named_children:
            if stmt.type == "import_statement":
                source = stmt.child_by_field_name("source")
                clause = next((c for c in stmt.named_children if c.type == "import_clause"), None)
                if source is None or clause is None:
                    continue
                for node in _walk(clause):
                    if node.type == "import_specifier":
                        bound = node.child_by_field_name("alias") or node.child_by_field_name(
                            "name"
                        )
                        if bound is not None and file.text(bound) == name:
                            return file.text(source)[1:-1]
                    elif node.type == "identifier" and node.parent.type in (
                        "import_clause",
                        "namespace_import",
                    ):
                        if file.text(node) == name:
                            return file.text(source)[1:-1]
            elif stmt.type == "lexical_declaration":
                for decl in stmt.named_children:
                    pattern = decl.child_by_field_name("name")
                    value = _unwrap(decl.child_by_field_name("value"))
                    if pattern is None or pattern.type != "object_pattern" or value is None:
                        continue
                    if value.type == "identifier" and any(
                        file.text(c) == name for c in pattern.named_children
                    ):
                        return self._imported_from(file, file.text(value))
        return None

    def _resolves(self, importer: str, spec: str, target: str, depth: int = 0) -> bool:
        """Whether module *spec* imported in *importer* is *target*'s file, or a
        file re-exporting from it (``export * from './x'``, one barrel deep each)."""
        if depth > 3:
            return False
        if spec.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(importer), spec))
            files = [p for p in self.texts if _stem(p) in (base, f"{base}/index")]
        else:
            # A path alias (``@/lib/prisma``, ``~/server/db``): the files it may name.
            rest = re.sub(r"^[@~#][^/]*/", "", spec)
            if rest == spec and not spec.startswith(("src/", "app/", "lib/")):
                return False  # a package
            files = [
                p
                for p in self.texts
                if _stem(p).endswith((f"/{rest}", f"/{rest}/index")) or _stem(p) == rest
            ]
        for path in files:
            if path == target:
                return True
            file = self.file(path)
            if file.root is None:
                continue
            for stmt in file.root.named_children:
                source = (
                    stmt.child_by_field_name("source") if stmt.type == "export_statement" else None
                )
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
        if name in self._callers:
            return self._callers[name]
        found: list[tuple[_File, Any]] = []
        for path in self.holding(name):
            file = self.file(path)
            names = {name} | _aliases(file, name)
            for node in file.walk():
                if node.type == "call_expression":
                    if _called_name(node, file) in names:
                        found.append((file, node))
                elif _references(node, file, names):
                    self._callers[name] = None
                    return None
        self._callers[name] = found
        return found

    def scopes(self, file: _File, fn: Any, hops: int = 0) -> list[_Scope]:
        """The ways *fn*'s parameters may be bound: one per call of it (each in
        its caller's own scopes); one unknown scope when a call cannot be read,
        the function has no readable callers, or the hops run out."""
        unknown = [_Scope(file, fn, None, hops)]
        if fn is None or hops >= _MAX_HOPS:
            return unknown
        name = _function_name(fn, file)
        if not name or len(self.holding(name)) > _MAX_NAME_FILES:
            return unknown
        defined = self.defined(name)
        found = self.callers(name)
        if not defined or found is None:
            return unknown
        calls = []
        for caller_file, call in found:
            method = fn.type == "method_definition" or (
                fn.parent is not None and fn.parent.type in ("pair", "public_field_definition")
            )
            member = _unwrap(call.child_by_field_name("function")).type == "member_expression"
            # A unique name places a plain call; ``x.name(...)`` reaches a module
            # function only through an import (``db.name``), never a method of x.
            unsure = len(defined) > 1 or (member and not method)
            ours = self._calls_it(caller_file, call, name, file.path, method) if unsure else True
            if ours is None and defined.count(file.path) == 1:
                return unknown  # a call it cannot place may be this function's
            if ours:
                calls.append((caller_file, call))
        if defined.count(file.path) > 1:
            return unknown
        if not calls:
            # Called nowhere and handed on nowhere: production code never runs
            # it, unless a framework does (a route handler, a server action, a
            # default export, a method).
            dead = not found and fn.type != "method_definition" and not _entry(fn, file, name)
            return [] if dead and fn.parent is not None and fn.parent.type != "pair" else unknown
        params = _params(fn, file)
        out: list[_Scope] = []
        for caller_file, call in calls:
            args = call.child_by_field_name("arguments")
            if args is None or any(a.type == "spread_element" for a in args.named_children):
                return unknown
            values = [a for a in args.named_children if a.type != "comment"]
            caller = _named_function_of(call, caller_file)
            outers = [_Scope(caller_file, caller, None, hops + 1)]
            if any(_depends(self.value(v, outers[0])) for v in values):
                outers = self.scopes(caller_file, caller, hops + 1)
            for outer in outers:
                env = {
                    p: ((values[i], outer) if i < len(values) else None)
                    for i, p in enumerate(params)
                    if p is not None
                }
                out.append(_Scope(file, fn, env, hops))
                if len(out) > _MAX_SCOPES:
                    return unknown
        return out or unknown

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
            if fn is not None and name in _pattern_names(fn, scope.file):
                return UNKNOWN
            params = dict(_param_list(fn, scope.file)) if fn is not None else {}
            if fn is not None and name in params:
                if fn != scope.fn or scope.env is None:
                    return UNKNOWN
                bound = scope.env.get(name)
                if bound is None:
                    # Not passed: its default, else undefined.
                    default = params[name]
                    return (
                        self.value(default, scope, depth + 1) if default is not None else Lit(None)
                    )
                arg, outer = bound
                return self.value(arg, outer, depth + 1)
            declared = _declaration(
                fn if fn is not None else scope.file.root, name, scope.file, node
            )
            if declared is _ASSIGNED:
                return UNKNOWN
            if declared is not None:
                value_node, added = declared
                value = self.value(value_node, scope, depth + 1)
                if added:
                    if not isinstance(value, Obj):
                        return UNKNOWN
                    value = Obj(dict(value.props), set(value.maybe), value.open)
                    for key, assigned in added:
                        _spread(
                            value,
                            [Obj({key: self.value(assigned, scope, depth + 1)})],
                            optional=True,
                        )
                return value
            if fn is None:
                return UNKNOWN
            fn = _function_of(fn)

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

    def calls(self, file: _File) -> list[tuple[Any, tuple[Any, str, Any]]]:
        """*file*'s delegate calls; a named one teaches its receiver
        (``prisma``, ``tx``, ``this.prisma``) as a client's."""
        found = []
        for node in file.walk():
            if node.type == "call_expression":
                call = self.model_call(node, file)
                if call is not None:
                    found.append((node, call))
                    if call[0].type == "property_identifier":
                        self.receivers.add(file.text(call[2]))
        return found

    def sites(
        self, file: _File, calls: list[tuple[Any, tuple[Any, str, Any]]]
    ) -> list[StatementSite]:
        """*file*'s sites, once every file's :meth:`calls` taught the receivers."""
        out: list[StatementSite] = []
        whole_texts: set[int] = set()
        for node in file.walk():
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
        base = _Scope(file, _named_function_of(node, file), None)
        named = delegate.type == "property_identifier"
        probe_model = self.value(delegate, base) if not named else Lit(file.text(delegate))
        probe_args = self.value(first, base) if first is not None else Obj()
        scopes = [base]
        if _depends(probe_model) or _depends(probe_args):
            scopes = self.scopes(file, base.fn)
        out: list[StatementSite] = []
        for scope in scopes:
            model_val = Lit(file.text(delegate)) if named else self.value(delegate, scope)
            args_val = self.value(first, scope) if first is not None else Obj()
            model = None
            if isinstance(model_val, Lit) and isinstance(model_val.value, str):
                known, model = self.schema.delegate(model_val.value)
                if not known:
                    continue  # not a model of this schema: not a Prisma call
            if model is None:
                out.append(
                    _open(file.path, line, None, None, "select" if _OPS[op] in _READS else None)
                )
                continue
            call = _Call(self.schema, model, file.path, line, self.hooked)
            out.extend(call.sites(_OPS[op], args_val))
        return out

    def escapes(self, file: _File) -> list[StatementSite]:
        """``recv.<delegate>`` handed on, not called (``repo = prisma.user``),
        or destructured (``const { user } = prisma``): any query on what it
        reaches may come from here."""
        out: list[StatementSite] = []
        for node in file.walk():
            if node.type == "variable_declarator":
                pattern = node.child_by_field_name("name")
                value = _unwrap(node.child_by_field_name("value"))
                if (
                    pattern is not None
                    and pattern.type == "object_pattern"
                    and value is not None
                    and file.text(value) in self.receivers
                ):
                    line = node.start_point[0] + 1
                    for key in _walk(pattern):
                        if key.type in (
                            "shorthand_property_identifier_pattern",
                            "property_identifier",
                        ):
                            known, model = self.schema.delegate(file.text(key))
                            if known:
                                out += (
                                    [_open(file.path, line, None, None)]
                                    if model is None
                                    else _opens(
                                        self.schema, model, file.path, line, reads=True, writes=True
                                    )
                                )
                continue
            if node.type != "member_expression":
                continue
            prop = node.child_by_field_name("property")
            recv = node.child_by_field_name("object")
            if prop is None or recv is None or file.text(recv) not in self.receivers:
                continue
            known, model = self.schema.delegate(file.text(prop))
            if not known:
                continue
            parent = node.parent
            if parent is not None and parent.type == "member_expression":
                outer = parent.child_by_field_name("property")
                if outer is not None and file.text(outer) in _OPS:
                    continue
            if _in_type(node):
                continue
            line = node.start_point[0] + 1
            if model is None:
                out.append(_open(file.path, line, None, None))
                continue
            out.extend(_opens(self.schema, model, file.path, line, reads=True, writes=True))
        return out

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

    def constants(self) -> list[StatementSite]:
        """SQL held in a module-level constant (``const Q = `SELECT ...```):
        a site where a function of its module, or one importing it, reads it."""
        held: dict[str, list[tuple[str, Any]]] = {}
        for path, text in self.texts.items():
            if not _SQL_CONST_RE.search(text):
                continue
            file = self.file(path)
            for stmt in file.root.named_children if file.root is not None else ():
                decl = (
                    stmt.child_by_field_name("declaration")
                    if stmt.type == "export_statement"
                    else stmt
                )
                if decl is None or decl.type != "lexical_declaration":
                    continue
                for d in decl.named_children:
                    name, value = (
                        d.child_by_field_name("name"),
                        _unwrap(d.child_by_field_name("value")),
                    )
                    if (
                        name is not None
                        and value is not None
                        and value.type in ("string", "template_string")
                    ):
                        held.setdefault(file.text(name), []).append((path, value))
        out: list[StatementSite] = []
        for name, places in sorted(held.items()):
            for path in self.holding(name):
                file = self.file(path)
                spec = self._imported_from(file, name)
                own = [v for p, v in places if p == path]
                theirs = [
                    v for p, v in places if spec is not None and self._resolves(path, spec, p)
                ]
                values = theirs if spec is not None else own
                if len(values) != 1:
                    continue
                source = self.file(next(p for p, v in places if v is values[0]))
                for node in file.walk():
                    if (
                        node.type != "identifier"
                        or file.text(node) != name
                        or _function_of(node) is None
                    ):
                        continue
                    site = _text_site(source, values[0], whole=False, tables=self.tables)
                    if site is not None:
                        out.append(
                            replace(
                                site, file_path=path, line=node.start_point[0] + 1, via="constant"
                            )
                        )
        return out

    def _sql_texts(self, file: _File, whole_texts: set[int]) -> list[StatementSite]:
        """SQL in a string or template literal inside a function: what it sends at least."""
        out = []
        for node in file.walk():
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
    for node in file.walk():
        if node.type == "import_specifier":
            orig = node.child_by_field_name("name")
            alias = node.child_by_field_name("alias")
            if orig is not None and alias is not None and file.text(orig) == name:
                out.add(file.text(alias))
    return out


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
    if parent.type == "variable_declarator" and parent.child_by_field_name("name") == node:
        return False
    if parent.type == "pair" and parent.child_by_field_name("key") == node:
        return False
    if parent.type == "member_expression":
        call = parent.parent
        if (
            parent.child_by_field_name("property") == node
            and call is not None
            and (call.type == "call_expression" and call.child_by_field_name("function") == parent)
        ):
            return False
        if parent.child_by_field_name("property") == node:
            return True  # ``x.name`` read, not called
    if parent.type == "call_expression" and parent.child_by_field_name("function") == node:
        return False
    if node.type == "shorthand_property_identifier":
        obj = parent
        holder = obj.parent if obj is not None else None
        while holder is not None and holder.type in _WRAPPERS:
            holder = holder.parent
        if holder is not None and holder.type == "export_statement":
            return False
    return True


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


def _walk(node: Any) -> Iterator[Any]:
    stack = [node]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(node.named_children)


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
    for node in _walk(within):
        if node == within:
            continue
        kind = node.type
        if kind == "variable_declarator":
            target = node.child_by_field_name("name")
            if (
                target is None
                or node.start_byte > use.start_byte
                or _function_of(node) != _own(within)
            ):
                continue
            if target.type != "identifier":
                if name in {
                    file.text(n)
                    for n in _walk(target)
                    if n.type in ("identifier", "shorthand_property_identifier_pattern")
                } and _in_block(node, use):
                    return _ASSIGNED  # destructured: its value is part of another's
                continue
            if file.text(target) != name or not _in_block(node, use):
                continue
            if found is None or node.start_byte > found[0].start_byte:
                found = (node, node.child_by_field_name("value"))
        elif kind in ("for_in_statement", "catch_clause"):
            left = node.child_by_field_name("left") or node.child_by_field_name("parameter")
            if left is not None and name in {
                file.text(n) for n in _walk(left) if n.type == "identifier"
            }:
                return _ASSIGNED
        elif kind in ("assignment_expression", "augmented_assignment_expression"):
            left = _unwrap(node.child_by_field_name("left"))
            obj = (
                _unwrap(left.child_by_field_name("object"))
                if left is not None and left.type == "member_expression"
                else None
            )
            if (
                kind == "assignment_expression"
                and obj is not None
                and obj.type == "identifier"
                and file.text(obj) == name
            ):
                prop = left.child_by_field_name("property")
                if prop is not None and prop.type == "property_identifier":
                    added.append((file.text(prop), node.child_by_field_name("right")))
                    continue
            while left is not None and left.type in ("member_expression", "subscript_expression"):
                left = _unwrap(left.child_by_field_name("object"))
            if left is not None and left.type == "identifier" and file.text(left) == name:
                return _ASSIGNED
        elif (
            kind == "update_expression"
            and _root_name(node.named_children[0] if node.named_children else None, file) == name
        ) or (
            kind == "unary_expression"
            and file.text(node).startswith("delete")
            and _root_name(node.child_by_field_name("argument"), file) == name
        ):
            return _ASSIGNED
        elif kind == "call_expression":
            callee = _unwrap(node.child_by_field_name("function"))
            if callee is not None and callee.type == "member_expression":
                prop = callee.child_by_field_name("property")
                if (
                    prop is not None
                    and file.text(prop) in _MUTATORS
                    and _root_name(callee.child_by_field_name("object"), file) == name
                ):
                    return _ASSIGNED
            args = node.child_by_field_name("arguments")
            if args is None or (args.start_byte <= use.start_byte < args.end_byte):
                continue  # the call that reads it
            if callee is not None and _PURE_CALLS.match(file.text(callee)):
                continue
            if any(
                _unwrap(a) is not None
                and _unwrap(a).type == "identifier"
                and file.text(_unwrap(a)) == name
                for a in args.named_children
            ):
                return _ASSIGNED  # handed to code that may change it
    if found is None:
        return None
    return (found[1], added) if found[1] is not None else _ASSIGNED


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
#: A module-level constant that may hold SQL.
_SQL_CONST_RE = re.compile(
    r"(?im)^(?:export\s+)?const\s+[\w$]+\s*=\s*[`'\"]\s*(?:SELECT|INSERT|UPDATE|DELETE|WITH)\b"
)
_WORD_RE = re.compile(r"[A-Za-z_$][\w$]*")
#: ``$extends`` helpers that change no statement's text (read replicas, Accelerate's cache).
_PLAIN_EXTENSIONS = frozenset({"readReplicas", "withAccelerate", "withOptimize", "withPulse"})
_EXTENDS_RE = re.compile(r"\$extends\(\s*(\{|[\w$.]+\s*\(|[\w$.]+)")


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
        if key in ("AND", "OR", "NOT"):
            parts = value.items if isinstance(value, Arr) else [value]
            if parts is None:
                return None
            for part in parts:
                got = _where_columns(model, part, depth + 1)
                if got is None:
                    return None
                out |= got
            continue
        column = model.column(key)
        if column is not None:
            out.add(column)
            continue
        if model.relation(key) is not None:
            return None  # a relation filter reads another table
        # A compound unique (``orgId_name: { orgId, name }``).
        if isinstance(value, Obj) and not value.open and all(model.column(k) for k in value.props):
            out |= {model.column(k) for k in value.props}  # type: ignore[misc]
            continue
        return None
    return frozenset(out)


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
        if args is None or (isinstance(args, Lit) and args.value in (None, True)):
            args = Obj()
        if not isinstance(args, Obj) or args.open:
            return None
        select, include, omit = (_shape_arg(args.get(k)) for k in ("select", "include", "omit"))
        if UNKNOWN in (select, include, omit):
            return None
        all_cols = model.columns
        loads: list[StatementSite] = []
        computed = False
        if isinstance(select, Obj):
            chosen: set[str] = set()
            maybe: set[str] = set()
            relations = False
            for key, value in select.props.items():
                if key == "_count":
                    computed = True
                    continue
                column = model.column(key)
                if column is not None:
                    if isinstance(value, Lit) and value.value in (False, None):
                        continue  # false or undefined: not selected
                    sure = (
                        isinstance(value, Lit) and value.value is True and key not in select.maybe
                    )
                    (chosen if sure else maybe).add(column)
                    continue
                rel = model.relation(key)
                if rel is None:
                    return None
                if isinstance(value, Lit) and value.value is False:
                    continue
                relations = True
                got = _load(call, model, rel, value)
                if got is None:
                    return None
                loads += got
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
                columns = Columns(frozenset(chosen), all_cols - chosen, True)
            else:
                columns = Columns(frozenset(chosen), frozenset(maybe - chosen), True)
        else:
            dropped: set[str] = set()
            unsure: set[str] = set()
            if isinstance(omit, Obj):
                for key, value in omit.props.items():
                    column = model.column(key)
                    if column is None:
                        continue
                    if isinstance(value, Lit) and value.value is True and key not in omit.maybe:
                        dropped.add(column)
                    elif not (isinstance(value, Lit) and value.value is False):
                        unsure.add(column)
            columns = Columns(frozenset(all_cols - dropped - unsure), frozenset(unsure), True)
            if isinstance(include, Obj):
                for key, value in include.props.items():
                    if key == "_count":
                        computed = True
                        continue
                    rel = model.relation(key)
                    if rel is None:
                        return None
                    if isinstance(value, Lit) and value.value is False:
                        continue
                    got = _load(call, model, rel, value)
                    if got is None:
                        return None
                    loads += got
        joined = loads and (
            call.schema.relation_joins or args.get("relationLoadStrategy") is not None
        )
        if computed or joined:
            return cls(None, Clauses(derived=False, computed=True if computed else None), loads)
        exact = columns.closed and not columns.optional
        width = len(columns.required) if exact else None
        return cls(columns, Clauses(derived=False, computed=False, width=width, star=False), loads)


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
    if isinstance(value, Lit) and value.value is True:
        nested = Obj()
    elif isinstance(value, Obj) and not value.open:
        nested = value
    else:
        return None
    sel = _Selection.read(call, target, nested)
    if sel is None:
        return None
    if sel.columns is not None and (sel.columns.optional or "select" in nested.props):
        # A nested select also reads the keys the load joins on.
        ids = frozenset(c for c in (target.column(i) for i in target.ids) if c)
        extra = (ids | keys) - sel.columns.required
        sel = replace(
            sel,
            columns=Columns(sel.columns.required, sel.columns.optional | extra, True),
            clauses=replace(sel.clauses, width=None) if sel.clauses else None,
        )
    where = _where_columns(target, nested.get("where"))
    join = call.schema.join_table(owner, rel)
    out = list(sel.loads)
    if join is None:
        filters = _closed(keys | where) if where is not None else None
        out.append(call.site(target, "select", sel.columns, filters, sel.clauses))
        return out
    pair = frozenset({join.a, join.b})
    # Prisma 5 and 6 read the join table, then the targets; 7 joins it in.
    out.append(
        call.site(
            owner,
            "select",
            Columns(pair),
            _closed(pair),
            Clauses(derived=False, computed=False, width=2),
            table=join.table,
        )
    )
    columns = sel.columns
    if columns is not None:
        columns = Columns(columns.required, columns.optional | pair, True)
    clauses = replace(sel.clauses, width=None) if sel.clauses is not None else None
    filters = _closed(keys | pair | where) if where is not None else None
    out.append(call.site(target, "select", columns, filters, clauses))
    return out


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
            reach = [s for rel in model.relations for s in _rel_reach(call, rel)]
            return cls(None, reach, True)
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
                return cls(None, [s for r in model.relations for s in _rel_reach(call, r)], True)
            connect_only = (
                isinstance(value, Obj)
                and not value.open
                and set(value.props) <= {"connect"}
                and rel.relation is not None
                and rel.relation.fields
            )
            if connect_only:
                cols |= {c for c in (model.column(f) for f in rel.relation.fields) if c}
                target = call.schema.model(rel.relation.target)
                if target is not None:
                    # The check reads the referenced key (an id or another unique column).
                    keys = {c for c in (target.column(r) for r in rel.relation.references) if c}
                    ids = {c for c in (target.column(i) for i in target.ids) if c}
                    related.append(
                        call.site(
                            target,
                            "select",
                            Columns(frozenset(), frozenset(keys | ids), True),
                            None,
                            Clauses(derived=False, computed=False),
                        )
                    )
                continue
            nested = True
            related += _rel_reach(call, rel)
            if rel.relation is not None and rel.relation.fields:
                cols |= {c for c in (model.column(f) for f in rel.relation.fields) if c}
        return cls(Columns(frozenset(), frozenset(cols), True), related, nested)


def _rel_reach(call: _Call, rel: Any) -> list[StatementSite]:
    """What a nested write through *rel* may send."""
    target = call.schema.model(rel.relation.target) if rel.relation else None
    if target is None:
        return [_open(call.path, call.line, None, None)]
    return call.written(target)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def read_prisma_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None = None
) -> list[StatementSite]:
    """Every Prisma and literal SQL statement site the TypeScript and
    JavaScript files of *texts* (``rel path -> source``) hold; none without a
    ``.prisma`` schema declaring a model. Pure; no ``symbol_id`` attached.
    *inputs*, when given, gains the files read and the helpers searched."""
    schema = read_prisma_schema(texts)
    if schema is None:
        return []
    code = {p: t for p, t in texts.items() if p.lower().endswith(SUFFIXES)}
    reader = _Reader(schema, code)
    wanted = [p for p in sorted(code) if PREFILTER_RE.search(code[p])]
    calls = {p: reader.calls(reader.file(p)) for p in wanted}
    out: list[StatementSite] = []
    for path in wanted:
        out.extend(reader.sites(reader.file(path), calls[path]))
    # A delegate handed on may be in a file with no query of its own.
    roots = {r.split(".")[0].split("[")[0] for r in reader.receivers}
    for path in sorted(code):
        if roots & set(_WORD_RE.findall(code[path])):
            out.extend(reader.escapes(reader.file(path)))
    out.extend(reader.constants())
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *schema.files, *reader.parsed})
        inputs["helpers"] = sorted({*inputs.get("helpers", ()), *reader._callers})
        inputs["prisma"] = ["schema"]
    return out


__all__ = ["PREFILTER_RE", "SUFFIXES", "read_prisma_sites"]
