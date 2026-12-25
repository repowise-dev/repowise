"""MCP Tool: get_answer — RAG-style synthesis over the wiki layer.

Single-call retrieval + LLM synthesis. Replaces the agent's multi-turn
search → context → read loop with one tool call that returns:

    {
      "answer":            str   — 2–5 sentence synthesised answer
      "citations":         list  — file paths backing the answer
      "confidence":        str   — "high" | "medium" | "low"
      "fallback_targets":  list  — top retrieval hits the agent should Read
                                   to verify (always present)
      "retrieval":         list  — raw top-N hits with snippets
      "symbol_bodies":     list  — full live body of each question-named
                                   definition (collapses the get_symbol
                                   follow-up); present only when the answer
                                   names a function/method/class that was
                                   hydrated
      "episodes":          list  — at most one dated fact recorded about this
                                   checkout that bears on the question, served
                                   beside the answer and never in place of it;
                                   present only when its scope intersects the
                                   answer's and confidence is below high (see
                                   ``episodes``)
      "more_definitions":  list    only on an answer-by-union (homonym) reply
                                   whose bodies overflowed the char budget:
                                   {file, name, line, symbol_id, hint} entries,
                                   the hint naming the path:start-end to read
    }

Answer-by-union: when the question names a symbol with N>=2 definitions no
qualifier disambiguates (``_severity_for`` x 4), the tool returns the UNION of
their bodies in ``symbol_bodies`` (grounding="exact_symbol"; confidence="high"
when the question asks for the definitions and none is cut, else "medium")
rather than a best_guesses pointer list (the pointer list is what triggers the
agent's get_symbol/get_context drill). A qualified miss (``Parent.leaf`` matching
no def) returns not-found instead of guessing a same-named symbol elsewhere.

When no LLM provider is configured, the tool degrades to retrieval-only
mode (returns ranked hits + snippets, confidence="low") so C1 / index-only
deployments still benefit from the structured single-call shortcut.

This module is the orchestrator only. The stages live in sibling modules and
each owns one decision: ``retrieval`` and ``symbols`` find the material,
``confidence`` grades it, ``bodies`` and ``evidence`` build what is served
beside the prose, ``payload`` / ``degraded`` shape the reply, ``cache`` decides
whether a stored one may be reused, and ``config`` holds every knob and flag.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json as _json  # noqa: F401  — re-exported: a test patches answer._json.dumps
import logging
import time
from dataclasses import dataclass
from typing import Any, NamedTuple

from repowise.core.persistence.database import get_session
from repowise.core.registry import ToolRecipe
from repowise.core.registry import mcp_tool_registry as mcp
from repowise.server.mcp_server._answer_context import (
    _MAX_CHARS_PER_HIT_EXCERPT,
)
from repowise.server.mcp_server._answer_context import (
    build_context_block as _build_context_block_v2,
)
from repowise.server.mcp_server._answer_context import (
    build_structured_prelude as _build_structured_prelude,
)
from repowise.server.mcp_server._answer_context import (
    fetch_relevant_decisions as _fetch_relevant_decisions,
)
from repowise.server.mcp_server._answer_context import (
    is_why_question as _is_why_question,
)
from repowise.server.mcp_server._answer_pipeline import (
    apply_pagerank_bias as _apply_pagerank_bias,
)
from repowise.server.mcp_server._answer_pipeline import (
    degraded_legs as _degraded_legs,
)
from repowise.server.mcp_server._answer_pipeline import (
    demote_noise_hits as _demote_noise_hits,
)
from repowise.server.mcp_server._answer_pipeline import drop_out_of_scope, in_scope
from repowise.server.mcp_server._answer_pipeline import (
    expand_via_graph as _expand_via_graph,
)
from repowise.server.mcp_server._answer_pipeline import (
    expand_via_parent_page as _expand_via_parent_page,
)
from repowise.server.mcp_server._answer_pipeline import (
    hybrid_retrieve as _hybrid_retrieve,
)
from repowise.server.mcp_server._answer_pipeline import hydrate_hits as _hydrate_hits
from repowise.server.mcp_server._answer_pipeline import (
    retrieval_legs as _retrieval_legs,
)
from repowise.server.mcp_server._answer_pipeline import (
    stamp_hybrid_rank as _stamp_hybrid_rank,
)
from repowise.server.mcp_server._entry_trace import (
    expand_via_entry_trace as _expand_via_entry_trace,
)
from repowise.server.mcp_server._flow_path import expand_via_flow_path as _expand_via_flow_path
from repowise.server.mcp_server._graph_files import graph_file_tests
from repowise.server.mcp_server._helpers import (
    _get_exclude_spec,
    _get_repo,
    _resolve_repo_context,
    _unsupported_repo_all,
    filter_dicts_by_key,
)
from repowise.server.mcp_server._line_hits import line_read_memo
from repowise.server.mcp_server._meta import NO_HITS_RECOVERY_HINT as _NO_HITS_RECOVERY_HINT
from repowise.server.mcp_server._meta import answer_hint as _answer_hint
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._named_paths import files_written_in, written_paths
from repowise.server.mcp_server._neighbor_rerank import (
    expand_via_neighbor_rerank as _expand_via_neighbor_rerank,
)
from repowise.server.mcp_server._origin_rank import (
    demoted_origins,
    file_origins,
    is_demoted_path,
    load_row_languages,
    load_row_origins,
)
from repowise.server.mcp_server._savings.interaction import note_grade_reason, timed_stage
from repowise.server.mcp_server.tool_answer.bodies import (
    _build_symbol_bodies,
    _gather_body_candidates,
    build_quotes,
)
from repowise.server.mcp_server.tool_answer.cache import (
    _serve_cached_answer,
    _write_answer_cache,
    remember_keyless_reply,
    serve_keyless_reply,
)
from repowise.server.mcp_server.tool_answer.callers import (
    NO_EVIDENCE,
    attach_graph_callers,
    caller_evidence,
    caller_lines,
    is_impact_question,
    may_ask_for_callers,
)
from repowise.server.mcp_server.tool_answer.citations import AnswerFiles, answer_files
from repowise.server.mcp_server.tool_answer.clauses import cover_clauses
from repowise.server.mcp_server.tool_answer.concept_names import (
    caller_named_files,
    concept_defining_files,
)
from repowise.server.mcp_server.tool_answer.confidence import (
    _agreement_dominant,
    _Grade,
    _grade_answer,
    _is_value_question,
    _retrieval_quality,
    dominance_reason,
    placed_hits,
    question_hits,
    uncovered_terms,
)
from repowise.server.mcp_server.tool_answer.config import (  # noqa: F401
    _GATED_EXCERPT_CHARS,
    _LEAN_HIGH_DROP_KEYS,  # re-exported for tests that assert the key set
    _NO_SYNTHESIS_NOTE,
    _PAGE_EXCERPT_HITS,
    _SYSTEM_PROMPT,
    _USER_TEMPLATE,
    _agreement_confidence_enabled,
    _always_synthesize,
    _cache_disabled,
    _symbol_agreement_enabled,
)
from repowise.server.mcp_server.tool_answer.covering_tests import (
    asks_for_tests,
    covering_tests,
)
from repowise.server.mcp_server.tool_answer.cut_off import answer_cut_off
from repowise.server.mcp_server.tool_answer.data_shape import (
    _is_data_shape_question,
    build_data_shape_payload,
    mine_data_shape,
)
from repowise.server.mcp_server.tool_answer.degraded import _degraded_payload
from repowise.server.mcp_server.tool_answer.documents import find_documents, place_documents
from repowise.server.mcp_server.tool_answer.episodes import CallVerdicts, prefetch_verdicts
from repowise.server.mcp_server.tool_answer.episodes import (
    attach_episode as _attach_episode,
)
from repowise.server.mcp_server.tool_answer.evidence import (
    _first_resolvable_id,  # noqa: F401  — re-exported: imported from here by tests
    _is_readable_path,
    _repo_root,
)
from repowise.server.mcp_server.tool_answer.fix_history import (
    asks_fix_history,
    fix_history_lines,
    named_file_fix_history,
)
from repowise.server.mcp_server.tool_answer.grounding import attach_grounding_bodies
from repowise.server.mcp_server.tool_answer.hydration import _enrich_paths
from repowise.server.mcp_server.tool_answer.measured import route_verbs
from repowise.server.mcp_server.tool_answer.neighbors import (
    attach_graph_neighbors,
    lead_file,
    neighbor_evidence,
)
from repowise.server.mcp_server.tool_answer.origin import origin_hint, origin_reply, wants_origin
from repowise.server.mcp_server.tool_answer.payload import (
    _apply_lean_high,  # noqa: F401  — backward-compatible helper re-export
    _build_best_guesses,  # noqa: F401  — re-exported: imported from here by tests
    _drop_duplicated_guess_excerpts,  # noqa: F401  — re-exported for the same reason
    _no_answer_payload,
    _trim_served_payload,  # noqa: F401  — backward-compatible helper re-export
    _union_answer_payload,
    _with_candidates,
    build_abstain_payload,
    build_synthesized_payload,
    build_value_payload,
)
from repowise.server.mcp_server.tool_answer.projection import projected_answer
from repowise.server.mcp_server.tool_answer.retrieval import (
    _apply_domain_penalty,
    _attach_page_excerpts,
    _intersection_boost,
    _rerank_by_coverage,
)
from repowise.server.mcp_server.tool_answer.scope import (
    ScopeResolution,
    resolve_scope,
    scope_gap_note,
    scope_label,
    scope_miss_note,
)
from repowise.server.mcp_server.tool_answer.symbols import (
    _SERVED_HITS,
    _anchor_symbol_hits,
    _concept_anchor_hits,
    _extract_question_identifiers,
    _extract_value_answer,
    _hydrate_candidate_defines,
    _hydrate_symbols_for_hits,
    drop_ruled_out_files,
    lead_with_files,
    place_caller_files,
    place_named_files,
    role_named_symbols,
)
from repowise.server.mcp_server.tool_answer.synthesis import (
    _hash_answer_identity,
    _hash_question,  # backward-compatible re-export for cache migrations/tests
    _normalize_scope,
    _resolve_provider_for_answer,
    _resolve_reasoning_for_answer,
    has_small_window,
    synthesize,
)
from repowise.server.mcp_server.tool_answer.value_lines import value_line_anchor_hits
from repowise.server.mcp_server.tool_search_symbols import issue_files

_log = logging.getLogger("repowise.mcp.answer")

# The excerpt fetch and the prompt formatter each cap page content in different
# modules; checked at import here, the only module that sees both caps.
if _MAX_CHARS_PER_HIT_EXCERPT < _GATED_EXCERPT_CHARS:
    raise RuntimeError(
        "get_answer would truncate the page content it fetches: the prompt "
        f"formatter caps an excerpt at {_MAX_CHARS_PER_HIT_EXCERPT} chars "
        f"while the fetch asks for {_GATED_EXCERPT_CHARS}. Raise "
        "_MAX_CHARS_PER_HIT_EXCERPT or lower _GATED_EXCERPT_CHARS."
    )


async def _attach_neighbors(
    payload: dict, *, wanted: bool, ctx, repo_id: str, hits: list[dict], exclude_spec
) -> dict:
    """``graph_neighbors`` for the file *payload* leads with; a failed lookup leaves it as is."""
    if not wanted:
        return payload
    lead = lead_file(payload)
    try:
        async with get_session(ctx.session_factory) as session:
            rows = await neighbor_evidence(
                session, repo_id, lead, hits, exclude_spec, repo_root=_repo_root(ctx)
            )
    except Exception:
        _log.warning("get_answer: graph neighbor lookup failed", exc_info=True)
        return payload
    return attach_graph_neighbors(payload, rows, lead)


class _Retrieved(NamedTuple):
    """What retrieval resolved, before any decision about how to answer.

    ``hits`` is capped for the response payload; ``resolved_pool`` is the
    same ranking before the cap, which is what ``candidates`` is built from.
    """

    hits: list[dict]
    resolved_pool: list[dict]
    question_ids: set[str]
    homonyms: dict
    flow_paths: list[list[str]]
    # Lines in another workspace repo's documents (see ``documents``).
    other_repo_lines: list[dict]
    # The normalized ``scope`` the question was asked under.
    scope: str | None = None
    # The ranking before the caller's names placed a file in it.
    own_pool: list[dict] | None = None


def _split_in_scope(split: dict[str, list[str]], scope: str) -> dict[str, list[str]]:
    """The held-at-medium definitions as a scoped reply names them: files
    outside the scope become a count. The grade itself saw every file, so a
    scope never lifts it."""
    shown = {}
    for name, paths in split.items():
        kept = [p for p in paths if in_scope(p, scope)]
        outside = len(paths) - len(kept)
        if outside:
            many = f"{outside} files outside the scope"
            kept.append("a file outside the scope" if outside == 1 else many)
        shown[name] = kept
    return shown


def _keep_in_scope(
    hits: list[dict], homonyms: dict, flow_paths: list[list[str]], scope: str | None
) -> tuple[list[dict], list[list[str]]]:
    """What retrieval found, less every file outside *scope*.

    Hydration drops out-of-scope hits, but graph expansion, anchoring and flow
    paths add files after it. A scoped caller asked about the scope, so none of
    them may reach the answer, its lists or synthesis. A flow path that leaves
    the scope goes whole: a cut chain would claim a call order that is not there.
    ``homonyms`` is narrowed in place; ``split`` stays whole for the grade (see
    :func:`_split_in_scope` for what the reply names).
    """
    if not scope:
        return hits, flow_paths
    homonyms["union"] = {
        name: kept
        for name, defs in (homonyms.get("union") or {}).items()
        if (kept := [d for d in defs if in_scope(d.get("file_path") or "", scope)])
    }
    # A value reply lists each defining file's assignment: only the scope's.
    homonyms["split_at"] = {
        name: {path: line for path, line in at.items() if in_scope(path, scope)}
        for name, at in (homonyms.get("split_at") or {}).items()
    }
    if homonyms.get("unindexed_lines"):
        homonyms["unindexed_lines"] = [
            r for r in homonyms["unindexed_lines"] if in_scope(r["path"], scope)
        ]
    return (
        drop_out_of_scope(hits, scope),
        [p for p in flow_paths if all(in_scope(f, scope) for f in p)],
    )


async def _files_named_by_caller(
    ctx, repo_id, identifiers: tuple[str, ...], exclude_spec, scope: str | None
) -> list[str]:
    """:func:`caller_named_files`; none without names or when the lookup fails."""
    if not identifiers:
        return []
    try:
        async with get_session(ctx.session_factory) as session:
            return await caller_named_files(
                session, repo_id, identifiers, exclude_spec, scope=scope
            )
    except Exception:
        _log.warning("get_answer: looking up the passed names failed", exc_info=True)
        return []


def _hydration_views(hits: list[dict]) -> list[list[dict]]:
    """The question's own rows, which the grade reads. Only the top file rows
    are enriched, so the served ones join when a placed row is among those."""
    enriched = _enrich_paths(hits)
    shown = any(h.get("target_path") in enriched for h in placed_hits(hits))
    return [question_hits(hits), hits] if shown else [question_hits(hits)]


@timed_stage("retrieve")
async def _run_retrieval_pipeline(
    question: str, ctx, *, scope: str | None, exclude_spec, repo_id, identifiers=()
) -> _Retrieved:
    """Run every retrieval, ranking and enrichment stage, in order.

    Everything here is about FINDING the material; nothing decides the answer.
    Each expansion stage is best-effort and suppressed on its own, so one slow
    or broken backend costs its contribution and never the call.
    """
    # Live git greps: run beside retrieval rather than after it.
    documents = asyncio.create_task(
        find_documents(question, _repo_root(ctx), ctx, scope=scope, exclude_spec=exclude_spec)
    )
    pinned = asyncio.create_task(
        _files_named_by_caller(ctx, repo_id, identifiers, exclude_spec, scope)
    )
    # Passed only when given, so a call without them retrieves as it always did.
    named = {"identifiers": identifiers} if identifiers else {}
    hits = await _hydrate_hits(await _hybrid_retrieve(question, ctx, **named), ctx, scope=scope)
    if scope and not hits:
        # The repository's best rows held nothing under the scope: search inside
        # it. Only then, so a scope the first pass already served keeps the
        # ranks (and grades) it had.
        scoped = await _hybrid_retrieve(question, ctx, scope=scope, **named)
        hits = await _hydrate_hits(scoped, ctx, scope=scope)

    # Drop excluded files right after hydration (which attaches target_path) so
    # they never enter ranking, citations, or fallback_targets.
    hits = filter_dicts_by_key(hits, "target_path", exclude_spec)
    _stamp_hybrid_rank(hits)

    # A speed question's `GET /path` names a route: the measured row answers it.
    question_ids = _extract_question_identifiers(question) - route_verbs(question)
    # "the main function of agentd": a plain word typed as code by its noun,
    # kept only when the question's words pin it to one file.
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            question_ids |= await role_named_symbols(session, repo_id, question, question_ids)

    # Coverage re-rank before any graph-aware bias so conjunctive matches survive.
    hits = _rerank_by_coverage(hits, question)
    _apply_domain_penalty(hits, question)
    with contextlib.suppress(Exception):
        await _intersection_boost(question, hits, ctx)
    # Damped and normalised within the candidate set: a tie-breaker only.
    with contextlib.suppress(Exception):
        await _apply_pagerank_bias(hits, ctx, repo_id)
    # 1-hop walk fills the slots search left empty with neighbours of the top hits.
    with contextlib.suppress(Exception):
        hits = await _expand_via_graph(hits, ctx, repo_id, exclude_spec)
    # Graph expansion can pull excluded neighbors back in; re-filter before the cap.
    hits = filter_dicts_by_key(hits, "target_path", exclude_spec)
    # Symbol anchoring: force a question-named symbol's defining file in as a
    # dominant hit, since fuzzy retrieval misses deep-path definitions.
    homonyms: dict = {"union": {}, "qualified_miss": []}
    if question_ids:
        with contextlib.suppress(Exception):
            _anchor_root = _repo_root(ctx)
            async with get_session(ctx.session_factory) as session:
                hits, homonyms = await _anchor_symbol_hits(
                    session,
                    repo_id,
                    question_ids,
                    hits,
                    repo_root=_anchor_root,
                    session_factory=ctx.session_factory,
                    question=question,
                    scope=scope,
                    flags=await graph_file_tests(session, repo_id),
                )
    # Concept anchoring: a why/value question pinning a number to a behaviour
    # anchors the file whose source comment justifies that number.
    if _is_why_question(question) or _is_value_question(question):
        with contextlib.suppress(Exception):
            hits = await _concept_anchor_hits(getattr(ctx, "path", None), question, hits)
    # Value anchoring: a value set inside a function body (``timeout=5.0``)
    # anchors the function holding it.
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            hits = await value_line_anchor_hits(
                ctx, session, repo_id, question, question_ids, hits, exclude_spec
            )
    # Flow-path expansion: when the question anchors 2+ endpoints, inject the
    # files on the path between them, reaching a far endpoint 1-hop expansion
    # cannot. This and the stages below run before the cap so an injected file
    # can take a top-5 slot.
    flow_paths: list[list[str]] = []
    # A sequence question ("what happens when ...") is answered by the call
    # order of the entry it names; when that resolves, it is the flow served.
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            hits, flow_paths = await _expand_via_entry_trace(
                session, repo_id, hits, question, exclude_spec
            )
    traced = bool(flow_paths)
    if not traced:
        with contextlib.suppress(Exception):
            async with get_session(ctx.session_factory) as session:
                hits, flow_paths = await _expand_via_flow_path(
                    session, repo_id, hits, question, question_ids, exclude_spec
                )
    # Neighborhood re-rank: for flow questions whose target file is never named,
    # re-rank the 1-2 hop neighborhood of the top hits. No-op on other shapes.
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            hits = await _expand_via_neighbor_rerank(
                session, repo_id, hits, question, ctx, exclude_spec
            )
    # Parent-concept surfacing: a subsystem-shaped question leads with the
    # rollup page for the subsystem. No-op on other shapes, and skipped once a
    # call trace answers the question: its entry file must keep the lead.
    if not traced:
        with contextlib.suppress(Exception):
            hits = await _expand_via_parent_page(hits, question, ctx, repo_id)
    # Demote noise (decisions on non-why, test/generated/vendored files the
    # question does not ask for, files in another language than the question's)
    # below real pages. Non-dropping; after anchoring, which never injects noise
    # and whose files say which language the question is about.
    origins: dict[str, str] = {}
    languages: dict[str, str] = {}
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            origins = await load_row_origins(session, repo_id, hits)
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            languages = await load_row_languages(session, repo_id, hits)
    hits = _demote_noise_hits(
        hits,
        question,
        is_why=_is_why_question(question),
        origins=origins,
        languages=languages,
    )
    # Files on a pasted stack trace lead; files defining a named identifier
    # join just below the top three. No-op when the question has neither.
    try:
        issue = await issue_files(ctx, question)
        trace_files = set(issue.traced)
        asked = {*issue.traced, *issue.named}
    except Exception:
        trace_files, asked = set(), set()
        _log.warning("get_answer: issue file lookup failed", exc_info=True)
    else:

        def _in_scope(paths: list[str]) -> list[str]:
            return [p for p in paths if in_scope(p, scope)]

        if traced := _in_scope(issue.traced):
            hits = lead_with_files(hits, traced)
        if named := _in_scope(issue.named):
            hits = place_named_files(hits, named)
        elif not traced:
            # Words spelling a symbol name ("bus factor" -> ``_bus_factor``)
            # place its defining files the same way.
            with contextlib.suppress(Exception):
                async with get_session(ctx.session_factory) as session:
                    concept = await concept_defining_files(session, repo_id, question, exclude_spec)
                if concept := _in_scope(concept):
                    hits = place_named_files(hits, concept)
    # Documents a question word names join the same way; no page carries them.
    docs = await documents
    hits = place_documents(hits, docs.hits)
    # A path the question writes out places its file last, so nothing above
    # pushes it past the cut. A trace has ordered its own files, and a bare
    # "setup.py" does not mean a fixture's.
    with contextlib.suppress(Exception):
        async with get_session(ctx.session_factory) as session:
            written = await files_written_in(session, repo_id, question, exclude_spec)
            written_origins = await file_origins(session, repo_id, written)
        demoted = demoted_origins(question)
        typed = [t.lower() for t in written_paths(question)]
        with_folder = tuple(f"/{t}" for t in typed if "/" in t)
        written = [
            p
            for p in written
            if in_scope(p, scope)
            and p not in trace_files
            and (
                p.lower() in typed
                or p.lower().endswith(with_folder)
                or not is_demoted_path(p, demoted, written_origins)
            )
        ]
        if written:
            hits = place_named_files(hits, written)
            asked.update(written)
    hits = drop_ruled_out_files(hits, question)
    # A compound question gets each later clause's best file into the top five.
    with contextlib.suppress(Exception):
        hits = await cover_clauses(question, hits, ctx, scope=scope, exclude_spec=exclude_spec)
    hits, flow_paths = _keep_in_scope(hits, homonyms, flow_paths, scope)
    hits = _spread_document_sections(hits)
    own_pool = hits
    if named_files := await pinned:
        hits = drop_ruled_out_files(place_caller_files(hits, named_files, asked), question)
    # The pre-cap ranking feeds ``candidates``: files below the synthesis cut
    # are still the best answer to "where do I look next".
    resolved_pool = list(hits)
    hits = hits[:_SERVED_HITS]

    # Question-aware symbol hydration: matching symbols get a body excerpt.
    if hits:
        with contextlib.suppress(Exception):
            async with get_session(ctx.session_factory) as session:
                for view in _hydration_views(hits):
                    await _hydrate_symbols_for_hits(
                        session, repo_id, view, ctx, question_ids=question_ids, question=question
                    )
                # Against `resolved_pool`: the point is the files below the cap.
                # A missing `_defines` costs a `defines` key, never an answer.
                await _hydrate_candidate_defines(
                    session, repo_id, resolved_pool, question_ids=question_ids, question=question
                )
    return _Retrieved(
        hits, resolved_pool, question_ids, homonyms, flow_paths, docs.other_repo_lines, scope, own_pool
    )


@dataclass(frozen=True)
class _Ask:
    """One ``get_answer`` call once its repository is resolved."""

    question: str
    ctx: Any
    repository: Any
    repo_id: str
    exclude_spec: Any
    t0: float


class _StageClock:
    """Wall time per ``get_answer`` stage, logged once per call.

    A slow answer then says where its time went (lookup, retrieval, the work
    before synthesis, synthesis, grading) instead of one total.
    """

    def __init__(self, started: float) -> None:
        self._last = started
        self._ms: dict[str, float] = {}

    def mark(self, stage: str) -> None:
        now = time.perf_counter()
        self._ms[stage] = self._ms.get(stage, 0.0) + (now - self._last) * 1000
        self._last = now

    def log(self, outcome: str, stage: str) -> None:
        self.mark(stage)
        _log.info(
            "get_answer stages (%s): %s total=%.0fms",
            outcome,
            " ".join(f"{name}={ms:.0f}ms" for name, ms in self._ms.items()),
            sum(self._ms.values()),
        )


def _kept_keyless_reply(ask: _Ask, qhash: str) -> dict | None:
    """The reply kept for this keyless question, unless a model can answer it now."""
    served = serve_keyless_reply(
        repository=ask.repository,
        repo_id=ask.repo_id,
        qhash=qhash,
        exclude_spec=ask.exclude_spec,
        t0=ask.t0,
    )
    if served is not None and _resolve_provider_for_answer(getattr(ask.ctx, "path", None)):
        return None
    return served


#: Prefetches still running after their answer returned (the attach waits only
#: for the queries it needs), held so the event loop does not drop them.
_PREFETCHES: set[asyncio.Task] = set()


def _prefetch_episodes(ask: _Ask, hits: list[dict], fallback_targets: list[str]) -> CallVerdicts:
    """Start checking the episodes scoped to the ranked files; the attach after
    synthesis reads the returned memo."""
    verdicts = CallVerdicts()
    task = asyncio.ensure_future(
        prefetch_verdicts(
            question=ask.question,
            paths=[*fallback_targets, *(h["target_path"] for h in hits if h.get("target_path"))],
            repo_path=getattr(ask.ctx, "path", None),
            repo_name=getattr(ask.repository, "name", None),
            verdicts=verdicts,
        )
    )
    _PREFETCHES.add(task)
    task.add_done_callback(_PREFETCHES.discard)
    return verdicts


def _empty_question_payload(t0: float) -> dict:
    from repowise.server.mcp_server._savings.interaction import error_reply

    return error_reply(
        "invalid_args",
        {
            "answer": "",
            "citations": [],
            "confidence": "low",
            "fallback_targets": [],
            "retrieval": [],
            "error": "question is required",
            "_meta": _build_meta(timing_ms=(time.perf_counter() - t0) * 1000),
        },
    )


async def _data_shape_answer(ask: _Ask, scoped: ScopeResolution) -> dict | None:
    """The data-shape reply, mined from live source, or ``None`` when not grounded.

    Runs before cache and retrieval: retrieval scatters across every consumer
    of the blob. Mines only inside the scope; a scope holding no indexed file
    mines nothing and the scope-miss reply answers.
    """
    question, ctx, repository, t0 = ask.question, ask.ctx, ask.repository, ask.t0
    if scoped.missing and scoped.scope is None:
        return None
    ds_ids = _extract_question_identifiers(question)
    if not _is_data_shape_question(question, ds_ids):
        return None
    grounded = await asyncio.to_thread(
        mine_data_shape, getattr(ctx, "path", None), ds_ids, scoped.scope
    )
    if grounded is None:
        return None
    return build_data_shape_payload(grounded, t0, repository)


async def _origin_answer(ask: _Ask, scope: str | None) -> dict | None:
    """The origin reply for "which change introduced X", or ``None``."""
    try:
        return await origin_reply(ask, scope)
    except Exception:
        _log.warning("get_answer: origin lookup failed", exc_info=True)
        return None


async def _graph_callers(ask: _Ask, retrieved: _Retrieved):
    """The graph's callers as evidence for a caller question; no query otherwise."""
    if not may_ask_for_callers(ask.question, retrieved.question_ids):
        return NO_EVIDENCE
    try:
        async with get_session(ask.ctx.session_factory) as session:
            return await caller_evidence(
                session,
                ask.repo_id,
                ask.question,
                retrieved.question_ids,
                retrieved.hits,
                ask.exclude_spec,
                repo_root=_repo_root(ask.ctx),
            )
    except Exception:
        _log.warning("get_answer: graph caller lookup failed", exc_info=True)
        return NO_EVIDENCE


