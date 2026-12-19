"""``repowise next``, and the "Next" block ``repowise status`` prints.

Rendering is checked over a canned view; one test builds a real index so the
command's read path (store, repository lookup, loader) runs end to end.
"""

from __future__ import annotations

import asyncio
import datetime
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from repowise.cli.commands import next_cmd, status_cmd
from repowise.cli.commands.next_cmd import next_command
from repowise.core.analysis.actions.summary import summarize


def _action(n: int, tier: str, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"act_{n}",
        "rule": "fragile_file",
        "tier": tier,
        "horizons": ["week", "quarter"],
        "severity": "high",
        "title": title,
        "impact": f"Impact {n}.",
        "why": [{"label": "bug-fix commits", "value": str(n), "basis": "measured"}],
        "target": {"kind": "file", "path": f"src/f{n}.py", "symbol": None},
        "surface": "file",
        "effort": "M",
        "confidence": "high",
        "done_when": f"Done {n}.",
        "command": None,
        **extra,
    }


def _horizon(actions: list[dict[str, Any]], total: int | None = None) -> dict[str, Any]:
    by_tier: dict[str, int] = {}
    for a in actions:
        by_tier[a["tier"]] = by_tier.get(a["tier"], 0) + 1
    return {
        "actions": actions,
        "total": len(actions) if total is None else total,
        "hidden": 0,
        "by_tier": by_tier,
    }


def _view(week: list[dict], quarter: list[dict], **extra: Any) -> dict[str, Any]:
    horizons = {"week": _horizon(week), "quarter": _horizon(quarter)}
    # An agent has called the index unless a test says otherwise: past the connect step.
    extra["setup"] = {"agent_calls": 1, **extra.get("setup", {})}
    return {
        "status": "available",
        "anchor": "2026-09-28T12:00:00",
        "week_start": "2026-09-21T12:00:00",
        "context": {},
        "horizons": horizons,
        "summary": summarize(horizons, datetime.datetime(2026, 9, 28, 12)),
        "rules": [],
        "unavailable": {},
        **extra,
    }


@pytest.fixture
def canned(monkeypatch: pytest.MonkeyPatch):
    # No agent is wired unless a test says so; the probe reads every agent's config.
    monkeypatch.setattr(next_cmd, "_connected_agents", lambda root: ())

    def install(view: dict[str, Any] | None) -> None:
        monkeypatch.setattr(next_cmd, "load_view", lambda root, keep_setup=False: view)

    return install


def _run(*args: str) -> Any:
    return CliRunner().invoke(next_command, [*args, "--no-workspace"], catch_exceptions=False)


def test_prints_the_sentence_the_view_carries(canned, tmp_path: Path) -> None:
    view = _view([_action(1, "plan", "Do it")], [])
    view["summary"] = {"week": "Core wording, week.", "quarter": "Core wording, quarter."}
    canned(view)

    assert _run(str(tmp_path)).output.startswith("Core wording, week.")
    assert _run(str(tmp_path), "--horizon", "quarter").output.startswith("Core wording, quarter.")
    assert status_cmd._next_actions_lines(view)[0].endswith("Core wording, week.")


def test_a_view_without_a_summary_is_worded_by_core(canned, tmp_path: Path) -> None:
    view = _view([_action(1, "act_now", "Fix `a`")], [])
    del view["summary"]
    canned(view)

    out = _run(str(tmp_path)).output
    assert out.startswith("1 thing worth doing in the week to Sep 28, the last indexed commit, 1 of them now.")
    assert status_cmd._next_actions_lines(view)[0].endswith("1 of them now.")


def test_groups_by_tier_under_the_status_sentence(canned, tmp_path: Path) -> None:
    week = [
        _action(1, "act_now", "Rotate the key in `src/settings.py`"),
        _action(2, "plan", "Add tests around `src/core.py`", command="repowise coverage add x"),
        _action(3, "improve_signal", "Add a test coverage report"),
    ]
    canned(_view(week, week))

    out = _run(str(tmp_path)).output

    # The setup row leads by name, then the sentence and the work by tier.
    assert out.startswith("Finish setup first\n  - Add a test coverage report\n")
    assert out.count("Add a test coverage report") == 1
    assert "Improve what Repowise" not in out
    sentence = "2 things worth doing in the week to Sep 28, the last indexed commit"
    assert out.index("Add a test coverage report") < out.index(sentence)
    assert "1 of them now" in out
    assert out.index(sentence) < out.index("Now") < out.index("Worth planning")
    # Backticks are markup, not text.
    assert "Rotate the key in src/settings.py" in out
    assert "`" not in out
    assert "bug-fix commits: 2" in out
    assert "Done when: Done 2." in out
    assert "$ repowise coverage add x" in out


