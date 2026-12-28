"""Statement sites of literal SQL in Go (``database/sql``, ``lib/pq``, ``pgx``, ``sqlx``).

A Go function that writes its statement as text (a string literal, literals
glued with ``+`` to values only known at run time, a ``fmt.Sprintf`` format,
a package-level constant) and sends it itself holds the site. The text is
read as Python's literal SQL is (:func:`.statement_sites.holed_sql_site`):
what it sends at least, never all of it.

Never a wrong function before recall. The site is placed on the function
only while its text stays there: held in locals the function declares and
assigns once, grown at its end (``+``, ``+=``) or formatted
(``fmt.Sprintf``), and handed, in the statement's own argument position, to
a send (:data:`_SENDS`) no Go file of the repo defines. A text that goes
anywhere else (returned, stored in a field, a package variable, a map or a
struct literal, handed to a repo function, to ``Prepare``, which runs it
later from wherever the statement is kept, to any other call, or read in a
closure that may run elsewhere) is kept with ``via="open"``: it may be sent
from any function, so its statement stays unnamed. A package-level SQL
constant read outside a function or never read, a SQL text held at package
level, each statement of a ``.sql`` file in the module (a query embedded or
loaded by name), and every site of a module that requires a library writing
SQL from code (an ORM or a query builder, :data:`_BUILDERS`, whose own
statements no text shows) are kept open too, so they can only make a join
ambiguous.

Ceilings: a query embedded from a file other than ``.sql`` (``//go:embed
q.txt``), a constant read through a dot import, and a statement sent from a
generated Go file the index skips are not read; their statements may join a
literal elsewhere that says the same. A text handed to a method spelled like
a send on a type outside ``database/sql`` reads as sent.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from repowise.core.evidence.statement_join import StatementSite

from .unread_files import UnreadFiles

SUFFIX = ".go"
#: A Go file worth parsing: it holds SQL text.
PREFILTER_RE = re.compile(
    r"(?i)\bSELECT\s[\s\S]{0,4000}?\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\S+\s+SET\b|\bDELETE\s+FROM\b"
    r"|[\"`]\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*\(?\s*(?:SELECT|INSERT|UPDATE|DELETE)\b"
)
#: Module paths (go.mod ``require``) of Go libraries that write SQL from code.
_BUILDERS = (
    "gorm.io/", "github.com/jinzhu/gorm", "entgo.io/ent", "github.com/uptrace/bun",
    "xorm.io/", "github.com/go-xorm/", "github.com/masterminds/squirrel",
    "github.com/doug-martin/goqu", "github.com/volatiletech/sqlboiler",
    "github.com/aarondl/sqlboiler", "github.com/gobuffalo/pop", "github.com/go-jet/jet",
    "github.com/upper/db", "upper.io/db", "github.com/huandu/go-sqlbuilder",
    "github.com/gocraft/dbr", "gopkg.in/reform", "github.com/go-pg/pg",
    "github.com/go-rel/rel", "github.com/stephenafamo/bob", "github.com/beego/beego",
    "github.com/astaxie/beego", "github.com/go-gorp/gorp", "gopkg.in/gorp",
    "github.com/elgris/sqrl", "github.com/leporo/sqlf",
)  # fmt: skip
#: The ``database/sql``, ``sqlx`` and ``pgx`` methods that send a statement's
#: text where they are called, with the argument that holds it.
SENDS = {
    **dict.fromkeys(
        ("Query", "QueryRow", "Exec", "Queryx", "QueryRowx", "MustExec", "NamedExec", "NamedQuery"),
        0,
    ),
    **dict.fromkeys(
        (
            "QueryContext",
            "QueryRowContext",
            "ExecContext",
            "QueryxContext",
            "QueryRowxContext",
            "MustExecContext",
            "NamedExecContext",
            "NamedQueryContext",
            "Get",
            "Select",
        ),
        1,
    ),
    **dict.fromkeys(("GetContext", "SelectContext"), 2),
}
#: Calls that hand back the text they were given with the same statement in
#: it (``sqlx.Rebind`` rewrites ``?`` to ``$n``, ``sqlx.In`` widens a list).
_KEEPS = frozenset({"Rebind", "In", "TrimSpace"})
_FUNCTIONS = frozenset({"function_declaration", "method_declaration", "func_literal"})
_NAMED = frozenset({"function_declaration", "method_declaration"})
_STRINGS = frozenset({"interpreted_string_literal", "raw_string_literal"})
#: Where a value is only looked at (a condition, a dropped expression).
_LOOKED_AT = frozenset(
    {"if_statement", "expression_switch_statement", "expression_case", "block",
     "statement_list", "expression_statement"}
)  # fmt: skip
FUNC_NAME_RE = re.compile(
    r"(?m)^func\s+(?:/\*.*?\*/\s*)*(?:\([^)]*\)\s*)?(?:/\*.*?\*/\s*)*([A-Za-z_]\w*)"
)
#: A module that prepares statements may run ``stmt.Exec(...)`` on one, whose
#: arguments are bind values, not a statement's text.
_PREPARES_RE = re.compile(r"\.(?:Prepare|Preparex|PrepareNamed|MustPrepare)(?:Context)?\s*\(")
_MODULE_RE = re.compile(r"(?m)^module\s+(\S+)")
_PACKAGE_RE = re.compile(r"(?m)^package\s+([A-Za-z_]\w*)")
_VERB_RE = re.compile(r"%(?:\[\d+\])?[-+# 0]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[a-zA-Z%]")
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_SQL_START_RE = re.compile(r"(?i)^\s*\(*\s*(?:SELECT|INSERT|UPDATE|DELETE)\b")
_ESCAPE_RE = re.compile(r"\\(?:[0-7]{3}|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_WORD_RE = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True)
class _Repo:
    """What every module's reader needs of the whole repo."""

    #: Functions and methods any Go file defines: a text handed to one may be sent there.
    defined: frozenset[str]
    #: Import path -> package directory, for every Go package of the repo.
    dirs: Mapping[str, str]
    #: Package directory -> the name its ``package`` clause declares.
    names: Mapping[str, str]


