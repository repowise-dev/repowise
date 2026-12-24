"""Assembling what get_answer returns, once the answer itself has been decided.

Every reply shape lives here except the synthesis-less ones (``degraded``): the
serve-time size cuts, the ranked shortlist that travels with every
post-retrieval return, the answer-by-union reply, the legacy abstain reply, the
value fast path, and the graded synthesis reply with the note each gate writes.

The orchestrator decides WHAT the answer is; this module decides how it is
shaped on the wire.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from repowise.server.mcp_server._answer_context import (
    is_mechanism_question as _is_mechanism_question,
)
from repowise.server.mcp_server._answer_context import (
    is_why_question as _is_why_question,
)
from repowise.server.mcp_server._meta import NO_HITS_RECOVERY_HINT as _NO_HITS_RECOVERY_HINT
from repowise.server.mcp_server._meta import answer_hint as _answer_hint
from repowise.server.mcp_server._meta import build_meta as _build_meta
from repowise.server.mcp_server._page_paths import hit_file_path
from repowise.server.mcp_server.tool_answer.confidence import (
    _ASSIGN_RE,
    _Grade,
    _is_enclosing_continuation,
    body_leaves_out,
    hit_stems,
)
from repowise.server.mcp_server.tool_answer.config import (
    _GATED_RETURN_HITS,
    _HIGH_CONFIDENCE_SCORE_FLOOR,
    _LEAN_HIGH_DROP_KEYS,
    _MATCHED_SYMBOL_SOURCE_LINES,
    _UNION_MECHANISM_DEFER_ENV,
    _flag_on,
    _lean_high,
)
from repowise.server.mcp_server.tool_answer.evidence import (
    _drop_already_surfaced,
    _first_resolvable_id,
    _gather_code_rationale,
    _repo_root,
)
from repowise.server.mcp_server.tool_answer.retrieval import (
    _CANDIDATE_LIMIT,
    _candidate_justification,
)
from repowise.server.mcp_server.tool_answer.retrieval import (
    serialize_candidate_file_facts as _serialize_candidate_file_facts,
)
from repowise.server.mcp_server.tool_answer.retrieval import (
    serialize_candidate_files as _serialize_candidate_files,
)
from repowise.server.mcp_server.tool_answer.retrieval import (
    serialize_candidates as _serialize_candidates,
)
from repowise.server.mcp_server.tool_answer.retrieval import (
    serialize_hits as _serialize_hits,
)
from repowise.server.mcp_server.tool_answer.symbols import (
    _read_repo_text,
    build_homonym_union_bodies,
    is_symbol_lookup_question,
    union_defers_to_synthesis,
)
from repowise.server.mcp_server.tool_answer.withheld import withheld_range

# --- Serve-time size cuts ----------------------------------------------------


def _trim_served_payload(payload: dict) -> dict:
    """Every size cut that runs on the way OUT, on both the fresh and cache paths.

    Serve-time so cached rows from older builds are trimmed too, without a
    ``_ANSWER_SCHEMA_VERSION`` bump and its re-synthesis spend. Only cuts that
    REMOVE redundancy belong here; changing what an answer says owes a bump.
    """
    _cap_candidates(payload)
    _drop_duplicated_guess_excerpts(payload)
    return payload


def _cap_candidates(payload: dict) -> dict:
    """Hold ``candidates`` to :data:`_CANDIDATE_LIMIT` rows on the way out."""
    candidates = payload.get("candidates")
    if isinstance(candidates, list) and len(candidates) > _CANDIDATE_LIMIT:
        payload["candidates"] = candidates[:_CANDIDATE_LIMIT]
    return payload


def _drop_duplicated_guess_excerpts(payload: dict) -> dict:
    """Drop ``best_guesses[].excerpt`` where ``retrieval[]`` already carries it.

    Keyed on the duplicate actually being present: ``retrieval`` is often empty
    (high confidence, legacy abstain), and there the guess excerpt is the only
    content, so the drop stays lossless.
    """
    guesses = payload.get("best_guesses")
    if not guesses:
        return payload
    # Substring, not equality: the two blocks cut their slabs independently and
    # the retrieval one is the longer of the two where they differ.
    carried = [r["excerpt"] for r in (payload.get("retrieval") or []) if r.get("excerpt")]
    if not carried:
        return payload
    for guess in guesses:
        excerpt = guess.get("excerpt")
        if excerpt and any(excerpt in c for c in carried):
            del guess["excerpt"]
    return payload


def _apply_lean_high(payload: dict, question: str) -> dict:
    """Strip re-read evidence from a mainline high-confidence answer, in place.

    No-op unless the flag is on and confidence is high. Evidence is kept where
    it IS the answer: grounded fast paths (a ``grounding`` key) and why-questions,
    whose "because X" rests on the code_rationale / quotes this strips.
    """
    if not _lean_high() or payload.get("confidence") != "high" or payload.get("grounding"):
        return payload
    if _is_why_question(question):
        return payload
    for k in _LEAN_HIGH_DROP_KEYS:
        payload.pop(k, None)
    return payload


# --- Shared blocks -----------------------------------------------------------


def _build_best_guesses(hits: list[dict]) -> list[dict]:
    """Decision-shaped candidate list: per-file justification, score, excerpt.

    Lets the agent pick ONE file to verify on an ambiguous retrieval. ``file``
    goes through ``hit_file_path`` and unresolvable hits are skipped, since a
    spotlight or module page's ``target_path`` is not an openable file.

    One row per file: a symbol page resolves to the same file as its file
    page, so a later hit for a file already listed is skipped and the slot
    goes to the next distinct file. This is the same per-file dedupe as
    ``serialize_candidate_file_facts``, with this list's own cap. The loop
    deliberately walks past the first ``_GATED_RETURN_HITS`` hits, so a
    skipped repeat is replaced rather than leaving the list short.
    """
    guesses: list[dict] = []
    seen: set[str] = set()
    for h in hits:
        path = hit_file_path(h)
        if not path or path in seen:
            continue
        seen.add(path)
        guesses.append(
            {
                "file": path,
                "why_relevant": _candidate_justification(h),
                "score": round(h.get("score", 0.0), 3),
                # Absent rather than null: most rows carry no penalty.
                **({"domain_penalty": h["_domain_penalty"]} if h.get("_domain_penalty") else {}),
                **({"excerpt": h["excerpt"]} if h.get("excerpt") else {}),
            }
        )
        if len(guesses) >= _GATED_RETURN_HITS:
            break
    return guesses


def _with_candidates(payload: dict, resolved_pool: list[dict]) -> dict:
    """Attach the ranked shortlist to a payload that is about to be returned.

    Every post-retrieval early return empties ``retrieval``, but the pre-cap
    ranked pool is still free and useful, so a caller whose question tripped a
    special path is not left with less than one whose question did not. Adds to
    the payload only; no gate changes.
    """
    candidates = _serialize_candidates(resolved_pool)
    if candidates:
        payload["candidates"] = candidates
        # Longer than ``candidates``: the projection serves these paths at
        # every confidence, while ``candidates`` waits for include=["evidence"].
        payload["candidate_files"] = _serialize_candidate_files(resolved_pool)
        # Internal: the projection adds these to slimmed best_guesses on low
        # answers and drops them everywhere else.
        payload["_candidate_file_facts"] = _serialize_candidate_file_facts(resolved_pool)
    return payload


def _no_answer_payload(note: str, *, repository, t0: float) -> dict:
    """The reply for a post-retrieval gate that has nothing to answer with.

    Used by the qualified-miss and no-hits guards; ``note`` carries the
    redirect. Callers still wrap it in :func:`_with_candidates`.
    """
    return {
        "answer": "",
        "citations": [],
        "confidence": "low",
        "note": note,
        "fallback_targets": [],
        "retrieval": [],
        "_meta": _build_meta(
            timing_ms=(time.perf_counter() - t0) * 1000,
            hint=_answer_hint("low"),
            repository=repository,
            targets=[],
        ),
    }


# --- Answer-by-union ---------------------------------------------------------

# A whole question the list of definitions answers: where one name is defined, or
# which definitions of it exist. Not what they do, nor where something else is:
# the union can serve ``run`` for "run.caller", so a dotted name does not count.
_ONE_NAME = r"(?:the )?[`'\"]?[\w$]+(?:\(\))?[`'\"]?(?: (?:class|constant|function|method|symbol|type)(?:s|es)?)?"
_ASKS_DEFINITIONS_RE = re.compile(
    rf"(?:where(?:'s| is| are| can i find) {_ONE_NAME}(?: (?:defined|declared|implemented|located))?"
    r"|(?:which|what|how many|list|show)(?: (?:me|all|the|every))* (?:definition|implementation)s?"
    rf" of {_ONE_NAME}(?: (?:exist|are there))?"
    rf"|(?:which|what) (?:file|module|class|package)(?:s|es)? (?:define|declare|implement)s? {_ONE_NAME}"
    r")(?: in (?:this|the) (?:repo|repository|codebase|project))?\s*[.?]?",
    re.IGNORECASE,
)


def _union_answer_payload(
    question: str,
    question_ids: set[str],
    homonyms: dict,
    ctx,
    repository,
    t0: float,
    retrieval_quality: str,
    hits: list[dict] | None = None,
) -> dict | None:
    """The answer-by-union reply, or None to let synthesis handle the question.

    The question named a symbol with N>=2 undisambiguated defs, so the UNION of
    their bodies is inlined (char-budgeted) rather than a pointer list. The
    exact-name scan is the only thing that surfaces defs fuzzy retrieval missed.

    Returns None when the union is not the answer: a prose question merely
    mentioning a generic many-def method, a mechanism question whose answer
    often lives elsewhere, a question no body carries the rest of
    (:func:`body_leaves_out`), or unreadable bodies.
    """
    union_groups = homonyms.get("union") or {}
    if union_groups and union_defers_to_synthesis(question, question_ids, union_groups):
        union_groups = {}
    if union_groups and _flag_on(_UNION_MECHANISM_DEFER_ENV) and _is_mechanism_question(question):
        union_groups = {}
    if not union_groups:
        return None
    repo_root = _repo_root(ctx)
    union_bodies, more_defs = build_homonym_union_bodies(repo_root, union_groups)
    served = hit_stems(hits or [])
    if not union_bodies or all(body_leaves_out(question, b, served) for b in union_bodies):
        return None
    names = sorted(union_groups)
    total = sum(len(v) for v in union_groups.values())
    cited = sorted({b["path"] for b in union_bodies})
    # Returns before synthesis, so no confidence gate sees it. The withheld
    # dependency test cannot fire here (the question names the SERVED symbol),
    # so a cut body and a question about something else are what cap the grade.
    union_truncated = any(b.get("truncated") for b in union_bodies)
    # "Pick the one for your context" answers a question about the definitions.
    # For any other question the caller still has to work it out from them.
    asks_for_them = is_symbol_lookup_question(question, question_ids) or bool(
        _ASKS_DEFINITIONS_RE.fullmatch(question.strip())
    )
    _union_confidence = "high" if asks_for_them and not union_truncated else "medium"
    note = (
        f"{total} definition(s) of {', '.join(names)} exist (exact-name "
        f"index scan; this is the complete set of DEFINITIONS). "
        f"{len(union_bodies)} inlined below in symbol_bodies as live "
        "source"
    )
    note += (
        "; use them directly, no verification Read."
        if not union_truncated
        else ". At least one body was truncated: see "
             "symbol_bodies[].withheld_symbols for what was not served, "
             "and read its continuation range before relying on behaviour "
             "you cannot see."
    )
    if more_defs:
        note += (
            f" {len(more_defs)} more are in more_definitions; follow each "
            "entry's hint."
        )
    note += (
        " If the question was about something other than these definitions, "
        "candidate_files holds the files retrieval ranked for it."
    )
    payload: dict = {
        "answer": (
            f"`{', '.join(names)}` has {total} definition(s) in this repo; "
            "all are inlined in symbol_bodies below. They are distinct "
            "implementations, so pick the one for your context."
        ),
        "citations": cited,
        "confidence": _union_confidence,
        # Rates the `candidates` shortlist, not the exact-name bodies.
        "retrieval_quality": retrieval_quality,
        "grounding": "exact_symbol",
        "symbol_bodies": union_bodies,
        "fallback_targets": [b["path"] for b in union_bodies],
        "retrieval": [],
        "note": note,
        "_meta": _build_meta(
            timing_ms=(time.perf_counter() - t0) * 1000,
            hint=_answer_hint(_union_confidence),
            repository=repository,
            targets=cited,
        ),
    }
    if more_defs:
        payload["more_definitions"] = more_defs
    return payload


# --- Pre-synthesis replies ---------------------------------------------------


async def build_abstain_payload(
    *, question: str, ctx, hits: list[dict], fallback_targets: list[str], repository, t0: float
) -> dict:
    """The legacy abstain reply (REPOWISE_ANSWER_ALWAYS_SYNTHESIZE=off).

    Retrieval is ambiguous, so synthesis is skipped and best_guesses carry
    excerpts: pointers alone send the agent on a Grep/Read spree, excerpts turn
    the miss into "pick one candidate, verify with at most one Read".
    """
    best_guesses = _build_best_guesses(hits)
    # Source-comment rationale the wiki/decision corpus missed.
    code_rationale = await _gather_code_rationale(ctx, hits, fallback_targets, question)
    has_excerpts = any("excerpt" in g for g in best_guesses)
    gated: dict = {
        "answer": "",
        "citations": [],
        "confidence": "low",
        "retrieval_quality": "weak",
        "best_guesses": best_guesses,
        "next_action_hint": (
            (
                f"Start from the excerpt of {best_guesses[0]['file']} — "
                "it scored highest; Read the file only to verify "
                "details the excerpt does not settle."
                if has_excerpts
                else f"Read {best_guesses[0]['file']} first — it scored "
                "highest but retrieval was ambiguous, so verify "
                "before answering."
            )
            if best_guesses
            else _NO_HITS_RECOVERY_HINT
        ),
        "fallback_targets": fallback_targets,
        "retrieval": [],
        "note": (
            "Multiple plausible candidates — synthesis skipped to "
            "avoid anchoring on a wrong frame. Each best_guess entry "
            "names why that file is in the running"
            + (", and its excerpt carries that page's actual content." if has_excerpts else ".")
        ),
    }
    if code_rationale:
        gated["code_rationale"] = code_rationale
        gated["note"] += (
            " code_rationale carries rationale comments mined from the "
            "candidate source — they may already answer the question."
        )
    gated["_meta"] = _build_meta(
        timing_ms=(time.perf_counter() - t0) * 1000,
        hint=_answer_hint("low"),
        repository=repository,
        targets=fallback_targets,
    )
    return gated


# Words that may precede a declared name: ``export const X =``, ``pub static X: T =``.
_DECLARE_PREFIX = (
    r"^\s*(?:(?:export|default|const|let|var|static|pub|final|public|private|protected"
    r"|readonly|declare)\s+)*"
)
_COMMENTS = ("#", "//", "/*", "*")
_STRING_RE = re.compile(r""""(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`""")
_TRAILING_COMMENT_RE = re.compile(r"\s(?://|#).*$")
# A line ending in one of these continues the statement on the next line.
_CONTINUES = ("=", "\\", "+", "-", "*", "/", ",", "(", "[", "{", "&&", "||", "?", ".")
# A line opening with one of these continues the statement above it.
_LEADS = ("?", ":", "+", "-", "*", "/", "&&", "||", "|", ".", "=", "<", ">", "%")


