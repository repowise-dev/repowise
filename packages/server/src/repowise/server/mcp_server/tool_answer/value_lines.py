"""Value lines: the line inside a function body that sets the value a question asks for.

"What is the timeout for the FTS leg" is answered by ``wait_for(ctx.fts.search(...),
timeout=5.0)``, a keyword argument in a body. No page renders it and no symbol is
named after it, so retrieval never reaches it. This stage greps code lines that
assign a number to a name carrying the question's value word (``timeout=``,
``MAX_RETRIES =``), keeps the line whose own words and enclosing symbol name
carry the most of the question's other words, and anchors that symbol (the
function around the line, or the constant it defines) so it reaches synthesis.

A question naming code (``in get_answer``) means that code and what it imports
directly, so a line outside that reach is not its answer.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any, NamedTuple

from sqlalchemy import select

from repowise.core.analysis.decisions.rationale_comments import CODE_EXTENSIONS
from repowise.core.analysis.health.duplication.limits import DuplicationLimits
from repowise.core.persistence.models import WikiSymbol
from repowise.core.symbol_spans import symbol_at
from repowise.server._test_flags import FileTestFlags
from repowise.server.mcp_server._code_rationale import _salient_numbers
from repowise.server.mcp_server._flow_path import file_adjacency
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import is_excluded, source_for
from repowise.server.mcp_server._query_terms import content_terms
from repowise.server.mcp_server.tool_answer.confidence import _is_value_question
from repowise.server.mcp_server.tool_answer.hydration import _stem_hit, _text_stems
from repowise.server.mcp_server.tool_answer.symbols import _anchor_chosen_symbols, def_verifier

# Words a code name carries when it holds a tunable number.
_VALUE_WORDS = frozenset(
    {
        "timeout", "limit", "max", "min", "cap", "threshold", "ttl", "retries", "retry",
        "concurrency", "interval", "delay", "budget", "floor", "depth", "port", "workers",
    }
)
# Question words that say a value is wanted, never which one.
_SHAPE_WORDS = frozenset({"default", "value", "many", "much", "long", "large", "big", "set"})
_GLOBS = [f"*.{ext}" for ext in sorted(CODE_EXTENSIONS - {"toml", "yaml", "yml", "sql"})]
_MAX_LINES = 4000
# A longer line is minified: many statements share it, so only the text this
# close before a number tells what the number is.
# Counted in characters, not bytes: up to this length every line is read whole.
_MINIFIED_LINE = DuplicationLimits().minified_max_line_bytes
_NEAR_CHARS = 200
# Shown after the number, never counted: the next text can be another statement.
_AFTER_CHARS = 200
# Statements of one minified line that tie are shown together, up to this many.
_MAX_SHOWN = 3
# A line must carry this many of the question's other words, counting its
# enclosing function's name: one shared word is a coincidence in a large repo.
_MIN_EVIDENCE = 2
# A module-level constant holds its own line; a function holds a line in its body.
_HOLDER_KINDS = ("function", "method", "constant", "variable")
# More winners than this tie at the top score: the question does not pick one.
_MAX_WINNERS = 2


class _Line(NamedTuple):
    path: str
    line: int
    text: str


def _value_words(question: str) -> list[str]:
    words = {w.lower() for w in re.findall(r"[A-Za-z]+", question)}
    return sorted(words & _VALUE_WORDS)


def _grep_value_lines(
    root: Path, words: list[str], flags: FileTestFlags | None = None
) -> list[_Line]:
    """Code lines assigning a number to a name holding one of *words*."""
    source = source_for(root)
    if source is None:
        return []
    alt = "|".join(words)
    # ``name = 5``, ``name=5``, ``"name": 5`` and an annotated ``name: float = 5``.
    pattern = rf"[A-Za-z_]*({alt})[A-Za-z_]*['\"]?[[:space:]]*(:[^=]*)?[:=][[:space:]]*-?[0-9]"
    hits = source.grep(pattern, paths=_GLOBS, ignore_case=True, limit=_MAX_LINES)
    flags = flags or FileTestFlags()
    return [_Line(path, num, text) for path, num, text in hits if not flags.is_test_material(path)]


def _evidence(nouns: list[str], text: str) -> set[str]:
    stems = _text_stems(text)
    return {n for n in nouns if _stem_hit(n, stems)}


def _possible(nouns: list[str], text: str) -> int:
    """At most how many of *nouns* are in *text*, without splitting it into words:
    a word that hits shares its first four letters (:func:`_stem_hit`)."""
    low = text.lower()
    return sum(n[:4] in low for n in nouns)


def _statements(
    nouns: list[str], words: list[str], text: str, holder: set[str]
) -> list[slice]:
    """Where a minified line sets a number, up to that number, best ones only: those
    that add the most question words to *holder*, then carry the most themselves.
    Every repeat but the spaces is bounded, so the search stays linear in the line."""
    assigns = re.compile(
        rf"(?:{'|'.join(words)})[A-Za-z_]{{0,80}}['\"]?\s*"
        rf"(?::[^=]{{0,120}}?)??[:=]\s*-?[0-9][0-9A-Za-z_.]{{0,20}}"
        r"(?:(?<=[eE])[+-][0-9]{1,4})?",
        re.IGNORECASE,
    )
    wanted = [n for n in nouns if n not in holder]
    best, top = [], (-1, -1)
    for m in assigns.finditer(text):
        at = slice(max(0, m.start() - _NEAR_CHARS), m.end())
        part = text[at]
        # Most parts cannot better the best so far, and are never split.
        ceiling = (len(holder) + _possible(wanted, part), _possible(nouns, part))
        if ceiling < top or (ceiling == top and len(best) == _MAX_SHOWN):
            continue
        found = _evidence(nouns, part)
        rank = (len(found | holder), len(found))
        if rank > top:
            best, top = [], rank
        if rank == top and len(best) < _MAX_SHOWN:
            best.append(at)
    return best


def _far_statement(words: list[str], text: str) -> list[slice]:
    """The name and the number of a minified line when they are too far apart for
    :func:`_statements`: the first name that is set, and the next number after it."""
    word = "|".join(words)
    name = re.search(rf"(?:{word})[A-Za-z_]{{0,80}}['\"]?\s*:", text, re.IGNORECASE)
    name = name or re.search(word, text, re.IGNORECASE)
    number = name and re.compile(r"[:=]\s*-?[0-9]").search(text, name.end() - 1)
    return [slice(max(0, m.start() - _NEAR_CHARS), m.end()) for m in (name, number) if m]


async def _reach(
    session, repo_id: str, question_ids: set[str], flags: FileTestFlags, exclude_spec: Any = None
) -> set[str] | None:
    """Files the question's named code lives in plus their direct neighbours, or None."""
    if not question_ids:
        return None
    res = await session.execute(
        select(WikiSymbol.file_path).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.name.in_(list(question_ids)),
            WikiSymbol.kind.in_(("function", "method", "class")),
        )
    )
    owners = {
        p
        for (p,) in res.all()
        if p and not flags.is_test_material(p) and not is_excluded(p, exclude_spec)
    }
    if not owners:
        return None
    adj = await file_adjacency(session, repo_id, exclude_spec)
    return owners | {n for o in owners for n in adj.get(o, ()) if not flags.is_test_material(n)}