class _File:
    def __init__(self, path: str, text: str, repo: _Repo) -> None:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser.grammars import _get_language

        language = _get_language("go")
        self.path = path
        self.package_dir = posixpath.dirname(path)
        self.source = text.encode("utf-8", "replace")
        self.root = Parser(language).parse(self.source).root_node if language else None
        #: Names this file binds to a repo package's directory, and dot-imported ones.
        self.imports: dict[str, str] = {}
        self.dot_imports: list[str] = []
        for spec in (n for n in self.walk() if n.type == "import_spec"):
            path_node = spec.child_by_field_name("path")
            target = repo.dirs.get(self.text(path_node).strip('"`')) if path_node else None
            if target is None:
                continue
            name = spec.child_by_field_name("name")
            alias = self.text(name) if name is not None else None
            if alias == ".":
                self.dot_imports.append(target)
            elif alias != "_":
                self.imports[alias or _package_name(repo, target)] = target
        self._idents: dict[int, dict[str, list[Any]]] = {}

    def text(self, node: Any) -> str:
        return self.source[node.start_byte : node.end_byte].decode("utf-8", "replace")

    def walk(self, node: Any = None) -> Iterator[Any]:
        start = node if node is not None else self.root
        if start is None:
            return
        stack = [start]
        while stack:
            node = stack.pop()
            yield node
            stack.extend(reversed(node.named_children))

    def idents(self, fn: Any) -> dict[str, list[Any]]:
        """Every identifier in *fn* (parameters and nested closures included), by name."""
        found = self._idents.get(fn.id)
        if found is None:
            found = {}
            for node in self.walk(fn):
                if node.type == "identifier":
                    found.setdefault(self.text(node), []).append(node)
            self._idents[fn.id] = found
        return found


def _package_name(repo: _Repo, directory: str) -> str:
    return repo.names.get(directory, posixpath.basename(directory))