async def _covering_tests(ask: _Ask, question_ids: set[str]) -> str | None:
    """What the test map says for a question asking which tests cover a symbol."""
    if not asks_for_tests(ask.question, question_ids):
        return None
    try:
        async with get_session(ask.ctx.session_factory) as session:
            return await covering_tests(
                session, ask.repo_id, ask.question, question_ids, ask.exclude_spec
            )
    except Exception:
        _log.warning("get_answer: test map lookup failed", exc_info=True)
        return None


def _agreement(hits: list[dict]) -> bool:
    """Symbol-agreement dominance, read from the leg status rather than the capped hits."""
    if not _agreement_confidence_enabled():
        return False
    return _agreement_dominant(
        hits,
        vector_leg_keyless=(
            _symbol_agreement_enabled() and _retrieval_legs().get("vector") == "keyless"
        ),
    )


async def _pre_synthesis_reply(
    ask: _Ask, retrieved: _Retrieved, agreement_dominant: bool, graph_callers, neighbors
) -> dict | None:
    """The qualified-miss, answer-by-union or no-hits reply, before any page is read."""
    hits = retrieved.hits
    missed = retrieved.homonyms.get("qualified_miss")
    if missed:
        # ``Parent.leaf`` found only under OTHER parents: not-found, never a
        # confidently-wrong answer from a same-named symbol elsewhere.
        return _no_answer_payload(
            f"No indexed definition matches the qualified name(s) {missed}. "
            "The base name is defined elsewhere, but not under the "
            "class/module you named, so this is not returning a same-named "
            "symbol from another file, to avoid a confidently-wrong answer. "
            'Re-check the qualifier, or call search_codebase mode="symbol" '
            "on the base name to see every definition. The files retrieval "
            "ranked for this question are in candidate_files.",
            repository=ask.repository,
            t0=ask.t0,
        )
    union_payload = _union_answer_payload(
        ask.question,
        retrieved.question_ids,
        retrieved.homonyms,
        ask.ctx,
        ask.repository,
        ask.t0,
        _retrieval_quality(hits, agreement_dominant, ask.question),
        question_hits(hits),
    )
    if union_payload is not None:
        return await neighbors(attach_graph_callers(union_payload, graph_callers))
    # Another workspace repo's documents can answer what this repo's code does
    # not (a ticket asked about by its key): synthesis reads their lines.
    if not hits and not retrieved.other_repo_lines:
        # Same length as the unscoped line for a typical scope: names what was
        # searched, and that widening the scope is the first thing to try.
        lead = (
            f"No wiki hits under {scope_label(retrieved.scope)} for this question. "
            "Widen the scope or rephrase. "
            if retrieved.scope
            else "No wiki hits for this question. Rephrase around the code concept. "
        )
        return _no_answer_payload(
            lead + _NO_HITS_RECOVERY_HINT,
            repository=ask.repository,
            t0=ask.t0,
        )
    return None