async def _holders(session, repo_id: str, lines: list[_Line]) -> dict[_Line, Any]:
    """The innermost function, method or constant holding each line."""
    res = await session.execute(
        select(WikiSymbol).where(
            WikiSymbol.repository_id == repo_id,
            WikiSymbol.file_path.in_({ln.path for ln in lines}),
            WikiSymbol.kind.in_(_HOLDER_KINDS),
        )
    )
    defs = [d for d in res.scalars().all() if d.start_line and d.end_line]
    out: dict[_Line, Any] = {}
    for ln in lines:
        holder = symbol_at((d for d in defs if d.file_path == ln.path), ln.line)
        if holder is not None:
            out[ln] = holder
    return out


def _winners(scored: list[tuple[int, int, _Line, Any]]) -> list[Any]:
    """The holders of the top-scoring lines, one per file, or [] when too many tie."""
    if not scored:
        return []
    scored.sort(key=lambda t: (-t[0], -t[1], t[2].path, t[2].line))
    best = scored[0][:2]
    top = [t for t in scored if t[:2] == best]
    files = {t[2].path for t in top}
    if len(files) > _MAX_WINNERS:
        return []
    seen: set[str] = set()
    out = []
    for _, _, ln, holder in top:
        if ln.path not in seen:
            seen.add(ln.path)
            out.append(holder)
    return out


