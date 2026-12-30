"""Symbol retrieval keyed on the words a question is asked in.

RepoWise has always been able to search its structural symbol index, but only
when the caller happened to *type* a symbol: ``search_codebase`` routed to the
symbol leg on a bare identifier or on a snake_case / CamelCase token embedded
in prose, and ``get_answer`` anchored symbols through the same shape test. Ask
the identical question in English and the symbol index is never consulted:

    "_persist_symbols"                                    -> symbol leg runs
    "how does an incremental update persist symbols"      -> symbol leg silent

Those two callers want the same file. The shape of the sentence is not a
property of the codebase, so it should not decide which indexes get read.

This module removes the shape test. It takes the content words of a question
and searches ``wiki_symbols`` on them directly, because a symbol name is
*built out of* the same words a developer uses to describe it
(``persist`` + ``symbols`` -> ``_persist_symbols``).

Two guards keep that from turning into noise, both borrowed from how lexical
code search engines handle the same problem:

* **Saturation down-weighting**. A term matching a large share of the
  candidate window carries almost no information about which symbol is meant
  (``get``, ``config``, ``file``). Rather than hand-maintaining a blocklist of
  "generic" programming words, we measure it: a term whose per-term window
  came back full is worth a quarter of a term whose window did not. This is a
  cheap stand-in for IDF that needs no corpus statistics on disk.
* **Corroboration**. A single common word is not enough to seed a hit. A
  symbol has to cover either two distinct query terms, or one term that *is*
  its leaf name. So "how does the update command work" cannot drag in every
  symbol named ``update``, but "how does an incremental update persist
  symbols" can reach ``_persist_symbols``.

Per-term candidate windows (rather than one OR-clause with a global cap) are
load-bearing: with a single window, one common term's matches evict every
other term's before scoring ever runs, which is the failure that makes naive
prose-to-symbol search useless.
"""

from __future__ import annotations

import os
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from sqlalchemy import select

from repowise.core.persistence.crud.tombstoned_pages import deleted_file_paths
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import GraphNode, Page, WikiSymbol
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._graph_files import graph_file_paths, per_index
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    is_excluded,
)
from repowise.server.mcp_server._page_paths import PAGELESS_FILE, in_scope
from repowise.server.mcp_server._query_terms import _MAX_TERMS, STOPWORDS
from repowise.server.mcp_server._query_terms import content_terms as content_terms
from repowise.server.mcp_server._symbol_lookup import body_kinds
from repowise.server.mcp_server.tool_search_symbols import (
    _stem,
    _symbol_graph,
    _symbol_kind_for_request_kind,
    _symbol_result,
    _tokens,
    file_path_index,
)

# Rows pulled per term. Bounded per term so a common word cannot evict the
# rare word that actually identifies the symbol; small enough that a
# many-term question stays a handful of cheap scans.
_PER_TERM_CANDIDATES = 80

# A term whose window came back full matched at least this many rows, so we
# learn nothing from it about *which* symbol is meant. Kept as a multiplier
# rather than a drop: a saturated term is weak evidence, not none.
_SATURATED_TERM_WEIGHT = 0.25

# Score awarded per distinct query term a symbol's tokens cover, scaled by
# that term's weight. The absolute number is arbitrary, since these scores are
# only ever compared against each other, then fused by rank.
_TERM_MATCH_SCORE = 10.0

# Bonus when a term IS the symbol's whole name (``persist`` -> ``persist``),
# as opposed to being one token inside it (``persist`` -> ``_persist_symbols``).
_LEAF_NAME_BONUS = 15.0

# These names are common because they describe an operation, not a domain.
# They remain valid evidence when the owner, module, or path also agrees with
# the question; the bare member name alone is deliberately insufficient.
_GENERIC_MEMBER_NAMES = frozenset({"get", "run", "main"})

# A name built out of the question's words: at least this many of them, making
# up at least this share of the name's own words. Two common words meeting in
# one short name is rare even when each word alone is everywhere.
_NAME_COVER_MIN_WORDS = 2
_NAME_COVER_MIN_SHARE = 2 / 3
# A file name the question spells word for word, at least this long, is as
# specific as a page hit. Two words (``test_matcher``) often name a role, not a topic.
_FULL_COVER_MIN_WORDS = 3

# Words of a question the symbol leg ranks by rarity before keeping
# ``_MAX_TERMS`` of them. Ranking reads the in-memory name postings, so the
# pool is cheap; the cap only bounds a pasted stack trace.
_TERM_POOL = 32


