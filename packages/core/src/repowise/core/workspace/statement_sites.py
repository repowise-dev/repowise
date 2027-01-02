"""A repository's statement sites, stored with every index: the ``statement_sites`` table.

Each row is one place that issues a database statement, with what the code
says about it: the table or database function, the verb, the columns or
arguments and the filter columns it sends, and the function holding it. A
production statement (``statement_stats``) joins to these rows through
:func:`repowise.core.evidence.statement_join.match_statement`.

What is read (Python; TypeScript and JavaScript in a repo with a Prisma
schema, :mod:`.prisma_queries`; Go literal SQL, :mod:`.go_queries`; Java
literal SQL and native queries, :mod:`.java_queries`; ceiling:
other languages issue no sites yet, so their statements stay unjoined, never
wrong):

* PostgREST client calls (``client.table("x").insert(...)``,
  ``.delete().eq("col", ...)``, ``client.rpc("fn", {"p_a": ...})``), their
  verb and columns read off the call chain;
* SQLAlchemy selects and ``Query`` objects, followed from where they are built
  to where they are sent, with their first table and column list
  (:mod:`.orm_queries`); ``insert(M)``, ``update(M)``, ``delete(M)``,
  ``session.add(M(...))`` and a select written some other way (``db.select``)
  by their model (``__tablename__``) or ``Table("x", ...)``;
* Django QuerySets, placed where they are evaluated, with their table, columns
  and filter columns, and the loads and writes Django sends with no code line
  (:mod:`.django_queries`);
* literal SQL strings inside functions;
* a table or function name held in a constant (in the file, or imported by
  name from another module of the repo), passed through a helper (the
  helper's caller passing it as a literal holds the site, up to three hops),
  or read from a constant table a loop walks (the helper holds the site);
* database schedules: ``cron.schedule(...)`` in SQL or Python files, each
  statement of the job as a site with no function;
* Prisma Client calls (``prisma.user.findMany({...})``) and literal SQL in
  TypeScript and JavaScript, against the repo's ``schema.prisma``;
* TypeORM repository, entity manager and query builder calls on decorated entities;
* literal SQL in Go functions that send it themselves (``db.Query(q, ...)``),
  and in a Go module's ``.sql`` files (with no function);
* literal SQL in Java methods that send it themselves (``JdbcTemplate``,
  ``JdbcClient``, JDBC) and Spring Data JPA native ``@Query`` methods, with
  the tables JPA maps kept open.

A name the index cannot read (only known at run time) is kept as a site with
no name, so it can make a join ambiguous but never wrong. Test, docs-example,
vendored and build files issue no production statements and are skipped
(``code_origin``).

:func:`refresh_statement_sites` is the one entry point the CLI and the hosted
indexer call, with their own session. A caller that has no reader for the table
leaves it out with :func:`without_statement_sites`.
"""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import posixpath
import re
import sys
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import chain, groupby
from pathlib import Path
from typing import Any, NamedTuple

from repowise.core.evidence.statement_join import (
    UNREAD_FILTER,
    Clauses,
    Columns,
    StatementShape,
    StatementSite,
    select_list,
    statement_shape,
)
from repowise.core.ingestion.source_mask import drop_bracketed
from repowise.core.pyparse import child_nodes, parse_python
from repowise.core.symbol_spans import symbol_at

from .django_queries import read_django_sites
from .go_queries import FUNC_NAME_RE as _GO_FUNC_NAME_RE
from .go_queries import PREFILTER_RE as _GO_PREFILTER_RE
from .go_queries import SENDS as _GO_SENDS
from .go_queries import SUFFIX as _GO_SUFFIX
from .go_queries import read_go_sites
from .java_queries import CLASS_RE as _JAVA_CLASS_RE
from .java_queries import CONFIG_RE as _JAVA_CONFIG_RE
from .java_queries import MANIFESTS as _JAVA_MANIFESTS
from .java_queries import MAPS_RE as _JAVA_MAPS_RE
from .java_queries import OTHER_JVM as _OTHER_JVM
from .java_queries import PREFILTER_RE as _JAVA_PREFILTER_RE
from .java_queries import SUFFIX as _JAVA_SUFFIX
from .java_queries import read_java_sites
from .kept_sites import SiteReads
from .orm_queries import FACTS, _string, names_table, read_orm_sites
from .prisma_queries import PREFILTER_RE as _PRISMA_PREFILTER_RE
from .prisma_queries import SUFFIXES as _PRISMA_SUFFIXES
from .prisma_queries import read_prisma_sites
from .repo_facts import NEVER_READ, RepoFact, RepoFacts, changed_texts, facts_moved, witness_gone
from .sql_text import reads_as_sql
from .sqlalchemy_models import DECLARES_RE, DECLARES_WORDS, declared_tables, declares_attribute
from .typeorm_queries import ENTITY_RE as _TYPEORM_ENTITY_RE
from .typeorm_queries import PREFILTER_RE as _TYPEORM_PREFILTER_RE
from .typeorm_queries import read_typeorm_sites
from .unread_files import UnreadFiles

_log = logging.getLogger("repowise.workspace.statement_sites")

#: Bumped when this module changes what a row holds (see :func:`sites_fingerprint`).
STATEMENT_SITES_VERSION = 16
_SUFFIXES = (".py", ".sql")
#: A file worth parsing: it names a client call, a model, SQL or a schedule.
_PREFILTER_RE = re.compile(
    rf"\.(?:rpc|table|from_|query)\s*\(|{DECLARES_RE.pattern}|cron\.schedule"
    r"|\b(?:sqlalchemy|sqlmodel|flask_sqlalchemy)\b"
    r"|(?<![.\w])(?:select|insert|update|delete)\s*\("
    r"|(?i:[\"']\s*(?:SELECT\s[^\"']*?\bFROM|INSERT\s+INTO|UPDATE\s+\S+\s+SET|DELETE\s+FROM)\b)"
)
#: What :data:`_PREFILTER_RE` cannot match without, as written and in lower case: far
#: quicker to look for.
_PREFILTER_PARTS = (".rpc", ".table", ".from_", ".query", *DECLARES_WORDS, "cron.schedule")
_PREFILTER_WORDS = ("sqlalchemy", "sqlmodel", "select", "insert", "update", "delete")
#: The files a site can be read in; elsewhere no query is seen.
STATEMENT_SUFFIXES = frozenset({*_SUFFIXES, *_PRISMA_SUFFIXES, _GO_SUFFIX, _JAVA_SUFFIX})
_WORD_RE = re.compile(r"[A-Za-z_]\w*")
_IMPORTS_DJANGO_RE = re.compile(
    r"^[ \t]*(?:from[ \t]+django\b|import[ \t][^\n#]*\bdjango\b)", re.MULTILINE
)
_CRON_RE = re.compile(r"\bcron\.(schedule|schedule_in_database)\s*\(", re.IGNORECASE)
_SQL_STRING_RE = re.compile(
    r"\$(?P<tag>(?:[A-Za-z_]\w*)?)\$(?P<dollar>.*?)\$(?P=tag)\$|'(?P<quoted>(?:[^']|'')*)'",
    re.DOTALL,
)
_MAX_HOPS = 3

_VERB_METHODS = {
    "select": "select",
    "insert": "insert",
    "upsert": "insert",
    "update": "update",
    "delete": "delete",
}
_FILTER_METHODS = frozenset(
    {
        "eq", "neq", "gt", "gte", "lt", "lte", "like", "ilike", "like_all_of",
        "like_any_of", "ilike_all_of", "ilike_any_of", "is_", "in_", "contains",
        "contained_by", "cs", "cd", "ov", "overlaps", "sl", "sr", "nxl", "nxr", "adj",
        "range_gt", "range_gte", "range_lt", "range_lte", "range_adjacent",
        "fts", "plfts", "phfts", "wfts", "text_search", "filter",
    }
)  # fmt: skip
#: Chain methods that change neither the verb, the columns nor the filters.
_NEUTRAL_METHODS = frozenset(
    {
        "execute", "limit", "range", "order", "single", "maybe_single", "csv",
        "explain", "returns", "options", "offset", "not_", "select",
    }
)  # fmt: skip
_ORM_VERBS = {"select": "select", "insert": "insert", "update": "update", "delete": "delete"}


# ---------------------------------------------------------------------------
# Reading Python
# ---------------------------------------------------------------------------


def _import_root(path: str, dotted: str) -> str:
    """The directory *path* is imported as *dotted* from ("" for the repo's top)."""
    parts = path[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return "/".join(parts[: len(parts) - len(dotted.split("."))])


def _import_root_above(path: str, dotted: str, importer: str) -> bool:
    """Whether the root *path* is imported as *dotted* from is a directory above *importer*."""
    root = _import_root(path, dotted)
    return not root or importer.startswith(root + "/")


def _module_names(path: str) -> list[str]:
    """Dotted names *path* may be imported as: every suffix of its package path."""
    parts = path[: -len(".py")].split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts[i:]) for i in range(len(parts)) if parts[i:]]


@dataclass
class _Function:
    module: _Module
    node: ast.FunctionDef | ast.AsyncFunctionDef
    qualname: str
    in_class: bool

    @property
    def name(self) -> str:
        return self.node.name

    def params(self) -> list[str]:
        a = self.node.args
        names = [p.arg for p in [*a.posonlyargs, *a.args]]
        if self.in_class and names and not self._static():
            names = names[1:]
        return names

    def node_params(self) -> set[str]:
        """Every name the function's signature binds (``self`` and ``*args`` included)."""
        a = self.node.args
        found = [*a.posonlyargs, *a.args, *a.kwonlyargs, *filter(None, (a.vararg, a.kwarg))]
        return {p.arg for p in found}

    def kwonly(self) -> list[str]:
        return [p.arg for p in self.node.args.kwonlyargs]

    def _static(self) -> bool:
        return any(
            isinstance(d, ast.Name) and d.id == "staticmethod" for d in self.node.decorator_list
        )


@dataclass
class _Module:
    path: str
    tree: ast.Module
    parents: dict[ast.AST, ast.AST] = field(default_factory=dict)
    constants: dict[str, str] = field(default_factory=dict)
    tables: dict[str, list[tuple[Any, ...]]] = field(default_factory=dict)
    imports: dict[str, tuple[str, str]] = field(default_factory=dict)
    module_aliases: dict[str, str] = field(default_factory=dict)
    bound: set[str] = field(default_factory=set)
    rebound: set[str] = field(default_factory=set)
    functions: list[_Function] = field(default_factory=list)
    function_of: dict[ast.AST, _Function] = field(default_factory=dict)
    #: Every node of a kind the scan reads, gathered in the one walk.
    nodes: list[ast.AST] = field(default_factory=list)
    classes: list[ast.ClassDef] = field(default_factory=list)
    #: Every ``import`` and ``from ... import`` of the module, wherever it stands.
    import_statements: list[ast.Import | ast.ImportFrom] = field(default_factory=list)
    #: Module-level ``name = functools.partial(f, key=...)``: name -> that call.
    partials: dict[str, ast.Call] = field(default_factory=dict)
    #: Per function node, the names its own ``from x import y`` binds (read once).
    local_imports: dict[ast.AST, dict[str, tuple[str, str]]] = field(default_factory=dict)
    #: Per function node, the names it binds itself (:func:`_local_names`); read on first use.
    local_names: dict[ast.AST, set[str]] | None = None
    #: The functions that read ``self`` and those that rebind it (:mod:`.instance_models`).
    self_uses: tuple[set[ast.AST], set[ast.AST]] | None = None
    _import_aliases: list[tuple[str, str]] | None = None
    _importing: frozenset[ast.AST] | None = None
    _reached_into: frozenset[str] | None = None
    _top_classes: Counter[str] | None = None
    _line_calls: Counter[tuple[int, str | None]] | None = None

    def calls_on(self, line: int, name: str | None) -> int:
        """How many calls of *name* start on *line*."""
        if self._line_calls is None:
            self._line_calls = Counter(
                (node.lineno, _callee_name(node))
                for node in self.nodes
                if isinstance(node, ast.Call)
            )
        return self._line_calls[line, name]

    def top_classes(self) -> Counter[str]:
        """How many top-level classes of each name the module defines."""
        if self._top_classes is None:
            self._top_classes = Counter(
                c.name for c in self.tree.body if isinstance(c, ast.ClassDef)
            )
        return self._top_classes

    def import_aliases(self) -> list[tuple[str, str]]:
        """Every ``from x import name as other`` in the module, anywhere: (other, name)."""
        if self._import_aliases is None:
            self._import_aliases = [
                (alias.asname, alias.name)
                for node in self.import_statements
                if isinstance(node, ast.ImportFrom)
                for alias in node.names
                if alias.asname and alias.asname != alias.name
            ]
        return self._import_aliases

    def importing(self) -> frozenset[ast.AST]:
        """The nodes of the functions with an import somewhere inside."""
        if self._importing is None:
            found: set[ast.AST] = set()
            for stmt in self.import_statements:
                fn = self.enclosing(stmt)
                while fn is not None:
                    found.add(fn.node)
                    fn = self.enclosing(fn.node)
            self._importing = frozenset(found)
        return self._importing

    def reached_into(self) -> frozenset[str]:
        """Every name the module takes an attribute or an item of (``NAME.x``, ``NAME[x]``)."""
        if self._reached_into is None:
            self._reached_into = frozenset(
                node.value.id
                for node in ast.walk(self.tree)
                if isinstance(node, (ast.Attribute, ast.Subscript))
                and isinstance(node.value, ast.Name)
            )
        return self._reached_into

    def enclosing(self, node: ast.AST) -> _Function | None:
        cur = self.parents.get(node)
        while cur is not None:
            found = self.function_of.get(cur)
            if found is not None:
                return found
            cur = self.parents.get(cur)
        return None


#: What :attr:`_Module.nodes` gathers.
_SCANNED = frozenset({ast.Call, ast.Constant, ast.Name, ast.Attribute, ast.Assign, ast.JoinedStr})
_CHILDLESS = frozenset({ast.Constant, ast.Name})


def _parse(path: str, text: str) -> _Module | None:
    try:
        tree = parse_python(text)
    except (SyntaxError, ValueError):
        return None
    mod = _Module(path, tree)
    parents, nodes = mod.parents, mod.nodes
    package = posixpath.dirname(path).replace("/", ".")
    if path.endswith("/__init__.py"):
        package = path[: -len("/__init__.py")].replace("/", ".")
    # ``ast.walk``'s order, listing each node's children once.
    todo: deque[ast.AST] = deque([tree])
    while todo:
        parent = todo.popleft()
        kind = type(parent)
        if kind not in _CHILDLESS:
            children = child_nodes(parent)
            for child in children:
                parents[child] = parent
            todo.extend(children)
        if kind in _SCANNED:
            nodes.append(parent)
        elif isinstance(parent, ast.ClassDef):
            mod.classes.append(parent)
        elif isinstance(parent, (ast.Import, ast.ImportFrom)):
            mod.import_statements.append(parent)
    for stmt in tree.body:
        _read_module_statement(mod, stmt, package)
    for name in mod.rebound:
        mod.constants.pop(name, None)
        mod.tables.pop(name, None)
    _drop_bound_heads(mod)
    _collect_functions(mod, tree, (), False)
    return mod


def _read_module_statement(mod: _Module, stmt: ast.stmt, package: str) -> None:
    if isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
        mod.rebound.add(stmt.target.id)
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        value = stmt.value
        for target in targets:
            for name in ast.walk(target):
                if isinstance(name, ast.Name):
                    # Bound twice (``if``/``else``, a later reassignment): no one value.
                    if name.id in mod.bound:
                        mod.rebound.add(name.id)
                    mod.bound.add(name.id)
            if not isinstance(target, ast.Name) or value is None:
                continue
            _read_partial(mod, target.id, value)
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                mod.constants[target.id] = value.value
            else:
                rows = _constant_rows(value)
                if rows is not None:
                    mod.tables[target.id] = rows
    elif isinstance(stmt, ast.ImportFrom):
        base = stmt.module or ""
        if stmt.level:
            parts = package.split(".") if package else []
            keep = len(parts) - (stmt.level - 1)
            if keep < 0:
                return
            base = ".".join([*parts[:keep], *([base] if base else [])])
        for alias in stmt.names:
            local = alias.asname or alias.name
            mod.imports[local] = (base, alias.name)
    elif isinstance(stmt, ast.Import):
        for alias in stmt.names:
            mod.module_aliases[alias.asname or alias.name] = alias.name
    elif isinstance(stmt, (ast.If, ast.Try)):
        # ``if TYPE_CHECKING:`` and ``try: import`` blocks still bind names.
        for inner in [*stmt.body, *getattr(stmt, "orelse", [])]:
            _read_module_statement(mod, inner, package)


#: ``partial`` callables whose calls are ``functools.partial``'s: funcy's is a
#: re-export of it (``from functools import partial`` in ``funcy/funcs.py``, and
#: documented as "A re-export of functools.partial()"). Any other library's
#: ``partial`` may do anything with the query it is handed: never followed.
_PARTIALS = frozenset({("functools", "partial"), ("funcy", "partial")})


