"""Synthesis sees the code behind the pages it is shown, the agent's reply does not grow.

On a documented index the synthesis prompt was page prose: a flow page about
``ActiveStream::decodeHeaders`` with no body, a header whose method is a one-line
declaration, and ``namespace Envoy`` matched by the question word "Envoy's"
spending its 120-line body on an unrelated header. The answer then said "the
excerpts do not show ...". These tests pin the material, not the model.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.persistence.models import WikiSymbol
from repowise.server.mcp_server._answer_context import build_context_block
from repowise.server.mcp_server._verify import verify_and_heal
from repowise.server.mcp_server.tool_answer import grounding
from repowise.server.mcp_server.tool_answer.confidence import _retrieval_corpus, hit_stems
from repowise.server.mcp_server.tool_answer.config import (
    _GROUNDING_MAX_BODIES,
    _RELATED_CHAR_BUDGET,
    _RELATED_MAX_BODIES,
)
from repowise.server.mcp_server.tool_answer.grounding import attach_grounding_bodies
from repowise.server.mcp_server.tool_answer.hydration import _hydrate_symbols_for_hits
from repowise.server.mcp_server.tool_answer.retrieval import serialize_hits
from repowise.server.mcp_server.tool_answer.synthesis import has_small_window

_HEADER = """\
namespace Envoy {
class ActiveStream {
public:
  void decodeHeaders(HeaderMapPtr&& headers, bool end_stream);
};
} // namespace Envoy
"""

_IMPL = """\
namespace Envoy {
void ActiveStream::decodeHeaders(HeaderMapPtr&& headers, bool end_stream) {
  request_headers_ = std::move(headers);
  // MARKER_ROUTE_REFRESH: the route is picked once the headers are complete.
  refreshCachedRoute();
  filter_manager_.decodeHeaders(*request_headers_, end_stream);
}
} // namespace Envoy
"""


def _row(repo_id, rid, path, name, kind, start, end, parent=None, sig=None):
    return WikiSymbol(
        id=rid,
        repository_id=repo_id,
        file_path=path,
        symbol_id=f"{path}::{name}:{start}",
        name=name,
        qualified_name=f"{path}.{parent + '.' if parent else ''}{name}",
        kind=kind,
        signature=sig or name,
        start_line=start,
        end_line=end,
        docstring="",
        visibility="public",
        is_async=False,
        complexity_estimate=1,
        language="cpp",
        parent_name=parent,
    )


async def _seed(session, repo_id, tmp_path, rows, files):
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    session.add_all(rows)
    await session.commit()
    return SimpleNamespace(path=tmp_path, session_factory=None)


async def test_flow_page_gets_the_body_it_is_about(session, repo_id, tmp_path) -> None:
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "d", "conn.h", "decodeHeaders", "method", 4, 4, "ActiveStream"),
            _row(repo_id, "i", "conn.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"),
        ],
        {"conn.h": _HEADER, "conn.cc": _IMPL},
    )
    hits = [
        {
            "target_path": "conn.cc::ActiveStream::decodeHeaders",
            "page_type": "flow_page",
            "excerpt": "# How ActiveStream.decodeHeaders works",
        }
    ]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "how are headers decoded")

    (body,) = hits[0]["_grounding"]
    assert body["path"] == "conn.cc" and body["start_line"] == 2
    assert "MARKER_ROUTE_REFRESH" in body["source"]
    prompt = build_context_block(hits)
    assert "implementation (read from source):" in prompt
    assert "ActiveStream::decodeHeaders in conn.cc (lines 2-7):" in prompt
    # Grounded claims stay grounded for the grade.
    assert "MARKER_ROUTE_REFRESH" in _retrieval_corpus(hits)
    # Prompt-only: the agent-facing row is unchanged.
    assert "MARKER_ROUTE_REFRESH" not in str(serialize_hits(hits))


async def test_header_declaration_reaches_its_definition(session, repo_id, tmp_path) -> None:
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "d", "conn.h", "decodeHeaders", "method", 4, 4, "ActiveStream"),
            _row(repo_id, "i", "conn.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"),
        ],
        {"conn.h": _HEADER, "conn.cc": _IMPL},
    )
    hits = [{"target_path": "conn.h", "page_type": "file_page"}]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"decodeHeaders"}, question="decodeHeaders"
    )
    await attach_grounding_bodies(session, repo_id, hits, ctx, "decodeHeaders")

    (body,) = hits[0]["_grounding"]
    assert (body["path"], body["for"]) == ("conn.cc", "declaration")


async def test_unrelated_same_name_definitions_are_not_guessed(session, repo_id, tmp_path) -> None:
    """Two definitions in files unrelated to the header: ambiguous, so none."""
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "d", "conn.h", "decodeHeaders", "method", 4, 4, "ActiveStream"),
            _row(repo_id, "a", "a.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"),
            _row(repo_id, "b", "b.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"),
        ],
        {"conn.h": _HEADER, "a.cc": _IMPL, "b.cc": _IMPL},
    )
    hits = [{"target_path": "conn.h", "page_type": "file_page"}]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"decodeHeaders"}, question="decodeHeaders"
    )
    await attach_grounding_bodies(session, repo_id, hits, ctx, "decodeHeaders")
    assert "_grounding" not in hits[0]


async def test_namespace_matched_by_a_question_word_gets_no_body(
    session, repo_id, tmp_path
) -> None:
    filler = "\n".join(f"  int field{i};" for i in range(60))
    text = f"namespace Envoy {{\n{filler}\n}} // namespace Envoy\n"
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "n", "optref.h", "Envoy", "module", 1, 62),
            _row(repo_id, "s", "small.h", "Envoy", "module", 1, 6),
        ],
        {"optref.h": text, "small.h": _HEADER},
    )
    hits = [
        {"target_path": "optref.h", "page_type": "file_page"},
        {"target_path": "small.h", "page_type": "file_page"},
    ]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"Envoy"}, question="In Envoy's codec"
    )
    (big,), (small,) = hits[0]["symbols"], hits[1]["symbols"]
    assert big["_matched"] is True
    assert "source_excerpt" not in big
    # A short namespace is its own body, as before.
    assert "decodeHeaders" in small["source_excerpt"]


async def test_a_body_already_in_the_prompt_is_not_repeated(session, repo_id, tmp_path) -> None:
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [_row(repo_id, "i", "conn.cc", "decodeHeaders", "method", 2, 7, "ActiveStream")],
        {"conn.cc": _IMPL},
    )
    hits = [
        {"target_path": "conn.cc", "page_type": "file_page"},
        {"target_path": "conn.cc::ActiveStream::decodeHeaders", "page_type": "flow_page"},
    ]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"decodeHeaders"}, question="decodeHeaders"
    )
    assert hits[0]["symbols"][0]["source_excerpt"]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "decodeHeaders")
    assert not any(h.get("_grounding") for h in hits)


async def test_a_page_on_a_header_member_is_completed_by_its_definition(
    session, repo_id, tmp_path
) -> None:
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "d", "conn.h", "decodeHeaders", "method", 4, 4, "ActiveStream"),
            _row(repo_id, "i", "conn.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"),
        ],
        {"conn.h": _HEADER, "conn.cc": _IMPL},
    )
    hits = [{"target_path": "conn.h::ActiveStream::decodeHeaders", "page_type": "symbol_spotlight"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "decodeHeaders")
    (body,) = hits[0]["_grounding"]
    assert body["path"] == "conn.cc"


async def test_unenriched_file_hit_gets_its_question_named_body_within_the_cap(
    session, repo_id, tmp_path
) -> None:
    files, rows, hits = {}, [], []
    for i in range(_GROUNDING_MAX_BODIES + 2):
        files[f"f{i}.cc"] = _IMPL
        rows.append(_row(repo_id, f"r{i}", f"f{i}.cc", "decodeHeaders", "method", 2, 7, "S"))
        rows.append(_row(repo_id, f"u{i}", f"f{i}.cc", "unrelated", "function", 1, 8))
        hits.append({"target_path": f"f{i}.cc", "page_type": "file_page"})
    ctx = await _seed(session, repo_id, tmp_path, rows, files)
    await attach_grounding_bodies(
        session, repo_id, hits, ctx, "how does decodeHeaders work", related=False
    )

    bodies = [g for h in hits for g in h.get("_grounding") or []]
    assert len(bodies) == _GROUNDING_MAX_BODIES
    assert {g["name"] for g in bodies} == {"decodeHeaders"}
    assert [g["path"] for g in bodies] == [f"f{i}.cc" for i in range(_GROUNDING_MAX_BODIES)]


async def test_a_mock_is_not_the_implementation(session, repo_id, tmp_path) -> None:
    """The only other definition lives in test support: not grounding for a non-test question."""
    (tmp_path / "test" / "mocks").mkdir(parents=True)
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _row(repo_id, "d", "conn.h", "decodeHeaders", "method", 4, 4, "ActiveStream"),
            _row(
                repo_id, "m", "test/mocks/conn.cc", "decodeHeaders", "method", 2, 7, "ActiveStream"
            ),
        ],
        {"conn.h": _HEADER, "test/mocks/conn.cc": _IMPL},
    )
    hits = [{"target_path": "conn.h", "page_type": "file_page"}]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"decodeHeaders"}, question="decodeHeaders"
    )
    await attach_grounding_bodies(session, repo_id, hits, ctx, "how does decodeHeaders work")
    assert "_grounding" not in hits[0]


_PY = """\
def load(path):
    return open(path).read()


