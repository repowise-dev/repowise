"""Server reads preserve ingestion's decision for test-shaped production paths."""

import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from repowise.core.persistence import batches
from repowise.core.persistence.models import (
    ExternalSystem,
    GitMetadata,
    GraphEdge,
    GraphNode,
    Page,
    WikiSymbol,
)
from repowise.server._test_flags import file_test_flags
from repowise.server.mcp_server import (
    _answer_pipeline,
    _edit_sites,
    _enclosing,
    _entry_trace,
    _flow_path,
    _graph_utils,
    _line_hits,
    _symbol_facts,
    get_answer,
    search_codebase,
    tool_search_symbols,
)
from repowise.server.mcp_server._prose_symbols import search_symbols_by_terms
from repowise.server.mcp_server.tool_answer import (
    answer,
    concept_names,
    origin,
    pointers,
    symbols,
    value_lines,
)
from repowise.server.mcp_server.tool_flows import _entry_node
from repowise.server.mcp_server.tool_risk.directives import ChangeTests, _tests_to_update
from repowise.server.mcp_server.tool_search import ranking, tool
from repowise.server.mcp_server.tool_search.concept_lift import definition_lifts
from repowise.server.mcp_server.tool_search_symbols import search_symbols_single
from repowise.server.mcp_server.tool_why.loading import _defining_files
from repowise.server.services import c4_builder, coupling

_TARGET = "core/test_selection.py"
_CALLER = "core/test_runner.py"
_SUPPORT = "conftest.py"
_TEST = "checks/verify.py"
_MISSING = "core/test_unindexed.py"
_FILES = {_TARGET: False, _CALLER: False, _SUPPORT: True, _TEST: True}


@pytest.fixture
async def indexed(setup_mcp, session, factory, tmp_path):
    """Only file nodes carry the ingestion flag, as in a persisted graph."""
    for path, stored in _FILES.items():
        name = "choose_subset" if path == _TARGET else "run_cases"
        sid = f"{path}::{name}"
        attrs = dict(
            repository_id=setup_mcp,
            file_path=path,
            name=name,
            kind="function",
            language="python",
            start_line=1,
            end_line=2,
        )
        session.add_all(
            [
                GraphNode(
                    repository_id=setup_mcp,
                    node_id=path,
                    node_type="file",
                    language="python",
                    is_test=stored,
                ),
                GraphNode(node_id=sid, node_type="symbol", **attrs),
                WikiSymbol(symbol_id=sid, qualified_name=name, **attrs),
            ]
        )
        if path != _TARGET:
            session.add(
                GraphEdge(
                    repository_id=setup_mcp,
                    edge_type="calls",
                    source_node_id=sid,
                    target_node_id=f"{_TARGET}::choose_subset",
                    call_lines_json="[2]",
                )
            )
    await session.commit()
    return SimpleNamespace(path=tmp_path, session_factory=factory, id=setup_mcp)


async def test_one_batch_preserves_false_support_and_missing(indexed, session, monkeypatch):
    execute = AsyncMock(wraps=session.execute)
    monkeypatch.setattr(session, "execute", execute)
    flags = await file_test_flags(session, indexed.id, [*_FILES, _TARGET, _MISSING])
    assert flags == _FILES
    assert not flags.is_test(_TARGET) and not flags.is_test_material(_TARGET)
    assert not flags.is_test(_SUPPORT) and flags.is_test_material(_SUPPORT)
    assert flags.is_test(_TEST) and flags.is_test_material(_TEST)
    assert flags.is_test(_MISSING) and flags.is_test_material(_MISSING)
    assert not flags.is_test("core/worker.py")
    execute.assert_awaited_once()


@pytest.mark.parametrize("language", ["", "unknown"])
async def test_a_file_only_an_edge_names_keeps_the_path_rule(indexed, session, language):
    """Its stored ``False`` is a default: ingestion never classified it."""
    for path in ("tests/helpers/data.py", "assets/data.py"):
        session.add(
            GraphNode(
                repository_id=indexed.id, node_id=path, node_type="file", language=language
            )
        )
    await session.flush()
    flags = await file_test_flags(session, indexed.id)
    assert flags["tests/helpers/data.py"] is True
    assert flags["assets/data.py"] is False