def _read_partial(mod: _Module, name: str, value: ast.expr) -> None:
    """``name = partial(f, ...)``: kept until the module is read (see
    :func:`_drop_bound_heads`)."""
    wrapped = _partial_call(mod, value)
    if wrapped is not None:
        mod.partials[name] = wrapped


def _drop_bound_heads(mod: _Module) -> None:
    """A partial whose function name the module also assigns (another
    partial, wherever it sits, or any value) wraps who knows what: dropped."""
    for name in [n for n, w in mod.partials.items() if w.args[0].id in mod.bound]:  # type: ignore[attr-defined]
        del mod.partials[name]


def _partial_call(mod: _Module, value: ast.expr) -> ast.Call | None:
    """*value* when it is ``partial(f, key=...)`` on a bare function name *f*,
    adding keywords only: its calls pass their positional arguments to *f*
    unchanged, and a keyword it sets is not *f*'s default."""
    if not (isinstance(value, ast.Call) and len(value.args) == 1) or any(
        kw.arg is None for kw in value.keywords
    ):
        return None
    func = value.func
    owner = func.value if isinstance(func, ast.Attribute) else func
    if isinstance(owner, ast.Name) and (owner.id in mod.bound or _defines_top_name(mod, owner.id)):
        return None  # ``partial`` / ``ft`` bound again in the module: not functools'
    named = (isinstance(func, ast.Name) and mod.imports.get(func.id) in _PARTIALS) or (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and (mod.module_aliases.get(func.value.id), func.attr) in _PARTIALS
    )
    return value if named and isinstance(value.args[0], ast.Name) else None


def _defines_top_name(mod: _Module, name: str) -> bool:
    """A ``def`` or ``class`` of *name* at the module's top level."""
    return any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name
        for n in mod.tree.body
    )


def _constant_rows(value: ast.expr) -> list[tuple[Any, ...]] | None:
    """A literal tuple, list or set of constants or of tuples of them; else None."""
    if not isinstance(value, (ast.Tuple, ast.List, ast.Set)):
        return None
    try:
        literal = ast.literal_eval(value)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        return None
    rows = [tuple(row) if isinstance(row, (tuple, list)) else (row,) for row in literal]
    return rows or None


#: The nodes that can hold a ``def``: an expression never does.
_HOLDS_DEFS = (ast.stmt, ast.excepthandler, ast.match_case)


def _collect_functions(mod: _Module, node: ast.AST, scope: tuple[str, ...], in_class: bool) -> None:
    for child in child_nodes(node):
        if not isinstance(child, _HOLDS_DEFS):
            continue
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn = _Function(mod, child, ".".join([*scope, child.name]), in_class)
            mod.functions.append(fn)
            mod.function_of[child] = fn
            _collect_functions(mod, child, (*scope, child.name), False)
        elif isinstance(child, ast.ClassDef):
            _collect_functions(mod, child, (*scope, child.name), True)
        else:
            _collect_functions(mod, child, scope, in_class)


@dataclass(frozen=True)
class _Value:
    """What an expression holds: names (``kind`` literal, constant, data) or a parameter."""

    kind: str
    names: tuple[str, ...] = ()
    param: str | None = None
    function: _Function | None = None


@dataclass(frozen=True)
class _Template:
    """A site whose name or columns a helper's caller supplies."""

    site: StatementSite
    name: _Value | None
    columns_param: str | None
    function: _Function


#: ``(caller file, call line) -> callee symbol ids`` from the stored code graph.
GraphCalls = Mapping[tuple[str, int], frozenset[str]]
#: The lowest ``calls`` edge confidence a placement takes: resolved through an
#: import, a package or one ancestor (docs/layers/GRAPH.md); a repo-wide name
#: match (0.75 and below) never places a call.
_GRAPH_FLOOR = 0.85


def graph_calls(
    edges: Iterable[tuple[str, str, float, str | None]],
) -> dict[tuple[str, int], frozenset[str]]:
    """``(caller file, line) -> callees`` from stored ``calls`` edges
    ``(source symbol, target symbol, confidence, call_lines_json)``, the ones
    at or above :data:`_GRAPH_FLOOR` with one call line: an edge keeps the
    highest confidence of its calls, so one with several lines may hold a
    weaker guess beside the import-resolved call."""
    out: dict[tuple[str, int], set[str]] = {}
    for source, target, confidence, lines in edges:
        if confidence < _GRAPH_FLOOR or "::" not in source or not lines:
            continue
        try:
            numbers = json.loads(lines)
        except ValueError:
            continue
        if isinstance(numbers, list) and len(numbers) == 1 and isinstance(numbers[0], int):
            out.setdefault((source.split("::", 1)[0], numbers[0]), set()).add(target)
    return {key: frozenset(found) for key, found in out.items()}


#: A line that assigns a name (``name = ...``, ``name: T = ...``, ``a, name = ...``).
_ASSIGNED_RE = re.compile(
    r"(?m)^[ \t]*(?:[\w.]+[ \t]*,[ \t]*)*([A-Za-z_]\w*)[ \t]*(?:,[^=\n]*)?(?::[^=\n]*)?=(?!=)"
)
#: Calls that reach an attribute by its name in a string.
_BY_NAME_CALLS = frozenset(
    {"getattr", "hasattr", "setattr", "delattr", "attrgetter", "methodcaller"}
)


def _file_references(text: str) -> frozenset[str] | None:
    """The names *text*'s code may reach other than by calling them: read or
    replaced (``x.name = f``), imported under another name, or named in a
    string (``getattr(m, "name")``, ``"app.tasks.name"``). Comments and prose
    say nothing. None when it does not parse."""
    try:
        tree = parse_python(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    by_name = {
        id(arg)
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and _last_name(n.func) in _BY_NAME_CALLS
        for arg in n.args[:2]
    }
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Name, ast.Attribute)) and id(node) not in called:
            found.add(node.id if isinstance(node, ast.Name) else node.attr)
        elif isinstance(node, ast.alias) and node.asname and node.asname != node.name:
            found.add(node.name.rpartition(".")[2])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            found.update(_string_names(node.value, id(node) in by_name))
    return frozenset(found)


def _times_said(text: str, name: str) -> tuple[int, int]:
    """How often *text* says *name*, and how often it calls it."""
    found = re.findall(rf"{name}(?<!\w{name})\b(\s*\()?", text)
    return len(found), len(found) - found.count("")


def _names_uncalled(text: str, name: str) -> bool:
    """Whether *text*'s code may reach *name* other than by calling it."""
    said, calls = _times_said(text, name)
    if said <= calls:
        return False
    found = _file_references(text)
    return found is None or name in found


def _may_serve(text: str, name: str) -> bool:
    """Whether *text* defines, assigns or imports *name*."""
    word = re.escape(name)
    serves = rf"(?:class|def)\s+{word}\b|^[^\S\n]*{word}\s*[:=]|\bimport\b[^\n]*(?:\b{word}\b|\*)"
    return (name in text or "*" in text) and re.search(serves, text, re.M) is not None


#: What a file's text may say of a name for an answer to rest on it (``RepoFacts.rests_on``).
_WITNESS: dict[str, Callable[[str, str], bool]] = {
    "uncalled": _names_uncalled,
    "assigns": lambda text, name: name in _ASSIGNED_RE.findall(text),
    "serves": _may_serve,
    "declares": declares_attribute,
    "table": names_table,
}


def _string_names(value: str, by_name: bool) -> list[str]:
    """The names a string reaches code by: the whole string handed to
    ``getattr`` and the like, or the last part of a dotted path."""
    if by_name:
        return [value]
    if re.fullmatch(r"[A-Za-z_][\w.]*[.:][A-Za-z_]\w*", value):
        return [re.split(r"[.:]", value)[-1]]
    return []


def _callee_name(call: ast.Call) -> str | None:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else None


class _Repo:
    """Every parsed module, and the lookups across them."""

    def __init__(
        self,
        texts: Mapping[str, str],
        graph: GraphCalls | None = None,
        origins: Mapping[str, str] | None = None,
        unread: UnreadFiles | None = None,
    ) -> None:
        self.texts = texts
        #: Files left out of the read, which the lookups know by their text.
        self.unread = unread if unread is not None else UnreadFiles(texts)
        #: The stored code graph's calls (see :func:`graph_calls`); empty without one.
        self.graph: GraphCalls = graph or {}
        #: Stored ``code_origin`` per path (see :meth:`origin`); empty without an index.
        self.origins: Mapping[str, str] = origins or {}
        self.modules: dict[str, _Module] = {}
        #: Each dotted name, the files it may import (every suffix of a path).
        self.by_dotted: dict[str, list[str]] = {}
        for path in texts:
            if path.endswith(".py"):
                for dotted in _module_names(path):
                    self.by_dotted.setdefault(dotted, []).append(path)
        self.models: dict[str, str | None] = {}
        self.top_packages = {dotted.split(".")[0] for dotted in self.by_dotted}
        self._unparsed: set[str] = set(self.unread)
        #: Per Python file, every name in it; read on first use.
        self._words: dict[str, frozenset[str]] | None = None
        #: Per name, how often a file says it and how often it calls it (:meth:`_said`).
        self._said_in: dict[tuple[str, str], tuple[int, int]] = {}
        #: Per (file, name), whether the file may serve an import of the name.
        self._serves: dict[tuple[str, str], bool] = {}
        #: Per Python file not parsed, what its code reaches by name (:func:`_file_references`).
        self._references: dict[str, frozenset[str] | None] = {}
        #: Per Python file, the names it assigns; read when one of them is asked for.
        self._assigned: dict[str, frozenset[str]] = {}
        #: Names a read consulted beyond its helpers and models (classes whose
        #: constructions it read, attributes and methods it looked up): a new
        #: file that names one may change the read (:func:`_record_inputs`).
        self.consulted: set[str] = set()
        self.facts = RepoFacts(texts, self.origin)

    def origin(self, path: str) -> str:
        """*path*'s stored ``code_origin``, else :func:`~repowise.core.code_origin.path_origin`."""
        from repowise.core.code_origin import path_origin

        return self.origins.get(path) or path_origin(path)

    def module(self, path: str) -> _Module | None:
        if path not in self.modules:
            text = self.texts.get(path)
            parsed = None
            if text is not None and path not in self._unparsed:
                try:
                    parsed = _parse(path, text)
                except Exception as exc:  # nested deeper than ``ast`` or the walk reads
                    _log.debug("statement sites: %s does not parse", path, exc_info=exc)
                if parsed is None:
                    self.unread.unparsed.add(path)
            if parsed is None:
                self._unparsed.add(path)
                return None
            self.modules[path] = parsed
        return self.modules[path]

    def _named(self) -> dict[str, frozenset[str]]:
        """Per Python file, every name in its text."""
        if self._words is None:
            self._words = {
                path: frozenset(_WORD_RE.findall(text))
                for path, text in self.texts.items()
                if path.endswith(".py")
            }
        return self._words

    def _said(self, path: str, name: str) -> tuple[int, int]:
        """How often *path*'s text says *name*, and how often it calls it."""
        if (path, name) not in self._said_in:
            self._said_in[path, name] = _times_said(self.texts[path], name)
        return self._said_in[path, name]

    def calling(self, *names: str, calls_only: bool = False) -> list[str]:
        """The Python files not parsed yet that name (or, *calls_only*, call) any of *names*."""
        wanted = frozenset(names)
        return [
            path
            for path, words in self._named().items()
            if not wanted.isdisjoint(words)
            and path not in self.modules
            and path not in self._unparsed
            and (not calls_only or any(self._said(path, n)[1] for n in wanted & words))
        ]

    def named_uncalled(self, name: str) -> bool:
        """Whether a file not parsed names *name* other than to call it (a
        reference). The word count is a floor (a comment or a docstring says
        ``all`` too); a file over it is read for what its code reaches by name.
        A file that could not be read may call it with anything."""
        for path, words in self._named().items():
            if name not in words or path in self.modules:
                continue
            said, calls = self._said(path, name)
            if path in self.unread and calls:
                return True
            if said > calls and self._reaches(path, name):
                self.facts.rests_on(path, "uncalled", name)
                return True
        return False

    def assigns(self, name: str) -> bool:
        """Whether a Python file assigns *name* (``name = ...``, ``name: T = ...``):
        then ``mod.name`` may be another callable than the function of that name."""
        for path, words in self._named().items():
            if name not in words:
                continue
            if path not in self._assigned:
                self._assigned[path] = frozenset(_ASSIGNED_RE.findall(self.texts[path]))
            if name in self._assigned[path]:
                self.facts.rests_on(path, "assigns", name)
                return True
        return False

    def naming(self, name: str) -> list[_Module] | None:
        """Every module whose code names *name*, parsed; None when one that may
        cannot be parsed."""
        out = []
        for path, words in self._named().items():
            if name not in words:
                continue
            mod = self.module(path)
            if mod is None:
                return None
            out.append(mod)
        return out

    def _reaches(self, path: str, name: str) -> bool:
        """Whether *path*'s code may reach *name* other than by calling it; a
        file that does not parse may."""
        if path not in self._references:
            self._references[path] = _file_references(self.texts.get(path, ""))
        found = self._references[path]
        return found is None or name in found

    def defined_sends(self) -> frozenset[str]:
        """The names of :data:`_WHOLE_TEXT_CALLS` a production function of the repo defines."""
        return self.facts.get(_DEFINED_SENDS)

    def module_named(
        self, dotted: str, importer: str | None = None, name: str | None = None
    ) -> _Module | None:
        """The repo module *dotted* imports *name* from, in the file at *importer*.

        A name only one file can be imported as is that file. When several can
        (``from models import App`` in a repo that holds ``api/models/`` and
        ``api/core/rag/models/``), the one whose import root is a directory
        above *importer* is, when only one is (the repo's own top level alone
        proves nothing) and no other of them names *name*: Python resolves an
        absolute import from a root on its path, and a file's own source root
        sits above it, but a launcher may put another root first, so only an
        import the others could not satisfy is read. Ceiling: a root beside
        the importer's is never chosen; upgrade path: read the project's path
        settings (``pyproject``, ``setup.cfg``).
        """
        paths = self.by_dotted.get(dotted) or []
        if len(paths) > 1:
            paths = self._one_above(paths, dotted, importer, name)
        return self.module(paths[0]) if len(paths) == 1 else None

    def _one_above(
        self, paths: list[str], dotted: str, importer: str | None, name: str | None
    ) -> list[str]:
        """The one of *paths* :meth:`module_named` reads (see there), else none."""
        above = [p for p in paths if importer and _import_root_above(p, dotted, importer)]
        if name is None or len(above) != 1 or _import_root(above[0], dotted) == "":
            return []
        # Another candidate that defines, assigns or imports *name* could serve it.
        if any(self._may_serve(p, name) for p in paths if p != above[0]):
            return []
        return above

    def _may_serve(self, path: str, name: str) -> bool:
        """Whether *path* defines, assigns or imports *name*, as its text says."""
        if (path, name) not in self._serves:
            self._serves[path, name] = _may_serve(self.texts.get(path, ""), name)
            if self._serves[path, name]:
                self.facts.rests_on(path, "serves", name)
        return self._serves[path, name]

    def graph_target(self, mod: _Module, call: ast.Call) -> _Function | None:
        """The one module-level repo function the stored code graph resolves
        *call* to (through an import or a package re-export), or None."""
        name = _callee_name(call)
        found = [
            t for t in self.graph.get((mod.path, call.lineno), ()) if t.rsplit("::", 1)[-1] == name
        ]
        if len(found) != 1 or mod.calls_on(call.lineno, name) != 1:
            return None  # two calls of the name on the line: which one the edge is, unknown
        path, _, qualname = found[0].partition("::")
        other = self.module(path)
        if other is None or "::" in qualname:
            return None
        matches = [f for f in other.functions if f.qualname == qualname]
        return matches[0] if len(matches) == 1 else None

    def graph_calls(self, mod: _Module, callee: ast.AST, target: _Function) -> bool:
        """Whether *callee* is a call's callee the stored code graph resolves to
        *target* alone (a reference that is not called has no call edge)."""
        call = mod.parents.get(callee)
        if not isinstance(call, ast.Call) or call.func is not callee:
            return False
        return self.graph_target(mod, call) is target

    def constant(self, mod: _Module, name: str) -> str | None:
        if name in mod.constants:
            return mod.constants[name]
        if name in mod.imports:
            source, original = mod.imports[name]
            other = self.module_named(source, mod.path, original)
            if other is not None and other is not mod:
                return other.constants.get(original)
        return None

    def constant_table(self, mod: _Module, name: str) -> list[tuple[Any, ...]] | None:
        if name in mod.tables:
            return mod.tables[name]
        if name in mod.imports:
            source, original = mod.imports[name]
            other = self.module_named(source, mod.path, original)
            if other is not None and other is not mod:
                return other.tables.get(original)
        return None