def _next_line_continues(lines: list[str], i: int) -> bool:
    """Whether the next non-blank line after *i* opens with an operator."""
    for line in lines[i + 1 :]:
        if line.strip():
            return line.lstrip().startswith(_LEADS) and not line.lstrip().startswith(_COMMENTS)
    return False


def _assignment(text: str, name: str, line: int) -> tuple[int, str] | None:
    """The statement at 1-based *line* of *text*, when it declares *name* with ``=``.

    The name must open the statement, after declaration words and before at
    most a type (``X: int =``, Go's ``X Kind =``), so a keyword argument or a
    destructured default does not count. None when the line is not that.
    """
    lines = text.splitlines()
    if not 0 < line <= len(lines) or lines[line - 1].lstrip().startswith(_COMMENTS):
        return None
    target = re.compile(
        _DECLARE_PREFIX + re.escape(name) + r"(?:\s*:[^=]*|\s+[\w.*\[\]]+)?\s*$"
    )
    m = _ASSIGN_RE.search(lines[line - 1])
    if not m or not target.search(lines[line - 1][: m.start()]):
        return None
    return _statement(lines, line - 1)


def _code_of(line: str) -> str:
    """*line* without its string literals and trailing comment."""
    return _TRAILING_COMMENT_RE.sub("", _STRING_RE.sub('""', line)).rstrip()


