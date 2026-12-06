"""Statement sites of literal SQL in Go (``database/sql``, ``lib/pq``, ``pgx``, ``sqlx``).

A Go function that writes its statement as text (a string literal, literals
glued with ``+`` to values only known at run time, a ``fmt.Sprintf`` format,
a package-level constant) and sends it itself holds the site. The text is
read as Python's literal SQL is (:func:`.statement_sites.holed_sql_site`):
what it sends at least, never all of it.

Never a wrong function before recall. The site is placed on the function
only while its text stays there: held in the function's locals, reshaped by
``fmt.Sprintf`` or ``+``, and handed to a send (:data:`_SENDS`) the repo does
not define itself. A text that goes anywhere else (returned, stored in a
field, a map or a struct literal, handed to a repo function, to ``Prepare``,
which runs it later from wherever the statement is kept, or to any other
call) is kept with ``via="open"``: it may be sent from any function, so its
statement stays unnamed. A package-level SQL constant read outside a
function or never read, a SQL text held at package level, and each
statement of a ``.sql`` file in the module (a query embedded or loaded by
name) are kept with no function, so they too can only make a join ambiguous.

Ceiling: a Go module that requires a library writing SQL from code (an ORM or
a query builder, :data:`_BUILDERS`) sends statements no text shows, so none
of its sites are read and its statements stay unjoined.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import replace
from typing import Any

from repowise.core.evidence.statement_join import StatementSite

SUFFIX = ".go"
#: A Go file worth parsing: it holds SQL text.
PREFILTER_RE = re.compile(
    r"(?i)\bSELECT\s[\s\S]{0,4000}?\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\S+\s+SET\b|\bDELETE\s+FROM\b"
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
    "github.com/astaxie/beego", "github.com/jackc/pgx-gorm", "github.com/go-gorp/gorp",
    "gopkg.in/gorp", "github.com/elgris/sqrl", "github.com/leporo/sqlf",
)  # fmt: skip
#: The ``database/sql``, ``sqlx`` and ``pgx`` methods that send a statement's
#: text (their first or, with a context, second argument) where they are called.
_SENDS = frozenset(
    {
        "Query", "QueryContext", "QueryRow", "QueryRowContext", "Exec", "ExecContext",
        "Queryx", "QueryxContext", "QueryRowx", "QueryRowxContext", "Get", "GetContext",
        "Select", "SelectContext", "MustExec", "MustExecContext", "NamedExec",
        "NamedExecContext", "NamedQuery", "NamedQueryContext",
    }
)  # fmt: skip
#: Calls that hand back the text they were given, reshaped (``sqlx.Rebind``,
#: ``sqlx.In``), so the result is still this function's text.
_RESHAPES = frozenset({"Sprintf", "Rebind", "In", "TrimSpace", "ReplaceAll", "Replace"})
_FUNCTIONS = frozenset({"function_declaration", "method_declaration", "func_literal"})
_STRINGS = frozenset({"interpreted_string_literal", "raw_string_literal"})
_PASS_UP = frozenset({"binary_expression", "parenthesized_expression", "expression_list"})
#: Where a value is only looked at (a condition, a dropped expression).
_LOOKED_AT = frozenset(
    {"if_statement", "expression_switch_statement", "expression_case", "block",
     "statement_list", "expression_statement"}
)  # fmt: skip
_FUNC_NAME_RE = re.compile(r"(?m)^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")
_VERB_RE = re.compile(r"%(?:\[\d+\])?[-+# 0]*(?:\*|\d+)?(?:\.(?:\*|\d+))?[a-zA-Z%]")
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)
_SQL_START_RE = re.compile(r"(?i)^\s*\(*\s*(?:SELECT|INSERT|UPDATE|DELETE)\b")
_ESCAPE_RE = re.compile(r"\\(?:[0-7]{3}|x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|.)")
_WORD_RE = re.compile(r"[A-Za-z_]\w*")


class _File:
    def __init__(self, path: str, text: str) -> None:
        from tree_sitter import Parser

        from repowise.core.ingestion.parser.grammars import _get_language

        language = _get_language("go")
        self.path = path
        self.package_dir = posixpath.dirname(path)
        self.source = text.encode("utf-8", "replace")
        self.root = Parser(language).parse(self.source).root_node if language else None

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


class _Reader:
    """Literal SQL of one Go module (the files under one ``go.mod``)."""

    def __init__(self, texts: Mapping[str, str]) -> None:
        #: Functions and methods the module defines: a text handed to one may be sent there.
        self.defined = {m for t in texts.values() for m in _FUNC_NAME_RE.findall(t)}
        self.files = [_File(p, t) for p, t in sorted(texts.items()) if PREFILTER_RE.search(t)]
        #: Package-level SQL constants: (package dir, name) -> [(file, value node)].
        self.constants: dict[tuple[str, str], list[tuple[_File, Any]]] = {}
        for file in self.files:
            for node in file.walk():
                if node.type in ("const_spec", "var_spec") and _function_of(node) is None:
                    self._constant(file, node)
        # A file with no SQL of its own may read a constant: parse it too.
        names = {name for _pkg, name in self.constants}
        parsed = {f.path for f in self.files}
        self.files.extend(
            _File(p, t)
            for p, t in sorted(texts.items())
            if p not in parsed and names & set(_WORD_RE.findall(t))
        )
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
            if text is not None and (_SQL_START_RE.match(_COMMENT_RE.sub(" ", text)) or PREFILTER_RE.search(text)):
                # Two package-level values of one name (files built for
                # different targets): either may be the one read.
                self.constants.setdefault((file.package_dir, file.text(name)), []).append((file, val))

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
            return _VERB_RE.sub(lambda m: "%" if m.group() == "%%" else _HOLE, text) if text else None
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
        """``q``: a constant of *file*'s own package, unless a local binds the name."""
        parent = node.parent
        if parent is not None and parent.type == "selector_expression":
            return []  # ``x.q``: q is a field or a package member, read below
        found = self.constants.get((file.package_dir, file.text(node)), [])
        if not found or _declares(node) or _shadowed(file, node):
            return []
        return found

    def _package_constant(self, file: _File, node: Any) -> list[tuple[_File, Any]]:
        """``pkg.Query``: the constants of that name in packages of that directory name."""
        field = node.child_by_field_name("field")
        operand = node.child_by_field_name("operand")
        if field is None or operand is None or operand.type != "identifier":
            return []
        pkg, name = file.text(operand), file.text(field)
        return [
            v for (d, n), vs in self.constants.items()
            if n == name and posixpath.basename(d) == pkg for v in vs
        ]  # fmt: skip

    def sites(self) -> list[StatementSite]:
        out: list[StatementSite] = []
        for file in self.files:
            for node in file.walk():
                if not _outermost(file, node):
                    continue
                site = self._site_at(file, node)
                if site is not None:
                    out.append(site)
        for file, val in (v for vs in self.constants.values() for v in vs):
            if val.id not in self.read_in_function or val.id in self.read_elsewhere:
                site = _site(file.path, self.text_of(file, val), val.start_point[0] + 1)
                if site is not None:
                    out.append(replace(site, via="open"))
        return out

    def _site_at(self, file: _File, node: Any) -> StatementSite | None:
        if node.type not in (*_STRINGS, "identifier", "selector_expression", "binary_expression",
                             "call_expression", "parenthesized_expression"):  # fmt: skip
            return None
        fn = _function_of(node)
        if fn is None and _in_package_value(node):
            self._note_constants(file, node, self.read_elsewhere)
            return None  # a constant's own value: read where it is read
        text = self.text_of(file, node)
        if text is None:
            return None
        site = _site(file.path, text, node.start_point[0] + 1)
        if site is None:
            return None
        if fn is None:
            self._note_constants(file, node, self.read_elsewhere)
            return replace(site, via="open")
        self._note_constants(file, node, self.read_in_function)
        return site if self._stays(file, node, fn) else replace(site, via="open")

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

    def _stays(self, file: _File, node: Any, fn: Any) -> bool:
        """Whether the text at *node* is sent from *fn* itself: it flows only
        through *fn*'s locals into sends the repo does not define."""
        held: set[str] = set()
        work = [node]
        seen: set[int] = set()
        while work:
            at = work.pop()
            if at.id in seen:
                continue
            seen.add(at.id)
            kind, value = _use(file, at)
            if kind == "local":
                if value not in held:
                    held.add(value)
                    work.extend(_reads(file, fn, value))
            elif kind == "send":
                if value in self.defined:
                    return False
            elif kind == "escape":
                return False
        return True