def _name_value(repo: _Repo, mod: _Module, fn: _Function | None, expr: ast.expr) -> _Value | None:
    """What a table or function name argument holds, read without running anything."""
    literal = _string(expr)
    if literal is not None:
        return _Value("literal", (literal,))
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        return _attribute_value(repo, mod, expr)
    if not isinstance(expr, ast.Name):
        return None
    return _scoped_value(repo, mod, fn, expr.id)


def _attribute_value(repo: _Repo, mod: _Module, expr: ast.Attribute) -> _Value | None:
    """``names.EVENTS``: a constant of another module of the repo."""
    owner = expr.value.id  # type: ignore[attr-defined]
    alias = mod.module_aliases.get(owner)
    other = repo.module_named(alias, mod.path, expr.attr) if alias else None
    if other is None and owner in mod.imports:
        source, original = mod.imports[owner]
        dotted = f"{source}.{original}" if source else original
        other = repo.module_named(dotted, mod.path, expr.attr)
    if other is not None and expr.attr in other.constants:
        return _Value("constant", (other.constants[expr.attr],))
    return None


def _scoped_value(repo: _Repo, mod: _Module, fn: _Function | None, name: str) -> _Value | None:
    """What *name* holds where *fn* reads it: a local, a parameter, or a module constant."""
    holder = fn
    while holder is not None:
        is_param = name in holder.params() or name in holder.kwonly()
        if _assigned(holder, name):
            if is_param:
                return None  # a caller's value or a local one: no single answer
            local = _local_string(holder, name)
            if local is not None:
                return _Value("literal", (local,))
            data = _loop_data(repo, mod, holder, name)
            return _Value("data", tuple(data)) if data else None
        if is_param:
            return _Value("param", param=name, function=holder)
        holder = mod.enclosing(holder.node)
    constant = repo.constant(mod, name)
    return _Value("constant", (constant,)) if constant is not None else None


def _assigned(fn: _Function, name: str) -> bool:
    for node in _own_nodes(fn):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(
            node,
            (ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor, ast.comprehension),
        ):
            targets = [node.target]
        for t in targets:
            if any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(t)):
                return True
    return False


def _own_nodes(fn: _Function) -> Iterator[ast.AST]:
    """Nodes of *fn*'s body, not those of functions nested in it."""
    stack: list[ast.AST] = list(fn.node.body)
    while stack:
        node = stack.pop()
        yield node
        for child in child_nodes(node):
            if not isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
            ):
                stack.append(child)


def _local_string(fn: _Function, name: str) -> str | None:
    values = set()
    for node in _own_nodes(fn):
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == name for t in node.targets)
        ) or (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            values.add(_string(node.value))
        elif isinstance(node, (ast.AugAssign, ast.For, ast.AsyncFor, ast.comprehension)) and any(
            isinstance(n, ast.Name) and n.id == name for n in ast.walk(node.target)
        ):
            return None
    return values.pop() if len(values) == 1 and None not in values else None


def _loop_data(repo: _Repo, mod: _Module, fn: _Function, name: str) -> list[str] | None:
    """The names *name* takes in a loop over a constant table, when that is all it is."""
    out: list[str] = []
    for node in _own_nodes(fn):
        if not isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            continue
        position = _loop_position(node.target, name)
        if position is None:
            continue
        rows = (
            repo.constant_table(mod, node.iter.id)
            if isinstance(node.iter, ast.Name)
            else _constant_rows(node.iter)
        )
        column = [row[position] if position < len(row) else None for row in rows or ()]
        if not column or not all(isinstance(v, str) for v in column):
            return None
        out.extend(column)
    return out or None


def _loop_position(target: ast.expr, name: str) -> int | None:
    """Where *name* sits in a loop target: ``name`` is 0, ``(a, name, b)`` is 1."""
    if isinstance(target, ast.Name):
        return 0 if target.id == name else None
    if isinstance(target, ast.Tuple):
        hits = [i for i, e in enumerate(target.elts) if isinstance(e, ast.Name) and e.id == name]
        return hits[0] if hits else None
    return None


def _columns(fn: _Function | None, expr: ast.expr | None) -> Columns | None:
    """The keys a dict (or list of dicts) argument sends, as far as the code says."""
    if expr is None:
        return None
    if isinstance(expr, ast.Dict):
        known, spread = set(), False
        for key in expr.keys:
            if key is None:
                spread = True  # ``**other``: more keys the code does not name
            elif _string(key) is None:
                spread = True  # a computed key: one more the code does not name
            else:
                known.add(_string(key))
        return Columns(frozenset(known), frozenset(), closed=not spread)
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "dict":
        if expr.args:
            return None
        names = [k.arg for k in expr.keywords]
        return Columns(frozenset(n for n in names if n), frozenset(), closed=None not in names)
    if isinstance(expr, (ast.List, ast.Tuple)):
        return _union([_columns(fn, e) for e in expr.elts])
    if isinstance(expr, (ast.ListComp, ast.GeneratorExp)):
        return _columns(fn, expr.elt)
    if isinstance(expr, ast.Name) and fn is not None:
        return _local_columns(fn, expr.id)
    return None


def _union(parts: list[Columns | None]) -> Columns | None:
    if not parts or any(p is None for p in parts):
        return None
    known = [p for p in parts if p is not None]
    required = frozenset.intersection(*(p.required for p in known))
    every = frozenset.union(*(p.required | p.optional for p in known))
    return Columns(required, every - required, all(p.closed for p in known))


_MUTATORS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "append", "extend"})


def _names(node: ast.AST, name: str) -> bool:
    """Whether *node* binds or mentions *name* anywhere inside it."""
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(node))


@dataclass
class _DictUses:
    """What a function does with one local dict, read node by node (:func:`_local_columns`)."""

    fn: _Function
    name: str
    assigned: list[Columns | None] = field(default_factory=list)
    always: set[str] = field(default_factory=set)
    maybe: set[str] = field(default_factory=set)
    closed: bool = True
    passed: int = 0
    lost: bool = False

    def read(self, node: ast.AST) -> None:
        if isinstance(node, ast.Name):
            self._load(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                self._store(node, target)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension, ast.With, ast.AsyncWith)):
            self.lost = self.lost or _names(_target(node), self.name)
        elif isinstance(node, ast.Delete):
            self.lost = self.lost or any(_names(t, self.name) for t in node.targets)
        elif isinstance(node, ast.AugAssign):
            self.closed = self.closed and not _names(node.target, self.name)
        elif isinstance(node, ast.Attribute) and node.attr in _MUTATORS:
            self.closed = self.closed and not _names(node.value, self.name)

    def _load(self, node: ast.Name) -> None:
        if node.id != self.name or not isinstance(node.ctx, ast.Load):
            return
        parent = self.fn.module.parents.get(node)
        if isinstance(parent, ast.keyword):
            parent = self.fn.module.parents.get(parent)
        if isinstance(parent, ast.Call) and parent.func is not node:
            self.passed += 1

    def _store(self, node: ast.stmt, target: ast.expr) -> None:
        if isinstance(target, ast.Name) and target.id == self.name:
            self.assigned.append(_columns(self.fn, node.value))  # type: ignore[attr-defined]
            return
        if not (isinstance(target, ast.Subscript) and _names(target.value, self.name)):
            return
        key = _string(target.slice)
        if key is None:
            self.closed = False
        elif node in self.fn.node.body:
            self.always.add(key)
        else:
            self.maybe.add(key)


def _local_columns(fn: _Function, name: str) -> Columns | None:
    """The keys of a local dict: what it is assigned, plus keys set on it later."""
    uses = _DictUses(fn, name)
    for node in _own_nodes(fn):
        uses.read(node)
    base = _union(uses.assigned) if uses.assigned and not uses.lost else None
    if base is None:
        return None
    required = base.required | uses.always
    optional = (base.optional | uses.maybe) - required
    # Handed to another call besides the one that sends it: that call may add keys.
    return Columns(required, optional, base.closed and uses.closed and uses.passed <= 1)


def _target(node: ast.AST) -> ast.AST:
    if isinstance(node, (ast.With, ast.AsyncWith)):
        return ast.Tuple(
            elts=[i.optional_vars for i in node.items if i.optional_vars], ctx=ast.Load()
        )
    return node.target  # type: ignore[attr-defined]


def _chain(mod: _Module, call: ast.Call) -> tuple[list[tuple[str, ast.Call]], ast.AST]:
    """The methods called on *call*'s result, in order, and the chain's top node."""
    methods: list[tuple[str, ast.Call]] = []
    node: ast.AST = call
    while True:
        parent = mod.parents.get(node)
        if isinstance(parent, ast.Attribute) and parent.value is node:
            grand = mod.parents.get(parent)
            if isinstance(grand, ast.Call) and grand.func is parent:
                methods.append((parent.attr, grand))
                node = grand
                continue
            if parent.attr == "not_":
                node = parent  # ``.not_.eq(...)``: a property, the chain goes on
                continue
        return methods, node


def _filter_column(
    name: str, call: ast.Call, repo: _Repo, mod: _Module, fn: _Function | None
) -> list[str] | None:
    """The column a filter call tests, or None when the code does not say."""
    if name == "match":
        cols = _columns(fn, call.args[0] if call.args else None)
        return sorted(cols.required) if cols is not None and cols.closed else None
    if not call.args:
        return None
    value = _name_value(repo, mod, fn, call.args[0])
    if value is not None and value.kind in ("literal", "constant") and len(value.names) == 1:
        # ``data->>key`` tests the ``data`` column.
        return [value.names[0].split("->")[0].strip().lower()]
    return None


@dataclass
class _ChainRead:
    """What a PostgREST builder chain says: verb, columns, filter columns (:func:`_postgrest_table_site`)."""

    repo: _Repo
    mod: _Module
    fn: _Function | None
    closed: bool
    verb: str | None = None
    columns: Columns | None = None
    required: set[str] = field(default_factory=set)
    optional: set[str] = field(default_factory=set)
    conflicting: bool = False
    #: The verb method (``upsert`` is an insert) and its call.
    method: str | None = None
    verb_call: ast.Call | None = None
    #: Each ``.order(...)`` call, with whether it sits in the first chain.
    orders: list[tuple[bool, ast.Call]] = field(default_factory=list)
    #: What ``.select(...)`` reads, its arguments joined; None when one is not a string.
    select_text: str | None = None

    def read(self, name: str, link: ast.Call, first: bool) -> None:
        if name == "order":
            self.orders.append((first, link))
        if name in _VERB_METHODS:
            # ``t = client.table("x")`` then ``t.insert(...)`` and ``t.delete()``:
            # one builder, several statements; none of them is known.
            self.conflicting = self.conflicting or not first
            if self.verb is None:
                self._verb(name, link)
        elif name in _FILTER_METHODS or name == "match":
            found = _filter_column(name, link, self.repo, self.mod, self.fn)
            if found is None:
                self.closed = False
            else:
                (self.required if first else self.optional).update(found)
        elif name not in _NEUTRAL_METHODS:
            self.closed = False  # ``or_`` and anything unknown may filter more

    def _verb(self, name: str, link: ast.Call) -> None:
        self.verb = _VERB_METHODS[name]
        self.method, self.verb_call = name, link
        first_arg = link.args[0] if link.args else None
        if name != "select":
            self.columns = _columns(self.fn, first_arg)
            return
        text = self.select_text = _select_text(self.repo, self.mod, self.fn, link)
        self.columns = _select_columns(text)
        if text is not None and ("(" in text or "!" in text):
            self.closed = False  # an embedded resource joins on more columns

    def filters(self) -> Columns | None:
        if self.verb == "insert":
            return None
        return Columns(
            frozenset(self.required), frozenset(self.optional - self.required), self.closed
        )

    def clauses(self, read_whole: bool) -> Clauses | None:
        """What the chain says beyond verb and columns (*read_whole*: every
        link of the builder was read, so a missing ``.order`` means none)."""
        if self.conflicting or self.verb_call is None:
            return None
        if self.verb == "select":
            return Clauses(
                star=_star(self.select_text),
                order=self._order(read_whole),
                counted=_counted(self.verb_call),
            )
        returns = _keyword_flag(self.verb_call, "returning", _RETURNING, default=True)
        if self.verb == "insert":
            upsert = (
                True
                if self.method == "upsert"
                else _keyword_flag(self.verb_call, "upsert", _BOOLS, default=False)
            )
            return Clauses(upsert=upsert, returns=returns)
        return Clauses(returns=returns)

    def _order(self, read_whole: bool) -> tuple[str, ...] | None:
        """The one ``.order("col")`` of a whole chain, () with none, None when
        unsure: an order in a builder extended later may not run, and several
        calls combine by client version."""
        if not read_whole or len(self.orders) > 1:
            return None
        if not self.orders:
            return ()
        first, call = self.orders[0]
        column = _string(call.args[0]) if call.args else None
        if not first or column is None or not _PLAIN_COLUMN_RE.match(column):
            return None
        if any(kw.arg in (None, "foreign_table", "referenced_table") for kw in call.keywords):
            return None
        return (column.lower(),)


def _schema_of(call: ast.Call) -> str | None:
    """``client.schema("x").table("t")``: ``x``; a schema the code does not spell is "?"."""
    owner = call.func.value if isinstance(call.func, ast.Attribute) else None
    if not (
        isinstance(owner, ast.Call)
        and isinstance(owner.func, ast.Attribute)
        and owner.func.attr == "schema"
    ):
        return None
    return ((_string(owner.args[0]) if owner.args else None) or "?").lower()


def _imports_postgrest(mod: _Module) -> bool:
    """Whether *mod* imports a PostgREST client (``supabase``, ``postgrest``)."""
    for node in mod.import_statements:
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif node.level == 0:
            names = [node.module or ""]
        else:
            continue
        if any(name.split(".")[0] in ("supabase", "postgrest") for name in names):
            return True
    return False


def _postgrest_table_site(
    repo: _Repo, mod: _Module, fn: _Function | None, call: ast.Call
) -> tuple[StatementSite, _Value | None] | None:
    methods, top = _chain(mod, call)
    chains = [methods]
    closed = bool(methods) and methods[-1][0] == "execute"
    # ``q = client.table("x").delete().eq(...)``, then ``q.lte(...).execute()``.
    extended = _extensions(mod, fn, top) if not closed and fn is not None else None
    if extended is not None:
        chains.extend(extended)
        closed = True
    # ``rows_in(lambda: client.table("x").select(...), "id", ids)``: the helper's filters.
    handed = _handed_on_filters(repo, mod, top) if not closed else None
    closed = closed or handed is not None
    chain = _ChainRead(repo, mod, fn, closed)
    for i, links in enumerate(chains):
        for name, link in links:
            chain.read(name, link, first=i == 0)
    chain.required.update(handed or ())
    # ``urls.table(database, name)`` is any object's ``table`` method. A PostgREST
    # builder shows a verb in its chain, or its file imports the client (a
    # helper that returns ``client.table("x")`` for its callers to finish).
    if chain.verb is None and not _imports_postgrest(mod):
        return None
    if chain.conflicting:
        chain.verb, chain.columns, chain.closed = None, None, False
    site = StatementSite(
        file_path=mod.path,
        line=call.lineno,
        channel="postgrest",
        target="table",
        name=None,
        verb=chain.verb,
        via="literal",
        schema=_schema_of(call),
        columns=chain.columns,
        filters=chain.filters(),
        clauses=chain.clauses(closed),
    )
    return site, _name_value(repo, mod, fn, call.args[0]) if call.args else None


_PLAIN_COLUMN_RE = re.compile(r"^[A-Za-z_]\w*$")
#: Keyword values the client takes, as what they mean for a clause.
_RETURNING = {"minimal": False, "representation": True}
_BOOLS = {True: True, False: False}


