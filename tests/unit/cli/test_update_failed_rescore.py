"""What `repowise update` owes and says when the re-score that stands in for the changed
files' own health pass fails."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.cli.commands.update_cmd import command, persistence
from repowise.cli.commands.update_cmd.persistence import run_decay_health_rescore
from repowise.core.pipeline.incremental import rescore
from repowise.core.pipeline.incremental.rescore import LeftOutPass


async def _fails(*_args, **_kwargs):
    raise RuntimeError("no memory")


def _left_out(analyze) -> LeftOutPass:
    diffs = [SimpleNamespace(path="a.py", old_path=None, status="modified")]
    return LeftOutPass(diffs, "base", {}, {"a.py"}, [], analyze)


def _rescore(tmp_path: Path, left_out: LeftOutPass | None) -> tuple[dict, list[str], list[str]]:
    state, failed, degraded = {"health_analyzer_version": 7}, [], []
    done = run_decay_health_rescore(
        tmp_path,
        object(),
        [],
        [],
        left_out=left_out,
        failed_steps=failed,
        degraded=degraded,
        state=state,
    )
    assert done is False
    return state, failed, degraded


def test_a_failed_rescore_scores_the_changed_files_and_stays_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored: list[object] = []

    async def _store(_repo_path, _left_out, report, *_rest):
        stored.append(report)

    monkeypatch.setattr(persistence, "rescore_health_from_store", _fails)
    monkeypatch.setattr(rescore, "_store_left_out", _store)
    report = SimpleNamespace(incomplete=frozenset())

    state, failed, degraded = _rescore(tmp_path, _left_out(lambda: report))

    assert stored == [report]
    assert state == {"health_analyzer_version": 0}
    assert (failed, degraded) == ([], [])


def test_changed_files_no_pass_could_score_are_owed_and_named_in_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken():
        raise RuntimeError("no parser")

    monkeypatch.setattr(persistence, "rescore_health_from_store", _fails)

    state, failed, degraded = _rescore(tmp_path, _left_out(_broken))

    assert state == {"health_analyzer_version": 0}
    assert failed == ["Health analysis"]
    assert degraded == ["Health analysis: the changed files were not all scored"]


def test_a_failed_rescore_without_a_left_out_pass_changes_no_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(persistence, "rescore_health_from_store", _fails)
    assert _rescore(tmp_path, None) == ({"health_analyzer_version": 7}, [], [])


def test_the_left_out_pass_keeps_the_blame_the_stored_rows_lose(tmp_path: Path) -> None:
    from repowise.core.pipeline.phases.git import (
        drop_transient_git_signals,
        transient_git_signals,
    )

    rows = {"a.py": {"commit_count_total": 3, "blame_index": object()}}
    kept = transient_git_signals(rows)
    assert kept  # the fixture names a transient field
    asked: list[dict] = []

    def _analyze(**kwargs):
        asked.append(kwargs)
        return "health", None

    run = SimpleNamespace(
        repo_path=tmp_path,
        git_meta_map=rows,
        base_ref="base",
        file_diffs=[SimpleNamespace(path="a.py", old_path=None, status="modified")],
    )
    left_out = command._left_out_health(run, {"a.py"}, _analyze)
    drop_transient_git_signals(list(rows.values()))

    assert left_out.analyze() == "health"
    [call] = asked
    assert call["dead_code"] is False
    assert transient_git_signals(call["git_meta_map"]) == kept
    assert transient_git_signals(rows) == {"a.py": {}}
    assert (left_out.blame, left_out.measured, left_out.departed) == (kept, {"a.py"}, [])
