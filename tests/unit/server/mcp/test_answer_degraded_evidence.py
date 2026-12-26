"""The degraded payload carries the evidence that never needed an LLM (D11).

The provider check in ``get_answer`` returns above every line that builds
``symbol_bodies``, so a keyless caller (ollama embeddings indexed, no LLM)
received a ranked file list and nothing else. Measured on 26 paired questions
(flask + django, both arms in one process, only the provider resolver patched):
``symbol_bodies`` on 11 of 26 keyed answers and 2 of 26 keyless, and both
survivors reached it through the homonym union path rather than this one.

Nothing in that evidence needs a provider. Bodies are read live off disk at the
indexed anchors. The one thing coupling them to synthesis was selection:
``_gather_body_candidates`` matched candidate names against the answer text, so
with no prose the candidate list was empty by construction. These tests pin the
question-anchored selection that replaces it, and the guard that stops the
resulting hint from advertising an id ``get_symbol`` cannot answer.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from repowise.server.mcp_server._query_shape import asks_about_name
from repowise.server.mcp_server.tool_answer import symbols as symbols_mod
from repowise.server.mcp_server.tool_answer.answer import (
    _degraded_payload,
    _drop_duplicated_guess_excerpts,
)
from repowise.server.mcp_server.tool_answer.confidence import (
    _degraded_confidence,
    _degraded_grade,
    lead_leaves_retrieval,
)
from repowise.server.mcp_server.tool_answer.projection import project_answer_payload


def _tree(tmp_path, *, body_lines: int = 6) -> SimpleNamespace:
    """A one-file checkout with a `Flask` class the anchor points at."""
    src = tmp_path / "src" / "flask"
    src.mkdir(parents=True)
    lines = ["class Flask:"] + [f"    attr_{i} = {i}" for i in range(body_lines - 1)]
    (src / "app.py").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return SimpleNamespace(path=str(tmp_path), session_factory=None)


def _hits(*, end_line: int, name: str = "Flask") -> list[dict]:
    return [
        {
            "target_path": "src/flask/app.py",
            "title": "app",
            "summary": "the app module",
            "score": 4.0,
            "_anchor_symbols": [
                {
                    "name": name,
                    "kind": "class",
                    "start_line": 1,
                    "end_line": end_line,
                }
            ],
        }
    ]


async def _degraded(ctx, hits, question_ids, question="what is Flask"):
    return await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED: no LLM provider configured",
        question=question,
        hits=hits,
        fallback_targets=["src/flask/app.py"],
        repository=None,
        t0=0.0,
        ctx=ctx,
        question_ids=question_ids,
        exclude_spec=None,
    )


async def test_degraded_serves_the_body_of_the_symbol_the_question_named(tmp_path):
    """The named case from the keyless measurement: `Flask` served 0 bodies.

    The keyed arm answered the same question with `src/flask/app.py` 105-225 in
    hand. Selection is the only difference, and it is driven by the question.
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert [b["name"] for b in payload["symbol_bodies"]] == ["Flask"]
    assert "class Flask:" in payload["symbol_bodies"][0]["source"]
    assert payload["grounding"] == "symbol_body"


async def test_degraded_cites_the_files_its_bodies_came_from(tmp_path):
    """`citations: []` was right for a payload with no source and wrong for this one.

    A consumer that filters on non-empty citations discarded every keyless reply
    (measured 2 of 26 non-empty, both from the union path).
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert payload["citations"] == ["src/flask/app.py"]


async def test_degraded_answer_points_at_the_body_not_at_the_file_list(tmp_path):
    """The visible field must describe what the payload actually carries.

    Telling a caller holding the full body to go open three paths is the
    behaviour that sent the agent out of the tool in the first place.
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert "symbol_bodies" in payload["answer"]
    assert "Flask" in payload["answer"]
    assert "Read the Flask body" in payload["next_action_hint"]


async def test_degraded_selects_only_symbols_the_question_named(tmp_path):
    """Question-anchored selection is a filter, not a dump of every anchor.

    Without the name test this would inline whatever ranked first, which is the
    fuzzy-hydration failure tier 0 exists to avoid.
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Blueprint"})

    assert "symbol_bodies" not in payload
    assert payload["citations"] == []
    # A hint is still given — it just cannot be a body hint, because no body was
    # served. Nothing here may name symbol_bodies or tell the caller to read one.
    assert "symbol_bodies" not in payload.get("next_action_hint", "")
    assert "body" not in payload.get("next_action_hint", "")


async def test_degraded_keeps_the_truncation_contract(tmp_path):
    """Truncation / continuation is prose-independent, so it applies here too.

    A body cut at the line cap must say so and name the exact range that fetches
    the rest, exactly as the synthesised path does.
    """
    ctx = _tree(tmp_path, body_lines=200)
    payload = await _degraded(ctx, _hits(end_line=200), {"Flask"})

    entry = payload["symbol_bodies"][0]
    assert entry["truncated"] is True
    assert entry["continuation"] == "src/flask/app.py:122-200"
    # The scanner reports the enclosing `Flask` across the cut. That symbol was
    # served, it just continues, so the pointer is the range that fetches the
    # remainder rather than a get_symbol call for a body already in hand.
    assert "src/flask/app.py:122-200" in payload["next_action_hint"]


async def test_degraded_hint_names_a_withheld_symbol_that_resolves(tmp_path, monkeypatch):
    """When something really was not served, name it rather than the range."""
    ctx = _tree(tmp_path, body_lines=200)
    monkeypatch.setattr(
        symbols_mod,
        "withheld_definitions",
        lambda repo_root, cont: [
            {"name": "attr_150", "line": 151, "symbol_id": "src/flask/app.py::attr_150"}
        ],
    )
    payload = await _degraded(ctx, _hits(end_line=200), {"Flask"})

    # The range from the withheld symbol's line to the end of the cut.
    assert "read src/flask/app.py:151-200 for the withheld body" in payload["next_action_hint"]


async def test_degraded_hint_never_advertises_an_unresolvable_id(tmp_path, monkeypatch):
    """The D5 guard still applies on this path.

    ``withheld_symbols`` comes from a regex scan over source lines, so it can
    name something that is not a symbol. A fabricated id must not become the
    next action the payload tells the agent to take; the continuation, which is
    a live range read, is the honest fallback.
    """
    ctx = _tree(tmp_path, body_lines=200)
    monkeypatch.setattr(
        symbols_mod,
        "withheld_definitions",
        lambda repo_root, cont: [
            {
                "name": "NotARealSymbol",
                "line": 130,
                "symbol_id": "src/flask/app.py::NotARealSymbol",
            }
        ],
    )
    payload = await _degraded(ctx, _hits(end_line=200), {"Flask"})

    hint = payload["next_action_hint"]
    assert "NotARealSymbol" not in hint
    assert "src/flask/app.py:122-200" in hint


async def test_degraded_with_no_anchor_match_still_describes_a_ranking(tmp_path):
    """The no-body degraded payload keeps the shape it reports about itself.

    This path is still reached (a question that names nothing indexed). It has
    since gained the choosing evidence (best_guesses, and code_rationale where
    the source carries any), and the degradation reason and the `answer` that
    describes a ranking rather than a body are unchanged. Confidence is no
    longer part of that fixed verdict: this hit is a sole hit over the score
    floor, so the retrieval is good and the grade follows it.
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), set())

    assert payload["confidence"] == "medium"
    assert payload["degraded"] == "no-llm-provider"
    assert "ranked" in payload["answer"]
    assert "symbol_bodies" not in payload