class Cache:
    def load(self, path):
        data = open(path).read()
        self.items = data.split()
        return self.items
"""


def _py(repo_id, rid, path, name, start, end, parent=None):
    row = _row(repo_id, rid, path, name, "method" if parent else "function", start, end, parent)
    row.language = "python"
    return row


async def test_a_page_on_a_free_function_is_not_given_a_methods_body(
    session, repo_id, tmp_path
) -> None:
    """Also covers a two-line Python body: it is the body, not a declaration."""
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [_py(repo_id, "f", "m.py", "load", 1, 2), _py(repo_id, "c", "m.py", "load", 6, 9, "Cache")],
        {"m.py": _PY},
    )
    hits = [{"target_path": "m.py::load", "page_type": "symbol_spotlight"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "how is a file loaded")
    (body,) = hits[0]["_grounding"]
    assert (body["start_line"], body["parent"]) == (1, None)


async def test_a_python_one_liner_is_not_chased_to_another_file(session, repo_id, tmp_path) -> None:
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [
            _py(repo_id, "a", "a.py", "load", 1, 2),
            _py(repo_id, "b", "b.py", "load", 1, 2),
            _py(repo_id, "c", "c.py", "load", 6, 9),
        ],
        {"a.py": _PY, "b.py": _PY, "c.py": _PY},
    )
    hits = [{"target_path": "a.py", "page_type": "file_page"}]
    await _hydrate_symbols_for_hits(
        session, repo_id, hits, ctx, question_ids={"load"}, question="load"
    )
    await attach_grounding_bodies(session, repo_id, hits, ctx, "load")
    assert "_grounding" not in hits[0]


async def test_a_page_on_a_file_sized_namespace_gets_no_body(session, repo_id, tmp_path) -> None:
    filler = "\n".join(f"  int field{i};" for i in range(60))
    ctx = await _seed(
        session,
        repo_id,
        tmp_path,
        [_row(repo_id, "n", "optref.h", "Envoy", "module", 1, 62)],
        {"optref.h": f"namespace Envoy {{\n{filler}\n}}\n"},
    )
    hits = [{"target_path": "optref.h::Envoy", "page_type": "symbol_spotlight"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "what is Envoy")
    assert "_grounding" not in hits[0]


async def test_one_name_word_plus_signature_words_is_not_enough(session, repo_id, tmp_path) -> None:
    row = _row(
        repo_id,
        "s",
        "f.cc",
        "decode",
        "function",
        2,
        7,
        sig="decode(Headers headers, Stream stream)",
    )
    ctx = await _seed(session, repo_id, tmp_path, [row], {"f.cc": _IMPL})
    hits = [{"target_path": "f.cc", "page_type": "file_page"}]
    await attach_grounding_bodies(
        session, repo_id, hits, ctx, "decode headers stream", related=False
    )
    assert "_grounding" not in hits[0]


_ERRORS = """\
def summarize(run):
    return len(run)