def _function_of(node: Any) -> Any:
    """The innermost function (declaration or literal) holding *node*, else None."""
    up = node.parent
    while up is not None and up.type not in _FUNCTIONS:
        up = up.parent
    return up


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
    if parent.type in ("binary_expression", "parenthesized_expression"):
        return False
    if parent.type == "selector_expression":
        return False  # ``x.q``: the selector is the value
    if parent.type == "argument_list" and parent.named_children[:1] == [node]:
        call = parent.parent
        return not (call is not None and _callee(file, call) == "Sprintf")
    return True


def _use(file: _File, node: Any) -> tuple[str, str]:
    """Where the value at *node* goes next: into a local (``("local", name)``),
    into a send (``("send", method)``), out of the function
    (``("escape", "")``), or nowhere that sends it (``("none", "")``)."""
    child, parent = node, node.parent
    while parent is not None:
        kind = parent.type
        if kind in _PASS_UP:
            if kind == "binary_expression":
                op = parent.child_by_field_name("operator")
                if op is None or file.text(op) != "+":
                    return ("none", "")  # compared, never sent
            child, parent = parent, parent.parent
            continue
        if kind == "argument_list":
            call = parent.parent
            name = _callee(file, call) if call is not None else ""
            if name in _RESHAPES:
                child, parent = call, call.parent
                continue
            args = parent.named_children
            position = next(i for i, a in enumerate(args) if a.id == child.id)
            # The text is the first argument, or after a context and a destination.
            if name in _SENDS and position <= 2:
                return ("send", name)
            return ("escape", "")
        if kind in ("short_var_declaration", "assignment_statement", "var_spec", "const_spec"):
            return _assigned(file, parent, child)
        if kind in _LOOKED_AT:
            return ("none", "")
        return ("escape", "")
    return ("escape", "")