async def _named_fix_history(ask: _Ask, hits: list[dict]) -> list[dict]:
    """The fix record of each file the question asks why it breaks or keeps
    changing; ``[]`` for every other question.

    Its prompt line rides on that file's hit (the top hit when retrieval missed
    the file), so synthesis reads it and the grade counts its numbers as shown.
    """
    if not asks_fix_history(ask.question):
        return []
    try:
        async with get_session(ask.ctx.session_factory) as session:
            history = await named_file_fix_history(
                session, ask.repo_id, ask.question, ask.exclude_spec
            )
    except Exception:
        _log.warning("get_answer: fix history lookup failed", exc_info=True)
        return []
    by_path = {h.get("target_path"): h for h in hits}
    for row, line in zip(history, fix_history_lines(history), strict=True):
        hit = by_path.get(row["path"]) or (hits[0] if hits else None)
        if hit is not None:
            hit.setdefault("_fix_history", []).append(line)
    return history


_MAX_SECTIONS_IN_TOP = 2


def _spread_document_sections(hits: list[dict], top: int = 5) -> list[dict]:
    """Keep one long document from filling the evidence cut.

    A document is many section rows, so a question that matches one manual
    can rank five of its sections first. Within the top *top*, a file keeps
    its best section and sections take at most two slots; the rest move below
    the cut in order, where ``candidates`` still sees them.
    """
    head: list[dict] = []
    deferred: list[dict] = []
    seen: set[str] = set()
    for hit in hits:
        if len(head) < top and hit.get("page_type") == "document_section":
            path = hit.get("target_path") or ""
            taken = sum(h.get("page_type") == "document_section" for h in head)
            if path in seen or taken >= _MAX_SECTIONS_IN_TOP:
                deferred.append(hit)
                continue
            seen.add(path)
        (head if len(head) < top else deferred).append(hit)
    return head + deferred


