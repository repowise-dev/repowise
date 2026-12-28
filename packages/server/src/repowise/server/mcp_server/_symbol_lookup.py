"""Resolve a ``"{file_path}::{Name}"`` target string to WikiSymbol rows.

Both ``get_symbol`` and ``get_context`` accept symbol targets, and an agent
that reads an id out of one response naturally pastes it into the other. That
only works if the two agree on what an id *is*, so the parsing, the separator
normalisation and the lookup ladder live here once rather than once per tool.

Separator normalisation is the load-bearing part. Languages disagree about
what goes between the segments of a qualified name. Python and TypeScript
write ``Class.method``, C++ and Rust write ``Class::method``, and some tools
emit ``Class/method``. The index stores exactly one of those forms, so a
lookup that matches the caller's string verbatim resolves or misses depending
on which convention the caller happened to use. Every separator form of a
name is therefore tried, and only the name is rewritten: file paths are
matched as given, since ``.`` and ``/`` are meaningful inside them.
"""

from __future__ import annotations

import difflib
import os
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import func, or_, select

from repowise.core.code_origin import path_origin
from repowise.core.exclusion import is_excluded
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.core.ingestion.symbol_identity import (
    base_symbol_id,
    id_segment_name,
    make_symbol_id,
    may_define,
    split_symbol_id,
    untyped_symbol_id,
)
from repowise.core.persistence.models import WikiSymbol
from repowise.core.persistence.sql import LIKE_ESCAPE, escape_like
from repowise.server._test_flags import FileTestFlags, file_test_flags

# Separators used between name segments AFTER the file path.
NAME_SEPARATORS = (".", "::", "/")


def parse_symbol_id(symbol_id: str) -> tuple[str | None, str | None]:
    """Split a ``"{path}::{name}"`` id. Either side may be None if missing.

    Tolerant of double-colons in qualified names like ``"Foo::Bar::baz"`` by
    splitting on the FIRST ``"::"`` only — the first segment is always the
    file path. Returns (file_path, name) where name may itself contain ``"::"``
    for nested qualified forms.
    """
    if not symbol_id or "::" not in symbol_id:
        return symbol_id or None, None
    file_part, _, name_part = symbol_id.partition("::")
    return (file_part or None, name_part or None)


def name_variants(name: str) -> list[str]:
    """Generate all separator variants of a qualified name segment.

    Given ``"App.update_template_context"`` we yield the same name with every
    supported separator between segments, so a DB storing ``"App::method"``
    still resolves when the caller passed dot-form (or vice versa).

    Operates only on the *name* (post file-path), never on the path itself.
    """
    if not name:
        return []
    # Split on any of the known separators to get atomic segments.
    segments = [name]
    for sep in NAME_SEPARATORS:
        next_segments: list[str] = []
        for seg in segments:
            next_segments.extend(seg.split(sep))
        segments = next_segments
    segments = [s for s in segments if s]
    if not segments:
        return [name]
    variants: list[str] = []
    seen: set[str] = set()
    for sep in NAME_SEPARATORS:
        v = sep.join(segments)
        if v not in seen:
            seen.add(v)
            variants.append(v)
    # Also include the original as-is in case it used a mixed separator.
    if name not in seen:
        variants.append(name)
    return variants


def symbol_id_variants(symbol_id: str) -> list[str]:
    """Generate ``{file_path}::{name_variant}`` for every name separator form."""
    file_path, name = parse_symbol_id(symbol_id)
    if not file_path or not name:
        return [symbol_id]
    out: list[str] = []
    seen: set[str] = set()
    for nv in name_variants(name):
        sid = make_symbol_id(file_path, nv)
        if sid not in seen:
            seen.add(sid)
            out.append(sid)
    if symbol_id not in seen:
        out.append(symbol_id)
    return out


def bare_name(name: str) -> str:
    """Return the last name segment regardless of separator style.

    An overload or generic-arity discriminator (``notNull#1``, ``IFoo`1``) is
    part of the id, never of the name, so it is dropped.
    """
    tail = name
    for sep in NAME_SEPARATORS:
        tail = tail.rsplit(sep, 1)[-1]
    return id_segment_name(tail)


# Kinds a bare name most likely means, best first; everything else (variables,
# constants, fields) ranks after methods.
_KIND_RANK = {
    "class": 0,
    "struct": 0,
    "enum": 0,
    "interface": 1,
    "trait": 1,
    "type_alias": 1,
    "function": 2,
    "method": 3,
}
_OTHER_KIND_RANK = 4


