"""Which function issues a database statement: the statement-site join.

A production source reports statements by their normalized text
(``pg_stat_statements`` style, values as ``$1``). This module reads that text
into a :class:`StatementShape` (what it does: the verb, the table or
database function, its columns and filter columns, and whether PostgREST
built it) and joins it to the :class:`StatementSite` rows the static index
stores (:mod:`repowise.core.workspace.statement_sites`): the places in the
code that issue a statement, and the database schedules that do.

:func:`match_statement` is the one join, pure, for ``evidence add`` and for
an evidence source's batches alike. Never a wrong function before recall:

* ``function``: every site that could issue the statement sits in one
  function, so the row names it;
* ``ambiguous``: sites in more than one function could (or one the index
  cannot name), so it names none;
* ``relationship``: only one ORM relationship's own load (a lazy or
  subquery-eager load, no code line) could send it, and that load's text is
  read whole (its columns and key filter or association table, its
  ``order_by``, or its join chain): the row names the relationship, never a
  function;
* ``database_schedule``: only a database schedule (``cron.schedule``) runs
  it, no code does;
* ``None``: no site matches; the row stays unjoined.

A site is a candidate when nothing it says contradicts the statement: the
same channel (PostgREST builds ``WITH pgrst_source AS (...)``; literal SQL,
an ORM and a schedule send their own text), the same table or function, the
same verb, and columns and filter columns that agree as far as each side
knows them. A site whose table or function the index could not read (a
name only known at run time) is a candidate for every statement of its verb
and channel, so it can only make a join ambiguous, never wrong.

When candidates sit in several functions, a PostgREST statement's
:class:`Clauses` (``*`` or a column list, its ``ORDER BY`` columns, an exact
count, ``ON CONFLICT``, ``return=minimal``) can settle it: the candidates
whose builder chain says otherwise drop out, and the statement names a
function only when every site left sits in that one and says what it reads
or writes (a site that agrees only by saying nothing may stand in for code
outside the index). A clause either side does not know rules nothing out,
and a statement that stays open keeps its candidates as they were.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, astuple, dataclass, field, replace

#: How a statement reached the database.
CHANNELS = ("postgrest", "sql")
VERBS = ("select", "insert", "update", "delete", "call")
#: What a join says about a statement (``None``: unjoined).
ISSUERS = ("function", "relationship", "ambiguous", "database_schedule")

_NAME = r'(?:"(?:[^"]|"")+"|`(?:[^`]|``)+`|[A-Za-z_][\w$]*)'
_QUALIFIED_RE = re.compile(rf"({_NAME})(?:\s*\.\s*({_NAME}))?(?:\s*\.\s*({_NAME}))?")
_PGRST_RE = re.compile(r"^\s*WITH\s+pgrst_source\s+AS\s*\(", re.IGNORECASE)
_LEAD_RE = re.compile(r"^\s*\(*\s*(select|insert|update|delete|with)\b", re.IGNORECASE)
_INSERT_RE = re.compile(rf"^\s*INSERT\s+INTO\s+({_NAME}(?:\s*\.\s*{_NAME})?)\s*(\()?", re.I)
_UPDATE_RE = re.compile(rf"^\s*UPDATE\s+(?:ONLY\s+)?({_NAME}(?:\s*\.\s*{_NAME})?)\s+", re.I)
_DELETE_RE = re.compile(rf"^\s*DELETE\s+FROM\s+(?:ONLY\s+)?({_NAME}(?:\s*\.\s*{_NAME})?)", re.I)
_FROM_RE = re.compile(rf"\bFROM\s+(?:ONLY\s+)?(?:({_NAME}(?:\s*\.\s*{_NAME})?)\s*(\()?|\()", re.I)
_SELECT_CALL_RE = re.compile(rf"^\s*SELECT\s+({_NAME}(?:\s*\.\s*{_NAME})?)\s*\(", re.I)
# PostgREST calls a function in ``LATERAL "s"."f"(...)``, ``SELECT "s"."f"(...)``
# or ``FROM "s"."f"() pgrst_call``.
_PGRST_CALL_RE = re.compile(rf"(?:LATERAL|SELECT|FROM)\s+({_NAME}\s*\.\s*{_NAME})\s*\(", re.I)
_RECORD_RE = re.compile(r"json_to_rec(?:ord|ordset)\s*\([^)]*\)\s*AS\s+_\s*\(", re.I)
_NAMED_ARG_RE = re.compile(rf"({_NAME})\s*:=")
_WHERE_RE = re.compile(r"\bWHERE\b", re.I)
_WHERE_END_RE = re.compile(
    r"\b(?:ORDER\s+BY|GROUP\s+BY|LIMIT|OFFSET|RETURNING|HAVING|FOR\s+UPDATE|UNION|INTERSECT"
    r"|EXCEPT)\b",
    re.I,
)
_SET_OP_RE = re.compile(r"\b(?:UNION|INTERSECT|EXCEPT)\b", re.I)
_SUBQUERY_RE = re.compile(r"\(\s*SELECT\b", re.I)
_BOOL_RE = re.compile(r"\s(?:AND|OR)\s", re.I)
_NOT_RE = re.compile(r"^NOT\s+", re.I)
_BETWEEN_RE = re.compile(r"\bBETWEEN\b(?!.*\bAND\b)", re.I)
_CASE_RE = re.compile(r"\bCASE\b", re.I)
_END_RE = re.compile(r"\bEND\b", re.I)
#: A cast on a value (``::INTEGER``, ``::NUMERIC(10, 2)``, ``::TIMESTAMP WITH
#: TIME ZONE``, ``::app.status[]``).
_CAST_RE = re.compile(
    r"::\s*[\w.\"]+(?:\s*\([\d,\s]*\))?(?:\s+(?:WITH|WITHOUT)\s+TIME\s+ZONE)?(?:\s*\[\])*", re.I
)
#: What a part of a ``WHERE`` that holds only values is made of.
_CONSTANT_TOKEN_RE = re.compile(
    r"\$\d+|\?|-?\b\d+(?:\.\d+)?\b|'(?:[^']|'')*'|\b(?:true|false|null|is|not|in|between|and)\b"
    r"|[=<>!(),]",
    re.I,
)
#: In a SQL statement's filters: its ``WHERE`` tests something that is not a
#: column (``lower(t.a) = $1``, ``$1 = t.fk``, ``EXISTS (...)``), or a set
#: operation (``UNION``) makes it more than one select. A site that says
#: exactly which columns it tests never agrees with such a statement.
UNREAD_FILTER = "?"
_CONDITION_RE = re.compile(
    rf"({_NAME}(?:\s*\.\s*{_NAME}){{0,2}})\s*"
    r"(?:->>?|#>>?|=|<>|!=|<=|>=|<<|>>|-\|-|&<|&>|<|>|~~\*?|!~~\*?|\bI?LIKE\b|\bIS\b"
    r"|\bIN\b|\bBETWEEN\b|\bNOT\b|@>|<@|&&|@@)",
    re.I,
)
_SET_RE = re.compile(r"\bSET\b(.*?)(?:\bWHERE\b|\bRETURNING\b|\bFROM\b|$)", re.I | re.S)
_SET_COLUMN_RE = re.compile(rf"(?:^|,)\s*({_NAME})\s*=")
_SYSTEM_SCHEMAS = frozenset({"pg_catalog", "information_schema"})
# Schemas owned by the platform (Supabase services, Postgres itself): app code does not
# issue these statements, so a site whose table is unknown must not claim them.
_PLATFORM_SCHEMAS = _SYSTEM_SCHEMAS | frozenset(
    {"storage", "auth", "realtime", "supabase_functions", "vault"}
)
_KEYWORDS = frozenset(
    {"and", "or", "not", "select", "case", "when", "then", "else", "end", "null", "true", "false"}
)
#: PostgreSQL's own functions that drivers and libraries call by themselves
#: (psycopg's connection setup runs ``SELECT set_config(...)``, migration and
#: lock libraries take advisory locks): a ``SELECT f(...)`` of one may come
#: from code outside the repo, so it is read as no statement.
_DRIVER_CALLS = frozenset(
    {
        "set_config", "current_setting", "version", "current_schema", "pg_backend_pid",
        "pg_is_in_recovery", "txid_current", "pg_advisory_lock", "pg_advisory_unlock",
        "pg_advisory_unlock_all", "pg_try_advisory_lock", "pg_advisory_xact_lock",
        "pg_try_advisory_xact_lock",
    }
)  # fmt: skip


def _unquote(name: str) -> str:
    name = name.strip()
    if name.startswith('"') and name.endswith('"') and len(name) >= 2:
        return name[1:-1].replace('""', '"').lower()
    if name.startswith("`") and name.endswith("`") and len(name) >= 2:
        return name[1:-1].replace("``", "`").lower()
    return name.lower()


def _split_qualified(text: str) -> tuple[str | None, str]:
    match = _QUALIFIED_RE.match(text.strip())
    if match is None:
        return None, _unquote(text)
    parts = [_unquote(p) for p in match.groups() if p]
    if len(parts) == 1:
        return None, parts[0]
    return parts[-2], parts[-1]


def _balanced(text: str, open_at: int) -> str | None:
    """The text inside the parenthesis at *open_at*; None when the text ends first."""
    depth = 0
    for i in range(open_at, len(text)):
        c = text[i]
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[open_at + 1 : i]
    return None


def _names_in(text: str | None) -> frozenset[str] | None:
    if text is None:
        return None  # cut short: the list may go on
    out = set()
    for part in _split_top(text):
        part = part.strip()
        if not part:
            continue
        first = re.match(_NAME, part)
        if first is not None:
            out.add(_unquote(first.group(0)))
    return frozenset(out)


def _split_top(text: str) -> list[str]:
    parts, depth, start = [], 0, 0
    for i, c in enumerate(text):
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif c == "," and depth == 0:
            parts.append(text[start:i])
            start = i + 1
    parts.append(text[start:])
    return parts


@dataclass(frozen=True)
class Columns:
    """Column (or argument) names as one side knows them.

    ``required`` always appear, ``optional`` may, and ``closed`` says nothing
    else can. A statement's own columns are closed with nothing optional.
    """

    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    closed: bool = True

    def agrees(self, statement: frozenset[str]) -> bool:
        """Whether a statement with exactly *statement* could come from here.

        Names compare in lower case: a statement's text folds unquoted names,
        and code spells a quoted one (``userId``) in its own case.
        """
        statement = frozenset(c.lower() for c in statement)
        required = frozenset(c.lower() for c in self.required)
        if not required <= statement:
            return False
        if not self.closed:
            return True
        return statement <= required | frozenset(c.lower() for c in self.optional)

    def as_json(self) -> dict[str, object]:
        return {
            "required": sorted(self.required),
            "optional": sorted(self.optional),
            "closed": self.closed,
        }

    @classmethod
    def from_json(cls, raw: object) -> Columns | None:
        if not isinstance(raw, dict):
            return None
        return cls(
            frozenset(str(c) for c in raw.get("required") or ()),
            frozenset(str(c) for c in raw.get("optional") or ()),
            bool(raw.get("closed", True)),
        )


@dataclass(frozen=True)
class Clauses:
    """What a PostgREST statement does beyond its verb, table and columns.

    Each field is None when a side does not say (a statement cut short, a
    builder the code passes on): only a clause both sides know is compared.
    ``star``: a select reads every column (``*``), so its column list is not
    spelled out; ``order``: the ``ORDER BY`` column names in order (a select);
    ``counted``: an exact row count rides along (``count="exact"``);
    ``upsert``: an insert carries ``ON CONFLICT``; ``returns``: a write sends
    its rows back (False: ``return=minimal``); ``derived``: a SQL select reads
    from a subquery (``FROM (SELECT ...) AS a``), not from its table directly;
    ``computed``: a SQL select's own column list holds a call or expression
    (``count(*)``, ``CASE ...``), False when it is plain column names;
    ``width``: how many items a SQL select's own column list has;
    ``inner``: a derived select's subquery column names (sorted).
    """

    star: bool | None = None
    order: tuple[str, ...] | None = None
    counted: bool | None = None
    upsert: bool | None = None
    returns: bool | None = None
    derived: bool | None = None
    computed: bool | None = None
    width: int | None = None
    inner: tuple[str, ...] | None = None

    def agrees(self, other: Clauses) -> bool:
        """Whether no clause known to both differs."""
        return all(
            mine is None or theirs is None or mine == theirs
            for mine, theirs in zip(astuple(self), astuple(other), strict=True)
        )

    def as_json(self) -> dict[str, object]:
        out = asdict(self)
        out["order"] = list(self.order) if self.order is not None else None
        out["inner"] = list(self.inner) if self.inner is not None else None
        for name in ("derived", "computed", "width", "inner"):
            if out[name] is None:
                del out[name]  # rows read before it existed stay as they were
        return out

    @classmethod
    def from_json(cls, raw: object) -> Clauses | None:
        if not isinstance(raw, dict):
            return None
        order = raw.get("order")
        return cls(
            star=_flag(raw.get("star")),
            order=tuple(str(c) for c in order) if isinstance(order, list) else None,
            counted=_flag(raw.get("counted")),
            upsert=_flag(raw.get("upsert")),
            returns=_flag(raw.get("returns")),
            derived=_flag(raw.get("derived")),
            computed=_flag(raw.get("computed")),
            width=raw.get("width") if type(raw.get("width")) is int else None,
            inner=tuple(str(c) for c in raw["inner"])
            if isinstance(raw.get("inner"), list)
            else None,
        )


def _flag(value: object) -> bool | None:
    return value if isinstance(value, bool) else None


@dataclass(frozen=True)
class StatementShape:
    """What one normalized statement does, as far as its text says.

    ``columns`` is what it writes (insert, update), reads (select) or passes
    (a call's named arguments); ``filters`` the columns its ``WHERE`` tests.
    None means the text does not say (cut short, or ``SELECT *``).
    ``clauses``: what a PostgREST statement says beyond those (unknown for SQL).
    """

    channel: str
    verb: str
    name: str
    schema: str | None = None
    columns: frozenset[str] | None = None
    filters: frozenset[str] | None = None
    clauses: Clauses = field(default_factory=Clauses)
    #: A select whose whole ``WHERE`` is ``$n = t.col`` (:func:`lazy_key`): ``col``.
    lazy_key: str | None = None
    #: A subquery-eager load (:func:`eager_join`): how it joins the rows it loads.
    eager: tuple[str, ...] | None = None
    #: A lazy load's trailing ``ORDER BY`` (:func:`lazy_order`), with
    #: :attr:`lazy_key` or :attr:`lazy_through`; empty when it has none.
    lazy_order: tuple[str, ...] = ()
    #: A many-to-many's lazy load (:func:`lazy_through`): ``(target,
    #: association table, its owner column, its target column)``.
    lazy_through: tuple[str, str, str, str] | None = None
    #: A select from one table whose whole ``WHERE`` is ``t.col = $n``
    #: (:func:`column_key`, Django's per-row load): ``col``.
    column_key: str | None = None
    #: A subquery-eager load (:attr:`eager`) whose subquery is a one-to-many's
    #: own lazy load (:func:`parent_load`): ``(table, col)`` of that load, the
    #: one that set it off.
    eager_parent: tuple[str, str] | None = None


def statement_shape(text: str | None) -> StatementShape | None:
    """The shape of a normalized statement, or None when it is none this reads.

    Reads ``pg_stat_statements`` text (values as ``$n``) and literal SQL alike:
    the statement's first verb and its first table, or the database function
    a bare ``SELECT f(...)`` or a PostgREST call runs. A ``WITH`` that is not
    PostgREST's, a ``SET`` or anything else is None.
    """
    if not text:
        return None
    text = " ".join(text.split())
    pgrst = _PGRST_RE.match(text)
    if pgrst is not None:
        inner = _balanced(text, pgrst.end() - 1)
        if inner is None:
            return _postgrest_shape(text[pgrst.end() :], text, complete=False)
        return _postgrest_shape(inner, text, complete=True)
    lead = _LEAD_RE.match(text)
    if lead is None or lead.group(1).lower() == "with":
        return None
    return _sql_shape(text.lstrip("( "), "sql", complete=text.count("(") == text.count(")"))


def _postgrest_shape(inner: str, outer: str, *, complete: bool) -> StatementShape | None:
    if "pgrst_call" in inner:
        call = next(
            (
                m
                for m in _PGRST_CALL_RE.finditer(inner)
                if _split_qualified(m.group(1))[0] not in _SYSTEM_SCHEMAS
            ),
            None,
        )
        if call is None:
            return None  # cut short before the function's name
        schema, name = _split_qualified(call.group(1))
        return StatementShape("postgrest", "call", name, schema, _call_arguments(inner))
    shape = _sql_shape(inner.strip(), "postgrest", complete=complete)
    if shape is None:
        return None
    return replace(shape, clauses=_postgrest_clauses(shape.verb, inner, outer, complete=complete))


#: PostgREST's own wrapper says whether it counted: a ``pgrst_source_count`` CTE
#: when it did (not a column of that name), a bare ``$n::bigint AS
#: total_result_set`` when it did not.
_COUNTED_RE = re.compile(r"\bpgrst_source_count\s+AS\s*\(", re.I)
_UNCOUNTED_RE = re.compile(r"\$\d+::bigint\s+AS\s+total_result_set\b", re.I)
_ORDER_RE = re.compile(r"\bORDER\s+BY\b", re.I)
_ORDER_END_RE = re.compile(r"\b(?:LIMIT|OFFSET|FOR\s+UPDATE)\b", re.I)
_ORDER_ITEM_RE = re.compile(
    rf"^({_NAME}(?:\s*\.\s*{_NAME}){{0,2}})(?:\s+(?:ASC|DESC))?(?:\s+NULLS\s+(?:FIRST|LAST))?$",
    re.I,
)
_RETURNING_RE = re.compile(r"\bRETURNING\s+((?:\$\d+|\?|1)\s*$)?", re.I)
_CONFLICT_RE = re.compile(r"\bON\s+CONFLICT\b", re.I)


def _postgrest_clauses(verb: str, inner: str, outer: str, *, complete: bool) -> Clauses:
    """The clauses a PostgREST statement's text says (*inner*: its ``pgrst_source``
    body; *outer*: the whole text; *complete*: the body is not cut short)."""
    if verb == "select":
        counted = (
            False if _UNCOUNTED_RE.search(outer) else True if _COUNTED_RE.search(outer) else None
        )
        return Clauses(star=_star(inner), order=_order(inner, complete=complete), counted=counted)
    returning = _RETURNING_RE.search(inner)
    # PostgREST writes ``RETURNING 1`` (``$n`` or ``?`` masked) for return=minimal;
    # a body cut short may stop inside the list, so only a whole one says rows.
    returns = None
    if returning is not None and returning.group(1) is not None:
        returns = False
    elif returning is not None and complete:
        returns = True
    if verb == "insert":
        # One way only: PostgREST leaves ``ON CONFLICT`` out of an upsert on a
        # table with no key to conflict on, so its absence proves nothing.
        upsert = True if _CONFLICT_RE.search(inner) else None
        return Clauses(upsert=upsert, returns=returns)
    return Clauses(returns=returns)


def _star(inner: str) -> bool | None:
    """Whether the select's own list reads every column (``"t".*``); None when
    the text is cut short before its ``FROM``."""
    source = _top_level(_FROM_RE, inner)
    head = re.match(r"\s*SELECT\s+", inner, re.I)
    if source is None or head is None or source.group(1) is None:
        return None
    table = _split_qualified(source.group(1))[1]
    # Only the table's own ``*``: an embedded resource's ``"t_b_1".*`` is not it.
    return any(
        item.strip() == "*"
        or (item.strip().endswith(".*") and _split_qualified(item.strip()[:-2])[1] == table)
        for item in _split_top(inner[head.end() : source.start()])
    )


def _order(inner: str, *, complete: bool) -> tuple[str, ...] | None:
    """The column names of the select's own ``ORDER BY``, () when it has none,
    None when the text does not say (cut short, or an expression)."""
    found = _top_level(_ORDER_RE, inner)
    if found is None:
        return () if complete else None
    end = _top_level(_ORDER_END_RE, inner, found.end())
    if end is None and not complete:
        return None  # the list may go on
    items = [
        _ORDER_ITEM_RE.match(item.strip())
        for item in _split_top(inner[found.end() : end.start() if end else len(inner)])
    ]
    if not all(items):
        return None  # an expression (``data->>$1``): not a column the code names
    return tuple(_split_qualified(m.group(1))[1] for m in items if m) or None


def _top_level(pattern: re.Pattern[str], text: str, start: int = 0) -> re.Match[str] | None:
    """The first match of *pattern* in *text* from *start* outside any parenthesis."""
    return next((m for m in pattern.finditer(text, start) if _depth(text, m.start()) == 0), None)


def _call_arguments(inner: str) -> frozenset[str] | None:
    record = _RECORD_RE.search(inner)
    if record is not None:
        return _names_in(_balanced(inner, record.end() - 1))
    named = _NAMED_ARG_RE.findall(inner)
    if named:
        return frozenset(_unquote(n) for n in named)
    # ``"s"."f"()`` with no payload: a call with no arguments.
    call = _PGRST_CALL_RE.search(inner)
    if call is not None and inner[call.end() :].lstrip().startswith(")"):
        return frozenset()
    return None


def _sql_shape(text: str, channel: str, *, complete: bool) -> StatementShape | None:
    """The shape of one statement; a text cut short (*complete* False) says
    nothing about its filters, or about a column list it does not close."""
    filters = _filters(text, channel) if complete else None
    insert = _INSERT_RE.match(text)
    if insert is not None:
        schema, name = _split_qualified(insert.group(1))
        columns = _names_in(_balanced(text, insert.end() - 1)) if insert.group(2) else None
        return StatementShape(channel, "insert", name, schema, columns)
    update = _UPDATE_RE.match(text)
    if update is not None:
        schema, name = _split_qualified(update.group(1))
        columns = _set_columns(text, update.end() - 1) if complete else None
        return StatementShape(channel, "update", name, schema, columns, filters)
    delete = _DELETE_RE.match(text)
    if delete is not None:
        schema, name = _split_qualified(delete.group(1))
        return StatementShape(channel, "delete", name, schema, None, filters)
    if not re.match(r"\s*SELECT\b", text, re.I):
        return None
    return _select_shape(text, channel, filters)


def _set_columns(text: str, at: int) -> frozenset[str] | None:
    set_clause = _SET_RE.search(text, at)
    if set_clause is None:
        return None
    return frozenset(_unquote(c) for c in _SET_COLUMN_RE.findall(set_clause.group(1))) or None


def _call_shape(channel: str, name: str, schema: str | None) -> StatementShape | None:
    """A statement that calls *name*; None for one drivers call by themselves."""
    if schema is None and name.lower() in _DRIVER_CALLS:
        return None
    return StatementShape(channel, "call", name, schema)


def _select_shape(text: str, channel: str, filters: frozenset[str] | None) -> StatementShape | None:
    """A ``SELECT``: the table its own ``FROM`` names, or the function it calls."""
    source = next((m for m in _FROM_RE.finditer(text) if _depth(text, m.start()) == 0), None)
    if source is None:
        call = _SELECT_CALL_RE.match(text)
        schema, name = _split_qualified(call.group(1)) if call else (None, "")
        if call is None or schema in _SYSTEM_SCHEMAS or name in _KEYWORDS:
            return None
        return _call_shape(channel, name, schema)
    if source.group(1) is None:
        return _derived_shape(text, source, channel, filters)
    schema, name = _split_qualified(source.group(1))
    if source.group(2):
        # ``FROM f(...)``: the statement reads what a function returns.
        return _call_shape(channel, name, schema)
    columns = _selected(text, source.start())
    clauses = Clauses()
    if channel == "sql":
        clauses = _form(text, source.start(), columns, derived=False)
    if channel != "sql":
        return StatementShape(channel, "select", name, schema, columns, filters, clauses)
    order, key, through, key_column = _lazy_reads(text)
    return StatementShape(
        channel, "select", name, schema, columns, filters, clauses, key,
        lazy_order=order or (), lazy_through=through, column_key=key_column,
    )  # fmt: skip


def _lazy_reads(
    text: str,
) -> tuple[tuple[str, ...] | None, str | None, tuple[str, str, str, str] | None, str | None]:
    """What a SQL select says as a lazy load: its ``ORDER BY``, and only when
    it ends with one its key, its many-to-many join and its column-first key."""
    order = lazy_order(text)
    if order is None:
        return None, None, None, None
    return order, lazy_key(text), lazy_through(text), column_key(text)


def select_list(text: str) -> str | None:
    """The column list of a ``SELECT``'s own (top-level) ``FROM``, as written; None when none."""
    text = " ".join(text.split())
    source = next((m for m in _FROM_RE.finditer(text) if _depth(text, m.start()) == 0), None)
    head = re.match(r"\s*\(*\s*SELECT\s", text, re.I)
    return text[head.end() : source.start()] if source is not None and head is not None else None