class _SymbolTextIndex(NamedTuple):
    """One repo's symbols as plain text, by position, for in-process matching."""

    symbol_ids: tuple[str, ...]
    names: tuple[str, ...]
    paths: tuple[str, ...]
    # Lowercased name, qualified name and path, space-joined (no term has a
    # space, so none can match across two fields).
    haystacks: tuple[str, ...]
    postings: dict[str, tuple[int, ...]]  # name word -> positions whose name has it


async def _symbol_text_index(session, repo_id: str) -> _SymbolTextIndex:
    """Built once per index state; every question after that matches in memory.

    Scanning the symbol table per term with ``LIKE`` cost hundreds of
    milliseconds a term on a large repo, which made this leg the slowest part
    of a search. The table only changes with the index.
    """

    async def build() -> _SymbolTextIndex:
        res = await session.execute(
            select(
                WikiSymbol.symbol_id,
                WikiSymbol.name,
                WikiSymbol.qualified_name,
                WikiSymbol.file_path,
            ).where(WikiSymbol.repository_id == repo_id)
        )
        rows = res.all()
        postings: dict[str, list[int]] = {}
        for i, row in enumerate(rows):
            for word in _name_words(row[1]):
                postings.setdefault(word, []).append(i)
        return _SymbolTextIndex(
            tuple(row[0] for row in rows),
            tuple(row[1] or "" for row in rows),
            tuple(row[3] or "" for row in rows),
            tuple(f"{row[1] or ''} {row[2] or ''} {row[3] or ''}".lower() for row in rows),
            {word: tuple(pos) for word, pos in postings.items()},
        )

    return await per_index(session, repo_id, "prose_symbol_text", build, persist=True)


def _candidates_for_term(
    index: _SymbolTextIndex, term: str, scope: str | None = None
) -> tuple[list[int], bool]:
    """Up to :data:`_PER_TERM_CANDIDATES` symbols whose identity mentions *term*.

    Returns ``(positions, saturated)``. Shorter names first: a term is a larger
    share of a short name, so ``persist`` identifies ``persist_pages`` far
    more strongly than it identifies ``_persist_symbols_for_changed_files``,
    and the window should not be spent on the latter. A ``scope`` spends the
    window on symbols under it; whether the term is saturated (too common to
    tell symbols apart) is still judged over the whole repository, so a small
    scope never turns a common word into a strong one.
    """
    needle = term.lower()
    hits = [i for i, text in enumerate(index.haystacks) if needle in text]
    saturated = len(hits) >= _PER_TERM_CANDIDATES
    if scope:
        hits = [i for i in hits if in_scope(index.paths[i], scope)]
    hits.sort(key=lambda i: len(index.names[i]))
    return hits[:_PER_TERM_CANDIDATES], saturated


def _covered_positions(
    postings: Mapping[str, Iterable[int]],
    size: Callable[[int], int],
    terms: Iterable[str],
    stem: Callable[[str], str] = _stem,
) -> Counter[int]:
    """Positions whose words the query's words mostly spell, with how many they spell.

    ``postings`` maps a word, folded by ``stem``, to the positions carrying it
    and ``size`` gives a position's own word count (see :func:`_name_covered`).
    """
    stems = {stem(t) for t in terms}
    if len(stems) < _NAME_COVER_MIN_WORDS:
        return Counter()
    hits: Counter[int] = Counter()
    for stem in stems:
        hits.update(postings.get(stem, ()))
    return Counter(
        {
            i: n
            for i, n in hits.items()
            if n >= _NAME_COVER_MIN_WORDS and n >= _NAME_COVER_MIN_SHARE * size(i)
        }
    )


def _name_cover_candidates(
    index: _SymbolTextIndex, terms: list[str], scope: str | None = None
) -> list[int]:
    """Symbols whose name the query's words mostly spell (see :func:`_name_covered`).

    The per-term windows rank by name length, so a long name that combines two
    saturated words (``dynamic`` + ``import``) falls outside both of them. This
    asks for the combination directly, from the inverted name words.
    """
    hits = _covered_positions(index.postings, lambda i: len(_name_words(index.names[i])), terms)
    if scope:
        hits = Counter({i: n for i, n in hits.items() if in_scope(index.paths[i], scope)})
    covered = sorted(hits, key=lambda i: (-hits[i], len(index.names[i]), index.symbol_ids[i]))
    return covered[:_PER_TERM_CANDIDATES]


