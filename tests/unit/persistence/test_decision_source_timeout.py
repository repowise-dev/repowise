"""One slow decision source costs only itself, in the run and in the store."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from repowise.core.analysis.decision_extractor import DecisionExtractor
from repowise.core.analysis.decisions.records import ExtractedDecision
from repowise.core.decision_lanes import DecisionLanePlan, run_decision_lanes
from repowise.core.persistence.crud import list_decisions
from repowise.core.pipeline.persist import persist_analysis
from repowise.core.pipeline.phases import analysis
from tests.unit.persistence.helpers import insert_repo

_TITLES = {"adr": "Store amounts as integers", "pr": "Retry a failed webhook from a queue"}


def _finds(source: str) -> Any:
    async def run(_self: DecisionExtractor) -> list[ExtractedDecision]:
        text = f"{_TITLES[source]} because sums drift otherwise."
        return [
            ExtractedDecision(
                title=_TITLES[source],
                decision=text,
                rationale=text,
                source=source,
                source_quote=text,
                source_text=text,
                evidence_file="docs/adr/0001.md" if source == "adr" else None,
                evidence_commits=["a" * 40] if source == "pr" else [],
            )
        ]

    return run


async def _finds_nothing(_self: DecisionExtractor) -> list[ExtractedDecision]:
    return []


async def _hangs(_self: DecisionExtractor) -> list[ExtractedDecision]:
    await asyncio.sleep(60)
    raise AssertionError("the source was not stopped")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / ".repowise").mkdir()
    # The session source would read the developer's own transcripts.
    (tmp_path / ".repowise" / "config.yaml").write_text(
        "decisions:\n  sources:\n    session: false\n", encoding="utf-8"
    )
    (tmp_path / "docs" / "adr").mkdir(parents=True)
    (tmp_path / "docs" / "adr" / "0001.md").write_text("# Integers\n", encoding="utf-8")
    for name in (
        "scan_inline_markers",
        "mine_git_archaeology",
        "mine_comment_archaeology",
        "scan_conventions",
    ):
        monkeypatch.setattr(DecisionExtractor, name, _finds_nothing)
    monkeypatch.setattr(DecisionExtractor, "discover_adrs", _finds("adr"))
    monkeypatch.setattr(DecisionExtractor, "mine_pr_bodies", _finds("pr"))
    return tmp_path


def _inputs() -> SimpleNamespace:
    return SimpleNamespace(
        graph_builder=SimpleNamespace(graph=lambda: None),
        git_meta_map={},
        parsed_files=[],
        source_map={},
    )


async def _extract(repo: Path, messages: list[tuple[str, str]] | None = None) -> Any:
    progress = SimpleNamespace(
        on_message=lambda level, text: (messages if messages is not None else []).append(
            (level, text)
        ),
        on_phase_start=lambda *_a: None,
        on_item_done=lambda *_a: None,
        on_phase_done=lambda *_a: None,
    )
    return await analysis._run_decision_extraction(
        repo, llm_client=object(), progress=progress, **vars(_inputs())
    )


def _slow_prs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(DecisionExtractor, "mine_pr_bodies", _hangs)
    monkeypatch.setattr(analysis, "DECISION_EXTRACTION_TIMEOUT_SECS", 0.2)


async def _persist(session: Any, repo_id: str, repo: Path, report: Any) -> None:
    result = SimpleNamespace(
        decision_report=report,
        dead_code_report=None,
        doc_drift_report=None,
        health_report=None,
        git_metadata_list=[],
        repo_path=repo,
    )
    await persist_analysis(result, session, repo_id)


async def _stored(session: Any, repo_id: str) -> dict[str, str]:
    session.expire_all()
    rows = await list_decisions(session, repo_id, include_proposed=True)
    return {row.title: row.status for row in rows}


async def test_the_finished_sources_are_kept_and_the_slow_one_is_named(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_prs(monkeypatch)
    messages: list[tuple[str, str]] = []

    report = await _extract(repo, messages)

    assert [d.title for d in report.decisions] == [_TITLES["adr"]]
    assert report.failures == {"pr": "stopped at the 0.2 s limit"}
    warnings = [text for level, text in messages if level == "warning"]
    assert len(warnings) == 1
    assert "pull requests failed" in warnings[0] and "0.2 s limit" in warnings[0]


async def test_a_timeout_inside_a_source_is_not_called_the_limit(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def provider_timed_out(_self: DecisionExtractor) -> list[ExtractedDecision]:
        raise TimeoutError("read timed out")

    monkeypatch.setattr(DecisionExtractor, "mine_pr_bodies", provider_timed_out)

    assert (await _extract(repo)).failures == {"pr": "TimeoutError: read timed out"}


async def test_a_second_init_keeps_the_stored_decisions_of_a_stopped_source(
    repo: Path, monkeypatch: pytest.MonkeyPatch, async_session: Any
) -> None:
    repo_id = (await insert_repo(async_session)).id
    await _persist(async_session, repo_id, repo, await _extract(repo))
    first = await _stored(async_session, repo_id)
    assert set(first) == set(_TITLES.values())

    _slow_prs(monkeypatch)
    await _persist(async_session, repo_id, repo, await _extract(repo))

    assert await _stored(async_session, repo_id) == first


async def test_an_update_keeps_them_and_leaves_the_lane_pending(
    repo: Path, monkeypatch: pytest.MonkeyPatch, session_factory: Any
) -> None:
    async with session_factory() as session:
        repo_id = (await insert_repo(session)).id
        await _persist(session, repo_id, repo, await _extract(repo))
        await session.commit()
        first = await _stored(session, repo_id)

    _slow_prs(monkeypatch)
    outcome = await run_decision_lanes(
        session_factory,
        repo_id,
        repo,
        DecisionLanePlan(("pr", "comment"), calls=2),
        provider=object(),
        inputs=_inputs(),
    )

    assert outcome.still_pending == ("pr",)
    async with session_factory() as session:
        assert await _stored(session, repo_id) == first