@dataclass
class _Flow:
    """Where a text went in its function: whether it reached a send, and
    whether text was glued after it or formatted into it."""

    sent: bool = False
    grown: bool = False
    glued: bool = False
    formatted: bool = False


class _Reader:
    """Literal SQL of one Go module (the files under one ``go.mod``)."""

    def __init__(self, texts: Mapping[str, str], repo: _Repo, unread: UnreadFiles) -> None:
        self.repo = repo
        self.unread = unread
        readable = [(p, t) for p, t in sorted(texts.items()) if p not in unread]
        self.files: list[_File] = []
        for path, text in readable:
            if PREFILTER_RE.search(text):
                with unread.reading(path):
                    self.files.append(_File(path, text, repo))
        #: Package-level SQL constants: (package dir, name) -> [(file, value node)].
        self.constants: dict[tuple[str, str], list[tuple[_File, Any]]] = {}
        #: The values of those that are ``var``: code may set them to another text.
        self.variables: set[int] = set()
        #: Whether the module prepares statements (see :data:`_PREPARES_RE`).
        self.prepares = any(_PREPARES_RE.search(t) for t in texts.values())
        for file in self.files:
            with unread.reading(file.path):
                for node in file.walk():
                    if node.type in ("const_spec", "var_spec") and _function_of(node) is None:
                        self._constant(file, node)
        # A file with no SQL of its own may read a constant: parse it too.
        names = {name for _pkg, name in self.constants}
        parsed = {f.path for f in self.files}
        for path, text in readable:
            if path not in parsed and names & set(_WORD_RE.findall(text)):
                with unread.reading(path):
                    self.files.append(_File(path, text, repo))
        #: Constants read as (part of) a text inside a function, and those read elsewhere.
        self.read_in_function: set[int] = set()
        self.read_elsewhere: set[int] = set()

    def _constant(self, file: _File, spec: Any) -> None:
        names = spec.children_by_field_name("name")
        value = spec.child_by_field_name("value")
        values = value.named_children if value is not None else []
        if len(names) != len(values):
            return
        for name, val in zip(names, values, strict=True):
            text = self.text_of(file, val)
            if text is not None and (
                _SQL_START_RE.match(_COMMENT_RE.sub(" ", text)) or PREFILTER_RE.search(text)
            ):
                # Two package-level values of one name (files built for
                # different targets): either may be the one read.
                key = (file.package_dir, file.text(name))
                self.constants.setdefault(key, []).append((file, val))
                if spec.type == "var_spec":
                    self.variables.add(val.id)

    def text_of(self, file: _File, node: Any, depth: int = 0) -> str | None:
        """The statement text *node* holds, with what is only known at run time
        as a hole; None when no part of it is a literal or a SQL constant."""
        from .statement_sites import _HOLE

        if depth > 16:
            return None
        if node.type in _STRINGS:
            return _ESCAPE_RE.sub(" ", file.text(node)[1:-1])
        if node.type == "parenthesized_expression" and node.named_children:
            return self.text_of(file, node.named_children[0], depth + 1)
        if node.type in ("identifier", "selector_expression"):
            found = self._constant_named(file, node)
            return self.text_of(found[0], found[1], depth + 1) if found else None
        if node.type == "binary_expression":
            op = node.child_by_field_name("operator")
            if op is None or file.text(op) != "+":
                return None
            left = self.text_of(file, node.child_by_field_name("left"), depth + 1)
            right = self.text_of(file, node.child_by_field_name("right"), depth + 1)
            if left is None and right is None:
                return None
            return (left if left is not None else _HOLE) + (right if right is not None else _HOLE)
        if node.type == "call_expression" and _callee(file, node) == "Sprintf":
            first = _arguments(node)[:1]
            text = self.text_of(file, first[0], depth + 1) if first else None
            return _formatted(text) if text else None
        return None

    def _constant_named(self, file: _File, node: Any) -> tuple[_File, Any] | None:
        """The one package-level SQL constant *node* reads, else None."""
        found = self._constants_named(file, node)
        return found[0] if len(found) == 1 else None

    def _constants_named(self, file: _File, node: Any) -> list[tuple[_File, Any]]:
        """The package-level SQL constants *node* may read."""
        if node.type == "identifier":
            return self._local_constant(file, node)
        if node.type == "selector_expression":
            return self._package_constant(file, node)
        return []

    def _local_constant(self, file: _File, node: Any) -> list[tuple[_File, Any]]:
        """``q``: a constant of *file*'s own package (or a dot-imported one),
        unless a local binds the name."""
        parent = node.parent
        if parent is not None and parent.type == "selector_expression":
            return []  # ``x.q``: q is a field or a package member, read below
        name = file.text(node)
        found = [
            v for d in (file.package_dir, *file.dot_imports) for v in self.constants.get((d, name), [])
        ]  # fmt: skip
        if not found or _declares(node) or _shadowed(file, node):
            return []
        return found

    def _package_constant(self, file: _File, node: Any) -> list[tuple[_File, Any]]:
        """``pkg.Query``: the constants of that name in the repo package *file*
        imports as ``pkg``, unless a local binds ``pkg``."""
        field = node.child_by_field_name("field")
        operand = node.child_by_field_name("operand")
        if field is None or operand is None or operand.type != "identifier":
            return []
        target = file.imports.get(file.text(operand))
        if target is None or _shadowed(file, operand):
            return []
        return self.constants.get((target, file.text(field)), [])

    def sites(self) -> list[StatementSite]:
        out: list[StatementSite] = []
        for file in self.files:
            with self.unread.reading(file.path):
                for node in file.walk():
                    if _outermost(file, node):
                        out.extend(self._sites_at(file, node))
        for file, val in (v for vs in self.constants.values() for v in vs):
            if val.id not in self.read_in_function or val.id in self.read_elsewhere:
                with self.unread.reading(file.path):
                    site = _site(file.path, self.text_of(file, val), val.start_point[0] + 1)
                    if site is not None:
                        out.append(replace(site, via="open"))
        return out

    def _sites_at(self, file: _File, node: Any) -> list[StatementSite]:
        if node.type not in (*_STRINGS, "identifier", "selector_expression", "binary_expression",
                             "call_expression", "parenthesized_expression"):  # fmt: skip
            return []
        fn = _function_of(node)
        if fn is None and _in_package_value(node):
            self._note_constants(file, node, self.read_elsewhere)
            return []  # a constant's own value: read where it is read
        text = self.text_of(file, node)
        if text is None:
            # A name for several same-named constants: each may be the one sent.
            return [replace(s, via="open") for s in self._each_constant(file, node)]
        site = _site(file.path, text, node.start_point[0] + 1)
        if site is None:
            return []
        if fn is None:
            self._note_constants(file, node, self.read_elsewhere)
            return [replace(site, via="open")]
        read: set[int] = set()
        self._note_constants(file, node, read)
        self.read_in_function |= read
        if self.prepares or read & self.variables:
            return [replace(site, via="open")]
        return [self._placed(file, node, fn, text, site)]

    def _placed(
        self, file: _File, node: Any, fn: Any, text: str, site: StatementSite
    ) -> StatementSite:
        """*site* on *fn* when its text is sent there, read as the send gets it; else open."""
        flow = self._flow(file, node, fn)
        if flow is None or not flow.sent:
            return replace(site, via="open")
        sent = _sent_text(text, flow)
        placed = _site(file.path, sent, node.start_point[0] + 1) if sent != text else site
        return placed if placed is not None else replace(site, via="open")

    def _each_constant(self, file: _File, node: Any) -> list[StatementSite]:
        out = []
        for const_file, val in self._constants_named(file, node):
            self.read_elsewhere.add(val.id)
            site = _site(file.path, self.text_of(const_file, val), node.start_point[0] + 1)
            if site is not None:
                out.append(site)
        return out

    def _note_constants(self, file: _File, node: Any, into: set[int]) -> None:
        """Add every constant the text at *node* reads, through constants, to *into*."""
        reads = (
            (f, v)
            for part in file.walk(node)
            if part.type in ("identifier", "selector_expression")
            for f, v in self._constants_named(file, part)
        )
        for const_file, val in reads:
            if val.id not in into:
                into.add(val.id)
                self._note_constants(const_file, val, into)

    def _flow(self, file: _File, node: Any, fn: Any) -> _Flow | None:
        """Where the text at *node* goes in *fn*; None when it may leave *fn*
        (or reach a send that runs it elsewhere)."""
        if not _runs_here(node):
            return None
        flow = _Flow()
        held: set[str] = set()
        work = [node]
        seen: set[int] = set()
        while work:
            at = work.pop()
            if at.id in seen:
                continue
            seen.add(at.id)
            kind, value = _use(self, file, at, flow)
            if kind == "local":
                if value not in held:
                    if not _one_local(self, file, fn, value, flow):
                        return None
                    held.add(value)
                    reads = _reads(file, fn, value)
                    if any(not _runs_here(r, fn) for r in reads):
                        return None
                    work.extend(reads)
            elif kind == "send":
                if value in self.repo.defined:
                    return None
                flow.sent = True
            elif kind == "escape":
                return None
        return flow