def _keyword_value(node: ast.expr) -> object:
    """A literal keyword value, or a member of the client's ``ReturnMethod`` or
    ``CountMethod``; else a sentinel (``opts.minimal`` may hold anything)."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Attribute) and _last_name(node.value) in _CLIENT_ENUMS:
        return node.attr
    return _UNREAD


_CLIENT_ENUMS = frozenset({"ReturnMethod", "CountMethod"})


def _last_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


_UNREAD = object()


def _keyword_flag(
    call: ast.Call, keyword: str, meaning: Mapping[object, bool], *, default: bool
) -> bool | None:
    """What *keyword* on *call* says (*default* when absent), None when unread."""
    if any(kw.arg is None for kw in call.keywords):
        return None  # ``**options`` may carry it
    for kw in call.keywords:
        if kw.arg == keyword:
            value = _keyword_value(kw.value)
            return meaning.get(value) if isinstance(value, (str, bool)) else None
    return default


def _star(text: str | None) -> bool | None:
    """Whether ``.select(...)`` reads every column (``*``), given :func:`_select_text`."""
    if text is None:
        return None
    own = drop_bracketed(text, "(", ")")  # an embedded resource's ``*`` is not the table's
    return any(part.strip() == "*" for part in own.split(","))


def _counted(select_call: ast.Call) -> bool | None:
    """``count="exact"`` on ``.select``: PostgREST counts in the same statement.
    Other counts (``planned``, ``estimated``) read the planner, so unknown."""
    return _keyword_flag(select_call, "count", {"exact": True}, default=False)


def _extensions(
    mod: _Module, fn: _Function, top: ast.AST
) -> list[list[tuple[str, ast.Call]]] | None:
    """The chains that go on from a builder assigned to a local, or None when it escapes.

    Every later use of the name must call on it (``q.eq(...)``) and either
    run it or assign it back to the name; a builder returned or passed on
    may be filtered anywhere.
    """
    name = _assigned_name(mod.parents.get(top))
    if name is None:
        return None
    chains: list[list[tuple[str, ast.Call]]] = []
    for node in _own_nodes(fn):
        if not (isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Load)):
            continue
        chain, end = _chain(mod, node)
        ran = bool(chain) and chain[-1][0] == "execute"
        if not chain or not (ran or _assigned_name(mod.parents.get(end)) == name):
            return None
        chains.append(chain)
    return chains or None


def _handed_on_filters(repo: _Repo, mod: _Module, top: ast.AST) -> list[str] | None:
    """The columns a repo helper filters on when a ``lambda`` hands it the builder.

    ``rows_in(lambda: client.table("x").select("id"), "user_id", ids)`` with
    ``make().in_(col, chunk).execute()`` in ``rows_in``: the helper runs the
    builder once, adding filters on a literal column or one its caller passes
    as a literal. None (the builder stays open) when the helper may do
    anything else with it.
    """
    handed = _lambda_call(mod, top)
    helper = _helper_of(repo, mod, handed[0]) if handed is not None else None
    if handed is None or helper is None:
        return None
    call, index = handed
    links = _helper_run(helper, index)
    if links is None:
        return None
    columns = []
    for name, link in links:
        column = _helper_column(repo, mod, call, helper, link) if name in _FILTER_METHODS else None
        if column is None:
            return None
        columns.append(column)
    return columns


def _lambda_call(mod: _Module, top: ast.AST) -> tuple[ast.Call, int] | None:
    """The call *top* is handed to as the whole body of a ``lambda`` with no
    parameters, and the lambda's position among its arguments."""
    lam = mod.parents.get(top)
    if not (isinstance(lam, ast.Lambda) and lam.body is top and not _has_params(lam.args)):
        return None
    call = mod.parents.get(lam)
    if not isinstance(call, ast.Call) or lam not in call.args:
        return None
    if any(isinstance(a, ast.Starred) for a in call.args):
        return None
    return call, call.args.index(lam)


def _helper_run(helper: _Function, index: int) -> list[tuple[str, ast.Call]] | None:
    """The links *helper* adds before running the builder its *index*-th parameter
    makes (``make().in_(...).execute()``, called once), without the ``execute``."""
    params = helper.params()
    use = _only_read(helper, params[index]) if index < len(params) else None
    made = helper.module.parents.get(use) if use is not None else None
    if not (isinstance(made, ast.Call) and made.func is use):
        return None
    links, _ = _chain(helper.module, made)
    if made.args or made.keywords or not links or links[-1][0] != "execute":
        return None
    return links[:-1]


def _only_read(fn: _Function, name: str) -> ast.Name | None:
    """The one place *fn* reads its parameter *name*, nested functions and lambdas
    included, when nothing in it rebinds the name."""
    names = [n for n in ast.walk(fn.node) if isinstance(n, ast.Name) and n.id == name]
    if _assigned(fn, name) or any(not isinstance(n.ctx, ast.Load) for n in names):
        return None
    return names[0] if len(names) == 1 else None


def _shadowed(mod: _Module, at: ast.AST, name: str) -> bool:
    """Whether *name* at *at* may be something other than *mod*'s function: a
    parameter or local of a function around it, or a module-level assignment."""
    if name in mod.bound:
        return True
    fn = mod.enclosing(at)
    while fn is not None:
        if name in fn.params() or name in fn.kwonly() or _assigned(fn, name):
            return True
        fn = mod.enclosing(fn.node)
    return False


def _last_owner(node: ast.Attribute) -> str:
    """The name an attribute chain starts from (``a`` in ``a.b.c``), or ""."""
    owner: ast.expr = node
    while isinstance(owner, ast.Attribute):
        owner = owner.value
    return owner.id if isinstance(owner, ast.Name) else ""


def _has_params(args: ast.arguments) -> bool:
    return bool(args.posonlyargs or args.args or args.kwonlyargs or args.vararg or args.kwarg)


def _helper_column(
    repo: _Repo, mod: _Module, call: ast.Call, helper: _Function, link: ast.Call
) -> str | None:
    """The column *link* (a filter in *helper*) tests: a literal, or a parameter
    *call* passes a literal or constant for."""
    first = link.args[0] if link.args else None
    column = _string(first)
    if column is None and isinstance(first, ast.Name):
        column = _passed_string(repo, mod, call, helper, first.id)
    return column.split("->")[0].strip().lower() if column else None


def _passed_string(
    repo: _Repo, mod: _Module, call: ast.Call, helper: _Function, param: str
) -> str | None:
    """The one string *call* passes for *helper*'s parameter *param*, else None."""
    if param not in helper.params() or _assigned(helper, param):
        return None
    arg = _argument(call, helper, param, bound=False)
    value = _name_value(repo, mod, mod.enclosing(call), arg) if arg is not None else None
    if value is None or value.kind not in ("literal", "constant") or len(value.names) != 1:
        return None
    return value.names[0]


def _helper_of(repo: _Repo, mod: _Module, call: ast.Call) -> _Function | None:
    """The one module-level repo function a bare-name *call* calls, or None."""
    if not isinstance(call.func, ast.Name):
        return None
    source = _import_of(mod, call, call.func.id)
    if source is None and _shadowed(mod, call, call.func.id):
        return None
    home = mod if source is None else repo.module_named(source[0], mod.path, source[1])
    name = call.func.id if source is None else source[1]
    found = [f for f in home.functions if f.name == name] if home is not None else []
    if len(found) != 1 or "." in found[0].qualname or found[0].in_class:
        return None
    return found[0]


def _assigned_name(node: ast.AST | None) -> str | None:
    """The one name ``name = ...`` binds, else None."""
    if (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
    ):
        return node.targets[0].id
    return None


def _select_text(repo: _Repo, mod: _Module, fn: _Function | None, call: ast.Call) -> str | None:
    """The columns ``.select(...)`` reads, as PostgREST gets them: every argument
    joined, each a literal or a string constant (``select(_FIELDS)``); "*" with
    none; None when an argument holds anything else."""
    texts = []
    for arg in call.args:
        # A literal or a module constant; a local may be rebound in ways not read.
        if isinstance(arg, ast.Attribute) and _shadowed(mod, arg, _last_owner(arg)):
            return None  # ``fields.COLS`` on a parameter named like a module
        value = _name_value(repo, mod, fn, arg)
        literal = _string(arg) is not None
        if value is None or not (literal or value.kind == "constant") or len(value.names) != 1:
            return None
        texts.append(value.names[0])
    return ",".join(texts) or "*"


def _select_columns(text: str | None) -> Columns | None:
    if text is None:
        return None
    names = [part.strip() for part in text.split(",")]
    if any(not n or "*" in n or "(" in n or "!" in n or "." in n for n in names):
        return None
    out = frozenset(n.split("::")[0].split(":")[-1].strip().lower() for n in names)
    return Columns(out, frozenset(), True)


def _rpc_site(
    repo: _Repo, mod: _Module, fn: _Function | None, call: ast.Call
) -> tuple[StatementSite, _Value | None, ast.expr | None]:
    params = call.args[1] if len(call.args) > 1 else None
    for kw in call.keywords:
        if kw.arg == "params":
            params = kw.value
    columns = Columns(frozenset(), frozenset(), True) if params is None else _columns(fn, params)
    site = StatementSite(
        file_path=mod.path,
        line=call.lineno,
        channel="postgrest",
        target="rpc",
        name=None,
        verb="call",
        via="literal",
        columns=columns,
    )
    return site, _name_value(repo, mod, fn, call.args[0]), params


def _orm_model(repo: _Repo, mod: _Module, expr: ast.expr) -> str | None:
    """The table a model, a ``Table`` or a model's column (``User.id``) names."""
    if isinstance(expr, ast.Name):
        return repo.models.get(expr.id)
    if isinstance(expr, ast.Attribute):
        if isinstance(expr.value, ast.Name) and repo.models.get(expr.value.id):
            return repo.models[expr.value.id]
        return repo.models.get(expr.attr)
    return None


def _orm_site(repo: _Repo, mod: _Module, call: ast.Call) -> StatementSite | None:
    func = call.func
    if isinstance(func, ast.Name):
        found = (
            (_ORM_VERBS[func.id], _orm_model(repo, mod, call.args[0]))
            if func.id in _ORM_VERBS and call.args
            else None
        )
    elif isinstance(func, ast.Attribute):
        if func.attr in _SESSION_WRITES and call.args:
            return _session_write(repo, mod, call, func)
        found = _orm_method(repo, mod, call, func)
    else:
        found = None
    if found is None or found[1] is None:
        return None
    verb, model = found
    return StatementSite(mod.path, call.lineno, "sql", "table", model.lower(), verb, "model")


_SESSION_WRITES = {"add": "insert", "add_all": "insert", "delete": "delete", "merge": None}


def _orm_method(
    repo: _Repo, mod: _Module, call: ast.Call, func: ast.Attribute
) -> tuple[str, str | None] | None:
    """``session.query(M)``, ``session.get(M, id)``, ``users.insert()``, ``sa.select(M)``."""
    if func.attr in ("query", "get") and call.args:
        verb = "select"
        if func.attr == "query":
            # ``session.query(M).filter(...).delete()`` deletes; ``.update({...})`` updates.
            later = [name for name, _link in _chain(mod, call)[0] if name in ("delete", "update")]
            verb = later[-1] if later else verb
        return verb, _orm_model(repo, mod, call.args[0])
    if func.attr not in _ORM_VERBS or not isinstance(func.value, (ast.Name, ast.Attribute)):
        return None
    table = _orm_model(repo, mod, func.value)
    if table is not None and not call.args:
        return _ORM_VERBS[func.attr], table
    if call.args:
        return _ORM_VERBS[func.attr], _orm_model(repo, mod, call.args[0])
    return None


def _session_write(
    repo: _Repo, mod: _Module, call: ast.Call, func: ast.Attribute
) -> StatementSite | None:
    """``session.add(User(...))``; ``db.add(user)`` in a file that uses the ORM is a site
    whose model the code does not name here (any receiver: ``db``, ``s``, ``self.db``)."""
    first = call.args[0]
    # ``session.add(User(...))`` names the model by its constructor; ``sa.delete(User)`` by name.
    model = _orm_model(repo, mod, first.func if isinstance(first, ast.Call) else first)
    verb = _SESSION_WRITES[func.attr]
    if model is not None and verb is not None:
        return StatementSite(mod.path, call.lineno, "sql", "table", model.lower(), verb, "model")
    if model is None and (_session_like(func.value) or _uses_orm(repo, mod)):
        return StatementSite(mod.path, call.lineno, "sql", "table", None, verb, "runtime")
    return None


_ORM_PACKAGES = ("sqlalchemy", "sqlmodel", "flask_sqlalchemy")


def _uses_orm(repo: _Repo, mod: _Module) -> bool:
    """Whether *mod* imports an ORM package or one of the repo's models."""
    sources = [s for s, _ in mod.imports.values()] + list(mod.module_aliases.values())
    return any(s.split(".")[0] in _ORM_PACKAGES for s in sources) or any(
        repo.models.get(name) for name in mod.imports
    )


def _session_like(owner: ast.expr) -> bool:
    """Whether a receiver reads as an ORM session (``session``, ``db.session``)."""
    name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", "")
    return name.lower().endswith("session")


def _partial(mod: _Module, node: ast.Constant) -> bool:
    """Whether *node* is only part of the statement text (a ``+`` or ``%`` operand)."""
    return isinstance(mod.parents.get(node), ast.BinOp)


def _joined_text(mod: _Module, node: ast.Constant) -> str:
    """The text of the ``+`` chain *node* opens, with a hole for each part that is no literal."""
    text, at = node.value, node
    while isinstance(up := mod.parents.get(at), ast.BinOp) and up.left is at:
        if isinstance(up.op, ast.Add):
            part = up.right
            literal = isinstance(part, ast.Constant) and isinstance(part.value, str)
            text += part.value if literal else _HOLE
        at = up
    return text


_HOLE = "repowise_hole"


def _fstring_site(repo: _Repo, mod: _Module, node: ast.JoinedStr) -> StatementSite | None:
    """An f-string statement: what its literal parts say; a table it interpolates
    is only known at run time, so the site keeps no name."""
    text = "".join(
        v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else _HOLE
        for v in node.values
    )
    return holed_sql_site(mod.path, text, node.lineno, whole=_whole_statement(repo, mod, node))


def holed_sql_site(path: str, text: str, line: int, *, whole: bool) -> StatementSite | None:
    """A statement text whose interpolations read :data:`_HOLE`: what its
    literal parts say (an f-string, a JavaScript template literal). *whole*: the
    text is all the call sends (:func:`_whole_statement`), which a hole after
    its table undoes; a table in a hole is only known at run time, so the site
    keeps no name."""
    whole = whole and not _hole_after_table(text)
    site = _sql_site(path, text, line, partial=True, whole=whole)
    if site is None:
        return None

    def known(columns: Columns | None) -> Columns | None:
        # An interpolated column is one more the code does not name.
        if columns is None:
            return None
        closed = columns.closed and not any(_HOLE in c for c in columns.required)
        return Columns(
            frozenset(c for c in columns.required if _HOLE not in c), columns.optional, closed
        )

    if site.name is not None and _HOLE in site.name:
        # A table only known at run time may carry a WHERE of its own: nothing else holds.
        return replace(site, name=None, schema=None, via="runtime", columns=None, filters=None)
    return replace(site, columns=known(site.columns), filters=known(site.filters))


def _hole_after_table(text: str) -> bool:
    """Whether an f-string hole follows the statement's first table, where it
    may add conditions (``WHERE a = 1 {more}``, ``FROM users{where}``)."""
    after = _FROM_TABLE_RE.search(text)
    if after is None:
        return _HOLE in text
    glued = after.group(1) != _HOLE and _HOLE in after.group(1)
    return glued or _HOLE in text[after.end() :]


#: The table a statement names first (what follows it is the statement's own text).
_FROM_TABLE_RE = re.compile(r"\b(?:FROM|INTO|UPDATE)\s+(\S+)", re.I)
#: Calls that take a statement's whole text as their first argument and send
#: or wrap it as it is (SQLAlchemy's ``text``, a DB-API or asyncpg send).
_WHOLE_TEXT_CALLS = frozenset(
    {"text", "execute", "executemany", "exec_driver_sql", "fetch", "fetchrow", "fetchval"}
)
#: The sends a SQLAlchemy ``text(...)`` written into them goes out through.
_TEXT_SENDS = frozenset({"execute", "scalar", "scalars", "stream", "stream_scalars"})
# ``def(?<!\wdef)`` is ``\bdef``: a pattern that opens with plain text is far quicker to search.
_DEF_SEND_RE = re.compile(
    rf"def(?<!\wdef)\s+({'|'.join(sorted(_WHOLE_TEXT_CALLS | _TEXT_SENDS))})\s*\("
)
_DEFINED_SENDS = RepoFact(
    "defined_sends",
    lambda text: sorted(set(_DEF_SEND_RE.findall(text))),
    lambda found: frozenset(chain.from_iterable(found)),
)


def _whole_statement(repo: _Repo, mod: _Module, node: ast.expr) -> bool:
    """Whether the literal at *node* is a statement's whole text: the first
    argument of a call that sends or wraps it as it is (``text("...")``,
    ``cursor.execute(f"...")``). A literal held in a name may grow later
    (``sql += " WHERE ..."``), so it is not; nor is one handed to a call the
    repo itself defines under that name (a wrapper may add to it). A
    ``text("...")`` counts only when it is itself sent where it is built
    (``conn.execute(text("..."))``): a ``TextClause`` held in a name may be
    changed before it is sent."""
    call = _first_argument_of(mod, node)
    name = _callee_name(call) if call is not None else None
    if call is None or name not in _WHOLE_TEXT_CALLS or name in repo.defined_sends():
        return False
    if name != "text":
        return True
    send = _first_argument_of(mod, call)
    sender = _callee_name(send) if send is not None else None
    return sender in _TEXT_SENDS and sender not in repo.defined_sends()


def _first_argument_of(mod: _Module, node: ast.AST) -> ast.Call | None:
    """The call *node* is the first positional argument of, else None."""
    call = mod.parents.get(node)
    if isinstance(call, ast.Call) and call.args and call.args[0] is node:
        return call
    return None