def record_error_groups(run):
    # MARKER_DECIDES
    return [g for g in run if g.first_seen]


def unrelated(run):
    return run
"""


async def _seed_errors(session, repo_id, tmp_path):
    rows = [
        _py(repo_id, "a", "e.py", "summarize", 1, 2),
        _py(repo_id, "b", "e.py", "record_error_groups", 5, 7),
        _py(repo_id, "c", "e.py", "unrelated", 10, 11),
    ]
    ctx = await _seed(session, repo_id, tmp_path, rows, {"e.py": _ERRORS})
    return ctx, [{"target_path": "e.py", "page_type": "file_page"}]


# One shared word is enough: the page group asks for two.
_ERROR_QUESTION = "where is a new production error detected"


async def test_a_definition_sharing_a_question_word_is_shown(session, repo_id, tmp_path) -> None:
    ctx, hits = await _seed_errors(session, repo_id, tmp_path)
    await attach_grounding_bodies(session, repo_id, hits, ctx, _ERROR_QUESTION)
    assert [g["name"] for g in hits[0]["_grounding"]] == ["record_error_groups"]
    assert "MARKER_DECIDES" in build_context_block(hits)


async def test_related_bodies_do_not_vouch_for_the_hit(session, repo_id, tmp_path) -> None:
    """They are in the material an answer is checked against, not in its coverage."""
    ctx, hits = await _seed_errors(session, repo_id, tmp_path)
    before = hit_stems(hits)
    await attach_grounding_bodies(session, repo_id, hits, ctx, _ERROR_QUESTION)
    assert hit_stems(hits) == before
    assert "MARKER_DECIDES" in _retrieval_corpus(hits)


async def test_related_bodies_can_be_left_out(session, repo_id, tmp_path) -> None:
    ctx, hits = await _seed_errors(session, repo_id, tmp_path)
    await attach_grounding_bodies(session, repo_id, hits, ctx, _ERROR_QUESTION, related=False)
    assert "_grounding" not in hits[0]


async def test_related_bodies_stay_inside_their_budget(session, repo_id, tmp_path) -> None:
    body = "\n".join(["def error_N(run):", *["    x = 'padding padding padding'"] * 30])
    count = _RELATED_CHAR_BUDGET // len(body) + 3
    text = "\n".join(body.replace("N", str(i)) for i in range(count))
    rows = [
        _py(repo_id, f"r{i}", "big.py", f"error_{i}", i * 31 + 1, i * 31 + 31) for i in range(count)
    ]
    ctx = await _seed(session, repo_id, tmp_path, rows, {"big.py": text})
    hits = [{"target_path": "big.py", "page_type": "file_page"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "where is an error raised")
    shown = hits[0]["_grounding"]
    assert 1 < len(shown) < count
    assert sum(len(g["source"]) for g in shown) <= _RELATED_CHAR_BUDGET


@pytest.mark.parametrize(
    ("question", "first"),
    [("when does the cache change", "Cache"), ("which file does load read", "load")],
)
async def test_a_class_and_its_method_are_not_both_shown(
    session, repo_id, tmp_path, question, first
) -> None:
    cls = _row(repo_id, "k", "m.py", "Cache", "class", 5, 9)
    cls.language = "python"
    cls.docstring = "Holds what load read."
    rows = [cls, _py(repo_id, "m", "m.py", "load", 6, 9, "Cache")]
    ctx = await _seed(session, repo_id, tmp_path, rows, {"m.py": _PY})
    hits = [{"target_path": "m.py", "page_type": "file_page"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, question)
    assert [g["name"] for g in hits[0]["_grounding"]] == [first]


@pytest.mark.parametrize(
    ("about", "beside"), [("Cache", ("load", 6, 1)), ("Cache::load", ("Cache", 5, 5))]
)
async def test_a_page_keeps_its_body_beside_another_hit_of_the_class(
    session, repo_id, tmp_path, about, beside
) -> None:
    cls = _row(repo_id, "k", "m.py", "Cache", "class", 5, 9)
    cls.language = "python"
    rows = [cls, _py(repo_id, "m", "m.py", "load", 6, 9, "Cache")]
    ctx = await _seed(session, repo_id, tmp_path, rows, {"m.py": _PY})
    name, start, count = beside
    source = "\n".join(_PY.splitlines()[start - 1 : start - 1 + count])
    symbol = {"name": name, "start_line": start, "source_excerpt": source}
    hits = [
        {"target_path": "m.py", "page_type": "file_page", "symbols": [symbol]},
        {"target_path": f"m.py::{about}", "page_type": "symbol_spotlight"},
    ]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "what is the cache for")
    (body,) = hits[1]["_grounding"]
    assert body["name"] == about.split("::")[-1]


async def test_a_spent_budget_stops_the_reads(session, repo_id, tmp_path, monkeypatch) -> None:
    """Hundreds of candidates in one file are not each checked once the room is gone."""
    count = 1000
    text = "\n".join(f"def error_{i}(run):\n    return run[{i}]" for i in range(count))
    rows = [
        _py(repo_id, f"r{i}", "big.py", f"error_{i}", i * 2 + 1, i * 2 + 2) for i in range(count)
    ]
    ctx = await _seed(session, repo_id, tmp_path, rows, {"big.py": text})
    checked = 0

    async def counting(*args):
        nonlocal checked
        checked += 1
        return await verify_and_heal(*args)

    monkeypatch.setattr(grounding, "verify_and_heal", counting)
    hits = [{"target_path": "big.py", "page_type": "file_page"}]
    await attach_grounding_bodies(session, repo_id, hits, ctx, "where is an error raised")
    assert checked <= _RELATED_MAX_BODIES + 10


async def test_an_unreadable_file_costs_only_its_own_bodies(session, repo_id, tmp_path) -> None:
    gone = [_py(repo_id, f"g{i}", "gone.py", f"error_{i}", i + 1, i + 1) for i in range(30)]
    kept = _py(repo_id, "b", "e.py", "record_error_groups", 5, 7)
    ctx = await _seed(session, repo_id, tmp_path, [*gone, kept], {"e.py": _ERRORS})
    hits = [{"target_path": p, "page_type": "file_page"} for p in ("gone.py", "e.py")]
    await attach_grounding_bodies(session, repo_id, hits, ctx, _ERROR_QUESTION)
    assert "_grounding" not in hits[0]
    assert [g["name"] for g in hits[1]["_grounding"]] == ["record_error_groups"]


def test_only_a_model_that_names_its_window_counts_as_small() -> None:
    assert has_small_window(SimpleNamespace(context_window=lambda: 16_384))
    assert not has_small_window(SimpleNamespace(context_window=lambda: None))
    assert not has_small_window(SimpleNamespace())


@pytest.mark.parametrize("error", [ConnectionError, AttributeError])
def test_a_window_that_cannot_be_read_counts_as_small(error) -> None:
    class _Provider:
        @property
        def context_window(self):
            raise error("no answer")

    assert has_small_window(_Provider())