def _fallback_targets(hits: list[dict]) -> list[str]:
    """Readable paths of the top hits, for the agent to verify.

    A symbol row's target (``path::Name``) is reduced to its file: Read cannot
    open the ``::`` form, and two rows of one file name it once.
    """
    # A section's target is its file already: Read cannot open ``path#section``.
    paths = (str(h.get("target_path") or "").split("::", 1)[0] for h in hits)
    return list(dict.fromkeys(p for p in paths if p and _is_readable_path(p)))


async def _attach_excerpts(hits: list[dict], ctx) -> None:
    """Page content for the top hits, before anything branches on retrieval quality.

    Gating it on dominance starves the confident answers of prose; the cost is
    one indexed SELECT over at most five rows.
    """
    missing = await _attach_page_excerpts(hits, ctx)
    if missing:
        _log.warning(
            "get_answer: %d of %d top hits have no page content; those hits "
            "reach synthesis as a one-line summary only",
            missing,
            min(len(hits), _PAGE_EXCERPT_HITS),
        )


async def _gated_reply(
    ask: _Ask,
    retrieved: _Retrieved,
    dominance,
    fallback_targets: list[str],
    graph_callers,
    neighbors,
) -> dict | None:
    """The abstain reply without dominance, or the verbatim value for a value question.

    Under always-synthesize, dominance only feeds the grade and the ratings. A
    value-shaped question with a question-matched constant in the top hits is
    answered by that assignment line, read live by the hydrator.
    """
    hits = retrieved.hits
    if not _always_synthesize() and dominance is None:
        abstain = await build_abstain_payload(
            question=ask.question,
            ctx=ask.ctx,
            hits=hits,
            fallback_targets=fallback_targets,
            repository=ask.repository,
            t0=ask.t0,
        )
        return await neighbors(attach_graph_callers(abstain, graph_callers))
    # No second gate on question shape: relational failures already show as low
    # dominance, and a shape gate over-fires on dominant relational questions.
    if _is_value_question(ask.question) and retrieved.question_ids:
        extraction = _extract_value_answer(
            question_hits(hits), retrieved.question_ids, ask.question
        )
        if extraction is not None:
            return build_value_payload(
                extraction=extraction,
                hits=hits,
                fallback_targets=fallback_targets,
                repository=ask.repository,
                t0=ask.t0,
                split_at=(retrieved.homonyms.get("split_at") or {}).get(extraction["name"]),
                repo_root=_repo_root(ask.ctx),
            )
    return None