def _name_words(name: str | None) -> set[str]:
    """The stemmed non-stopword words of a symbol's own name."""
    return {_stem(t) for t in _tokens(name) if t not in STOPWORDS}


def _rarest_terms(index: _SymbolTextIndex, terms: list[str], keep: int) -> list[str]:
    """The *keep* terms fewest symbol names carry, rarest first.

    Length is a poor stand-in for specificity: ``resolution`` outlasts
    ``alias`` though far more names carry it. A compound counts as its rarest
    word. A term no name carries can only match a path, so it goes last.
    """

    def name_count(term: str) -> int:
        words = _name_words(term)
        return min((len(index.postings.get(w, ())) for w in words), default=0)

    counts = {t: name_count(t) for t in terms}
    return sorted(terms, key=lambda t: (counts[t] == 0, counts[t], -len(t), t))[:keep]


def _name_covered(row: WikiSymbol, terms: Iterable[str]) -> bool:
    """Whether the question's words make up most of *row*'s name."""
    words = _name_words(row.name)
    hit = words & {_stem(t) for t in terms}
    return len(hit) >= _NAME_COVER_MIN_WORDS and len(hit) >= _NAME_COVER_MIN_SHARE * len(words)


def _score(
    row: WikiSymbol,
    gnode: GraphNode | None,
    covered: dict[str, float],
    flags: FileTestFlags,
) -> float:
    """Rank one candidate by how much of the question its name accounts for.

    ``covered`` maps each matched term to its weight. Graph centrality breaks
    ties the same way it does in :mod:`tool_search_symbols`, bounded so a
    central file cannot outrank a real name match.
    """
    name = (row.name or "").lower()
    score = sum(_TERM_MATCH_SCORE * w for w in covered.values())
    if name in covered:
        score += _LEAF_NAME_BONUS
    if gnode is not None:
        score += min(gnode.pagerank or 0.0, 0.1) * 50.0
        score += min(gnode.betweenness or 0.0, 0.1) * 20.0
        if gnode.is_entry_point:
            score += 3.0
    if flags.is_test(row.file_path or "", row.language):
        score -= 5.0
    return score


def _covers(term: str, symbol_tokens: set[str]) -> bool:
    """Whether every word of *term* is a token of the symbol (one word for a plain term)."""
    words = _tokens(term)
    return bool(words) and words <= symbol_tokens


def _corroborated(row: WikiSymbol, covered: dict[str, float], saturated: set[str]) -> bool:
    """Whether *row* has enough independent evidence to enter the pool.

    One term is enough when it is the symbol's whole specific name and it is not
    saturated: that is a caller naming the thing, just without the underscores.
    Generic members such as ``get`` remain valid only when an owner/module/path
    term also agrees. Otherwise **two informative terms** must land. Saturated
    terms do not count toward that pair: two common words agreeing is not
    corroboration, it is the same non-signal twice.
    """
    if not covered:
        return False
    name = (row.name or "").lower()
    informative = {term for term in covered if term not in saturated}
    if _name_covered(row, set(covered)):
        return True
    if name in _GENERIC_MEMBER_NAMES:
        return any(term != name for term in informative)
    if name in informative:
        return True
    # A compound the caller typed (``module_page``) is its words already agreeing
    # in order, so it counts once per word.
    return sum(len(_tokens(term)) for term in informative) >= 2


