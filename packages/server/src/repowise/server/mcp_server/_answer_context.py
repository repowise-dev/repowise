"""LLM context construction for ``get_answer``.

The LLM only ever sees what we put in its prompt. This module owns *that*
text — and only that. Three responsibilities, each in its own function so
the orchestrator can swap individual layers without re-deriving the rest:

  1. ``fetch_relevant_decisions`` — for "why"-shaped questions, pull
     DecisionRecord rows that touch the top hits. Architectural rationale
     lives in ADRs, not file summaries — without this layer the LLM hedges
     on every "why" question even when ``get_why`` would have the answer.

  2. ``build_structured_prelude`` — a short scaffolding block placed BEFORE
     the file excerpts: top symbols by PageRank, recent significant commits,
     decision titles, co-change partners. Gives the LLM a frame to interpret
     the excerpts against, rather than reading them cold.

  3. ``build_context_block`` — assembles the final prompt body: prelude
     followed by per-hit excerpts with their hydrated symbols. Lives here
     so the formatting is colocated with the data sources that feed it.
"""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy import select

from repowise.core.analysis.decisions.lifecycle import is_governing
from repowise.core.analysis.decisions.scope import binds_to_paths
from repowise.core.persistence.crud.authority import decision_currencies
from repowise.core.persistence.crud.decision_private import servable_rows
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import DecisionRecord, GitMetadata

# Heuristic for "why"-shaped questions. Cheap — first-word check plus
# "why" appearing as a whole word. Conservative so we don't mistakenly
# fuse ADRs into a "how does X work" question (which has its own grounding
# needs and doesn't want ADR-driven hedging).
_WHY_PATTERN = re.compile(r"\bwhy\b", re.IGNORECASE)

# Heuristic for "how does X work" mechanism questions. Two precise signals, both
# tuned to avoid the union path's two failure directions:
#
#   * ``_MECHANISM_HOW_RE`` — "how" as a whole word, but NOT the quantity/degree
#     phrasings ("how many/much/long/large/big/old/often"), which are VALUE
#     questions, nor "how come" (a "why" in disguise). "How does X verify …" is
#     mechanism; "how many definitions of X" is not.
#   * ``_MECHANISM_LEAD_RE`` — an imperative walkthrough verb at the START of the
#     question ("explain …", "trace …", "walk me through …"). Anchored to the
#     lead so it fires on "Explain how bounds heal" but not on a naming question
#     that merely contains the word ("where is the trace helper defined").
#
# A bare mechanism VERB anywhere in the sentence is deliberately NOT a signal: it
# false-fires on lookup questions ("where is compute_score defined", "what does
# route_request return") that the union-of-bodies reply answers correctly. On the
# real question distribution every mechanism question leads with "how" or an
# imperative, so the verb-anywhere path bought recall we don't need at a precision
# cost we can't afford — dropped.
_MECHANISM_HOW_RE = re.compile(
    r"\bhow\b(?!\s+(?:many|much|long|large|big|old|often|frequently|come)\b)",
    re.IGNORECASE,
)
_MECHANISM_LEAD_RE = re.compile(
    r"^\s*(?:explain|describe|trace|outline|walk(?:\s+me)?\s+through|step\s+through)\b",
    re.IGNORECASE,
)


def is_mechanism_question(question: str) -> bool:
    """True when the question asks HOW a mechanism works, not merely names a symbol.

    "How does get_symbol verify bounds?" is a mechanism question whose answer may
    live in a *different* file than the named symbol's body — so the exact-name
    union fast path (which just dumps the named symbol's definitions) is the wrong
    reply, even for a small union. A bare naming/lookup question ("what does X
    return", "where is Y defined") or a value question ("how many definitions of
    X") is not a mechanism question and still unions.
    """
    if not question:
        return False
    return bool(_MECHANISM_HOW_RE.search(question) or _MECHANISM_LEAD_RE.search(question))


# How many decision records to inject, and per-record truncation. Three is
# usually enough — most files are governed by 0–2 active ADRs; 3 gives room
# for one tangential overlap without blowing the context budget.
_MAX_DECISIONS_INJECTED = 3
_DECISION_RATIONALE_CHARS = 400

# How many significant commits to surface in the prelude. Recent + filtered
# already by the indexer — we just take the head of the list per hit.
_MAX_PRELUDE_COMMITS_PER_HIT = 2

# Per-symbol truncation in the context block. Matches the existing
# get_answer behavior — separate constants here so future tuning doesn't
# have to thread through the orchestrator.
_MAX_SYMBOL_DOC_CHARS = 120
_MATCHED_SYMBOL_DOC_CHARS = 400
# A hit's fallback text is a one-line LLM summary or a 200-char page opener,
# so 800 is already generous for those.
_MAX_CHARS_PER_HIT_SUMMARY = 800
# A real page excerpt is a different thing and gets its own cap. It was
# sharing the summary cap, which truncated fetched page content to less than
# half of what the fetch had asked the database for. This value must stay at
# or above the fetch size — tool_answer.answer checks that at import time,
# since the fetch size lives in another module.
_MAX_CHARS_PER_HIT_EXCERPT = 1500