def _form(text: str, from_at: int, columns: frozenset[str] | None, derived: bool) -> Clauses:
    """What a SQL select's own column list says beyond its names: how many
    items (``width``), whether one is a call or expression (``computed``, False
    when every item is a column name), whether one is ``*`` (``star``). None
    where the text does not say (``DISTINCT ON``)."""
    head = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?", text, re.I)
    if head is None or re.match(r"\s*SELECT\s+DISTINCT\s+ON\b", text, re.I):
        return Clauses(derived=derived)
    items = [i.strip() for i in _split_top(text[head.end() : from_at])]
    if not all(items):
        return Clauses(derived=derived)
    return _items_form(items, columns, derived)


def _items_form(items: list[str], columns: frozenset[str] | None, derived: bool) -> Clauses:
    """The form of a column list read into its items (see :func:`_form`)."""
    star = any(i == "*" or i.endswith(".*") for i in items)
    computed: bool | None = False if columns is not None else None
    if not star and columns is None and any("(" in i for i in items):
        computed = True
    return Clauses(
        star=star,
        derived=derived,
        computed=None if star else computed,
        width=None if star else len(items),
    )


def _derived_shape(
    text: str, source: re.Match[str], channel: str, outer: frozenset[str] | None
) -> StatementShape | None:
    """``SELECT ... FROM (SELECT ... FROM t ...) AS a``: a select on ``t``, read
    through the subquery, with the outer column list. With no ``WHERE`` of its
    own (*outer* empty) its filters are the subquery's; else they are unread.
    An ORM writes this for a count (``SELECT count(*) FROM (...)``) and for a
    query over a subquery. PostgREST's own wrapper is read elsewhere."""
    if channel != "sql":
        return None
    inner = _balanced(text, source.end() - 1)
    if inner is None or not re.match(r"\s*\(*\s*SELECT\s", inner, re.I):
        return None
    shape = _sql_shape(inner.lstrip("( "), channel, complete=True)
    if shape is None or shape.verb != "select":
        return None
    form = _form(text, source.start(), _selected(text, source.start()), derived=True)
    inner_columns = tuple(sorted(shape.columns)) if shape.columns is not None else None
    tail = text[source.end() + len(inner) + 1 :]
    eager = eager_join(tail) if outer == frozenset() else None
    return StatementShape(
        channel,
        "select",
        shape.name,
        shape.schema,
        _selected(text, source.start()),
        shape.filters if outer == frozenset() else None,
        replace(form, inner=inner_columns),
        eager=eager,
        eager_parent=parent_load(inner) if eager is not None else None,
    )