def _floor(filters: frozenset[str] | None, whole: bool = False) -> Columns | None:
    """A literal's filter columns as a floor: what its text tests at least. The
    statement side's unread marker is no column the code names (an f-string
    hole, ``lower(col)``), so it is never required of a production statement.
    A *whole* statement's (:func:`_whole_statement`) are all it tests, unless
    a part is unread."""
    if filters is None:
        return None
    return Columns(filters - {UNREAD_FILTER}, closed=whole and UNREAD_FILTER not in filters)


def _sql_site(
    path: str, text: str, line: int, *, partial: bool, whole: bool = False, joined: str = ""
) -> StatementSite | None:
    """A literal SQL statement as a site; part of a text says nothing of what it lacks.
    *joined*: the longer text it opens, which tells SQL from a sentence."""
    shape = statement_shape(text) if reads_as_sql(joined or text) else None
    if shape is None or shape.channel != "sql":
        return None
    # Ceiling: a literal may grow later (``sql += " WHERE ..."``, ``.format``), so
    # its columns and filters are what it sends at least, never all of it; a
    # *whole* one (sent or wrapped where it is written) is all of it.
    del partial
    closed = whole
    return StatementSite(
        file_path=path,
        line=line,
        channel="sql",
        target="rpc" if shape.verb == "call" else "table",
        name=shape.name,
        verb=shape.verb,
        via="sql",
        schema=shape.schema,
        columns=Columns(shape.columns, closed=closed) if shape.columns is not None else None,
        filters=_floor(shape.filters, whole),
        clauses=_literal_form(text, shape),
    )


#: What may stand for more of a select list than its text shows: a format or
#: driver placeholder, an f-string hole, a comment.
_OPEN_LIST_RE = re.compile(rf"[{{}}%?]|--|/\*|{_HOLE}")


def _literal_form(text: str, shape: StatementShape) -> Clauses | None:
    """A literal select's column list form (width, a call, ``*``, a subquery
    FROM), when its select list is all there; None otherwise."""
    if shape.verb != "select" or (shape.clauses.width is None and shape.clauses.star is None):
        return None
    listed = select_list(text)
    if listed is None or _OPEN_LIST_RE.search(listed):
        return None
    return Clauses(
        star=shape.clauses.star,
        derived=shape.clauses.derived,
        computed=shape.clauses.computed,
        width=shape.clauses.width,
    )


def _is_docstring(mod: _Module, node: ast.Constant) -> bool:
    return isinstance(mod.parents.get(node), ast.Expr)


def _add_model(repo: _Repo, name: str, table: str) -> None:
    # Two models of one name are no answer: the call cannot say which.
    repo.models[name] = None if name in repo.models and repo.models[name] != table else table


def _scan(
    repo: _Repo, mod: _Module, read: Collection[ast.AST] = ()
) -> tuple[list[StatementSite], list[_Template]]:
    """*mod*'s sites, but for the SQLAlchemy builders in *read*, which
    :mod:`.orm_queries` placed where they are sent."""
    sites: list[StatementSite] = []
    templates: list[_Template] = []
    for node in mod.nodes:
        if isinstance(node, ast.Call):
            if node not in read:
                _scan_call(repo, mod, node, sites, templates)
            continue
        if not _may_hold_sql(mod, node) or mod.enclosing(node) is None or node in read:
            continue  # module level: no function issues it
        site = _text_site(repo, mod, node)
        if site is not None:
            sites.append(site)
    return sites, templates


def _may_hold_sql(mod: _Module, node: ast.AST) -> bool:
    """Whether :func:`_text_site` can find a site at *node*, as far as the node says."""
    if isinstance(node, ast.Name):
        return node.id in mod.constants or node.id in mod.imports
    if isinstance(node, ast.Attribute):
        return node.attr == "query"
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    return isinstance(node, ast.JoinedStr)


def _text_site(repo: _Repo, mod: _Module, node: ast.AST) -> StatementSite | None:
    """A site a string, an f-string, a SQL constant or ``Model.query`` holds."""
    if isinstance(node, ast.JoinedStr):
        return _fstring_site(repo, mod, node)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        # An f-string's parts are read whole, above; a docstring is no statement.
        if isinstance(mod.parents.get(node), ast.JoinedStr) or _is_docstring(mod, node):
            return None
        return _sql_site(
            mod.path, node.value, node.lineno, partial=_partial(mod, node),
            whole=_whole_statement(repo, mod, node), joined=_joined_text(mod, node),
        )  # fmt: skip
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
        # A module constant holding SQL: the function that reads it issues it.
        text = repo.constant(mod, node.id)
        site = _sql_site(mod.path, text, node.lineno, partial=False) if text is not None else None
        return replace(site, via="constant") if site is not None else None
    if isinstance(node, ast.Attribute) and node.attr == "query":
        return _query_property_site(repo, mod, node)
    return None


def _query_property_site(repo: _Repo, mod: _Module, node: ast.Attribute) -> StatementSite | None:
    """``Model.query.filter(...)``: Flask-SQLAlchemy's query property."""
    parent = mod.parents.get(node)
    if isinstance(parent, ast.Call) and parent.func is node:
        return None
    model = _orm_model(repo, mod, node.value)
    if model is None:
        return None
    return StatementSite(mod.path, node.lineno, "sql", "table", model.lower(), "select", "model")


def _scan_call(
    repo: _Repo,
    mod: _Module,
    node: ast.Call,
    sites: list[StatementSite],
    templates: list[_Template],
) -> None:
    fn = mod.enclosing(node)
    attr = node.func.attr if isinstance(node.func, ast.Attribute) else None
    if attr == "rpc" and node.args:
        site, value, params = _rpc_site(repo, mod, fn, node)
        _place(sites, templates, site, value, _param_of(fn, mod, params), fn)
    elif attr in ("table", "from_") and node.args:
        read = _postgrest_table_site(repo, mod, fn, node)
        if read is None:
            return
        site, value = read
        written = next(
            (
                link.args[0]
                for name, link in _chain(mod, node)[0]
                if name in ("insert", "upsert", "update") and link.args
            ),
            None,
        )
        _place(sites, templates, site, value, _param_of(fn, mod, written), fn)
    else:
        site = _orm_site(repo, mod, node)
        if site is not None:
            sites.append(site)


def _param_of(fn: _Function | None, mod: _Module, expr: ast.expr | None) -> str | None:
    if fn is None or not isinstance(expr, ast.Name):
        return None
    holder: _Function | None = fn
    while holder is not None:
        if _assigned(holder, expr.id):
            return None
        if expr.id in holder.params() or expr.id in holder.kwonly():
            return expr.id
        holder = mod.enclosing(holder.node)
    return None


def _place(
    sites: list[StatementSite],
    templates: list[_Template],
    site: StatementSite,
    value: _Value | None,
    columns_param: str | None,
    fn: _Function | None,
) -> None:
    if value is not None and value.kind == "param" and value.function is not None:
        templates.append(_Template(site, value, columns_param, value.function))
        return
    if value is None:
        sites.append(replace(site, via="runtime"))  # a name only known at run time
        return
    for name in value.names:
        sites.append(replace(site, name=name.lower(), via=value.kind))


# --- helpers' callers -------------------------------------------------------


class _Calls:
    """Calls by the bare name they call, across the parsed modules."""

    def __init__(self, repo: _Repo) -> None:
        self.by_name: dict[str, list[tuple[_Module, ast.Call]]] = {}
        self.indexed: set[str] = set()
        #: Names read other than as the callee of a call (a function handed on), by name.
        self.references: dict[str, list[tuple[_Module, ast.expr]]] = {}
        self.searched: set[str] = set()
        #: Names whose aliasing files are parsed, and per target its aliases
        #: as of a module count (:meth:`_aliases`).
        self._alias_searched: set[str] = set()
        self._alias_cache: dict[int, tuple[int, set[ast.AST], list[str]]] = {}
        for mod in list(repo.modules.values()):
            self._index(mod)

    def _index(self, mod: _Module) -> None:
        self.indexed.add(mod.path)
        for node in mod.nodes:
            if isinstance(node, ast.Call):
                name = _callee_name(node)
                if name:
                    self.by_name.setdefault(name, []).append((mod, node))
            elif isinstance(node, (ast.Name, ast.Attribute)) and _named_not_called(mod, node):
                name = node.id if isinstance(node, ast.Name) else node.attr
                self.references.setdefault(name, []).append((mod, node))

    def of(self, repo: _Repo, target: _Function) -> tuple[list[tuple[_Module, ast.Call]], bool]:
        """Calls that reach *target*, and whether every call by its name, or by
        a name bound to it (:meth:`_aliases`), was placed."""
        self.ensure(repo, target.name)
        heads, aliases = self._aliases(repo, target)
        found, unplaced = [], False
        for name in [target.name, *aliases]:
            for mod, call in self.by_name.get(name, ()):
                if name != target.name and not _binds(repo, mod, call.func, target):
                    continue  # another function under that name here
                if _refers_to(repo, mod, call.func, target):
                    found.append((mod, call))
                else:
                    unplaced = unplaced or _may_name(repo, mod, call.func, target)
        referenced = self._referenced(repo, target, heads, aliases)
        return found, not unplaced and not referenced

    def _referenced(
        self, repo: _Repo, target: _Function, heads: set[ast.AST], aliases: list[str]
    ) -> bool:
        """Whether *target* is passed by reference somewhere: then it may run
        with any arguments. A reference this can show names another function
        (``to_thread(_one)`` on a nested ``_one``) does not count, nor what a
        ``partial`` alias wraps, whose calls :meth:`of` reads."""
        return any(repo.named_uncalled(n) for n in [target.name, *aliases]) or any(
            node not in heads
            and (name == target.name or _binds(repo, m, node, target))
            and (_refers_to(repo, m, node, target) or _may_name(repo, m, node, target))
            for name in [target.name, *aliases]
            for m, node in self.references.get(name, ())
        )

    def _aliases(self, repo: _Repo, target: _Function) -> tuple[set[ast.AST], list[str]]:
        """The other names *target* is called by: an import under another name
        (``from h import paginate as pg``, at the top or in a function) and a
        module-level ``partial(target, key=...)``. Returns what each partial
        wraps and the names, with the files that may bind them parsed and their
        calls indexed. Read again only once more modules are parsed."""
        cached = self._alias_cache.get(id(target.node))
        if cached is not None and cached[0] == len(repo.modules):
            return cached[1], cached[2]
        self._parse_aliasing(repo, target.name)
        heads: set[ast.AST] = set()
        aliases: list[str] = []
        for mod in list(repo.modules.values()):
            for name in _alias_names(repo, mod, target, heads):
                if name != target.name and name not in aliases:
                    aliases.append(name)
                    self.ensure(repo, name)
        for mod in list(repo.modules.values()):
            if mod.path not in self.indexed:
                self._index(mod)
        self._alias_cache[id(target.node)] = (len(repo.modules), heads, aliases)
        return heads, aliases

    def _parse_aliasing(self, repo: _Repo, name: str) -> None:
        """Parse the files that may bind *name* under another name, once."""
        if name in self._alias_searched:
            return
        self._alias_searched.add(name)
        bind = re.compile(rf"\b{re.escape(name)}\s+as\s+\w|\bpartial\b")
        for path in repo.calling(name):
            if bind.search(repo.texts.get(path, "")):
                repo.module(path)

    def ensure(self, repo: _Repo, name: str) -> None:
        """Parse the files that call *name* and index their calls."""
        if name in self.searched:
            return
        self.searched.add(name)
        for path in repo.calling(name, calls_only=True):
            repo.module(path)
        for mod in list(repo.modules.values()):
            if mod.path not in self.indexed:
                self._index(mod)


def _named_not_called(mod: _Module, node: ast.Name | ast.Attribute) -> bool:
    """A name read other than as a call's callee, or ``x.name = ...`` (a
    function replaced on its module or object); a plain local ``name = ...``
    elsewhere binds a variable, not the function."""
    if isinstance(node.ctx, ast.Load):
        parent = mod.parents.get(node)
        return not (isinstance(parent, ast.Call) and parent.func is node)
    return isinstance(node, ast.Attribute)


def _alias_names(repo: _Repo, mod: _Module, target: _Function, heads: set[ast.AST]) -> list[str]:
    """The names *mod* binds *target* to: ``from x import target as other``
    and a module-level ``other = partial(target, ...)`` (whose wrapped
    reference joins *heads*)."""
    names = [a for a, original in mod.import_aliases() if original == target.name]
    for alias, wrapped in mod.partials.items():
        if alias not in mod.rebound and _refers_to(repo, mod, wrapped.args[0], target):
            heads.add(wrapped.args[0])
            names.append(alias)
    return names


def _import_of(mod: _Module, node: ast.AST, name: str) -> tuple[str, str] | None:
    """Where *name* comes from at *node*: an import inside an enclosing function
    (``from .catalog import helper`` in the body, to break an import cycle),
    else the module's own; ``(module, original name)``."""
    fn = mod.enclosing(node)
    while fn is not None:
        bound = mod.local_imports.get(fn.node)
        if bound is None:
            bound = {
                alias.asname or alias.name: (_import_source(mod, inner), alias.name)
                for inner in (_own_nodes(fn) if fn.node in mod.importing() else ())
                if isinstance(inner, ast.ImportFrom)
                for alias in inner.names
            }
            mod.local_imports[fn.node] = bound
        if name in bound:
            return bound[name]
        fn = mod.enclosing(fn.node)
    return mod.imports.get(name)


def _import_source(mod: _Module, stmt: ast.ImportFrom) -> str:
    base = stmt.module or ""
    if not stmt.level:
        return base
    package = posixpath.dirname(mod.path).replace("/", ".")
    if mod.path.endswith("/__init__.py"):
        package = mod.path[: -len("/__init__.py")].replace("/", ".")
    parts = package.split(".") if package else []
    keep = max(len(parts) - (stmt.level - 1), 0)
    return ".".join([*parts[:keep], *([base] if base else [])])


def _calls(repo: _Repo, mod: _Module, call: ast.Call, target: _Function) -> bool:
    """Whether *call* is a call of *target* this can show (:func:`_refers_to`)."""
    return _refers_to(repo, mod, call.func, target)


def _refers_to(repo: _Repo, mod: _Module, func: ast.expr, target: _Function) -> bool:
    """Whether *func* (a call's callee, or a reference) names *target*, as this can
    show: a bare name the module defines or imports (at the top or in the
    enclosing function) from *target*'s module, ``self.name`` in its class, or
    ``module.name`` on its module."""
    if isinstance(func, ast.Name):
        return _calls_by_name(repo, mod, func.id, target, func)
    if not isinstance(func, ast.Attribute):
        return False
    through = _through_class(repo, mod, func)
    if through is not None:
        # ``Model.m(...)`` / ``module.Model.m(...)``: a classmethod or
        # staticmethod of that very class (the class defines it).
        return _class_bound(target) and through == (target.module, _class_name(target))
    if not isinstance(func.value, ast.Name):
        return False
    owner = func.value.id
    if owner in ("self", "cls"):
        return _same_class_call(mod, func, target)
    alias = mod.module_aliases.get(owner) or (
        ".".join(mod.imports[owner]) if owner in mod.imports else None
    )
    if not _module_level(target) or alias is None:
        return False
    on_module = func.attr == target.name and (
        repo.module_named(alias, mod.path, target.name) is target.module
    )
    placed = on_module or repo.graph_calls(mod, func, target)
    return placed and not _bound_locally(mod, func, owner)  # ``def run(m): m.helper()``


def _same_class_call(mod: _Module, func: ast.Attribute, target: _Function) -> bool:
    """``self.name`` / ``cls.name`` in a method of *target*'s own class."""
    caller = mod.enclosing(func)
    return (
        target.in_class
        and mod is target.module
        and caller is not None
        and caller.qualname.rsplit(".", 1)[0] == target.qualname.rsplit(".", 1)[0]
    )


def _through_class(repo: _Repo, mod: _Module, func: ast.Attribute) -> tuple[_Module, str] | None:
    """The repo class ``Class.m`` / ``module.Class.m`` is called through, or None."""
    if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls"):
        return None
    return _named_class(repo, mod, func.value, func)


def _module_level(target: _Function) -> bool:
    return "." not in target.qualname and not target.in_class


def _class_name(target: _Function) -> str | None:
    """The top-level class *target* is a method of, or None."""
    head, _, rest = target.qualname.partition(".")
    return head if target.in_class and rest == target.name else None


def _class_bound(target: _Function) -> bool:
    """Whether *target* is a classmethod or staticmethod of a top-level class:
    called through its class, its arguments bind as on an instance."""
    owner = target.module.parents.get(target.node)
    return (
        _class_name(target) is not None
        and any(
            isinstance(d, ast.Name) and d.id in ("classmethod", "staticmethod")
            for d in target.node.decorator_list
        )
        and isinstance(owner, ast.ClassDef)
        and _binds_once(owner, target.name)
    )


