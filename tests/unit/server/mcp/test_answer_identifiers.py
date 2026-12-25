"""``get_answer(identifiers=...)``: the caller's names rank as a leg of their own.

They are cleaned at the tool boundary (a bare string is one name, blanks and
exact repeats drop, the rest is capped and counted), fused beside the question's legs
and never added to the question. Without them retrieval and the cache identity
are what they were.
"""

from __future__ import annotations

import pytest

from repowise.server.mcp_server import _answer_pipeline
from repowise.server.mcp_server.tool_answer.projection import (
    _MAX_IDENTIFIER_CHARS,
    _MAX_IDENTIFIERS,
    clean_identifiers,
)
from repowise.server.mcp_server.tool_answer.synthesis import _hash_answer_identity
from tests.unit.server.mcp.test_name_documents import _TARGET, _seed


def test_a_bare_string_is_one_name_and_blanks_and_repeats_drop_silently():
    assert clean_identifiers(None) == ((), None)
    assert clean_identifiers("upsert_symbols") == (("upsert_symbols",), None)
    assert clean_identifiers([" Foo ", "Foo", "", "  ", "bar"]) == (("Foo", "bar"), None)
    # Case is a different name: ``FooBar`` ranks as two words, ``foobar`` as one.
    assert clean_identifiers(["FooBar", "foobar"]) == (("FooBar", "foobar"), None)


def test_names_past_the_limits_are_counted_not_raised():
    names = [f"name_{i}" for i in range(_MAX_IDENTIFIERS + 3)]
    kept, note = clean_identifiers([*names, "x" * (_MAX_IDENTIFIER_CHARS + 1), 7, None])
    assert kept == tuple(names[:_MAX_IDENTIFIERS])
    assert note is not None
    assert note["argument"] == "identifiers" and note["dropped"] == 6
    # A value of another shape is one dropped name, never an error.
    assert clean_identifiers({"a": 1}) == ((), {**note, "dropped": 1})


def test_cache_identity_without_names_is_unchanged_and_with_them_is_order_free():
    plain = _hash_answer_identity("q", None)
    assert _hash_answer_identity("q", None, ()) == plain
    named = _hash_answer_identity("q", None, ("Foo", "bar"))
    assert named != plain
    assert _hash_answer_identity("q", None, ("bar", "Foo")) == named
    assert _hash_answer_identity("q", None, ("FOO", "bar")) != named
    assert _hash_answer_identity("q", None, ("foo",)) != named


async def _retrieve(question: str, **kw) -> list[dict]:
    from repowise.server.mcp_server._helpers import _resolve_repo_context

    return await _answer_pipeline.hybrid_retrieve(question, await _resolve_repo_context(None), **kw)


@pytest.mark.asyncio
async def test_names_rank_files_the_question_words_miss(setup_mcp, session):
    await _seed(session, setup_mcp)
    question = "where does this get written to disk"

    plain = await _retrieve(question)
    assert "identifiers" not in _answer_pipeline.retrieval_legs()
    assert all("identifiers" not in h["_sources"] for h in plain)

    named = await _retrieve(question, identifiers=("upsert_symbols", "delete_symbols_for_file"))
    row = next(h for h in named if h["page_id"] == f"file:{_TARGET}")
    assert "identifiers" in row["_sources"]
    assert _answer_pipeline.retrieval_legs().get("identifiers") == "ok"


@pytest.mark.asyncio
async def test_the_tool_answers_with_names_and_notes_what_it_dropped(setup_mcp, monkeypatch):
    import repowise.server.mcp_server.tool_answer.answer as answer_mod
    from repowise.server.mcp_server import get_answer

    seen: list[tuple] = []
    real = answer_mod._hybrid_retrieve

    async def spy(question, ctx, **kw):
        seen.append((question, kw.get("identifiers", ())))
        return await real(question, ctx, **kw)

    monkeypatch.setattr(answer_mod, "_hybrid_retrieve", spy)
    monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: None)
    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")

    out = await get_answer("how is auth checked", identifiers=["AuthService", "x" * 500])
    assert "error" not in out
    # The question goes to the legs as asked; the names travel beside it.
    assert seen[0] == ("how is auth checked", ("AuthService",))
    (note,) = out["_meta"]["ignored_arguments"]
    assert note["argument"] == "identifiers" and note["dropped"] == 1

    seen.clear()
    plain = await get_answer("how is auth checked")
    assert seen[0] == ("how is auth checked", ())
    assert "ignored_arguments" not in plain.get("_meta", {})