async def test_a_long_path_list_is_read_in_pieces(indexed, session, monkeypatch):
    monkeypatch.setattr(batches, "_IN_CLAUSE_CHUNK", 3)
    execute = AsyncMock(wraps=session.execute)
    monkeypatch.setattr(session, "execute", execute)
    paths = [*(f"src/absent{i}.py" for i in range(5)), *_FILES]
    assert await file_test_flags(session, indexed.id, paths) == _FILES
    assert execute.await_count == 3


async def test_search_ranking_survives_a_failed_flag_lookup(session, monkeypatch):
    monkeypatch.setattr(ranking, "file_test_flags", AsyncMock(side_effect=RuntimeError("locked")))
    flags, _origins = await ranking._file_ranking_data(session, "repo", [{"target_path": _TEST}])
    assert flags == {}
    assert flags.is_test_material("tests/test_x.py")


async def test_search_keeps_production_score_without_health_metrics(indexed, session, monkeypatch):
    paths = [_TARGET, "core/worker.py", _SUPPORT, _TEST, _MISSING]
    now = datetime.now(UTC)
    for path in paths:
        session.add(
            Page(
                id=f"file_page:{path}",
                repository_id=indexed.id,
                page_type="file_page",
                target_path=path,
                title="Scheduling",
                content="Scheduling",
                created_at=now,
                updated_at=now,
                source_hash="seed",
                model_name="mock",
                provider_name="mock",
            )
        )
    await session.commit()

    async def retrieve(*args, **kwargs):
        return [
            {
                "page_id": f"file_page:{p}",
                "page_type": "file_page",
                "title": "Scheduling",
                "relevance_score": 1.0,
                "snippet": "Scheduling",
            }
            for p in paths
        ]

    monkeypatch.setattr(tool, "_fused_retrieve", retrieve)
    result = await search_codebase(
        "background job scheduling", mode="concept", kind="implementation"
    )
    assert [r["path"] for r in result["results"]] == [_TARGET, "core/worker.py"]
    ranked = await tool._rank_concept_pages(
        indexed, await retrieve(), "background job scheduling", indexed.id, None
    )
    scores = {r["target_path"]: r["relevance_score"] for r in ranked}
    assert scores[_TARGET] == scores["core/worker.py"] > scores[_MISSING]
    result = await search_codebase("where are the fixtures", mode="concept", kind="test")
    assert {r["path"] for r in result["results"]} == {_SUPPORT, _TEST, _MISSING}


@pytest.mark.parametrize(
    ("question", "key"),
    [
        ("Who calls choose_subset?", "graph_callers"),
        ("Which module wires in the scheduling helpers at startup?", "graph_neighbors"),
    ],
)
async def test_answer_keeps_target_and_production_callers(indexed, monkeypatch, question, key):
    async def retrieve(question, ctx):
        return [{"page_id": f"file_page:{_TARGET}", "score": 3.0, "_sources": {"fts"}}]

    async def hydrate(hits, ctx, *, scope=None):
        for hit in hits:
            hit.update(
                target_path=_TARGET,
                page_type="file_page",
                title="Scheduling",
                summary="Scheduling helpers.",
                snippet="",
            )
        return hits

    monkeypatch.setattr(answer, "_hybrid_retrieve", retrieve)
    monkeypatch.setattr(answer, "_hydrate_hits", hydrate)
    monkeypatch.setattr(answer, "_resolve_provider_for_answer", lambda _p: None)
    monkeypatch.setenv("REPOWISE_ANSWER_DISABLE_CACHE", "1")
    result = await get_answer(question)
    rows = result[key]
    assert {r["file"]: bool(r.get("test")) for r in rows} == {
        _CALLER: False,
        _SUPPORT: False,
        _TEST: True,
    }
    assert rows[-1]["file"] == _TEST


async def test_why_keeps_only_the_production_definition(indexed):
    assert await _defining_files(indexed, indexed.id, "Why run_cases?") == [
        {"name": "run_cases", "path": _CALLER, "line": 1}
    ]


