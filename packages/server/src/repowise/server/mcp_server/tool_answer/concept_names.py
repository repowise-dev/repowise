"""Files defining a symbol the question names in plain words.

"How is bus factor calculated" names ``_bus_factor`` without writing it. The
identifier routes need the name typed, and the word-level symbol leg scores
``bus`` and ``factor`` apart, so a UI panel carrying both words outranks the
function that computes the value. This leg joins each run of two or three
adjacent question words into the spellings code gives a compound name
(``bus_factor``, ``_bus_factor``, ``BUS_FACTOR``, ``busFactor``, ``BusFactor``)
and asks the symbol index for exact matches. One indexed query, no scan.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from repowise.core.code_origin import prefer_production
from repowise.core.persistence.models import GraphNode, WikiSymbol
from repowise.server._test_flags import FileTestFlags, file_test_flags
from repowise.server.mcp_server._helpers import is_excluded
from repowise.server.mcp_server._origin_rank import file_origins
from repowise.server.mcp_server._page_paths import in_scope
from repowise.server.mcp_server._query_shape import _has_code_extension
from repowise.server.mcp_server._query_terms import STOPWORDS
from repowise.server.mcp_server.tool_answer.config import _ANCHOR_KINDS

# Phrase lengths tried, longest first: a three-word name is the more specific.
_RUN_LENGTHS = (3, 2)
# A phrase defined in more production files than this is a generic name
# (``get_name``, ``to_dict``): it names none of them.
_MAX_DEFINING_FILES = 6
# Files the leg adds, at most. They join below the top hits, never above them.
_MAX_FILES = 3
# Files the caller's own names add, at most: a guess can name real code that is
# not the answer, so the question's own top three always stay.
_MAX_CALLER_FILES = 2
_NAME_SEPARATOR_RE = re.compile(r"\.|::|#")
# Plain words read, at most, from the start of the question: a pasted log
# stays one small query (under 2 * 32 phrases, 6 forms each).
_MAX_WORDS = 32
_CALLABLE_KINDS = frozenset({"function", "method"})
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*")
# Punctuation ends a phrase: "the cache, key order" joins neither pair across it.
_CLAUSE_BREAK_RE = re.compile(r"[,;:.!?()\[\]{}\"'`]")


def _phrases(question: str) -> list[tuple[str, ...]]:
    """Runs of adjacent plain words, longest first. A stopword or an
    identifier-shaped word (the question typed code) breaks the run."""
    runs: list[list[str]] = []
    read = 0
    for clause in _CLAUSE_BREAK_RE.split(question):
        runs.append([])
        for word in clause.split():
            if not _WORD_RE.fullmatch(word) or word.lower() in STOPWORDS or _typed_as_code(word):
                runs.append([])
            elif read < _MAX_WORDS:
                read += 1
                runs[-1].append(word.lower())
    return [
        tuple(run[i : i + n])
        for n in _RUN_LENGTHS
        for run in runs
        for i in range(len(run) - n + 1)
    ]


def _typed_as_code(word: str) -> bool:
    return any(ch.isupper() for ch in word[1:]) or any(ch.isdigit() for ch in word)


def name_forms(words: tuple[str, ...]) -> set[str]:
    """The spellings code gives the compound name *words* make."""
    snake = "_".join(words)
    camel = words[0] + "".join(w.capitalize() for w in words[1:])
    return {snake, f"_{snake}", f"__{snake}", snake.upper(), camel, camel[0].upper() + camel[1:]}


async def concept_defining_files(
    session, repo_id: str, question: str, exclude_spec: Any = None
) -> list[str]:
    """Files defining a symbol a phrase of *question* spells, best first.

    Production definitions only when there are any (``prefer_production``); a
    function or method before a class or interface, since "how is X computed"
    asks for the code that computes it; then by file PageRank, so the
    definition the rest of the code reaches leads. Empty when no phrase
    resolves.
    """
    phrases = _phrases(question)
    if not phrases:
        return []
    forms = {form: words for words in phrases for form in name_forms(words)}
    res = await session.execute(
        select(WikiSymbol.name, WikiSymbol.kind, WikiSymbol.file_path).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name.in_(sorted(forms)),
            WikiSymbol.kind.in_(_ANCHOR_KINDS),
        )
    )
    by_phrase: dict[tuple[str, ...], list[tuple[str, str]]] = {}
    for name, kind, path in res.all():
        if path and not is_excluded(path, exclude_spec):
            by_phrase.setdefault(forms[name], []).append((kind, path))
    if not by_phrase:
        return []
    paths = sorted({p for rows in by_phrase.values() for _, p in rows})
    ranks = await _file_pageranks(session, repo_id, paths)
    flags = await file_test_flags(session, repo_id, paths)
    # Longest phrase first; a file two phrases name keeps its first place.
    ranked = (_ranked_files(by_phrase[w], ranks, flags) for w in phrases if w in by_phrase)
    return list(dict.fromkeys(p for files in ranked for p in files))[:_MAX_FILES]


def _ranked_files(
    rows: list[tuple[str, str]], ranks: dict[str, float], flags: FileTestFlags
) -> list[str]:
    """One phrase's ``(kind, path)`` definitions as files, best first; none when
    production code defines it in more files than one phrase can name."""
    files = prefer_production(sorted({p for _, p in rows}), test_flags=flags)
    if len(files) > _MAX_DEFINING_FILES:
        return []
    callable_in = {p for kind, p in rows if kind in _CALLABLE_KINDS}
    return sorted(files, key=lambda p: (p not in callable_in, -ranks.get(p, 0.0), p))


async def caller_named_files(
    session,
    repo_id: str,
    names: Sequence[str],
    exclude_spec: Any = None,
    *,
    scope: str | None = None,
) -> list[str]:
    """The file each of the caller's *names* pins down, in the order passed.

    A name pins a file down when exactly one production file defines it, spelled
    the same; a dotted name counts by its last part. A name several production
    files define, or only a test or a generated file does, says nothing.
    """
    leaves = [_NAME_SEPARATOR_RE.split(n.strip().removesuffix("()"))[-1] for n in names]
    wanted = {
        leaf
        for name, leaf in zip(names, leaves, strict=True)
        if leaf and not _has_code_extension(name)
    }
    if not wanted:
        return []
    res = await session.execute(
        select(WikiSymbol.name, WikiSymbol.file_path).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name.in_(sorted(wanted)),
            WikiSymbol.kind.in_(_ANCHOR_KINDS),
        )
    )
    defined_in: dict[str, set[str]] = {}
    for name, path in res.all():
        if path:
            defined_in.setdefault(name, set()).add(path)
    origins = await file_origins(session, repo_id, set().union(*defined_in.values()))
    files: list[str] = []
    for leaf in leaves:
        shipped = [p for p in defined_in.get(leaf, ()) if origins.get(p) == "production"]
        # Counted over the whole repository: a scope never makes a name unique.
        if (
            len(shipped) == 1
            and in_scope(shipped[0], scope)
            and not is_excluded(shipped[0], exclude_spec)
        ):
            files.append(shipped[0])
    return list(dict.fromkeys(files))[:_MAX_CALLER_FILES]


async def _file_pageranks(session, repo_id: str, paths: list[str]) -> dict[str, float]:
    res = await session.execute(
        select(GraphNode.node_id, GraphNode.pagerank).where(
            GraphNode.repository_id == repo_id,
            GraphNode.node_type == "file",
            GraphNode.node_id.in_(paths),
        )
    )
    return {node_id: pagerank or 0.0 for node_id, pagerank in res.all()}