# --- retrieval_quality on the degraded payload (D10) -----------------------
#
# 26 of 26 measured keyless payloads carried no `retrieval_quality` key at all,
# so the only trust signal a caller had was `confidence: "low"`, which rated
# synthesised prose that a degraded payload does not have. 11 of those 26 said
# "low" while rank 1 was a file the keyed arm went on to cite. The retrieval is
# rated separately here, by the same rule the synthesised path uses; the grade
# derived from it is pinned in the confidence block further down.


def _scored(*scores: float, summary: str = "how the module works") -> list[dict]:
    return [
        {"target_path": f"pkg/m{i}.py", "title": f"m{i}", "summary": summary, "score": s}
        for i, s in enumerate(scores)
    ]


async def _quality(hits, **kw):
    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED",
        question="how does the module work",
        hits=hits,
        fallback_targets=["pkg/m0.py"],
        repository=None,
        t0=0.0,
        **kw,
    )
    return payload["retrieval_quality"]


async def test_degraded_rates_a_dominant_retrieval_high():
    """A clear winner over the score floor is a good retrieval, LLM or not."""
    assert await _quality(_scored(6.0, 1.0)) == "high"


async def test_degraded_rates_a_dominant_but_weak_retrieval_partial():
    """Dominant relative to its siblings, but under the floor: partial, not high."""
    assert await _quality(_scored(1.0, 0.1)) == "partial"


async def test_degraded_rates_a_dominant_hit_that_misses_the_question_weak():
    """Dominance compares hits with each other; a winner that never mentions what
    was asked is an off-topic page beating worse ones, so it rates weak."""
    assert await _quality(_scored(6.0, 1.0, summary="parses yaml files")) == "weak"
    assert await _confidence(_scored(6.0, 1.0, summary="parses yaml files")) == "low"


async def test_degraded_does_not_lift_a_genuinely_weak_retrieval():
    """The control that must not move.

    14 of the 26 measured questions had retrieval that was weak in the KEYED arm
    too. The reporter's literal fix, calling a degraded answer high-confidence,
    would have promoted all of them, and a wrong "high" costs more trust than a
    redundant second call saves. Ambiguous retrieval grades weak on both arms.
    """
    assert await _quality(_scored(6.0, 5.9)) == "weak"


async def test_degraded_reads_the_same_two_tier_dominance_as_the_graded_path():
    """The rating widened here too, deliberately, and only in one direction.

    It used to re-derive a ratio-only dominance while the synthesised path used a
    two-tier test, so this pair — a clear 0.6-point win between two strong scores
    — rated "weak" on the degraded path and dominant everywhere else. Both now
    read one owner, which is what makes "weak" mean exactly "not dominant".

    The widening cannot demote: above the score floor, clearing the ratio implies
    clearing the gap. So this is the only new outcome, and the genuinely-weak
    control above (6.0/5.9, a gap of 0.1) still holds.
    """
    assert await _quality(_scored(6.0, 5.4)) == "high"


async def test_degraded_agreement_can_lift_but_the_floor_still_binds():
    """Agreement is OR'd into dominance exactly as it is on the synthesised path."""
    assert await _quality(_scored(6.0, 5.9), agreement_dominant=True) == "high"
    assert await _quality(_scored(0.9, 0.8), agreement_dominant=True) == "partial"


# --- confidence on the degraded payload ------------------------------------
#
# `confidence` was pinned to "low" here on the grounds that it rates synthesised
# text and there is none. In the field that told 69 percent of get_answer calls
# to distrust evidence that was frequently excellent, and 84 percent of those
# verdicts were unearned: a keyless install never configures a provider, so it
# got "low" on every call forever, decoupled from what retrieval actually did.
# The field is now graded from the retrieval, under a ceiling that preserves the
# original objection rather than discarding it.


async def _confidence(hits, *, reason: str = "no-llm-provider") -> str:
    payload = await _degraded_payload(
        reason=reason,
        note="DEGRADED",
        question="how does the module work",
        hits=hits,
        fallback_targets=["pkg/m0.py"],
        repository=None,
        t0=0.0,
    )
    return payload["confidence"]


async def test_degraded_grades_a_good_retrieval_medium():
    """The unearned "low" this whole block exists to remove."""
    assert await _confidence(_scored(6.0, 1.0)) == "medium"


async def test_degraded_grades_a_partial_retrieval_medium_too():
    """Dominant but under the score floor is still a payload worth acting on.

    Only "weak" — no dominant page at all — leaves the caller with a real choice
    to make, and that is the one the grade should push back on.
    """
    assert await _confidence(_scored(1.0, 0.1)) == "medium"


async def test_degraded_keeps_a_weak_retrieval_low():
    """The control. An ambiguous retrieval was always an earned "low".

    This agrees with the `_meta` hint on the same payload, which tells a caller
    on weak retrieval to refine the query rather than read the hits in order.
    Two signals that disagreed about the same retrieval would be worse than one.
    """
    assert await _confidence(_scored(6.0, 5.9)) == "low"