@pytest.mark.parametrize("prose", [False, True])
async def test_symbol_kind_uses_owning_file(indexed, prose):
    async def search(kind):
        if prose:
            return await search_symbols_by_terms(indexed, ["run", "cases"], 10, kind=kind)
        return await search_symbols_single(indexed, "run_cases", 10, kind=kind)

    assert {r["file"] for r in await search("implementation")} == {_CALLER}
    assert {r["file"] for r in await search("test")} == {_SUPPORT, _TEST}
    if prose:
        scores = {r["file"]: r["score"] for r in await search(None)}
        assert scores[_CALLER] == scores[_SUPPORT] > scores[_TEST]


async def test_edit_set_lists_production_calls_before_support_and_tests(indexed, session):
    for path in _FILES:
        file = indexed.path / path
        file.parent.mkdir(parents=True, exist_ok=True)
        code = (
            "def choose_subset():\n    return 1\n"
            if path == _TARGET
            else ("def run_cases():\n    return choose_subset()\n")
        )
        file.write_text(code, encoding="utf-8")
    node = await session.scalar(select(GraphNode).where(GraphNode.name == "choose_subset"))
    result = await _edit_sites.reference_edit_set(session, indexed.id, indexed.path, node)
    calls = [r["path"] for r in result["sites"] if r["kind"] == "call"]
    assert calls == [_CALLER, _TEST, _SUPPORT]
    served = await search_codebase("choose_subset", mode="symbol")
    assert served["lines"] and "_is_test" not in json.dumps(served)


async def test_flow_prefers_production_entry_and_skips_test_bridges(indexed, session):
    entry = await _entry_node(session, indexed.id, "run_cases", None)
    assert entry.file_path == _CALLER
    flags = await file_test_flags(session, indexed.id, _FILES)
    for middle in (_TARGET, _SUPPORT, _TEST, _MISSING):
        adj = {"a.py": [middle], middle: ["a.py", "b.py"], "b.py": [middle]}
        path = _flow_path._bfs_path(adj, "a.py", "b.py", 2, flags)
        assert bool(path) == (middle == _TARGET)
        assert _flow_path._is_plumbing(middle, flags) == (middle != _TARGET)


async def test_flow_trace_walks_through_a_production_file_named_like_a_test(indexed, session):
    sid = "core/app.py::start"
    session.add_all(
        [
            GraphNode(repository_id=indexed.id, node_id=sid, node_type="symbol", name="start"),
            *(
                GraphEdge(
                    repository_id=indexed.id,
                    edge_type="calls",
                    source_node_id=sid,
                    target_node_id=f"{path}::run_cases",
                    resolution_origin="import_scoped",
                    confidence=confidence,
                )
                for path, confidence in ((_TEST, 1.0), (_CALLER, 0.9))
            ),
        ]
    )
    await session.flush()
    assert await _graph_utils.bfs_trace(session, indexed.id, sid, 1) == [
        sid,
        f"{_CALLER}::run_cases",
    ]


async def test_enclosing_names_cover_files_stored_as_production(indexed, session):
    ranges = await _enclosing.enclosing_ranges(session, indexed.id, _FILES)
    assert set(ranges) == {_TARGET, _CALLER}


async def test_symbol_splits_and_value_lines(indexed, session):
    flags = await file_test_flags(session, indexed.id, _FILES)
    rows = [SimpleNamespace(name="limit", file_path=p) for p in [*_FILES, _MISSING]]
    assert symbols._split_definitions(rows, flags) == {"limit": sorted([_CALLER, _TARGET])}
    with _line_hits.scan_flags(flags):
        production = _line_hits.production_only([{"path": p} for p in _FILES])
        assert [r["path"] for r in production] == [_TARGET, _CALLER]
    for path in _FILES:
        file = indexed.path / path
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text("timeout = 5\n")
    subprocess.run(["git", "init", "-q"], cwd=indexed.path, check=True)
    subprocess.run(["git", "add", "."], cwd=indexed.path, check=True)
    lines = value_lines._grep_value_lines(indexed.path, ["timeout"], flags)
    assert {ln.path for ln in lines} == {_TARGET, _CALLER}
    result = await search_codebase(r"^timeout = \d+")
    assert {row["path"] for row in result["lines"]} == {_TARGET, _CALLER}
    assert all("_is_test" not in row for row in result["lines"])