def parent_load(inner: str) -> tuple[str, str] | None:
    """``(table, col)`` when a subquery-eager load's subquery *inner* is a
    one-to-many's own lazy load (:data:`_PARENT_LOAD_RE`), lower case; None for
    any other subquery (a query the code builds, a many-to-many's load).
    Ceiling: a parent that is a many-to-many's lazy load is not read."""
    text = " ".join(inner.split()).strip("( ")
    found = _PARENT_LOAD_RE.search(text)
    if found is None or _depth(text, found.start()) != 0 or not text.lower().startswith("select "):
        return None
    table, owner, column = (_unquote(g).lower() for g in found.groups())
    return (table, column) if owner == table else None


def _depth(text: str, at: int) -> int:
    """How many parentheses are open at *at*."""
    return text.count("(", 0, at) - text.count(")", 0, at)


def _selected(text: str, from_at: int) -> frozenset[str] | None:
    head = re.match(r"\s*SELECT\s+(?:DISTINCT\s+)?", text, re.I)
    if head is None:
        return None
    out = set()
    for item in _split_top(text[head.end() : from_at]):
        item = item.strip()
        if not item or "*" in item or "(" in item:
            return None
        parts = [_unquote(p) for p in re.findall(_NAME, item.split(" AS ")[0])]
        if not parts:
            return None
        out.add(parts[-1])
    return frozenset(out) or None