@pytest.mark.asyncio
async def test_a_reduced_reply_names_the_identifiers_in_its_recovery(setup_mcp):
    from repowise.server.mcp_server.tool_answer.projection import projected_answer
    from tests.unit.server.mcp.test_answer_projection import _raw_retrieval_only

    async def raw(*, question, scope, repo, include, identifiers=()):
        return _raw_retrieval_only("low")

    out = await projected_answer(raw)("how does auth work", identifiers=["guard"])
    assert out["_meta"]["projection"]["recovery"]["arguments"] == {
        "include": ["evidence"],
        "identifiers": ["guard"],
    }


# --- A name one production file defines puts that file in the served five ---

_PINNED = "app/persistence/symbol_store.py"
_RANKED = [f"pkg/f{i}.py" for i in range(7)]


@pytest.fixture
def ranked(monkeypatch):
    """Seven unrelated pages rank first, so only a placed file is new."""
    import repowise.server.mcp_server.tool_answer.answer as answer_mod

    async def fake_retrieve(question, ctx, **_kw):
        return [{"page_id": f"file_page:{p}", "score": 10.0 - i} for i, p in enumerate(_RANKED)]

    async def fake_hydrate(hits, ctx, *, scope=None):
        for h in hits:
            h["target_path"] = h["page_id"].removeprefix("file_page:")
            h.update(title=h["target_path"], summary="", snippet="", page_type="file_page")
        return hits

    monkeypatch.setattr(answer_mod, "_hybrid_retrieve", fake_retrieve)
    monkeypatch.setattr(answer_mod, "_hydrate_hits", fake_hydrate)

    async def run(question: str = "where does this get written to disk", **kw):
        from repowise.core.persistence.database import get_session
        from repowise.server.mcp_server._helpers import _get_repo, _resolve_repo_context

        ctx = await _resolve_repo_context(None)
        async with get_session(ctx.session_factory) as s:
            repo_id = (await _get_repo(s)).id
        kw = {"scope": None, "exclude_spec": None, **kw}
        return await answer_mod._run_retrieval_pipeline(question, ctx, repo_id=repo_id, **kw)

    return run


def _paths(got) -> list[str]:
    return [h.get("target_path") for h in got.hits]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name", ["upsert_symbols", "store.upsert_symbols()", "Store::upsert_symbols"]
)
async def test_a_name_one_production_file_defines_joins_below_the_top_three(
    setup_mcp, session, ranked, name
):
    await _seed(session, setup_mcp)
    plain = _paths(await ranked())
    got = await ranked(identifiers=(name,))
    assert _paths(got) == [*plain[:3], _PINNED, plain[3]]
    assert got.hits[3]["score"] == got.hits[2]["score"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name",
    [
        "no_such_name",
        "Upsert_Symbols",  # another spelling is another name
        "test_upsert_symbols_persists",  # only a test defines it
        "twice",  # two production files define it
        "made_by_codegen",  # only generated code defines it
        "upsert_symbols.py",  # a file name, not a symbol
    ],
)
async def test_a_name_that_pins_down_no_file_changes_nothing(setup_mcp, session, ranked, name):
    from tests.unit.server.mcp.test_answer_question_grounding import _sym

    await _seed(session, setup_mcp)
    session.add_all(
        [
            _sym("twice", "app/a.py"),
            _sym("twice", "app/b.py"),
            _sym("made_by_codegen", "app/api_pb2.py"),
            _sym("py", "app/py_alias.py"),
        ]
    )
    await session.commit()
    plain, got = await ranked(), await ranked(identifiers=(name,))
    assert got.hits == plain.hits
    assert got.resolved_pool == plain.resolved_pool


@pytest.mark.asyncio
async def test_a_test_or_second_copy_does_not_hide_the_one_production_definition(
    setup_mcp, session, ranked
):
    from tests.unit.server.mcp.test_answer_question_grounding import _sym

    await _seed(session, setup_mcp)
    session.add(_sym("upsert_symbols", "tests/persistence/fakes.py"))
    await session.commit()
    assert _paths(await ranked(identifiers=("upsert_symbols",)))[3] == _PINNED


@pytest.mark.asyncio
async def test_a_name_the_question_already_carries_places_its_file_once(setup_mcp, session, ranked):
    await _seed(session, setup_mcp)
    question = "where does upsert_symbols write to disk"
    got = await ranked(question, identifiers=("upsert_symbols",))
    assert _paths(got).count(_PINNED) == 1
    assert _paths(got) == _paths(await ranked(question))


