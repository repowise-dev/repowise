"""The name-document leg: one BM25 document per file, of the names it defines.

A file whose names together fit a question ranks above files sharing one word
with it, whether or not it has a page; test files, deleted files and files
outside a scope never come back.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import update

from repowise.core.persistence.models import GraphNode, Page, WikiSymbol
from repowise.server.mcp_server import _answer_pipeline
from repowise.server.mcp_server._name_documents import (
    build_name_index,
    doc_words,
    name_document_pages,
    rank_name_documents,
)
from tests.unit.server.mcp.test_filename_leg import _NOW, _page

# path -> symbol names. Only the first file's names, taken together, spell
# "persist symbols for an incremental update"; each distractor shares a word.
_FILES = {
    "app/persistence/symbol_store.py": ["upsert_symbols", "delete_symbols_for_file", "persist"],
    "app/cli/update_command.py": ["run_update"],
    "app/models/symbol.py": ["Symbol"],
    "tests/persistence/test_symbol_store.py": [
        "test_upsert_symbols_persists",
        "test_persist_symbols_incremental_update",
    ],
}
_QUESTION = "how does an incremental update persist symbols"
_TARGET = "app/persistence/symbol_store.py"


def _rows() -> list[tuple[str, str, str, str, str]]:
    return [(p, n, "", f"{n}()", "") for p, names in _FILES.items() for n in names]


def test_doc_words_split_identifiers_and_keep_repeats():
    assert doc_words("GitIndexer.index_repo") == ["git", "indexer", "index", "repo"]
    assert doc_words("HTTPServerPool") == ["http", "server", "pool"]
    assert doc_words("") == []


def test_a_file_whose_names_fit_together_ranks_above_one_sharing_a_word():
    index = build_name_index(sorted(_FILES), _rows())
    ranked = [p for p, _ in rank_name_documents(index, _QUESTION, 10)]
    # The test file spells the question too; the origin filter drops it later.
    assert ranked[0] in {_TARGET, "tests/persistence/test_symbol_store.py"}
    assert ranked.index(_TARGET) < ranked.index("app/cli/update_command.py")
    assert ranked.index(_TARGET) < ranked.index("app/models/symbol.py")


def test_a_long_question_scores_only_its_rarest_words():
    index = build_name_index(sorted(_FILES), _rows())
    pasted = _QUESTION + " " + " ".join(f"word{i}" for i in range(200))
    assert rank_name_documents(index, pasted, 3) == rank_name_documents(index, _QUESTION, 3)


def test_rank_honours_scope_and_an_empty_index():
    index = build_name_index(sorted(_FILES), _rows())
    assert {p for p, _ in rank_name_documents(index, _QUESTION, 10, scope="app/cli")} == {
        "app/cli/update_command.py"
    }
    assert rank_name_documents(build_name_index([], []), _QUESTION, 10) == []


def test_symbols_of_an_unknown_file_are_ignored():
    index = build_name_index(["a.py"], [("gone.py", "persist_symbols", "", "", "")])
    assert rank_name_documents(index, "persist symbols", 5) == []


async def _seed(session, rid: str) -> None:
    for i, (path, names) in enumerate(_FILES.items()):
        session.add(
            GraphNode(
                id=f"nd{i}",
                repository_id=rid,
                node_id=path,
                node_type="file",
                language="python",
                symbol_count=len(names),
                created_at=_NOW,
            )
        )
        for j, name in enumerate(names):
            session.add(
                WikiSymbol(
                    id=f"nds{i}_{j}",
                    repository_id=rid,
                    file_path=path,
                    symbol_id=f"{path}::{name}",
                    name=name,
                    qualified_name=name,
                    kind="function",
                    signature=f"def {name}()",
                    start_line=1,
                    end_line=2,
                    docstring="",
                    visibility="public",
                    is_async=False,
                    complexity_estimate=1,
                    language="python",
                    parent_name=None,
                    created_at=_NOW,
                    updated_at=_NOW,
                )
            )
    # One paged file, so pages and pageless rows meet in one result.
    session.add(_page(rid, "app/models/symbol.py", 0))
    await session.commit()


@pytest.fixture
async def ctx(session, repo_id, factory, tmp_path):
    await _seed(session, repo_id)
    return SimpleNamespace(session_factory=factory, path=str(tmp_path))


async def _paths(ctx, question: str = _QUESTION, **kw) -> list[tuple[str, str]]:
    rows = await name_document_pages(ctx, question, max_files=8, **kw)
    return [(r["target_path"], r["page_type"]) for r in rows]


@pytest.mark.asyncio
async def test_leg_serves_production_files_paged_or_not(ctx):
    rows = await _paths(ctx)
    assert rows[0] == (_TARGET, "file")
    assert ("app/models/symbol.py", "file_page") in rows
    assert all(not p.startswith("tests/") for p, _ in rows)


@pytest.mark.asyncio
async def test_leg_skips_graph_nodes_that_are_not_files(ctx, session, repo_id):
    session.add(
        GraphNode(
            id="ndx",
            repository_id=repo_id,
            node_id="framework:persistence",
            node_type="file",
            language="",
            symbol_count=0,
            created_at=_NOW,
        )
    )
    await session.commit()
    assert "framework:persistence" not in [p for p, _ in await _paths(ctx, "persistence")]


@pytest.mark.asyncio
async def test_a_timed_out_build_is_taken_over_not_repeated(ctx, monkeypatch):
    import asyncio

    from repowise.server.mcp_server import _name_documents

    calls = []
    real = _name_documents.build_name_index

    def slow(paths, rows):
        calls.append(1)
        import time

        time.sleep(0.3)
        return real(paths, rows)

    monkeypatch.setattr(_name_documents, "build_name_index", slow)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(name_document_pages(ctx, _QUESTION, max_files=8), timeout=0.05)
    assert (await _paths(ctx))[0] == (_TARGET, "file")
    assert calls == [1]


@pytest.mark.asyncio
async def test_a_failed_build_is_built_again(ctx, monkeypatch):
    from repowise.server.mcp_server import _name_documents

    real = _name_documents.build_name_index
    calls = []

    def flaky(paths, rows):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("transient")
        return real(paths, rows)

    monkeypatch.setattr(_name_documents, "build_name_index", flaky)
    with pytest.raises(RuntimeError):
        await name_document_pages(ctx, _QUESTION, max_files=8)
    assert (await _paths(ctx))[0] == (_TARGET, "file")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_a_build_failing_after_its_caller_timed_out_is_built_again(ctx, monkeypatch):
    import asyncio
    import threading

    from repowise.server.mcp_server import _name_documents

    real = _name_documents.build_name_index
    calls = []
    started = threading.Event()
    release = threading.Event()

    def flaky(paths, rows):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            release.wait(5)
            raise RuntimeError("transient")
        return real(paths, rows)

    monkeypatch.setattr(_name_documents, "build_name_index", flaky)
    question = asyncio.ensure_future(name_document_pages(ctx, _QUESTION, max_files=8))
    # The build runs in a thread; wait until it is really in flight before
    # timing the question out, so the timeout cannot land before it starts.
    assert await asyncio.to_thread(started.wait, 5)
    question.cancel()
    with pytest.raises(asyncio.CancelledError):
        await question

    repo_id, (_, build) = next(iter(_name_documents._BUILDS.items()))
    release.set()
    # The build outlives its caller; await it rather than guessing a sleep.
    with pytest.raises(RuntimeError, match="transient"):
        await build
    await asyncio.sleep(0)
    assert repo_id not in _name_documents._BUILDS

    assert (await _paths(ctx))[0] == (_TARGET, "file")
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_leg_drops_a_deleted_file(ctx, session, repo_id):
    session.add(_page(repo_id, _TARGET, 1))
    await session.commit()
    await session.execute(
        update(Page).where(Page.target_path == _TARGET).values(freshness_status="tombstone")
    )
    await session.commit()
    assert _TARGET not in [p for p, _ in await _paths(ctx)]


@pytest.mark.asyncio
async def test_leg_keeps_to_its_scope_and_ignores_stopword_questions(ctx):
    assert [p for p, _ in await _paths(ctx, scope="app/cli")] == ["app/cli/update_command.py"]
    assert await _paths(ctx, "how does it work") == []


@pytest.mark.asyncio
async def test_hybrid_retrieve_fuses_the_leg(setup_mcp, session):
    await _seed(session, setup_mcp)
    from repowise.server.mcp_server._helpers import _resolve_repo_context

    hits = await _answer_pipeline.hybrid_retrieve(_QUESTION, await _resolve_repo_context(None))
    row = next(h for h in hits if h["page_id"] == f"file:{_TARGET}")
    assert "names" in row["_sources"]
    assert _answer_pipeline.retrieval_legs().get("names") == "ok"