async def test_degraded_never_reaches_high():
    """The original objection, kept as a ceiling.

    A degraded `answer` is assembled boilerplate, byte-identical on 24 of the 26
    measured questions, and our own agent instructions license citing a
    high-confidence answer directly. So "high" has to stay unreachable here even
    though the retrieval under it graded high.
    """
    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED",
        question="how does the module work",
        hits=_scored(6.0, 1.0),
        fallback_targets=["pkg/m0.py"],
        repository=None,
        t0=0.0,
    )
    assert payload["retrieval_quality"] == "high"
    assert payload["confidence"] == "medium"


@pytest.mark.parametrize("reason", ["no-llm-provider", "synthesis-failed"])
@pytest.mark.parametrize("quality", ["high", "partial", "weak"])
def test_the_ceiling_holds_over_every_input(reason: str, quality: str):
    """The ceiling as a property, not a coincidence of one fixture.

    An assertion on a single payload cannot say "never high" - it says "not high
    here". This walks the whole input space the grader can be called with.
    """
    assert _degraded_confidence(reason, quality) in {"low", "medium"}


def test_only_a_no_provider_payload_over_real_retrieval_earns_medium():
    """The exact shape of the grade, pinned as a table.

    Reading it as one block is what makes the two rules visible: retrieval
    decides the grade, and only for the install that has no better reply coming.
    """
    grades = {
        (reason, quality): _degraded_confidence(reason, quality)
        for reason in ("no-llm-provider", "synthesis-failed")
        for quality in ("high", "partial", "weak")
    }
    assert grades == {
        ("no-llm-provider", "high"): "medium",
        ("no-llm-provider", "partial"): "medium",
        ("no-llm-provider", "weak"): "low",
        ("synthesis-failed", "high"): "low",
        ("synthesis-failed", "partial"): "low",
        ("synthesis-failed", "weak"): "low",
    }


async def test_synthesis_failed_stays_low_however_good_the_retrieval_was():
    """A configured provider that failed is not the end of the line.

    The evidence is identical to the no-provider case, but a retry can still
    produce a real answer here, so the payload is not everything the caller is
    going to get. "no-llm-provider" is the end of the line for that install,
    which is what makes grading its evidence the honest thing to do.
    """
    assert await _confidence(_scored(6.0, 1.0), reason="synthesis-failed") == "low"


async def test_degraded_hint_says_what_is_missing_not_what_to_doubt():
    """The `_meta` hint is the third push that made a keyless agent re-search.

    On strong retrieval it must name the half that is actually absent (the
    prose), not tell the caller to go verify the half that is fine.
    """
    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED",
        question="how does the module work",
        hits=_scored(6.0, 1.0),
        fallback_targets=["pkg/m0.py"],
        repository=None,
        t0=0.0,
    )
    hint = payload["_meta"]["hint"]
    assert "Synthesis is what is missing" in hint
    assert "verify" not in hint


async def test_degraded_hint_still_pushes_back_on_weak_retrieval():
    """Weak retrieval keeps an honest hint; the fix must not flatter it."""
    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED",
        question="how does the module work",
        hits=_scored(6.0, 5.9),
        fallback_targets=["pkg/m0.py"],
        repository=None,
        t0=0.0,
    )
    assert "retrieval was weak" in payload["_meta"]["hint"]


# --- the payload must not describe evidence it does not have ---------------


async def test_degraded_answer_does_not_call_a_truncated_body_full(tmp_path):
    """The entry two keys away says `truncated`; the sentence must agree with it."""
    ctx = _tree(tmp_path, body_lines=200)
    payload = await _degraded(ctx, _hits(end_line=200), {"Flask"})

    assert payload["symbol_bodies"][0]["truncated"] is True
    assert "in full" not in payload["answer"]
    assert "continuation" in payload["answer"]


async def test_degraded_answer_says_full_when_the_body_is_whole(tmp_path):
    """The other direction: an uncut body should say so, or the hedge is noise."""
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert "in full" in payload["answer"]


async def test_degraded_note_and_hint_never_name_absent_symbol_bodies(tmp_path):
    """Strong retrieval with nothing anchored is ordinary, not an error.

    A prose question that names no identifier gets `retrieval_quality: "high"`
    and no `symbol_bodies`. Pointing it at that key is the same misdirection the
    change set out to remove.
    """
    ctx = _tree(tmp_path)
    hits = _hits(end_line=6)
    hits[0]["score"] = 6.0
    payload = await _degraded(ctx, hits, {"Blueprint"})

    assert "symbol_bodies" not in payload
    assert payload["retrieval_quality"] == "high"
    assert "symbol_bodies" not in payload["note"]
    assert "symbol_bodies" not in payload["_meta"]["hint"]


async def test_degraded_note_names_symbol_bodies_when_it_has_them(tmp_path):
    """And does name it when the key is really there."""
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert "symbol_bodies" in payload["note"]
    assert "symbol_bodies" in payload["_meta"]["hint"]


# --- the choosing evidence, which never needed an LLM either (D12) ----------
#
# The legacy abstain path builds per-candidate justifications and mines
# rationale comments from source, with no provider. The no-provider path is the
# same situation with a different cause and got neither: 0 of 26 on both fields
# in the paired keyless arm.


async def test_degraded_carries_the_candidate_justifications(tmp_path):
    """Why each ranked file is in the running — the pick-one signal.

    Without it the reply is a ranked list with no stated reason, which is the
    pointers-only shape that sends an agent into a Grep spree.
    """
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Blueprint"})

    assert [g["file"] for g in payload["best_guesses"]] == ["src/flask/app.py"]
    assert payload["best_guesses"][0]["why_relevant"]


async def test_degraded_names_where_to_start_when_it_has_no_body(tmp_path):
    """A payload with no body still owes the caller one next step: the projection
    names the top-ranked file to verify."""
    from repowise.server.mcp_server.tool_answer.projection import project_answer_payload

    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Blueprint"})
    out = project_answer_payload(payload, question="where is Blueprint registered")

    step = out.get("next_action_hint") or out["answer"]
    assert "Verify by reading" in step and "src/flask/app.py" in step


async def test_degraded_body_hint_still_wins_over_the_candidate_hint(tmp_path):
    """The two hints are exclusive; the candidate one must not overwrite the body one."""
    ctx = _tree(tmp_path)
    payload = await _degraded(ctx, _hits(end_line=6), {"Flask"})

    assert "Read the Flask body" in payload["next_action_hint"]
    assert "Start from" not in payload["next_action_hint"]


