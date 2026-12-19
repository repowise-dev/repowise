"""One lexical document per file, made of the names it defines, ranked by BM25.

The symbol leg (:mod:`._prose_symbols`) matches the question's words against
one symbol name at a time, and the filename leg against the file name alone.
Neither sees that a file whose path says ``persistence`` and whose functions
are ``upsert_symbols``, ``_persist_symbols`` and ``delete_symbols_for_file``
is, as a whole, about persisting symbols, while no single name in it spells the
question. This leg scores that whole: each file's path words, the names (and
parent names) of the symbols it defines, their signatures and the head of
their docstrings, split into words and ranked against the question by BM25.

Built in memory once per index state (:func:`per_index`, sealed on disk for
the next server process), like the other name indexes. The documents read only
what an index or update run writes (graph files and ``wiki_symbols``), so the
index state key moves whenever they would change, deletes and renames included.
A file's ``code_origin`` comes from health rows a health run can rewrite
without moving that key, so it is read per question for the few files that
rank, never baked into the stored index: only production files are returned.
"""

from __future__ import annotations

import asyncio
import math
import re
from array import array
from collections import Counter
from typing import Any, NamedTuple

from sqlalchemy import select

from repowise.core.persistence.crud.tombstoned_pages import deleted_file_paths
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import WikiSymbol
from repowise.server.mcp_server._graph_files import graph_file_paths, per_index
from repowise.server.mcp_server._helpers import _get_repo
from repowise.server.mcp_server._origin_rank import file_origins
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server._prose_symbols import _file_pages, _fold, _pageless_row
from repowise.server.mcp_server._query_terms import STOPWORDS, content_terms, split_humps

# Standard BM25 constants.
_K1 = 1.2
_B = 0.75

# Per symbol: a signature's first words name its parameters and types; a long
# one is mostly repetition. A docstring's head says what the symbol is for.
_SIGNATURE_WORDS = 30
_DOCSTRING_CHARS = 400

# Path words and names count twice: they are what a file is called, while
# signatures and docstrings only describe it.
_NAME_WEIGHT = 2

# Files scored before the origin filter. The corpus keeps every indexed file so
# the stored index never depends on health rows; tests share production's
# words, so the window leaves room for them to be dropped.
_ORIGIN_WINDOW = 60

_SPLIT = re.compile(r"[^A-Za-z0-9]+")


class _NameDocIndex(NamedTuple):
    """Each file's BM25 term weights, by word, ready to sum per question."""

    paths: tuple[str, ...]
    idf: dict[str, float]
    # word -> (file positions, BM25 tf weight of the word in each)
    postings: dict[str, tuple[array, array]]


def doc_words(text: str | None, folded: dict[str, str] | None = None) -> list[str]:
    """``GitIndexer.index_repo`` -> ``[git, indexer, index, repo]``: folded words, repeats kept.

    *folded* memoises :func:`_fold` across calls; a repo repeats few words often.
    """
    if not text:
        return []
    folded = {} if folded is None else folded
    out = []
    for part in _SPLIT.split(split_humps(text)):
        word = part.lower()
        if len(word) < 2 or word in STOPWORDS:
            continue
        f = folded.get(word)
        if f is None:
            f = folded[word] = _fold(word)
        out.append(f)
    return out


