"""``repowise sources sync`` and the sync at the end of ``repowise update``."""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from repowise.cli.commands import sources_cmd
from repowise.cli.main import cli
from repowise.core.analysis.actions.rules import setup as setup_rules
from repowise.core.analysis.actions.setup import SetupFacts
from repowise.core.paste import paste_word
from repowise.core.source_sync import LEDGER_KEY, ledger_entry, plan_sources, unsynced_sources
from tests.unit.cli.test_evidence_cmd import _indexed_copy, _stored
from tests.unit.settings import plugin_double
from tests.unit.settings.plugin_double import DB, SECRET, TOKEN

installed = plugin_double.installed
no_plugins = plugin_double.no_plugins


@pytest.fixture
def root(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path / "source"
    _indexed_copy(root, tmp_path_factory)
    return root


def _configure(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = root / ".repowise" / "config.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
    config = config or {}
    config["plugins"] = {"synctest": {"db": "app"}}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    monkeypatch.setenv(TOKEN.env.name, SECRET)


def _sync(root: Path, *args: str) -> tuple[int, dict]:
    out = CliRunner().invoke(
        cli, ["sources", "sync", "--path", str(root), "--format", "json", *args]
    )
    assert SECRET not in out.output
    return out.exit_code, json.loads(out.output)


def _entry(root: Path, name: str = "synctest") -> dict:
    """The source's ledger entry, as the sync runner reads it."""
    (planned,) = [p for p in plan_sources({}) if p.name == name]
    return ledger_entry(root, planned)


def _state(root: Path) -> dict:
    path = root / ".repowise" / "state.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def test_a_source_missing_a_setting_says_the_command_that_sets_it(installed, root) -> None:
    code, out = _sync(root)
    assert code == 0
    (r,) = out["sources"]
    assert (r["source"], r["seam"], r["state"]) == ("synctest", "evidence-source", "not_configured")
    assert r["next_command"] == f"repowise config set plugins.synctest.db {paste_word('<value>')}"
    assert [m["fix"] for m in r["missing"]] == [
        f"repowise config set plugins.synctest.db {paste_word('<value>')}",
        "repowise config set-secret REPOWISE_PLUGIN_SYNCTEST_TOKEN",
    ]
    assert installed.requests == []
    assert _entry(root) == {}
    # Named, it did not store: non-zero.
    assert _sync(root, "--source", "synctest")[0] == 1


def test_a_configured_source_stores_its_batches_and_resumes_from_its_cursor(
    installed,
    root,
    monkeypatch,
) -> None:
    _configure(root, monkeypatch)
    code, out = _sync(root, "--source", "synctest")
    assert code == 0
    (r,) = out["sources"]
    assert (r["state"], r["batches"], r["next_command"]) == (
        "stored",
        2,
        "repowise evidence status",
    )
    request = installed.requests[0]
    assert request.settings == {DB.key: "app", "plugins.synctest.mode": "fast"}
    assert request.credentials == {TOKEN.key: SECRET}
    assert request.cursor is None
    assert SECRET not in repr(request)
    runs, _costs = _stored(root)
    assert len(runs) == 2
    entry = _entry(root)
    assert (entry["cursor"], entry["last_state"]) == ("2", "stored")
    assert (entry["last_batches"], entry["last_message"]) == (2, None)
    for path in (root / ".repowise").rglob("*.json"):
        assert SECRET not in path.read_text(encoding="utf-8")
    assert LEDGER_KEY not in _state(root)  # its own file, not state.json

    # ``repowise plugins`` reads the same entry back as the source's last sync.
    monkeypatch.chdir(root)
    listing = json.loads(CliRunner().invoke(cli, ["plugins", "--format", "json"]).output)
    (source,) = [s for s in listing["sources"] if s["source"] == "synctest"]
    assert source["configured"] is True
    assert source["next_command"] == "repowise sources sync --source synctest"
    last = source["last_sync"]
    assert (last["state"], last["batches"], last["at"]) == ("stored", 2, entry["last_run_at"])

    installed.batches = 3
    _code, again = _sync(root)
    assert installed.requests[-1].cursor == "2"
    assert again["sources"][0]["batches"] == 1


@pytest.mark.parametrize(
    ("fail", "next_command"),
    [
        ("unavailable", "repowise sources sync --source synctest"),
        ("refused", "repowise config list --area plugins"),
    ],
)
def test_a_failing_source_says_why_and_what_to_run(
    installed,
    root,
    monkeypatch,
    fail,
    next_command,
) -> None:
    _configure(root, monkeypatch)
    installed.fail = fail
    code, out = _sync(root)
    assert code == 0  # no source named
    (r,) = out["sources"]
    assert (r["state"], r["batches"], r["next_command"]) == (fail, 0, next_command)
    assert r["message"]
    assert _sync(root, "--source", "synctest")[0] == 1
    assert _entry(root)["cursor"] is None
    # It never stored, so it is still a setup step.
    assert unsynced_sources(root) == ("synctest",)


@pytest.mark.parametrize(
    ("fail", "reason"),
    [("unavailable", "source_unavailable"), ("refused", "source_refused")],
)
def test_a_named_source_that_did_not_store_exits_with_its_reason(
    installed, root, monkeypatch, fail, reason
) -> None:
    """The exit carried no reason, so telemetry could not say why half the runs failed."""
    from repowise.cli.platform import telemetry

    runs: list[dict] = []
    monkeypatch.setattr(telemetry, "record_command_run", lambda **kw: runs.append(kw))
    _configure(root, monkeypatch)
    installed.fail = fail

    assert _sync(root, "--source", "synctest")[0] == 1
    assert runs[-1]["extra"]["failure_reason"] == reason


def test_a_named_source_missing_a_setting_exits_with_its_reason(
    installed, root, monkeypatch
) -> None:
    from repowise.cli.platform import telemetry

    runs: list[dict] = []
    monkeypatch.setattr(telemetry, "record_command_run", lambda **kw: runs.append(kw))

    assert _sync(root, "--source", "synctest")[0] == 1
    assert runs[-1]["extra"]["failure_reason"] == "source_not_configured"


def test_a_failure_message_never_quotes_a_secret(installed, root, monkeypatch) -> None:
    _configure(root, monkeypatch)
    installed.fail = "leaky"
    _code, out = _sync(root)  # _sync asserts SECRET is not in the output
    (r,) = out["sources"]
    assert r["state"] == "failed"
    assert r["message"] == "ConnectionError: cannot connect with ***"


def test_an_unknown_source_is_refused(installed, root) -> None:
    code, out = _sync(root, "--source", "nope")
    assert code == 1
    assert (out["error"], out["next_command"]) == ("unknown_source", "repowise plugins")


def test_a_catalog_plugin_not_installed_is_refused_with_the_command_that_adds_it(
    installed, root
) -> None:
    code, out = _sync(root, "--source", "sentry")
    assert code == 1
    assert (out["error"], out["next_command"], out["plugin"]) == (
        "unknown_source",
        "repowise plugins add sentry",
        "sentry",
    )
    assert out["message"] == (
        "No source named sentry is registered. "
        "Install the Sentry plugin: repowise plugins add sentry"
    )
    assert out["remedy"].startswith("Each production error names the function")


def test_with_no_source_installed_sync_says_so(no_plugins, root) -> None:
    assert _sync(root) == (
        0,
        {"repo": str(root), "sources": [], "next_command": "repowise plugins"},
    )


def test_text_output_ends_with_the_next_command(installed, root, monkeypatch) -> None:
    _configure(root, monkeypatch)
    out = CliRunner().invoke(cli, ["sources", "sync", "--path", str(root)])
    assert "stored 2 runs. Next: repowise evidence status" in " ".join(out.output.split())
    # Then one pointer to the next rung: here, no agent has called the index yet.
    assert out.output.strip().splitlines()[-1] == (
        "Next: Connect your coding agent: repowise agents add"
    )
    _code, payload = _sync(root)
    assert payload["next"]["title"] == "Connect your coding agent"
    assert payload["next"]["command"] == "repowise agents add"


def test_each_synced_source_records_one_event_with_closed_labels(
    installed, root, monkeypatch
) -> None:
    from repowise.cli.platform import telemetry

    seen: list = []
    monkeypatch.setattr(telemetry, "record", seen.append)
    _configure(root, monkeypatch)
    _sync(root)
    # Not a first-party source: its name never leaves.
    assert [e.properties() for e in seen if e.name == "source_synced"] == [
        {"source": "other", "status": "stored"}
    ]


def test_update_with_no_configured_source_reads_and_writes_nothing(
    installed,
    root,
    capsys,
) -> None:
    path = root / ".repowise" / "state.json"
    path.write_text('{"last_sync_commit": "abc"}', encoding="utf-8")
    state = path.read_bytes()
    sources_cmd.sync_after_update(root)
    assert (root / ".repowise" / "state.json").read_bytes() == state
    assert capsys.readouterr().out == ""
    assert installed.requests == []


def test_update_syncs_a_configured_source(installed, root, monkeypatch, capsys) -> None:
    _configure(root, monkeypatch)
    sources_cmd.sync_after_update(root)
    assert "Sources: evidence-source synctest: stored 2 runs" in " ".join(
        capsys.readouterr().out.split()
    )


def test_a_stored_evidence_run_refreshes_the_agent_files(installed, root, monkeypatch) -> None:
    from repowise.cli import editor_setup

    refreshed: list[Path] = []
    monkeypatch.setattr(
        editor_setup, "refresh_agent_files", lambda path, _n: refreshed.append(path)
    )

    assert _sync(root)[0] == 0  # not configured: nothing stored, nothing refreshed
    assert refreshed == []
    _configure(root, monkeypatch)
    assert _sync(root, "--source", "synctest")[0] == 0  # stdout stays one JSON document
    sources_cmd.sync_after_update(root)  # nothing new past the cursor: no run, no refresh
    assert refreshed == [root]
    installed.batches = 3
    sources_cmd.sync_after_update(root)
    assert refreshed == [root, root]
    # An issue source's links change no agent file line.
    sources_cmd._refresh_agent_files(root, [_result()], None)
    assert refreshed == [root, root]


def test_a_source_failure_never_fails_the_update(installed, root, monkeypatch, capsys) -> None:
    _configure(root, monkeypatch)

    def boom(*_a, **_k):
        raise RuntimeError("store is locked")

    monkeypatch.setattr("repowise.core.source_sync.sync_source", boom)
    sources_cmd.sync_after_update(root)  # does not raise
    text = " ".join(capsys.readouterr().out.split())
    assert "synctest: failed: RuntimeError. Next: repowise plugins" in text
    monkeypatch.setattr(sources_cmd, "_sync", boom)
    sources_cmd.sync_after_update(root)
    assert "Sources not synced (RuntimeError). Next: repowise sources sync" in " ".join(
        capsys.readouterr().out.split()
    )


@pytest.mark.parametrize(
    ("outcome", "dry_run", "syncs"),
    [
        ("regenerated", False, True),
        ("noop", False, True),
        ("deferred", False, False),
        ("dry_run", True, False),
        # An up-to-date repo under --dry-run ends in noop: a dry run still writes nothing.
        ("noop", True, False),
    ],
)
def test_update_runs_the_sync_after_its_own_work_only(
    monkeypatch, tmp_path, outcome, dry_run, syncs
) -> None:
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd import command

    calls: list[Path] = []
    monkeypatch.setattr(
        command,
        "_resolve_target",
        lambda opts: SimpleNamespace(is_workspace=False, repo_path=tmp_path),
    )
    monkeypatch.setattr(
        command, "_update_single_repo", lambda opts, run: command.UpdateOutcome(outcome)
    )
    monkeypatch.setattr(
        sources_cmd,
        "sync_after_update",
        lambda path, before=False: calls.append(path) if not before else None,
    )
    result = command.run_update(
        path=str(tmp_path),
        provider_name=None,
        model=None,
        since=None,
        reasoning=None,
        cascade_budget=None,
        dry_run=dry_run,
        workspace=False,
        no_workspace=True,
        repo_alias=None,
    )
    assert result.value == outcome
    assert calls == ([tmp_path] if syncs else [])


def test_a_configured_source_that_never_synced_is_a_setup_step(
    installed,
    root,
    monkeypatch,
) -> None:
    assert unsynced_sources(root) == ()  # not configured yet
    _configure(root, monkeypatch)
    assert unsynced_sources(root) == ("synctest",)
    action = setup_rules.sources_unsynced(SetupFacts(unsynced_sources=("synctest",))).actions[0]
    assert (action.command, action.tier) == ("repowise sources sync", "improve_signal")
    _sync(root)
    assert unsynced_sources(root) == ()
    assert setup_rules.sources_unsynced(SetupFacts(unsynced_sources=())).actions == ()
    assert setup_rules.sources_unsynced(SetupFacts()).status == "unavailable"


def test_planned_credentials_never_print(installed, monkeypatch) -> None:
    monkeypatch.setenv(TOKEN.env.name, SECRET)
    (planned,) = plan_sources({})
    assert planned.credentials == {TOKEN.key: SECRET}
    assert SECRET not in repr(planned)
    assert [s.key for s in planned.missing] == [DB.key]


def test_a_source_that_declares_no_settings_is_left_to_its_host(installed, root, capsys) -> None:
    from repowise.core.evidence.sources import evidence_sources

    class HostOnly:
        name = "host-only"
        kinds = ("statement_stats",)

        def fetch(self, request):
            raise AssertionError("repowise must not run a host-only source")

    evidence_sources.register(HostOnly.name, HostOnly())
    code, out = _sync(root, "--source", "host-only")
    assert code == 1
    (r,) = out["sources"]
    assert (r["state"], r["next_command"]) == ("not_configured", "repowise plugins")
    assert "only a host" in r["message"]
    sources_cmd.sync_after_update(root)
    assert capsys.readouterr().out == ""
    assert unsynced_sources(root) == ()


def test_the_cursor_moves_only_once_the_batches_are_committed(installed, root, monkeypatch) -> None:
    from contextlib import asynccontextmanager

    from repowise.core import persistence

    _configure(root, monkeypatch)
    real = persistence.get_session
    opened: list[int] = []

    @asynccontextmanager
    async def commit_fails_for_the_fetch(factory):
        async with real(factory) as session:
            yield session
        opened.append(1)
        if len(opened) == 2:  # the first session only checks the index
            raise RuntimeError("database is locked")

    monkeypatch.setattr(persistence, "get_session", commit_fails_for_the_fetch)
    _code, out = _sync(root)
    assert out["sources"][0]["state"] == "failed"
    assert _entry(root)["cursor"] is None


def test_a_changed_setting_starts_from_no_cursor(installed, root, monkeypatch) -> None:
    _configure(root, monkeypatch)
    _sync(root)
    assert installed.requests[-1].cursor is None
    _sync(root)
    assert installed.requests[-1].cursor == "2"
    path = root / ".repowise" / "config.yaml"
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    config["plugins"]["synctest"]["db"] = "other"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    _code, out = _sync(root)
    assert installed.requests[-1].cursor is None
    assert out["sources"][0]["batches"] == 2


def _result(**over: object) -> dict:
    return {
        "source": "forge",
        "seam": "issue-source",
        "state": "stored",
        "batches": 1,
        "counts": {},
        "message": None,
        "next_command": "repowise update",
        **over,
    }


def test_a_message_ending_in_a_period_gets_one_period_before_next() -> None:
    line = sources_cmd._line(
        _result(
            state="refused",
            message="GitHub rejected the token (401): it is expired or revoked.",
            next_command="repowise config list --area plugins",
        )
    )
    assert "revoked[/red]. Next: [cyan]repowise config list" in line
    assert ".." not in line


def test_an_issue_sync_says_how_many_links_it_stored() -> None:
    counts = {"links": 3, "bug_links": 1}
    line = sources_cmd._line(_result(counts=counts))
    assert "stored 3 issue links (1 to a bug or incident)" in line
    assert line.endswith("Next: [cyan]repowise update[/cyan]")
    assert "stored 1 issue link[" in sources_cmd._line(_result(counts={"links": 1, "bug_links": 0}))
    # Inside the update, the update is the next command already.
    assert sources_cmd._line(_result(counts=counts), in_update=True).endswith(
        "(1 to a bug or incident)[/green]."
    )
    # Another seam's next command stays.
    evidence = _result(seam="evidence-source", next_command="repowise evidence status")
    assert "Next:" in sources_cmd._line(evidence, in_update=True)


def test_a_stored_line_carries_the_source_note() -> None:
    result = _result(
        seam="evidence-source",
        counts={"runs": 1},
        message="First sync, so this run is the baseline.",
        next_command="repowise evidence status",
    )
    line = sources_cmd._line(result)
    assert "stored 1 run. First sync, so this run is the baseline[/green]. Next:" in line
    assert sources_cmd._line(_result(counts={"runs": 1})).count(".") == 1


def test_forge_on_a_repo_with_no_remote_is_quiet_unless_named(root, monkeypatch, capsys) -> None:
    from repowise.core.settings.areas.plugins import FORGE_TOKEN

    monkeypatch.setenv(FORGE_TOKEN.key, "ghp_sources-sentinel")
    code, out = _sync(root)
    (forge,) = [r for r in out["sources"] if r["source"] == "forge"]
    assert code == 0
    assert (forge["state"], forge["next_command"]) == (
        "not_configured",
        "git remote add origin <url>",
    )
    assert "no origin or upstream remote" in forge["message"]
    # Named, it runs, and its own refusal says why.
    code, out = _sync(root, "--source", "forge")
    (forge,) = out["sources"]
    assert (code, forge["state"], forge["next_command"]) == (
        1,
        "refused",
        "git remote add origin <url>",
    )
    assert "no origin or upstream remote" in forge["message"]
    capsys.readouterr()
    sources_cmd.sync_after_update(root, before=True)
    assert capsys.readouterr().out == ""


def test_a_source_with_nothing_due_keeps_its_cursor_and_says_when_quietly(
    installed, root, monkeypatch, capsys
) -> None:
    _configure(root, monkeypatch)
    _sync(root)
    installed.fail = "not_due"
    code, out = _sync(root, "--source", "synctest")
    assert code == 0  # not a failure, even named
    (r,) = out["sources"]
    assert (r["state"], r["batches"], r["next_command"]) == ("not_due", 0, None)
    assert r["message"].startswith("next window due in 7 h, after ")
    entry = _entry(root)
    assert (entry["cursor"], entry["last_state"]) == ("2", "not_due")
    assert entry["last_stored_at"]  # the last stored sync is still known
    capsys.readouterr()
    sources_cmd.sync_after_update(root)
    line = " ".join(capsys.readouterr().out.split())
    assert "synctest: next window due in 7 h" in line
    assert "unavailable" not in line and "Next:" not in line
    assert "[dim]next window due in 7 h" in sources_cmd._line(r, in_update=True)


def test_the_due_time_reads_in_hours_minutes_or_under_a_minute() -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from repowise.core.source_sync import _not_due_text

    now = datetime(2026, 12, 5, 11, 0, tzinfo=UTC)

    def text(due):
        return _not_due_text(SimpleNamespace(due_at=due, error="too soon"), now)

    assert text(now + timedelta(hours=6, minutes=40)) == (
        "next window due in 7 h, after 2026-12-05 17:40 UTC"
    )
    assert text(now + timedelta(minutes=25)).startswith("next window due in 25 min, ")
    assert text(now + timedelta(seconds=5)).startswith("next window due in under a minute, ")
    assert text(None) == "too soon"
    assert _not_due_text(SimpleNamespace(due_at=None, error=None), now) == "nothing is due yet"


def _sync_in_thread(root: Path, results: list) -> threading.Thread:
    import asyncio

    from repowise.core.repo_config import load_repo_config

    planned = [p for p in plan_sources(load_repo_config(root), root=root) if p.configured]

    def run() -> None:
        results.append(asyncio.run(sources_cmd._sync(root, planned, named=True)))

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def test_a_second_sync_while_one_runs_skips_and_never_stores_the_window_twice(
    installed, root, monkeypatch
) -> None:
    _configure(root, monkeypatch)
    monkeypatch.setattr("repowise.core.source_sync.LOCK_WAIT_SECONDS", 0.2)
    installed.hold = threading.Event()
    first: list = []
    holder = _sync_in_thread(root, first)
    assert installed.fetching.wait(30)
    second: list = []
    _sync_in_thread(root, second).join(30)
    installed.hold.set()
    holder.join(30)

    (skipped,) = second[0]
    assert (skipped["state"], skipped["batches"], skipped["next_command"]) == ("busy", 0, None)
    assert "another sync of this source is running" in skipped["message"]
    assert len(installed.requests) == 1  # the skipped sync never fetched
    assert first[0][0]["state"] == "stored"
    entry = _entry(root)
    assert (entry["cursor"], entry["last_state"]) == ("2", "stored")  # the skip wrote nothing
    assert len(_stored(root)[0]) == 2
    assert "busy" not in sources_cmd._line(skipped)


def test_a_second_sync_that_waits_reads_the_cursor_the_first_one_kept(
    installed, root, monkeypatch
) -> None:
    _configure(root, monkeypatch)
    installed.hold = threading.Event()
    first: list = []
    holder = _sync_in_thread(root, first)
    assert installed.fetching.wait(30)
    second: list = []
    waiter = _sync_in_thread(root, second)
    waiter.join(0.5)
    assert waiter.is_alive() and len(installed.requests) == 1  # waiting for the lock
    installed.hold.set()
    holder.join(30)
    waiter.join(30)

    assert [r.cursor for r in installed.requests] == [None, "2"]
    assert (second[0][0]["state"], second[0][0]["batches"]) == ("stored", 0)
    assert len(_stored(root)[0]) == 2  # one window, stored once


def test_an_update_saving_an_older_state_never_rolls_the_cursor_back(
    installed, root, monkeypatch
) -> None:
    """``repowise update`` loads state.json at its start and saves it at its end."""
    from repowise.cli.helpers import load_state, save_state

    _configure(root, monkeypatch)
    stale = load_state(root)  # update starts
    _sync(root)  # a cron sync stores the window and keeps cursor 2
    save_state(root, stale)  # update saves what it loaded
    assert _entry(root)["cursor"] == "2"
    _sync(root)
    assert installed.requests[-1].cursor == "2"  # the window is not stored again
    assert len(_stored(root)[0]) == 2


def test_a_cursor_0_63_kept_in_state_json_is_read_until_the_next_sync(
    installed, root, monkeypatch
) -> None:
    from repowise.cli.helpers import load_state, save_state

    _configure(root, monkeypatch)
    (planned,) = [p for p in plan_sources({"plugins": {"synctest": {"db": "app"}}})]
    state = load_state(root)
    state[LEDGER_KEY] = {
        planned.ledger_id: {
            "cursor": "1",
            "settings_fp": planned.settings_fp,
            "last_state": "stored",
        }
    }
    save_state(root, state)
    assert _entry(root)["cursor"] == "1"
    _sync(root)
    assert installed.requests[-1].cursor == "1"
    assert _entry(root)["cursor"] == "2"


def test_sources_whose_names_read_alike_keep_apart_files(installed, root) -> None:
    from repowise.core.source_sync import _source_path

    (planned,) = plan_sources({})
    other = type(planned)(planned.seam, "SyncTest", planned.source, {}, None)
    third = type(planned)(planned.seam, "sync:test", planned.source, {}, None)
    fourth = type(planned)(planned.seam, "sync_test", planned.source, {}, None)
    names = {_source_path(root, p, ".lock").name.lower() for p in (planned, other, third, fourth)}
    assert len(names) == 4


def _ledger_path(root: Path):
    from repowise.core.source_sync import _source_path

    (planned,) = [p for p in plan_sources({}) if p.name == "synctest"]
    return _source_path(root, planned, ".json")


def test_an_unreadable_ledger_fails_the_source_before_it_fetches(
    installed, root, monkeypatch
) -> None:
    _configure(root, monkeypatch)
    _sync(root)
    path = _ledger_path(root)
    path.write_text("{torn", encoding="utf-8")
    requests = len(installed.requests)
    code, out = _sync(root, "--source", "synctest")
    (r,) = out["sources"]
    assert (code, r["state"], r["message"]) == (1, "failed", "JSONDecodeError")
    assert len(installed.requests) == requests  # never fetched from no cursor
    assert path.read_text(encoding="utf-8") == "{torn"  # and wrote nothing
    assert len(_stored(root)[0]) == 2


def test_a_ledger_replace_that_never_lands_still_moves_the_cursor(
    installed, root, monkeypatch
) -> None:
    import repowise.core.fsutils as fsutils

    _configure(root, monkeypatch)

    def held_open(src, dst):  # a reader kept the file open past every retry
        raise PermissionError(13, "in use")

    monkeypatch.setattr(fsutils, "replace_with_retry", held_open)
    code, out = _sync(root, "--source", "synctest")
    assert (code, out["sources"][0]["state"]) == (0, "stored")
    assert not _ledger_path(root).exists()
    assert _entry(root)["cursor"] == "2"  # read from the whole .tmp
    _sync(root)
    assert installed.requests[-1].cursor == "2"  # the window is not stored again
    assert len(_stored(root)[0]) == 2


def _member(name: str, tmp_path: Path, factory: pytest.TempPathFactory, token: str | None) -> Path:
    """A workspace member with the synctest database set and *token* in its own .env."""
    root = tmp_path / name
    _indexed_copy(root, factory)
    path = root / ".repowise" / "config.yaml"
    config = (yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None) or {}
    config["plugins"] = {"synctest": {"db": "app"}}
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    if token is not None:
        (root / ".repowise" / ".env").write_text(f"{TOKEN.env.name}={token}\n", encoding="utf-8")
    return root


def test_each_workspace_member_syncs_with_its_own_env_token(
    installed, tmp_path, tmp_path_factory, monkeypatch
) -> None:
    from repowise.cli.ui import load_dotenv
    from repowise.core import repo_env

    # Set, then unset, so the test's end restores whatever load_dotenv adds.
    monkeypatch.setenv(TOKEN.env.name, "unset")
    monkeypatch.delenv(TOKEN.env.name)
    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    primary = _member("primary", tmp_path, tmp_path_factory, "tok-primary")
    other = _member("other", tmp_path, tmp_path_factory, "tok-other")
    bare = _member("bare", tmp_path, tmp_path_factory, None)
    # As workspace init does: the primary's .env goes into the process first.
    load_dotenv(primary)
    for member in (primary, other, bare):
        sources_cmd.sync_after_update(member)
    assert [r.credentials[TOKEN.key] for r in installed.requests] == ["tok-primary", "tok-other"]
    # The member without a token never saw another member's, and nothing lasted.
    assert not (bare / ".repowise" / "sources").exists()
    assert os.environ[TOKEN.env.name] == "tok-primary"


def test_an_exported_token_still_wins_over_a_member_env(
    installed, tmp_path, tmp_path_factory, monkeypatch
) -> None:
    from repowise.core import repo_env

    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    monkeypatch.setenv(TOKEN.env.name, "tok-exported")
    member = _member("member", tmp_path, tmp_path_factory, "tok-file")
    sources_cmd.sync_after_update(member)
    assert [r.credentials[TOKEN.key] for r in installed.requests] == ["tok-exported"]


def test_a_member_env_never_picks_plugins_and_the_listing_reads_it(
    installed, tmp_path, tmp_path_factory, monkeypatch
) -> None:
    from repowise.cli.commands.plugins_cmd import plugins_report
    from repowise.cli.ui import repo_environ
    from repowise.core import repo_env

    monkeypatch.setenv(TOKEN.env.name, "unset")
    monkeypatch.delenv(TOKEN.env.name)
    monkeypatch.delenv("REPOWISE_PLUGINS", raising=False)
    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    member = _member("member", tmp_path, tmp_path_factory, "tok-file")
    with (member / ".repowise" / ".env").open("a", encoding="utf-8") as f:
        f.write("REPOWISE_PLUGINS=evil_module\n")
    assert "REPOWISE_PLUGINS" not in repo_environ(member)
    monkeypatch.chdir(member)
    (row,) = [s for s in plugins_report()["sources"] if s["source"] == "synctest"]
    assert row["configured"] is True


def test_a_repeated_key_reads_its_first_value_as_load_dotenv_does(tmp_path, monkeypatch) -> None:
    from repowise.cli.ui import repo_environ
    from repowise.core import repo_env

    monkeypatch.setattr(repo_env, "_set_by_dotenv", {})
    monkeypatch.delenv("REPOWISE_TEST_DUP", raising=False)
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / ".env").write_text(
        "REPOWISE_TEST_DUP=first\nREPOWISE_TEST_DUP=last\n", encoding="utf-8"
    )
    assert repo_environ(tmp_path)["REPOWISE_TEST_DUP"] == "first"


def test_cursor_for_is_the_rule_ledger_cursor_applies(installed) -> None:
    from repowise.core.source_sync import cursor_for, ledger_cursor

    (planned,) = [p for p in plan_sources({}) if p.name == "synctest"]
    fp = planned.settings_fp
    cases = [
        {"cursor": "7", "settings_fp": fp},
        {"cursor": "7", "settings_fp": "another"},
        {"cursor": "7"},
        {"cursor": 7, "settings_fp": fp},
        {"settings_fp": fp},
        {},
    ]
    for entry in cases:
        expected = ledger_cursor(entry, planned)
        assert cursor_for(entry.get("cursor"), entry.get("settings_fp"), planned) == expected
    assert [ledger_cursor(e, planned) for e in cases] == ["7", None, None, None, None, None]


def test_one_source_on_two_seams_missing_one_setting_says_so_once() -> None:
    missing = {
        "source": "sentry",
        "state": "not_configured",
        "message": "needs REPOWISE_PLUGIN_SENTRY_TOKEN",
        "next_command": "repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN",
    }
    results = [
        _result(seam="evidence-source", **missing),
        _result(seam="issue-source", **missing),
        _result(source="forge", seam="issue-source", state="stored"),
        _result(source="forge", seam="issue-source", state="stored"),
    ]
    merged = sources_cmd._merged(results)
    assert [(r["source"], r.get("seams")) for r in merged] == [
        ("sentry", ["evidence-source", "issue-source"]),
        ("forge", None),
        ("forge", None),
    ]
    assert "seams" not in results[0]  # the JSON rows stay one per seam
    line = sources_cmd._line(merged[0])
    assert line.count("Next:") == 1
    assert line.startswith("[bold]sentry[/bold] (evidence-source and issue-source): ")
    # Ended differently: each seam keeps its own line.
    refused = _result(source="sentry", seam="evidence-source", state="refused", message="401")
    assert len(sources_cmd._merged([refused, _result(seam="issue-source", **missing)])) == 2