async def test_degraded_mines_rationale_comments_from_the_candidates(tmp_path):
    """A rationale comment is a cited answer, not a pointer — and needs no provider."""
    src = tmp_path / "pkg"
    src.mkdir()
    (src / "cache.py").write_text(
        "# The TTL is 300 seconds because the upstream feed refreshes every\n"
        "# five minutes; polling faster only burns quota.\n"
        "TTL = 300\n",
        encoding="utf-8",
    )
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)
    hits = [{"target_path": "pkg/cache.py", "title": "cache", "summary": "s", "score": 4.0}]

    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="DEGRADED",
        question="why is the TTL 300 seconds",
        hits=hits,
        fallback_targets=["pkg/cache.py"],
        repository=None,
        t0=0.0,
        ctx=ctx,
        question_ids=set(),
        exclude_spec=None,
    )

    assert payload["code_rationale"]
    assert "upstream feed" in payload["code_rationale"][0]["comment"]
    assert "code_rationale" in payload["note"]


async def test_degraded_cites_the_retrieval_top_file_before_a_rationale_hub(
    tmp_path, monkeypatch
):
    """A comment-heavy hub wins the rationale sort by volume, not by rank.

    The rationale rows come back hub first; citations must still lead with the
    file retrieval ranked first, and the rows follow the retrieval ranking.
    """
    _rationale_rows(monkeypatch, "cmd/completions.go", "cmd/command.go")
    payload = await _degraded(
        SimpleNamespace(path=str(tmp_path), session_factory=None), _go_hits(), set()
    )

    assert payload["citations"] == [
        "cmd/powershell_completions.go",
        "cmd/command.go",
        "cmd/completions.go",
    ]
    assert [r["path"] for r in payload["code_rationale"]] == [
        "cmd/command.go",
        "cmd/completions.go",
    ]


def _rationale_rows(monkeypatch, *paths: str, matched: tuple[str, ...] = ("flask", "app")) -> None:
    """Stub the rationale miner to return one row per path, in the given order."""
    import repowise.server.mcp_server.tool_answer.degraded as degraded_mod

    async def _rows(ctx, hits, fallback_targets, question):
        return [
            {"path": p, "lines": [100 + i, 101 + i], "comment": "c", "matched_terms": list(matched)}
            for i, p in enumerate(paths)
        ]

    monkeypatch.setattr(degraded_mod, "_gather_code_rationale", _rows)


def _go_hits() -> list[dict]:
    return [
        {"target_path": "cmd/powershell_completions.go", "title": "ps", "summary": "s", "score": 4.0},
        {"target_path": "cmd/command.go", "title": "cmd", "summary": "s", "score": 2.0},
    ]


async def test_degraded_dedups_citations_across_path_forms(tmp_path, monkeypatch):
    """A backslash rationale path names the same file as the slash guess."""
    _rationale_rows(monkeypatch, "cmd\\command.go", "cmd\\completions.go")
    payload = await _degraded(
        SimpleNamespace(path=str(tmp_path), session_factory=None), _go_hits(), set()
    )

    assert payload["citations"] == [
        "cmd/powershell_completions.go",
        "cmd/command.go",
        "cmd\\completions.go",
    ]


async def test_degraded_citations_unchanged_when_rationale_adds_nothing(tmp_path, monkeypatch):
    """Rationale only on the body's own file: no ranked files join the citations."""
    _rationale_rows(monkeypatch, "src/flask/app.py")
    hits = [
        *_hits(end_line=6),
        {"target_path": "src/flask/other.py", "title": "o", "summary": "s", "score": 2.0},
    ]
    payload = await _degraded(_tree(tmp_path), hits, {"Flask"})

    assert payload["citations"] == ["src/flask/app.py"]


async def test_degraded_cites_rationale_alone_without_best_guesses(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch, "cmd/completions.go")
    payload = await _degraded(SimpleNamespace(path=str(tmp_path), session_factory=None), [], set())

    assert "best_guesses" not in payload
    assert payload["citations"] == ["cmd/completions.go"]


async def test_degraded_body_path_then_guesses_then_rationale(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch, "src/flask/hub.py")
    hits = [
        *_hits(end_line=6),
        {"target_path": "src/flask/other.py", "title": "o", "summary": "s", "score": 2.0},
    ]
    payload = await _degraded(_tree(tmp_path), hits, {"Flask"})

    assert payload["symbol_bodies"][0]["path"] == "src/flask/app.py"
    assert payload["citations"] == ["src/flask/app.py", "src/flask/other.py", "src/flask/hub.py"]


def test_degraded_citing_the_guesses_does_not_grow_the_served_files():
    """Ranked guesses moved into citations keep their candidate_files slots."""
    from repowise.server.mcp_server.tool_answer.projection import _shape_candidate_files

    pool = ["top.go", "a.go", "b.go", "c.go", "d.go", "e.go", "f.go"]

    def served(citations: list[str]) -> set[str]:
        payload = {
            "degraded": "no-llm-provider",
            "citations": citations,
            "best_guesses": [{"file": "top.go"}],
            "code_rationale": [{"path": "hub.go", "lines": [1, 2]}],
            "candidate_files": list(pool),
        }
        _shape_candidate_files(payload, expanded=False)
        return set(payload["citations"]) | set(payload.get("candidate_files") or [])

    assert served(["top.go", "hub.go"]) == served(["hub.go"])


async def test_degraded_does_not_ship_the_excerpt_twice(tmp_path):
    """`best_guesses[].excerpt` and `retrieval[].excerpt` are the same bytes.

    Redundant here and not on the abstain path, which ships `retrieval: []`.
    Measured at 21.3% of one payload before the serve-time drop existed.
    """
    ctx = _tree(tmp_path)
    hits = _hits(end_line=6)
    hits[0]["excerpt"] = "x" * 1500
    payload = await _degraded(ctx, hits, {"Blueprint"})

    keyed = {**payload, "degraded": "synthesis-failed"}
    external = project_answer_payload(keyed, question="what is Blueprint", include=["evidence"])
    assert external["best_guesses"][0]["excerpt"] == "x" * 1500
    # The default low shape serves the guess without its excerpt.
    compact = project_answer_payload(payload, question="what is Blueprint")
    assert "excerpt" not in compact["best_guesses"][0]
    assert "retrieval" not in compact


