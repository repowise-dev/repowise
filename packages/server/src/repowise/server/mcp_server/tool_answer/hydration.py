"""WikiSymbol hydration for retrieval hits.

Attach to each ranked file the symbols it defines: a cheap name list for the
candidate pool, and for the top hits the question-ranked symbols with live
signatures and source excerpts.
"""

from __future__ import annotations

import itertools
import re
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from repowise.core.analysis.symbol_body import crowded_long_lines
from repowise.core.persistence.models import WikiSymbol
from repowise.server.mcp_server._page_paths import FILE_ROW_TYPES, hit_file_path
from repowise.server.mcp_server._query_terms import content_terms, split_humps
from repowise.server.mcp_server._verify import verify_and_heal
from repowise.server.mcp_server.tool_answer.config import (
    _CONTAINER_KINDS,
    _DEFINES_MAX_FILES,
    _DEFINES_PER_CANDIDATE,
    _ENRICH_TOP_N_HITS,
    _MATCHED_SYMBOL_SOURCE_LINES,
    _MAX_SYMBOLS_PER_HIT,
    _MAX_SYMBOLS_TOP_HIT,
    _RELEVANCE_DOC_CHARS,
    _RELEVANCE_DOC_WEIGHT,
    _RELEVANCE_NAME_WEIGHT,
    _RELEVANCE_SIG_WEIGHT,
    _RELEVANT_EXCERPT_MAX_SYMBOLS,
    _STOPWORDS,
    _SYNTH_FULL_BODY_MAX_SYMBOLS,
    _SYNTH_FULL_SOURCE_LINES,
    _WHOLE_CONSTANT_MAX_LINES,
)
from repowise.server.mcp_server.tool_answer.source import (
    _read_repo_text,
    _read_signature_from_source,
    _read_symbol_source,
    with_statement,
)

# Suffixes stripped so a question's word reaches the identifier that answers it
# ("routing" -> the `route` symbol). Longest first; never stems below 4 chars.
_STEM_SUFFIXES = ("tion", "ing", "ion", "es", "ed", "er", "s")


def _stem(token: str) -> str:
    for suffix in _STEM_SUFFIXES:
        if token.endswith(suffix) and len(token) - len(suffix) >= 4:
            return token[: -len(suffix)]
    return token


def _text_words(text: str) -> dict[str, str]:
    """Stemmed content tokens of *text*, hump- and separator-split, each mapped
    to the first word it came from (for quoting a stem back to a reader)."""
    words: dict[str, str] = {}
    for tok in re.split(r"[^A-Za-z0-9]+", split_humps(text)):
        low = tok.lower()
        if len(tok) >= 3 and low not in _STOPWORDS:
            words.setdefault(_stem(low), low)
    return words


def _text_stems(text: str) -> set[str]:
    """Stemmed content tokens of *text*, hump- and separator-split."""
    return set(_text_words(text))


def _stem_hit(term: str, tokens: set[str]) -> bool:
    """Whether *term* names one of *tokens*, allowing a shared 4-char root."""
    if term in tokens:
        return True
    return any(
        min(len(term), len(tok)) >= 4 and (term.startswith(tok) or tok.startswith(term))
        for tok in tokens
    )


def _question_names_symbol(row, qids_lower: set[str]) -> bool:
    """Whether an identifier from the question names this symbol.

    Matches the symbol's own name, its full qualified name, or its parent (so a
    class reaches its methods), never a substring of the qualified name, which
    would match every symbol in a package sharing a word with the question.
    """
    if not qids_lower:
        return False
    name_lower = (row.name or "").lower()
    parent_lower = (row.parent_name or "").lower()
    return (
        name_lower in qids_lower
        or (row.qualified_name or "").lower() in qids_lower
        or (bool(parent_lower) and parent_lower in qids_lower)
        or any(
            q in name_lower
            for q in qids_lower
            if len(q) >= 5  # avoid spurious substring matches on short tokens
        )
    )