def _sent_text(text: str, flow: _Flow) -> str:
    """The text a send gets: formatted (its verbs are run-time values), and
    grown at its end; glued to its last word when what is added may not
    start with a space."""
    from .statement_sites import _HOLE

    if flow.formatted:
        text = _formatted(text)
    if flow.grown:
        text = text + (_HOLE if flow.glued and re.search(r"\w$", text) else " " + _HOLE)
    return text


def _formatted(text: str) -> str:
    from .statement_sites import _HOLE

    return _VERB_RE.sub(lambda m: "%" if m.group() == "%%" else _HOLE, text)


def _function_of(node: Any) -> Any:
    """The innermost function (declaration or literal) holding *node*, else None."""
    up = node.parent
    while up is not None and up.type not in _FUNCTIONS:
        up = up.parent
    return up


def _runs_here(node: Any, within: Any = None) -> bool:
    """Whether *node* runs while the named function holding it (or *within*)
    runs: every closure between them is called where it is written (``go`` and
    ``defer`` included). One handed to a call, returned or stored may run later
    from wherever it is kept."""
    fn = _function_of(node)
    while fn is not None and fn.type == "func_literal" and fn is not within:
        parent = fn.parent
        if parent is None or parent.type != "call_expression":
            return False
        fn = _function_of(fn)
    return True


