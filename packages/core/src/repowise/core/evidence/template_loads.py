"""Which relationship's lazy load a template line's time is: a look through Jinja.

A template line whose time is in Jinja's attribute access
(``Environment.getattr``) spends it in whatever that access ran; for an ORM
object it is often a relationship's lazy load (``{{ department.incidents |
length }}`` loads every incident to count them). The profile stops at the
access, so its row read "which no rule reads yet". The production statement
window names the relationship whose own loads sent statements
(``evidence.statement_join``, issuer ``relationship``); this joins the two
when the line itself says which one it reads.

Precision first, so a line names a load only when all of these hold:

* the line's time is mostly in Jinja's attribute access
  (:data:`ATTRIBUTE_ACCESS`, at least :data:`~.next_step.DOMINANT`);
* the line reads ``receiver.attr`` inside its own ``{{ }}`` / ``{% %}``
  (the first two names of a dotted path, never a method call), where
  ``attr`` is the relationship's attribute and ``receiver`` spells its owner
  class in snake case (``department`` for ``Department``, ``license_plate``
  for ``LicensePlate``);
* the relationship loads on access (``lazy="select"``, no ``subqueryload``
  option naming it), so every statement the window put on it is its lazy
  load (``SiteRelationship.on_access``);
* exactly one relationship of the windows matches, in one window;
* the receiver is the owner class (:func:`binds`): each function the run
  measured rendering the line renders this template itself (not through an
  include) passing ``receiver=`` a name every assignment in that function
  sets from a query on the owner class (``Owner.query...``,
  ``session.get(Owner, ...)``), and the template never rebinds the name
  (``{% for %}``, ``{% set %}``, ``{% with %}``, a macro argument).

Ceiling: a line of an included template (a partial) is never read through,
nor a receiver a helper function builds. Upgrade path: follow the include
chain and the helper's return.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from repowise.core.pyparse import parse_python

from .format_v1 import template_row_line
from .next_step import DOMINANT, TEMPLATE_COUNT, Silence
from .statement_join import SiteRelationship, statement_shape

#: The frame Jinja's attribute access runs under, as profiles name it.
ATTRIBUTE_ACCESS = frozenset({"Environment.getattr", "jinja2.environment.Environment.getattr"})

NEWLINE = chr(10)

#: A Jinja expression or statement on one line.
_JINJA_RE = re.compile(r"\{\{(.*?)\}\}|\{%-?(.*?)-?%\}", re.S)
#: ``receiver.attr`` at the start of a dotted path (not after another ``.``),
#: not a call (``a.items()``), not a string's content.
_READ_RE = re.compile(r"(?<![\w.'\"])([A-Za-z_]\w*)\s*\.\s*([A-Za-z_]\w*)(?!\s*\()(?!\w)")
_STRING_RE = re.compile(r"'[^']*'|\"[^\"]*\"")
_COMMENT_RE = re.compile(r"\{#.*?#\}", re.S)
#: The names a tag binds: a ``for`` target, a ``set`` name (inline or block),
#: a ``macro`` or ``call`` argument list.
_BINDS_RE = re.compile(
    r"\{%-?\s*(?:for\s+(.*?)\s+in\b|set\s+([\w\s,]+?)\s*(?:=|-?%\})"
    r"|macro\s+\w+\s*\(([^)]*)\)|call\s*\(([^)]*)\))",
    re.S,
)
#: ``{% import "x" as name %}``, ``{% from "x" import a, b as name %}``.
_IMPORT_AS_RE = re.compile(r"\{%-?\s*(?:import\s+\S+\s+as|from\s+\S+\s+import)\s+([^%]*)%\}")
_WITH_RE = re.compile(r"\{%-?\s*with\b(.*?)-?%\}", re.S)
_KWARG_RE = re.compile(r"(\w+)\s*=(?!=)")
#: A count of a query's rows: ``item.attr.all()|length`` (or ``|count``), or
#: ``item.attr.count()`` (group 3).
_COUNT_RE = re.compile(
    r"(?<![\w.'\"])([A-Za-z_]\w*)\s*\.\s*([A-Za-z_]\w*)\s*\.\s*"
    r"(?:all\s*\(\s*\)\s*\|\s*(?:length|count)\b|(count)\s*\(\s*\))"
)
#: The block tags a loop's scope reads: ``for`` / ``endfor``, ``if`` / ``endif``
#: (whose ``else`` is not the loop's) and ``else``.
_BLOCK_TAG_RE = re.compile(r"\{%[-+]?\s*(for|endfor|if|endif|else)\b(.*?)[-+]?%\}", re.S)
_RAW_RE = re.compile(r"\{%[-+]?\s*raw\s*[-+]?%\}.*?\{%[-+]?\s*endraw\s*[-+]?%\}", re.S)
_IF_RE = re.compile(r"\bif\b")
#: A call: a name or dotted path, then ``(``.
_CALL_RE = re.compile(r"(?<![\w.])([A-Za-z_]\w*(?:\s*\.\s*[A-Za-z_]\w*)*)\s*\(")
#: What comes right before a filter's or a test's name.
_FILTER_OR_TEST_RE = re.compile(r"(?:\||\bis(?:\s+not)?)\s*$")
#: Calls a template line makes that send no query: URL building and translation.
_NO_QUERY_CALLS = frozenset(
    {"url_for", "_", "gettext", "ngettext", "pgettext", "npgettext", "range", "dict"}
)
_FOR_TARGET_RE = re.compile(r"\s*(.*?)\s+in\b", re.S)
#: The calls that render a template by name.
_RENDER_CALLS = frozenset({"render_template", "render", "TemplateResponse", "stream_template"})
#: Calls that load one row of the class their first argument names.
_GET_CALLS = frozenset({"get", "get_or_404", "one_or_404", "first_or_404", "get_one"})


@dataclass(frozen=True)
class RelationshipLoad:
    """One relationship's lazy loads in one statement window."""

    #: ``<file>::<Owner>::<attr>``, as the statement row names it.
    key: str
    calls: int
    #: Share of the window's stored statement time; None when the window has none.
    share: float | None
    workload: str | None
    #: The subquery-eager loads its own loads set off in the window
    #: (:func:`set_off_loads`), by name, costliest first, and their share of
    #: the window's statement time.
    set_off: tuple[str, ...] = ()
    set_off_share: float = 0.0

    @property
    def owner(self) -> str:
        return self.key.rsplit("::", 2)[-2]

    @property
    def attr(self) -> str:
        return self.key.rsplit("::", 1)[-1]

    @property
    def name(self) -> str:
        return f"{self.owner}.{self.attr}"