async def _user_prompt(
    ask: _Ask,
    hits: list[dict],
    graph_callers,
    other_repo_lines: list[dict],
    tests: str | None = None,
    *,
    related: bool = True,
) -> str:
    """The synthesis prompt; decisions (why questions) and prelude drop out when empty.

    *related* also shows the definitions that share words with the question.
    """
    # Prompt-only material, so it is fetched here and not in retrieval: a
    # keyless reply never pays for it.
    try:
        async with get_session(ask.ctx.session_factory) as session:
            await attach_grounding_bodies(
                session, ask.repo_id, hits, ask.ctx, ask.question, related=related
            )
    except Exception:
        _log.warning("get_answer: grounding body lookup failed", exc_info=True)
    top_paths = [h["target_path"] for h in hits if h.get("target_path")]
    decisions: list[dict] = []
    if _is_why_question(ask.question):
        with contextlib.suppress(Exception):
            decisions = await _fetch_relevant_decisions(
                ask.ctx,
                ask.repo_id,
                top_paths,
                question=ask.question,
                exclude_spec=ask.exclude_spec,
            )
    prelude = ""
    with contextlib.suppress(Exception):
        prelude = await _build_structured_prelude(hits, decisions, ask.ctx, ask.repo_id)
    blocks = (
        prelude,
        _prompt_block("Callers from the call graph", caller_lines(graph_callers.rows)),
        _prompt_block("Tests from the stored test map", [tests] if tests else []),
        _prompt_block(
            "Bug-fix history from the index",
            [line for h in hits for line in h.get("_fix_history") or ()],
        ),
        _prompt_block(
            "Lines from documents in other repositories of this workspace",
            [f"{r['repo']}: {r['path']}:{r['line']}: {r['text']}" for r in other_repo_lines],
        ),
    )
    return _USER_TEMPLATE.format(
        question=ask.question.strip(),
        n=len(hits),
        context=_build_context_block_v2(
            hits, prelude="\n\n".join(b for b in blocks if b), decisions=decisions
        ),
    )