def _is_file_container(kind: str | None, start: int | None, end: int | None) -> bool:
    """A namespace/module/package longer than a matched body is read at."""
    span = (end or 0) - (start or 0) + 1
    return kind in _CONTAINER_KINDS and span > _MATCHED_SYMBOL_SOURCE_LINES


def _symbol_relevance(entry: dict, terms: set[str]) -> int:
    """How strongly a symbol's own text answers the question's content terms.

    Reads only what hydration already loaded, so it adds no I/O to the call.
    """
    name, signature = entry.get("name") or "", entry.get("signature") or ""
    docstring = (entry.get("docstring") or "")[:_RELEVANCE_DOC_CHARS]
    # A stem hit shares the term's first four characters, so most symbols score
    # zero without being tokenized.
    text = f"{name} {signature} {docstring}".lower()
    if not any(term[:4] in text for term in terms):
        return 0
    name_tokens = _text_stems(name)
    sig_tokens = _text_stems(signature)
    # Docstrings are the bulk of the text to tokenize and the weakest signal, so
    # they are only read once a term has missed the name and the signature.
    doc_tokens: set[str] | None = None
    score = 0
    for term in terms:
        if _stem_hit(term, name_tokens):
            score += _RELEVANCE_NAME_WEIGHT
        elif _stem_hit(term, sig_tokens):
            score += _RELEVANCE_SIG_WEIGHT
        else:
            if doc_tokens is None:
                doc_tokens = _text_stems(docstring)
            if _stem_hit(term, doc_tokens):
                score += _RELEVANCE_DOC_WEIGHT
    return score


# Definition kinds worth naming in `defines`, best first. Absent kinds (imports,
# re-exports) are not emitted: they would fill the budget with names that
# answer nothing.
_DEFINE_KIND_RANK = {
    "class": 0,
    "interface": 1,
    "struct": 1,
    "enum": 1,
    "type": 2,
    "function": 3,
    "method": 4,
    "constant": 5,
}


async def _hydrate_candidate_defines(
    session,
    repo_id: str,
    hits: list[dict],
    question_ids: set[str] | None = None,
    question: str = "",
) -> None:
    """Mutate *hits* in place: attach ``_defines`` to the candidate-pool files.

    Naming a candidate file's definitions turns "search this file" into "read
    this line", and often answers a where-is-it question outright.

    Deliberately cheap and shallow: one batched, index-covered query over at
    most ``_DEFINES_MAX_FILES`` paths; names and start lines only (bodies live
    elsewhere); line numbers are index-recorded, not verified, a navigation hint.

    Order within a file: question-named symbols, then relevance to *question*
    (:func:`_symbol_relevance`), then declaration kind, then position. Private
    names and inline tests are dropped unless the question named them.
    """
    qids = {q.lower() for q in (question_ids or set())}
    terms = {_stem(t) for t in content_terms(question)}

    paths = _candidate_paths(hits)
    if not paths:
        return

    res = await session.execute(
        select(
            WikiSymbol.file_path,
            WikiSymbol.name,
            WikiSymbol.kind,
            WikiSymbol.start_line,
            WikiSymbol.end_line,
            WikiSymbol.signature,
            func.substr(WikiSymbol.docstring, 1, _RELEVANCE_DOC_CHARS).label("docstring"),
        ).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_(paths),
            func.lower(WikiSymbol.kind).in_([*_DEFINE_KIND_RANK, "module"]),
        )
    )

    by_file: dict[str, list[Any]] = {}
    for row in res.all():
        by_file.setdefault(row.file_path, []).append(row)
    defines = {path: _pick_defines(rows, qids, terms) for path, rows in by_file.items()}

    for h in hits:
        p = hit_file_path(h)
        if p and defines.get(p):
            h["_defines"] = defines[p]