def attribute_reads(line: str) -> list[tuple[str, str]]:
    """``(receiver, attr)`` of each attribute a template line's Jinja reads, in order."""
    out = []
    for found in _JINJA_RE.finditer(_COMMENT_RE.sub(" ", line)):
        code = _STRING_RE.sub(" ", found.group(1) if found.group(1) is not None else found.group(2))
        out.extend((m.group(1), m.group(2)) for m in _READ_RE.finditer(code))
    return out


def _snake(name: str) -> str:
    """``LicensePlate`` -> ``license_plate``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def reads_attribute_access(found: object) -> bool:
    """Whether a template row's :func:`.next_step.explain` puts at least
    :data:`~.next_step.DOMINANT` of its time in Jinja's attribute access."""
    return (
        isinstance(found, Silence)
        and found.callee in ATTRIBUTE_ACCESS
        and (found.share or 0.0) >= DOMINANT
    )


def loaded_by(line: str, loads: Sequence[RelationshipLoad]) -> RelationshipLoad | None:
    """The one relationship lazy load of *loads* a template *line* reads, in
    one window, or None (none, several, or one relationship in two windows)."""
    reads = set(attribute_reads(line))
    # The profile times the line, not one expression on it: a line that reads
    # any other attribute may spend its time there.
    if len(reads) != 1:
        return None
    hits = [load for load in loads if (_snake(load.owner), load.attr) in reads]
    return hits[0] if len(hits) == 1 else None


