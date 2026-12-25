"""A value set inside a function body reaches the answer, and each clause of a
compound question gets its own best file into the served hits."""

from __future__ import annotations

import asyncio
import subprocess
import time
from types import SimpleNamespace

import pytest

from repowise.server.mcp_server.tool_answer import clauses, value_lines
from repowise.server.mcp_server.tool_answer.bodies import (
    _build_symbol_bodies,
    _gather_body_candidates,
)
from repowise.server.mcp_server.tool_answer.hydration import _hydrate_symbols_for_hits
from repowise.server.mcp_server.tool_answer.projection import _cut_body


def _git_repo(tmp_path, files: dict[str, str]):
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    return tmp_path


def test_value_words_come_from_the_question() -> None:
    assert value_lines._value_words("What is the timeout for the FTS leg?") == ["timeout"]
    assert value_lines._value_words("How does the router match a path?") == []


def test_grep_finds_a_keyword_argument_in_a_body_and_skips_tests(tmp_path) -> None:
    root = _git_repo(
        tmp_path,
        {
            "pkg/legs.py": "async def leg(ctx):\n    return await wait_for(ctx.fts.search(q), timeout=5.0)\n",
            "pkg/other.py": "def f():\n    if timeout == 3:\n        pass\n",
            "pkg/conf.py": "READ_TIMEOUT: float = 2.5\n",
            "tests/test_legs.py": "def test_x():\n    run(timeout=9)\n",
        },
    )
    lines = value_lines._grep_value_lines(root, ["timeout"])
    found = sorted((ln.path, ln.line) for ln in lines)
    assert found == [("pkg/conf.py", 1), ("pkg/legs.py", 2)]


def _line(path, n=1, text=""):
    return value_lines._Line(path, n, text)


def test_one_clear_winner_per_file() -> None:
    a, b = SimpleNamespace(name="a"), SimpleNamespace(name="b")
    scored = [(3, 1, _line("x.py"), a), (2, 2, _line("y.py"), b)]
    assert value_lines._winners(scored) == [a]


def test_too_many_files_tying_at_the_top_anchor_nothing() -> None:
    scored = [(2, 0, _line(f"{i}.py"), SimpleNamespace(name=str(i))) for i in range(3)]
    assert value_lines._winners(scored) == []


def test_evidence_counts_question_words_in_a_line_or_name() -> None:
    nouns = ["fts", "search", "leg"]
    assert value_lines._evidence(nouns, "wait_for(ctx.fts.search(q), timeout=5.0)") == {"fts", "search"}
    assert value_lines._evidence(nouns, "_safe_fts_search") == {"fts", "search"}


_APP = "def settings():\n    return dict(max_facet_size=30)\n"
_NO_VALUE = "def settings():\n    return {}\n"
_PAD = "a();" * 600
# Every word of the question, each in another statement than the number.
_SCATTERED = f"function f() {{ facet(); size(); editor(); {_PAD} return {{maxDepth: 9}}; }}\n"
_READABLE = "function f() {\n  return {maxFacetSize: 9};\n}\n"
_GENERATED = "src/__generated__/limits.js"


def _one_line(value: str) -> str:
    return f"function f() {{ {_PAD} {value}; {_PAD} }}\n"


async def _led(factory, session, repo_id, tmp_path, app, path, text, name="f") -> list[dict]:
    from repowise.core.persistence.models import WikiSymbol

    _git_repo(tmp_path, {"pkg/app.py": app, path: text})
    rows = (("pkg/app.py", "settings", 2), (path, name, text.count("\n")))
    for file_path, name, end in rows:
        session.add(
            WikiSymbol(
                repository_id=repo_id,
                file_path=file_path,
                symbol_id=f"{file_path}::{name}",
                name=name,
                qualified_name=name,
                kind="function",
                signature=name,
                start_line=1,
                end_line=end,
                language="python" if file_path.endswith(".py") else "javascript",
            )
        )
    await session.flush()
    ctx = SimpleNamespace(path=str(tmp_path), session_factory=factory)
    hits = [{"target_path": "docs.py", "score": 1.0}]
    question = "What is the max facet size of the editor?"
    hits = await value_lines.value_line_anchor_hits(ctx, session, repo_id, question, set(), hits)
    hits[0].setdefault("page_type", "file_page")
    await _hydrate_symbols_for_hits(session, repo_id, hits, ctx=ctx, question=question)
    return hits