def _statement(lines: list[str], start: int) -> tuple[int, str] | None:
    """The lines from *start* through the one that ends the statement.

    It ends where its brackets close and the line does not continue. None
    past :data:`_MATCHED_SYMBOL_SOURCE_LINES` lines, or in an open triple
    quote, so a value that is not shown whole never grades high.
    """
    depth = 0
    for i in range(start, min(start + _MATCHED_SYMBOL_SOURCE_LINES, len(lines))):
        code = _code_of(lines[i])
        depth += sum(map(code.count, "([{")) - sum(map(code.count, ")]}"))
        if depth <= 0 and not code.endswith(_CONTINUES) and not _next_line_continues(lines, i):
            source = "\n".join(lines[start : i + 1])
            if source.count('"""') % 2 or source.count("'''") % 2:
                return None
            return start + 1, source
    return None


def _every_definition(
    extraction: dict, split_at: dict[str, int], repo_root: Path | None
) -> tuple[str, list[str]] | None:
    """The answer and citations giving each file's assignment of a name several files define.

    *split_at* holds each defining file's indexed line. None when one of them
    is not read there as a whole assignment.
    """
    name = extraction["name"]
    heads = [extraction["answer"]]
    bodies = [extraction["value_source"]] if extraction.get("value_source") else []
    others = sorted(p for p in split_at if p != extraction["file"])
    for path in others:
        text = _read_repo_text(repo_root, path)
        found = _assignment(text, name, split_at[path]) if text else None
        if found is None:
            return None
        line, source = found
        first, _, rest = source.partition("\n")
        heads.append(f"{first.strip()}  ({path}:{line})")
        if rest:
            bodies.append(source)
    listing = "\n".join(f"- {head}" for head in heads)
    answer = "\n\n".join([f"{name} is defined in {len(heads)} files:\n{listing}", *bodies])
    return answer, [extraction["file"], *others]