def _candidate_paths(hits: list[dict]) -> list[str]:
    """Distinct hit file paths in rank order, capped at ``_DEFINES_MAX_FILES``."""
    paths: list[str] = []
    seen: set[str] = set()
    for h in hits:
        p = hit_file_path(h)
        if not p or p in seen:
            continue
        seen.add(p)
        paths.append(p)
        if len(paths) >= _DEFINES_MAX_FILES:
            break
    return paths


# A name the question writes out goes before any relevance score.
_NAMED_RELEVANCE = 1_000_000


def _inline_test_ranges(rows: list[Any]) -> list[range]:
    """The lines of a Rust file's unit tests, by convention in ``mod tests``.

    Told by the stored name: ``rust_test_line_ranges`` needs each file's source.
    """
    return [
        range(r.start_line or 0, (r.end_line or 0) + 1)
        for r in rows
        if r.kind == "module" and r.name == "tests" and r.file_path.endswith(".rs")
    ]


def _rank_defines(
    rows: list[Any], qids: set[str], terms: set[str]
) -> list[tuple[int, int, int, str]]:
    """The names of one file as sorted ``(-relevance, kind rank, start line, name)``."""
    tests = _inline_test_ranges(rows)
    ranked: list[tuple[int, int, int, str]] = []
    for r in rows:
        kind_rank = _DEFINE_KIND_RANK.get((r.kind or "").lower())
        if kind_rank is None or not r.name:
            continue
        named = r.name.lower() in qids
        start = r.start_line or 0
        in_tests = any(start in t for t in tests)
        if not named and (in_tests or r.name.startswith("_")):
            continue
        entry = {"name": r.name, "signature": r.signature, "docstring": r.docstring}
        relevance = _NAMED_RELEVANCE if named else _symbol_relevance(entry, terms)
        ranked.append((-relevance, kind_rank, start, r.name))
    return sorted(ranked)


def _pick_defines(rows: list[Any], qids: set[str], terms: set[str]) -> list[tuple[str, int]]:
    """The first ``_DEFINES_PER_CANDIDATE`` distinct names of one file, best-ranked first."""
    ranked = _rank_defines(rows, qids, terms)
    # Beside a name that scores like a signature hit, the names that score nothing
    # are filler. One docstring word is too weak for that: it only orders them.
    about = bool(ranked) and -ranked[0][0] >= _RELEVANCE_SIG_WEIGHT
    picked: list[tuple[str, int]] = []
    taken: set[str] = set()
    for relevance, _kind, start, name in ranked:
        if about and not relevance:
            break
        if name in taken:
            continue
        taken.add(name)
        picked.append((name, start))
        if len(picked) >= _DEFINES_PER_CANDIDATE:
            break
    return picked


