"""An init writes its analysis rows once.

The ANALYSIS checkpoint writes dead code, health, decisions and the analysed
symbol complexity before generation. The final persist wrote all of them again
from the same reports, which on a large repo took as long as the checkpoint
itself and appended a second, identical health snapshot. It writes them only
when the checkpoint did not land.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.cli.commands.init_cmd.persistence import persist_result
from repowise.core.ingestion import GraphBuilder


def _result(*, analysis_persisted: bool) -> SimpleNamespace:
    return SimpleNamespace(
        repo_name="r",
        index_persisted_incrementally=True,
        analysis_persisted_incrementally=analysis_persisted,
        graph_builder=GraphBuilder(),
        parsed_files=[],
        file_infos=[],
        generated_pages=[],
        tech_stack=None,
        vector_store=None,
        dead_code_report=None,
        health_report=SimpleNamespace(metrics=[], findings=[]),
        decision_report=None,
        git_metadata_list=[],
        knowledge_graph_result=None,
        authoritative_page_types=set(),
        preserved_page_ids=set(),
    )


@pytest.mark.parametrize(
    ("analysis_persisted", "writes"), [(True, []), (False, ["symbols", "analysis"])]
)
async def test_the_final_persist_writes_analysis_only_without_a_checkpoint(
    tmp_path, monkeypatch, analysis_persisted, writes
):
    calls: list[str] = []

    async def _symbols(*_a: object, **_k: object) -> None:
        calls.append("symbols")

    async def _analysis(*_a: object, **_k: object) -> None:
        calls.append("analysis")

    monkeypatch.setattr("repowise.core.pipeline.persist.persist_symbol_analysis", _symbols)
    monkeypatch.setattr("repowise.core.pipeline.persist_analysis", _analysis)
    repo_path = tmp_path / "repo"
    repo_path.mkdir()

    await persist_result(_result(analysis_persisted=analysis_persisted), repo_path)

    assert calls == writes


def test_the_run_result_carries_whether_the_analysis_checkpoint_landed() -> None:
    from repowise.core.pipeline.orchestrator import PipelineResult

    # A caller with no resume controller persists everything, as before.
    assert PipelineResult.__dataclass_fields__["analysis_persisted_incrementally"].default is False