@pytest.mark.parametrize(
    ("app", "path", "text", "leads"),
    [
        (_APP, "static/editor.min.js", _SCATTERED, "pkg/app.py"),
        (_NO_VALUE, "static/editor.min.js", _SCATTERED, "docs.py"),
        # The only place that sets the value leads, wherever it is.
        (_NO_VALUE, _GENERATED, _one_line("return {maxFacetSize: 9}"), _GENERATED),
        (_NO_VALUE, "vendor/editor.js", _READABLE, "vendor/editor.js"),
        (_NO_VALUE, "scripts/limits.js", _READABLE, "scripts/limits.js"),
    ],
    ids=["own-code", "no-value", "generated", "vendored", "scripts"],
)
async def test_a_minified_line_counts_the_words_beside_its_number(
    factory, session, repo_id, tmp_path, app, path, text, leads
) -> None:
    hits = await _led(factory, session, repo_id, tmp_path, app, path, text)
    assert hits[0]["target_path"] == leads


@pytest.mark.parametrize(
    "value",
    [
        "return {maxFacetSize: 9000}",
        "maxFacetSize: number = 9000",
        '"maxFacetSize": {"type": "integer", "default": 9000}',
        '"maxFacetSize": {"minimum": 1, "description": "' + "x" * 95 + '", "default": 9000}',
        "return {maxDepth: 9, maxFacetSize: 9000}",
        f"facet.size = {{{'x: y, ' * 20}max: 9000}}",
        f"maxFacetSize = {' ' * 200}9000",
        # Another number beside as many of the words does not hide this one.
        f"maxFacetSize = 1; {_PAD} return {{maxFacetSize: 9000}}",
    ],
    ids=["plain", "annotated", "nested", "nested-after", "second", "name-before", "aligned", "tie"],
)
async def test_a_minified_line_is_served_as_the_part_that_sets_the_value(
    factory, session, repo_id, tmp_path, value
) -> None:
    text = _one_line(f"maxDepth = 1; {_PAD} {value}; {_PAD} maxAge = 2")
    hits = await _led(factory, session, repo_id, tmp_path, _NO_VALUE, _GENERATED, text)
    bodies, _ = _build_symbol_bodies(_gather_body_candidates(hits, "`f` sets it"), tmp_path)
    for shown in (hits[0]["symbols"][0]["source_excerpt"], bodies[0]["source"]):
        assert "9000" in shown
        assert "acet" in shown
        assert len(shown) < 1500
    assert bodies[0]["truncated"] is True
    assert bodies[0]["continuation"] == f"{_GENERATED}:1-1"
    assert "verified" not in bodies[0]


def test_tied_statements_are_all_shown_and_an_exponent_is_kept() -> None:
    text = f"maxFacetSize=1e-6; {_PAD} minFacetSize=1; {_PAD} maxDepth=4"
    parts = value_lines._statements(["facet", "size"], ["max", "min"], text, set())
    parts = [text[at] for at in parts]
    assert [p.rsplit(";", 1)[-1].strip() for p in parts] == ["maxFacetSize=1e-6", "minFacetSize=1"]


@pytest.mark.parametrize(
    ("chars", "lines", "continuation"), [(20, [1, 2], "f.js:3-4"), (500, [1, 4], "f.js:2-2")]
)
def test_a_body_with_a_cut_line_stays_marked_when_the_reply_shortens_it(
    chars, lines, continuation
) -> None:
    source = "a = 1\n... b = 2 ...\nc = 3\nd = 4"
    entry = {"path": "f.js", "name": "f", "lines": [1, 4], "source": source}
    entry |= {"truncated": True, "continuation": "f.js:2-2"}
    _cut_body(entry, chars, None)
    assert (entry["lines"], entry["truncated"]) == (lines, True)
    assert entry["continuation"] == continuation