def _prompt_block(title: str, lines: list[str]) -> str:
    """A titled bullet block for the prelude, or ``""`` with no lines."""
    return f"{title}:\n" + "\n".join(f"- {line}" for line in lines) if lines else ""


class _Graded(NamedTuple):
    """A synthesized answer read against one list of hits."""

    grade: _Grade
    cited: AnswerFiles
    symbol_bodies: list[dict]
    served_named_body: bool
    # What the top hit leaves out of the question, among the question's own hits.
    uncovered: list[str]
    # Said when the label was lowered to the one the answer gets without names.
    cap_note: str = ""


_LABEL_RANK = {"low": 0, "medium": 1, "high": 2}


def _grade_synthesized(
    ask: _Ask,
    retrieved: _Retrieved,
    answer_text: str,
    fallback_targets: list[str],
    dominance,
    stop_reason: str | None = None,
) -> _Graded:
    """Grade *answer_text* on the hits served, never above its grade without names.

    The model writes from the hits served, so their grade says what the answer
    states without support. A file the caller's names placed must not lift the
    label, though: the same answer is graded again on what the question alone
    retrieved, exactly as if no name had been passed, and only a lower label is
    taken from there. Its findings are about hits the model did not write from.
    """
    grade_on = functools.partial(
        _grade_on, ask, retrieved, answer_text, dominance=dominance, stop_reason=stop_reason
    )
    served = grade_on(retrieved.hits, retrieved.resolved_pool, fallback_targets)
    own_pool = retrieved.own_pool
    # The whole ranking, not the rows served: a file placed below them still
    # takes part in what a file name in the answer resolves to.
    if own_pool is None or own_pool == retrieved.resolved_pool:
        return served
    own = own_pool[:_SERVED_HITS]
    alone = grade_on(own, own_pool, _fallback_targets(own))
    # "Not found in this repository" needs both to say so: a placed file can have
    # pushed out the row that holds the question's word.
    off_topic = served.grade.off_topic if alone.grade.off_topic else ()
    served = served._replace(
        uncovered=alone.uncovered, grade=served.grade._replace(off_topic=off_topic)
    )
    label = alone.grade.confidence
    if _LABEL_RANK[label] >= _LABEL_RANK[served.grade.confidence]:
        return served
    return served._replace(
        grade=served.grade._replace(
            confidence=label, high_reason=None, grade_reason="caller_names"
        ),
        cap_note=(
            f"{label.capitalize()} confidence: a file was added for a name in `identifiers`, "
            "and what the question itself found supports this answer less. Check the cited files."
        ),
    )


def _grade_on(
    ask: _Ask,
    retrieved: _Retrieved,
    answer_text: str,
    hits: list[dict],
    pool: list[dict],
    fallback_targets: list[str],
    *,
    dominance,
    stop_reason: str | None,
) -> _Graded:
    cited = answer_files(answer_text, hits, pool, fallback_targets, _repo_root(ask.ctx))
    # ``served_named_body``: the question-named symbol's live body is inlined and
    # carries what was asked, so the response is content-grounded even when
    # synthesis hedges.
    symbol_bodies, served_named_body = _build_symbol_bodies(
        _gather_body_candidates(hits, answer_text),
        _repo_root(ask.ctx),
        question=ask.question,
        hits=hits,
    )
    # One coverage measurement for the grade and the retrieval rating.
    uncovered = uncovered_terms(ask.question, hits)
    grade = _grade_answer(
        question=ask.question,
        question_ids=retrieved.question_ids,
        answer_text=answer_text,
        hits=hits,
        citations=cited.citations,
        symbol_bodies=symbol_bodies,
        served_named_body=served_named_body,
        dominance=dominance,
        uncovered=uncovered,
        lead_off_top=cited.drops_top_hit(hits, answer_text),
        unindexed_names=retrieved.homonyms.get("unindexed", ()),
        absent_names=retrieved.homonyms.get("absent", ()),
        split_names=retrieved.homonyms.get("split"),
        stop_reason=stop_reason,
    )
    return _Graded(grade, cited, symbol_bodies, served_named_body, uncovered)


async def _graded_payload(
    ask: _Ask,
    retrieved: _Retrieved,
    answer_text: str,
    fallback_targets: list[str],
    agreement_dominant: bool,
    dominance,
    stop_reason: str | None = None,
) -> tuple[dict, _Grade, list[str]]:
    """Grade the synthesized answer and build its payload: ``(payload, grade, citations)``."""
    hits = retrieved.hits
    grade, cited, symbol_bodies, served_named_body, uncovered, cap_note = _grade_synthesized(
        ask, retrieved, answer_text, fallback_targets, dominance, stop_reason
    )
    citations = cited.citations
    quotes = [q for q in build_quotes(hits, answer_text) if q["path"] not in cited.ruled_out]
    if retrieved.scope and grade.split_names:
        grade = grade._replace(split_names=_split_in_scope(grade.split_names, retrieved.scope))
    note_grade_reason(grade.grade_reason)
    if grade.off_topic:
        return _off_topic_payload(ask, grade.off_topic), grade, []
    payload = await build_synthesized_payload(
        question=ask.question,
        answer_text=answer_text,
        citations=citations,
        grade=grade,
        retrieval_quality=_retrieval_quality(hits, agreement_dominant, ask.question, uncovered),
        hits=hits,
        fallback_targets=fallback_targets,
        symbol_bodies=symbol_bodies,
        served_named_body=served_named_body,
        quotes=quotes,
        dominant=dominance is not None,
        ctx=ask.ctx,
        repository=ask.repository,
        exclude_spec=ask.exclude_spec,
    )
    if cap_note:
        # First, since a finding on the served hits can name the label it held.
        served_note = payload.get("note")
        payload["note"] = (
            f"{cap_note} Judged on every file shown: {served_note}" if served_note else cap_note
        )
    return payload, grade, citations


def _off_topic_payload(ask: _Ask, words: tuple[str, ...]) -> dict:
    """The reply when the question asks about what the repository does not hold.

    No answer, citations or files to read: whatever synthesis wrote came from
    outside the evidence, and the files retrieved are only where a stray word
    landed.
    """
    asked = ", ".join(f"'{w}'" for w in words[:3])
    payload = _no_answer_payload("", repository=ask.repository, t0=ask.t0)
    # The verdict is the answer: the reply has nothing else to say.
    del payload["note"]
    payload["answer"] = (
        f"Not found in this repository: nothing indexed mentions {asked}, and the "
        "synthesized reply drew on none of what was retrieved, so it is not served. "
        "Ask about code, a file or a behaviour this repository has."
    )
    return payload


async def _resolve_scope(ask: _Ask, scope: str | None) -> ScopeResolution:
    """*scope* as :func:`resolve_scope` reads it; as written when the index
    cannot be read, so a scope check never fails the answer."""
    if _normalize_scope(scope) is None:
        return ScopeResolution(None, [], [])
    try:
        async with get_session(ask.ctx.session_factory) as session:
            return await resolve_scope(session, ask.repo_id, scope, _repo_root(ask.ctx))
    except Exception:
        _log.debug("get_answer scope check failed; scope kept as written", exc_info=True)
        return ScopeResolution(_normalize_scope(scope), [], [])