async def search_symbols_by_terms(
    ctx: Any,
    terms: list[str],
    limit: int,
    *,
    kind: str | None = None,
    max_terms: int | None = None,
    scope: str | None = None,
    include_test_flag: bool = False,
) -> list[dict]:
    """Rank indexed symbols against the content words of a question.

    The prose-side counterpart to
    :func:`tool_search_symbols.search_symbols_single`, which needs the caller
    to have typed an identifier. Returns the same result shape, so a caller
    can interleave the two without special-casing either. ``max_terms`` keeps
    only that many of *terms*, the rarest among symbol names. ``scope`` keeps
    only symbols under that directory.
    """
    terms = [t for t in terms if t]
    if not terms:
        return []

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        index = await _symbol_text_index(session, repository.id)
        if max_terms is not None:
            terms = _rarest_terms(index, terms, max_terms)
        matched: dict[str, set[str]] = {}
        saturated: set[str] = set()
        for term in terms:
            window, is_saturated = _candidates_for_term(index, term, scope)
            if is_saturated:
                saturated.add(term)
            for i in window:
                matched.setdefault(index.symbol_ids[i], set()).add(term)
        for i in _name_cover_candidates(index, terms, scope):
            matched.setdefault(index.symbol_ids[i], set())
        if not matched:
            return []
        res = await session.execute(
            select(WikiSymbol).where(
                WikiSymbol.repository_id == repository.id,
                WikiSymbol.symbol_id.in_(list(matched)),
            )
        )
        by_id = {row.symbol_id: row for row in res.scalars().all()}

        kinds = await body_kinds(session, repository.id, list(by_id.values()))
        gmap, flags = await _symbol_graph(session, repository.id, by_id.values())
        deleted = await deleted_file_paths(
            session, repository.id, {r.file_path for r in by_id.values()}
        )

    spec = _get_exclude_spec(ctx.path)
    scored: list[tuple[float, WikiSymbol]] = []
    for symbol_id, row in by_id.items():
        if is_excluded(row.file_path, spec) or row.file_path in deleted:
            continue
        gnode = gmap.get(symbol_id)
        is_test = flags.is_test_material(row.file_path or "", row.language)
        if not _symbol_kind_for_request_kind(kind, is_test):
            continue
        # A term counts as covered when it survives tokenisation of the symbol
        # name, not merely as a substring: ``update`` should match
        # ``update_index``, not ``groupdater``. A compound term is covered when
        # every word of it is, since the window already matched it contiguously.
        stoks = _tokens(row.name) | _tokens(row.qualified_name) | _tokens(row.file_path)
        covered = {
            t: (_SATURATED_TERM_WEIGHT if t in saturated else 1.0)
            for t in matched.get(symbol_id, ())
            if _covers(t, stoks)
        }
        # Words that together spell most of the name are one signal, not
        # several common words, so they count in full.
        if _name_covered(row, terms):
            words = _name_words(row.name)
            covered.update({t: 1.0 for t in terms if _stem(t) in words})
        if not _corroborated(row, covered, saturated):
            continue
        scored.append((_score(row, gnode, covered, flags), row))

    scored.sort(key=lambda pair: (-pair[0], pair[1].symbol_id or ""))
    results = [_symbol_result(row, score, kinds) for score, row in scored[:limit]]
    if include_test_flag:
        for result in results:
            result["_is_test"] = flags.get(result["file"])
    return results


async def symbol_backed_pages(
    ctx: Any,
    question: str,
    *,
    max_files: int,
    symbol_limit: int = 20,
    pageless: bool = False,
    scope: str | None = None,
) -> list[dict]:
    """File pages whose indexed symbols the words of *question* name.

    The shared entry point for both retrieval surfaces. Returns page rows in
    symbol-rank order, at most one per file: several symbol hits inside one
    file are one candidate to read, not several.

    Why this exists at all: a generated file page renders an overview
    sentence, the **public** symbol table and dependency paths. Function
    bodies, private helpers and local names never appear, so they are absent
    from both the full-text index and the embedding. The symbol index is the
    only place those names are searchable, and until now it was consulted only
    when the caller happened to type one.

    Raises when the index cannot be read, so the caller can name the leg that
    broke while the other retrievers answer on their own.
    """
    terms = content_terms(question, max_terms=_TERM_POOL)
    if not terms or max_files <= 0:
        return []
    symbols = await search_symbols_by_terms(
        ctx, terms, symbol_limit, max_terms=_MAX_TERMS, scope=scope, include_test_flag=True
    )
    if not symbols:
        return []

    paths: list[str] = []
    names: dict[str, list[str]] = {}
    signatures: dict[str, str] = {}
    flags: dict[str, bool | None] = {}
    for hit in symbols:
        path = hit.get("file")
        if not path:
            continue
        if path not in names:
            paths.append(path)
            flags[path] = hit.get("_is_test")
            signatures[path] = hit.get("signature") or ""
        names.setdefault(path, []).append(hit.get("name") or "")
    paths = paths[:max_files]
    if not paths:
        return []

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        by_path = await _file_pages(session, repository.id, paths)
    # Without ``pageless`` a file with no page is dropped: the caller only
    # ranks pages.
    out = [
        by_path.get(p) or _pageless_row(p, signatures[p]) for p in paths if p in by_path or pageless
    ]
    for row in out:
        # The names that earned the page its place, for a ranker that would
        # otherwise judge it on prose that never mentions them.
        row["symbol_names"] = names[row["target_path"]]
        row["_is_test"] = flags[row["target_path"]]
    return out