def _in_package_value(node: Any) -> bool:
    """Whether *node* is (in) the value of a package-level ``const`` or ``var``."""
    up = node.parent
    while up is not None:
        if up.type in ("const_spec", "var_spec"):
            return _function_of(up) is None
        up = up.parent
    return False


def _arguments(call: Any) -> list[Any]:
    args = call.child_by_field_name("arguments")
    return list(args.named_children) if args is not None else []


def _callee(file: _File, call: Any) -> str:
    func = call.child_by_field_name("function")
    if func is None:
        return ""
    if func.type == "selector_expression":
        field = func.child_by_field_name("field")
        return file.text(field) if field is not None else ""
    return file.text(func)


def _outermost(file: _File, node: Any) -> bool:
    """Whether *node* is a whole value: not a part of a ``+``, a parenthesis
    or the format of a ``fmt.Sprintf`` read as one text above it."""
    parent = node.parent
    if parent is None:
        return True
    if parent.type in ("binary_expression", "parenthesized_expression", "selector_expression"):
        return False
    if parent.type == "argument_list" and parent.named_children[:1] == [node]:
        call = parent.parent
        return not (call is not None and _callee(file, call) == "Sprintf")
    return True


def _use(reader: _Reader, file: _File, node: Any, flow: _Flow) -> tuple[str, str]:
    """Where the value at *node* goes next: into a local (``("local", name)``),
    into a send (``("send", method)``), out of the function
    (``("escape", "")``), or nowhere that sends it (``("none", "")``)."""
    child, parent = node, node.parent
    while parent is not None:
        kind = parent.type
        if kind == "binary_expression":
            op = parent.child_by_field_name("operator")
            if op is None or file.text(op) != "+":
                return ("none", "")  # compared, never sent
            right = parent.child_by_field_name("right")
            if right is None or right.id == child.id:
                return ("escape", "")  # text before it: its verb or table may change
            _grow(reader, file, right, flow)
        elif kind == "argument_list":
            call = parent.parent
            name = _callee(file, call) if call is not None else ""
            position = next(i for i, a in enumerate(parent.named_children) if a.id == child.id)
            if name in _KEEPS and position == 0 and name not in reader.repo.defined:
                pass
            elif name == "Sprintf" and position == 0:
                flow.formatted = True
            else:
                return ("send", name) if SENDS.get(name, -1) == position else ("escape", "")
            child = call
            parent = call.parent
            continue
        elif kind in ("short_var_declaration", "assignment_statement", "var_spec", "const_spec"):
            return _assigned(file, parent, child)
        elif kind in _LOOKED_AT:
            return ("none", "")
        elif kind not in ("parenthesized_expression", "expression_list"):
            return ("escape", "")
        child, parent = parent, parent.parent
    return ("escape", "")