def read_through(
    symbol_id: str,
    drivers: Sequence[dict[str, object]],
    read_file: Callable[[str], list[str] | None],
    loads: Sequence[RelationshipLoad],
) -> RelationshipLoad | None:
    """The relationship lazy load template row *symbol_id*'s line is, or None.

    *drivers* are the row's measured callers (``symbol``, ``share``): those
    named must hold at least :data:`~.next_step.DOMINANT` of it, and each must
    render the template binding the receiver to the owner (:func:`binds`).
    *read_file* gives a repo file's lines as the run measured them."""
    path, _, where = symbol_id.partition("::")
    number = int(where.rpartition(":")[2]) if where.rpartition(":")[2].isdigit() else 0
    lines = read_file(path)
    if not lines or not 0 < number <= len(lines):
        return None
    # A comment may open on an earlier line: blank every comment, keeping its lines.
    code = _COMMENT_RE.sub(lambda m: NEWLINE * m.group().count(NEWLINE), NEWLINE.join(lines))
    load = loaded_by(code.split(NEWLINE)[number - 1], loads)
    if load is None or rebinds("\n".join(lines), _snake(load.owner)):
        return None
    named = [(str(d["symbol"]), d.get("share")) for d in drivers if d.get("symbol")]
    held = sum(share for _, share in named if isinstance(share, int | float))
    if not named or held < DOMINANT:
        return None
    for symbol, _ in named:
        file, _, qualname = symbol.partition("::")
        source = read_file(file)
        if source is None or not binds(
            "\n".join(source), qualname.replace("::", "."), path, _snake(load.owner), load.owner
        ):
            return None
    return load


def rebinds(template: str, receiver: str) -> bool:
    """Whether a template's own tags may bind *receiver* to something else: a
    ``{% for %}`` target, a ``{% set %}`` or ``{% with %}`` name, a
    ``{% macro %}`` or ``{% call %}`` argument naming it (reading it, as in
    ``{% set t = department.name %}``, binds nothing)."""
    text = _COMMENT_RE.sub(" ", template)
    bound = [g for m in _BINDS_RE.finditer(text) for g in m.groups() if g]
    bound += [m.group(1) for m in _IMPORT_AS_RE.finditer(text)]
    for tag in _WITH_RE.finditer(text):
        bound += [k.group(1) for k in _KWARG_RE.finditer(tag.group(1))]
    return receiver in set(re.findall(r"[A-Za-z_]\w*", " ".join(bound)))


def binds(source: str, qualname: str, template: str, receiver: str, owner: str) -> bool:
    """Whether function *qualname* (``Class.method`` or ``func``) of a Python
    *source* renders *template* (its name as the render call writes it, the
    path's tail) passing ``receiver=`` a name every assignment in the
    function sets from a query on *owner*, in each render call of it."""
    try:
        tree = parse_python(source)
    except (SyntaxError, ValueError):
        return False
    fn = _function(tree, qualname.split("."))
    if fn is None:
        return False
    renders = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and _renders(c, template)]
    passed = [kw.value for c in renders for kw in c.keywords if kw.arg == receiver]
    if not renders or len(passed) != len(renders):
        return False
    return all(_from_owner(value, fn, owner) for value in passed)


def _function(tree: ast.AST, parts: list[str]) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """The function *parts* names, a top-level one or a class's method."""
    body = getattr(tree, "body", [])
    for node in body:
        if getattr(node, "name", None) != parts[0]:
            continue
        if len(parts) == 1 and isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            return node
        if len(parts) > 1 and isinstance(node, ast.ClassDef):
            return _function(node, parts[1:])
    return None


def _renders(call: ast.Call, template: str) -> bool:
    """Whether *call* renders *template* by name (its first argument, a literal)."""
    func = call.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    first = call.args[0] if call.args else None
    return (
        name in _RENDER_CALLS
        and isinstance(first, ast.Constant)
        and isinstance(first.value, str)
        and (template == first.value or template.endswith("/" + first.value))
    )