def _scope_miss_payload(ask: _Ask, scoped: ScopeResolution) -> dict:
    """The reply when no prefix of the scope holds an indexed file: nothing was
    searched, and the nearest existing directories are what to retry with."""
    payload = _no_answer_payload(
        scope_miss_note(scoped), repository=ask.repository, t0=ask.t0
    )
    if scoped.nearest:
        payload["scope_suggestions"] = scoped.nearest
    return payload


def _with_scope_note(payload: dict, scoped: ScopeResolution) -> dict:
    """Name the scope prefixes the index lacks, which this reply did not search.

    Set per call, never inherited: a cached reply may carry another call's note.
    """
    payload.pop("scope_note", None)
    if note := scope_gap_note(scoped):
        payload["scope_note"] = note
    return payload


def _with_scan_gaps(payload: dict, homonyms: dict) -> dict:
    """Add the lines a live scan found in files the index left out, and the
    files it never read; neither key appears when there is nothing to say."""
    for key in ("unindexed_lines", "not_searched"):
        if homonyms.get(key):
            payload[key] = homonyms[key]
    return payload


async def _cache_and_stamp(
    payload: dict,
    ask: _Ask,
    *,
    write_cache: bool,
    qhash: str,
    provider,
    confidence: str,
    targets: list[str],
    cut_off: bool = False,
    episode_verdicts: CallVerdicts | None = None,
) -> None:
    """Write the cache row, then stamp ``_meta`` and the episode on the live reply.

    Only the trust-relevant retrieval state is cached; the cache read rebuilds
    timing and freshness. The episode is attached after the write, so it never
    reaches the cache row. A cut-off answer is not cached, so asking again
    synthesizes afresh.
    """
    legs = _retrieval_legs()
    degraded = _degraded_legs(legs)
    if degraded:
        payload["_retrieval_degraded"] = degraded
    # A reply whose leg timed out should not stick in the answer cache once the
    # late build finishes and is sealed for subsequent calls.
    timed_out = any(status == "timeout" for status in legs.values())
    if write_cache and not cut_off and not timed_out:
        await _write_answer_cache(
            payload,
            ctx=ask.ctx,
            question=ask.question,
            repository=ask.repository,
            repo_id=ask.repo_id,
            qhash=qhash,
            legacy_qhash=_hash_question(ask.question),
            provider=provider,
        )
    payload.pop("_retrieval_degraded", None)
    payload["_meta"] = _build_meta(
        timing_ms=(time.perf_counter() - ask.t0) * 1000,
        hint=_answer_hint(confidence),
        repository=ask.repository,
        targets=targets,
    )
    # Legs are best-effort, so a lexical-only answer would otherwise look whole.
    if degraded:
        payload["_meta"]["retrieval_degraded"] = degraded
    await _attach_episode(
        payload,
        question=ask.question,
        repo_path=getattr(ask.ctx, "path", None),
        repo_name=getattr(ask.repository, "name", None),
        verdicts=episode_verdicts,
    )