def _filters(text: str, channel: str = "sql") -> frozenset[str] | None:
    """The columns the statement's own ``WHERE`` tests (outside any parenthesis,
    up to its own ``ORDER BY`` / ``LIMIT`` / ...): each part's leading column,
    never a subquery's or a ``CASE``'s. For SQL, :data:`UNREAD_FILTER` joins
    them when a part starts with something else or a set operation makes the
    statement more than this one select; a ``WHERE`` with a constant part (an
    ORM folded ``and_(x, false())`` to ``false``) says nothing (None)."""
    where = _top_level(_WHERE_RE, text)
    clause = ""
    if where is not None:
        end = _top_level(_WHERE_END_RE, text, where.end())
        clause = _without_subqueries(text[where.end() : end.start() if end else len(text)])
    names: set[str] = set()
    unread, folded = _where_parts(clause, names) if clause.strip() else (False, False)
    if channel != "sql":
        return frozenset(names)
    if folded:
        return None
    if unread or _set_operation(text):
        names.add(UNREAD_FILTER)
    return frozenset(names)


def _set_operation(text: str) -> bool:
    """A ``UNION`` / ``INTERSECT`` / ``EXCEPT`` outside any subquery (a statement
    read from ``(SELECT ...) UNION (...)`` has its first parenthesis dropped)."""
    return any(_depth(text, m.start()) <= 0 for m in _SET_OP_RE.finditer(text))


def _without_subqueries(clause: str) -> str:
    """*clause* with each ``(SELECT ...)`` in it read as one value: its own
    conditions are the subquery's, not the statement's."""
    while (found := _SUBQUERY_RE.search(clause)) is not None:
        inner = _balanced(clause, found.start())
        if inner is None:
            return clause[: found.start()] + "$0"  # cut short inside it
        clause = clause[: found.start()] + "$0" + clause[found.start() + len(inner) + 2 :]
    return clause


def _where_parts(clause: str, names: set[str]) -> tuple[bool, bool]:
    """Add each part's leading column to *names*; whether a part starts with
    something else (unread), and whether one is a constant (folded): SQLAlchemy
    writes ``false`` or ``$1 != $2`` where it folded conditions the code names
    (``and_(x, false())``, an empty ``in_()``), so the columns it shows are not
    all the code's."""
    unread = folded = False
    bound = False  # the next part is a ``BETWEEN``'s second bound
    for raw in _bool_parts(clause):
        part = _NOT_RE.sub("", raw.strip())
        between, bound = bound, _BETWEEN_RE.search(part) is not None
        inner = _balanced(part, 0) if part.startswith("(") else None
        if inner is not None and len(inner) + 2 == len(part):
            inner_unread, inner_folded = _where_parts(inner, names)
            unread, folded = unread or inner_unread, folded or inner_folded
            continue
        if _constant(part):
            folded = folded or not between
            continue
        unread = not _read_part(part, names) or unread
    return unread, folded