def _value_answer(
    extraction: dict, split_at: dict[str, int], repo_root: Path | None
) -> tuple[str, list[str], dict[str, list[str]]]:
    """The answer, its citations, and the name's definitions it could not list."""
    if any(p != extraction["file"] for p in split_at):
        listed = _every_definition(extraction, split_at, repo_root)
        if listed is not None:
            return *listed, {}
        untold = {extraction["name"]: sorted(split_at)}
    else:
        untold = {}
    answer = extraction["answer"]
    if extraction.get("value_source"):
        answer += "\n\n" + extraction["value_source"]
    return answer, [extraction["file"]], untold


def build_value_payload(
    *,
    extraction: dict,
    hits: list[dict],
    fallback_targets: list[str],
    repository,
    t0: float,
    split_at: dict[str, int] | None = None,
    repo_root: Path | None = None,
) -> dict:
    """The value-extraction fast path reply.

    The verbatim assignment line (read live by the hydrator) IS the answer.
    Not cached: extraction is cheap and must reflect the current source.
    Only a constant the question names exactly is ``high``: one whose name the
    question only spells out may not be the one meant. The coverage gate does
    not apply: an exact name is the match, and the words around it ("default",
    "value") are the question's frame, so it would only demote right answers.

    *split_at* maps each production file defining the name to its indexed
    line. When there are several, the answer lists each one's assignment; if
    one cannot be read whole, the answer states one value of several and is
    held at medium.
    """
    top_score_fp = hits[0].get("score", 0.0) if hits else 0.0
    answer_text, citations, untold = _value_answer(extraction, split_at or {}, repo_root)
    exact = bool(extraction.get("exact_name")) and not untold
    confidence = "high" if exact else "medium"
    if untold:
        verdict = _split_names_note(untold) + " "
    elif exact:
        verdict = "Cite directly; no verification Read needed. "
    else:
        verdict = "The question does not name it exactly; confirm it is the one meant. "
    return {
        "answer": answer_text,
        "citations": citations,
        "confidence": confidence,
        "retrieval_quality": (
            "high" if top_score_fp >= _HIGH_CONFIDENCE_SCORE_FLOOR else "partial"
        ),
        "grounding": "extracted",
        "fallback_targets": fallback_targets,
        "retrieval": [],
        "note": (
            "Extracted verbatim from the live source line — no LLM "
            "synthesis involved. "
            + verdict
            + "candidate_files holds the files retrieval ranked, "
            "for the wider question the value sits inside."
        ),
        "_meta": _build_meta(
            timing_ms=(time.perf_counter() - t0) * 1000,
            hint=_answer_hint(confidence),
            repository=repository,
            targets=[*citations, *fallback_targets],
        ),
    }