def _binds_once(cls: ast.ClassDef, name: str) -> bool:
    """Whether the class body binds *name* only with its one ``def``
    (``read = classmethod(other)`` after it rebinds it)."""
    defs = [
        s
        for s in cls.body
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name == name
    ]
    assigned = any(
        isinstance(n, ast.Name) and n.id == name and not isinstance(n.ctx, ast.Load)
        for s in cls.body
        if isinstance(
            s, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For, ast.With, ast.If, ast.Try)
        )
        for n in ast.walk(s)
    )
    return len(defs) == 1 and not assigned


def _named_class(
    repo: _Repo, mod: _Module, expr: ast.expr, at: ast.AST
) -> tuple[_Module, str] | None:
    """The repo module and top-level class *expr* names at *at*: a class the
    module defines, one it imports (``from app.models import Dashboard``), or
    ``module.Class`` on a module it imports. None when the name is bound twice
    or the module that should define the class does not."""
    home = _class_home(repo, mod, expr, at)
    if home is None:
        return None
    other, cls = home
    if other is None or other.top_classes()[cls] != 1:
        return None
    if cls in other.bound or cls in other.rebound or cls in other.imports:
        return None  # ``Repo = Other``: the name holds something else too
    if isinstance(expr, ast.Name) and other is not mod and expr.id in mod.bound:
        return None  # imported, then bound again here
    # A local of that name (checked last: it reads the enclosing functions).
    if isinstance(expr, ast.Name) and _bound_locally(mod, at, expr.id):
        return None
    return other, cls


def _class_home(
    repo: _Repo, mod: _Module, expr: ast.expr, at: ast.AST
) -> tuple[_Module | None, str] | None:
    """The module that should define the class *expr* names, and its name there."""
    if isinstance(expr, ast.Name):
        source = _import_of(mod, at, expr.id)
        if source is None:
            return mod, expr.id
        return repo.module_named(source[0], mod.path, source[1]), source[1]
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name):
        owner = expr.value.id
        dotted = mod.module_aliases.get(owner) or (
            ".".join(mod.imports[owner]) if owner in mod.imports else None
        )
        return (repo.module_named(dotted, mod.path, expr.attr) if dotted else None), expr.attr
    return None


def _calls_by_name(repo: _Repo, mod: _Module, name: str, target: _Function, at: ast.AST) -> bool:
    """A bare ``name`` of *target*: defined in its own module, imported from it,
    a module-level ``functools.partial`` of it, or a call the stored code graph
    resolves to it (a package re-export)."""
    head = _partial_of(mod, name, at)
    if head is not None:
        return _refers_to(repo, mod, head, target)
    if not _module_level(target):
        return False
    source = _import_of(mod, at, name)
    if mod is target.module:
        placed = source is None
    elif source is not None and repo.module_named(source[0], mod.path, source[1]) is target.module:
        placed = source[1] == target.name
    else:
        placed = repo.graph_calls(mod, at, target)
    # A parameter or local of that name is another value (read last: it walks the functions).
    return placed and not _bound_locally(mod, at, name)


def _may_name(repo: _Repo, mod: _Module, func: ast.expr, target: _Function) -> bool:
    """Whether *func*, *target*'s name that :func:`_refers_to` did not place, may still be it.

    Only a name this can show is another function is left out: a bare ``name``
    the module defines itself (at its top, or nested in a function around
    *func*) or imports from another module, or ``mod.name`` on another module.
    ``obj.name`` on an object the index cannot type, or a name a star import
    may bring, may be *target*. Nor is a call whose arguments *target*'s
    signature cannot take (:func:`_cannot_bind`).
    """
    name = target.name
    call = mod.parents.get(func)
    if (
        isinstance(call, ast.Call)
        and call.func is func
        and _last_name(func) == name  # an alias may add arguments (a ``partial``)
        and _cannot_bind(call, target)
        and not repo.assigns(name)  # ``listing = partial(raw, ...)`` somewhere
    ):
        return False

    def elsewhere(dotted: str) -> bool:
        # A package outside the repo, or a repo module that defines its own *name*;
        # anything else (a re-export, an instance, an unresolved module) may be *target*.
        if dotted.split(".")[0] not in repo.top_packages:
            return True
        other = repo.module_named(dotted, mod.path, name)
        return (
            other is not None
            and other is not target.module
            and name not in other.bound  # ``listing = partial(raw, ...)`` after its def
            and any(f.name == name and "." not in f.qualname for f in other.functions)
        )

    if isinstance(func, ast.Name):
        if mod is not target.module and func.id not in mod.bound and _defines(mod, func, func.id):
            return False
        source = _import_of(mod, func, func.id)
        if source is not None:
            return not elsewhere(source[0])
        return mod is not target.module
    if isinstance(func, ast.Attribute) and not (
        isinstance(func.value, ast.Name) and func.value.id in ("self", "cls")
    ):
        through = _named_class(repo, mod, func.value, func)
        if (
            through is not None
            and through != (target.module, _class_name(target))
            and _defines_method(through, name)
        ):
            return False  # another class's own method
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        owner = func.value.id
        if owner in ("self", "cls"):
            return target.in_class
        alias = mod.module_aliases.get(owner) or (
            ".".join(mod.imports[owner]) if owner in mod.imports else None
        )
        if alias is not None:
            return not elsewhere(alias)
    return True


def _cannot_bind(call: ast.Call, target: _Function) -> bool:
    """Whether Python would refuse *call*'s arguments for *target* (a
    ``TypeError``), however it is reached: ``q.all()`` is not a call of
    ``Dashboard.all(cls, org, group_ids, user_id)``. Only for a plain signature:
    no ``*`` / ``**`` spread in the call, and no decorator but ``classmethod`` /
    ``staticmethod`` (another may change what the function takes)."""
    if any(isinstance(a, ast.Starred) for a in call.args) or any(
        kw.arg is None for kw in call.keywords
    ):
        return False
    node = target.node
    if any(
        not (isinstance(d, ast.Name) and d.id in ("classmethod", "staticmethod"))
        for d in node.decorator_list
    ):
        return False
    a = node.args
    positional = [p.arg for p in [*a.posonlyargs, *a.args]]
    # A method may be reached bound (``obj.m(x)``: its first parameter is given)
    # or through its class (``C.m(obj, x)``); a classmethod is always bound.
    shapes = [positional]
    if target.in_class and not target._static() and positional:
        decorated = {d.id for d in node.decorator_list if isinstance(d, ast.Name)}
        shapes = [positional[1:]] if "classmethod" in decorated else [positional[1:], positional]
    return not any(_binds_arguments(call, shape, a) for shape in shapes)


def _binds_arguments(call: ast.Call, positional: list[str], a: ast.arguments) -> bool:
    """Whether *call*'s arguments bind to *positional* (the positional
    parameters left to fill) and the rest of the signature *a*."""
    if len(call.args) > len(positional) and a.vararg is None:
        return False
    every = [p.arg for p in [*a.posonlyargs, *a.args]]
    defaulted = set(every[len(every) - len(a.defaults) :])
    defaulted |= {p.arg for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d is not None}
    filled = set(positional[: len(call.args)])
    if not _keywords_bind(call, positional, a, filled):
        return False
    kwonly = [p.arg for p in a.kwonlyargs]
    return all(p in filled or p in defaulted for p in [*positional, *kwonly])


def _keywords_bind(
    call: ast.Call, positional: list[str], a: ast.arguments, filled: set[str]
) -> bool:
    """Whether *call*'s keywords bind (each adds to *filled*): a named
    parameter given once, anything else into ``**kwargs``."""
    by_position = {p.arg for p in a.posonlyargs}
    kwonly = {p.arg for p in a.kwonlyargs}
    for kw in call.keywords:
        name = kw.arg or ""
        if name in kwonly or (name in positional and name not in by_position):
            if name in filled:
                return False  # given twice
            filled.add(name)
        elif a.kwarg is None:
            return False  # no such parameter; else it lands in ``**kwargs``
    return True


def _bound_locally(mod: _Module, at: ast.AST, name: str) -> bool:
    """Whether a function around *at* binds *name* (an assignment or a parameter)."""
    holder = mod.enclosing(at)
    while holder is not None:
        if name in _local_names(mod, holder):
            return True
        holder = mod.enclosing(holder.node)
    return False


def _local_names(mod: _Module, fn: _Function) -> Collection[str]:
    """The names *fn* binds itself (read once): its parameters, assignments
    (a comprehension's own target binds only inside it), a nested ``def`` /
    ``class``, ``with ... as`` and ``except ... as``."""
    if mod.local_names is None:
        mod.local_names = _names_by_function(mod)
    return mod.local_names[fn.node]


#: What :func:`_own_nodes` does not go into below a function's own statements.
_DEFS = frozenset({ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef})
_CLOSED = _DEFS | {ast.Lambda}
#: What can bind a name :func:`_local_names` reads.
_BINDERS = _DEFS | {
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor,
    ast.withitem, ast.ExceptHandler,
}  # fmt: skip


def _names_by_function(mod: _Module) -> dict[ast.AST, set[str]]:
    """Per function node, its local names, from one pass over the module."""
    out: dict[ast.AST, set[str]] = {fn.node: fn.node_params() for fn in mod.functions}
    for node in mod.parents:
        kind = type(node)
        if kind not in _BINDERS:
            continue
        holders = _owners(mod, node)
        if kind in _DEFS:
            # Left out of the nodes around it, but its name is bound there.
            holders += _owners(mod, mod.parents[node])
        if holders:
            names = [*_assigned_names(node), *_bound_by(node)]
            for holder in holders:
                out[holder].update(names)
    return out


def _owners(mod: _Module, node: ast.AST) -> list[ast.AST]:
    """The functions *node* is one of the :func:`_own_nodes` of."""
    out: list[ast.AST] = []
    while (parent := mod.parents.get(node)) is not None:
        if parent in mod.function_of and isinstance(node, ast.stmt):
            out.append(parent)
        if type(node) in _CLOSED:
            break
        node = parent
    return out


def _assigned_names(node: ast.AST) -> list[str]:
    """The names an assignment, loop or walrus at *node* binds (as :func:`_assigned` reads them)."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor)):
        targets = [node.target]
    else:
        return []
    return [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]


def _bound_by(node: ast.AST) -> list[str]:
    """A nested ``def`` / ``class``, ``except ... as name`` or ``with ... as name``."""
    if isinstance(node, ast.withitem) and node.optional_vars is not None:
        return [n.id for n in ast.walk(node.optional_vars) if isinstance(n, ast.Name)]
    name = _local_binding(node)
    return [name] if name else []


def _local_binding(node: ast.AST) -> str | None:
    """The name a nested ``def`` / ``class`` or an ``except ... as`` binds."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return node.name
    return node.name if isinstance(node, ast.ExceptHandler) else None


def _partial_wrap(mod: _Module, name: str, at: ast.AST) -> ast.Call | None:
    """The module-level ``partial(f, key=...)`` a bare *name* at *at* calls, or None."""
    wrapped = mod.partials.get(name)
    if wrapped is None or name in mod.rebound or _bound_locally(mod, at, name):
        return None
    return wrapped if _import_of(mod, at, name) is None else None


def _partial_of(mod: _Module, name: str, at: ast.AST) -> ast.expr | None:
    """The function a bare *name* at *at* calls through a module-level
    ``partial`` alias (:data:`_PARTIALS`), or None."""
    wrapped = _partial_wrap(mod, name, at)
    return wrapped.args[0] if wrapped is not None else None


def _maybe_passed(mod: _Module, call: ast.Call, param: str) -> bool:
    """Whether *call* may pass *param* where it does not name it: spread from
    ``*args`` / ``**kwargs``, or a ``partial``'s own keyword."""
    return (
        any(isinstance(a, ast.Starred) for a in call.args)
        or any(kw.arg is None for kw in call.keywords)
        or _partial_sets(mod, call, param)
    )


def _partial_sets(mod: _Module, call: ast.Call, param: str) -> bool:
    """Whether *call*, through a ``partial`` alias, gets *param* from the
    partial's keywords (then it is not the parameter's default)."""
    func = call.func
    wrapped = _partial_wrap(mod, func.id, func) if isinstance(func, ast.Name) else None
    return wrapped is not None and any(kw.arg == param for kw in wrapped.keywords)


def _binds(repo: _Repo, mod: _Module, func: ast.expr, target: _Function) -> bool:
    """Whether *func*, a name :meth:`_Calls._aliases` found for *target*, may be
    bound to it at its place: imported under that name from *target*'s name,
    a ``partial`` alias of it, or ``module.name`` on a repo module that binds
    the name so (left unplaced: callers stay incomplete)."""
    if isinstance(func, ast.Name):
        source = _import_of(mod, func, func.id)
        if source is None:
            head = _partial_of(mod, func.id, func)
            return head is not None and _refers_to(repo, mod, head, target)
        if source[1] == target.name:
            return True
        # ``from handlers import order_results``: another module's alias of it.
        return _aliased_in(repo.module_named(source[0], mod.path, source[1]), source[1], target)
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        owner = func.value.id
        dotted = mod.module_aliases.get(owner) or (
            ".".join(mod.imports[owner]) if owner in mod.imports else None
        )
        if dotted is None:
            return False  # ``obj.pg``: an attribute, not the import
        return _aliased_in(repo.module_named(dotted, mod.path, func.attr), func.attr, target)
    return False


def _aliased_in(other: _Module | None, name: str, target: _Function) -> bool:
    """Whether *name* in the module *other* may be bound to *target* under
    another name; a module this cannot read may bind it."""
    return other is None or (
        dict(other.import_aliases()).get(name) == target.name or name in other.partials
    )


def _defines_method(through: tuple[_Module, str], name: str) -> bool:
    """Whether the class *through* names defines a method *name* in its own body."""
    mod, cls = through
    return any(f.qualname == f"{cls}.{name}" for f in mod.functions)


def _defines(mod: _Module, at: ast.AST, name: str) -> bool:
    """Whether *mod* defines a function *name* that a bare *name* at *at* reads:
    at its top level, or nested in a function around *at*."""
    around = set()
    fn = mod.enclosing(at)
    while fn is not None:
        if _declares_outer(fn, name):
            return False  # ``global name``: the module's binding, whatever is nested
        around.add(fn.node)
        fn = mod.enclosing(fn.node)
    for f in mod.functions:
        if f.name != name or f.in_class:
            continue
        outer = mod.enclosing(f.node)
        if (outer is None and "." not in f.qualname) or (
            outer is not None and outer.node in around
        ):
            return True
    return False


def _declares_outer(fn: _Function, name: str) -> bool:
    return any(
        isinstance(node, (ast.Global, ast.Nonlocal)) and name in node.names
        for node in _own_nodes(fn)
    )


def _argument(call: ast.Call, target: _Function, param: str, *, bound: bool) -> ast.expr | None:
    params = target.params()
    if not bound and target.in_class and not target._static():
        params = [target.node.args.args[0].arg, *params] if target.node.args.args else params
    if param in params:
        index = params.index(param)
        positional = call.args
        if any(isinstance(a, ast.Starred) for a in positional[: index + 1]):
            return None
        if index < len(positional):
            return positional[index]
    for kw in call.keywords:
        if kw.arg == param:
            return kw.value
    return None


def _default(target: _Function, param: str) -> str | None:
    """The string default of *target*'s parameter *param*, if it has one."""
    a = target.node.args
    positional = [*a.posonlyargs, *a.args]
    pairs = list(zip(positional[len(positional) - len(a.defaults) :], a.defaults, strict=True))
    pairs += [(p, d) for p, d in zip(a.kwonlyargs, a.kw_defaults, strict=True) if d is not None]
    for p, d in pairs:
        if p.arg == param:
            return _string(d) or target.module.constants.get(getattr(d, "id", ""))
    return None


def _resolve(
    repo: _Repo, calls: _Calls, template: _Template, depth: int = 1
) -> list[StatementSite]:
    """The sites a helper's callers fix by passing the name it issues."""
    target = template.function
    assert template.name is not None and template.name.param is not None
    found, complete = calls.of(repo, target)
    open_site = replace(template.site, via="runtime")  # the helper's own site, name unknown
    out = [] if found and complete else [open_site]
    for mod, call in found:
        out.extend(_resolve_call(repo, calls, template, open_site, mod, call, depth))
    return out