def _read_part(part: str, names: set[str]) -> bool:
    """Add the column *part* starts with to *names*; False when it starts with
    something else."""
    match = _CONDITION_RE.match(part)
    name = _column(match.group(1)) if match else None
    if name is not None:
        names.add(name)
    return name is not None


def _column(written: str) -> str | None:
    """The column a condition's leading name spells; None for a bare keyword
    (``CASE``, ``NOT``), never for a quoted or qualified one (``t."end"``)."""
    name = _split_qualified(written)[1]
    bare = '"' not in written and "`" not in written and "." not in written
    return None if bare and name in _KEYWORDS else name


def _constant(part: str) -> bool:
    """Whether a ``WHERE`` part holds only values: parameters with their casts,
    literals, operators (``$1 != $2`` for an empty ``IN``, a ``BETWEEN``'s
    second bound)."""
    rest = _CAST_RE.sub(" ", part)
    return not _CONSTANT_TOKEN_RE.sub(" ", rest).strip()


def _bool_parts(clause: str) -> list[str]:
    """*clause* split at its own ``AND`` / ``OR`` (not inside a parenthesis or
    a ``CASE ... END``)."""
    parts, start = [], 0
    for match in _BOOL_RE.finditer(clause):
        head = clause[: match.start()]
        open_cases = len(_CASE_RE.findall(head)) - len(_END_RE.findall(head))
        if _depth(clause, match.start()) == 0 and open_cases <= 0:
            parts.append(clause[start : match.start()])
            start = match.end()
    parts.append(clause[start:])
    return parts


#: The ``ORDER BY`` a relationship's ``order_by=`` adds to its lazy load, last
#: in the statement: qualified columns, each optionally ``ASC`` / ``DESC``.
_LAZY_ORDER_RE = re.compile(
    rf"\s+ORDER\s+BY\s+((?:{_NAME}\s*\.\s*{_NAME}(?:\s+(?:ASC|DESC))?\s*,\s*)*"
    rf"{_NAME}\s*\.\s*{_NAME}(?:\s+(?:ASC|DESC))?)\s*$",
    re.I,
)
_ORDER_BY_RE = re.compile(r"\bORDER\s+BY\b", re.I)

#: A parameter, written first, as a lazy load's ``WHERE`` compares it.
_PARAM = r"(?:\$\d+|\?)(?:::\w+(?:\s*\([\d\s,]*\))?)?\s*=\s*"

#: A one-to-many's own lazy load as a subquery-eager load wraps it: one table,
#: its whole ``WHERE`` the parameter first (``FROM t WHERE $1 = t.col``), as
#: only SQLAlchemy's lazy loader writes it (a query the code builds compares
#: the column first).
_PARENT_LOAD_RE = re.compile(
    rf"\bFROM\s+({_NAME})\s+WHERE\s+{_PARAM}({_NAME})\s*\.\s*({_NAME})\s*$", re.I
)

#: The whole ``WHERE`` of a lazy load SQLAlchemy writes for a one-to-many
#: relationship: one parameter, first, equal to one column, and nothing after
#: but its ``order_by=`` (``WHERE $1::INTEGER = versions.project_id``).
_LAZY_KEY_RE = re.compile(
    rf"\bWHERE\s+{_PARAM}({_NAME}(?:\s*\.\s*{_NAME}){{0,2}})\s*$",
    re.I,
)

#: A select from one table (no join, no alias) whose whole ``WHERE`` is one
#: column, written first, equal to one parameter, with nothing after but an
#: ``ORDER BY``: a reverse foreign key's per-row load as Django writes it
#: (``FROM "pings" WHERE "pings"."owner_id" = $1``).
_COLUMN_KEY_RE = re.compile(
    rf"\bFROM\s+{_NAME}\s+WHERE\s+({_NAME}(?:\s*\.\s*{_NAME}){{0,2}})\s*=\s*"
    r"(?:\$\d+|\?)(?:::\w+(?:\s*\([\d\s,]*\))?)?\s*$",
    re.I,
)

#: The whole ``WHERE`` of a many-to-many's lazy load (SQLAlchemy 1.4 and 2.0):
#: ``WHERE $1 = s.owner_col AND t.key = s.target_col``.
_LAZY_THROUGH_RE = re.compile(
    rf"\bWHERE\s+{_PARAM}({_NAME})\s*\.\s*({_NAME})\s+AND\s+"
    rf"({_NAME})\s*\.\s*({_NAME})\s*=\s*({_NAME})\s*\.\s*({_NAME})\s*$",
    re.I,
)
#: A lazy load's ``FROM`` when its target joins its own joined loads (aliased).
_JOINED_LOAD_RE = re.compile(
    rf"\s+LEFT\s+OUTER\s+JOIN\s+{_NAME}\s+AS\s+({_NAME})\s+ON\s+"
    rf"{_NAME}\s*\.\s*{_NAME}\s*=\s*{_NAME}\s*\.\s*{_NAME}",
    re.I,
)


def lazy_order(text: str) -> tuple[str, ...] | None:
    """The ``ORDER BY`` a statement ends with, as a relationship's ``order_by=``
    writes it on its lazy load: each item ``table.column``, `` desc`` when
    descending (``ASC`` is the default, so it is dropped), lower case. Empty
    when the statement has no ``ORDER BY`` of its own; None when it has one in
    any other form (an expression, ``NULLS LAST``, a ``LIMIT`` after it)."""
    text = " ".join(text.split())
    found = _LAZY_ORDER_RE.search(text)
    if found is None or _depth(text, found.start()) != 0:
        tops = [m for m in _ORDER_BY_RE.finditer(text) if _depth(text, m.start()) == 0]
        return None if tops else ()
    items = []
    for item in found.group(1).split(","):
        words = item.split()
        column = ".".join(_unquote(p.strip()) for p in words[0].split("."))
        descending = len(words) > 1 and words[1].lower() == "desc"
        items.append(f"{column}{' desc' if descending else ''}".lower())
    return tuple(items)


def _without_order(text: str) -> str:
    """*text* without the trailing ``ORDER BY`` :func:`lazy_order` reads."""
    text = " ".join(text.split())
    found = _LAZY_ORDER_RE.search(text)
    return text[: found.start()] if found is not None else text


def lazy_key(text: str) -> str | None:
    """The column a statement's whole ``WHERE`` compares one parameter (written
    first) with, as a lazy load writes it (an ``order_by=``'s ``ORDER BY`` may
    follow); None for any other ``WHERE``."""
    found = _LAZY_KEY_RE.search(_without_order(text))
    return _split_qualified(found.group(1))[1] if found else None


def column_key(text: str) -> str | None:
    """The column a select from one table compares with one parameter as its
    whole ``WHERE`` (column first, as Django writes a reverse foreign key's
    per-row load; an ``ORDER BY`` may follow); None for any other text."""
    text = _without_order(text)
    found = _COLUMN_KEY_RE.search(text)
    if found is None or _depth(text, found.start()) != 0:
        return None
    return _split_qualified(found.group(1))[1]