def _dotted(name: str) -> str:
    for sep in NAME_SEPARATORS[1:]:
        name = name.replace(sep, ".")
    return name


def _names_query(query: str, name: str | None, qualified_name: str | None) -> bool | None:
    """True when the symbol is exactly what *query* names, False when only the
    case differs, None when it names something else.

    ``qualified_name`` is module-prefixed, so ``Class.method`` names a symbol
    whose qualified name ends with it on a segment boundary.
    """
    q = _dotted(query.strip())
    if not q:
        return None
    qualified = _dotted(qualified_name or "")
    for fold in (False, True):
        a = q.lower() if fold else q
        candidates = (name or "", qualified)
        if fold:
            candidates = tuple(c.lower() for c in candidates)
        if a in candidates or (bool(qualified) and candidates[1].endswith("." + a)):
            return not fold
    return None


# C/C++ headers. A function or method in one is usually the declaration, and
# the call graph attaches its callers to the definition in the source file.
_C_TYPE_KINDS = ("class", "struct", "union", "enum")
_C_HEADER_SUFFIXES = (".h", ".hh", ".hpp", ".hxx", ".h++")


def is_header_declaration(path: str | None, kind: str | None, language: str | None) -> bool:
    """A C/C++ callable sitting in a header: the declaration, not the body.

    Ceiling: an inline body in a header reads as a declaration too; it ranks
    after a same-named source definition, which is the body callers bind to.
    """
    return (
        (language or "") in ("c", "cpp")
        and (kind or "") in ("function", "method")
        and (path or "").lower().endswith(_C_HEADER_SUFFIXES)
    )


async def namespace_functions(session, repo_id: str, rows: Sequence[Any]) -> dict[str, str]:
    """``{symbol id: "function"}`` for each of *rows* that is the body ``int a::f() { }`` of a
    function a header declares in the namespace ``a``. It is stored as a method of ``a``,
    as its own file does not say what ``a`` is; no indexed type has that name."""
    declared = {
        r.name
        for r in rows
        if r.parent_name is None and is_header_declaration(r.file_path, r.kind, r.language)
    }
    bodies = [
        r
        for r in rows
        if r.name in declared
        and r.parent_name
        and r.language == "cpp"
        and r.kind == "method"
        and not is_header_declaration(r.file_path, r.kind, r.language)
    ]
    if not bodies:
        return {}
    types = set(
        await session.scalars(
            select(WikiSymbol.name).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.name.in_({r.parent_name for r in bodies}),
                WikiSymbol.kind.in_(_C_TYPE_KINDS),
                WikiSymbol.language.in_(("c", "cpp")),
            )
        )
    )
    return {r.symbol_id: "function" for r in bodies if r.parent_name not in types}


async def source_definition(session, repo_id: str, sym: Any, exclude_spec: Any = None) -> str | None:
    """The id of the C/C++ source definition a header declaration *sym* names, where one body
    alone can be it.

    The call graph attaches callers to the definition, so the declaration's own
    callers read empty; this points at the symbol that holds them.
    """
    res = await session.execute(
        select(WikiSymbol)
        .where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name == sym.name,
            WikiSymbol.language.in_(("c", "cpp")),
        )
        .order_by(WikiSymbol.file_path, WikiSymbol.symbol_id)
    )
    rows = list(res.scalars().all())
    outside = await namespace_functions(session, repo_id, rows)
    found = [
        r.symbol_id
        for r in rows
        if outside.get(r.symbol_id, r.kind) == sym.kind
        and (r.parent_name == sym.parent_name or (sym.parent_name is None and r.symbol_id in outside))
        and not is_header_declaration(r.file_path, r.kind, r.language)
        and may_define(sym, r)
        and not is_excluded(r.file_path, exclude_spec)
    ]
    # Several bodies (platform variants, same-named statics, overloads) are
    # not one definition; the candidates list already serves those.
    return found[0] if len(found) == 1 else None


def _is_python_inner(kind: str | None, language: str | None, parent_name: str | None) -> bool:
    """Whether a Python class or function sits inside another definition, or a
    method belongs to a class that a function defines (``make::Store``)."""
    if language != "python" or not parent_name:
        return False
    return kind in ("class", "function") or "::" in parent_name