async def _hydrate_symbols_for_hits(
    session,
    repo_id: str,
    hits: list[dict],
    ctx: Any = None,
    question_ids: set[str] | None = None,
    question: str = "",
) -> None:
    """Mutate `hits` in place: attach `symbols` list to top-N whole-file hits.

    Symbols the question names by identifier move to the top of their file's
    list and get a ``source_excerpt``, so synthesis sees the body it is asked
    about rather than only the enclosing class.

    The top hit gets ``_MAX_SYMBOLS_TOP_HIT`` slots, the rest
    ``_MAX_SYMBOLS_PER_HIT``. ``question`` ranks which symbols fill them and
    earns the leading few a body, since a prose question names no identifier.
    """
    question_ids = question_ids or set()
    qids_lower = {q.lower() for q in question_ids}
    # Once per call: the question's terms, stemmed to match identifier roots.
    term_stems = {_stem(t) for t in content_terms(question)}

    enrich_paths = _enrich_paths(hits)
    if not enrich_paths:
        return

    res = await session.execute(
        select(WikiSymbol)
        .where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_(enrich_paths),
        )
        .order_by(WikiSymbol.file_path, WikiSymbol.start_line)
    )
    by_file: dict[str, list[dict]] = {}
    repo_root = Path(str(ctx.path)) if ctx and ctx.path else None
    session_factory = getattr(ctx, "session_factory", None)
    # One live read per hydrated file, shared by the bounds gate and the
    # signature/body slices. None when unreadable (missing/outside root).
    text_cache: dict[str, str | None] = {}
    # Lines of a minified bundle: each holds many symbols, so none has a signature there.
    crowded: dict[str, frozenset[int]] = {}
    rows = res.scalars().all()
    for row in rows:
        path = row.file_path
        if path not in text_cache:
            text_cache[path] = _read_repo_text(repo_root, path)
            crowded[path] = crowded_long_lines(
                (text_cache[path] or "").encode("utf-8", errors="replace"),
                (r.start_line for r in rows if r.file_path == path),
            )
        entry = await _symbol_entry(
            row,
            None if row.start_line in crowded[path] else text_cache[path],
            repo_root,
            session_factory,
            qids_lower,
            term_stems,
        )
        by_file.setdefault(row.file_path, []).append(entry)

    for i, h in enumerate(hits):
        path = h.get("target_path")
        if path not in by_file:
            continue
        cap = _MAX_SYMBOLS_TOP_HIT if i == 0 else _MAX_SYMBOLS_PER_HIT
        kept = _keep_symbols(by_file[path], h, cap)
        text = text_cache.get(path)
        _attach_relevant_excerpts(kept, repo_root, path, text)
        _deepen_matched_excerpts(kept, repo_root, path, text)
        _attach_whole_constants(kept, repo_root, path, text)
        cut = [a for a in h.get("_anchor_symbols") or [] if a.get("_statement")]
        for a, s in itertools.product(cut, kept):
            if (a["name"], a["start_line"]) == (s["name"], s["start_line"]):
                s["source_excerpt"] = with_statement(s.get("source_excerpt"), s["start_line"], a)
        # Sort final slice by start_line for natural reading order.
        kept.sort(key=lambda s: s["start_line"])
        h["symbols"] = kept


def _enrich_paths(hits: list[dict]) -> list[str]:
    """The top ``_ENRICH_TOP_N_HITS`` whole-file paths, paged or not, in rank order."""
    # `hits` is already sorted by descending score upstream.
    enrich_paths: list[str] = []
    for h in hits:
        if len(enrich_paths) >= _ENRICH_TOP_N_HITS:
            break
        if h.get("target_path") and h.get("page_type") in FILE_ROW_TYPES:
            enrich_paths.append(h["target_path"])
    return enrich_paths


async def _symbol_entry(
    row,
    text: str | None,
    repo_root: Path | None,
    session_factory: Any,
    qids_lower: set[str],
    term_stems: set[str],
) -> dict[str, Any]:
    """One hydrated symbol: verified bounds, live signature, match and relevance."""
    # Trust contract (shared with get_symbol): verify stored bounds before
    # slicing live text. Unverified, fall back to the stored signature and no
    # body: consistent beats a live slice at the wrong lines.
    if text is not None:
        check = await verify_and_heal(session_factory, row, text)
        start_line, end_line, verified = check.start_line, check.end_line, check.verified
    else:
        start_line, end_line, verified = row.start_line, row.end_line, False
    # For constants/variables the stored signature is the verbatim assignment;
    # the def-line reader would join unrelated following lines.
    if row.kind in ("constant", "variable") or not verified:
        rich_sig = None
    else:
        rich_sig = _read_signature_from_source(
            repo_root, row.file_path, start_line, text=text
        )
    matched = _question_names_symbol(row, qids_lower)
    entry: dict[str, Any] = {
        "name": row.name,
        "kind": row.kind,
        "signature": rich_sig or row.signature,
        "docstring": row.docstring or "",
        "start_line": start_line,
        "end_line": end_line,
        "_matched": matched,
        "_verified": verified,
        "_parent": row.parent_name,
        "_language": row.language,
    }
    # Scored once here, not per sort comparison.
    entry["_relevance"] = _symbol_relevance(entry, term_stems)
    # A namespace or module spanning a file is not a body: it would be the
    # file's head, crowding out the code asked about ("Envoy's ..." matched
    # `namespace Envoy` and spent 120 lines of an unrelated header).
    if matched and verified and not _is_file_container(row.kind, start_line, end_line):
        src = _read_symbol_source(
            repo_root, row.file_path, start_line, end_line, text=text
        )
        if src:
            entry["source_excerpt"] = src
    return entry