async def get_answer(
    question: str,
    scope: str | None = None,
    repo: str | None = None,
    include: list[str] | None = None,
    identifiers: tuple[str, ...] = (),
) -> dict:
    """Synthesised answer with citations and a calibrated trust signal.

    The single entry point for questions: "how does X work" / "where is Y" /
    "why is Z". It runs the full hybrid retrieval internally (no prior
    search_codebase call needed) and answers in one round-trip.
    confidence=high is content-grounded (value + citation-source + frame
    gates): cite it directly, no verification Read needed. A "why" answer
    whose named mechanism is absent from the retrieved source is downgraded
    to medium (the rationale may be conflated). Low confidence returns
    best_guesses with one-line justifications instead of an empty answer.
    confidence is the one trust signal: it also asks whether the top hit
    covers what was asked. retrieval_quality, the rating of the retrieval
    alone, is served only under ``include=["diagnostics"]``.
    When the answer names a function/method/class, ``symbol_bodies`` carries
    its full live body — read that instead of a follow-up get_symbol.
    ``episodes``, when present, is a dated fact recorded about this checkout
    that bears on the question — evidence beside the answer, not a correction
    of it. Weigh it against the answer; ``still_true`` says how current it is.

    Responses fit 24,000 serialized chars. Pass ``include=["evidence"]`` for
    the deduplicated expanded evidence projection (32,000 chars). Reductions
    carry counts and a recovery: repeat the call with that include. A keyless
    reply has one shape and lists ``evidence`` under ``ignored_arguments``.

    Args:
        question: developer question.
        scope: optional path-prefix filter (e.g. "src/pkg/"); several
            prefixes separated by commas or spaces search their union.
        repo: usually omitted.
        include: optional ``["evidence"]`` expanded projection;
            ``["diagnostics"]`` adds ``retrieval_quality``.
        identifiers: names the caller believes are involved, already cleaned
            by :func:`clean_identifiers`; ranked as a retrieval leg of their
            own, never added to the question.
    """
    if repo == "all":
        return _unsupported_repo_all("get_answer")

    t0 = time.perf_counter()
    clock = _StageClock(t0)
    ctx = await _resolve_repo_context(repo)
    exclude_spec = _get_exclude_spec(ctx.path)
    if not question or not question.strip():
        return _empty_question_payload(t0)

    async with get_session(ctx.session_factory) as session:
        repository = await _get_repo(session)
        repo_id = repository.id
    ask = _Ask(question, ctx, repository, repo_id, exclude_spec, t0)

    # Normalize once, then use the same value for the data-shape miner,
    # retrieval and cache identity. The versioned identity deliberately misses
    # legacy question-only rows. Several prefixes are one union; a prefix the
    # index lacks is said, not silently searched.
    scoped = await _resolve_scope(ask, scope)
    shaped = await _data_shape_answer(ask, scoped)
    if shaped is not None:
        return _with_scope_note(shaped, scoped)
    # Before cache and retrieval: retrieval answers "which PR added X" with
    # X's definition, and an origin reply costs one git log, not a synthesis.
    origin = await _origin_answer(ask, scope)
    if origin is not None:
        return origin

    if scoped.missing and scoped.scope is None:
        return _scope_miss_payload(ask, scoped)
    normalized_scope = scoped.scope
    qhash = _hash_answer_identity(question, normalized_scope, identifiers)
    cache_disabled = _cache_disabled()
    if not cache_disabled:
        served = await _serve_cached_answer(
            ctx=ctx,
            question=question,
            repository=repository,
            repo_id=ask.repo_id,
            qhash=qhash,
            exclude_spec=exclude_spec,
            t0=t0,
        )
        if served is None:
            served = _kept_keyless_reply(ask, qhash)
        if served is not None:
            clock.log("cached", "lookup")
            return _with_scope_note(served, scoped)
    clock.mark("lookup")

    # Its stages grep the same question words: one git grep per word.
    with line_read_memo():
        retrieved = await _run_retrieval_pipeline(
            question,
            ctx,
            scope=normalized_scope,
            exclude_spec=exclude_spec,
            repo_id=ask.repo_id,
            identifiers=identifiers,
        )
    clock.mark("retrieve")
    hits = retrieved.hits
    resolved_pool = retrieved.resolved_pool
    fix_history = await _named_fix_history(ask, hits)
    graph_callers = await _graph_callers(ask, retrieved)
    tests = await _covering_tests(ask, retrieved.question_ids)
    # Impact questions the caller lookup left unanswered get the users of the
    # file the answer leads with, once that file is known.
    _neighbors = functools.partial(
        _attach_neighbors,
        wanted=not graph_callers.rows and is_impact_question(question, retrieved.question_ids),
        ctx=ctx,
        repo_id=ask.repo_id,
        hits=hits,
        exclude_spec=exclude_spec,
    )
    # Above the early returns: they rate retrieval too.
    agreement_dominant = _agreement(question_hits(hits))

    def _finish(payload: dict, *, keep: bool = False, candidates: bool = True) -> dict:
        if wants_origin(question):
            # An origin question no symbol could be pinned to: the code-shaped
            # answer stands, and the next step is the history of that code.
            targets = _fallback_targets(hits)
            payload["next_action_hint"] = origin_hint(targets[0] if targets else None)
        _with_scan_gaps(payload, retrieved.homonyms)
        if fix_history:
            payload["fix_history"] = fix_history
        if tests:
            payload["covering_tests"] = tests
        _with_scope_note(payload, scoped)
        if retrieved.other_repo_lines:
            payload["other_repo_lines"] = retrieved.other_repo_lines
        # Kept on the terms of the database cache, which watches only this repo.
        if keep and not cache_disabled and not retrieved.other_repo_lines:
            remember_keyless_reply(
                _with_candidates(dict(payload), resolved_pool),
                repository=repository,
                repo_id=ask.repo_id,
                qhash=qhash,
            )
        # An off-topic reply ranks nothing: the pool is where stray words landed.
        return _with_candidates(payload, resolved_pool if candidates else [])

    # Every return from here on goes through ``_finish`` (or the
    # degraded path, which does) so the ranked pool is never dropped.
    early = await _pre_synthesis_reply(
        ask, retrieved, agreement_dominant, graph_callers, _neighbors
    )
    if early is not None:
        clock.log("early", "prepare")
        return _finish(early)

    fallback_targets = _fallback_targets(hits)
    await _attach_excerpts(question_hits(hits), ctx)
    if placed := placed_hits(hits):
        await _attach_excerpts(placed, ctx)
    # The grade takes the dominance TIER so its note quotes only the measurement made.
    dominance = dominance_reason(question_hits(hits), agreement_dominant=agreement_dominant)
    gated = await _gated_reply(
        ask, retrieved, dominance, fallback_targets, graph_callers, _neighbors
    )
    if gated is not None:
        clock.log("gated", "prepare")
        return _finish(gated)

    # Both ways synthesis can go missing share one payload; they differ only in
    # the reason and the note.
    async def _degrade(reason: str, note: str) -> dict:
        payload = await _degraded_payload(
            reason=reason,
            note=note,
            question=question,
            hits=hits,
            fallback_targets=fallback_targets,
            repository=repository,
            t0=t0,
            ctx=ctx,
            question_ids=retrieved.question_ids,
            exclude_spec=exclude_spec,
            agreement_dominant=agreement_dominant,
            resolved_pool=resolved_pool,
            graph_callers=graph_callers,
            absent_names=retrieved.homonyms.get("absent", ()),
        )
        payload = await _neighbors(payload)
        degraded_legs = _degraded_legs(_retrieval_legs())
        if degraded_legs:
            payload.setdefault("_meta", {})["retrieval_degraded"] = degraded_legs
        clock.log(reason, "degrade")
        # A reply made while a retrieval leg failed is not kept: the next ask
        # may have that leg back.
        return _finish(payload, keep=reason == "no-llm-provider" and not degraded_legs)

    provider = _resolve_provider_for_answer(getattr(ctx, "path", None))
    if provider is None:
        # Retrieval-only mode, logged loudly so nobody has to diff payload
        # shapes to notice synthesis is unplugged.
        _log.warning(
            "get_answer running WITHOUT synthesis: no LLM provider resolvable "
            "(set REPOWISE_PROVIDER + its API key, or any supported API key)."
        )
        return await _degrade(
            "no-llm-provider",
            _NO_SYNTHESIS_NOTE,
        )

    prompt = await _user_prompt(
        ask,
        hits,
        graph_callers,
        retrieved.other_repo_lines,
        tests,
        related=not await asyncio.to_thread(has_small_window, provider),
    )
    # The episode check's git queries run while the model writes.
    episode_verdicts = _prefetch_episodes(ask, hits, fallback_targets)
    clock.mark("prepare")
    # Budgets its own timeout per provider: a remote API needs seconds, a CLI
    # subprocess or local model needs minutes.
    answer_text, failure_note, stop_reason = await synthesize(
        provider,
        _SYSTEM_PROMPT,
        prompt,
        reasoning=_resolve_reasoning_for_answer(getattr(ctx, "path", None)),
        session_factory=getattr(ctx, "session_factory", None),
        repo_id=ask.repo_id,
    )
    clock.mark("synthesize")
    if failure_note is not None:
        return await _degrade("synthesis-failed", failure_note)

    payload, grade, citations = await _graded_payload(
        ask, retrieved, answer_text, fallback_targets, agreement_dominant, dominance, stop_reason
    )
    confidence = grade.confidence
    if grade.off_topic:
        # Nothing retrieved is worth reading for it either.
        fallback_targets = []
    # Prose states no unresolved calls, so its rows make no room for them.
    attach_graph_callers(payload, graph_callers._replace(unresolved=NO_EVIDENCE.unresolved))
    await _neighbors(payload)
    if retrieved.flow_paths:
        payload["flow_path"] = [" -> ".join(p) for p in retrieved.flow_paths[:2]]
    # Navigation, not evidence: it survives the shrinking of ``retrieval``.
    _finish(payload, candidates=not grade.off_topic)
    await _cache_and_stamp(
        payload,
        ask,
        # Another repo's documents change without this repo's commit moving,
        # and the cache only watches this repo's head.
        write_cache=bool(answer_text) and not cache_disabled and not retrieved.other_repo_lines,
        cut_off=answer_cut_off(answer_text, stop_reason),
        qhash=qhash,
        provider=provider,
        confidence=confidence,
        targets=[*citations, *fallback_targets],
        episode_verdicts=episode_verdicts,
    )
    clock.log("synthesized", "grade")
    return payload


# Both definitions are literal ``get_answer``: source-shape tests audit the
# orchestrator's early returns, and CLI adapters check ``cr_code.co_qualname``.
_get_answer_raw = get_answer
_projected_get_answer = projected_answer(_get_answer_raw)


@mcp.tool(
    surface_order=10,
    artifact_type="answer",
    presentation="answer",
    recipes=(
        ToolRecipe(
            "answer_question",
            'get_answer(question="how does X work?")',
            ("get_answer",),
        ),
    ),
)
async def get_answer(
    question: str,
    scope: str | None = None,
    repo: str | None = None,
    include: list[str] | None = None,
    identifiers: list[str] | None = None,
) -> dict:
    """Answer a how, where, or why question in one evidence-grounded call;
    guess likely code names in `identifiers`.

    High confidence may be used directly; medium and low lead with the
    evidence to verify. `candidate_files` ranks files worth opening that
    the citations do not name.

    Args:
        question: One specific question naming the behaviour, input or error; split a multi-part task.
        scope: Repository-relative path prefix; several, comma-separated, search their union.
        repo: Usually omitted.
        include: ["evidence"] expands evidence; ["diagnostics"] adds retrieval_quality.
        identifiers: Always fill in, guesses are fine: up to 12 functions, classes, config keys.
    """
    return await _projected_get_answer(
        question=question,
        scope=scope,
        repo=repo,
        include=include,
        identifiers=identifiers,
    )