def symbol_rank_key(
    query: str,
    *,
    name: str | None,
    qualified_name: str | None,
    kind: str | None,
    path: str | None,
    language: str | None = None,
    parent_name: str | None = None,
    centrality: float = 0.0,
    by_origin: bool = True,
    is_test: bool | None = None,
) -> tuple:
    """Sort key (ascending) for symbols competing for one name, best first.

    Exact case, then exact name (a ``Class.method`` query matches the tail of
    a module-prefixed qualified name), then production code over test,
    docs-example and other origins (``code_origin``), then what a Python file
    defines at its top level over what a function or class in it does, then kind
    (class > interface > function > method > variable), then a C/C++ definition
    over its header declaration, then file centrality, then the shorter path.
    Shared by every surface that picks among same-named symbols, so they agree
    on which one a name means. ``by_origin=False`` puts kind
    before origin, for a search whose query asks for tests.
    """
    match = _names_query(query, name, qualified_name)
    path = path or ""
    not_production = path_origin(path, is_test=is_test) != "production"
    return (
        match is not True,
        match is None,
        not_production and by_origin,
        _is_python_inner(kind, language, parent_name),
        _KIND_RANK.get(kind or "", _OTHER_KIND_RANK),
        not_production,
        is_header_declaration(path, kind, language),
        -(centrality or 0.0),
        len(path),
        path,
    )


async def order_indexed_candidates(
    session, repo_id: str, rows: list[WikiSymbol], file_path: str | None, query: str | None
) -> list[WikiSymbol]:
    """Rank ambiguous definitions by the files that own them."""
    if len(rows) <= 1:
        return rows
    flags = await file_test_flags(session, repo_id, (r.file_path for r in rows))
    kinds = await namespace_functions(session, repo_id, rows) if query else None
    return order_candidates(rows, file_path, query, flags, kinds)


def order_candidates(
    rows: list[WikiSymbol],
    queried_file_path: str | None,
    query: str | None = None,
    flags: FileTestFlags | None = None,
    kinds: Mapping[str, str] | None = None,
) -> list[WikiSymbol]:
    """Deterministically order a candidate list, best match first.

    Priority for the head slot:
      1. file_path matches the file_path embedded in the queried symbol_id
      2. with *query*, :func:`symbol_rank_key` (exact case, production code,
         a C/C++ definition over its header declaration)
      3. deterministic tiebreak on the (id) primary key (ascending)

    Ambiguous lookups (len > 1) are NOT collapsed here — the caller decides
    whether to serve every candidate or just the head. With *query* the whole
    list is in rank order; without, the remainder is ordered by source
    position for readability. *kinds*: what a row ranks as, where that is not
    its own kind (:func:`namespace_functions`).
    """
    if len(rows) <= 1:
        return rows

    def _head_key(r: WikiSymbol) -> tuple:
        file_match = 0 if (queried_file_path and r.file_path == queried_file_path) else 1
        rank = (
            symbol_rank_key(
                query,
                name=r.name,
                qualified_name=r.qualified_name,
                kind=(kinds or {}).get(r.symbol_id, r.kind),
                path=r.file_path,
                language=r.language,
                parent_name=r.parent_name,
                is_test=flags.get(r.file_path) if flags else None,
            )
            if query
            else ()
        )
        return (file_match, rank, r.start_line or 0, r.id or "")

    if query:
        # Ranked throughout, so a head dropped later (an excluded file) leaves
        # the next best, not the next path, in front.
        return sorted(rows, key=_head_key)
    head = min(rows, key=_head_key)
    rest = sorted(
        (r for r in rows if r is not head),
        key=lambda r: (r.file_path or "", r.start_line or 0, r.id or ""),
    )
    return [head, *rest]