def _keep_symbols(syms: list[dict], hit: dict, cap: int) -> list[dict]:
    """The ``cap`` symbols of one file worth the synthesis context, in priority order."""
    # Decides which symbols are kept; the caller restores reading order.
    syms.sort(key=lambda s: (not s["_matched"], -s["_relevance"], s["start_line"]))
    # Anchored symbols first, so siblings matching through their parent's name
    # cannot evict the one the question asked about.
    anchor_names = {a.get("name") for a in (hit.get("_anchor_symbols") or [])}
    kept: list[dict] = [s for s in syms if s["name"] in anchor_names][:cap]
    # Then the rest of the matched symbols, then unmatched, up to the cap.
    kept.extend(s for s in syms if s["_matched"] and s not in kept)
    kept = kept[:cap]
    for s in syms:
        if s in kept:
            continue
        if len(kept) >= cap:
            break
        kept.append(s)
    return kept


def _attach_relevant_excerpts(
    kept: list[dict], repo_root: Path | None, path: str, text: str | None
) -> None:
    """Give the leading question-relevant symbols without an excerpt a body."""
    # A prose question matches no identifier, so relevance earns the body.
    # `kept` is still in priority order here.
    bodied = 0
    for s in kept:
        if bodied >= _RELEVANT_EXCERPT_MAX_SYMBOLS:
            break
        if s.get("source_excerpt") or not s["_relevance"] or not s["_verified"]:
            continue
        if _is_file_container(s.get("kind"), s["start_line"], s.get("end_line")):
            continue
        src = _read_symbol_source(
            repo_root,
            path,
            s["start_line"],
            s.get("end_line") or 0,
            text=text,
        )
        if src:
            s["source_excerpt"] = src
            bodied += 1


def _attach_whole_constants(
    kept: list[dict], repo_root: Path | None, path: str, text: str | None
) -> None:
    """Show each listed short multi-line constant whole, not its opening line."""
    for s in kept:
        if s.get("source_excerpt") or not s["_verified"]:
            continue
        if s["kind"] not in ("constant", "variable"):
            continue
        end = s.get("end_line") or 0
        if 1 < end - s["start_line"] + 1 <= _WHOLE_CONSTANT_MAX_LINES and (
            src := _read_symbol_source(repo_root, path, s["start_line"], end, text=text)
        ):
            s["source_excerpt"] = src


def _deepen_matched_excerpts(
    kept: list[dict], repo_root: Path | None, path: str, text: str | None
) -> None:
    """Re-read the leading matched excerpts at the inline-body depth."""
    # Runs while `kept` is in priority order. Reading the leading few at the
    # depth ``symbol_bodies`` serves keeps synthesis consistent with it; the
    # short excerpt can stop before the logic. Bounded to protect the prompt.
    upgraded = 0
    for s in kept:
        if upgraded >= _SYNTH_FULL_BODY_MAX_SYMBOLS:
            break
        if not s.get("_matched") or not s.get("source_excerpt"):
            continue
        fuller = _read_symbol_source(
            repo_root,
            path,
            s["start_line"],
            s.get("end_line") or 0,
            max_lines=_SYNTH_FULL_SOURCE_LINES,
            text=text,
        )
        if fuller:
            s["source_excerpt"] = fuller
        upgraded += 1