def lazy_through(text: str) -> tuple[str, str, str, str] | None:
    """A many-to-many's lazy load, as SQLAlchemy (1.4 and 2.0) writes it:
    ``FROM t, s WHERE $1 = s.owner_col AND t.key = s.target_col``, the two
    tables either way round, the target followed by its joined loads
    (``LEFT OUTER JOIN x AS x_1 ON ...``), an ``order_by=``'s ``ORDER BY`` last.
    ``(t, s, owner_col, target_col)`` in lower case; None for anything else.
    The parameter written first is the loader's: a query the code builds
    compares a column with a value (``s.owner_col = $1``)."""
    text = _without_order(text)
    where = _LAZY_THROUGH_RE.search(text)
    source = next((m for m in _FROM_RE.finditer(text) if _depth(text, m.start()) == 0), None)
    if where is None or not _table_source(source):
        return None
    assert source is not None
    through, owner_col, table, _key, through_again, target_col = (
        _unquote(g).lower() for g in where.groups()
    )
    if through_again != through or table == through:
        return None
    items = [_from_item(i) for i in _split_top(text[source.start(1) : where.start()])]
    # The association table is never aliased nor joined: only the target's
    # joined loads ride along.
    if None in items or sorted(i[0] for i in items if i) != sorted((through, table)):
        return None
    if (through, True) in items:
        return None
    return (table, through, owner_col, target_col)


def _table_source(source: re.Match[str] | None) -> bool:
    """Whether a top-level ``FROM`` match names a table (not a subquery or a function)."""
    return source is not None and source.group(1) is not None and not source.group(2)


def _from_item(item: str) -> tuple[str, bool] | None:
    """One ``FROM`` list item as a lazy load writes it: a table, then only
    its joined loads (``LEFT OUTER JOIN x AS x_1 ON ...``); ``(table, joins
    follow)``, None for anything else (an alias, another join)."""
    item = item.strip()
    head = re.match(rf"({_NAME})", item)
    if head is None:
        return None
    rest = item[head.end() :]
    while (joined := _JOINED_LOAD_RE.match(rest)) is not None:
        rest = rest[joined.end() :]
    if rest.strip():
        return None
    return (_unquote(head.group(1)).lower(), head.end() != len(item))


#: One join of a subquery-eager load's outer ``FROM``: ``[LEFT OUTER] JOIN t
#: [AS a] ON x.c = y.d``, each side one qualified column.
_EAGER_JOIN_RE = re.compile(
    rf"\s*(LEFT\s+OUTER\s+JOIN|JOIN)\s+({_NAME})(?:\s+AS\s+({_NAME}))?\s+ON\s+"
    rf"({_NAME})\s*\.\s*({_NAME})\s*=\s*({_NAME})\s*\.\s*({_NAME})",
    re.I,
)
_EAGER_HEAD_RE = re.compile(r"\s*AS\s+(anon_\d+)\b", re.I)
_EAGER_REST_RE = re.compile(r"\s*(?:ORDER\s+BY\b.*)?$", re.I | re.S)


def eager_join(tail: str) -> tuple[str, ...] | None:
    """How a subquery-eager load joins the rows it loads, from the text after
    its ``FROM (SELECT ...)``; None for anything else. SQLAlchemy (1.4 and 2.0)
    writes ``AS anon_1``, then joins down to the target, which is the one
    table it does not alias, then the target's joined loads (aliased), then
    an optional ``ORDER BY``:

    * one-to-many: ``JOIN t ON anon_1.o_id = t.fk``: ``("key", t, fk)``;
    * many-to-many: ``JOIN s AS s_1 ON anon_1.o_id = s_1.o_col JOIN t ON
      t.id = s_1.t_col``: ``("through", t, s, o_col, t_col)``.

    A many-to-one (``JOIN t ON t.id = anon_1.o_t_id``) and any other shape
    read None."""
    head = _EAGER_HEAD_RE.match(tail)
    joins = _eager_joins(tail, head.end()) if head is not None else None
    plain = [i for i, j in enumerate(joins or []) if j[2] is None]
    if head is None or not joins or len(plain) != 1:
        return None
    i = plain[0]
    if any(j[0] != "join" for j in joins[: i + 1]):
        return None
    _, table, _, left, _, right, right_col = joins[i]
    # The owner's key: the subquery's column, or the hop before the target.
    owner = (head.group(1).lower(), *(j[2] for j in joins[:i]))
    if right == table and left in owner:
        return ("key", table, right_col)
    previous = joins[i - 1] if i > 0 else None
    if (
        left == table
        and previous is not None
        and right == previous[2] == previous[5] != previous[3]
    ):
        # ``JOIN s AS s_1 ON <owner key> = s_1.o_col JOIN t ON t.id = s_1.t_col``
        return ("through", table, previous[1], previous[6], right_col)
    return None


def _eager_joins(tail: str, at: int) -> list[list[str | None]] | None:
    """The joins from *at* on (kind, table, alias, then each side's qualifier and
    column), when nothing but an ``ORDER BY`` follows them; None otherwise."""
    joins = []
    while (found := _EAGER_JOIN_RE.match(tail, at)) is not None:
        joins.append([_unquote(g) if g else None for g in found.groups()])
        at = found.end()
    return joins if _EAGER_REST_RE.match(tail, at) is not None else None


#: A statement that carries a set: a row list (PostgREST's ``json_to_recordset``,
#: ``jsonb_to_recordset``, ``json_array_elements``, ``unnest``), an ``= ANY ($1)``
#: or ``IN (...)`` filter, a range or inequality on a parameter (``id > $1``: a
#: keyset page), or a ``VALUES`` list of more than one row. Matching too much
#: only silences a step; matching too little would call a chunked loop an N+1.
_BATCHED_RE = re.compile(
    r"\bjsonb?_to_recordset\s*\(|\bjsonb?_array_elements\s*\(|\bunnest\s*\("
    r"|=\s*ANY\s*\(|\bIN\s*\(|(?<![-#])(?:<>|!=|<=|>=|<|>)\s*\$\d"
    r"|\bVALUES\b.*\)\s*,\s*\(",
    re.I | re.S,
)


def batched_statement(text: str | None) -> bool | None:
    """Whether one call of the statement can carry many items (a row list, an
    ``IN`` or ``= ANY`` filter, a multi-row ``VALUES``), from its whole masked
    text; None without text. A statement that only ever names one item is the
    shape an N+1 loop sends; one that can name many is already batched (or
    chunked), so a loop around it is never read as N+1."""
    if not text:
        return None
    return _BATCHED_RE.search(text) is not None