def test_the_words_beside_a_number_count_when_the_function_name_has_them_too() -> None:
    text = f"editorFacet(){{maxDepth=1; {_PAD} maxFacetSize=9000}}"
    parts = value_lines._statements(["facet", "size"], ["max"], text, {"facet", "size"})
    assert [text[at].endswith("maxFacetSize=9000") for at in parts] == [True]


@pytest.mark.parametrize(
    "value",
    [
        f'"maxFacetSize": {{"description": "{"x" * 300}", "default": 9000}}',
        f"maxFacetSize{'_' * 90} = 9000",
    ],
    ids=["far-number", "long-name"],
)
async def test_a_minified_line_found_by_its_function_name_is_not_served_whole(
    factory, session, repo_id, tmp_path, value
) -> None:
    text = _one_line(value).replace("function f(", "function editorFacetSize(")
    hits = await _led(
        factory, session, repo_id, tmp_path, _NO_VALUE, _GENERATED, text, name="editorFacetSize"
    )
    assert hits[0]["target_path"] == _GENERATED
    bodies, _ = _build_symbol_bodies(_gather_body_candidates(hits, "`editorFacetSize`"), tmp_path)
    for shown in (hits[0]["symbols"][0]["source_excerpt"], bodies[0]["source"]):
        assert "maxFacetSize" in shown
        assert "9000" in shown
        assert len(shown) < 1500


def test_a_line_capped_body_with_a_cut_line_resumes_after_the_served_lines(tmp_path) -> None:
    lines = ["function f() {", f"  {_PAD} maxFacetSize = 9000;", *["  a();"] * 200, "}"]
    (tmp_path / "f.js").write_text("\n".join(lines) + "\n", encoding="utf-8")
    symbol = {"name": "f", "start_line": 1, "end_line": len(lines)}
    symbol["_statement"] = (2, "maxFacetSize = 9000;")
    bodies, _ = _build_symbol_bodies([(0, 0, 1, "f.js", symbol)], tmp_path)
    served = bodies[0]["lines"][1]
    assert served < len(lines)
    assert bodies[0]["continuation"] == f"f.js:{served + 1}-{len(lines)}"


@pytest.mark.parametrize(
    "text",
    ["max" * 100_000, "max:" + "a " * 100_000, "max" + " " * 200_000],
    ids=["letters", "words", "spaces"],
)
def test_a_long_line_without_a_number_is_searched_in_linear_time(text) -> None:
    started = time.perf_counter()
    assert value_lines._statements(["facet"], ["max"], text, set()) == []
    assert time.perf_counter() - started < 5


def test_a_question_without_a_value_word_is_untouched() -> None:
    hits = [{"target_path": "a.py", "score": 3.0}]
    ctx = SimpleNamespace(path="/nowhere")
    out = asyncio.run(value_lines.value_line_anchor_hits(ctx, None, "r", "How does X work?", set(), hits))
    assert out is hits


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        (
            "How does update rebuild the graph, and does it re-resolve imports and calls?",
            ["How does update rebuild the graph", "does it re-resolve imports and calls"],
        ),
        (
            "How does the cache store answers and how long is the cache TTL?",
            ["How does the cache store answers", "how long is the cache TTL"],
        ),
        ("How does the CORS middleware handle preflight requests?", []),
        ("How does the Timeout class handle the pool and what is its default?", []),
    ],
)
def test_split_clauses(question, expected) -> None:
    assert clauses.split_clauses(question) == expected


