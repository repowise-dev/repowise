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
import heapq
import math
import re
from array import array
from collections import Counter
from typing import Any, NamedTuple

from sqlalchemy import func, select

from repowise.core.persistence.crud.tombstoned_pages import deleted_file_paths
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import WikiSymbol
from repowise.server.mcp_server._graph_files import (
    _MISS,
    _load_stored,
    _store,
    _stored_path,
    graph_file_paths,
    per_index,
)
from repowise.server.mcp_server._helpers import _get_exclude_spec, _get_repo, is_excluded
from repowise.server.mcp_server._index_state import index_state_key
from repowise.server.mcp_server._origin_rank import file_origins
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server._prose_symbols import _file_pages, _fold, _pageless_row
from repowise.server.mcp_server._query_terms import STOPWORDS, content_terms, split_humps

# Standard BM25 constants.
_K1 = 1.2
_B = 0.75

# Per symbol: a signature's first words name its parameters and types; a long
# one is mostly repetition. A docstring's head says what the symbol is for.
# Words are ASCII letters and digits, as in the other name legs: a name in
# another script adds no words (ceiling: a Unicode-aware split on both sides).
_SIGNATURE_WORDS = 30
_DOCSTRING_CHARS = 400

# Path words and names count twice: they are what a file is called, while
# signatures and docstrings only describe it.
_NAME_WEIGHT = 2

# Files scored before the origin filter. The corpus keeps every indexed file so
# the stored index never depends on health rows; tests share production's
# words (often several test files per source file), so the window leaves room
# for them to be dropped. One origin query reads up to 400 paths.
_ORIGIN_WINDOW = 200

# Question words scored, rarest first.
_MAX_QUESTION_WORDS = 16

# A signature longer than this is a parameter list the word cap cuts anyway.
_SIGNATURE_CHARS = 300

# Graph nodes that name a framework or package (``framework:nextjs``), not a file.
_SYNTHETIC = re.compile(r"^[\w.-]+:")

# The index's name in the per-index cache and beside the index on disk.
_INDEX_NAME = "name_documents"

# repo_id -> (index state key, build task) for a build whose caller timed out
# before it finished; the next question takes it over.
_BUILDS: dict[str, tuple[str, asyncio.Future]] = {}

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
    # The rarest words decide the ranking; a pasted stack trace's hundredth
    # common word only costs a scan of its long posting list.
    words = sorted(
        (w for w in question_words(question) if w in index.postings),
        key=lambda w: (-index.idf[w], w),
    )[:_MAX_QUESTION_WORDS]
    scores: dict[int, float] = {}
    for word in words:
        idf = index.idf[word]
        for i, weight in zip(*index.postings[word], strict=True):
            scores[i] = scores.get(i, 0.0) + idf * weight
    if scope:
        scores = {i: v for i, v in scores.items() if in_scope(index.paths[i], scope)}
    best = heapq.nsmallest(limit, scores.items(), key=lambda item: (-item[1], index.paths[item[0]]))
    return [(index.paths[i], score) for i, score in best]


async def _name_doc_index(session: Any, repo_id: str) -> _NameDocIndex:
    # Read before ``per_index`` takes its lock, since that lock is not reentrant.
    repository = await _get_repo(session)
    key = index_state_key(repository)
    stored_at = _stored_path(repository, repo_id, _INDEX_NAME)
    paths = [p for p in await graph_file_paths(session, repo_id) if not _SYNTHETIC.match(p)]

    def build_and_seal(rows: list[tuple]) -> _NameDocIndex:
        value = build_name_index(paths, rows)
        # On the worker thread, so a build its caller did not wait for is kept
        # too, even when the process ends right after its answer.
        if stored_at is not None:
            _store(stored_at, repo_id, _INDEX_NAME, key, value)
        return value

    async def build() -> _NameDocIndex:
        loop = asyncio.get_running_loop()
        running = _BUILDS.get(repo_id)
        if running is None or running[0] != key or running[1].get_loop() is not loop:
            # An index that moved since *key* was read would be cached as the new one.
            if stored_at is not None and index_state_key(repository) == key:
                stored = await asyncio.to_thread(_load_stored, stored_at, repo_id, _INDEX_NAME, key)
                if stored is not _MISS:
                    _BUILDS.pop(repo_id, None)  # of an older index or a closed loop
                    return stored
            # Only the heads the documents keep are read: a docstring's tail
            # would sit in memory for the whole build.
            res = await session.execute(
                select(
                    WikiSymbol.file_path,
                    WikiSymbol.name,
                    WikiSymbol.parent_name,
                    func.substr(WikiSymbol.signature, 1, _SIGNATURE_CHARS),
                    func.substr(WikiSymbol.docstring, 1, _DOCSTRING_CHARS),
                ).where(WikiSymbol.repository_id == repo_id)
            )
            rows = [tuple(r) for r in res.all()]
            # About 3 s on a 120k-symbol index, so off the loop. Shielded and
            # kept: a question that times out leaves the build running, and the
            # next question takes its result instead of starting another.
            task = asyncio.ensure_future(asyncio.to_thread(build_and_seal, rows))
            running = _BUILDS[repo_id] = (key, task)
            entry = running
            # A build that fails with nobody waiting is dropped too, so the
            # next question builds again rather than taking over the error.
            task.add_done_callback(
                lambda t: t.cancelled() or t.exception() is None or _drop_build(repo_id, entry)
            )
        try:
            value = await asyncio.shield(running[1])
        except asyncio.CancelledError:
            raise  # the build goes on; the next question takes it over
        except BaseException:
            # A failed build is not kept: the next question builds again.
            _drop_build(repo_id, running)
            raise
        # Handed to the cache now; only a build nobody waited out stays here.
        _drop_build(repo_id, running)
        return value

    # Not ``persist``: the build seals its own copy.
    return await per_index(session, repo_id, _INDEX_NAME, build)


def _drop_build(repo_id: str, entry: tuple[str, asyncio.Future]) -> None:
    if _BUILDS.get(repo_id) is entry:
        del _BUILDS[repo_id]


async def name_document_pages(
    ctx: Any, question: str, *, max_files: int, scope: str | None = None
) -> list[dict]:
    """Production files whose name document best matches *question*, as page rows.

    A file with no page gets a pageless row; a deleted or excluded file gets none.
    """
    if max_files <= 0 or not question_words(question):
        return []
    exclude = _get_exclude_spec(ctx.path)
    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        index = await _name_doc_index(session, repository.id)
        window = await asyncio.to_thread(
            rank_name_documents, index, question, _ORIGIN_WINDOW, scope
        )
        window = [p for p, _ in window if not is_excluded(p, exclude)]
        if not window:
            return []
        origins = await file_origins(session, repository.id, window)
        # No origin read (a lookup error) keeps nothing: this leg only adds
        # shipped code, and a missing leg costs nothing.
        # Twice the rows asked for, so a deleted file or two still leaves a full window.
        shipped = [p for p in window if origins.get(p) == "production"][: 2 * max_files]
        deleted = await deleted_file_paths(session, repository.id, shipped)
        ranked = [p for p in shipped if p not in deleted][:max_files]
        by_path = await _file_pages(session, repository.id, ranked)
    return [by_path.get(p) or _pageless_row(p, "") for p in ranked]