def _resolve_call(
    repo: _Repo,
    calls: _Calls,
    template: _Template,
    open_site: StatementSite,
    mod: _Module,
    call: ast.Call,
    depth: int,
) -> list[StatementSite]:
    """The sites one call of a helper fixes."""
    target = template.function
    param = template.name.param  # type: ignore[union-attr]
    bound = isinstance(call.func, ast.Attribute)
    arg = _argument(call, target, param, bound=bound)  # type: ignore[arg-type]
    caller = mod.enclosing(call)
    columns_arg = (
        _argument(call, target, template.columns_param, bound=bound)
        if template.columns_param
        else None
    )
    if arg is None:
        # Left out, the default holds; not when the call may pass it after all.
        unknown = _maybe_passed(mod, call, param)  # type: ignore[arg-type]
        default = None if unknown else _default(target, param)  # type: ignore[arg-type]
        return [replace(open_site, name=default.lower(), via="constant") if default else open_site]
    value = _name_value(repo, mod, caller, arg)
    if value is None:
        return [open_site]
    if value.kind == "data":
        # A loop over a constant table: the helper itself issues each name.
        return [replace(open_site, name=n.lower(), via="data") for n in value.names]
    if value.kind != "param" or value.function is None:
        site = replace(open_site, file_path=mod.path, line=call.lineno, via="wrapper")
        if template.columns_param:
            site = replace(site, columns=_columns(caller, columns_arg))
        return [replace(site, name=n.lower()) for n in value.names]
    if depth >= _MAX_HOPS:
        return [open_site]
    deeper = _Template(
        replace(open_site, file_path=mod.path, line=call.lineno),
        value,
        _param_of(caller, mod, columns_arg),
        value.function,
    )
    if template.columns_param and deeper.columns_param is None:
        deeper = replace(deeper, site=replace(deeper.site, columns=_columns(caller, columns_arg)))
    return _resolve(repo, calls, deeper, depth + 1)


def read_python_sites(
    texts: Mapping[str, str],
    inputs: dict[str, Any] | None = None,
    graph: GraphCalls | None = None,
    origins: Mapping[str, str] | None = None,
) -> list[StatementSite]:
    """Every statement site the Python files of *texts* (``rel path -> source``) hold.

    Pure. Sites carry no ``symbol_id`` yet (see :func:`attach_functions`).
    *inputs*, when given, is filled with what the read depended on: the
    ``files`` it parsed and the ``names`` (helpers, models, SQL constants)
    whose new callers or readers would add a site, and the ``facts`` it took from
    the text of every file, with its ``witnesses`` (:mod:`.repo_facts`). *graph*: the stored code
    graph's calls (:func:`graph_calls`), which place a helper's callers the
    module's own imports do not (a package re-export). *origins*: the stored
    ``code_origin`` of *texts*' paths; a path without one reads its origin from the path.
    A file that cannot be read costs its own sites (:mod:`.unread_files`).
    """
    unread = UnreadFiles(texts)
    return unread.read(partial(_read_python, texts, inputs, unread, graph, origins))


def _read_python(
    texts: Mapping[str, str],
    inputs: dict[str, Any] | None,
    unread: UnreadFiles,
    graph: GraphCalls | None = None,
    origins: Mapping[str, str] | None = None,
) -> list[StatementSite]:
    """One pass of :func:`read_python_sites` without the files of *unread*."""
    unread.unparsed.clear()  # each pass parses again
    repo = _Repo(texts, graph, origins, unread)
    wanted, names = _parse_wanted(repo, texts)
    mods = [repo.modules[path] for path in dict.fromkeys(wanted) if path in repo.modules]
    # A helper's callers may sit in files the prefilter passed over:
    # ``_Calls.of`` parses those as it looks for them.
    calls = _Calls(repo)
    sites, open_builders, read = read_orm_sites(repo, calls, mods)
    sites.extend(_open_sites(repo, open_builders))
    templates: list[_Template] = []
    for mod in mods:
        with unread.reading(mod.path):
            found, helpers = _scan(repo, mod, read)
            sites.extend(found)
            templates.extend(helpers)
    for template in templates:
        with unread.reading(template.function.module.path):
            sites.extend(_resolve(repo, calls, template))
    django, django_names = read_django_sites(repo)
    sites.extend(django)
    if inputs is not None:
        _record_inputs(inputs, repo, sorted({*names, *django_names}), calls, sites)
    return _in_order(sites)


def _record_inputs(
    inputs: dict[str, Any],
    repo: _Repo,
    names: list[str],
    calls: _Calls,
    sites: list[StatementSite],
) -> None:
    """What a read depended on (see :func:`read_python_sites`). A file that
    reads a relationship moves its ``read_from``; a new one names it."""
    rels = [s.relationship for s in sites if s.relationship is not None]
    read = {path for rel in rels for path, _ in rel.reads or ()}
    inputs["files"] = sorted({*repo.modules, *read})
    attrs = {rel.key.rpartition("::")[2] for rel in rels if rel.reads is not None}
    inputs["names"] = sorted({*names, *attrs, *repo.consulted})
    inputs["helpers"] = sorted(calls.searched)
    inputs["facts"] = repo.facts.noted
    inputs["witnesses"] = {
        path: sorted(rests)
        for path, rests in sorted(repo.facts.witnesses.items())
        if path not in repo.modules  # a parsed file's change always reads again
    }


def _may_hold_sites(text: str) -> bool:
    """Whether a Python file is one the prefilter reads (:data:`_PREFILTER_RE`)."""
    if not any(part in text for part in _PREFILTER_PARTS):
        lower = text.lower()
        if not any(word in lower for word in _PREFILTER_WORDS):
            return False
    return _PREFILTER_RE.search(text) is not None