def _assigned(file: _File, stmt: Any, child: Any) -> tuple[str, str]:
    """The local an assignment stores *child*'s value in; ``none`` for a name
    being assigned; an escape when it is stored in a field, an element, or
    anything but one plain name."""
    right = stmt.child_by_field_name("right") or stmt.child_by_field_name("value")
    if right is None or child.id != right.id:
        return ("none", "") if _declares_in(stmt, child) else ("escape", "")
    lefts = stmt.child_by_field_name("left")
    targets = lefts.named_children if lefts is not None else stmt.children_by_field_name("name")
    values = right.named_children
    # One value: the text, or a reshape whose first result is the text
    # (``q, args, err := sqlx.In(q, ...)``). ``a, b := x, y`` or a field: not read here.
    if len(values) != 1 or not targets or targets[0].type != "identifier":
        return ("escape", "")
    return ("local", file.text(targets[0]))


def _declares_in(stmt: Any, child: Any) -> bool:
    lefts = stmt.child_by_field_name("left")
    return lefts is not None and child.id == lefts.id


def _reads(file: _File, fn: Any, name: str) -> Iterator[Any]:
    """Every read of the local *name* in *fn*'s body (closures included)."""
    body = fn.child_by_field_name("body")
    if body is None:
        return
    for node in file.walk(body):
        if node.type == "identifier" and file.text(node) == name and not _declares(node):
            yield node


def _declares(node: Any) -> bool:
    """Whether *node* is a name being bound or assigned (``q :=``, ``q =``,
    ``q +=``, a parameter), not read as a value."""
    parent = node.parent
    if parent is None:
        return False
    if parent.type == "expression_list" and parent.parent is not None:
        stmt = parent.parent
        if stmt.type in ("short_var_declaration", "assignment_statement"):
            left = stmt.child_by_field_name("left")
            return left is not None and left.id == parent.id
    if parent.type in ("var_spec", "const_spec", "parameter_declaration",
                       "variadic_parameter_declaration"):  # fmt: skip
        return any(n.id == node.id for n in parent.children_by_field_name("name"))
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
        for child in file.walk(fn):
            if child.type == "identifier" and file.text(child) == name and _declares(child):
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


def _modules(texts: Mapping[str, str]) -> dict[str, bool]:
    """Each Go module's directory, and whether it may be read (it requires
    no SQL-writing library)."""
    out = {}
    for path, text in texts.items():
        if posixpath.basename(path) == "go.mod":
            lowered = text.lower()
            out[posixpath.dirname(path)] = not any(b in lowered for b in _BUILDERS)
    return out


def _module_of(path: str, modules: Mapping[str, bool]) -> str | None:
    best = None
    for root in modules:
        if (root == "" or path.startswith(root + "/")) and (best is None or len(root) > len(best)):
            best = root
    return best


def _go_texts(
    texts: Mapping[str, str], modules: Mapping[str, bool]
) -> tuple[dict[str, dict[str, str]], list[str]]:
    """The Go files of each module that may be read, and their ``.sql`` files."""
    by_module: dict[str, dict[str, str]] = {}
    sql_files: list[str] = []
    for path in sorted(texts):
        root = _module_of(path, modules)
        if root is None or not modules[root]:
            continue
        if path.endswith(SUFFIX):
            by_module.setdefault(root, {})[path] = texts[path]
        elif path.lower().endswith(".sql"):
            sql_files.append(path)
    return by_module, sql_files


def read_go_sites(
    texts: Mapping[str, str], inputs: dict[str, list[str]] | None = None
) -> list[StatementSite]:
    """Every literal SQL site of the Go files of *texts* (``rel path -> source``),
    and each statement of a ``.sql`` file in a Go module. Pure; no
    ``symbol_id`` attached. *inputs*, when given, gains the files read."""
    modules = _modules(texts)
    if not modules:
        return []
    by_module, sql_files = _go_texts(texts, modules)
    out: list[StatementSite] = []
    read: list[str] = []
    names: set[str] = set()
    for code in by_module.values():
        reader = _Reader(code)
        out.extend(reader.sites())
        read.extend(f.path for f in reader.files)
        names.update(name for _pkg, name in reader.constants)
    for path in sql_files:
        out.extend(sql_file_sites(path, texts[path]))
    if inputs is not None:
        mods = [posixpath.join(root, "go.mod") for root in modules]
        inputs["files"] = sorted({*inputs.get("files", ()), *read, *sql_files, *mods})
        # A file that comes to read a constant is a new place it is sent from.
        inputs["names"] = sorted({*inputs.get("names", ()), *names})
        inputs["go"] = ["module"]
    return out


__all__ = ["PREFILTER_RE", "SUFFIX", "read_go_sites", "sql_file_sites"]