def _from_owner(value: ast.expr, fn: ast.AST, owner: str) -> bool:
    """Whether *value* is a query on *owner*, or a name that every assignment in
    *fn* sets from one (a name bound any other way, a loop's or a ``with``'s,
    is not)."""
    if not isinstance(value, ast.Name):
        return _queries(value, owner)
    sets = [
        node.value
        for node in ast.walk(fn)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and any(isinstance(t, ast.Name) and t.id == value.id for t in _targets(node))
    ]
    # Every binding of the name is one of those assignments (no loop, ``with``,
    # unpacking or augmented assignment), each a query on the owner.
    return (
        bool(sets)
        and len(sets) == _stores(fn, value.id)
        and all(v is not None and _queries(v, owner) for v in sets)
    )


def _targets(node: ast.Assign | ast.AnnAssign) -> list[ast.expr]:
    return list(node.targets) if isinstance(node, ast.Assign) else [node.target]


def _stores(fn: ast.AST, name: str) -> int:
    """How many places in *fn* bind *name*."""
    return sum(
        1
        for node in ast.walk(fn)
        if isinstance(node, ast.Name) and node.id == name and isinstance(node.ctx, ast.Store)
    )


def _queries(value: ast.expr, owner: str) -> bool:
    """Whether *value* is a row of *owner* a query returns: a chain of method
    calls on ``Owner.query`` (``Owner.query.filter_by(...).one()``), or
    ``session.get(Owner, ...)`` / ``get_or_404(Owner, ...)``. An attribute
    or an item taken from it (``.officer``, ``[0]``) is another object."""
    if not isinstance(value, ast.Call):
        return False
    func = value.func
    name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
    first = value.args[0] if value.args else None
    if name in _GET_CALLS and isinstance(first, ast.Name) and first.id == owner:
        return True
    if not isinstance(func, ast.Attribute):
        return False
    on = func.value
    if isinstance(on, ast.Attribute) and on.attr == "query":
        return isinstance(on.value, ast.Name) and on.value.id == owner
    return _queries(on, owner)


def look_through(found: Silence, load: RelationshipLoad) -> str:
    """The verdict reason of a template row whose attribute access is *load*."""
    pct = "?" if found.share is None else f"{round(found.share * 100)}%"
    share = ""
    if load.share is not None:
        share = f", {_pct(load.share)}%"
        share += f" of `{load.workload}` statement time" if load.workload else ""
        if load.set_off:
            names = ", ".join(f"`{name}`" for name in load.set_off[:_SET_OFF_NAMED])
            more = len(load.set_off) - _SET_OFF_NAMED
            names += f" and {more} more" if more > 0 else ""
            share += (
                f"; {_pct(load.share + load.set_off_share)}% with the subquery-eager loads "
                f"of {names} they set off"
            )
    return (
        f"{pct} of its time is in Environment.getattr reading `{_snake(load.owner)}.{load.attr}`: "
        f"the lazy load of relationship `{load.name}` ({load.calls:,} loads{share})"
    )


#: Subquery-eager loads a verdict names; it counts the rest.
_SET_OFF_NAMED = 3


def _pct(share: float) -> str:
    return "<1" if share < 0.005 else str(round(share * 100))


def template_count_fact(symbol_id: str, lines: Sequence[str]) -> dict[str, object] | None:
    """The fact that template row *symbol_id*'s line counts a query's rows once
    per item of its ``{% for %}`` loop, read from the template's *lines* as the
    run measured them (``next_step.TEMPLATE_COUNT``); None otherwise.

    Precision first, so all of these must hold on the line:

    * exactly one count, ``item.attr.all()|length`` (or ``|count``: it loads
      every row to count them) or ``item.attr.count()`` (one count query),
      inside a Jinja expression or tag that starts on the line and holds no
      ``if`` (a conditional may skip it);
    * every other call on the line is one that sends no query
      (:data:`_NO_QUERY_CALLS`; filters and tests are no calls), so the
      line's database time is the count's;
    * ``item`` is a target of a ``{% for %}`` open there (not in its
      ``{% else %}`` branch), and no ``{% set %}``, ``{% with %}``, macro,
      ``call`` or import in the template binds that name.

    Comments, ``{% raw %}`` blocks and string literals never count.
    Ceiling: a count inside a macro the loop calls is never read. Upgrade
    path: follow the macro call."""
    number = template_row_line(symbol_id) or 0
    if not 0 < number <= len(lines):
        return None
    text = _scan_text(lines)
    starts = [0]
    for line in text.split(NEWLINE):
        starts.append(starts[-1] + len(line) + 1)
    found = _one_count(text, starts[number - 1], starts[number])
    if found is None:
        return None
    at, count = found
    item = count.group(1)
    if item not in _loop_targets(text, at) or item in _bound_by_tags(text):
        return None
    return {
        "kind": TEMPLATE_COUNT,
        "symbol": symbol_id,
        "file_path": symbol_id.partition("::")[0],
        "line": number,
        "receiver": item,
        "attr": count.group(2),
        "loads_rows": count.group(3) is None,
    }


