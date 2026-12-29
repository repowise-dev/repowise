"""Symbol and path search backing ``search_codebase`` modes (issue #484).

Where the concept path (in :mod:`tool_search`) searches the wiki vector store,
this module searches RepoWise's own persisted structural index — ``WikiSymbol``
for the canonical symbol rows and ``GraphNode`` for the ranking signals
(pagerank, betweenness, entry-point, test status). Identifier- and path-shaped
queries that used to bottom out in a ``grep_hint`` now resolve to the actual
indexed symbol/file, and each result carries the ``symbol_id``/``file``/line
bounds plus a ``next`` pointer (``get_symbol`` / ``get_context``) so the agent
can pipe straight into byte-level retrieval.

No new index: every field served here was already persisted at ingest time.
``WikiSymbol`` is treated as canonical (it is what ``get_symbol`` resolves
against, so a symbol surfaced here is always retrievable); ``GraphNode`` is a
left-join used only for ranking and degrades gracefully when a symbol has no
graph node.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from typing import Any, NamedTuple

from sqlalchemy import and_, case, func, or_, select

from repowise.core.code_origin import prefer_production
from repowise.core.persistence.batches import scalars_in
from repowise.core.persistence.crud.tombstoned_pages import deleted_file_paths
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode, Page, WikiSymbol
from repowise.core.stack_trace import (
    frame_basenames,
    map_to_repo_paths,
    parse_trace,
)
from repowise.server._test_flags import FileTestFlags, file_test_flags
from repowise.server.mcp_server._graph_files import per_index
from repowise.server.mcp_server._helpers import (
    LIKE_ESCAPE,
    _get_exclude_spec,
    _get_repo,
    escape_like,
    is_excluded,
)
from repowise.server.mcp_server._origin_rank import (
    demoted_origins,
    file_origins,
    is_demoted_path,
)
from repowise.server.mcp_server._query_shape import (
    _MAX_ALTERNATIVES,
    _name_lookup_keys,
    _names_symbol,
    _qual_norm,
    alternation_parts,
    defined_identifiers,
    is_issue_shaped,
    path_tokens,
)
from repowise.server.mcp_server._retrieval_rank import (
    _identifier_words,
    path_word_counts,
    path_words,
)
from repowise.server.mcp_server._search_scope import searched, searched_clause
from repowise.server.mcp_server._symbol_lookup import body_kinds, declared_bodies, symbol_rank_key

# Candidate ceiling: scoring/sorting happens in Python, so the SQL pre-filter
# caps how many rows we pull. Generous enough that the true top-`limit` is
# always inside the window, bounded so a pathological LIKE can't load the table.
_MAX_CANDIDATES = 400

# Internal row key: which alternative of an ``a|b`` path query found the file.
# Read and dropped before serving (``tool_search.structured``).
ALTERNATIVE = "_alternative"

# An exact match scores at least 160 and any other match at most about 110, so
# these reorder symbols inside their tier without crossing it: an exact test
# match (130) still beats every fuzzy production match, even one in a file
# the query names (125).
_DEMOTED_SYMBOL_PENALTY = 30.0
_NAMED_FILE_BOOST = 15.0

# Every origin a query can ask for; with none asked for, production leads kind.
_ALL_DEMOTED = demoted_origins("")


def _tokens(text: str | None) -> set[str]:
    """Lowercase token set, splitting on non-alnum AND camelCase humps.

    ``GitIndexer.index_repo`` -> {git, indexer, index, repo}. Tokens shorter
    than two chars are dropped (they match too broadly to be useful signal).
    """
    if not text:
        return set()
    out: set[str] = set()
    for part in re.split(r"[^A-Za-z0-9]+", text):
        if not part:
            continue
        # Insert boundaries at camelCase humps (fooBar, HTTPServer).
        camel = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", part)
        camel = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", camel)
        for tok in camel.split():
            t = tok.lower()
            if len(t) >= 2:
                out.add(t)
    return out


def _stem(word: str) -> str:
    """``files`` -> ``file``: enough inflection folding to match prose to names."""
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def _singulars(word: str) -> set[str]:
    """*word* and each singular a regular plural of it could come from.

    ``classes`` -> ``{classes, classe, class}``, ``factories`` adds ``factory``.
    Two words match when their sets overlap, so ``caches`` still meets
    ``cache`` and ``responses`` meets ``response``, which no single rule for
    ``-es`` gets right for both. Ceiling: regular English plurals.
    """
    out = {word}
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        out.add(word[:-1])
        if len(word) > 4 and word.endswith("es"):
            out.add(word[:-2])
        if len(word) > 4 and word.endswith("ies"):
            out.add(word[:-3] + "y")
    return out


def _score_symbol(
    row: WikiSymbol,
    gnode: GraphNode | None,
    qtokens: set[str],
    qnorm: str,
    *,
    demoted: bool = False,
    in_named_file: bool = False,
) -> float:
    """Rank a candidate symbol against the query (higher = better).

    Tiers, in priority order: exact name / qualified-name match, the query's
    leaf token naming the symbol, query-token coverage, substring fallback,
    then graph-centrality and entry-point boosts. *demoted* (a test, generated
    or vendored file by ``code_origin`` the query does not ask for) costs a
    symbol enough to rank below production code of its own tier, exact
    matches included, but never below a weaker production match.
    *in_named_file* (the query names the symbol's file) lifts it within its tier.
    """
    name = (row.name or "").lower()
    qn = _qual_norm(row.qualified_name)
    # Plurals folded on both sides, so ``type`` covers ``declared_types_in``.
    forms = set().union(*map(_singulars, _tokens(row.name) | _tokens(row.qualified_name)))
    covered = sum(1 for t in qtokens if _singulars(t) & forms)

    score = 0.0
    # Exact match on the bare name or the (separator-normalised) qualified name.
    exact = bool(qnorm) and qnorm in (name, qn)
    if exact:
        score += 100.0
    # The query explicitly names the leaf identifier (e.g. "...index_repo").
    if name and name in qtokens:
        score += 40.0
    # Token coverage: how much of the query the symbol's tokens account for.
    if qtokens:
        score += 30.0 * (covered / len(qtokens))
        if covered == len(qtokens):  # every query token is present
            score += 20.0
    # Substring fallback for partial identifiers ("index_re").
    if qnorm and (qnorm in name or qnorm in qn):
        score += 10.0

    # Graph signals — bounded so a high-pagerank file can't outrank a real
    # name match. pagerank/betweenness are small floats; cap their reach.
    # Exact matches tie here and `symbol_rank_key` orders them instead.
    if gnode is not None and not exact:
        score += min(gnode.pagerank or 0.0, 0.1) * 50.0
        score += min(gnode.betweenness or 0.0, 0.1) * 20.0
        if gnode.is_entry_point:
            score += 3.0

    if demoted:
        score -= _DEMOTED_SYMBOL_PENALTY
    if in_named_file:
        score += _NAMED_FILE_BOOST
    return score


def _symbol_kind_for_request_kind(kind: str | None, is_test: bool) -> bool:
    """Whether a symbol passes the coarse ``kind`` filter (implementation/test).

    Symbols only ever come from code files, so ``config``/``doc`` never match a
    symbol — those kinds filter symbol search to empty by design (the caller
    wanted a manifest or a doc page, not a symbol).
    """
    if not kind or kind == "code":
        return True
    if kind == "test":
        return is_test
    if kind == "implementation":
        return not is_test
    return False  # config / doc: symbols don't qualify


def _candidate_filter(qtokens: set[str], qnorm: str):
    """Build the SQL OR-clause that pre-selects scoring candidates.

    Exact name/qualified-name equality plus a LIKE per query token (length
    >= 2). Keeps the Python-side scoring window small without missing the
    real top hits.
    """
    clauses = []
    if qnorm:
        # Case-insensitive equality — WikiSymbol.name keeps original casing and
        # SQLite "=" is case-sensitive, so a lowercased qnorm would never match.
        clauses.append(func.lower(WikiSymbol.name) == qnorm)
        clauses.append(
            WikiSymbol.qualified_name.ilike(f"%{escape_like(qnorm)}%", escape=LIKE_ESCAPE)
        )
    # Every singular form, so ``classes`` still finds ``MyClass``, and a ``-y``
    # word cut to its stem, so ``factory`` still finds ``createFactories``. A
    # form that contains another adds nothing to a substring match.
    forms = {
        f[:-1] if len(f) > 3 and f.endswith("y") else f
        for f in set().union(*map(_singulars, qtokens))
    }
    for form in forms:
        if any(other != form and other in form for other in forms):
            continue
        esc = escape_like(form)
        clauses.append(WikiSymbol.name.ilike(f"%{esc}%", escape=LIKE_ESCAPE))
        clauses.append(WikiSymbol.qualified_name.ilike(f"%{esc}%", escape=LIKE_ESCAPE))
    return or_(*clauses) if clauses else None


def _symbol_result(row: WikiSymbol, score: float, kinds: Mapping[str, str]) -> dict:
    """Shape one symbol row into the issue #484 result contract.

    *kinds* is what ``body_kinds`` says of the rows shown.
    """
    return {
        "type": "symbol",
        "symbol_id": row.symbol_id,
        "name": row.name,
        "kind": kinds.get(row.symbol_id, row.kind),
        "file": row.file_path,
        "start_line": row.start_line,
        "end_line": row.end_line,
        "signature": row.signature or "",
        "qualified_name": row.qualified_name,
        "language": row.language,
        "score": round(score, 4),
        "next": "get_symbol",
    }


async def indexed_names(contexts: list, query: str) -> set[str]:
    """The indexed symbol names ``query`` could name, each also lowered: the
    ``names`` container ``_embedded_identifiers`` validates against."""
    keys = _name_lookup_keys(query)
    names: set[str] = set()
    if not keys:
        return names
    lower_keys = sorted({k.lower() for k in keys})
    for ctx in contexts:
        async with get_session(ctx.session_factory) as session:
            repository = await _get_repo(session)
            res = await session.execute(
                select(WikiSymbol.name)
                .distinct()
                .where(
                    WikiSymbol.repository_id == repository.id,
                    or_(
                        WikiSymbol.name.in_(sorted(keys)),
                        func.lower(WikiSymbol.name).in_(lower_keys),
                    ),
                )
            )
            names.update(name for (name,) in res.all() if name)
    return names | {name.lower() for name in names}


# Names so common, or so generic, that a definition of one says nothing about
# the question.
_COMMON_NAMES = frozenset(
    {"__init__", "__call__", "__main__", "main", "init", "test", "setup", "close", "start", "stop",
     "handle", "call", "name", "value", "data", "self", "index", "create", "update", "delete",
     "load", "save", "read", "write", "open", "parse", "build", "execute", "process", "invoke",
     "config", "result", "error", "client", "model", "utils", "types", "base", "manager",
     "handler", "options", "settings", "context", "request", "response"}
)
_MAX_NAMED_LOOKUPS = 5
# An identifier defined in more files than this names none of them.
_MAX_DEFINING_FILES = 3
# Basenames per query, so a long trace stays far under SQLite's expression limits.
_BASENAME_CHUNK = 20


class IssueFiles(NamedTuple):
    traced: list[str]  # on a pasted stack trace, innermost user frame first
    named: list[str]  # defining an identifier the question names, not already traced


def _named_lookups(text: str, names: set[str]) -> list[str]:
    out: list[str] = []
    for token in defined_identifiers(text, names):
        leaf = token.rsplit(".", 1)[-1]
        if len(leaf) >= 4 and leaf.lower() not in _COMMON_NAMES and leaf not in out:
            out.append(leaf)
    return out[:_MAX_NAMED_LOOKUPS]


async def _traced_files(session, repo_id: str, frames: list) -> list[str]:
    bases = sorted(frame_basenames(frames))
    indexed: list[str] = []
    for i in range(0, len(bases), _BASENAME_CHUNK):
        res = await session.execute(
            select(GraphNode.node_id).where(
                GraphNode.repository_id == repo_id,
                GraphNode.node_type == "file",
                or_(
                    *(
                        or_(
                            GraphNode.node_id == base,
                            GraphNode.node_id.like(f"%/{escape_like(base)}", escape=LIKE_ESCAPE),
                        )
                        for base in bases[i : i + _BASENAME_CHUNK]
                    )
                ),
            )
        )
        indexed.extend(node_id for (node_id,) in res.all())
    return map_to_repo_paths(frames, indexed)


async def _defining_files(session, repo_id: str, idents: list[str]) -> list[str]:
    lower_idents = sorted({i.lower() for i in idents})
    res = await session.execute(
        select(WikiSymbol.name, WikiSymbol.file_path).where(
            WikiSymbol.repository_id == repo_id,
            or_(
                WikiSymbol.name.in_(sorted(idents)),
                func.lower(WikiSymbol.name).in_(lower_idents),
            ),
        )
    )
    rows = list(res.all())
    out: list[str] = []
    flags = await file_test_flags(session, repo_id, (path for _, path in rows))
    for ident in idents:
        files = sorted(
            {fp for name, fp in rows if fp and _names_symbol(ident, {name, name.lower()})}
        )
        files = prefer_production(files, test_flags=flags)
        if len(files) <= _MAX_DEFINING_FILES:
            out.extend(f for f in files if f not in out)
    return out


async def issue_files(ctx: Any, text: str, names: set[str] | None = None) -> IssueFiles:
    """Files ``text`` names as an issue would: those on a pasted stack trace,
    and those defining an identifier it names.

    Empty when ``is_issue_shaped`` says no; then nothing past ``indexed_names``
    is queried. ``names`` is that set when the caller already loaded it. The
    trace is parsed once here and shared with the shape check.
    """
    frames = parse_trace(text)
    if names is None:
        names = await indexed_names([ctx], text)
    if not is_issue_shaped(text, names, frames):
        return IssueFiles([], [])
    idents = _named_lookups(text, names)
    traced: list[str] = []
    named: list[str] = []
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        if frames:
            traced = await _traced_files(session, repository.id, frames)
        if idents:
            named = [p for p in await _defining_files(session, repository.id, idents) if p not in traced]
    spec = _get_exclude_spec(ctx.path)
    return IssueFiles(
        [p for p in traced if searched(p) and not is_excluded(p, spec)],
        [p for p in named if searched(p) and not is_excluded(p, spec)],
    )


async def _symbol_graph(
    session: Any, repo_id: str, rows: Collection[WikiSymbol]
) -> tuple[dict[str, GraphNode], FileTestFlags]:
    """Load symbol ranking signals and their owning files' flags together."""
    node_ids = {r.symbol_id for r in rows} | {r.file_path for r in rows}
    stmt = select(GraphNode).where(GraphNode.repository_id == repo_id)
    nodes = {g.node_id: g for g in await scalars_in(session, stmt, GraphNode.node_id, node_ids)}
    flags = FileTestFlags.from_nodes(
        (p, g.is_test, g.language) for p, g in nodes.items() if g.node_type == "file"
    )
    return nodes, flags


async def _by_real_kind(
    session: Any, repo_id: str, rows: list[WikiSymbol], symbol_kind: str | None
) -> tuple[list[WikiSymbol], dict[str, str]]:
    """*rows* of the kind *symbol_kind*, and the kind of each that is stored as another one:
    a body can be stored as another kind than the declaration that passed the filter."""
    if symbol_kind:
        bodies = await declared_bodies(session, repo_id, rows)
        if missing := set(filter(None, bodies.values())) - {r.symbol_id for r in rows}:
            stmt = select(WikiSymbol).where(
                WikiSymbol.repository_id == repo_id,
                WikiSymbol.symbol_id.in_(missing),
                searched_clause(WikiSymbol.file_path),
            )
            rows = [*rows, *(await session.execute(stmt)).scalars().all()]
    kinds = await body_kinds(session, repo_id, rows)
    if symbol_kind:
        rows = [r for r in rows if kinds.get(r.symbol_id, r.kind) == symbol_kind]
    return rows, kinds


async def search_symbols_single(
    ctx: Any,
    query: str,
    limit: int,
    *,
    symbol_kind: str | None = None,
    kind: str | None = None,
    context: str | None = None,
) -> list[dict]:
    """Symbol search against one repo context. Returns ranked result dicts.

    *context* is the whole query *query* was taken from (one name of several):
    whether it asks about tests (or generated or vendored code), and the files
    it names, are read from it.
    """
    context = context or query
    demoted = demoted_origins(context)
    named_files = [_norm_path(t) for t in path_tokens(context)]
    qnorm = query.strip().lower()
    qtokens = _tokens(query)
    clause = _candidate_filter(qtokens, qnorm)
    if clause is None:
        return []

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        stmt = select(WikiSymbol).where(
            WikiSymbol.repository_id == repository.id,
            clause,
            searched_clause(WikiSymbol.file_path),
        )
        if symbol_kind:
            stmt = stmt.where(WikiSymbol.kind == symbol_kind)
        # Front-load exact name matches and shorter names so the candidate cap
        # can never evict the true top hit on a common token (e.g. "index"
        # LIKE-matching thousands of rows). Scoring still re-ranks in Python.
        stmt = stmt.order_by(
            case((func.lower(WikiSymbol.name) == qnorm, 0), else_=1),
            func.length(WikiSymbol.name),
        ).limit(_MAX_CANDIDATES)
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return []

        rows, kinds = await _by_real_kind(session, repository.id, rows, symbol_kind)
        gmap, flags = await _symbol_graph(session, repository.id, rows)
        deleted = await deleted_file_paths(session, repository.id, {r.file_path for r in rows})
        origins = (
            await file_origins(
                session, repository.id, {r.file_path for r in rows}, test_flags=flags
            )
            if demoted
            else {}
        )

    spec = _get_exclude_spec(ctx.path)
    scored: list[tuple[float, WikiSymbol]] = []
    for row in rows:
        if is_excluded(row.file_path, spec) or row.file_path in deleted:
            continue
        g = gmap.get(row.symbol_id)
        # The kind filter includes fixtures and other test support.
        is_test = flags.is_test_material(row.file_path or "", row.language)
        if not _symbol_kind_for_request_kind(kind, is_test):
            continue
        score = _score_symbol(
            row,
            g,
            qtokens,
            qnorm,
            demoted=is_demoted_path(row.file_path or "", demoted, origins),
            in_named_file=_in_named_file(row.file_path or "", named_files),
        )
        scored.append((score, row))

    def _rank(pair: tuple[float, WikiSymbol]) -> tuple:
        score, row = pair
        file_node = gmap.get(row.file_path)
        return (
            -score,
            symbol_rank_key(
                query,
                name=row.name,
                qualified_name=row.qualified_name,
                kind=kinds.get(row.symbol_id, row.kind),
                path=row.file_path,
                language=row.language,
                parent_name=row.parent_name,
                centrality=(file_node.pagerank or 0.0) if file_node is not None else 0.0,
                by_origin=demoted >= _ALL_DEMOTED,
                is_test=flags.get(row.file_path),
            ),
            row.symbol_id or "",
        )

    # Highest score first; equal scores (every exact match) by the shared key.
    scored.sort(key=_rank)
    return [_symbol_result(row, score, kinds) for score, row in scored[:limit]]


def _norm_path(path: str) -> str:
    return path.lower().replace("\\", "/").removeprefix("./")


def _in_named_file(path: str, named: list[str]) -> bool:
    """Whether *path* is a file the query names, whole or by its trailing segments."""
    p = _norm_path(path)
    return any(p == n or p.endswith("/" + n) for n in named)


def _path_score(target_path: str, qnorm: str) -> float:
    """Rank a file path against a path-shaped query (higher = better)."""
    tp = target_path.lower()
    base = tp.rsplit("/", 1)[-1]
    score = 0.0
    if tp == qnorm or base == qnorm:
        score += 100.0
    if base.startswith(qnorm) or base == qnorm:
        score += 40.0
    if qnorm in tp:
        score += 20.0
    # A whole directory name ("filters_toml", "src/utils") lists that folder.
    if f"/{qnorm.strip('/')}/" in f"/{tp}":
        score += 10.0
    # Prefer the shallower / shorter path among equal matches.
    score -= len(tp) * 0.001
    return score


def _word_path_score(path: str, words: list[str]) -> float | None:
    """Score ``path`` when every query word names one of its words (the last
    may be a prefix), else ``None``. Below any substring hit: filename words
    count above directory words, shorter paths first."""
    low = path.lower()
    if not all(w in low for w in words):
        return None
    every = path_words(path, min_len=1)
    base = path_words(path.rsplit("/", 1)[-1], min_len=1)

    def names(i: int, pool: set[str]) -> bool:
        w = words[i]
        return w in pool or (i == len(words) - 1 and any(p.startswith(w) for p in pool))

    if not all(names(i, every) for i in range(len(words))):
        return None
    in_base = sum(names(i, base) for i in range(len(words)))
    return 5.0 + 5.0 * in_base / len(words) - len(low) * 0.001


_INNER_GLOB = re.compile(r"\w[*?]+\w")


def _word_path_hits(query: str, paths: Sequence[str]) -> dict[str, float]:
    """Paths a spaced or compound query names word by word (``poll backoff``
    -> ``command-poll-backoff.ts``), best ``_MAX_CANDIDATES`` by score. A glob
    at a word's edge is dropped (``filters_toml *.toml`` -> filters, toml); one
    inside a word (``tool_*_overview``) is left to substring matching."""
    if _INNER_GLOB.search(query):
        return {}
    words = _identifier_words(query)
    if not words:
        return {}
    scored = {p: s for p in paths if (s := _word_path_score(p, words)) is not None}
    return dict(sorted(scored.items(), key=lambda kv: (-kv[1], kv[0]))[:_MAX_CANDIDATES])


class PathIndex(NamedTuple):
    paths: tuple[str, ...]  # every file page's path
    word_counts: Counter[str]  # path word -> how many paths carry it


async def file_path_index(session: Any, repo_id: str) -> PathIndex:
    """The repo's file paths and their word counts, built once per index state."""

    async def build() -> PathIndex:
        res = await session.execute(
            select(Page.target_path).where(
                Page.repository_id == repo_id, Page.page_type == "file_page"
            )
        )
        paths = tuple(p for (p,) in res.all() if p)
        return PathIndex(paths, path_word_counts(list(paths)))

    return await per_index(session, repo_id, "search_file_paths", build, persist=True)


async def search_paths_single(ctx: Any, query: str, limit: int) -> list[dict]:
    """Path search against one repo context. Returns ranked file result dicts.

    An ``a|b|c`` query searches each alternative on its own, as ``lines``
    does; each row carries ``ALTERNATIVE`` (its alternative's index, first
    match wins) so the caller can serve the alternatives in turn after
    merging repos by score.
    """
    parts = alternation_parts(query)
    if not parts:
        return await _search_one_path(ctx, query, limit)
    seen: set[str] = set()
    rows: list[dict] = []
    # Paths match case-insensitively, so ``test|Test`` is one alternative.
    # One search per alternative, capped at ``_MAX_ALTERNATIVES`` as the
    # line search is: a few indexed lookups each.
    unique = list(dict.fromkeys(p.lower() for p in parts))
    for i, part in enumerate(unique[:_MAX_ALTERNATIVES]):
        for row in await _search_one_path(ctx, part, limit):
            if row["file"] not in seen:
                seen.add(row["file"])
                rows.append({**row, ALTERNATIVE: i})
    return rows


async def _search_one_path(ctx: Any, query: str, limit: int) -> list[dict]:
    """Path search for one query (one alternative of an ``a|b`` query).

    Only the path-shaped words of ``query`` are matched (``path_tokens``), so
    words around a path do not empty the result; the whole query is matched
    when it carries none, as a substring and then word by word.
    """
    # Path mode is substring matching, so boundary ``*?`` markers carry no
    # information and are stripped. Mid-string globs (``src/*/main.py``) are
    # left alone: a substring match cannot honour them, so stripping there
    # would change the query.
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        index = await file_path_index(session, repository.id)
        tokens = path_tokens(query, index.paths)
        qnorms = [
            q
            for q in (t.strip().lower().replace("\\", "/").strip("*?") for t in tokens or [query])
            if q
        ]
        if not qnorms:
            return []
        # Config, data and test files are indexed without a file page, so the
        # page table alone never lists them.
        pageless = await _indexed_files(
            session, repository.id, qnorms, [] if tokens else _identifier_words(query)
        )
        # A query carrying no path also matches paths by their words.
        word_hits = {} if tokens else _word_path_hits(query, [*index.paths, *pageless])
        res = await session.execute(
            select(Page.id, Page.title, Page.target_path, Page.freshness_status).where(
                Page.repository_id == repository.id,
                Page.page_type == "file_page",
                or_(
                    *(
                        Page.target_path.ilike(f"%{escape_like(q)}%", escape=LIKE_ESCAPE)
                        for q in qnorms
                    ),
                    Page.target_path.in_(list(word_hits)),
                ),
            )
        )
        rows = res.all()
        paged = {target_path for _, _, target_path, _ in rows}
        rows += [
            (None, None, path, None)
            for path in pageless
            if path not in paged
            and (path in word_hits or any(q in path.lower() for q in qnorms))
        ]

    spec = _get_exclude_spec(ctx.path)
    scored: list[tuple[float, Any]] = []
    for page_id, title, target_path, freshness in rows:
        if not target_path or freshness == "tombstone":
            continue
        if is_excluded(target_path, spec) or not searched(target_path):
            continue
        substring = max(_path_score(target_path, q) for q in qnorms)
        score = max(substring, word_hits.get(target_path, substring))
        scored.append((score, (page_id, title, target_path)))

    scored.sort(key=lambda pair: (-pair[0], pair[1][2]))
    return [
        {
            "type": "file",
            **({"page_id": page_id, "title": title} if page_id else {}),
            "file": target_path,
            "score": round(score, 4),
            "next": "get_context",
        }
        for score, (page_id, title, target_path) in scored[:limit]
    ]


async def _indexed_files(
    session: Any, repo_id: str, qnorms: list[str], words: list[str]
) -> list[str]:
    """Live indexed file paths holding one of *qnorms*, or every one of *words*.

    Shortest first, so the candidate cap keeps the paths that rank best.
    """

    def holds(part: str) -> Any:
        return GraphNode.node_id.ilike(f"%{escape_like(part)}%", escape=LIKE_ESCAPE)

    every_word = [and_(*map(holds, words))] if words else []
    res = await session.execute(
        select(GraphNode.node_id)
        .where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "file",
            or_(*map(holds, qnorms), *every_word),
            searched_clause(GraphNode.node_id),
        )
        .order_by(func.length(GraphNode.node_id), GraphNode.node_id)
        .limit(_MAX_CANDIDATES)
    )
    paths = [node_id for (node_id,) in res.all() if node_id]
    deleted = await deleted_file_paths(session, repo_id, set(paths))
    return [p for p in paths if p not in deleted]