@dataclass(frozen=True)
class SiteRelationship:
    """The ORM relationship whose own load a site with no function stands for.

    ``key`` names it as the join's issuer: ``<owner's file>::<Owner>::<attr>``.
    ``reads`` are the code lines that read the attribute (``(file, line)``),
    ``read_from`` the functions holding them once
    :func:`~repowise.core.workspace.statement_sites.attach_functions` ran;
    each None when the reader could not tell (the attribute's name is not the
    relationship's alone). Context, never the issuer: a template or a
    serializer may read it too.
    """

    key: str
    reads: tuple[tuple[str, int], ...] | None = None
    read_from: tuple[str, ...] | None = None
    #: The filter column of its own load (``WHERE $1 = target.fk``); None when
    #: the reader could not tell (then it is never named).
    key_filter: Columns | None = None
    #: The target's columns that load (at least these).
    loads: frozenset[str] = frozenset()
    #: A many-to-many join the reader read: the association table, its column
    #: holding the owner's key, its column holding the target's
    #: (``WHERE $1 = s.owner_col AND t.id = s.target_col``).
    through: tuple[str, str, str] | None = None
    #: A many-to-one the reader read: its loads go by the target's own key
    #: (``WHERE t.id = $1``), the text of the target's refresh.
    to_one: bool = False
    #: The ``ORDER BY`` its ``order_by=`` adds to its lazy load, as
    #: :func:`lazy_order` reads a statement's; empty with none, None when the
    #: reader could not read it (then its lazy load is never named).
    order: tuple[str, ...] | None = ()
    #: Its statements are its loads on access (``lazy="select"``, no
    #: ``subqueryload`` option in production code names it): never a
    #: subquery-eager load that its parent's query sends.
    on_access: bool = False
    #: Its load writes the key filter column first (``WHERE t.fk = $1``, as
    #: Django does), read by :func:`column_key`; else parameter first
    #: (SQLAlchemy, :func:`lazy_key`).
    column_first: bool = False

    @property
    def name(self) -> str:
        """``Owner.attr``, as the code spells it."""
        owner, _, attr = self.key.rpartition("::")
        return f"{owner.rpartition('::')[2]}.{attr}"

    @property
    def known(self) -> bool:
        """Whether the reader read how its loads filter (one of its three joins)."""
        return self.key_filter is not None or self.through is not None or self.to_one

    def as_json(self) -> dict[str, object]:
        out: dict[str, object] = {
            "key": self.key,
            "reads": [list(r) for r in self.reads] if self.reads is not None else None,
            "read_from": list(self.read_from) if self.read_from is not None else None,
            "key_filter": self.key_filter.as_json() if self.key_filter is not None else None,
            "loads": sorted(self.loads),
        }
        # Only when read: a row stored before these existed stays as it was.
        if self.through is not None:
            out["through"] = list(self.through)
        if self.to_one:
            out["to_one"] = True
        if self.order != ():
            out["order"] = list(self.order) if self.order is not None else None
        if self.on_access:
            out["on_access"] = True
        if self.column_first:
            out["column_first"] = True
        return out

    @classmethod
    def from_json(cls, raw: object) -> SiteRelationship | None:
        if not isinstance(raw, dict) or not isinstance(raw.get("key"), str):
            return None
        reads, read_from, through = raw.get("reads"), raw.get("read_from"), raw.get("through")
        order = raw.get("order", [])
        return cls(
            raw["key"],
            tuple((str(p), int(n)) for p, n in reads) if isinstance(reads, list) else None,
            tuple(str(f) for f in read_from) if isinstance(read_from, list) else None,
            Columns.from_json(raw.get("key_filter")),
            frozenset(str(c) for c in raw.get("loads") or ()),
            (str(through[0]), str(through[1]), str(through[2]))
            if isinstance(through, list) and len(through) == 3
            else None,
            raw.get("to_one") is True,
            tuple(str(c) for c in order) if isinstance(order, list) else None,
            raw.get("on_access") is True,
            raw.get("column_first") is True,
        )


@dataclass(frozen=True)
class StatementSite:
    """One place that issues a statement: a code site or a database schedule.

    ``name`` is the table or database function, lower case; None when the
    index could not read it (it is only known at run time). ``verb`` None:
    the site's call chain does not say. ``symbol_id`` is the function holding
    the site (None at module level, or for a schedule). ``via`` says how the
    name was read: ``literal``, ``constant``, ``wrapper`` (a helper's caller
    passed it), ``data`` (a loop over a constant table), ``model`` (an ORM
    model), ``call`` (an ORM call whose table and verb are read, and whose columns
    and filter are not), ``passed`` (an ORM model a caller hands the function holding the
    site), ``lazy`` (a relationship's own load, no function), ``open`` (a
    SQLAlchemy query built here whose send the index could not follow), ``sql``
    (literal SQL) or ``schedule``.
    """

    file_path: str
    line: int
    channel: str
    target: str
    name: str | None
    verb: str | None
    via: str
    symbol_id: str | None = None
    schema: str | None = None
    columns: Columns | None = None
    filters: Columns | None = None
    #: What the builder chain says beyond verb and columns (PostgREST only);
    #: None: nothing read.
    clauses: Clauses | None = None
    #: The relationship whose own load this site is (``via="lazy"`` only).
    relationship: SiteRelationship | None = None

    @property
    def scheduled(self) -> bool:
        return self.via == "schedule"


@dataclass(frozen=True)
class StatementMatch:
    """What the join found for one statement (see the module docstring)."""

    issuer: str | None
    symbol_id: str | None = None
    #: Every matching site, for a caller that wants to show them.
    sites: tuple[StatementSite, ...] = field(default_factory=tuple)

    @property
    def reason(self) -> str | None:
        """Why no function was named, as a skip or unlinked reason."""
        if self.issuer == "function":
            return None
        if self.issuer is None:
            return "no_statement_site"
        return "ambiguous_statement" if self.issuer == "ambiguous" else self.issuer


def _target(verb: str) -> str:
    return "rpc" if verb == "call" else "table"


def _agrees(site: StatementSite, shape: StatementShape) -> bool:
    channel = "sql" if site.scheduled else site.channel
    if channel != shape.channel or site.target != _target(shape.verb):
        return False
    if site.verb is not None and site.verb != shape.verb:
        return False
    if site.name is None:
        # A table only known at run time can't be the platform's own relation,
        # unless the site names that platform schema itself.
        if shape.schema in _PLATFORM_SCHEMAS and site.schema != shape.schema:
            return False
    elif not _same_relation(site, shape):
        return False
    if shape.channel == "sql" and not _same_form(site.clauses, shape.clauses):
        return False
    return _fits(site.columns, shape.columns) and _fits(site.filters, shape.filters)


def _same_form(site: Clauses | None, shape: Clauses) -> bool:
    """Two SQL selects whose column lists differ in form (through a subquery or
    not, a call or plain columns, how many items, ``*`` or not) never agree,
    when both sides say."""
    if site is None:
        return True
    return all(
        mine is None or theirs is None or mine == theirs
        for mine, theirs in (
            (site.derived, shape.derived),
            (site.computed, shape.computed),
            (site.width, shape.width),
            (site.star, shape.star),
            (site.inner, shape.inner),
        )
    )


def _same_relation(site: StatementSite, shape: StatementShape) -> bool:
    """The same table or function, in the same schema as far as both say."""
    if site.name != shape.name:
        return False
    if site.schema == "?":
        return True  # a schema only known at run time
    if site.schema is None:
        return shape.schema in (None, "public")
    return shape.schema is None or site.schema == shape.schema


def _fits(known: Columns | None, statement: frozenset[str] | None) -> bool:
    return known is None or statement is None or known.agrees(statement)


def match_statement(shape: StatementShape | None, sites: Sequence[StatementSite]) -> StatementMatch:
    """Join one statement to the sites that may issue it (never a guess)."""
    if shape is None:
        return StatementMatch(None)
    found = tuple(s for s in sites if _agrees(s, shape))
    eager = _eager_relationship(sites, shape, found) or _through_relationship(sites, shape)
    if eager is not None:
        return StatementMatch("relationship", eager[0], eager[1])
    code = [s for s in found if not s.scheduled]
    loaded_by = _one_relationship(found, shape)
    if loaded_by is not None:
        return StatementMatch("relationship", loaded_by, found)
    if not code:
        # Only a schedule whose job names this table or function says it runs it.
        named = any(s.name is not None for s in found)
        return StatementMatch("database_schedule" if named else None, sites=found)
    issuer = _one_function(found)
    if issuer is not None and _says_derived(found, shape):
        return StatementMatch("function", issuer, found)
    # Several functions, or one whose table is only known at run time (alone
    # too): it may be the issuer. Drop the sites whose clauses contradict the
    # statement's; only when what is left names one function, and every site
    # left says what it reads or writes (not a site that agrees only because
    # it says nothing), does it count.
    narrowed = tuple(s for s in found if s.clauses is None or s.clauses.agrees(shape.clauses))
    issuer = _one_function(narrowed)
    if (
        issuer is not None
        and all(_vouches(s, shape) for s in narrowed)
        and _says_derived(narrowed, shape)
    ):
        return StatementMatch("function", issuer, narrowed)
    return StatementMatch("ambiguous", sites=found)


def _one_relationship(found: Sequence[StatementSite], shape: StatementShape) -> str | None:
    """The key of the one relationship whose own load sends the statement: every
    candidate is a relationship's load, each knows its key filter, and exactly
    one relationship's filter and columns are the statement's (the others'
    filters say they load by another key). None otherwise: any other candidate
    (a function's site, an open builder, a model's refresh, a schedule) or a
    relationship whose load the reader could not read leaves the statement to
    the function rules, as it was."""
    if not found or shape.columns is None or (shape.lazy_key or shape.column_key) is None:
        return None
    keys = set()
    for site in found:
        rel = site.relationship
        if rel is None or not rel.known or not rel.loads:
            return None
        # A many-to-many or many-to-one load filters otherwise: never this text.
        if rel.key_filter is not None and _loads_it(rel, shape):
            if rel.order is None:
                return None  # an order_by the reader could not read may be this one
            if rel.order == shape.lazy_order:
                keys.add(rel.key)
    return next(iter(keys)) if len(keys) == 1 else None