def _grow(reader: _Reader, file: _File, added: Any, flow: _Flow) -> None:
    """Note text glued after the statement; glued to its last word unless
    what is added surely starts with a space."""
    flow.grown = True
    text = reader.text_of(file, added)
    if text is None or not text[:1].isspace() or text.lstrip()[:1] in (".", "("):
        flow.glued = True


def _assigned(file: _File, stmt: Any, child: Any) -> tuple[str, str]:
    """The local an assignment stores *child*'s value in; ``none`` for a name
    being assigned; an escape when it is stored in a field, an element, or
    anything but one plain name."""
    right = stmt.child_by_field_name("right") or stmt.child_by_field_name("value")
    lefts = stmt.child_by_field_name("left")
    if right is None or child.id != right.id:
        return ("none", "") if lefts is not None and child.id == lefts.id else ("escape", "")
    targets = lefts.named_children if lefts is not None else stmt.children_by_field_name("name")
    target = _one_target(file, stmt, right, targets)
    return ("local", target) if target is not None else ("escape", "")


def _one_target(file: _File, stmt: Any, right: Any, targets: list[Any]) -> str | None:
    """The one plain name a single value goes to (or, for a call keeping the
    text, ``q, args, err := sqlx.In(q, ...)``, its first result); None for
    ``a, b := x, y``, a field, or ``q += text`` (read with q's own text)."""
    if len(right.named_children) != 1 or not targets or targets[0].type != "identifier":
        return None
    op = stmt.child_by_field_name("operator")
    if op is not None and file.text(op) not in ("=", ":="):
        return None
    return file.text(targets[0])


def _one_local(reader: _Reader, file: _File, fn: Any, name: str, flow: _Flow) -> bool:
    """Whether *name* is a local *fn* declares and sets once: every other
    assignment to it grows it (``q += ...``, ``q = q + ...``,
    ``q = fmt.Sprintf(q, ...)``). A parameter, a named result, a package
    variable or one set twice may hold another text when it is sent."""
    sets = 0
    declared = False
    for node in file.idents(fn).get(name, ()):
        stmt = _setting(node)
        if stmt is None:
            if _declares(node):
                return False  # a parameter, a range or a case variable
            continue
        if stmt.type in ("short_var_declaration", "var_spec", "const_spec"):
            if declared or not _scopes_every_read(file, fn, name, stmt):
                return False
            declared = True
        sets += _sets(reader, file, stmt, name, flow)
    return declared and sets == 1