def _parse_wanted(repo: _Repo, texts: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """The files to scan, parsed, and the model and SQL constant names that pulled some in."""
    wanted = [p for p, t in texts.items() if p.endswith(".py") and _may_hold_sites(t)]
    for path in wanted:
        repo.module(path)
    for mod in list(repo.modules.values()):
        with repo.unread.reading(mod.path):
            for name, table in declared_tables(mod):
                _add_model(repo, name, table)
    # ``session.get(User, ...)``, ``session.add(User(...))``: a file that names a
    # model and nothing else the prefilter reads.
    models = [name for name, table in repo.models.items() if table]
    # ``from app.queries import PURGE_SQL``: a file that reads SQL another one holds.
    held_sql = [
        name
        for mod in list(repo.modules.values())
        for name, text in mod.constants.items()
        if statement_shape(text) is not None
    ]
    names = sorted({*models, *held_sql})
    if names:
        wanted.extend(p for p in repo.calling(*names) if repo.module(p) is not None)
    return wanted, names


def _open_sites(
    repo: _Repo, builders: Mapping[ast.AST, tuple[_Module, frozenset[str]]]
) -> list[StatementSite]:
    """The sites a SQLAlchemy builder keeps when its value goes where
    :mod:`.orm_queries` does not follow: one per table it may read from (the
    FROM it had when it went, its own table as read before), never named alone."""
    out = []
    for node, (mod, tables) in builders.items():
        with repo.unread.reading(mod.path):
            site = _builder_site(repo, mod, node)
            if site is not None and site.verb != "select":
                out.append(site)  # ``session.query(M).delete()``: the write's own site
                continue
            names = set(tables) | ({site.name} if site is not None and site.name else set())
            base = site or StatementSite(
                mod.path, node.lineno, "sql", "table", None, "select", "open"
            )
            # Built here, sent who knows where: a candidate, never the named sender.
            out.extend(replace(base, name=name, via="open") for name in sorted(names))
    return out


def _builder_site(repo: _Repo, mod: _Module, node: ast.AST) -> StatementSite | None:
    """The site a builder call or ``Model.query`` gave before :mod:`.orm_queries` read it."""
    if isinstance(node, ast.Call):
        return _orm_site(repo, mod, node)
    if isinstance(node, ast.Attribute):
        return _query_property_site(repo, mod, node)
    return None


def _site_order(s: StatementSite) -> tuple[Any, ...]:
    rel = s.relationship.key if s.relationship is not None else ""
    # The other fields as JSON: it lists sets in order, and None sorts beside a value.
    parts = [p and p.as_json() for p in (s.columns, s.filters, s.clauses, s.relationship)]
    rest = json.dumps([s.channel, s.name, s.verb, s.symbol_id, s.schema, *parts], sort_keys=True)
    return (s.file_path, s.line, s.target, s.name or "", s.verb or "", s.via, rel, rest)


def _in_order(sites: Iterable[StatementSite]) -> list[StatementSite]:
    """*sites*, each once, in one order whatever order they came in."""
    out: list[StatementSite] = []
    for _, tied in groupby(sorted(set(sites), key=_site_order), key=_site_order):
        same = list(tied)
        out.extend(sorted(same, key=_spelled) if len(same) > 1 else same)
    return out


def _spelled(s: StatementSite) -> str:
    """The rest of *s*, for sites :func:`_site_order` does not tell apart."""
    rest = (s.columns, s.filters, s.clauses, s.relationship)
    said = [part.as_json() if part is not None else None for part in rest]
    return json.dumps([s.name, s.verb, s.channel, s.schema, s.symbol_id, *said], sort_keys=True)


# ---------------------------------------------------------------------------
# Database schedules
# ---------------------------------------------------------------------------


def read_schedule_sites(path: str, text: str) -> list[StatementSite]:
    """The statements each ``cron.schedule(...)`` in *text* runs, as sites with no function."""
    out: list[StatementSite] = []
    for match in _CRON_RE.finditer(text):
        args = _sql_arguments(text, match.end())
        index = 2 if match.group(1).lower() == "schedule_in_database" or len(args) >= 3 else 1
        if len(args) <= index:
            continue
        line = text.count("\n", 0, match.start()) + 1
        command = args[index]
        if command is None:
            # A command built at run time: the job may run any statement.
            out.extend(_unknown_schedule(path, line))
            continue
        for statement in command.split(";"):
            shape = statement_shape(statement)
            if shape is None:
                continue
            out.append(
                StatementSite(
                    file_path=path,
                    line=line,
                    channel="sql",
                    target="rpc" if shape.verb == "call" else "table",
                    name=shape.name,
                    verb=shape.verb,
                    via="schedule",
                    schema=shape.schema,
                    columns=Columns(shape.columns, closed=False) if shape.columns else None,
                    filters=_floor(shape.filters) if shape.filters else None,
                )
            )
    return out


def _unknown_schedule(path: str, line: int) -> list[StatementSite]:
    """Sites for a job whose command the text does not spell: any table or function."""
    return [
        StatementSite(path, line, "sql", target, None, None, "schedule")
        for target in ("table", "rpc")
    ]


def _sql_arguments(text: str, start: int) -> list[str | None]:
    """The arguments of the call whose ``(`` ends at *start*, in order: each one's
    text when it is a single string literal, else None (built at run time)."""
    args: list[str | None] = []
    parts: list[str | None] = []  # one argument's pieces: literals, None for anything else
    pos, depth = start, 1
    while pos < len(text) and depth > 0:
        string = _SQL_STRING_RE.match(text, pos) if text[pos] in "'$" else None
        if string is not None:
            parts.append(_literal(string))
            pos = string.end()
            continue
        c = text[pos]
        depth += (c == "(") - (c == ")")
        if depth == 0 or (c == "," and depth == 1):
            args.append(parts[0] if len(parts) == 1 else None)
            parts = []
        elif not c.isspace():
            parts.append(None)  # anything besides one string literal: built at run time
        pos += 1
    return args


def _literal(string: re.Match[str]) -> str:
    quoted = string.group("quoted")
    return quoted.replace("''", "'") if quoted is not None else string.group("dollar")


# ---------------------------------------------------------------------------
# Functions, origins, the stored table
# ---------------------------------------------------------------------------


def attach_functions(
    sites: Iterable[StatementSite], spans: Mapping[str, list[tuple[int, int, str]]]
) -> list[StatementSite]:
    """*sites* with the innermost function holding each one (``spans``: file ->
    (start, end, id)), and a relationship's site with the functions holding
    the lines that read it (``read_from``; a read outside any function adds none)."""
    out = []
    for site in sites:
        symbol_id = None if site.scheduled else _holding(spans, site.file_path, site.line)
        rel = site.relationship
        if rel is not None and rel.reads is not None:
            held = {_holding(spans, path, line) for path, line in rel.reads}
            rel = replace(rel, read_from=tuple(sorted(f for f in held if f is not None)))
        out.append(replace(site, symbol_id=symbol_id, relationship=rel))
    return out


class _Span(NamedTuple):
    start_line: int
    end_line: int
    symbol_id: str


def _holding(spans: Mapping[str, list[tuple[int, int, str]]], path: str, line: int) -> str | None:
    """The innermost function of *spans* holding *path*'s *line* (:func:`symbol_at`)."""
    held = symbol_at((_Span(*span) for span in spans.get(path, ())), line)
    return held.symbol_id if held is not None else None


def _warn_skipped(paths: Collection[str], reason: str) -> None:
    """Say once which files' database statements are missing, and why."""
    if paths:
        shown = ", ".join(sorted(paths)[:5]) + (", ..." if len(paths) > 5 else "")
        _log.warning(
            "Some database queries in %d file(s) may be missing, because %s: %s",
            len(paths),
            reason,
            shown,
        )


def read_sites(
    texts: Mapping[str, str],
    inputs: dict[str, Any] | None = None,
    graph: GraphCalls | None = None,
    origins: Mapping[str, str] | None = None,
    reads: SiteReads | None = None,
) -> list[StatementSite]:
    """Code and schedule sites of *texts* (``rel path -> source``), no functions attached.

    *inputs*, *graph*, *origins*: see :func:`read_python_sites`; schedule files join ``files``.
    A file that cannot be read costs its own sites: it joins ``files``, so that its
    next change reads again, and ``unread`` under its reader. A reader that fails where
    no file explains it costs its own language, and joins ``given_up``. ``found_by``: the
    readers that found a site. *reads*: what each file gave the last read, used again
    where it stands; it keeps this one when nothing was left out.
    """
    unread: dict[str, UnreadFiles] = {}
    found_by: list[str] = []
    given_up: list[str] = []
    sites: list[StatementSite] = []
    readers: dict[str, Callable[..., list[StatementSite]]] = {
        "python": partial(_read_python, graph=graph, origins=origins),
        "prisma": partial(read_prisma_sites, reads=reads),
        "typeorm": read_typeorm_sites,
        "go": read_go_sites,
        "java": read_java_sites,
    }
    for name, reader in readers.items():
        files = unread[name] = UnreadFiles(texts)
        try:
            found = files.read(partial(reader, texts, inputs, files))
            sites.extend(found)
            found_by.extend([name] if found else [])
        except Exception:
            _log.warning("statement sites: the %s reader failed", name, exc_info=True)
            given_up.append(name)
    scheduled = []
    files = unread["schedule"] = UnreadFiles(texts)
    for path, text in texts.items():
        # Only SQL and Python schedule database jobs: a JavaScript ``cron.schedule`` is node-cron.
        if path.lower().endswith(_SUFFIXES) and "cron.schedule" in text.lower():
            scheduled.append(path)
            try:
                sites.extend(read_schedule_sites(path, text))
            except Exception:
                files.failed.add(path)
    if left_out := sorted({path for files in unread.values() for path in files}):
        unparsed = {path for files in unread.values() for path in files.unparsed}
        version = f"Python {sys.version_info.major}.{sys.version_info.minor}"
        _warn_skipped(unparsed, f"{version}, which runs repowise, cannot parse them")
        _warn_skipped(set(left_out) - unparsed, "reading them failed")
    if reads is not None and (left_out or given_up):
        reads.forget()
    if inputs is not None:
        inputs["files"] = sorted({*inputs.get("files", ()), *scheduled, *left_out})
        inputs["unread"] = {name: list(files) for name, files in unread.items() if list(files)}
        inputs["given_up"] = given_up
        inputs["found_by"] = found_by
    return _in_order(sites)


#: The files each reader's sites are in; the JavaScript readers share theirs.
_READER_SUFFIXES: dict[str, tuple[str, ...]] = {
    "python": (".py",),
    "prisma": (*_PRISMA_SUFFIXES, ".prisma"),
    "typeorm": (*_PRISMA_SUFFIXES, ".prisma"),
    "go": (_GO_SUFFIX, ".sql"),
    "java": (_JAVA_SUFFIX, ".sql"),
}


def _with_stored(
    sites: list[StatementSite],
    stored: Iterable[StatementSite],
    changed: Collection[str],
    inputs: dict[str, Any],
    used: Mapping[str, Any] | None,
) -> list[StatementSite]:
    """*sites*, with the *stored* ones of each file a reader left out and of each reader
    given up, while the file is not in *changed*. *used*: what the stored read noted.

    A row does not say which reader found it. Ceiling: where two readers of one suffix
    both found sites in the repo, a file with sites of this read keeps those alone,
    and one with none keeps what the other reader found there before.
    """
    before = None if used is None else used.get("found_by")
    lost = {
        name: None if name in inputs["given_up"] else frozenset(inputs["unread"].get(name, ()))
        for name in (*inputs["given_up"], *inputs["unread"])
        if name == "schedule" or before is None or name in before
    }
    found = {(s.file_path, s.scheduled) for s in sites}

    def kept(site: StatementSite) -> bool:
        path = site.file_path
        if path in changed or (path, site.scheduled) in found:
            return False
        if site.scheduled:
            return path in (lost.get("schedule") or ())
        return any(
            path.lower().endswith(_READER_SUFFIXES[name]) if files is None else path in files
            for name, files in lost.items()
            if name != "schedule"
        )

    inputs["found_by"] = sorted({*inputs["found_by"], *(lost.keys() - {"schedule"})})
    return _in_order([*sites, *(s for s in stored if kept(s))])


def _touches(repo_path: Path, changed: Iterable[str], inputs: Mapping[str, Any]) -> bool:
    """Whether a changed path can move a stored site, given what the last read used.

    A file the read parsed; or one that now names a client call, a model, SQL
    or a schedule (the prefilter), or a helper, model or SQL constant the read
    resolved (a new caller); or one that may change an answer taken from every
    file's text (:mod:`.repo_facts`). Ceiling: a file it never parsed that changes only
    a value one of those reads (``from x import *``) waits for the next read; so does a
    new second file of a dotted name that holds nothing but such an import.
    """
    if inputs.get("given_up"):  # that reader did not say what it used
        return sites_relevant(changed)
    changed = list(changed)
    texts = changed_texts(repo_path, changed)
    if facts_moved(texts, inputs.get("facts") or {}, (*FACTS, _DEFINED_SENDS)) or witness_gone(
        texts, inputs.get("witnesses") or {}, _WITNESS
    ):
        return True
    files = set(inputs.get("files") or ())
    names = set(inputs.get("names") or ())
    helpers = set(inputs.get("helpers") or ())
    for path in changed:
        if _touches_go(repo_path, path, inputs) or _touches_java(repo_path, path, inputs):
            return True
        if not path.lower().endswith(_SUFFIXES + _PRISMA_SUFFIXES + (".prisma",)):
            continue
        if path in files:
            return True
        try:
            text = (repo_path / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            if path.rsplit("/", 1)[-1] == "apps.py":
                return True  # a Django app's label went: its tables' names move
            continue  # gone, and the read never used it
        if path.lower().endswith(_SUFFIXES) and "cron.schedule" in text.lower():
            return True
        if path.endswith(".py") and (
            _may_hold_sites(text)
            or _IMPORTS_DJANGO_RE.search(text)  # a first model, an ``AppConfig.label``
            or names & set(_WORD_RE.findall(text))
            or helpers & set(_WORD_RE.findall(text))
        ):
            return True
        if _touches_js(path, text, inputs, helpers):
            return True
    return False


def _touches_js(path: str, text: str, inputs: Mapping[str, Any], helpers: set[str]) -> bool:
    """The first entity or schema enables its reader, even in an existing checkout."""
    if path.lower().endswith(".prisma"):
        return True
    if not path.lower().endswith(_PRISMA_SUFFIXES):
        return False
    if _TYPEORM_ENTITY_RE.search(text) or (
        inputs.get("typeorm") and _TYPEORM_PREFILTER_RE.search(text)
    ):
        return True
    return bool(
        inputs.get("prisma")
        and (_PRISMA_PREFILTER_RE.search(text) or helpers & set(_WORD_RE.findall(text)))
    )


def _touches_go(repo_path: Path, path: str, inputs: Mapping[str, Any]) -> bool:
    """Whether a changed path can move a Go site: a ``go.mod`` (its requirements
    decide how the module is read), a Go file the read parsed, one that now
    holds SQL, reads a SQL constant or defines a function named like a send,
    a gone Go file when the last read saw such a function, or a ``.sql`` file
    beside a Go module (a statement it may embed or load)."""
    if posixpath.basename(path) == "go.mod":
        return True
    if path.lower().endswith(".sql"):
        return bool(inputs.get("go"))
    if not path.endswith(_GO_SUFFIX):
        return False
    if path in set(inputs.get("files") or ()):
        return True
    try:
        text = (repo_path / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return bool(inputs.get("sends"))  # it may have defined one
    words = set(_WORD_RE.findall(text))
    return bool(
        _GO_PREFILTER_RE.search(text)
        or set(inputs.get("names") or ()) & words
        or _GO_SENDS.keys() & set(_GO_FUNC_NAME_RE.findall(text))
    )


def _touches_java(repo_path: Path, path: str, inputs: Mapping[str, Any]) -> bool:
    """Whether a changed path can move a Java site: a Java build file (its
    dependencies decide which tables stay open), or, in a repo read for Java,
    a file the last read used, a JPA mapping or ``.sql`` file, or a JVM file
    that may now matter (:func:`_java_text_matters`)."""
    base = posixpath.basename(path)
    if base in _JAVA_MANIFESTS:
        return True
    if not inputs.get("java"):
        return False
    if path in set(inputs.get("files") or ()) or _JAVA_CONFIG_RE.search(path):
        return True
    if base.lower().endswith(("orm.xml", ".hbm.xml", ".sql")):
        return True
    if not path.endswith((_JAVA_SUFFIX, *_OTHER_JVM)):
        return False
    try:
        text = (repo_path / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False  # gone, and the read never used it
    return _java_text_matters(path, text, inputs)


def _java_text_matters(path: str, text: str, inputs: Mapping[str, Any]) -> bool:
    """A Java file that now holds SQL, maps a table, imports a library that
    writes SQL or reads a SQL constant of another file; another JVM file that
    maps a table."""
    from .java_queries import _imports

    if _JAVA_MAPS_RE.search(text):
        return True
    if not path.endswith(_JAVA_SUFFIX):
        return False
    opens, jpa = _imports(text)
    names = set(inputs.get("java_names") or ())
    classes = set(inputs.get("java_classes") or ())
    if classes & set(_JAVA_CLASS_RE.findall(text)):
        return True  # a class that may shadow a superclass or a send
    return bool(
        _JAVA_PREFILTER_RE.search(text)
        or opens
        or jpa
        or "withTableName" in text
        or names & set(_WORD_RE.findall(text))
    )


def sites_fingerprint(repo_path: Path, graph: str | None = None) -> str:
    """What the stored rows were read with: this module's version, the repo's excludes and
    the code that built the *graph* whose calls and functions they name."""
    from .repo_contracts import _repo_exclude_patterns

    raw = json.dumps([STATEMENT_SITES_VERSION, _repo_exclude_patterns(repo_path), graph]).encode()
    return hashlib.sha256(raw).hexdigest()[:16]


def sites_relevant(paths: Iterable[str]) -> bool:
    """Whether any of *paths* can change the stored sites (a false yes costs one read)."""
    return any(
        p.lower().endswith(_SUFFIXES + _PRISMA_SUFFIXES + (".prisma",))
        or _go_input(p)
        or _java_input(p)
        for p in paths
    )


def _go_input(path: str) -> bool:
    """Whether *path* is read for Go sites: a Go file or a module's ``go.mod``."""
    return path.endswith(_GO_SUFFIX) or posixpath.basename(path) == "go.mod"


def _java_input(path: str) -> bool:
    """Whether *path* is read for Java sites: a JVM source, a build file, a JPA
    mapping, a Spring Boot or JPA configuration file (its naming strategy)."""
    base = posixpath.basename(path)
    return (
        path.endswith((_JAVA_SUFFIX, *_OTHER_JVM))
        or base in _JAVA_MANIFESTS
        or base.endswith(("orm.xml", ".hbm.xml"))
        or bool(_JAVA_CONFIG_RE.search(path))
    )


#: What :func:`_java_texts` reads: Java and the other JVM sources, build files,
#: JPA mappings and Spring Boot or JPA configuration.
_JAVA_READ = frozenset(
    {_JAVA_SUFFIX, ".xml", ".gradle", ".kts", ".toml", ".properties", ".yml", ".yaml", *_OTHER_JVM}
)


def _java_texts(read: Any) -> dict[str, str]:
    """With a Java build file: the Java files, every build file, JPA mapping
    files, and the other JVM files that map a table. *read* is
    :func:`_repo_texts`'s reader of one walk."""
    found = {p: c for p, _suffix, c in read(_JAVA_READ) if _java_input(p)}
    if not any(posixpath.basename(p) in _JAVA_MANIFESTS for p in found):
        return {}
    return {
        p: c
        for p, c in found.items()
        if not p.endswith((*_OTHER_JVM, ".kts"))
        or _JAVA_MAPS_RE.search(c)
        or posixpath.basename(p) in _JAVA_MANIFESTS
    }


#: Every suffix :func:`_repo_texts` reads.
_READ_SUFFIXES = (
    frozenset({*_SUFFIXES, *_PRISMA_SUFFIXES, ".prisma", ".mod", _GO_SUFFIX}) | _JAVA_READ
)


def _repo_texts(repo_path: Path, held: Mapping[str, bytes | None] | None = None) -> dict[str, str]:
    """The files sites are read from: Python and SQL, TypeORM candidates,
    with a Prisma schema the remaining TypeScript and JavaScript too,
    and with a ``go.mod`` the Go files and every ``go.mod``.

    One walk of the repo serves every read, or none when the caller hands over
    the files it walked (*held*, :func:`refresh_statement_sites`'s).
    """
    from .extractors.base import (
        held_source_files,
        make_exclude_predicate,
        read_source_files,
        walk_source_files,
    )
    from .repo_contracts import _repo_exclude_patterns, _with_repo_excludes

    exclude = _with_repo_excludes(make_exclude_predicate(()), _repo_exclude_patterns(repo_path))
    suffixes = frozenset({*_SUFFIXES, ".prisma"})
    walked = list(walk_source_files(repo_path, _READ_SUFFIXES)) if held is None else []

    def read(extensions: Any) -> Any:
        if held is not None:
            return held_source_files(repo_path, held, frozenset(extensions), exclude)
        return read_source_files(walked, frozenset(extensions), exclude)

    texts = {p: c for p, _suffix, c in read(suffixes)}
    prisma = any(p.lower().endswith(".prisma") and "model" in c for p, c in texts.items())
    for path, _, source in read(_PRISMA_SUFFIXES):
        if prisma or _TYPEORM_ENTITY_RE.search(source) or _TYPEORM_PREFILTER_RE.search(source):
            texts[path] = source
    mods = {p: c for p, _suffix, c in read({".mod"})}
    mods = {p: c for p, c in mods.items() if posixpath.basename(p) == "go.mod"}
    if mods:
        texts.update(mods)
        texts.update({p: c for p, _suffix, c in read({_GO_SUFFIX})})
    texts.update(_java_texts(read))
    return texts


async def read_statement_sites(
    session: Any,
    repo_id: str,
    repo_path: Path,
    inputs: dict[str, Any] | None = None,
    held: Mapping[str, bytes | None] | None = None,
    run_origins: Mapping[str, str] | None = None,
    reads: SiteReads | None = None,
) -> list[StatementSite]:
    """Every statement site of the checkout at *repo_path*, functions from the stored symbols.

    *held* is :func:`refresh_statement_sites`'s, *run_origins* its *origins*, *reads*
    :func:`read_sites`'s.
    """
    import asyncio

    from sqlalchemy import select

    from repowise.core.evidence.ingest import load_origins
    from repowise.core.persistence.models import GraphEdge, WikiSymbol

    texts = await asyncio.to_thread(_repo_texts, Path(repo_path).resolve(), held)
    origins = await load_origins(session, repo_id, texts)
    if run_origins is not None:
        origins = {path: run_origins.get(path) or known for path, known in origins.items()}
    # A Java build file is ``build`` code; its dependencies still say which
    # libraries write SQL (:mod:`.java_queries`).
    texts = {
        p: t
        for p, t in texts.items()
        if origins.get(p) not in NEVER_READ
        or (origins.get(p) == "build" and posixpath.basename(p) in _JAVA_MANIFESTS)
    }
    graph = graph_calls(
        (
            await session.execute(
                select(
                    GraphEdge.source_node_id,
                    GraphEdge.target_node_id,
                    GraphEdge.confidence,
                    GraphEdge.call_lines_json,
                ).where(
                    GraphEdge.repository_id == repo_id,
                    GraphEdge.edge_type == "calls",
                    GraphEdge.confidence >= _GRAPH_FLOOR,
                )
            )
        ).all()
    )
    sites = await asyncio.to_thread(read_sites, texts, inputs, graph, origins, reads)
    related = [s.relationship.reads or () for s in sites if s.relationship is not None]
    files = sorted({s.file_path for s in sites} | {path for found in related for path, _ in found})
    spans: dict[str, list[tuple[int, int, str]]] = {}
    for i in range(0, len(files), 400):
        result = await session.execute(
            select(
                WikiSymbol.file_path,
                WikiSymbol.start_line,
                WikiSymbol.end_line,
                WikiSymbol.symbol_id,
            )
            .where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.file_path.in_(files[i : i + 400]),
                WikiSymbol.kind.in_(("function", "method")),
            )
            # A stable order, so two identical spans always give the same one (symbol_at keeps the last).
            .order_by(
                WikiSymbol.file_path,
                WikiSymbol.start_line,
                WikiSymbol.end_line,
                WikiSymbol.symbol_id,
            )
        )
        for row in result:
            spans.setdefault(row.file_path, []).append(
                (row.start_line, row.end_line, row.symbol_id)
            )
    return attach_functions(sites, spans)


_LEFT_OUT: ContextVar[bool] = ContextVar("statement_sites_left_out", default=False)


@contextmanager
def without_statement_sites() -> Iterator[None]:
    """Leave the table empty in the indexes and updates run inside: nothing is read for it.

    For a caller that uses none of its readers: ``get_flows``, production statements
    (``repowise evidence add``, and the performance causes they rank) and the setup
    hint for a Postgres source. The rows and their stamp go together, so the table
    reads as never read, and the next update outside that has a commit to index fills it.
    """
    reset = _LEFT_OUT.set(True)
    try:
        yield
    finally:
        _LEFT_OUT.reset(reset)


async def refresh_statement_sites(
    session: Any,
    repo_id: str,
    repo_path: Path | str,
    *,
    changed_paths: Iterable[str] | None = None,
    held: Mapping[str, bytes | None] | None = None,
    graph: str | None = None,
    origins: Mapping[str, str] | None = None,
) -> int | None:
    """Re-read *repo_path*'s statement sites into ``statement_sites``; returns the rows written.

    *changed_paths* None (an init) always reads. Given (an update), it reads
    only when one of them can move a site (:func:`_touches`, against what the
    last read used) or the stored rows were read with another fingerprint,
    and returns None when it skipped. A read is the whole repo (a helper's
    callers and imported constants cross files); the prefilter keeps it to
    the files that can hold a site.
    What a read could not read (:func:`read_sites`) keeps its stored rows while
    the file is unchanged, on an update of rows this version stored.
    A failed read keeps the stored rows and clears the stamp so the next
    update reads again. The write is one savepoint. *held* is every file an
    index just walked with its bytes, where it has them
    (:mod:`repowise.core.pipeline.held_files`); None walks the repo. *graph* is
    ``refresh_route_table``'s. *origins* is the ``code_origin`` by path of a run that
    has yet to store it. Inside :func:`without_statement_sites` it empties the table
    and returns None.
    """
    from repowise.core.persistence.crud.statement_sites import (
        clear_statement_sites,
        list_statement_sites,
        replace_statement_sites,
        stamp_sites_fingerprint,
        stored_sites_stamp,
    )
    from repowise.core.pipeline.persist.graph import graph_code_in_store

    if _LEFT_OUT.get():
        async with session.begin_nested():
            await clear_statement_sites(session, repo_id)
        return None
    repo_path = Path(repo_path)
    if not repo_path.is_dir():
        return None
    fingerprint = sites_fingerprint(
        repo_path, graph or await graph_code_in_store(session, repo_id, repo_path)
    )
    changed: list[str] | None = None  # since the stored rows were read, when that is known
    if changed_paths is not None:
        stored, used = await stored_sites_stamp(session, repo_id)
        if stored == fingerprint:
            changed = list(changed_paths)
            if not (
                _touches(repo_path, changed, used) if used is not None else sites_relevant(changed)
            ):
                return None
    inputs: dict[str, Any] = {}
    try:
        reads = SiteReads(repo_path / ".repowise")
        sites = await read_statement_sites(
            session, repo_id, repo_path, inputs, held, origins, reads
        )
        if changed is not None and (inputs["unread"] or inputs["given_up"]):
            unread = {path for files in inputs["unread"].values() for path in files}
            few = None if inputs["given_up"] or len(unread) > 500 else sorted(unread)
            before = await list_statement_sites(session, repo_id, few)
            sites = _with_stored(sites, before, set(changed), inputs, used)
    except Exception as exc:
        _log.warning("statement sites not refreshed: %r", exc)
        async with session.begin_nested():
            await stamp_sites_fingerprint(session, repo_id, None)
        return None
    try:
        async with session.begin_nested():
            await replace_statement_sites(session, repo_id, sites, fingerprint, inputs)
    except Exception:
        async with session.begin_nested():
            await stamp_sites_fingerprint(session, repo_id, None)
        raise
    reads.save()
    return len(sites)


__all__ = [
    "STATEMENT_SITES_VERSION",
    "STATEMENT_SUFFIXES",
    "attach_functions",
    "graph_calls",
    "read_python_sites",
    "read_schedule_sites",
    "read_sites",
    "read_statement_sites",
    "refresh_statement_sites",
    "sites_fingerprint",
    "sites_relevant",
    "without_statement_sites",
]