def _one_count(text: str, low: int, high: int) -> tuple[int, re.Match[str]] | None:
    """The one count in the Jinja that starts between offsets *low* and *high*
    of *text*, and its offset: None for none or several, a count under an
    ``if``, or another call on the line that may send a query."""
    counts: list[tuple[int, re.Match[str]]] = []
    others: list[str] = []
    for found in _JINJA_RE.finditer(text):
        if not low <= found.start() < high:
            continue
        group = 1 if found.group(1) is not None else 2
        code = found.group(group)
        hits = list(_COUNT_RE.finditer(code))
        if hits and _IF_RE.search(code):
            return None
        counts += [(found.start(group) + c.start(), c) for c in hits]
        others += _other_calls(code, hits)
    if len(counts) != 1 or any(name not in _NO_QUERY_CALLS for name in others):
        return None
    return counts[0]


def _scan_text(lines: Sequence[str]) -> str:
    """The template with comments and ``{% raw %}`` blocks blanked (their lines
    kept) and every string inside Jinja blanked to its own length."""
    text = _COMMENT_RE.sub(lambda m: NEWLINE * m.group().count(NEWLINE), NEWLINE.join(lines))
    text = _RAW_RE.sub(lambda m: NEWLINE * m.group().count(NEWLINE), text)
    return _JINJA_RE.sub(lambda m: _STRING_RE.sub(lambda q: " " * len(q.group()), m.group()), text)


def _other_calls(code: str, counts: Sequence[re.Match[str]]) -> list[str]:
    """The last name of each call in *code* outside the *counts*; a filter
    (``|name(...)``) or a test (``is name(...)``) is no call."""
    out = []
    for call in _CALL_RE.finditer(code):
        if any(c.start() <= call.start() < c.end() for c in counts):
            continue
        if _FILTER_OR_TEST_RE.search(code[: call.start()]):
            continue
        out.append(re.split(r"\s*\.\s*", call.group(1))[-1])
    return out


def _loop_targets(text: str, at: int) -> set[str]:
    """The names the ``{% for %}`` loops open at offset *at* of *text* bind (a
    loop's ``{% else %}`` branch binds none)."""
    open_tags: list[tuple[str, set[str]]] = []
    for tag in _BLOCK_TAG_RE.finditer(text):
        if tag.start() >= at:
            break
        kind = tag.group(1)
        if kind in ("endfor", "endif"):
            if open_tags:
                open_tags.pop()
        elif kind == "else":
            if open_tags and open_tags[-1][0] == "for":
                open_tags[-1] = ("for", set())
        elif kind == "if":
            open_tags.append(("if", set()))
        else:
            target = _FOR_TARGET_RE.match(tag.group(2))
            names = set(re.findall(r"[A-Za-z_]\w*", target.group(1))) if target else set()
            open_tags.append(("for", names))
    return set().union(*(names for _, names in open_tags))


def _bound_by_tags(text: str) -> set[str]:
    """The names a template's tags bind other than a ``{% for %}`` target."""
    bound = [g for m in _BINDS_RE.finditer(text) for g in m.groups()[1:] if g]
    bound += [m.group(1) for m in _IMPORT_AS_RE.finditer(text)]
    for tag in _WITH_RE.finditer(text):
        bound += [k.group(1) for k in _KWARG_RE.finditer(tag.group(1))]
    return set(re.findall(r"[A-Za-z_]\w*", " ".join(bound)))