async def test_risk_uses_file_flags_for_js_importers(indexed, session):
    paths = {"core/live.test.ts": False, "checks/suite.ts": True}
    for path, stored in paths.items():
        session.add(
            GraphNode(
                repository_id=indexed.id, node_id=path, language="typescript", is_test=stored
            )
        )
    await session.flush()
    importers = {*paths, "extra.test.ts"}
    tests = ChangeTests(
        importers={"source.ts": importers},
        flags=await file_test_flags(session, indexed.id, importers),
    )
    rows = _tests_to_update(["source.ts"], tests, {}, None)
    assert {r["path"] for r in rows} == {"checks/suite.ts", "extra.test.ts"}


async def test_context_and_coupling_follow_file_nodes(indexed, session):
    for path in [*_FILES, _MISSING]:
        session.add(
            ExternalSystem(
                repository_id=indexed.id,
                name=path,
                ecosystem="pypi",
                declared_in=path,
                category="service",
            )
        )
    session.add(
        GitMetadata(
            repository_id=indexed.id,
            file_path=_TARGET,
            co_change_partners_json=json.dumps(
                [{"path": p, "count": 2} for p in (_TEST, _MISSING)]
            ),
        )
    )
    await session.flush()
    _, names = await c4_builder._external_views(session, indexed.id, context_only=True)
    assert set(names) == {_TARGET, _CALLER}
    model = await coupling._build(session, indexed.id)
    assert not model.is_test(_TARGET)
    assert model.is_test(_TEST)
    assert model.is_test(_MISSING)


async def test_issue_files_prefer_stored_production_definition(indexed, session):
    assert await tool_search_symbols._defining_files(session, indexed.id, ["run_cases"]) == [
        _CALLER
    ]


async def test_concept_lifts_use_owning_file_flags(indexed):
    question = "where is run cases implemented"
    hits = await _answer_pipeline._safe_symbol_search(indexed, question, pageless=True)
    assert {hit.page_id.partition(":")[2]: hit.is_test for hit in hits} == {
        _CALLER: False,
        _TEST: True,
        _SUPPORT: True,
    }
    assert [key.partition(":")[2] for key in definition_lifts(question, hits)] == [_CALLER]


@pytest.mark.parametrize(("path", "suffix"), [(_CALLER, ""), (_TEST, ", 1 in tests")])
async def test_caller_fact_without_health_uses_file_flag(indexed, session, path, suffix):
    edge = await session.scalar(
        select(GraphEdge).where(GraphEdge.source_node_id == f"{path}::run_cases")
    )
    edge.resolution_origin = "import_scoped"
    await session.flush()
    fact = await _symbol_facts._caller_fact(session, indexed.id, f"{_TARGET}::choose_subset")
    assert fact == f"1 resolved caller{suffix}"


async def test_answer_lookups_keep_the_production_definition(indexed, session):
    """Each lookup that keeps only shipped code reads the file's flag, not its name."""
    assert await _entry_trace.symbols_named(session, indexed.id, "run_cases") == [
        f"{_CALLER}::run_cases"
    ]
    for edge in await session.scalars(select(GraphEdge)):
        edge.resolution_origin, edge.confidence = "import_scoped", 0.9
    await session.flush()
    into = await _entry_trace.call_path(
        session, indexed.id, f"{_TARGET}::choose_subset", upstream=True
    )
    assert len(into) == 1 and _CALLER in into[0]
    assert await concept_names.concept_defining_files(
        session, indexed.id, "how does run cases work"
    ) == [_CALLER]

    ask = SimpleNamespace(repo_id=indexed.id, exclude_spec=None)
    subject = await origin._behaviour_subject(session, ask, "when did it run cases", [], None)
    assert subject == ("run_cases", [_CALLER], "symbol")

    rows, flags = await pointers._named_rows(indexed, {"run_cases"})
    named = [(None, "run_cases", "run_cases()", True)]
    anchors = pointers.anchor_names(
        named, rows, set(), set(), lambda _p: None, lambda _r: (1, 2), flags
    )
    assert anchors == {"run_cases()": f"{_CALLER}:1-2"}