async def resolve_symbol_rows(session, repo_id: str, symbol_id: str) -> list[WikiSymbol]:
    """Look up a symbol by id, qualified_name, or bare name.

    Returns every row the first matching lookup stage produced, best match
    first (see :func:`order_candidates`); ``[]`` when nothing matched. A
    multi-row result means the id is genuinely ambiguous — overloads,
    re-exports, conditional defs — and the caller decides how to present that
    rather than having a guess made for it.

    Language-agnostic: the qualified-name portion of the symbol_id is
    normalized across ``.``, ``::`` and ``/`` separators before matching, so
    callers can pass any of ``Class.method``, ``Class::method``, or
    ``Class/method`` and still resolve. Only the name part is normalized —
    file paths are never rewritten.
    """
    file_path, name = parse_symbol_id(symbol_id)

    # 1. Exact symbol_id — try every separator variant. The same query also
    #    reads the members of an overload set the id names, which carry a
    #    discriminator (``Validate.java::Validate::notNull`` -> ``notNull#1``,
    #    ``notNull#2``); they answer only when no row matches exactly. A
    #    count-only id (``put#1``) also reads the members typed under it
    #    (``put#1(String)``).
    variants = symbol_id_variants(symbol_id)
    res = await session.execute(
        select(WikiSymbol).where(
            WikiSymbol.repository_id == repo_id,
            or_(
                WikiSymbol.symbol_id.in_(variants),
                *(
                    WikiSymbol.symbol_id.like(f"{escape_like(sid)}{tail}%", escape=LIKE_ESCAPE)
                    for sid in variants
                    for tail in ("#", "(")
                ),
            ),
        )
    )
    found = list(res.scalars().all())
    rows = [row for row in found if row.symbol_id in variants] or [
        row
        for row in found
        if base_symbol_id(row.symbol_id) in variants or untyped_symbol_id(row.symbol_id) in variants
    ]
    if rows:
        return await order_indexed_candidates(session, repo_id, rows, file_path, name)

    variants = name_variants(name)

    # 2. Match on (file_path, qualified_name) across name variants.
    if file_path and name:
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.file_path == file_path,
                WikiSymbol.qualified_name.in_(variants),
            )
        )
        rows = list(res.scalars().all())
        if rows:
            return await order_indexed_candidates(session, repo_id, rows, file_path, name)

        # 3. Match on (file_path, name) — last segment of qualified name.
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.file_path == file_path,
                WikiSymbol.name == bare_name(name),
            )
        )
        rows = list(res.scalars().all())
        if rows:
            return await order_indexed_candidates(session, repo_id, rows, file_path, name)

    # 4. Suffix file-path match — the caller passed a bare filename or partial
    #    path ("answer.py::get_answer") instead of the full indexed path.
    #    Resolve against any file whose path ends with that segment on a "/"
    #    boundary, on the bare leaf name, so a remembered filename is not a
    #    dead end.
    if file_path and name:
        esc = escape_like(file_path.strip("/").replace("\\", "/"))
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.name == bare_name(name),
                or_(
                    WikiSymbol.file_path == file_path.strip("/").replace("\\", "/"),
                    WikiSymbol.file_path.like(f"%/{esc}", escape=LIKE_ESCAPE),
                ),
            )
        )
        rows = list(res.scalars().all())
        if rows:
            return await order_indexed_candidates(session, repo_id, rows, file_path, name)

    # 5. A qualified name with no file ("Client.send", "Command::Find"): the
    #    head is a class, not a path, so match the qualified_name tail
    #    repo-wide. qualified_name is module-prefixed and dotted.
    dotted = _pathless_qualified_name(symbol_id)
    if dotted:
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.name == bare_name(dotted),
                or_(
                    WikiSymbol.qualified_name == dotted,
                    WikiSymbol.qualified_name.like(
                        f"%.{escape_like(dotted)}", escape=LIKE_ESCAPE
                    ),
                ),
            )
        )
        rows = _exact_case_first(list(res.scalars().all()), dotted)
        return await order_indexed_candidates(session, repo_id, rows, None, dotted)

    return []


def _exact_case_first(rows: list[WikiSymbol], dotted: str) -> list[WikiSymbol]:
    """The rows naming *dotted* in its exact case, else every row.

    SQL LIKE folds ASCII case on SQLite, so ``Service.Search`` also reads
    ``service.Search``; an exact-case hit is the one asked for. Ceiling:
    exclusion runs after this, so an excluded exact-case row still hides a
    visible case-folded one; passing the spec in is the fix.
    """
    return [r for r in rows if _names_query(dotted, None, r.qualified_name)] or rows