# --- The graded synthesis reply ----------------------------------------------


async def build_synthesized_payload(
    *,
    question: str,
    answer_text: str,
    citations: list[str],
    grade: _Grade,
    retrieval_quality: str,
    hits: list[dict],
    fallback_targets: list[str],
    symbol_bodies: list[dict],
    served_named_body: bool,
    quotes: list[dict],
    dominant: bool,
    ctx,
    repository,
    exclude_spec,
) -> dict:
    """Shape the synthesised answer, with the note whichever gate fired writes.

    Two branches. A hedge is about the PROSE, so it keeps a lean retrieval block
    and redirects to whatever real evidence was resolved. Everything else takes
    the graded branch, where the ``retrieval`` block is confidence-conditional
    and the note is written by the first gate finding that applies.
    """
    confidence = grade.confidence
    if grade.hedged:
        payload = await _hedged_payload(
            question=question,
            answer_text=answer_text,
            citations=citations,
            confidence=confidence,
            retrieval_quality=retrieval_quality,
            hits=hits,
            fallback_targets=fallback_targets,
            symbol_bodies=symbol_bodies,
            served_named_body=served_named_body,
            ctx=ctx,
        )
    else:
        payload = await _graded_payload(
            question=question,
            answer_text=answer_text,
            citations=citations,
            grade=grade,
            retrieval_quality=retrieval_quality,
            hits=hits,
            fallback_targets=fallback_targets,
            symbol_bodies=symbol_bodies,
            quotes=quotes,
            ctx=ctx,
            repository=repository,
            exclude_spec=exclude_spec,
        )

    # Non-dominant retrieval: the prose ships with the abstain path's evidence
    # (best_guesses, code_rationale) and a caveat, "answered, but verify".
    if not dominant:
        payload.setdefault("best_guesses", _build_best_guesses(hits))
        if "code_rationale" not in payload:
            _cr = await _gather_code_rationale(ctx, hits, fallback_targets, question)
            _cr = _drop_already_surfaced(_cr, symbol_bodies, quotes)
            if _cr:
                payload["code_rationale"] = _cr
        rests_on_source = grade.high_reason in ("symbol_body", "value_line")
        if rests_on_source:
            # High rests on the served source, not the ranking, so the caveat
            # scopes doubt to the page choice rather than pointing at best_guesses.
            _caveat = (
                "Retrieval was ambiguous (no single dominant page), so the "
                "candidates listed are a ranking, not a finding — the confidence "
                "above rests on the source served in this payload, not on "
                "which page ranked first."
            )
        else:
            _caveat = (
                "Retrieval was ambiguous (no single dominant page), so this was "
                f"synthesized across several candidates and held at {confidence} "
                "confidence — verify against best_guesses"
                + (" or the code_rationale comments." if payload.get("code_rationale") else ".")
            )
        payload["note"] = (payload["note"] + " " + _caveat) if payload.get("note") else _caveat
    return payload


