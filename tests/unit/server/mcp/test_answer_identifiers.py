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