def build_name_index(
    paths: list[str], symbols: list[tuple[str, str, str, str, str]]
) -> _NameDocIndex:
    """BM25 postings over one document per path.

    *symbols* rows are ``(file_path, name, parent_name, signature, docstring)``;
    a row whose file is not in *paths* is ignored.
    """
    folded: dict[str, str] = {}
    # Names, parents and signatures repeat across symbols (overloads, members
    # of one class, the same parameter lists): split each distinct text once.
    split: dict[str, list[str]] = {}

    def words(text: str | None) -> list[str]:
        if not text:
            return []
        got = split.get(text)
        if got is None:
            got = split[text] = doc_words(text, folded)
        return got

    docs: dict[str, Counter[str]] = {
        p: Counter(doc_words(p.replace("/", " "), folded) * _NAME_WEIGHT) for p in paths
    }
    for path, name, parent, signature, docstring in symbols:
        doc = docs.get(path)
        if doc is None:
            continue
        doc.update((words(name) + words(parent)) * _NAME_WEIGHT)
        doc.update(words(signature)[:_SIGNATURE_WORDS])
        doc.update(doc_words((docstring or "")[:_DOCSTRING_CHARS], folded))
    ordered = tuple(docs)
    lengths = [sum(docs[p].values()) for p in ordered]
    avg = (sum(lengths) / len(lengths)) if lengths else 1.0
    raw: dict[str, tuple[array, array]] = {}
    for i, path in enumerate(ordered):
        norm = _K1 * (1 - _B + _B * lengths[i] / (avg or 1.0))
        for word, tf in docs[path].items():
            ids, weights = raw.setdefault(word, (array("i"), array("f")))
            ids.append(i)
            weights.append(tf * (_K1 + 1) / (tf + norm))
    n = len(ordered)
    idf = {w: math.log(1 + (n - len(ids) + 0.5) / (len(ids) + 0.5)) for w, (ids, _) in raw.items()}
    return _NameDocIndex(ordered, idf, raw)


def question_words(question: str) -> set[str]:
    """The question's content words, folded the way documents are."""
    return {_fold(t) for t in content_terms(question, max_terms=None, identifiers=False)}


def rank_name_documents(
    index: _NameDocIndex, question: str, limit: int, scope: str | None = None
) -> list[tuple[str, float]]:
    """The *limit* best ``(path, score)`` pairs for *question*, best first."""
    scores: dict[int, float] = {}
    for word in question_words(question):
        posting = index.postings.get(word)
        if posting is None:
            continue
        idf = index.idf[word]
        for i, weight in zip(*posting, strict=True):
            scores[i] = scores.get(i, 0.0) + idf * weight
    ranked = sorted(scores.items(), key=lambda item: (-item[1], index.paths[item[0]]))
    out = []
    for i, score in ranked:
        path = index.paths[i]
        if scope and not in_scope(path, scope):
            continue
        out.append((path, score))
        if len(out) >= limit:
            break
    return out


async def _name_doc_index(session: Any, repo_id: str) -> _NameDocIndex:
    # Read before ``per_index`` takes its lock, since that lock is not reentrant.
    paths = await graph_file_paths(session, repo_id)

    async def build() -> _NameDocIndex:
        res = await session.execute(
            select(
                WikiSymbol.file_path,
                WikiSymbol.name,
                WikiSymbol.parent_name,
                WikiSymbol.signature,
                WikiSymbol.docstring,
            ).where(WikiSymbol.repository_id == repo_id)
        )
        rows = [tuple(r) for r in res.all()]
        known = set(paths) | {r[0] for r in rows if r[0]}
        # About 3 s on a 120k-symbol index: off the loop, so other calls go on.
        return await asyncio.to_thread(build_name_index, sorted(known), rows)

    return await per_index(session, repo_id, "name_documents", build, persist=True)


async def name_document_pages(
    ctx: Any, question: str, *, max_files: int, scope: str | None = None
) -> list[dict]:
    """Production files whose name document best matches *question*, as page rows.

    A file with no page gets a pageless row; a deleted file gets none.
    """
    if max_files <= 0 or not question_words(question):
        return []
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        index = await _name_doc_index(session, repository.id)
        window = [p for p, _ in rank_name_documents(index, question, _ORIGIN_WINDOW, scope)]
        if not window:
            return []
        origins = await file_origins(session, repository.id, window)
        # No origin read (a lookup error) keeps nothing: this leg only adds
        # shipped code, and a missing leg costs nothing.
        ranked = [p for p in window if origins.get(p) == "production"][:max_files]
        by_path = await _file_pages(session, ranked)
        deleted = await deleted_file_paths(session, repository.id, ranked)
    return [by_path.get(p) or _pageless_row(p, "") for p in ranked if p not in deleted]