async def _file_pages(session, repo_id: str, paths: list[str]) -> dict[str, dict]:
    """The live file page of each of *paths* that has one, by path."""
    res = await session.execute(
        select(Page.id, Page.target_path, Page.title, Page.summary, Page.page_type).where(
            Page.repository_id == repo_id,
            # The primary key (``file_page:<path>``) finds the rows without a
            # scan of every page, which ``target_path`` alone would cost.
            Page.id.in_([f"file_page:{p}" for p in paths]),
            Page.target_path.in_(paths),
            Page.page_type == "file_page",
            Page.freshness_status != "tombstone",
        )
    )
    return {
        row[1]: {
            "page_id": row[0],
            "target_path": row[1],
            "title": row[2] or f"File: {row[1]}",
            "summary": row[3] or "",
            "page_type": row[4] or "file_page",
        }
        for row in res.all()
    }


def _pageless_row(path: str, snippet: str) -> dict:
    """A file row for an indexed file that has no wiki page."""
    return {
        "page_id": f"{PAGELESS_FILE}:{path}",
        "target_path": path,
        "title": path,
        "summary": snippet,
        "page_type": PAGELESS_FILE,
    }


class _FilenameIndex(NamedTuple):
    """One repo's file names as stemmed words, paged or not, by position."""

    paths: tuple[str, ...]
    sizes: tuple[int, ...]  # how many words each file name has
    postings: dict[str, tuple[int, ...]]  # file name word -> positions


def _fold(word: str) -> str:
    """:func:`_stem` plus ``-ing`` / ``-ed`` / ``-e``, so ``highlight`` meets
    ``highlighting`` and ``parse`` meets ``parsed``. File names only: symbol
    names are matched with the plain stem."""
    word = _stem(word)
    for suffix in ("ing", "ed", "e"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def _filename_words(path: str) -> set[str]:
    """``src/config/exec-command-highlighting.ts`` -> ``{exec, command, highlight}``.

    The file name only: a directory names a whole area, not the file.
    """
    name = os.path.splitext(path.rsplit("/", 1)[-1])[0]
    return {_fold(t) for t in _tokens(name) if t not in STOPWORDS}


async def _filename_index(session, repo_id: str) -> _FilenameIndex:
    # Read before ``per_index`` takes its lock, since that lock is not reentrant.
    paged = (await file_path_index(session, repo_id)).paths
    paths = tuple(sorted(set(paged) | set(await graph_file_paths(session, repo_id))))

    async def build() -> _FilenameIndex:
        words = [_filename_words(p) for p in paths]
        postings: dict[str, list[int]] = {}
        for i, ws in enumerate(words):
            for w in ws:
                postings.setdefault(w, []).append(i)
        return _FilenameIndex(
            paths,
            tuple(len(ws) for ws in words),
            {w: tuple(pos) for w, pos in postings.items()},
        )

    return await per_index(session, repo_id, "prose_filename_words", build, persist=True)


async def filename_backed_pages(
    ctx: Any, question: str, *, max_files: int, scope: str | None = None
) -> list[dict]:
    """Files whose file name the words of *question* mostly spell, as page rows.

    The same cover rule as symbol names: ``exec command highlighting`` reaches
    ``exec-command-highlighting.ts``. A file with no page gets a pageless row,
    and ``full_cover`` says the question spells every word of the name.
    Most-covered first, then shorter names. ``scope`` keeps only files under
    that directory.
    """
    terms = content_terms(question)
    if not terms or max_files <= 0:
        return []
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        index = await _filename_index(session, repository.id)
        hits = _covered_positions(index.postings, index.sizes.__getitem__, terms, _fold)
        if scope:
            hits = Counter({i: n for i, n in hits.items() if in_scope(index.paths[i], scope)})
        if not hits:
            return []
        ranked = sorted(hits, key=lambda i: (-hits[i], index.sizes[i], index.paths[i]))[:max_files]
        ranked_paths = [index.paths[i] for i in ranked]
        by_path = await _file_pages(session, repository.id, ranked_paths)
        deleted = await deleted_file_paths(session, repository.id, ranked_paths)
    rows = []
    for i in ranked:
        path = index.paths[i]
        # A deleted file gets no pageless row either.
        if path in deleted:
            continue
        row = by_path.get(path) or _pageless_row(path, "")
        row["full_cover"] = hits[i] >= max(index.sizes[i], _FULL_COVER_MIN_WORDS)
        rows.append(row)
    return rows