async def test_degraded_keeps_the_guess_excerpt_when_nothing_duplicates_it(tmp_path):
    """The drop is keyed on the duplicate being present, so it stays lossless."""
    payload = {
        "best_guesses": [{"file": "a.py", "excerpt": "only copy of this content"}],
        "retrieval": [],
    }
    _drop_duplicated_guess_excerpts(payload)

    assert payload["best_guesses"][0]["excerpt"] == "only copy of this content"


# --- _first_resolvable_id: the second-id path -------------------------------
#
# The guard walks the withheld ids and returns the first one `get_symbol` would
# answer. Every id on the measured corpus resolved, so "the first is dead, the
# second is live" has no natural case — only a fixture reaches it.


async def test_first_resolvable_id_falls_through_to_the_second(tmp_path):
    from repowise.server.mcp_server.tool_answer.answer import _first_resolvable_id

    (tmp_path / "m.py").write_text("def real_one():\n    pass\n", encoding="utf-8")
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)

    picked = await _first_resolvable_id(
        ["m.py::Fabricated", "m.py::real_one"], ctx, None, None
    )

    assert picked == "m.py::real_one"


async def test_first_resolvable_id_gives_up_when_none_resolve(tmp_path):
    """None, not the first id anyway — a dead pointer is worse than no pointer."""
    from repowise.server.mcp_server.tool_answer.answer import _first_resolvable_id

    (tmp_path / "m.py").write_text("def real_one():\n    pass\n", encoding="utf-8")
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)

    assert await _first_resolvable_id(["m.py::Nope", "m.py::AlsoNope"], ctx, None, None) is None


async def test_first_resolvable_id_keeps_an_id_whose_file_cannot_be_read(tmp_path):
    """Absence of evidence, not evidence of fabrication."""
    from repowise.server.mcp_server.tool_answer.answer import _first_resolvable_id

    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)

    assert await _first_resolvable_id(["gone.py::Thing"], ctx, None, None) == "gone.py::Thing"


# --- projection of a degraded payload --------------------------------------
#
# The projection trims evidence by `confidence`, on the rule that prose replaces
# it: a high-confidence answer makes the ranked list redundant. A degraded
# payload has no prose, so nothing replaces anything, and grading its evidence
# must not be read as licence to serve less of it.


def _degraded_raw(confidence: str) -> dict:
    return {
        "answer": "No synthesized prose (no-llm-provider), but the evidence is here",
        "citations": ["pkg/m0.py"],
        "confidence": confidence,
        "retrieval_quality": "high",
        "degraded": "no-llm-provider",
        "fallback_targets": ["pkg/m0.py"],
        "retrieval": [
            {"path": f"pkg/m{i}.py", "title": f"m{i}", "summary": "s"} for i in range(4)
        ],
        "symbol_bodies": [
            {"name": f"S{i}", "path": f"pkg/m{i}.py", "lines": [1, 4], "source": "x"}
            for i in range(3)
        ],
        "_meta": {},
    }


def test_a_graded_degraded_payload_serves_the_same_evidence_as_before():
    """The regression guard on grading confidence at all.

    `medium` trims symbol_bodies to 1 and the ranked list to 2. Applying that to
    a payload whose whole value is the evidence would take a body and a hit away
    from the keyless caller this change exists to help.
    """
    projected = project_answer_payload(_degraded_raw("medium"), question="how does this work")

    assert len(projected["symbol_bodies"]) == 2
    assert len(projected["retrieval"]) == 3


def test_the_degraded_shape_does_not_move_with_the_grade():
    """Whatever it graded, the caller is served the same evidence."""
    low = project_answer_payload(_degraded_raw("low"), question="how does this work")
    medium = project_answer_payload(_degraded_raw("medium"), question="how does this work")

    assert len(low["symbol_bodies"]) == len(medium["symbol_bodies"])
    assert len(low["retrieval"]) == len(medium["retrieval"])
    assert medium["confidence"] == "medium"


def test_a_synthesised_payload_still_trims_on_its_grade():
    """The control: the trimming rule is untouched where prose really does exist."""
    raw = _degraded_raw("medium")
    del raw["degraded"]

    projected = project_answer_payload(raw, question="how does this work")

    assert len(projected["symbol_bodies"]) == 1


def test_the_hint_is_the_same_whatever_the_payload_graded():
    """The grade moved; the hint deliberately does not read it.

    `answer_hint` keys on `degraded` before it looks at confidence, because on
    this path what is missing is the prose and not the evidence - the push to go
    verify would be the wrong one. The payload passes its real grade in rather
    than a hardcoded "low" so the two never drift apart, and this pins that the
    hint ignoring it is the intended behaviour rather than an oversight.
    """
    from repowise.server.mcp_server._meta import answer_hint

    hints = {
        answer_hint(grade, degraded="no-llm-provider", retrieval_quality="high")
        for grade in ("low", "medium", "high")
    }

    assert len(hints) == 1
    assert "Synthesis is what is missing here" in hints.pop()


# --- the keyless answer leads with the top retrieval file -------------------
#
# "medium" tells the caller to start from the file `answer` names first. That
# file is the top-ranked one, a rationale comment never promotes another file
# over it, and a top file that hybrid retrieval does not back grades "low".


def _ranked(*paths: str, ranks: tuple[int | None, ...] | None = None) -> list[dict]:
    """Strong, dominant hits in this order, each stamped with its hybrid rank."""
    hits = [
        {"target_path": p, "title": p, "summary": "the Flask app", "score": 6.0 if i == 0 else 2.0}
        for i, p in enumerate(paths)
    ]
    for h, rank in zip(hits, ranks if ranks is not None else range(len(hits)), strict=True):
        if rank is not None:
            h["_hybrid_rank"] = rank
    return hits


async def _keyless(tmp_path, hits, question_ids=frozenset()):
    return await _degraded(
        SimpleNamespace(path=str(tmp_path), session_factory=None), hits, set(question_ids)
    )


def _answer(payload: dict) -> str:
    return project_answer_payload(payload, question="which file")["answer"]


async def test_the_top_file_rationale_leads_over_a_higher_scoring_hub(tmp_path, monkeypatch):
    """The miner puts the hub's comment first; the answer still names the top file."""
    _rationale_rows(monkeypatch, "src/config/types.ts", "src/agents/poll-backoff.ts")
    payload = await _keyless(tmp_path, _ranked("src/agents/poll-backoff.ts", "src/config/types.ts"))

    assert [r["path"] for r in payload["code_rationale"]] == [
        "src/agents/poll-backoff.ts",
        "src/config/types.ts",
    ]
    assert "Source rationale in src/agents/poll-backoff.ts" in _answer(payload)
    assert payload["confidence"] == "medium"