def is_why_question(question: str) -> bool:
    """True when the question is about rationale, not mechanism.

    "why" present as a whole word is the signal. We avoid substring matches
    ("typewriter" contains "why" — no, but the principle holds for less
    obvious cases) by anchoring to word boundaries.
    """
    return bool(question and _WHY_PATTERN.search(question))


# ---------------------------------------------------------------------------
# Decision-record fusion
# ---------------------------------------------------------------------------


async def fetch_relevant_decisions(
    ctx: Any,
    repo_id: str,
    target_paths: list[str],
    *,
    question: str | None = None,
    exclude_spec: Any = None,
    limit: int = _MAX_DECISIONS_INJECTED,
) -> list[dict]:
    """Return up to ``limit`` decisions bearing on the question or its top hits.

    First the decisions in force that answer *question* itself, ranked as
    ``get_why`` ranks a question (same corpus, same relevance floor), so a
    recorded reason is found whichever files retrieval surfaced. Then those
    touching ``target_paths``, ranked by overlap: a decision touching three of
    the top hits is more relevant than one touching only the fifth, ties broken
    by lane (an accepted decision over a candidate) and confidence. Only
    active+proposed records: deprecated and superseded ones are history.

    Each row carries the lane, not the status column, because these rows are
    rendered into a model prompt. A candidate labelled ``active`` reads to the
    model as something the repository has settled on, which is exactly the
    claim nobody has made about it.
    """
    from repowise.core.analysis.decisions.policy_store import layer_mode

    if layer_mode(getattr(ctx, "path", None)) == "off":
        return []
    if not target_paths and not question:
        return []
    targets_set = set(target_paths)
    async with get_session(ctx.session_factory) as session:
        res = await session.execute(
            select(DecisionRecord).where(
                DecisionRecord.repository_id == repo_id,
                DecisionRecord.status.in_(("active", "proposed")),
                await servable_rows(session),
            )
        )
        all_decisions = list(res.scalars().all())
        currencies = await decision_currencies(session, repo_id, all_decisions)
        answering = await _decisions_answering(session, repo_id, question, exclude_spec)
    by_id = {d.id: d for d in all_decisions}
    answering = [by_id[i] for i in answering if i in by_id][:limit]

    scored: list[tuple[int, float, DecisionRecord]] = []
    for d in all_decisions:
        # Ranked by overlap count, so a footprint would outrank a record
        # naming one file exactly, and this renders into the prompt.
        if not binds_to_paths(d.scope_basis):
            continue
        try:
            affected = set(json.loads(d.affected_files_json or "[]"))
        except (json.JSONDecodeError, TypeError):
            affected = set()
        overlap = len(affected & targets_set)
        currency = currencies.get(d.id)
        # Accepted once and withdrawn since: not a reason to put to the model.
        if overlap == 0 or (currency is not None and not is_governing(currency)):
            continue
        # An accepted decision outranks a candidate at the same overlap;
        # confidence breaks ties within a lane. Negative tuple element so
        # higher = better after ascending sort.
        lane_rank = 0 if currency is not None else 1
        scored.append((-overlap, lane_rank, d))

    scored.sort(key=lambda t: (t[0], t[1], -(t[2].confidence or 0.0)))
    chosen = {d.id for d in answering}
    selected = answering + [d for _, _, d in scored if d.id not in chosen]
    return [_decision_to_dict(d, currencies.get(d.id)) for d in selected[:limit]]


async def _decisions_answering(
    session: Any, repo_id: str, question: str | None, exclude_spec: Any
) -> list[str]:
    """Ids of the decisions in force that clear ``get_why``'s floor for *question*, best-first.

    Empty with no question, and on any failure: the path-overlap lane beside it
    must not be lost to an error here.
    """
    from repowise.core.persistence.crud.authority import accepted_decision_ids
    from repowise.server.mcp_server.tool_why.loading import _decision_corpus
    from repowise.server.mcp_server.tool_why.ranking import _score_keyword_matches

    if not question:
        return []
    try:
        corpus = await _decision_corpus(session, repo_id, exclude_spec)
        in_force = await accepted_decision_ids(session, repo_id, governing_only=True)
        ranked = _score_keyword_matches(corpus, question, set())
    except Exception:
        return []
    return [d.id for _, d in ranked if d.id in in_force]