def test_falls_back_to_the_quarter_when_the_week_holds_no_work(canned, tmp_path: Path) -> None:
    canned(
        _view(
            [_action(1, "improve_signal", "Add a test coverage report")],
            [_action(2, "plan", "Delete 9 unused symbols")],
        )
    )

    out = _run(str(tmp_path)).output
    assert out.startswith("1 thing worth doing this quarter.")
    assert "Delete 9 unused symbols" in out

    # Asking for the week by name keeps it, and the sentence points at the quarter.
    out = _run(str(tmp_path), "--horizon", "week").output
    assert out.startswith("Finish setup first")
    assert "\nNothing needs you in the week to Sep 28" in out
    assert "1 thing is worth planning this quarter." in out
    assert "Delete 9 unused symbols" not in out


def test_all_widens_the_preview(canned, tmp_path: Path) -> None:
    rows = [_action(i, "plan", f"Task number {i}") for i in range(8)]
    canned(_view(rows, rows))

    out = _run(str(tmp_path)).output
    assert "Task number 4" in out and "Task number 5" not in out
    assert "Showing 5 of 8. --all shows up to 20." in out

    out = _run(str(tmp_path), "--all").output
    assert "Task number 7" in out
    assert "Showing" not in out


def test_the_footer_counts_the_setup_row_that_leads(canned, tmp_path: Path) -> None:
    """The header counts the leading setup row, so the footer counts it too."""
    rows = [_action(0, "improve_signal", "Add a test coverage report")]
    rows += [_action(i, "plan", f"Task number {i}") for i in range(1, 8)]
    canned(_view(rows, rows))

    out = _run(str(tmp_path)).output
    assert out.startswith("Finish setup first")
    assert "Task number 5" in out and "Task number 6" not in out
    assert "Showing 6 of 8. --all shows up to 20." in out


def test_json_dumps_the_raw_view(canned, tmp_path: Path) -> None:
    view = _view([_action(1, "act_now", "Fix `a`")], [], unavailable={"performance": "x"})
    canned(view)

    for flag in (("--json",), ("--format", "json")):
        result = _run(str(tmp_path), *flag)
        assert json.loads(result.stdout) == {**view, "onboarding": None}


def test_json_carries_the_onboarding_step_text_leads_with(canned, tmp_path: Path) -> None:
    """An agent reading --format json sees the same first step a person does."""
    canned(_view([_action(1, "act_now", "Fix `a`")], [], setup={"agent_calls": 0}))
    step = json.loads(_run(str(tmp_path), "--format", "json").stdout)["onboarding"]
    assert step == {
        "stage": "connect_agent",
        "rung": 2,
        "title": "Connect your coding agent",
        "impact": "No agent has called this index yet. Connect one, then ask it about this repo.",
        "command": "repowise agents add",
    }


def test_names_stores_the_index_predates(canned, tmp_path: Path) -> None:
    canned(_view([_action(1, "plan", "Do it")], [], unavailable={"security": "x", "performance": "y"}))

    out = _run(str(tmp_path)).output
    assert "Not in this index yet: performance, security." in out


def test_no_index_is_a_message_not_a_crash(tmp_path: Path) -> None:
    result = _run(str(tmp_path))
    assert result.exit_code == 0
    assert "No readable index here" in result.output

    result = _run(str(tmp_path), "--format", "json")
    assert json.loads(result.stdout) == {"repo": str(tmp_path.resolve()), "status": "unavailable"}


def test_status_carries_a_next_block_and_json_counts() -> None:
    view = _view(
        [_action(1, "improve_signal", "Add a report", rung=4)],
        [
            _action(2, "plan", "Split `src/big.py`"),
            _action(3, "improve_signal", "Add a report", rung=4),
        ],
    )

    lines = status_cmd._next_actions_lines(view)
    assert lines[0].endswith("1 thing is worth planning this quarter. 1 setup step to finish.")
    assert "src/big.py" in lines[1]
    assert status_cmd._next_actions_lines(None) == []

    summary = status_cmd._next_actions_summary(view)
    assert summary["week"] == {"total": 1, "by_tier": {"improve_signal": 1}}
    assert summary["quarter"]["by_tier"] == {"plan": 1, "improve_signal": 1}
    assert "actions" not in summary["quarter"]
    assert status_cmd._next_actions_summary(None) is None


