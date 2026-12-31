"""A docs update over an unchanged graph shape applies page summaries without a model call."""

from __future__ import annotations

import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import repowise.core.generation.knowledge_graph as gen_kg
from repowise.cli.commands.update_cmd import command as upd_cmd
from repowise.cli.commands.update_cmd.options import UpdateRun
from repowise.core.analysis.knowledge_graph import KnowledgeGraphResult


def test_patched_graph_gets_page_summaries_without_layer_naming(monkeypatch):
    async def _no_model(*_a, **_k):
        raise AssertionError("layer naming must not run on a patched graph")

    monkeypatch.setattr(gen_kg, "enrich_knowledge_graph", _no_model)
    kg = KnowledgeGraphResult(
        nodes=[{"id": "file:src/a.py", "filePath": "src/a.py", "summary": "Floor."}],
        layers=[{"id": "layer:core", "name": "Core", "description": "Named."}],
    )
    run = SimpleNamespace(
        knowledge_graph_result=kg, knowledge_graph_shape_unchanged=True, degraded=[], timings=None
    )
    page = SimpleNamespace(target_path="src/a.py", summary="Page summary.", page_type="file_page")

    upd_cmd._enrich_knowledge_graph(run, SimpleNamespace(generated_pages=[page]))

    assert run.knowledge_graph_result.nodes[0]["summary"] == "Page summary."
    assert run.knowledge_graph_result.layers[0]["name"] == "Core"
    assert run.degraded == []


def test_unchanged_shape_with_no_moved_node_still_takes_this_runs_page(monkeypatch, tmp_path):
    """The refresh moved no node, but the changed file's page was rewritten."""

    async def _no_model(*_a, **_k):
        raise AssertionError("layer naming must not run on an unchanged shape")

    monkeypatch.setattr(gen_kg, "enrich_knowledge_graph", _no_model)
    stored = KnowledgeGraphResult(
        nodes=[{"id": "file:src/a.py", "filePath": "src/a.py", "summary": "Floor."}],
    )
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / "knowledge-graph.json").write_text(
        json.dumps(stored.to_dict()), encoding="utf-8"
    )
    run = SimpleNamespace(
        knowledge_graph_result=None,
        knowledge_graph_shape_unchanged=True,
        repo_path=tmp_path,
        state={"knowledge_graph": {"fingerprint": "abc"}},
        degraded=[],
        timings=None,
    )
    page = SimpleNamespace(target_path="src/a.py", summary="Page summary.", page_type="file_page")

    upd_cmd._enrich_knowledge_graph(run, SimpleNamespace(generated_pages=[]))
    assert run.knowledge_graph_result is None

    upd_cmd._enrich_knowledge_graph(run, SimpleNamespace(generated_pages=[page]))
    assert run.knowledge_graph_result.nodes[0]["summary"] == "Page summary."
    assert run.knowledge_graph_result.fingerprint == "abc"


@pytest.mark.parametrize(
    ("working_tree_only", "shape_unchanged", "failure", "rendered_from"),
    [
        (False, True, None, None),
        (False, False, "boom", {}),
        # Same shape, but the changed file's own node was not refreshed.
        (False, True, "boom", {}),
        (True, True, None, None),
        (True, False, None, {}),
    ],
)
def test_no_page_is_rendered_from_an_outdated_graph(
    monkeypatch, working_tree_only, shape_unchanged, failure, rendered_from
):
    """``None`` is the stored file, ``{}`` is no graph."""

    def _refresh(*args):
        assert not working_tree_only
        args[-1].extend([failure] if failure else [])

    monkeypatch.setattr(upd_cmd, "_refresh_knowledge_graph", _refresh)
    monkeypatch.setattr(upd_cmd, "_kg_unchanged", lambda *_a: (shape_unchanged,) * 2)
    run = UpdateRun.__new__(UpdateRun)
    run.__dict__.update(
        dict.fromkeys(
            ["repo_path", "parsed_files", "graph_builder", "repo_structure", "git_meta_map", "dead_code_report", "git_decay_map", "exclude_patterns", "timings"]
        ),
        state={},
        file_diffs=[],
        degraded=[],
        working_tree_only=working_tree_only,
        config=SimpleNamespace(generation_changed=False),
        wiki_rebuild=False,
        index_only=True,
    )

    upd_cmd._refresh_knowledge_graph_stage(run)

    assert run.kg_data == rendered_from
    assert run.degraded == ([f"Knowledge graph refresh: {failure}"] if failure else [])


@pytest.mark.parametrize(
    ("generation_changed", "wiki_rebuild", "index_only", "stops"),
    [(True, False, True, True), (False, True, False, True), (False, True, True, False)],
)
def test_a_whole_wiki_is_not_paid_for_without_its_graph(
    monkeypatch, generation_changed, wiki_rebuild, index_only, stops
):
    monkeypatch.setattr(
        upd_cmd, "_refresh_knowledge_graph", lambda *args: args[-1].append("boom")
    )
    monkeypatch.setattr(upd_cmd, "_kg_unchanged", lambda *_a: (False, False))
    run = MagicMock(
        state={},
        file_diffs=[],
        degraded=[],
        timings=None,
        working_tree_only=False,
        config=SimpleNamespace(generation_changed=generation_changed),
        wiki_rebuild=wiki_rebuild,
        index_only=index_only,
    )

    with pytest.raises(RuntimeError, match="boom") if stops else nullcontext():
        upd_cmd._refresh_knowledge_graph_stage(run)


@pytest.mark.parametrize(("outdated", "stamped"), [(False, "new"), (True, "old")])
def test_pages_rendered_without_the_graph_do_not_settle_a_renderer_change(
    monkeypatch, tmp_path, outdated, stamped
):
    monkeypatch.setattr(upd_cmd, "_current_renderer_fingerprint", lambda *_a: "new")
    for name in ("record_wiki_rebuilt", "stamp_extractor_claims", "_advance_content_baseline"):
        monkeypatch.setattr(upd_cmd, name, lambda *_a, **_k: None)
    run = MagicMock(
        repo_path=tmp_path,
        state={"renderer_fingerprint": "old"},
        head="abc",
        content_snapshot=None,
        knowledge_graph_result=None,
        knowledge_graph_outdated=outdated,
        config=SimpleNamespace(
            traversal_changed=False, generation_changed=False, curr_dependency_fps={}
        ),
    )
    run.timings.totals = {}

    upd_cmd._save_docs_state(run, MagicMock(failed_steps=[], db_total_pages=1))

    assert run.state["renderer_fingerprint"] == stamped