def _decision_to_dict(d: DecisionRecord, currency: str | None) -> dict:
    """Compact projection — only fields the LLM needs to ground rationale.

    ``lane`` is ``accepted`` or ``candidate``, and it replaces the status
    column because this string is rendered verbatim into a model prompt.
    """
    rationale = (d.rationale or "").strip()
    if len(rationale) > _DECISION_RATIONALE_CHARS:
        rationale = rationale[:_DECISION_RATIONALE_CHARS].rstrip() + "…"
    return {
        "title": d.title,
        "lane": "accepted" if currency is not None else "candidate",
        "currency": currency,
        "decision": (d.decision or "").strip(),
        "rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Structured prelude
# ---------------------------------------------------------------------------


async def build_structured_prelude(
    hits: list[dict],
    decisions: list[dict],
    ctx: Any,
    repo_id: str,
) -> str:
    """Build the scaffolding block placed before file excerpts.

    Layout (each section omitted when empty so the prelude is never just
    section headers):

        Top symbols by relevance: ...
        Calls made by <entry>, in source order: ...
        Recent significant commits: ...
        Decision records: ...

    Designed to fit in roughly 400-800 chars regardless of how many hits we
    pass in. The point is *frame*, not coverage — the file excerpts that
    follow carry the actual material.
    """
    sections: list[str] = []

    top_symbols = _top_symbols_summary(hits)
    if top_symbols:
        sections.append(f"Top symbols by relevance: {top_symbols}")

    # Read from the call graph, so the order is a fact, not a guess.
    sequence = next((h["_call_sequence"] for h in hits if h.get("_call_sequence")), "")
    if sequence:
        sections.append(sequence)

    commits_line = await _recent_commits_summary(hits, ctx, repo_id)
    if commits_line:
        sections.append(f"Recent significant commits: {commits_line}")

    if decisions:
        titles = "; ".join(f"{d['title']} ({d['lane']})" for d in decisions)
        sections.append(f"Decision records touching these files: {titles}")

    if not sections:
        return ""
    return "## Context scaffolding\n\n" + "\n".join(f"- {s}" for s in sections) + "\n"


def _top_symbols_summary(hits: list[dict]) -> str:
    """One-line summary of the top question-matched symbols across hits.

    Prefers symbols flagged ``_matched`` by upstream symbol hydration —
    those are the ones the question explicitly named. Falls back to the
    first symbol of the top hit when no matches are present.
    """
    matched: list[str] = []
    for h in hits[:3]:
        for s in h.get("symbols") or []:
            if s.get("_matched"):
                name = s.get("name") or s.get("signature") or ""
                kind = s.get("kind") or "?"
                if name:
                    matched.append(f"{name} ({kind}) in {h.get('target_path', '')}")
            if len(matched) >= 4:
                break
        if len(matched) >= 4:
            break
    if matched:
        return "; ".join(matched)

    # No matched symbols — surface the head symbol of the top hit so the
    # LLM at least knows what's in the most relevant file.
    if hits and hits[0].get("symbols"):
        s = hits[0]["symbols"][0]
        name = s.get("name") or ""
        kind = s.get("kind") or ""
        path = hits[0].get("target_path", "")
        if name:
            return f"{name} ({kind}) in {path}"
    return ""


async def _recent_commits_summary(hits: list[dict], ctx: Any, repo_id: str) -> str:
    """Short summary of significant commits across the top hits.

    GitMetadata.significant_commits_json is already filtered by the indexer
    for noise (style/chore commits dropped). We surface the most recent
    couple per hit, deduplicated by SHA — enough to anchor "what changed
    recently" follow-ups without rebuilding the git log.
    """
    paths = [h.get("target_path") for h in hits[:3] if h.get("target_path")]
    if not paths:
        return ""
    async with get_session(ctx.session_factory) as session:
        res = await session.execute(
            select(GitMetadata.file_path, GitMetadata.significant_commits_json).where(
                GitMetadata.repository_id == repo_id,
                GitMetadata.file_path.in_(paths),
            )
        )
        rows = list(res.all())

    seen_shas: set[str] = set()
    lines: list[str] = []
    for _path, sig_json in rows:
        try:
            commits = json.loads(sig_json or "[]")
        except (json.JSONDecodeError, TypeError):
            continue
        for c in commits[:_MAX_PRELUDE_COMMITS_PER_HIT]:
            sha = (c.get("sha") or "")[:7]
            if sha in seen_shas or not sha:
                continue
            seen_shas.add(sha)
            msg = (c.get("message") or "").split("\n")[0][:80]
            date = (c.get("date") or "")[:10]
            lines.append(f"{sha} {date} {msg}")
            if len(lines) >= 4:
                break
        if len(lines) >= 4:
            break
    return "; ".join(lines)


# ---------------------------------------------------------------------------
# Context block assembly
# ---------------------------------------------------------------------------


def build_context_block(
    hits: list[dict],
    prelude: str = "",
    decisions: list[dict] | None = None,
    *,
    max_chars_per_hit: int = _MAX_CHARS_PER_HIT_SUMMARY,
    max_chars_per_excerpt: int = _MAX_CHARS_PER_HIT_EXCERPT,
) -> str:
    """Format the LLM prompt body: prelude + decisions block + per-hit excerpts.

    Replaces the inline ``_build_context_block`` in tool_answer. Behavior
    parity for the per-hit part (file summary, symbol signatures, matched-
    symbol source bodies); additions are the prelude and the optional
    decisions block, each gated on having content.
    """
    parts: list[str] = []
    if prelude:
        parts.append(prelude.rstrip())
    if decisions:
        parts.append(_format_decisions_block(decisions))
    parts.append(_format_hits_block(hits, max_chars_per_hit, max_chars_per_excerpt))
    return "\n\n".join(p for p in parts if p)


def _format_decisions_block(decisions: list[dict]) -> str:
    """Pull the ADRs to the front of the prompt where the LLM grounds intent."""
    lines = [
        "## Recorded decisions bearing on this question",
        "An accepted decision is the repository's recorded reason. When one "
        "answers the question, lead with it and name it by its title.",
    ]
    for i, d in enumerate(decisions, start=1):
        review = ", needs review" if d.get("currency") == "needs_review" else ""
        lines.append(f"[D{i}] {d['title']} ({d['lane']}{review})")
        if d.get("decision"):
            lines.append(f"    decision: {d['decision']}")
        if d.get("rationale"):
            lines.append(f"    rationale: {d['rationale']}")
    return "\n".join(lines)


def _format_hits_block(
    hits: list[dict],
    max_chars_per_hit: int,
    max_chars_per_excerpt: int = _MAX_CHARS_PER_HIT_EXCERPT,
) -> str:
    """Format the per-hit excerpts. Mirrors the prior tool_answer behaviour."""
    parts: list[str] = []
    for i, h in enumerate(hits, start=1):
        # Prefer a real page excerpt when one was attached, so the LLM reads
        # the page's actual prose rather than a one-line summary of it. It is
        # capped separately: the excerpt's size was already decided by the
        # fetch, and re-applying the (smaller) summary cap here threw away
        # content the query had paid for.
        excerpt = h.get("excerpt") or ""
        if excerpt:
            body = excerpt[:max_chars_per_excerpt]
        else:
            body = (h.get("summary") or h.get("snippet") or "")[:max_chars_per_hit]
        # Tag expanded hits so the LLM knows they didn't surface in retrieval
        # directly — useful context when deciding how much weight to put on
        # them in the answer.
        tag = " [graph-expanded]" if h.get("_expanded_from") else ""
        sources = h.get("_sources") or set()
        src_tag = f" [{'+'.join(sorted(sources))}]" if sources else ""
        block = [
            f"[{i}] {h.get('target_path', '')} (score={h.get('score', 0.0):.3f}){tag}{src_tag}",
            f"    title: {h.get('title', '')}",
            f"    summary: {body}",
        ]
        symbols = h.get("symbols") or []
        if symbols:
            block.append("    symbols:")
            for s in symbols:
                sig = s.get("signature") or s.get("name") or ""
                kind = s.get("kind") or "?"
                matched = bool(s.get("_matched"))
                doc = (s.get("docstring") or "").strip()
                doc_cap = _MATCHED_SYMBOL_DOC_CHARS if matched else _MAX_SYMBOL_DOC_CHARS
                match_tag = " [question-match]" if matched else ""
                block.append(f"      - [{kind}]{match_tag} {sig}")
                if doc:
                    trimmed = " ".join(doc.split())[:doc_cap]
                    block.append(f"          docstring: {trimmed}")
                src = s.get("source_excerpt")
                if src:
                    block.append(f"          source{_line_span(s.get('start_line'), src)}:")
                    for line in src.splitlines():
                        block.append(f"              {line}")
        block.extend(_grounding_lines(h.get("_grounding") or []))
        parts.append("\n".join(block))
    return "\n\n".join(parts)


def _grounding_lines(grounding: list[dict]) -> list[str]:
    """The implementation bodies behind a hit (``tool_answer.grounding``)."""
    if not grounding:
        return []
    lines = ["    implementation (read from source):"]
    for g in grounding:
        owner = f"{g['parent']}::" if g.get("parent") else ""
        span = _line_span(g["start_line"], g["source"])
        lines.append(f"      - {owner}{g['name']} in {g['path']}{span}:")
        lines.extend(f"              {line}" for line in g["source"].splitlines())
        if g.get("truncated"):
            lines.append(f"              ... (body continues to line {g['end_line']})")
    return lines


def _line_span(start: int | None, src: str) -> str:
    """`` (lines a-b)`` for a body slice read from *start*, so the answer can cite lines."""
    if not start or start < 1:
        return ""
    return f" (lines {start}-{start + src.count(chr(10))})"