@pytest.mark.asyncio
async def test_at_most_two_files_join_and_scope_and_the_question_still_rule_files_out(
    setup_mcp, session, ranked
):
    await _seed(session, setup_mcp)
    names = ("run_update", "upsert_symbols", "Symbol")
    got = _paths(await ranked(identifiers=names))
    assert got[:3] == _paths(await ranked())[:3]
    assert got[3:] == ["app/cli/update_command.py", _PINNED]
    assert _PINNED not in _paths(await ranked(identifiers=names, scope="app/cli"))


@pytest.mark.asyncio
async def test_a_file_the_question_writes_out_is_not_pushed_past_the_cut(
    setup_mcp, session, ranked
):
    await _seed(session, setup_mcp)
    question = "how does app/models/symbol.py get written"
    assert _paths(await ranked(question))[3] == "app/models/symbol.py"
    got = _paths(await ranked(question, identifiers=("run_update", "upsert_symbols")))
    assert got[3:] == ["app/models/symbol.py", "app/cli/update_command.py"]


@pytest.mark.asyncio
async def test_a_scope_never_makes_a_name_unique_and_two_files_are_the_most(setup_mcp, session):
    from repowise.server.mcp_server.tool_answer.concept_names import caller_named_files
    from tests.unit.server.mcp.test_answer_question_grounding import _sym

    await _seed(session, setup_mcp)
    session.add_all([_sym("twice", "app/a.py"), _sym("twice", "lib/b.py")])
    await session.commit()
    assert await caller_named_files(session, setup_mcp, ("twice",), scope="app") == []
    three = ("run_update", "upsert_symbols", "Symbol")
    assert await caller_named_files(session, setup_mcp, three) == [
        "app/cli/update_command.py",
        _PINNED,
    ]


def _hit(path: str, text: str, **extra) -> dict:
    return {
        "target_path": path,
        "title": path,
        "snippet": text,
        "summary": "",
        "score": 1.0,
        **extra,
    }


def test_a_placed_file_leaves_the_retrieval_rating_as_it_was():
    from repowise.server.mcp_server.tool_answer.confidence import _retrieval_quality
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    texts = ["walrus", "tokenizer", "", "", "walrus", "tokenizer walrus flush"]
    hits = [_hit(f"f{i}.py", text) for i, text in enumerate(texts)]
    question = "walrus tokenizer"
    placed = place_caller_files(hits, ["f5.py"])[:5]
    assert [h["target_path"] for h in placed] == ["f0.py", "f1.py", "f2.py", "f5.py", "f3.py"]
    assert _retrieval_quality(hits[:5], True, question) == "weak"
    assert _retrieval_quality(placed, True, question) == "weak"


def test_a_clause_file_keeps_its_place_and_a_symbol_row_stands_for_its_file():
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    hits = [_hit(f"f{i}.py", "") for i in range(6)]
    hits[4]["_clause"] = "where are failures logged"
    assert place_caller_files(hits, ["f5.py"])[:5] == hits[:5]

    hits = [_hit("a.py::save", ""), *(_hit(f"f{i}.py", "") for i in range(4))]
    hits.append(_hit("b.py::load", ""))
    assert place_caller_files(hits, ["a.py"]) == hits
    assert [h["target_path"] for h in place_caller_files(hits, ["b.py"])][3:5] == [
        "b.py::load",
        "f2.py",
    ]


