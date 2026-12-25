"""get_answer keeps and quotes the document section that holds what was asked."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import select

import repowise.server.mcp_server as mcp_mod
import repowise.server.mcp_server.tool_answer.answer as answer_mod
from repowise.core.ingestion import document_sections
from repowise.core.ingestion.document_extractors import document_extractors
from repowise.core.ingestion.traverser import FileTraverser
from repowise.core.persistence.database import get_session
from repowise.core.persistence.models import Page
from repowise.server.mcp_server import get_answer
from repowise.server.mcp_server._answer_pipeline import demote_noise_hits
from repowise.server.mcp_server.tool_answer.confidence import (
    _agreement_dominant,
    dominance_reason,
    uncovered_terms,
)
from repowise.server.mcp_server.tool_answer.passages import best_passage, quote_section
from tests.unit.server.mcp.test_document_search import _seed_page

QUESTION = "when does support for an old release end"


def _hit(path: str, score: float, coverage: float, kind: str = "file_page") -> dict:
    return {
        "page_id": f"{kind}:{path}",
        "page_type": kind,
        "target_path": path,
        "score": score,
        "_coverage": coverage,
    }


def _section(path: str, score: float, coverage: float) -> dict:
    return _hit(path, score, coverage, "document_section")


CODE = [_hit(f"src/{n}.py", 3.0 - i / 10, 0.2) for i, n in enumerate("abcdef")]
LANGUAGES = {h["target_path"]: "python" for h in CODE}


def _ranked(*sections: dict, question: str = QUESTION) -> list[str]:
    hits = sorted([dict(h) for h in (*CODE, *sections)], key=lambda h: -h["score"])
    languages = LANGUAGES | {s["target_path"]: "markdown" for s in sections}
    out = demote_noise_hits(hits, question, is_why=False, languages=languages)
    assert len(out) == len(hits)  # nothing is dropped
    return [h["target_path"] for h in out]


def test_a_section_that_holds_the_question_keeps_a_place_among_code():
    assert _ranked(_section("docs/lts.md", 2.95, 0.6)).index("docs/lts.md") == 1


def test_a_low_scored_section_is_still_among_the_three_a_reply_quotes():
    assert _ranked(_section("docs/lts.md", 1.0, 0.6)).index("docs/lts.md") == 2


@pytest.mark.parametrize("score, place", [(3.5, 1), (3.7, 0)])
def test_a_section_leads_only_well_above_the_best_code(score, place):
    assert _ranked(_section("docs/lts.md", score, 0.6)).index("docs/lts.md") == place


def test_a_question_keeps_one_section():
    ranked = _ranked(_section("docs/a.md", 2.8, 0.6), _section("docs/b.md", 2.7, 0.9))
    assert ranked.index("docs/a.md") == 2
    assert ranked.index("docs/b.md") == len(CODE) + 1


@pytest.mark.parametrize(
    "path, coverage",
    [
        ("docs/lts.md", 0.4),  # shares some words only
        ("CHANGELOG.md", 0.9),
        (".claude/skills/release/SKILL.md", 0.9),
        ("tests/data/README.md", 0.9),
        ("vendor/lib/README.md", 0.9),
    ],
)
def test_other_sections_stay_below_every_code_file(path, coverage):
    assert _ranked(_section(path, 5.0, coverage)).index(path) == len(CODE)


def test_a_section_holding_less_than_a_code_file_stays_below():
    code = [_hit("src/a.py", 3.0, 0.8), _hit("src/b.py", 2.0, 0.1)]
    hits = [_section("docs/lts.md", 4.0, 0.6), *code]
    languages = LANGUAGES | {"docs/lts.md": "markdown"}
    out = demote_noise_hits(hits, QUESTION, is_why=False, languages=languages)
    assert [h["target_path"] for h in out] == ["src/a.py", "src/b.py", "docs/lts.md"]


def test_a_kept_section_changes_no_grade():
    code = [
        {**_hit("src/a.py", 3.0, 0.2), "_fts_rank": 0, "_vec_rank": 0, "summary": "old release"},
        {**_hit("src/b.py", 1.0, 0.1), "_fts_rank": 4, "_vec_rank": 4, "summary": "other"},
    ]
    kept = {**_section("docs/lts.md", 2.9, 0.6), "_kept_section": True, "summary": QUESTION}
    second = [code[0], kept, code[1]]
    assert dominance_reason(second) == dominance_reason(code) == "gap"
    assert _agreement_dominant(second) is _agreement_dominant(code) is True
    assert uncovered_terms(QUESTION, second) == uncovered_terms(QUESTION, code)
    # A document that leads agrees with the question's words, no more.
    level = [code[0], {**code[1], "score": 2.95, "_fts_rank": 0}]
    leading = [{**kept, "score": 9.0, "_fts_rank": 0, "_vec_rank": 0}, *level]
    assert dominance_reason(leading) is None and dominance_reason(level) is None


def test_a_clear_code_file_leads_a_section_scored_above_it():
    kept = {**_section("docs/lts.md", 9.0, 0.6), "_kept_section": True}
    clear, level = _hit("src/b.py", 1.0, 0.1), _hit("src/b.py", 2.95, 0.1)
    first = _hit("src/a.py", 3.0, 0.2)

    def order(hits):
        return [h["target_path"] for h in answer_mod._clear_code_first(hits)]

    assert order([kept, first, clear]) == ["src/a.py", "docs/lts.md", "src/b.py"]
    assert order([kept, first, level]) == ["docs/lts.md", "src/a.py", "src/b.py"]
    assert order([kept]) == ["docs/lts.md"]


def test_best_passage_is_the_part_about_the_question():
    filler = "Nothing of interest stands here.\n" * 20
    fact = "Support for a release will end six months after the next one."
    passage = best_passage(f"{filler}{fact}\n{filler}", QUESTION, 200)
    assert fact in passage and len(passage) <= 200
    # One long line is searched by sentence.
    assert fact in best_passage(filler.replace("\n", " ") + fact, QUESTION, 200)
    assert best_passage("short", QUESTION, 200) == "short"


def test_a_quote_carries_the_lines_of_the_live_file(tmp_path):
    (tmp_path / "docs").mkdir()
    doc = tmp_path / "docs" / "lts.md"
    doc.write_bytes(b"# LTS\r\n\r\n## Schedule\r\n\r\nSupport ends\r\nafter six months.\r\n")
    hit = {"target_path": "docs/lts.md", "heading_trail": ["LTS", "Schedule"]}
    quote_section(hit, "## Schedule\n\nSupport ends\nafter six months.", QUESTION, tmp_path)
    assert hit["_passage"] == {
        "section": "LTS > Schedule",
        "lines": [5, 6],
        "text": "Support ends\nafter six months.",
    }
    # Text the file no longer holds is quoted without lines.
    doc.write_text("rewritten\n", encoding="utf-8")
    quote_section(hit, "Support ends\nafter six months.", QUESTION, tmp_path)
    assert "lines" not in hit["_passage"]


class _Extractor:
    """Claims the formats a document plugin may: Repowise reads none of them itself."""

    extensions = frozenset({".pdf", ".docx", ".txt"})
    version = "1"


DOCUMENT = "# LTS\n\n## Schedule\n\nSupport for an old release will end after six months.\n"
FACT = "Support for an old release will end after six months."


@pytest.fixture
def ask(setup_mcp, monkeypatch, tmp_path):
    """get_answer over two code files and one document, indexed by the real sectioner."""
    monkeypatch.setattr(document_extractors, "_impls", {"test": _Extractor()})
    # The extractor runs in a spawned process, which a test's own class cannot reach.
    monkeypatch.setattr(document_sections, "read_source", lambda *_a, **_k: DOCUMENT.encode())
    monkeypatch.setattr(mcp_mod, "_repo_path", str(tmp_path))

    async def _run(name: str, *, score: float = 4.0, reply: str | None = None):
        path = f"guide/{name}"
        (tmp_path / "guide").mkdir()
        extracted = not name.endswith((".md", ".mdx"))
        (tmp_path / path).write_bytes(b"%PDF\x00\xff" if extracted else DOCUMENT.encode())
        code = ["alpha.py", "beta.py"]
        for file in code:
            (tmp_path / file).write_text("def run():\n    return 1\n", encoding="utf-8")
        files = list(FileTraverser(tmp_path).traverse())
        async with get_session(mcp_mod._session_factory) as session:
            repo_id = (await session.execute(select(Page.repository_id).limit(1))).scalar()
            parsed = [SimpleNamespace(file_info=f) for f in files]
            sections, _ = await document_sections.sync_document_sections_sql(
                session, repo_id, tmp_path, parsed
            )
            await session.commit()
        for file in code:
            await _seed_page(f"file_page:{file}", file, content="def run(): ...")
        ranked = [*((f"file_page:{file}", 3.0) for file in code), (sections[-1].id, score)]
        ranked.sort(key=lambda r: -r[1])

        async def _retrieve(question, ctx, **_):
            return [{"page_id": page_id, "score": s} for page_id, s in ranked]

        async def _languages(session, repo_id, rows):
            return {f.path: f.language for f in files}

        prompts: list[str] = []

        class _Provider:
            provider_name, model_name = "mock", "mock-1"

            async def generate(self, **kwargs):
                prompts.append(str(kwargs))
                return SimpleNamespace(content=reply)

        provider = _Provider() if reply else None
        monkeypatch.setattr(answer_mod, "_hybrid_retrieve", _retrieve)
        monkeypatch.setattr(answer_mod, "load_row_languages", _languages)
        monkeypatch.setattr(answer_mod, "_resolve_provider_for_answer", lambda _p: provider)
        return await get_answer(QUESTION), prompts

    return _run


@pytest.mark.asyncio
async def test_a_keyless_reply_leads_with_the_passage(ask):
    result, _ = await ask("lts.md", score=6.0)
    top = result["best_guesses"][0]
    assert top["file"] == "guide/lts.md"
    assert top["passage"] == {"section": "LTS > Schedule", "lines": [5, 5], "text": FACT}
    assert "why_relevant" not in top
    assert "guide/lts.md:5-5 in `passage`" in result["answer"]
    assert result["confidence"] == "low"


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["lts.md", "lts.mdx", "lts.pdf", "lts.docx", "lts.txt"])
async def test_every_document_format_is_kept_and_quoted_alike(ask, name):
    result, _ = await ask(name, score=1.0)
    assert [g["file"] for g in result["best_guesses"]] == [
        "alpha.py",
        "beta.py",
        f"guide/{name}",
    ]
    passage = result["best_guesses"][2]["passage"]
    assert passage["text"] == FACT
    # Extracted text has no lines in the file it came from.
    assert ("lines" in passage) is name.endswith((".md", ".mdx"))


@pytest.mark.asyncio
async def test_the_prompt_holds_the_section_text(ask):
    _, prompts = await ask("lts.md", reply="Six months later (guide/lts.md).")
    assert FACT in prompts[0]