def test_status_never_fails_on_the_actions_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(root: Path) -> None:
        raise RuntimeError("no such table")

    monkeypatch.setattr(next_cmd, "load_view", boom)
    assert status_cmd._load_actions(Path("/nowhere")) is None


async def _build_index(repo_path: Path) -> None:
    import git as gitpython

    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import upsert_repository
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import DeadCodeFinding, GitCommit

    gitpython.Repo.init(repo_path)
    repowise_dir = repo_path / ".repowise"
    repowise_dir.mkdir()
    engine = create_engine(f"sqlite+aiosqlite:///{repowise_dir / 'wiki.db'}")
    await init_db(engine)
    sf = create_session_factory(engine)
    try:
        async with get_session(sf) as session:
            repo = await upsert_repository(
                session, name="repo", local_path=str(repo_path), url="https://example.test/r"
            )
            anchor = datetime.datetime(2026, 9, 28, 12, 0, tzinfo=datetime.UTC)
            session.add(
                GitCommit(repository_id=repo.id, sha="head", author_name="Ada",
                          author_email="ada@x.io", committed_at=anchor, subject="chore: head")
            )  # fmt: skip
            session.add_all(
                DeadCodeFinding(repository_id=repo.id, kind="unused_export",
                                file_path="src/dead.py", symbol_name=f"f{i}", lines=10, confidence=0.9,
                                safe_to_delete=True)
                for i in range(3)
            )  # fmt: skip
            await session.commit()
    finally:
        await engine.dispose()


def test_reads_a_real_index(tmp_path: Path) -> None:
    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    asyncio.run(_build_index(repo_path))

    result = _run(str(repo_path), "--format", "json")
    view = json.loads(result.stdout)
    assert view["status"] == "available"
    rules = {a["rule"] for a in view["horizons"]["quarter"]["actions"]}
    assert "dead_code_batch" in rules

    out = _run(str(repo_path), "--horizon", "quarter").output
    assert "Worth planning" in out
    assert "unused" in out


def test_the_next_pointer_is_the_onboarding_step_then_the_list(tmp_path: Path, monkeypatch) -> None:
    from repowise.core.analysis.actions import setup

    monkeypatch.setattr(next_cmd, "_connected_agents", lambda _root: ())
    pointer = next_cmd.next_pointer(tmp_path)
    assert (pointer["title"], pointer["command"]) == (
        "Connect your coding agent",
        "repowise agents add",
    )
    assert next_cmd.pointer_line(pointer) == (
        "Next: Connect your coding agent: [cyan]repowise agents add[/cyan]"
    )
    # Configured, never called: restart it and ask, no command.
    monkeypatch.setattr(next_cmd, "_connected_agents", lambda _root: ("Codex",))
    pointer = next_cmd.next_pointer(tmp_path)
    assert pointer["command"] is None
    assert "Codex" in next_cmd.pointer_line(pointer) and "Restart it" in pointer["impact"]

    monkeypatch.setattr(setup, "agent_usage", lambda _root: {"agent_calls": 3})
    monkeypatch.setattr("repowise.core.git_hooks.sync_hook_installed", lambda _root: True)
    monkeypatch.setattr("repowise.core.index_scope.load_index_scope", lambda _root: None)
    assert next_cmd.next_pointer(tmp_path)["command"] == "repowise next"
    assert next_cmd.pointer_line(None) is None