def window_loads(
    rows: Iterable[tuple[str, int, float | None, str | None]],
    on_access: Iterable[str],
    set_off: Mapping[str, tuple[tuple[str, ...], float]] | None = None,
) -> list[RelationshipLoad]:
    """The relationship rows of statement windows (``(key, calls, share,
    workload)``) whose relationship loads on access (*on_access*, keys), each
    with the subquery-eager loads it sets off (*set_off* by key, of the same
    one window as *rows*: :func:`set_off_loads`)."""
    keys = set(on_access)
    found = set_off or {}
    return [
        RelationshipLoad(k, c, s, w, *found.get(k, ((), 0.0))) for k, c, s, w in rows if k in keys
    ]


def one_to_many_loads(
    relationships: Iterable[tuple[str | None, SiteRelationship]],
) -> dict[tuple[str, str], str]:
    """``{(table, col): key}``: the relationship whose own lazy load is ``FROM
    table WHERE $1 = table.col`` (a one-to-many whose key filter is that one
    column, parameter first), from each relationship's ``(target table, its
    stored relationship)``. A load two relationships could send names neither,
    and a table a relationship loads by a join the reader could not read (it
    may be that text too) names none. Ceiling: code that sends the same text
    itself (``Query.with_parent``) is not told apart."""
    by_load: dict[tuple[str, str], set[str]] = {}
    unread: set[str] = set()
    for table, rel in relationships:
        if table is None:
            continue
        if not rel.known:
            unread.add(table.lower())
        column = _key_column(rel)
        if column is not None:
            by_load.setdefault((table.lower(), column.lower()), set()).add(rel.key)
    return {
        load: next(iter(keys))
        for load, keys in by_load.items()
        if len(keys) == 1 and load[0] not in unread
    }


def _key_column(rel: SiteRelationship) -> str | None:
    """The one column a one-to-many's own load filters on, parameter first; None
    for any other relationship, or one whose filter the reader could not read."""
    key = rel.key_filter
    if key is None or not key.closed or key.optional or len(key.required) != 1:
        return None
    if rel.through is not None or rel.to_one or rel.column_first:
        return None
    return next(iter(key.required))


def set_off_loads(
    statements: Iterable[tuple[str, str, str | None, float | None]],
    parents: Mapping[tuple[str, str], str],
) -> dict[tuple[str, str], tuple[tuple[str, ...], float]]:
    """``{(window, parent key): (names, share)}``: the subquery-eager loads
    each relationship's own lazy load sets off, from each stored relationship
    statement ``(its window's run id, its relationship's key, its text, its
    share of that window's statement time)``. A statement counts when its text
    is a subquery-eager load whose subquery is one relationship's lazy load
    (``StatementShape.eager_parent``, *parents* from :func:`one_to_many_loads`):
    every one of those loads sends it. Names are costliest first."""
    by_parent: dict[tuple[str, str], dict[str, float]] = {}
    for window, key, text, share in statements:
        shape = statement_shape(text)
        parent = parents.get(shape.eager_parent) if shape and shape.eager_parent else None
        if parent is None or parent == key or share is None:
            continue
        loads = by_parent.setdefault((window, parent), {})
        loads[key] = loads.get(key, 0.0) + share
    out = {}
    for found, loads in by_parent.items():
        ranked = sorted(loads.items(), key=lambda kv: (-kv[1], kv[0]))
        names = tuple(SiteRelationship(k).name for k, _ in ranked)
        out[found] = (names, sum(loads.values()))
    return out


__all__ = [
    "ATTRIBUTE_ACCESS",
    "RelationshipLoad",
    "attribute_reads",
    "binds",
    "loaded_by",
    "look_through",
    "one_to_many_loads",
    "read_through",
    "reads_attribute_access",
    "rebinds",
    "set_off_loads",
    "template_count_fact",
    "window_loads",
]