async def _hedged_payload(
    *,
    question: str,
    answer_text: str,
    citations: list[str],
    confidence: str,
    retrieval_quality: str,
    hits: list[dict],
    fallback_targets: list[str],
    symbol_bodies: list[dict],
    served_named_body: bool,
    ctx,
) -> dict:
    """The reply for an answer whose own prose admits it could not answer.

    The retrieval block stays lean but non-empty: the ranked hits say WHICH
    source to read, and a hit absent from the prose-drawn citations would
    otherwise vanish entirely.
    """
    payload = {
        "answer": answer_text,
        "citations": citations,
        "confidence": confidence,
        "retrieval_quality": retrieval_quality,
        "fallback_targets": fallback_targets[:5],
        # The low branch's excerpt budget. Safe to cut at build time: hedged rows
        # are never served from cache, so no stored row keeps a wider shape.
        "retrieval": _serialize_hits(
            hits, limit=5, lean_symbols=True, excerpt_rows=_GATED_RETURN_HITS
        ),
        "note": (
            "Synthesis hedged: the LLM could not ground the question in "
            "the indexed wiki. Read one of fallback_targets to answer."
        ),
    }
    if symbol_bodies:
        payload["symbol_bodies"] = symbol_bodies
        if served_named_body:
            # The hedge is about the prose; the named body is the answer.
            payload["grounding"] = "symbol_body"
            payload["note"] = (
                "Synthesis hedged on the prose, but symbol_bodies carries "
                "the full live body of the symbol(s) you named — cite that "
                "directly, no verification Read needed."
            )
        # Otherwise the bodies lack what was asked: the note's fallback_targets stand.
    # A hedge often means the rationale is a code comment, not wiki prose. A
    # comment already visible in symbol_bodies must not surface twice.
    code_rationale = await _gather_code_rationale(ctx, hits, fallback_targets, question)
    code_rationale = _drop_already_surfaced(code_rationale, symbol_bodies)
    if code_rationale:
        payload["code_rationale"] = code_rationale
        payload["note"] += (
            " code_rationale carries rationale comments mined from the "
            "cited source — they may already answer the question."
        )
    return payload


def _high_confidence_note(grade: _Grade, tail: str) -> str:
    """The high-confidence note, written from the reason the grade was reached.

    Each branch quotes only the measurement its own tier made (see
    :func:`dominance_reason`). Only the dominance tiers and ``"symbol_body"``
    reach *tail*, the "need not re-read" line; ``"grounding"`` shows the prose
    is not fabricated, not that the page is the right one.
    """
    if grade.high_reason == "symbol_body":
        return (
            "High confidence: symbol_bodies below carries the live body of the "
            "symbol you named, so the answer rests on source in this payload "
            "rather than on the ranking, which was ambiguous (top score "
            f"{grade.top_score:.2f}, runner-up {grade.second_score:.2f}). " + tail
        )
    if grade.high_reason == "value_line":
        return (
            "High confidence: the answer states the value assigned on the "
            "definition line of the constant you asked about, read live at its "
            "verified line (see quotes), so it rests on source rather than on the "
            f"ranking (top score {grade.top_score:.2f}, runner-up "
            f"{grade.second_score:.2f}). " + tail
        )
    if grade.high_reason == "grounding":
        return (
            "High confidence: every mechanism the answer names appears in the "
            "cited source, so the prose is not fabricated. Retrieval was still "
            f"ambiguous (top score {grade.top_score:.2f}, runner-up "
            f"{grade.second_score:.2f}), so verify which file answers the "
            "question rather than the wording of the answer."
        )
    if grade.high_reason == "gap":
        return (
            "High confidence: the top retrieval result clearly dominates, by "
            f"{grade.top_score - grade.second_score:.2f} points over the "
            f"runner-up (top score {grade.top_score:.2f}). Both scores are "
            "strong, so the gap is the measure here and not the ratio. " + tail
        )
    if grade.high_reason == "agreement":
        return (
            "High confidence: both retrievers independently rank this page at "
            "the top, which is the measure here — fused scores are compressed, "
            f"so the {grade.ratio:.2f}x ratio understates the agreement "
            f"(top score {grade.top_score:.2f}). " + tail
        )
    if grade.high_reason == "sole_hit":
        return (
            "High confidence: one page matched, so there was no competing "
            f"candidate to be ambiguous against (top score {grade.top_score:.2f}). "
            + tail
        )
    return (
        "High confidence: top retrieval result clearly dominates "
        f"(dominance ratio {grade.ratio:.2f}x, top score {grade.top_score:.2f}). " + tail
    )


def _noted_unfounded_claim(payload: dict, grade: _Grade, fallback_targets: list[str]) -> bool:
    """Write the note for a name nothing defines, a name defined in several files
    the answer does not tell apart, or a value nothing retrieved holds."""
    if grade.absent_names:
        payload["note"] = (
            f"Nothing in the code searched defines or writes {', '.join(grade.absent_names)}, "
            "so the answer describes other code. Check the name before acting on it."
        )
        return True
    if not grade.ungrounded_values:
        note = _held_at_medium_note(grade)
        if note:
            payload["note"] = note
        return note is not None
    payload["note"] = (
        f"Value-grounding gate: the answer asserts {grade.ungrounded_values} "
        "but none of these appear in any retrieved excerpt — the "
        "value(s) may be synthesised. Read "
        f"{fallback_targets[0] if fallback_targets else 'the cited file'} "
        "to confirm before citing a number."
    )
    if fallback_targets:
        payload["next_action_hint"] = (
            f"Read {fallback_targets[0]} and verify the asserted value(s) "
            f"{grade.ungrounded_values} against the live source."
        )
    return True