def _graded(question: str, answer: str, own: list[dict], names: list[str]):
    """*answer* graded with *names*' files placed, and without."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_answer import answer as answer_mod
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    ask = answer_mod._Ask(question, SimpleNamespace(path=None), None, "r", None, 0.0)

    def grade(pool: list[dict]):
        got = answer_mod._Retrieved(pool[:5], pool, set(), {}, [], [], own_pool=own)
        targets = answer_mod._fallback_targets(pool[:5])
        return answer_mod._grade_synthesized(ask, got, answer, targets, "ratio")

    return grade(place_caller_files(own, names)), grade(own)


def _stalling(text: str = "uploads stall") -> list[dict]:
    body = [{"name": "stall_uploads", "signature": "def stall_uploads()"}]
    return [_hit(f"f{i}.py", text, score=9.0 - i, symbols=list(body)) for i in range(5)]


@pytest.mark.parametrize(
    ("question", "answer", "label"),
    [
        (
            "why do uploads stall",
            "Uploads stall because the `retry_scheduler` in `f0.py` blocks them.",
            "medium",
        ),
        (
            "how many retries before uploads stall",
            "Uploads stall in `f0.py` after 37 retries.",
            "low",
        ),
    ],
)
def test_a_fact_only_the_placed_file_holds_lowers_the_label_and_is_not_called_unfounded(
    question, answer, label
):
    """The model read it there, so only the label keeps what the question found."""
    own = [*_stalling(), _hit("retry.py", "retry_scheduler blocks uploads after 37 retries")]
    served, alone = _graded(question, answer, own, ["retry.py"])
    assert alone.grade.confidence == served.grade.confidence == label
    assert alone.grade.ungrounded_values or alone.grade.frame_unsupported
    assert not served.grade.ungrounded_values and not served.grade.frame_unsupported
    assert served.grade.grade_reason == "caller_names" and served.grade.high_reason is None
    assert served.cap_note.startswith(f"{label.capitalize()} confidence: ") and not alone.cap_note


def test_a_short_answer_resting_on_the_placed_file_is_not_replaced():
    own = [*_stalling("uploads"), _hit("throttle.py", "throttle: waits for a token bucket")]
    served, alone = _graded(
        "how does the throttle work", "It waits for a token bucket.", own, ["throttle.py"]
    )
    assert alone.grade.off_topic == ("throttle",)
    assert served.grade.off_topic == ()
    assert served.grade.confidence == "low"


@pytest.mark.asyncio
async def test_the_note_says_why_the_label_was_lowered(tmp_path):
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_answer import answer as answer_mod
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    own = [*_stalling(), _hit("retry.py", "many retries, 37, before uploads stall")]
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)
    ask = answer_mod._Ask("how many retries before uploads stall", ctx, None, "r", None, 0.0)

    async def note(pool: list[dict], more: str = "") -> str:
        got = answer_mod._Retrieved(pool[:5], pool, set(), {}, [], [], own_pool=own)
        payload, _, _ = await answer_mod._graded_payload(
            ask, got, f"`stall_uploads` in `f0.py` stalls after 37 retries.{more}", ["f0.py"], False, "ratio"
        )
        return payload["note"]

    with_names = await note(place_caller_files(own, ["retry.py"]))
    lowered = "Low confidence: a file was added for a name in `identifiers`"
    assert with_names.startswith(lowered)
    assert "Value-grounding gate" not in with_names
    assert "Value-grounding gate" in await note(own)
    gap = await note(
        place_caller_files(own, ["retry.py"]), " The excerpts do not show where the limit is read."
    )
    assert gap.startswith(lowered) and "Judged on every file shown: Held at medium: " in gap


def test_a_row_pushed_out_by_a_placed_file_still_keeps_a_question_from_being_not_found():
    own = [*_stalling("uploads")[:4], _hit("f4.py", "throttle"), _hit("x.py", "")]
    served, alone = _graded("how does the throttle work", "It is a croissant.", own, ["x.py"])
    assert alone.grade.off_topic == ()
    assert served.grade.off_topic == ()


@pytest.mark.asyncio
async def test_a_file_placed_beside_a_sole_hit_shows_its_symbols_and_keeps_its_dominance(
    setup_mcp, session, ranked, monkeypatch
):
    from repowise.server.mcp_server.tool_answer.confidence import _retrieval_quality

    await _seed(session, setup_mcp)
    monkeypatch.setitem(globals(), "_RANKED", ["pkg/only.py"])
    alone = (await ranked()).hits
    placed = (await ranked(identifiers=("upsert_symbols",))).hits
    assert [h["target_path"] for h in placed] == ["pkg/only.py", _PINNED]
    assert "upsert_symbols" in {s["name"] for s in placed[1]["symbols"]}
    question = "what is only for"
    assert _retrieval_quality(alone, False, question) != "weak"
    assert _retrieval_quality(placed, False, question) == _retrieval_quality(alone, False, question)


def test_a_placed_file_under_module_rows_is_hydrated_too():
    """Only file rows are enriched, so the fourth row can be the first of them."""
    from repowise.server.mcp_server.tool_answer.answer import _hydration_views
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    def served(lead: str) -> list[dict]:
        rows = [_hit(f"m{i}", "", page_type=lead) for i in range(3)]
        rows += [_hit(f"f{i}.py", "", page_type="file_page") for i in range(3)]
        return place_caller_files(rows, ["f2.py"])[:5]

    under_modules = served("module_page")
    assert _hydration_views(under_modules)[-1] is under_modules
    assert len(_hydration_views(served("file_page"))) == 1


_OWN = ("a/top.py", "b/pkg/util.py", "c.py", "d.py", "pkg/core", "e.py")


@pytest.mark.asyncio
@pytest.mark.parametrize("dominance", ["ratio", None])
@pytest.mark.parametrize("asked", [(), ("pkg/core",)], ids=["served", "below the served"])
@pytest.mark.parametrize("placed", ["x/pkg/util.py", "retry_scheduler.py", "e.py"])
@pytest.mark.parametrize(
    "answer",
    [
        "Uploads stall in `util.py`.",
        "Uploads stall in `pkg/util.py`.",
        "Uploads stall, see pkg/core.",
        "Uploads stall in `x/pkg/util.py`.",
        "Uploads stall in `e.py`, not in `a/top.py`.",
        "Uploads stall because the `retry_scheduler` blocks them.",
        "Uploads stall in `a/top.py`.",
        "Uploads stall.",
        "The context does not show why uploads stall.",
        None,
    ],
)
async def test_the_label_is_never_higher_with_a_placed_file(
    tmp_path, answer, placed, asked, dominance
):
    """The same answer, or none at all, with and without the caller's names."""
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_answer import answer as answer_mod
    from repowise.server.mcp_server.tool_answer.degraded import _degraded_payload
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    def ranking() -> list[dict]:
        body = [{"name": "stall_uploads", "signature": "def stall_uploads()"}]
        return [
            _hit(p, "uploads stall", score=9.0 - i, symbols=list(body), page_type="file_page")
            for i, p in enumerate(_OWN)
        ]

    question = "why do uploads stall"
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=None)

    async def label(pool: list[dict], own_pool: list[dict]) -> str:
        hits = pool[:5]
        targets = answer_mod._fallback_targets(hits)
        if answer is None:
            payload = await _degraded_payload(
                reason="no-llm-provider",
                note="",
                question=question,
                hits=hits,
                fallback_targets=targets,
                repository=None,
                t0=0.0,
                ctx=ctx,
            )
            return payload["confidence"]
        ask = answer_mod._Ask(question, ctx, None, "r", None, 0.0)
        got = answer_mod._Retrieved(hits, pool, set(), {}, [], [], own_pool=own_pool)
        return answer_mod._grade_synthesized(ask, got, answer, targets, dominance).grade.confidence

    own = ranking()
    with_names = place_caller_files(own, [placed], asked)
    for h in with_names[:5]:
        if h["target_path"] == placed:
            h["snippet"] = "retry_scheduler blocks uploads, so uploads stall"
    # A file the question asks about in the fifth row keeps the placed one below it.
    assert (placed in [h["target_path"] for h in with_names[:5]]) is not bool(asked)
    rank = answer_mod._LABEL_RANK
    assert rank[await label(with_names, own)] <= rank[await label(ranking(), ranking())]