def _scopes_every_read(file: _File, fn: Any, name: str, declaration: Any) -> bool:
    """Whether every read of *name* in *fn* sits in the block that declares
    it: a read outside it (after a ``{ q := ... }`` block) is another ``q``."""
    block = declaration.parent
    while block is not None and block.type != "block" and block is not fn:
        block = block.parent
    if block is None:
        return False
    return all(
        block.start_byte <= n.start_byte and n.end_byte <= block.end_byte
        for n in _reads(file, fn, name)
    )


def _sets(reader: _Reader, file: _File, stmt: Any, name: str, flow: _Flow) -> int:
    """1 when *stmt* gives *name* a new text, 0 when it grows its own."""
    op = stmt.child_by_field_name("operator")
    value = stmt.child_by_field_name("right") or stmt.child_by_field_name("value")
    if op is not None and file.text(op) == "+=" and value is not None:
        added = value.named_children
        _grow(reader, file, added[0] if len(added) == 1 else value, flow)
        return 0
    reads_itself = value is not None and any(
        n.type == "identifier" and file.text(n) == name for n in file.walk(value)
    )
    return 0 if reads_itself else 1


def _setting(node: Any) -> Any:
    """The assignment or declaration that sets the name at *node*, else None."""
    parent = node.parent
    if parent is None:
        return None
    if parent.type in ("var_spec", "const_spec") and any(
        n.id == node.id for n in parent.children_by_field_name("name")
    ):
        return parent
    if parent.type == "expression_list" and parent.parent is not None:
        stmt = parent.parent
        if stmt.type in ("short_var_declaration", "assignment_statement"):
            left = stmt.child_by_field_name("left")
            if left is not None and left.id == parent.id:
                return stmt
    return None


def _reads(file: _File, fn: Any, name: str) -> list[Any]:
    """Every read of the local *name* in *fn* (closures included)."""
    return [n for n in file.idents(fn).get(name, ()) if not _declares(n)]


def _declares(node: Any) -> bool:
    """Whether *node* is a name being bound or assigned (``q :=``, ``q =``,
    ``q +=``, a parameter, a range, case or type-switch variable), not read
    as a value."""
    parent = node.parent
    if parent is None:
        return False
    if _setting(node) is not None:
        return True
    if parent.type in ("parameter_declaration", "variadic_parameter_declaration"):
        return any(n.id == node.id for n in parent.children_by_field_name("name"))
    if parent.type == "expression_list" and parent.parent is not None:
        owner = parent.parent
        if owner.type in ("range_clause", "receive_statement"):
            left = owner.child_by_field_name("left")
            return left is not None and left.id == parent.id
        if owner.type == "type_switch_statement":
            alias = owner.child_by_field_name("alias")
            return alias is not None and alias.id == parent.id
    if parent.type == "type_switch_statement":
        alias = parent.child_by_field_name("alias")
        return alias is not None and any(n.id == node.id for n in alias.named_children)
    if parent.type == "range_clause":
        left = parent.child_by_field_name("left")
        return left is not None and left.id == node.id
    return False


def _shadowed(file: _File, node: Any) -> bool:
    """Whether an enclosing function binds *node*'s name itself (a local, a
    parameter, a receiver, a range variable)."""
    name = file.text(node)
    fn = _function_of(node)
    while fn is not None:
        if any(_declares(n) for n in file.idents(fn).get(name, ())):
            return True
        fn = _function_of(fn)
    return False


def _site(path: str, text: str | None, line: int) -> StatementSite | None:
    from .statement_sites import holed_sql_site

    if text is None:
        return None
    text = _COMMENT_RE.sub(" ", text)
    if not _SQL_START_RE.match(text):
        return None
    return holed_sql_site(path, text, line, whole=False)


def sql_file_sites(path: str, text: str) -> list[StatementSite]:
    """Each statement of a ``.sql`` file in a Go module, with no function: a
    query the module embeds or loads by name is sent from code no text shows."""
    out = []
    line = 1
    for part in _COMMENT_RE.sub(lambda m: "\n" * m.group().count("\n"), text).split(";"):
        lead = part[: len(part) - len(part.lstrip())].count("\n")
        site = _site(path, part, line + lead)
        if site is not None:
            out.append(replace(site, via="open"))
        line += part.count("\n")
    return out