def test_status_says_no_agent_has_called_with_the_connect_command(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    none = _view([], [], setup={"agent_calls": 0, "agent": {"state": "none", "configured": []}})
    line = status_cmd._agent_line(tmp_path, none)
    assert line is not None
    assert "No agent has called this index yet" in line and "repowise agents add" in line

    configured = _view(
        [], [], setup={"agent_calls": 0, "agent": {"state": "configured", "configured": ["Codex"]}}
    )
    line = status_cmd._agent_line(tmp_path, configured)
    assert "Restart it" in line and "Codex" in line and "repowise agents add" not in line

    called = _view(
        [], [], setup={"agent_calls": 3, "first_call_at": "2026-12-09T14:14:35Z", "agent": {"state": "called"}}
    )
    assert status_cmd._agent_line(tmp_path, called) == "[dim]Agent: 3 calls, the first on 2026-12-09[/dim]"
    assert status_cmd._agent_line(tmp_path, None) is None


def test_status_names_the_running_system_rung() -> None:
    sentry = {
        "rule": "plugin_suggested", "tier": "improve_signal", "rung": 5,
        "title": "Connect production errors from Sentry", "command": "repowise plugins add sentry",
    }
    line = status_cmd._running_line(_view([sentry], []))
    assert line == (
        "Running system: Connect production errors from Sentry ([bold]repowise plugins add sentry[/bold])"
    )
    done = _view([], [], setup={"rungs_done": [1, 2, 5]})
    assert status_cmd._running_line(done) == "[dim]Running system: connected[/dim]"
    assert status_cmd._running_line(_view([], [])) is None
    assert status_cmd._running_line(None) is None


def test_status_suggests_settings_only_once_unlocked(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / ".repowise").mkdir()
    monkeypatch.setattr(status_cmd, "suggested_for", lambda _root: ["one"])
    locked = _view([], [], setup={"unlocks": {"suggested_settings": False}})
    monkeypatch.setattr(status_cmd, "_load_actions", lambda _root: locked)
    assert not any("fits this repo" in line for line in status_cmd._closing_lines(tmp_path, None, None))

    unlocked = _view([], [], setup={"unlocks": {"suggested_settings": True}})
    monkeypatch.setattr(status_cmd, "_load_actions", lambda _root: unlocked)
    assert any("fits this repo" in line for line in status_cmd._closing_lines(tmp_path, None, None))


@pytest.mark.parametrize("outdated_schema", [False, True])
def test_reads_a_repo_local_index_after_the_folder_is_moved(
    tmp_path: Path, outdated_schema: bool
) -> None:
    original = tmp_path / "original"
    original.mkdir()
    asyncio.run(_build_index(original))
    if outdated_schema:
        # Reconciliation must finish before the relocated repository is read.
        with closing(sqlite3.connect(original / ".repowise" / "wiki.db")) as conn:
            conn.execute("ALTER TABLE health_file_metrics DROP COLUMN analyzed_commit")
    moved = tmp_path / "moved"
    original.rename(moved)

    result = _run(str(moved), "--format", "json")
    assert result.exit_code == 0, result.output
    view = json.loads(result.stdout)
    assert view["status"] == "available"
    assert "dead_code_batch" in {
        a["rule"] for a in view["horizons"]["quarter"]["actions"]
    }


@pytest.mark.parametrize("env_name", ["REPOWISE_DB_URL", "REPOWISE_DATABASE_URL"])
def test_a_configured_store_does_not_fall_back_to_another_repo(
    tmp_path: Path, monkeypatch, env_name: str
) -> None:
    indexed = tmp_path / "indexed"
    indexed.mkdir()
    asyncio.run(_build_index(indexed))
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv(env_name, f"sqlite:///{indexed}/.repowise/wiki.db")

    result = _run(str(other), "--format", "json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "unavailable"


def test_a_local_store_with_multiple_repositories_requires_an_exact_path(tmp_path: Path):
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import upsert_repository

    indexed = tmp_path / "indexed"
    indexed.mkdir()
    asyncio.run(_build_index(indexed))

    async def check():
        engine = create_engine(f"sqlite+aiosqlite:///{indexed}/.repowise/wiki.db")
        try:
            async with get_session(create_session_factory(engine)) as session:
                await upsert_repository(session, name="other", local_path=str(tmp_path / "other"))
                await session.commit()
        finally:
            await engine.dispose()
        # An exact match still wins in a multi-repository local store.
        async with repo_index_session(indexed) as opened:
            assert opened is not None
        moved = tmp_path / "moved"
        indexed.rename(moved)
        async with repo_index_session(moved) as opened:
            assert opened is None

    asyncio.run(check())


# -- setup steps -------------------------------------------------------------------


def test_prompt_setup_prints_the_finish_setup_prompt(tmp_path: Path) -> None:
    from repowise.core.agent_prompts import render_finish_setup

    result = _run(str(tmp_path), "--prompt", "setup")
    assert result.exit_code == 0
    assert result.output == render_finish_setup() + "\n"


def test_the_list_points_at_the_one_prompt_while_steps_are_shown(canned, tmp_path: Path) -> None:
    step = _action(1, "improve_signal", "Keep the index in sync on commit")
    canned(_view([step], [step], setup={"open": 1, "offer": None, "dismissed": False}))
    assert "repowise next --prompt setup" in _run(str(tmp_path)).output

    canned(_view([step], [step], setup={"open": 1, "offer": None, "dismissed": True}))
    assert "--prompt setup" not in _run(str(tmp_path)).output

    work = _action(2, "act_now", "Rotate the key")
    canned(_view([work], [work]))
    assert "--prompt setup" not in _run(str(tmp_path)).output


def test_a_real_index_lists_live_setup_steps_and_dismiss_stops_the_offer(tmp_path: Path) -> None:
    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    asyncio.run(_build_index(repo_path))

    view = json.loads(_run(str(repo_path), "--format", "json").stdout)
    week = view["horizons"]["week"]["actions"]
    sync = next(a for a in week if a["rule"] == "sync_hook_missing")
    assert sync["tier"] == "improve_signal" and sync["command"] == "repowise hook install"
    # Each row names its setup rung; the onboarding step leads with the agent rung.
    assert sync["rung"] == 1 and sync["view"] is None
    assert {a["rung"] for a in week if a["tier"] != "improve_signal"} <= {None}
    assert view["onboarding"]["stage"] == "connect_agent" and view["onboarding"]["rung"] == 2
    setup = view["setup"]
    assert setup["agent"]["state"] in ("none", "configured")
    assert 1 not in setup["rungs_done"]
    # The count is rungs, not rows: each rung with a row, and the agent until it calls.
    rungs = {a["rung"] for a in week if a["tier"] == "improve_signal" and a["rung"] in range(1, 6)}
    assert setup["open"] == len(rungs | {2})
    # No agent has called this index yet, so the pass is not offered.
    assert setup["offer"] is None and setup["dismissed"] is False
    stored = json.loads((repo_path / ".repowise" / "setup.json").read_text(encoding="utf-8"))
    assert stored["open"] == setup["open"] and stored["offer"] is None
    assert stored["agent"] == setup["agent"] and stored["rungs_done"] == setup["rungs_done"]

    result = _run(str(repo_path), "--dismiss", "setup")
    assert result.exit_code == 0 and "stop offering" in result.output
    view = json.loads(_run(str(repo_path), "--format", "json").stdout)
    assert view["setup"]["dismissed"] is True
    # The steps stay; only the offer goes.
    assert any(a["rule"] == "sync_hook_missing" for a in view["horizons"]["week"]["actions"])
    stored = json.loads((repo_path / ".repowise" / "setup.json").read_text(encoding="utf-8"))
    assert stored["dismissed"] is True


def test_dismiss_decisions_records_the_decline_and_refreshes_the_agent_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.cli import editor_setup
    from repowise.cli.helpers import repo_index_session
    from repowise.core.persistence.crud.analysis.setup_facts import decisions_seed_declined

    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    asyncio.run(_build_index(repo_path))
    refreshed: list[Path] = []
    monkeypatch.setattr(editor_setup, "refresh_agent_files", lambda p, _c: refreshed.append(p))

    async def declined() -> bool:
        async with repo_index_session(repo_path) as (session, repo_id):
            return await decisions_seed_declined(session, repo_id)

    assert asyncio.run(declined()) is False
    result = _run(str(repo_path), "--dismiss", "decisions", "--format", "json")
    assert json.loads(result.stdout)["decisions_seed"] == {"dismissed": True}
    result = _run(str(repo_path), "--dismiss", "decisions")
    assert result.exit_code == 0 and "--undismiss decisions" in result.output
    assert asyncio.run(declined()) is True
    # The agent files carry the offer, so they change now, not at the next update.
    assert refreshed == [repo_path, repo_path]

    result = _run(str(repo_path), "--undismiss", "decisions", "--format", "json")
    assert json.loads(result.stdout) == {
        "repo": str(repo_path),
        "decisions_seed": {"dismissed": False},
    }
    assert asyncio.run(declined()) is False
    assert refreshed == [repo_path] * 3


def test_dismiss_without_an_index_says_so(tmp_path: Path) -> None:
    result = _run(str(tmp_path), "--dismiss", "setup")
    assert result.exit_code == 0 and "No readable index" in result.output
    result = _run(str(tmp_path), "--dismiss", "decisions")
    assert result.exit_code == 0 and "No readable index" in result.output


def test_status_offers_the_agent_pass_once(tmp_path: Path) -> None:
    (tmp_path / ".repowise").mkdir()
    offered = _view([], [], setup={"open": 4, "offer": "finish_setup", "dismissed": False})

    line = status_cmd._setup_tail(tmp_path, offered)
    assert line is not None
    assert "4 setup steps left" in line and "repowise next --prompt setup" in line
    assert status_cmd._setup_tail(tmp_path, offered) is None

    fresh = tmp_path / "fresh"
    (fresh / ".repowise").mkdir(parents=True)
    quiet = _view([], [], setup={"open": 4, "offer": None, "dismissed": True})
    assert status_cmd._setup_tail(fresh, quiet) is None
    assert status_cmd._setup_tail(fresh, None) is None


@pytest.mark.parametrize(
    ("calls", "scope", "title", "command"),
    [
        (0, None, "Connect your coding agent", "$ repowise agents add"),
        (
            2,
            {"content_provenance": "template"},
            "Write the docs with a model",
            "$ repowise generate --dry-run",
        ),
        (2, {"content_provenance": "none"}, "Build the documentation", "$ repowise update --full"),
    ],
    ids=["no-agent-call", "built-from-code", "index-only"],
)
def test_the_onboarding_step_leads_by_name(
    canned, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, calls, scope, title, command
) -> None:
    import repowise.core.index_scope as index_scope

    monkeypatch.setattr(index_scope, "load_index_scope", lambda root: scope)
    work = [_action(1, "act_now", "Rotate the key in `src/settings.py`")]
    canned(_view(work, work, setup={"agent_calls": calls}))

    out = _run(str(tmp_path)).output
    assert out.startswith(f"Finish setup first\n  - {title}\n")
    assert out.index(command) < out.index("1 thing worth doing")


def test_the_docs_step_that_leads_is_not_listed_again(
    canned, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Pricing the docs leads; the docs row it stands for is not listed a second time."""
    import repowise.core.index_scope as index_scope

    monkeypatch.setattr(
        index_scope, "load_index_scope", lambda root: {"content_provenance": "template"}
    )
    docs = _action(
        0,
        "improve_signal",
        "Write the docs with a model",
        rule="docs_model_ready",
        command="repowise generate --provider claude_cli",
    )
    rows = [docs, _action(1, "improve_signal", "Add a test coverage report")]
    rows += [_action(i, "plan", f"Task number {i}") for i in range(2, 9)]
    canned(_view(rows, rows))

    out = _run(str(tmp_path)).output
    assert out.startswith("Finish setup first\n  - Write the docs with a model\n")
    assert out.count("Write the docs with a model") == 1
    assert "$ repowise generate --dry-run" in out
    assert "--provider claude_cli" not in out
    # The header counts the docs row, so the footer counts the step that stands for it.
    assert "Showing 6 of 9. --all shows up to 20." in out


def test_nothing_leads_once_setup_is_done(canned, tmp_path: Path) -> None:
    work = [_action(1, "act_now", "Rotate the key in `src/settings.py`")]
    canned(_view(work, work))
    assert _run(str(tmp_path)).output.startswith("1 thing worth doing")


def test_a_wired_agent_that_has_not_called_is_asked_not_connected_again(
    canned, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Right after init wired an agent, next says what the init panel says: ask it."""
    work = [_action(1, "act_now", "Rotate the key in `src/settings.py`")]
    agent = {"state": "configured", "configured": ["Claude Code", "VS Code"]}
    canned(_view(work, work, setup={"agent_calls": 0, "agent": agent}))

    out = _run(str(tmp_path)).output
    assert out.startswith("Finish setup first\n  - Ask your agent about this repo\n")
    assert "Connected: Claude Code, VS Code." in out
    assert "repowise agents add" not in out
    step = json.loads(_run(str(tmp_path), "--format", "json").stdout)["onboarding"]
    assert step["title"] == "Ask your agent about this repo" and step["command"] is None


# -- the head keeps every open rung in view ----------------------------------------


def _setup_row(n: int, rule: str, rung: int, title: str) -> dict[str, Any]:
    return _action(n, "improve_signal", title, rule=rule, rung=rung, command=f"repowise step {n}")


def test_the_head_keeps_the_first_row_of_every_open_rung(canned, tmp_path: Path) -> None:
    """Five findings fill the head as ranked; the running system still shows, depth folds."""
    work = [_action(i, "plan", f"Task number {i}") for i in range(1, 7)]
    setup = [
        _setup_row(10, "sync_hook_missing", 1, "Keep the index in sync on commit"),
        _setup_row(11, "coverage_found", 4, "Add the coverage report at `lcov.info`"),
        _setup_row(12, "coverage_stale", 4, "Refresh the test coverage report"),
        _setup_row(13, "plugin_suggested", 5, "Connect production errors from Sentry"),
        _setup_row(14, "settings_suggested", 7, "Apply suggested settings"),
        _setup_row(15, "distill_suggested", 7, "Turn on distill"),
    ]
    rows = work + setup
    canned(_view(rows, rows))

    out = _run(str(tmp_path)).output
    # The sync row leads; the findings keep their places in the head.
    assert out.startswith("Finish setup first\n  - Keep the index in sync on commit\n")
    assert "Task number 5" in out and "Task number 6" not in out
    # One row for each other open rung, under its rung in plain words.
    assert "Test coverage\n  - Add the coverage report at lcov.info" in out
    assert "Refresh the test coverage report" not in out
    assert "Connect the running system\n  - Connect production errors from Sentry" in out
    # Depth rows are one line.
    assert "Apply suggested settings" not in out and "Turn on distill" not in out
    assert "Tune · 2 ways to tune it: repowise next --all" in out
    assert out.index("Test coverage") < out.index("Connect the running system") < out.index("Tune")
    assert "Showing 8 of 12. --all shows up to 20." in out

    # --all lists every row, depth included, under its rung.
    out = _run(str(tmp_path), "--all").output
    assert "Refresh the test coverage report" in out
    assert "Tune\n  - Apply suggested settings" in out
    assert "ways to tune it" not in out


def test_the_head_still_fills_with_setup_rows_when_there_is_no_other_work(
    canned, tmp_path: Path
) -> None:
    setup = [
        _setup_row(1, "sync_hook_missing", 1, "Keep the index in sync on commit"),
        _setup_row(2, "docs_model_ready", 3, "Write the docs with a model"),
        _setup_row(3, "provider_missing", 3, "Set up answers"),
        _setup_row(4, "coverage_found", 4, "Add the coverage report"),
        _setup_row(5, "coverage_stale", 4, "Refresh the coverage report"),
        _setup_row(6, "plugin_suggested", 5, "Connect Postgres"),
        _setup_row(7, "plugin_suggested", 5, "Connect GitHub"),
    ]
    canned(_view(setup, setup))

    out = _run(str(tmp_path)).output
    for title in ("Set up answers", "Refresh the coverage report", "Connect Postgres"):
        assert title in out
    assert "Connect GitHub" not in out
    assert "Showing 6 of 7." in out


def test_json_rows_carry_rung_view_and_plugin(canned, tmp_path: Path) -> None:
    """The served row fields reach --format json unchanged."""
    row = {**_setup_row(1, "plugin_suggested", 5, "Connect Sentry"), "view": "repo.production"}
    row["plugin"] = "sentry"
    canned(_view([row], [row]))
    served = json.loads(_run(str(tmp_path), "--format", "json").stdout)
    first = served["horizons"]["week"]["actions"][0]
    assert (first["rung"], first["view"], first["plugin"]) == (5, "repo.production", "sentry")


# -- undo a dismissed pass, the workspace prompt -----------------------------------


def test_undismiss_offers_the_pass_again(tmp_path: Path) -> None:
    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    asyncio.run(_build_index(repo_path))
    state = repo_path / ".repowise" / "setup.json"

    assert "--undismiss setup" in _run(str(repo_path), "--dismiss", "setup").output
    assert json.loads(state.read_text(encoding="utf-8"))["dismissed"] is True

    result = _run(str(repo_path), "--undismiss", "setup")
    assert result.exit_code == 0 and "offer the setup pass here again" in result.output
    assert json.loads(state.read_text(encoding="utf-8"))["dismissed"] is False
    view = json.loads(_run(str(repo_path), "--format", "json").stdout)
    assert view["setup"]["dismissed"] is False

    result = _run(str(repo_path), "--undismiss", "setup", "--format", "json")
    assert json.loads(result.stdout) == {"repo": str(repo_path), "setup": {"dismissed": False}}
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "No readable index" in _run(str(empty), "--undismiss", "setup").output
    result = _run(str(empty), "--undismiss", "setup", "--format", "json")
    assert json.loads(result.stdout)["status"] == "unavailable"


def test_dismiss_and_undismiss_together_is_refused(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        next_command, [str(tmp_path), "--dismiss", "setup", "--undismiss", "setup"]
    )
    assert result.exit_code == 2 and "not both" in result.output


def test_prompt_setup_in_a_workspace_names_the_members_with_steps_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.agent_prompts import render_finish_setup_workspace
    from repowise.core.workspace.config import RepoEntry, WorkspaceConfig

    WorkspaceConfig(
        repos=[
            RepoEntry(path="api", alias="api", is_primary=True),
            RepoEntry(path="web", alias="web"),
            RepoEntry(path="docs", alias="docs"),
        ],
        default_repo="api",
    ).save(tmp_path)
    for name, open_steps, rungs in (("api", 0, []), ("web", 3, [1, 4, 7])):
        (tmp_path / name / ".repowise").mkdir(parents=True)
        (tmp_path / name / ".repowise" / "setup.json").write_text(
            json.dumps({"open": open_steps, "rungs_open": rungs}), encoding="utf-8"
        )
        (tmp_path / name / ".repowise" / "state.json").write_text("{}", encoding="utf-8")
    (tmp_path / "docs" / ".repowise").mkdir(parents=True)  # a config, no index
    monkeypatch.chdir(tmp_path)

    out = CliRunner().invoke(next_command, ["--prompt", "setup"], catch_exceptions=False).output
    assert out == render_finish_setup_workspace(["web"]) + "\n"
    # --repo names that member alone, so the agent still goes into its directory.
    out = CliRunner().invoke(
        next_command, ["--prompt", "setup", "--repo", "api"], catch_exceptions=False
    ).output
    assert out == render_finish_setup_workspace(["api"]) + "\n"
    # Run from elsewhere, members are named in full.
    monkeypatch.chdir(tmp_path / "docs")
    out = CliRunner().invoke(
        next_command, [str(tmp_path), "--prompt", "setup"], catch_exceptions=False
    ).output
    assert out == render_finish_setup_workspace([str(tmp_path / "web")]) + "\n"
    monkeypatch.chdir(tmp_path)
    # Every member says zero steps left: one line, not a pass over finished repos.
    # Only the agent rung (no row to work) or only depth rows left: not listed either.
    for answer in ('{"open": 0}', '{"open": 1, "rungs_open": []}', '{"open": 0, "rungs_open": [7]}'):
        (tmp_path / "web" / ".repowise" / "setup.json").write_text(answer, encoding="utf-8")
        out = CliRunner().invoke(next_command, ["--prompt", "setup"], catch_exceptions=False)
        assert out.output == "Setup has no step left in any indexed repository of this workspace.\n"


def test_a_depth_row_never_leads_it_folds(canned, tmp_path: Path) -> None:
    """Tuning is not finishing setup: with only depth rows left, nothing leads."""
    work = [_action(1, "plan", "Task number 1")]
    tune = [_setup_row(2, "settings_suggested", 7, "Apply suggested settings")]
    canned(_view(work + tune, work + tune))
    out = _run(str(tmp_path)).output
    assert not out.startswith("Finish setup first")
    assert "Apply suggested settings" not in out
    assert "Tune · 1 way to tune it: repowise next --all" in out


def test_the_list_reads_setup_steps_past_the_stored_cap_json_does_not(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A rung's first step ranked past 20 rows reaches the list; JSON stays the stored view."""
    asked: list[bool] = []
    view = _view([_action(1, "plan", "Task")], [])

    def load(root: Path, keep_setup: bool = False) -> dict[str, Any]:
        asked.append(keep_setup)
        return view

    monkeypatch.setattr(next_cmd, "load_view", load)
    monkeypatch.setattr(next_cmd, "_connected_agents", lambda root: ())
    _run(str(tmp_path))
    _run(str(tmp_path), "--format", "json")
    assert asked == [True, False]


def test_init_stores_the_first_setup_answer_for_the_first_call_to_mark(tmp_path: Path) -> None:
    """With no answer stored, an agent's first call has nothing to mark called."""
    from repowise.cli.commands.init_cmd._finish import _record_setup_answer
    from repowise.core.setup_state import read_setup_state, record_agent_call

    repo_path = (tmp_path / "repo").resolve()
    repo_path.mkdir()
    asyncio.run(_build_index(repo_path))
    assert read_setup_state(repo_path) == {}

    _record_setup_answer(repo_path)

    stored = read_setup_state(repo_path)
    assert stored["agent"]["state"] in ("none", "configured") and stored["open"] >= 1
    record_agent_call(repo_path, "2026-12-09T10:00:00.000000Z")
    assert read_setup_state(repo_path)["offer"] == "finish_setup"



def test_a_terminal_gets_the_newer_release_line(
    canned, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where a person reads it; a piped run (an agent's) pays no PyPI call."""
    shown: list[bool] = []
    monkeypatch.setattr(next_cmd, "_release_advisory", lambda: shown.append(True))
    canned(_view([_action(1, "plan", "Do it")], []))

    _run(str(tmp_path))
    assert shown == []

    monkeypatch.setattr(type(next_cmd.console), "is_terminal", property(lambda self: True))
    _run(str(tmp_path))
    assert shown == [True]