def _asked_value(question: str) -> tuple[list[str], list[str]]:
    """The question's value words and its other content words, or two empty lists
    when it does not ask for a value this stage can find (a number in the
    question is :func:`_concept_anchor_hits`'s job)."""
    words = _value_words(question)
    if not words or not _is_value_question(question) or _salient_numbers(question):
        return [], []
    nouns = [
        t for t in content_terms(question, max_terms=32)
        if t not in _VALUE_WORDS and t not in _SHAPE_WORDS and "_" not in t
    ]
    return (words, nouns) if nouns else ([], [])


def _scored(
    nouns: list[str], words: list[str], holders: dict[_Line, Any]
) -> list[tuple[int, int, _Line, Any]]:
    """Lines whose text and holder name carry enough question words, scored.
    A minified line counts by its best statement, not by all its text."""
    out = []
    for ln, holder in holders.items():
        found = _evidence(nouns, holder.name or "")
        text = ln.text
        if len(text) > _MINIFIED_LINE:
            enough = len(found) + _possible(nouns, text) >= _MIN_EVIDENCE
            best = _statements(nouns, words, text, found) if enough else []
            text = text[best[0]] if best else ""
        found |= _evidence(nouns, text)
        if len(found) >= _MIN_EVIDENCE:
            out.append((len(found), len(_evidence(nouns, ln.path)), ln, holder))
    return out


def _attach_statements(
    hits: list[dict], nouns: list[str], words: list[str], scored: list[tuple[int, int, _Line, Any]]
) -> None:
    """Note on each anchor led by a minified line which part of it to show."""
    lead: dict[str, tuple[_Line, Any]] = {}
    for _, _, ln, holder in scored:
        lead.setdefault(ln.path, (ln, holder))
    for h in hits:
        ln, holder = lead.get(h.get("target_path") or "", (None, None))
        if ln is None or len(ln.text) <= _MINIFIED_LINE:
            continue
        best = _statements(nouns, words, ln.text, _evidence(nouns, holder.name or ""))
        best = best or _far_statement(words, ln.text)
        parts = [ln.text[at.start : at.stop + _AFTER_CHARS] for at in best]
        for s in h.get("_anchor_symbols") or []:
            if parts and s["name"] == holder.name:
                s["_statement"] = (ln.line, " ... ".join(parts))


async def value_line_anchor_hits(
    ctx: Any,
    session,
    repo_id: str,
    question: str,
    question_ids: set[str],
    hits: list[dict],
    exclude_spec: Any = None,
) -> list[dict]:
    """Anchor the symbol that sets the value the question asks for.

    Returns *hits* re-sorted, untouched when no line carries enough of the
    question.
    """
    root = getattr(ctx, "path", None)
    words, nouns = _asked_value(question)
    if root is None or not words:
        return hits
    flags = await graph_file_tests(session, repo_id)
    lines = await asyncio.to_thread(_grep_value_lines, Path(str(root)), words, flags)
    lines = [ln for ln in lines if not is_excluded(ln.path, exclude_spec)]
    reach = await _reach(session, repo_id, question_ids, flags, exclude_spec)
    if reach is not None:
        lines = [ln for ln in lines if ln.path in reach]
    if not lines:
        return hits
    scored = _scored(nouns, words, await _holders(session, repo_id, lines))
    chosen = _winners(scored)
    if not chosen:
        return hits
    verified = def_verifier(ctx.session_factory, Path(str(root)))
    await _anchor_chosen_symbols(hits, chosen, verified)
    _attach_statements(hits, nouns, words, scored)
    hits.sort(key=lambda h: h.get("score", 0.0), reverse=True)
    return hits