def test_a_later_clause_file_joins_below_the_top_three(monkeypatch) -> None:
    hits = [{"target_path": f"f{i}.py", "score": 5.0 - i} for i in range(5)]
    clause_hit = {"target_path": "resolve.py", "page_type": "file_page", "score": 9.0}

    async def top(clause, ctx, scope, exclude_spec):
        return clause_hit

    monkeypatch.setattr(clauses, "_clause_top", top)
    q = "How does update rebuild the graph, and does it re-resolve imports and calls?"
    out = asyncio.run(clauses.cover_clauses(q, hits, None, scope=None, exclude_spec=None))
    assert [h["target_path"] for h in out[:5]] == ["f0.py", "f1.py", "f2.py", "resolve.py", "f3.py"]
    assert out[3]["score"] == hits[2]["score"]


def test_a_single_clause_question_is_untouched(monkeypatch) -> None:
    async def top(*a, **k):
        raise AssertionError("no clause retrieval for one clause")

    monkeypatch.setattr(clauses, "_clause_top", top)
    hits = [{"target_path": "a.py", "score": 1.0}]
    q = "How does the CORS middleware handle preflight requests?"
    assert asyncio.run(clauses.cover_clauses(q, hits, None, scope=None, exclude_spec=None)) is hits


def test_a_compound_answer_citing_no_file_for_a_later_clause_is_held_at_medium() -> None:
    from repowise.server.mcp_server.tool_answer.confidence import _grade_answer
    from repowise.server.mcp_server.tool_answer.payload import _held_at_medium_note

    hits = [
        {"target_path": "graph.py", "score": 6.0, "summary": "update rebuild graph", "symbols": [{"name": "rebuild", "_matched": True}]},
        {"target_path": "cli.py", "score": 3.0},
        {"target_path": "resolvers.py", "score": 3.0, "_clause": "does it re-resolve imports and calls"},
    ]

    def grade(citations):
        return _grade_answer(
            question="How does update rebuild the graph, and does it re-resolve imports and calls?",
            question_ids=set(),
            answer_text="`rebuild` in graph.py re-traverses the changed files and rebuilds the graph.",
            hits=hits,
            citations=citations,
            symbol_bodies=[],
            served_named_body=False,
            dominance="gap",
            uncovered=[],
        )

    held = grade(["graph.py"])
    assert held.confidence == "medium"
    assert held.clauses_unanswered == ("does it re-resolve imports and calls",)
    assert "re-resolve imports" in _held_at_medium_note(held)
    assert grade(["graph.py", "resolvers.py"]).confidence == "high"


def test_cover_clauses_marks_the_clause_file_it_served(monkeypatch) -> None:
    hits = [{"target_path": f"f{i}.py", "score": 5.0 - i} for i in range(5)]

    async def top(clause, ctx, scope, exclude_spec):
        return {"target_path": "f1.py", "page_type": "file_page"}

    monkeypatch.setattr(clauses, "_clause_top", top)
    q = "How does update rebuild the graph, and does it re-resolve imports and calls?"
    out = asyncio.run(clauses.cover_clauses(q, hits, None, scope=None, exclude_spec=None))
    assert [h["target_path"] for h in out] == [h["target_path"] for h in hits]
    assert out[1]["_clause"] == "does it re-resolve imports and calls"


def test_a_failed_clause_retrieval_costs_only_that_clause(monkeypatch) -> None:
    hits = [{"target_path": f"f{i}.py", "score": 5.0 - i} for i in range(5)]

    async def top(clause, ctx, scope, exclude_spec):
        if "aliases" in clause:
            raise RuntimeError("leg down")
        return {"target_path": "flags.py", "page_type": "file_page"}

    monkeypatch.setattr(clauses, "_clause_top", top)
    q = "How does cobra pick a subcommand, how are flags parsed, and how are aliases matched?"
    out = asyncio.run(clauses.cover_clauses(q, hits, None, scope=None, exclude_spec=None))
    assert out[3]["target_path"] == "flags.py"
    assert out[3]["_clause"] == "how are flags parsed"