async def test_a_rationale_matching_one_question_word_does_not_lead(tmp_path, monkeypatch):
    """A marker plus one shared word clears the miner's gate but answers nothing."""
    _rationale_rows(monkeypatch, "src/agents/poll-backoff.ts", matched=("flask",))
    payload = await _keyless(tmp_path, _ranked("src/agents/poll-backoff.ts", "src/config/types.ts"))

    answer = _answer(payload)
    assert "Source rationale" not in answer
    assert "Local retrieval points first to src/agents/poll-backoff.ts" in answer


async def test_without_a_top_file_rationale_the_answer_names_the_ranking(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch, "cmd/completions.go")
    payload = await _keyless(tmp_path, _ranked("cmd/command.go", "cmd/completions.go"))

    answer = _answer(payload)
    assert "Local retrieval points first to cmd/command.go" in answer
    assert "completions.go" not in answer
    assert payload["confidence"] == "medium"


async def test_other_rationale_rows_follow_in_hybrid_rank_order(tmp_path, monkeypatch):
    """Not comment-score order; a hit hybrid retrieval never ranked goes last."""
    _rationale_rows(monkeypatch, "pkg/d.py", "pkg/b.py", "pkg/c.py", "pkg/a.py")
    hits = _ranked("pkg/a.py", "pkg/b.py", "pkg/c.py", "pkg/d.py", ranks=(0, 2, 1, None))
    payload = await _keyless(tmp_path, hits)

    assert [r["path"] for r in payload["code_rationale"]] == [
        "pkg/a.py",
        "pkg/c.py",
        "pkg/b.py",
        "pkg/d.py",
    ]


async def test_unranked_hits_order_rationale_by_hit_position(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch, "src/Z.java", "src/Y.java")
    payload = await _keyless(tmp_path, _ranked("src/X.java", "src/Y.java", "src/Z.java", ranks=(None, None, None)))

    assert [r["path"] for r in payload["code_rationale"]] == ["src/Y.java", "src/Z.java"]


async def test_a_ranked_lead_inside_the_hybrid_top_stays_medium(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch)
    hits = _ranked("src/main/java/App.java", "src/main/java/Util.java", ranks=(3, 0))
    payload = await _keyless(tmp_path, hits)

    assert payload["confidence"] == "medium"


async def test_a_lead_reranked_up_from_below_the_hybrid_top_grades_low(tmp_path, monkeypatch):
    _rationale_rows(monkeypatch)
    hits = _ranked("src/main/java/App.java", "src/main/java/Util.java", ranks=(4, 0))
    payload = await _keyless(tmp_path, hits)

    assert payload["confidence"] == "low"


async def test_an_injected_lead_hybrid_retrieval_never_ranked_grades_low(tmp_path, monkeypatch):
    """Graph expansion and anchoring add hits with no hybrid rank at all."""
    _rationale_rows(monkeypatch)
    hits = _ranked("lib/faraday/adapter.rb", "lib/faraday/request.rb", ranks=(None, 0))
    payload = await _keyless(tmp_path, hits)

    assert payload["confidence"] == "low"


async def test_a_body_lead_reads_the_same_hybrid_rank(tmp_path):
    """A served body leads `answer`, so its file's rank is the one checked."""
    inside = _hits(end_line=6)
    inside[0]["_hybrid_rank"] = 1
    outside = _hits(end_line=6)
    outside[0]["_hybrid_rank"] = 7

    ctx = _tree(tmp_path)
    assert (await _degraded(ctx, inside, {"Flask"}))["confidence"] == "medium"
    assert (await _degraded(ctx, outside, {"Flask"}))["confidence"] == "low"


@pytest.mark.parametrize(
    ("lead", "expected"),
    [
        ("src/a.py", False),
        ("src/a.py::run", False),
        (r"src\b.py", False),
        ("src/c.py", True),
        ("src/missing.py", True),
    ],
)
def test_lead_leaves_retrieval_table(lead, expected):
    hits = _ranked("src/a.py::run", "src/b.py", "src/c.py", ranks=(0, 2, 5))

    assert lead_leaves_retrieval(hits, lead) is expected


def test_unstamped_hits_have_no_hybrid_order_to_leave():
    hits = _ranked("src/a.py", "src/b.py", ranks=(None, None))

    assert lead_leaves_retrieval(hits, "src/b.py") is False


def test_the_keyed_grade_does_not_read_the_hybrid_rank():
    """Only the keyless grade changed; synthesis is graded on its own text."""
    from repowise.server.mcp_server.tool_answer.confidence import _grade_answer

    def grade(hits):
        return _grade_answer(
            question="how does polling back off",
            question_ids=set(),
            answer_text="It backs off exponentially.",
            hits=hits,
            citations=["src/poll.ts"],
            symbol_bodies=[],
            served_named_body=False,
            dominance="gap",
        ).confidence

    far = _ranked("src/poll.ts", "src/other.ts", ranks=(9, 0))
    assert grade(far) == grade(_ranked("src/poll.ts", "src/other.ts"))
    assert _degraded_confidence("synthesis-failed", "high") == "low"


def test_hybrid_rank_counts_files_and_symbol_pages_share_theirs():
    from repowise.server.mcp_server._answer_pipeline import stamp_hybrid_rank

    hits = [{"target_path": p} for p in ("a.go", "a.go::Run", "b.go", "a.go::Stop", "c.go")]
    stamp_hybrid_rank(hits)

    assert [h["_hybrid_rank"] for h in hits] == [0, 0, 1, 0, 2]


