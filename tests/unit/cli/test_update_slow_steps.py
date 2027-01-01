"""The completion panel comes last and says where a slow update's time went."""

from __future__ import annotations

import io
import re
from pathlib import Path
from types import SimpleNamespace

import click
import pytest
from rich.console import Console

import repowise.cli.commands.update_cmd as update_package
import repowise.core.pipeline as pipeline_package
from repowise.cli.commands.update_cmd import command, reporting
from repowise.cli.commands.update_cmd.command import UpdateOutcome
from repowise.cli.commands.update_cmd.slow_steps import STEPS, slowest_steps
from repowise.cli.ui.brand import THEME


def _panel(monkeypatch, elapsed: float, graph_update: dict) -> str:
    out = io.StringIO()
    monkeypatch.setattr(reporting, "console", Console(file=out, width=200, theme=THEME))
    monkeypatch.setattr(reporting, "_slow_update_hint", lambda _elapsed: None)
    reporting.show_full_completion(
        generated_pages=[],
        decay_count=0,
        decisions_changed=0,
        provider=None,
        cost=0.0,
        tokens=0,
        elapsed=elapsed,
        steps={"run": elapsed, "rebuild": 60.0, "rebuild.graph": 41.0, "contracts": 3.0},
        graph_update=graph_update,
    )
    return out.getvalue()


def test_the_longest_steps_are_named_longest_first() -> None:
    line = slowest_steps(
        {
            "run": 200.0,
            "rebuild": 90.0,
            "rebuild.read": 10.0,
            "rebuild.traverse": 65.0,
            "rebuild.git": 2.0,
            "analysis.health": 20.0,
            "persist.health": 3.0,
            "render": 5.0,
        }
    )
    assert line == "reading and parsing files 1m 15s · code health 23.0s · writing documentation 5.0s"


def test_steps_too_short_to_matter_are_not_named() -> None:
    assert slowest_steps({"run": 61.0, "render": 0.9}) == ""


def test_every_named_row_is_one_the_update_times() -> None:
    folders = [Path(update_package.__file__).parent, Path(pipeline_package.__file__).parent]
    source = "\n".join(p.read_text(encoding="utf-8") for f in folders for p in f.rglob("*.py"))
    timed = set(re.findall(r'(?:timed\([\w.]+, |timings\.start\()"([\w.]+)"', source))
    named = [row for rows in STEPS.values() for row in rows]

    assert set(named) <= timed
    assert len(named) == len(set(named))


def test_a_slow_update_says_where_the_time_went(monkeypatch) -> None:
    printed = _panel(monkeypatch, 75.0, {"mode": "full", "reason": "no [parse] cache"})

    assert "building the graph 41.0s · routes and contracts 3.0s" in printed
    assert "no [parse] cache" in printed


def test_a_patched_graph_needs_no_reason(monkeypatch) -> None:
    printed = _panel(monkeypatch, 75.0, {"mode": "patch", "reason": "surface unchanged"})

    assert "Slowest steps" in printed
    assert "Graph rebuilt" not in printed


def test_a_quick_update_keeps_the_short_panel(monkeypatch) -> None:
    printed = _panel(monkeypatch, 12.0, {"mode": "full", "reason": "no parse cache"})

    assert "Slowest steps" not in printed
    assert "Graph rebuilt" not in printed


@pytest.mark.parametrize("embedding_fails", [False, True])
def test_the_panel_waits_for_the_last_step(tmp_path, monkeypatch, embedding_fails) -> None:
    from repowise.cli.commands import sources_cmd

    order: list[str] = []
    stored: list[dict] = []

    def update(_opts, run):
        run.show_completion = lambda: order.append("panel")
        order.append("vectors")
        if embedding_fails:
            raise click.ClickException("embedding failed")
        return UpdateOutcome.REGENERATED

    def sync(_repo, *, before=False):
        order.append("sources before" if before else "sources")

    monkeypatch.setattr(command, "_update_single_repo", update)
    monkeypatch.setattr(command, "_sync_workspace_entry", lambda *_a, **_k: order.append("entry"))
    monkeypatch.setattr(command, "_record_timings", lambda _repo, t: stored.append(t.totals))
    monkeypatch.setattr(sources_cmd, "sync_after_update", sync)

    if embedding_fails:
        with pytest.raises(click.ClickException):
            command.run_update(str(tmp_path), no_workspace=True)
        assert order == ["sources before", "vectors", "panel"]
    else:
        command.run_update(str(tmp_path), no_workspace=True)
        assert order == ["sources before", "vectors", "sources", "entry", "panel"]
    assert "run" in stored[0]


def test_the_index_only_panel_reads_the_finished_run(tmp_path, monkeypatch) -> None:
    shown: dict = {}
    monkeypatch.setattr(command, "show_index_only_completion", lambda **kw: shown.update(kw))
    monkeypatch.setattr(command, "_ladder_step", lambda _repo: None)
    monkeypatch.setattr(command, "_persisted_changed_paths", lambda _run: ["a.py"])
    decision = {"mode": "full", "reason": "no parse cache"}
    run = SimpleNamespace(
        repo_path=tmp_path,
        start=0.0,
        graph_builder=SimpleNamespace(incremental_graph_decision=decision),
        dead_code_report=None,
        persisted_git_meta={"a.py": {}},
        degraded=[],
        timings=SimpleNamespace(totals={"run": 70.0}),
    )
    pages = SimpleNamespace(pages=[1, 2], docs_mode="deterministic", docs_deferred=False)

    command._show_index_only_panel(run, pages)

    assert (shown["changed_count"], shown["git_files"], shown["pages_rendered"]) == (1, 1, 2)
    assert shown["template_wiki"] is True
    assert shown["steps"] == {"run": 70.0}
    assert shown["graph_update"] is decision