def file_head(base: str) -> tuple[str, bool]:
    """``(name half, whether a file head was split off)`` for a discriminator-free id.

    The head before the first ``::`` is a file when it has a path separator or
    ends in a registered file extension (``src/a.py::f``, ``main.go::F``);
    otherwise (``Store::Find``, ``httpx.Client::send``) it is a type and the
    whole id is the name. One rule for both the lookup ladder and
    ``match_note``, so they never disagree about what a target names.
    """
    head, sep, tail = base.partition("::")
    if any(c in head for c in "/\\") or (
        sep and os.path.splitext(head)[1] in REGISTRY.all_extensions()
    ):
        return (tail if sep else base), True
    return base, False


def _pathless_qualified_name(symbol_id: str) -> str | None:
    """The dotted ``Class.method`` a path-less target names, else None.

    An overload discriminator is dropped, since qualified_name never carries
    one, so ``Validate::notNull#1`` answers with the whole overload set.
    """
    base = split_symbol_id(symbol_id)[0]
    if file_head(base)[1]:
        return None
    dotted = name_variants(base)[0] if base else ""
    return dotted if "." in dotted else None



#: How many "did you mean" ids a missed target carries.
NEAREST_LIMIT = 5
#: ``difflib.get_close_matches`` cutoff. A ratio is 2*M/(a+b) with M <= the
#: shorter length, so a name outside [3a/7, 7a/3] of the query's length ``a``
#: can never pass it; the pools below filter on that window in SQL.
_NEAREST_CUTOFF = 0.6
#: Backstop caps for a repo-wide miss. Names are read closest length first,
#: so the cap drops the least likely names; past it a match is missed (a
#: trigram index on ``name`` is the upgrade). Rows are capped the same way;
#: a file-scoped miss reads every symbol of the one file.
_NEAREST_NAME_POOL = 2000
_NEAREST_ROW_POOL = 500
#: Pages of ``_NEAREST_ROW_POOL`` rows read while excluded files fill them. A
#: pathspec has no SQL form, so exclusion runs here; past this many pages a
#: match behind excluded rows is missed.
_NEAREST_MAX_PAGES = 10


def _length_window(n: int) -> tuple[int, int]:
    # [ceil(3n/7), floor(7n/3)] for the 0.6 cutoff, in integers so a boundary
    # length (n=7 allows 3) is not lost to float rounding.
    return (3 * n + 6) // 7, 7 * n // 3


async def _close_values(session, column, query: str, *where) -> list[str]:
    """Values of ``column`` close to ``query``, from a bounded SQL pool.

    The pool is values sharing the query's first letter in either case
    (``lower()`` on both sides, so SQLite and PostgreSQL agree) inside the
    length window, closest length first.
    """
    lo, hi = _length_window(len(query))
    res = await session.execute(
        select(column)
        .where(
            *where,
            func.lower(column).like(f"{escape_like(query[0].lower())}%", escape=LIKE_ESCAPE),
            func.length(column).between(lo, hi),
        )
        .group_by(column)
        .order_by(func.abs(func.length(column) - len(query)), column)
        .limit(_NEAREST_NAME_POOL)
    )
    values = [v for v in res.scalars().all() if v]
    return difflib.get_close_matches(query, values, n=NEAREST_LIMIT, cutoff=_NEAREST_CUTOFF)


async def _allowed_rows(session, stmt, exclude_spec: Any, *, capped: bool) -> list:
    """Rows of ``stmt`` outside excluded files; with ``capped``, up to the row pool.

    The cap counts allowed rows, so excluded ones cannot fill it: pages are
    read until it is met or the rows run out, at most ``_NEAREST_MAX_PAGES``.
    """
    if not capped:
        res = await session.execute(stmt)
        return [r for r in res.all() if not is_excluded(r.file_path, exclude_spec)]
    rows: list = []
    for page_no in range(_NEAREST_MAX_PAGES):
        res = await session.execute(
            stmt.limit(_NEAREST_ROW_POOL).offset(page_no * _NEAREST_ROW_POOL)
        )
        page = res.all()
        rows += [r for r in page if not is_excluded(r.file_path, exclude_spec)]
        if len(page) < _NEAREST_ROW_POOL or len(rows) >= _NEAREST_ROW_POOL:
            break
    return rows[:_NEAREST_ROW_POOL]