@pytest.mark.asyncio
async def test_a_value_is_never_read_from_a_placed_file(tmp_path):
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_answer import answer as answer_mod
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    question = "what is the value of RETRY_LIMIT"
    ask = answer_mod._Ask(question, SimpleNamespace(path=str(tmp_path)), None, "r", None, 0.0)
    constant = {
        "name": "RETRY_LIMIT",
        "_matched": True,
        "kind": "constant",
        "signature": "RETRY_LIMIT = 3",
        "start_line": 1,
        "end_line": 1,
    }

    async def reply(hits: list[dict]) -> dict | None:
        got = answer_mod._Retrieved(hits, hits, {"RETRY_LIMIT"}, {}, [], [])
        return await answer_mod._gated_reply(ask, got, "ratio", [], None, None)

    own = [_hit("a.py", "retries")]
    placed = place_caller_files(own, ["limits.py"])
    placed[1]["symbols"] = [constant]
    assert await reply(placed) is None
    assert "RETRY_LIMIT = 3" in (await reply([_hit("a.py", "", symbols=[constant])]))["answer"]


@pytest.mark.asyncio
async def test_a_question_that_found_nothing_gets_no_placed_file(
    setup_mcp, session, ranked, monkeypatch
):
    await _seed(session, setup_mcp)
    monkeypatch.setitem(globals(), "_RANKED", [])
    assert (await ranked(identifiers=("upsert_symbols",))).hits == []


def test_a_file_moved_beside_a_placed_one_keeps_its_own_rank_for_the_grade():
    from repowise.server.mcp_server.tool_answer.confidence import question_hits
    from repowise.server.mcp_server.tool_answer.symbols import place_caller_files

    def rows() -> list[dict]:
        return [_hit(f"{name}.py", "", score=9.0 - i) for i, name in enumerate("abcdef")]

    placed = place_caller_files(rows(), ["e.py", "f.py"])[:5]
    assert [h["target_path"] for h in placed] == ["a.py", "b.py", "c.py", "e.py", "f.py"]
    assert question_hits(placed) == rows()[:5]


def test_hits_without_a_placed_file_are_read_as_they_are():
    from repowise.server.mcp_server.tool_answer.confidence import placed_hits, question_hits

    hits = [_hit(f"f{i}.py", "") for i in range(5)]
    assert question_hits(hits) is hits
    assert placed_hits(hits) == []