async def test_an_unranked_duplicate_does_not_hide_its_files_rank(tmp_path, monkeypatch):
    """An injected symbol page of a ranked file can precede that file's own hit."""
    _rationale_rows(monkeypatch, "src/hub.ts", "src/other.ts", "src/poll.ts")
    hits = [
        {"target_path": "src/poll.ts::backoff", "title": "t", "summary": "the Flask app", "score": 6.0},
        {"target_path": "src/hub.ts", "title": "t", "summary": "the Flask app", "score": 2.0},
        {"target_path": "src/other.ts::Run", "title": "t", "summary": "the Flask app", "score": 1.5},
        {"target_path": "src/other.ts", "title": "t", "summary": "the Flask app", "score": 1.0},
        {"target_path": "src/poll.ts", "title": "t", "summary": "the Flask app", "score": 1.0},
    ]
    for h, rank in zip(hits, (None, 5, None, 1, 0), strict=True):
        if rank is not None:
            h["_hybrid_rank"] = rank
    payload = await _keyless(tmp_path, hits)

    assert payload["confidence"] == "medium"
    assert [r["path"] for r in payload["code_rationale"]] == [
        "src/poll.ts",
        "src/other.ts",
        "src/hub.ts",
    ]


def test_a_body_the_question_named_grades_medium_over_a_weak_retrieval():
    """The served body was found by exact name, not by the ranking that rated weak.

    A body outside the hybrid top still grades low, as any lead does, and only
    the no-provider reply lifts: a failed provider can still be retried.
    """
    assert _degraded_confidence("no-llm-provider", "weak", body_answered=True) == "medium"
    assert (
        _degraded_confidence("no-llm-provider", "weak", lead_outside_top=True, body_answered=True)
        == "low"
    )
    assert _degraded_confidence("synthesis-failed", "weak", body_answered=True) == "low"


async def test_a_weak_retrieval_with_the_named_body_served_grades_medium(tmp_path):
    """Two near-tied hits rate weak; the served `Flask` body still answers the question."""
    ctx = _tree(tmp_path)
    hits = _hits(end_line=6)
    hits.append({**hits[0], "target_path": "src/flask/other.py", "_anchor_symbols": []})
    hits[1]["score"] = hits[0]["score"] - 0.1

    payload = await _degraded(ctx, hits, {"Flask"})

    assert payload["retrieval_quality"] == "weak"
    assert payload["grounding"] == "symbol_body"
    assert payload["confidence"] == "medium"
    # The hint points at the body, not at a fresh search.
    assert "symbol_bodies" in payload["_meta"]["hint"]


async def test_a_weak_retrieval_without_a_named_body_stays_low(tmp_path):
    """The control: same retrieval, a question naming nothing indexed."""
    ctx = _tree(tmp_path)
    hits = _hits(end_line=6)
    hits.append({**hits[0], "target_path": "src/flask/other.py", "_anchor_symbols": []})
    hits[1]["score"] = hits[0]["score"] - 0.1

    payload = await _degraded(ctx, hits, {"Blueprint"})

    assert payload["retrieval_quality"] == "weak"
    assert "symbol_bodies" not in payload
    assert payload["confidence"] == "low"


def _method_tree(tmp_path) -> SimpleNamespace:
    src = tmp_path / "src" / "flask"
    src.mkdir(parents=True)
    (src / "app.py").write_text(
        "class Flask:\n    def run(self):\n        start = 1\n        return start\n",
        encoding="utf-8",
    )
    return SimpleNamespace(path=str(tmp_path), session_factory=None)


def _method_hits() -> list[dict]:
    method = {
        "name": "run",
        "kind": "method",
        "parent_name": "Flask",
        "start_line": 2,
        "end_line": 4,
    }
    top = {
        "target_path": "src/flask/app.py",
        "title": "app",
        "summary": "the app module",
        "score": 4.0,
        "_anchor_symbols": [method],
    }
    return [top, {**top, "target_path": "src/flask/other.py", "score": 3.9, "_anchor_symbols": []}]


async def test_a_method_named_with_its_class_lifts_like_its_selection(tmp_path):
    """The class word is the method's owner, not a word its body leaves out."""
    payload = await _degraded(
        _method_tree(tmp_path), _method_hits(), {"run"}, question="what does Flask run do"
    )

    assert payload["grounding"] == "symbol_body"
    assert payload["retrieval_quality"] == "weak"
    assert payload["confidence"] == "medium"


def test_only_the_body_the_reply_leads_with_can_lift():
    """A named body further down does not lift a reply that leads with another."""
    from repowise.server.mcp_server.tool_answer.degraded import _lead_answers_by_name

    bodies = [
        {"path": "a.py", "name": "helper", "lines": [1, 2], "source": "def helper(): pass"},
        {"path": "b.py", "name": "run", "lines": [1, 2], "source": "def run(): pass"},
    ]
    assert not _lead_answers_by_name("what does run do", {"run"}, bodies, [], [])
    assert _lead_answers_by_name("what does run do", {"run"}, bodies[1:], [], [])


def test_the_owner_is_read_from_the_definition_that_was_served():
    """Two same-named methods in one file: the lead's own class counts as named."""
    from repowise.server.mcp_server.tool_answer.degraded import _lead_answers_by_name

    lead = {"path": "a.py", "name": "run", "lines": [10, 12], "source": "def run(self): pass"}
    cands = [
        (0, 0, 2, "a.py", {"name": "run", "parent_name": "Other"}),
        (0, 0, 10, "a.py", {"name": "run", "parent_name": "Flask"}),
    ]
    hits = [{"target_path": "a.py", "title": "Flask Other", "summary": "Flask Other"}]
    assert _lead_answers_by_name("what does Flask run do", {"run"}, [lead], cands, hits)
    assert not _lead_answers_by_name("what does Other run do", {"run"}, [lead], cands, hits)


async def test_a_body_that_does_not_lift_keeps_the_refine_hint(tmp_path):
    """Hint and grade agree: a body lead outside the hybrid top stays low, refine-search."""
    hits = _hits(end_line=6)
    hits[0]["_hybrid_rank"] = 7
    hits.append({**hits[0], "target_path": "src/flask/other.py", "_anchor_symbols": []})
    hits[1]["score"] = hits[0]["score"] - 0.1

    payload = await _degraded(_tree(tmp_path), hits, {"Flask"})

    assert payload["retrieval_quality"] == "weak"
    assert payload["confidence"] == "low"
    assert "retrieval was weak" in payload["_meta"]["hint"]