async def nearest_symbol_ids(
    session,
    repo_id: str,
    query: str,
    file_path: str | None = None,
    exclude_spec: Any = None,
) -> list[str]:
    """Up to five symbol ids whose names read closest to ``query``, best first.

    ``query`` is the name a target missed (``sned``, ``Clinet.send``). With
    ``file_path`` the pool is that file's symbols, else names repo-wide; a
    qualified query (``Clinet.send``) also narrows by the closest parent
    names, so a common method name cannot crowd out the class asked for.
    Each candidate is compared on as many trailing qualified-name segments
    as the query has; symbols in files ``exclude_spec`` matches are never
    offered. Empty when nothing is close.
    """
    dotted = name_variants(query)[0] if query else ""
    bare = bare_name(dotted)
    if not bare:
        return []
    where = [WikiSymbol.repository_id == repo_id]
    if file_path:
        where.append(WikiSymbol.file_path == file_path)
    else:
        close = await _close_values(session, WikiSymbol.name, bare, *where)
        if not close:
            return []
        where.append(WikiSymbol.name.in_(close))
        qualifier = dotted.rsplit(".", 2)[-2] if "." in dotted else ""
        if qualifier:
            parents = await _close_values(session, WikiSymbol.parent_name, qualifier, *where)
            if parents:
                where.append(WikiSymbol.parent_name.in_(parents))
    stmt = (
        select(
            WikiSymbol.symbol_id,
            WikiSymbol.name,
            WikiSymbol.qualified_name,
            WikiSymbol.file_path,
        )
        .where(*where)
        .order_by(WikiSymbol.symbol_id)
    )
    rows = await _allowed_rows(session, stmt, exclude_spec, capped=not file_path)
    depth = dotted.count(".") + 1
    by_key: dict[str, list[str]] = {}
    for sid, name, qualified, _path in rows:
        key = ".".join(_dotted(qualified or name).split(".")[-depth:])
        by_key.setdefault(key, []).append(sid)
    keys = difflib.get_close_matches(
        dotted, list(by_key), n=NEAREST_LIMIT, cutoff=_NEAREST_CUTOFF
    )
    return [sid for key in keys for sid in by_key[key]][:NEAREST_LIMIT]


async def spotlight_owners(
    session, repo_id: str, keys: set[tuple[str, str]]
) -> dict[tuple[str, str], WikiSymbol]:
    """The symbol each ``(file, name)`` spotlight documents: the file's first of that name.

    A spotlight's id is ``path::name`` and generation picks the first symbol
    by line with that name, so a later same-named symbol (a second class's
    ``__init__``) does not own the page.
    """
    if not keys:
        return {}
    rows = await session.execute(
        select(WikiSymbol)
        .where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_({path for path, _ in keys}),
            WikiSymbol.name.in_({name for _, name in keys}),
        )
        .order_by(WikiSymbol.start_line)
    )
    owners: dict[tuple[str, str], WikiSymbol] = {}
    for row in rows.scalars().all():
        key = (row.file_path, row.name)
        if key in keys:
            owners.setdefault(key, row)
    return owners


def _served_by_id(target: str, served: Any) -> bool:
    """True when *target* is *served*'s own id in any separator or overload form."""
    sid = getattr(served, "symbol_id", None)
    if not sid or "::" not in target:
        return False
    forms = {sid, base_symbol_id(sid), untyped_symbol_id(sid)}
    return any(v in forms for v in symbol_id_variants(target.strip()))


def _queried_name(target: str) -> str:
    """The name half of *target*: after a file head (see ``file_head``), else the whole target."""
    return file_head(split_symbol_id(target.strip())[0])[0]


def match_note(target: str, served: Any, match_count: int) -> str | None:
    """One line saying the served symbol is not the one exact, unique match.

    None when *served* is exactly what *target* names (its own id, or its
    name in the exact case) and nothing else matches; otherwise names the
    case difference, a different name, or how many symbols matched, so a
    substitution is never silent.
    """
    parts: list[str] = []
    named = True if _served_by_id(target, served) else None
    if named is None:
        query = _queried_name(target)
        named = _names_query(query, served.name, served.qualified_name)
    if named is None:
        parts.append(
            f"No symbol is named {query!r}; this is the closest name, {served.name!r}."
            + (" Other partial matches are in candidates." if match_count > 1 else "")
        )
    elif named is False:
        parts.append(f"No symbol matches {query!r} in its exact case; this one differs in case.")
    if named is not None and match_count > 1:
        parts.append(
            f"{match_count} symbols match; the best ranked (production code first) is "
            "served, others are in candidates."
        )
    return " ".join(parts) or None