def _held_at_medium_note(grade: _Grade) -> str | None:
    """The note for an answer the cut-off, split-name or clause gate, or weak agreement, held at medium.

    Each only holds high at medium; on any other grade they say nothing.
    """
    if grade.confidence != "medium":
        return None
    if grade.cut_off:
        return (
            "Held at medium: the answer text was cut off before it finished, so "
            "part of it is missing. Ask again, or read the cited files for the rest."
        )
    if grade.split_names:
        return _split_names_note(grade.split_names)
    if grade.clauses_unanswered:
        asked = "; ".join(f'"{c}"' for c in grade.clauses_unanswered)
        return f"Held at medium: the answer cites no file retrieved for {asked}. Ask that part on its own."
    if grade.weak_agreement:
        return (
            "Held at medium: both retrievers rank the top page first, but its score "
            f"({grade.top_score:.2f}) is too weak for agreement alone to vouch for the "
            "answer. Confirm the behaviour it describes against that file."
        )
    if grade.unhydrated_names:
        names = ", ".join(grade.unhydrated_names)
        return (
            f"Held at medium: the question names {names}, but no top source carries "
            "that symbol, so the answer may rest on nearby code. Look the name up "
            "with search_codebase before citing the answer."
        )
    return None


def _closing_note(grade: _Grade, symbol_bodies: list[dict]) -> str | None:
    """The note when no gate wrote one: the high-confidence note, or why a
    dominant answer under the score floor stayed at medium."""
    if grade.confidence == "medium" and grade.under_floor:
        return (
            f"Held at medium: the top page leads, but its score ({grade.top_score:.2f}) "
            "is too weak to vouch for the answer unverified. Confirm it against that file."
        )
    if grade.confidence != "high":
        return None
    # "No hedging" is not cited as evidence: the prompt forbids hedging, so
    # reading its absence back as a signal would be circular.
    tail = (
        "Cite this answer; do not re-read the source unless a specific "
        "detail is missing."
        if not any(b.get("truncated") for b in symbol_bodies)
        # Never say "skip re-reading" when the payload admits it withheld
        # part of a cited body.
        else "Some cited bodies were truncated; see "
        "symbol_bodies[].withheld_symbols for what was not served."
    )
    return _high_confidence_note(grade, tail)


def _split_names_note(split_names: dict[str, list[str]]) -> str:
    """Name each definition of a question name the answer did not tell apart."""
    parts = [f"{name} is defined in {', '.join(paths)}" for name, paths in sorted(split_names.items())]
    return (
        "Held at medium: " + "; ".join(parts) + ". The answer does not say which "
        "definition it describes; check it is the one you need."
    )


async def _graded_payload(
    *,
    question: str,
    answer_text: str,
    citations: list[str],
    grade: _Grade,
    retrieval_quality: str,
    hits: list[dict],
    fallback_targets: list[str],
    symbol_bodies: list[dict],
    quotes: list[dict],
    ctx,
    repository,
    exclude_spec,
) -> dict:
    """The non-hedged reply, with the note the first applicable gate finding writes.

    The retrieval block is confidence-conditional: empty at high (citations
    suffice), two truncated hits at medium, and a lean block at low (symbols
    without docstrings/excerpts, the largest and least-used part).
    """
    confidence = grade.confidence
    if confidence == "high":
        retrieval_view: list[dict] = []
    elif confidence == "medium":
        retrieval_view = _serialize_hits(
            hits, limit=2, summary_chars=160, symbols_for_expanded=False
        )
    else:
        retrieval_view = _serialize_hits(hits, limit=_GATED_RETURN_HITS, lean_symbols=True)
    payload = {
        "answer": answer_text,
        "citations": citations,
        "confidence": confidence,
        "retrieval_quality": retrieval_quality,
        "fallback_targets": fallback_targets,
        "retrieval": retrieval_view,
    }
    if quotes:
        payload["quotes"] = quotes
    if symbol_bodies:
        payload["symbol_bodies"] = symbol_bodies
    if grade.high_reason == "symbol_body":
        # Also what stops `_apply_lean_high` stripping the body the note cites.
        payload["grounding"] = "symbol_body"
    if _noted_unfounded_claim(payload, grade, fallback_targets):
        pass
    elif grade.admitted_gap:
        payload["note"] = (
            "Held at medium: the answer says part of the question is outside the "
            f'retrieved evidence ("{grade.admitted_gap[:200]}"). Confirm that part '
            f"against {fallback_targets[0] if fallback_targets else 'the source'}."
        )
    elif grade.frame_unsupported:
        # The real mechanism likely lives in uncaptured code; mine source
        # comments so the downgrade ships a lead, not just a warning.
        code_rationale = await _gather_code_rationale(ctx, hits, fallback_targets, question)
        code_rationale = _drop_already_surfaced(code_rationale, symbol_bodies, quotes)
        if code_rationale:
            payload["code_rationale"] = code_rationale
        payload["note"] = (
            f"Claim-support gate: the answer names {grade.frame_unsupported} as the "
            "mechanism, but that term is absent from every retrieved excerpt "
            "— it may be conflated with a different function/file. Downgraded "
            "to medium; verify against "
            f"{fallback_targets[0] if fallback_targets else 'the cited source'}"
            + (" or the code_rationale comments below." if code_rationale else ".")
        )
        payload["next_action_hint"] = (
            f"Verify the mechanism before citing: the asserted term(s) "
            f"{grade.frame_unsupported} are not in the retrieved material."
        )
    elif grade.exclusivity_over_truncated:
        # Names the axis of doubt, not the check that triggered it.
        payload["note"] = (
            "Answer may not cover every relevant site: a cited symbol's body "
            "was truncated and the answer makes an unqualified causal claim. "
            "Other functions may also participate; read the body's continuation "
            "range or verify against "
            f"{fallback_targets[0] if fallback_targets else 'the cited source'}."
        )
        if fallback_targets:
            payload["next_action_hint"] = (
                f"Read {fallback_targets[0]} to verify whether other functions "
                "participate beyond what the truncated symbol body shows."
            )
    elif grade.withheld_implicated:
        await _attach_withheld_note(
            payload,
            withheld_implicated=grade.withheld_implicated,
            symbol_bodies=symbol_bodies,
            ctx=ctx,
            repository=repository,
            exclude_spec=exclude_spec,
        )
    elif grade.lookup_body_truncated:
        # The lookup gate fired; without this the demotion would ship no note.
        cut = grade.named_body_cut
        payload["note"] = (
            f"You asked for {cut['name']} and its body did not fit: "
            f"lines {cut['lines'][0]}-{cut['lines'][1]} are "
            f"served and it continues at {cut['continuation']}. Held at "
            "medium because on a symbol lookup the part you cannot see is part of "
            "the answer."
        )
        payload["next_action_hint"] = f"read {cut['continuation']} for the rest of {cut['name']}"
    elif grade.lead_off_top:
        payload["note"] = (
            f"The answer names {grade.lead_off_top} first and not the top retrieval hit "
            "the confidence was measured on. Held at medium; confirm against that file."
        )
        payload["next_action_hint"] = f"Read {grade.lead_off_top} to confirm the answer."
    elif grade.uncovered:
        payload["note"] = (
            f"Coverage gate: the top source does not mention {', '.join(grade.uncovered[:4])}, "
            "so it may answer a different question. Held at medium; confirm against "
            "the next evidence row or candidate_files."
        )
    elif note := _closing_note(grade, symbol_bodies):
        payload["note"] = note

    # A concept-anchored hit's comment is the literal rationale for a "why is
    # X = <number>" question; surface it unless a gate already did.
    if "code_rationale" not in payload and any(h.get("_concept_anchored") for h in hits):
        concept_rationale = await _gather_code_rationale(ctx, hits, fallback_targets, question)
        concept_rationale = _drop_already_surfaced(concept_rationale, symbol_bodies, quotes)
        if concept_rationale:
            payload["code_rationale"] = concept_rationale
    return payload