@pytest.mark.parametrize(("lifted", "expected"), [(True, "low"), (False, "medium")])
async def test_a_call_path_that_replaces_the_lifting_body_drops_its_lift(
    monkeypatch, lifted: bool, expected: str
):
    """The hops replace the body, so a grade only the body earned goes with it."""
    from repowise.server.mcp_server.tool_answer import degraded

    async def _hops(*_a, **_k):
        return "out of run src/flask/app.py:2", ["run -> start"]

    async def _no_note(*_a, **_k):
        return {}

    monkeypatch.setattr(degraded, "_call_path_from_named", _hops)
    monkeypatch.setattr(degraded, "_keyless_note_meta", _no_note)
    payload = {
        "confidence": "medium",
        "degraded": "no-llm-provider",
        "retrieval_quality": "weak",
        "symbol_bodies": [{"name": "run", "path": "src/flask/app.py", "lines": [2, 4]}],
        "note": "",
        "_meta": {},
    }

    await degraded._attach_call_path(
        payload, "how does run call start", {"run"}, payload["symbol_bodies"], None, None, None,
        lifted_by_body=lifted,
    )

    assert payload["call_path"] == ["run -> start"]
    assert payload["confidence"] == expected


@pytest.mark.parametrize(
    ("reason", "quality", "flags", "expected"),
    [
        ("synthesis-failed", "high", {}, ("low", "synthesis_failed")),
        ("no-llm-provider", "weak", {"graph_answered": True}, ("medium", "graph_answered")),
        ("no-llm-provider", "high", {"lead_outside_top": True}, ("low", "lead_off_top")),
        ("no-llm-provider", "partial", {}, ("medium", "retrieval")),
        ("no-llm-provider", "weak", {"body_answered": True}, ("medium", "named_body")),
        ("no-llm-provider", "weak", {}, ("low", "weak_retrieval")),
    ],
)
def test_a_degraded_grade_names_what_decided_it(reason, quality, flags, expected):
    assert _degraded_grade(reason, quality, **flags) == expected
    assert _degraded_confidence(reason, quality, **flags) == expected[0]


def test_a_name_that_is_nowhere_outranks_every_lift():
    lifts = {"graph_answered": True, "body_answered": True}
    grade = _degraded_grade("no-llm-provider", "high", name_absent=True, **lifts)
    assert grade == ("low", "absent_name")


def _git_repo(root, files: dict[str, str]):
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    return SimpleNamespace(path=str(root))


@pytest.mark.parametrize(
    ("files", "missing"),
    [
        ({"a.py": "x = 1\n"}, True),
        ({"a.py": "x = 1  # like a FileTree\n"}, False),
        ({"docs/a.md": "The FileTree view.\n"}, False),
        ({"web/file-tree.ts": "export const outline = 1\n"}, False),
        ({"a.py": "file_tree = 1\n"}, False),
    ],
)
async def test_a_name_no_file_holds_is_said_first(tmp_path, files, missing):
    """A comment, a page or a file of that name is something to point at."""
    payload = await _degraded_payload(
        reason="no-llm-provider",
        note="",
        question="how does FileTree work",
        hits=_scored(9.0, 1.0),
        fallback_targets=[],
        repository=None,
        t0=0.0,
        ctx=_git_repo(tmp_path, files),
        question_ids={"FileTree"},
        absent_names=["FileTree"],
    )
    said = "Not found in the index or in the code searched: `FileTree`. "
    assert _answer(payload).startswith(said) is missing


def test_a_plural_or_another_spelling_is_not_missing(tmp_path):
    _git_repo(tmp_path, {"a.py": "class RetryPolicy: ...\nsearch_index = user_id = 1\nclass RowIndex(LogService): MAX_RETRY = TreeLeaf\n"})
    asked = ["RetryPolicies", "SearchIndexes", "user_ids", "userIDs", "retry_policy", "RowIndices", "LogServices", "MAX_RETRIES", "TreeLeaves", "ROW_INDICES", "HTTPRetry", "RowLedger2", "RowMatrices"]
    missing = symbols_mod.names_no_file_mentions(tmp_path, asked)
    assert missing == ("HTTPRetry", "RowLedger2", "RowMatrices")


async def test_no_git_to_ask_claims_nothing_missing(tmp_path):
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert symbols_mod.names_no_file_mentions(tmp_path, ["FileTree"]) == ()
    assert symbols_mod.names_no_file_mentions(None, ["FileTree"]) == ()


async def test_get_answer_says_the_name_it_did_not_find(setup_mcp, tmp_path, monkeypatch):
    from repowise.server.mcp_server import get_answer
    from repowise.server.mcp_server.tool_answer import answer as answer_mod

    _git_repo(tmp_path, {"notes.txt": "nothing\n"})
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _path: None)
    reply = await get_answer("How does LoginLedger authenticate a user?")
    assert reply["answer"].startswith(
        "Not found in the index or in the code searched: `LoginLedger`."
    )


@pytest.mark.parametrize(
    ("question", "name", "asked"),
    [
        ("How does QueryCache.get() expire rows?", "QueryCache", False),  # a member, not the name alone
        ("How does QueryCache expire rows?", "QueryCache", True),
        ("Reset fails. When do we run `is_link_up()` or whatever its called now?", "is_link_up", True),
        ("What does the RowSweeper's timer do", "RowSweeper", True),
        ("Should we add sync_status to the reply, and where is it built?", "sync_status", False),
        ("bump the testTimeout, which is too short on my laptop", "testTimeout", False),
        ("Why does this fail?\nparse /home/x/build_cache/a8064d08c: no such file", "build_cache", False),
        ("What is the cause? expected value at column 3\\nByte at column 3", "nByte", False),
        ("Where does the panic at a8064d08c come from?", "a8064d08c", False),
        ("Why does the build fail at commit aBcd1234?", "aBcd1234", False),
        ("Why does it fail with `error: conn_reset by peer`?", "conn_reset", False),
        ("How do I define RetryQueue for failed jobs?", "RetryQueue", False),
        ("What about introducing a RetryQueue here?", "RetryQueue", False),
        ("How should RetryQueue be implemented?", "RetryQueue", False),
        ("Where is RetryQueue implemented?", "RetryQueue", True),
        ("Where is the definition of RetryQueue?", "RetryQueue", True),
        ("Which makefile target builds RetryQueue?", "RetryQueue", False),
        ("How do I register RetryQueue as a handler?", "RetryQueue", False),
        ("Which namespace holds RetryQueue?", "RetryQueue", True),
        ("Does `foo` call RetryQueue in `bar`?", "RetryQueue", True),
        ("What is the restored state for <REDACTED_EMAIL>?", "REDACTED_EMAIL", False),
    ],
)
def test_only_a_name_the_question_asks_about_is_called_missing(question, name, asked):
    assert asks_about_name(question, name) is asked