def _modules(texts: Mapping[str, str]) -> dict[str, tuple[str, bool]]:
    """Each Go module's directory, its module path, and whether its sites
    may be placed (it requires no SQL-writing library)."""
    out = {}
    for path, text in texts.items():
        if posixpath.basename(path) == "go.mod":
            lowered = text.lower()
            module = _MODULE_RE.search(text)
            out[posixpath.dirname(path)] = (
                module.group(1) if module else "",
                not any(b in lowered for b in _BUILDERS),
            )
    return out


def _module_of(path: str, modules: Mapping[str, Any]) -> str | None:
    best = None
    for root in modules:
        if (root == "" or path.startswith(root + "/")) and (best is None or len(root) > len(best)):
            best = root
    return best


def _repo(texts: Mapping[str, str], modules: Mapping[str, tuple[str, bool]]) -> _Repo:
    dirs: dict[str, str] = {}
    names: dict[str, str] = {}
    for path, text in texts.items():
        if not path.endswith(SUFFIX):
            continue
        root = _module_of(path, modules)
        if root is None or not modules[root][0]:
            continue
        directory = posixpath.dirname(path)
        rel = directory[len(root) :].lstrip("/") if root else directory
        dirs[posixpath.join(modules[root][0], rel) if rel else modules[root][0]] = directory
        package = _PACKAGE_RE.search(text)
        if package is not None and not path.endswith("_test.go"):
            names[directory] = package.group(1)
    defined = {m for p, t in texts.items() if p.endswith(SUFFIX) for m in FUNC_NAME_RE.findall(t)}
    return _Repo(frozenset(defined), dirs, names)


def _module_texts(
    texts: Mapping[str, str], modules: Mapping[str, Any]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """Each module's Go files, and every ``.sql`` file inside a module."""
    by_module: dict[str, dict[str, str]] = {}
    sql_files: list[str] = []
    for path in sorted(texts):
        root = _module_of(path, modules)
        if root is not None and path.endswith(SUFFIX):
            by_module.setdefault(root, {})[path] = texts[path]
        elif root is not None and path.lower().endswith(".sql"):
            sql_files.append(path)
    return by_module, sql_files


def read_go_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None, unread: UnreadFiles
) -> list[StatementSite]:
    """Every literal SQL site of the Go files of *texts* (``rel path -> source``),
    and each statement of a ``.sql`` file in a Go module. Pure; no
    ``symbol_id`` attached. *inputs*, when given, gains the files read.
    The files of *unread* are left out."""
    modules = _modules(texts)
    if not modules:
        return []
    repo = _repo(texts, modules)
    by_module, sql_files = _module_texts(texts, modules)
    out: list[StatementSite] = []
    read: list[str] = []
    names: set[str] = set()
    for root, code in by_module.items():
        reader = _Reader(code, repo, unread)
        sites = reader.sites()
        # A module that writes SQL from code may send any of these from anywhere.
        out.extend(sites if modules[root][1] else [replace(s, via="open") for s in sites])
        read.extend(f.path for f in reader.files)
        names.update(name for _pkg, name in reader.constants)
    for path in sql_files:
        if path not in unread:
            with unread.reading(path):
                out.extend(sql_file_sites(path, texts[path]))
    if inputs is not None:
        mods = [posixpath.join(root, "go.mod") for root in modules]
        inputs["files"] = sorted({*inputs.get("files", ()), *read, *sql_files, *mods})
        # A file that comes to read a constant is a new place it is sent from.
        inputs["names"] = sorted({*inputs.get("names", ()), *names})
        # A function named like a send, added or gone, moves which texts are sent.
        inputs["sends"] = sorted(repo.defined & SENDS.keys())
        inputs["go"] = ["module"]
    return out


__all__ = ["FUNC_NAME_RE", "PREFILTER_RE", "SENDS", "SUFFIX", "read_go_sites", "sql_file_sites"]