async def _attach_withheld_note(
    payload: dict,
    *,
    withheld_implicated: list[str],
    symbol_bodies: list[dict],
    ctx,
    repository,
    exclude_spec,
) -> None:
    """Write the note and next action for a withheld symbol the answer depends on.

    An enclosing-symbol continuation (see :func:`_is_enclosing_continuation`)
    is pointed at by its ``continuation`` range ("path.py:174-221"), rather
    than reported as not served. A withheld symbol is pointed at by the range
    that holds it (:func:`withheld_range`).
    """
    _implicated = set(withheld_implicated)
    _continuing = [b for b in symbol_bodies if _is_enclosing_continuation(b, _implicated)]
    _continuing_names = {b["name"] for b in _continuing}
    _absent = [n for n in withheld_implicated if n not in _continuing_names]
    # Only advertise a symbol that resolves: the regex scanner can name a
    # non-symbol, and its range becomes the next action. Names are still reported.
    _holder = {
        s["symbol_id"]: b
        for b in reversed(symbol_bodies)
        for s in (b.get("withheld_symbols") or [])
        if s.get("name") in set(_absent)
    }
    _hint_id = await _first_resolvable_id(
        [
            s["symbol_id"]
            for b in symbol_bodies
            for s in (b.get("withheld_symbols") or [])
            if s.get("name") in set(_absent)
        ],
        ctx,
        repository,
        exclude_spec,
    )
    _hint_at = withheld_range(_holder[_hint_id], _hint_id) if _hint_id else None
    # A located symbol is a range to read; one outside the cut keeps its lookup.
    _step = (f"read {_hint_at}" if _hint_at else f"call get_symbol id='{_hint_id}'") if _hint_id else None
    _parts = []
    if _absent:
        _parts.append(
            "Part of the code this answer depends on was not served: "
            f"{', '.join(_absent)}."
            + (
                f" {_step[0].upper()}{_step[1:]} before relying on the mechanism."
                if _step
                else ""
            )
        )
    # Qualify by path only when the same name was cut in more than one file.
    _dupe = len({_b["name"] for _b in _continuing}) < len(_continuing)
    for _b in _continuing:
        _who = f"{_b['name']} ({_b['path']})" if _dupe else _b["name"]
        _parts.append(
            f"{_who} was served through line {_b['lines'][1]}; the rest "
            f"of its body is at {_b['continuation']}."
        )
    payload["note"] = " ".join(_parts)
    payload["next_action_hint"] = (
        f"{_step} for the withheld body"
        if _step
        else (
            f"read {_continuing[0]['continuation']} for the rest of {_continuing[0]['name']}"
            if _continuing
            else "request the withheld body before citing"
        )
    )