def _loads_it(rel: SiteRelationship, shape: StatementShape) -> bool:
    """Whether *rel*'s own load says what *shape* says: its key filter (the whole
    ``WHERE``, written as its ORM writes it) and its target's columns. Its
    ``order_by=`` is compared apart."""
    assert rel.key_filter is not None and shape.columns is not None
    key = shape.column_key if rel.column_first else shape.lazy_key
    if key is None:
        return False
    return rel.key_filter.agrees(frozenset({key})) and rel.loads <= shape.columns


def _through_relationship(
    sites: Sequence[StatementSite], shape: StatementShape
) -> tuple[str, tuple[StatementSite, ...]] | None:
    """The one many-to-many whose own lazy load sends *shape*
    (:func:`lazy_through`), with its sites. The candidates are the
    relationship sites on the target: each must say how it joins (a load the
    reader could not read may be the one), and exactly one must go through
    the statement's association table and columns, with its ``order_by=``
    and its columns. Only an ORM query the code builds (``model``, ``open``)
    may also select either table: it compares a column with a value
    (``s.owner_col = $1``), never the parameter first. Any other select
    site that may name either table (literal SQL, a schedule's job, a name
    known only at run time) may spell any text, so it leaves the statement
    open. Code that names the association table itself or calls
    ``with_parent`` leaves its join unread at the reader
    (:mod:`repowise.core.workspace.orm_queries`)."""
    found = shape.lazy_through
    if found is None or shape.columns is None:
        return None
    table, through = found[0], found[1]
    if any(_spells_any(s, (table, through)) for s in sites):
        return None
    on_target = [s for s in sites if s.via == "lazy" and s.name == table]
    if any(_unread_load(s) for s in on_target):
        return None
    joined = [
        s for s in on_target if s.relationship and _goes_through(s.relationship, shape, found)
    ]
    # An order_by the reader could not read may be this one.
    if any(s.relationship and s.relationship.order is None for s in joined):
        return None
    return _one_named(
        [s for s in joined if s.relationship and s.relationship.order == shape.lazy_order]
    )


def _eager_relationship(
    sites: Sequence[StatementSite], shape: StatementShape, found: Sequence[StatementSite]
) -> tuple[str, tuple[StatementSite, ...]] | None:
    """The one relationship whose subquery-eager load sends *shape*
    (:func:`eager_join`), with its sites. Only SQLAlchemy's subquery loader
    writes that text, for a relationship onto the table it does not alias, so
    the candidates are the relationship sites on that table: each must say how
    it joins (a load the reader could not read may be the one), and exactly
    one join and its columns must be the statement's. *found*: the sites that
    agree with the statement as read; any code site among them (``select_from``
    a subquery, a literal string) may have built the text itself."""
    if shape.eager is None or shape.columns is None or any(s.via != "lazy" for s in found):
        return None
    on_target = [s for s in sites if s.via == "lazy" and s.name == shape.eager[1]]
    if any(_unread_load(s) for s in on_target):
        return None
    return _one_named(
        [s for s in on_target if s.relationship and _eager_loads_it(s.relationship, shape)]
    )


def _one_named(matched: list[StatementSite]) -> tuple[str, tuple[StatementSite, ...]] | None:
    """The one relationship *matched* names, with its sites; None for none or several."""
    keys = {s.relationship.key for s in matched if s.relationship}
    return (next(iter(keys)), tuple(matched)) if len(keys) == 1 else None


#: Sites whose text an ORM writes: a relationship's load, a query the code builds.
_ORM_VIA = frozenset({"lazy", "model", "open", "passed", "call"})


def _spells_any(site: StatementSite, tables: tuple[str, ...]) -> bool:
    """Whether *site* may send a select on one of *tables* in a text of its own."""
    return (
        site.channel == "sql"
        and site.target == "table"
        and site.verb in ("select", None)
        and site.via not in _ORM_VIA
        and site.name in (*tables, None)
    )


def _goes_through(
    rel: SiteRelationship, shape: StatementShape, found: tuple[str, str, str, str]
) -> bool:
    """Whether *rel*'s own lazy load is *shape*'s many-to-many text (*found*):
    the same association table and columns, and columns (``order_by=`` apart)."""
    assert shape.columns is not None
    columns = frozenset(c.lower() for c in shape.columns)
    return (
        rel.through is not None
        and tuple(c.lower() for c in rel.through) == found[1:]
        and frozenset(c.lower() for c in rel.loads) <= columns
    )


def _unread_load(site: StatementSite) -> bool:
    """Whether a site with no function on a table is a load the reader could
    not read: a relationship that does not say its join, or one it could not
    name. A model's refresh or deferred-column load (by its key) is not."""
    rel = site.relationship
    if rel is None:
        return site.filters is None
    return not rel.known or not rel.loads


def _eager_loads_it(rel: SiteRelationship, shape: StatementShape) -> bool:
    """Whether *rel*'s subquery-eager load joins as *shape* says, with its columns."""
    assert shape.eager is not None and shape.columns is not None
    columns = frozenset(c.lower() for c in shape.columns)
    if not frozenset(c.lower() for c in rel.loads) <= columns:
        return False
    if shape.eager[0] == "key":
        key = rel.key_filter
        return (
            key is not None and key.closed and {c.lower() for c in key.required} == {shape.eager[2]}
        )
    through = tuple(c.lower() for c in rel.through) if rel.through is not None else None
    return through == shape.eager[2:]


def _says_derived(found: Sequence[StatementSite], shape: StatementShape) -> bool:
    """A select through a subquery (``FROM (SELECT ...) AS a``) is named only
    when every candidate says it builds one: the inner text may come from any
    code (a SQL string spliced into another), so a site that does not say
    agrees only by saying nothing."""
    if shape.clauses.derived is not True:
        return True
    return all(s.clauses is not None and s.clauses.derived is True for s in found)


def _vouches(site: StatementSite, shape: StatementShape) -> bool:
    """Whether *site* agrees with the statement on something both sides know:
    the columns it writes or reads (``*`` both ways counts), or for a delete
    its whole filter. A site that knows neither is a candidate for any
    statement on its table, even one code outside the index sends."""
    if shape.verb == "delete":
        return site.filters is not None and site.filters.closed and shape.filters is not None
    if site.columns is not None and shape.columns is not None:
        return True
    return bool(site.clauses and site.clauses.star and shape.clauses.star)


def _one_function(found: Sequence[StatementSite]) -> str | None:
    """The one function every site sits in, or None: a schedule, a site with no
    function, one whose table the index could not read, or a query builder whose
    value went where the index does not follow (``via="open"``: it may be sent
    from any function) leaves it open, and so does a call that names its table and
    verb but not its columns or filter (``via="call"``)."""
    if not found or any(s.scheduled or s.via in ("open", "call") for s in found):
        return None
    named = {s.symbol_id for s in found}
    if len(named) != 1 or any(s.name is None for s in found):
        return None
    return next(iter(named))


def match_statements(
    shapes: Iterable[StatementShape | None], sites: Sequence[StatementSite]
) -> list[StatementMatch]:
    """:func:`match_statement` for each of *shapes*, in order."""
    return [match_statement(shape, sites) for shape in shapes]


__all__ = [
    "CHANNELS",
    "ISSUERS",
    "UNREAD_FILTER",
    "VERBS",
    "Clauses",
    "Columns",
    "SiteRelationship",
    "StatementMatch",
    "StatementShape",
    "StatementSite",
    "batched_statement",
    "column_key",
    "eager_join",
    "match_statement",
    "match_statements",
    "parent_load",
    "select_list",
    "statement_shape",
]
