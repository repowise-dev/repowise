"""Doctor's evidence rows: coverage and runtime, present or absent, commit, age, stale."""

from __future__ import annotations

from pathlib import Path

from repowise.cli.commands import _evidence_freshness
from repowise.cli.commands.doctor_cmd._checks.context import CheckContext
from repowise.cli.commands.doctor_cmd._checks.evidence import evidence_rows

ABSENT = {"present": False, "commit_sha": None, "ingested_at": None, "age_days": None,
          "freshness": "unknown"}


def _rows(monkeypatch, block):
    def read(_path):
        if isinstance(block, Exception):
            raise block
        return block

    monkeypatch.setattr(_evidence_freshness, "stored_freshness", read)
    ctx = CheckContext(repo_path=Path("."), repowise_dir=Path(".repowise"))
    return {r.id: r for r in evidence_rows(ctx)}


def test_absent_and_stale_rows_name_the_setup_command(monkeypatch) -> None:
    stale = {"present": True, "commit_sha": "a" * 40, "ingested_at": "2026-11-01T00:00:00+00:00",
             "age_days": 18, "freshness": "stale"}
    rows = _rows(monkeypatch, {"reference_commit": "b" * 40, "coverage": stale,
                               "runtime": {**ABSENT, "runs": 0}})
    cov, rt = rows["coverage-evidence"], rows["runtime-evidence"]
    assert cov.detail == (
        "stale: measured at aaaaaaaa, 18 days ago; HEAD is bbbbbbbb; run repowise coverage setup"
    )
    assert (cov.level, cov.fix, cov.data["age_days"]) == ("ok", "repowise coverage setup", 18)
    assert rt.detail == "none stored; run repowise evidence setup"
    assert (rt.level, rt.fix, rt.data["runs"]) == ("ok", "repowise evidence setup", 0)


def test_current_evidence_needs_nothing(monkeypatch) -> None:
    current = {"present": True, "commit_sha": "b" * 40, "ingested_at": "2026-11-19T00:00:00+00:00",
               "age_days": 0, "freshness": "current"}
    rows = _rows(monkeypatch, {"reference_commit": "b" * 40, "coverage": current,
                               "runtime": {**current, "runs": 4}})
    assert rows["runtime-evidence"].detail == "measured at HEAD (bbbbbbbb), today"
    assert rows["runtime-evidence"].fix is None


def test_no_index_no_rows_and_an_unreadable_store_warns(monkeypatch) -> None:
    assert _rows(monkeypatch, None) == {}
    (row,) = _rows(monkeypatch, RuntimeError("locked")).values()
    assert (row.id, row.level, row.ok) == ("evidence-freshness", "warn", True)


def test_an_older_store_names_the_update(monkeypatch) -> None:
    from repowise.cli.helpers import StaleIndexError

    (row,) = _rows(monkeypatch, StaleIndexError()).values()
    assert (row.level, row.fix) == ("warn", "repowise update")
    assert "StaleIndexError" not in row.detail


def _plugin(id_, title, state, *, signal=None, missing=(), next_command=None, package="pkg"):
    return {"id": id_, "title": title, "package": package, "state": state,
            "signal": {"detector": "t", "evidence": signal} if signal else None,
            "missing": list(missing), "next_command": next_command}


def test_plugin_rows_name_each_plugin_the_repo_has_a_reason_for(monkeypatch) -> None:
    from repowise.cli.commands import plugins_cmd
    from repowise.cli.commands.doctor_cmd._checks.evidence import plugin_rows

    available = [
        _plugin("sentry", "Sentry", "not_installed", signal="sentry-sdk in requirements.txt",
                next_command="repowise plugins add sentry"),
        _plugin("forge", "GitHub or GitLab issues", "needs_settings", signal="remote on github.com",
                missing=[{"key": "REPOWISE_PLUGIN_FORGE_TOKEN"}], package=None,
                next_command="repowise config set-secret REPOWISE_PLUGIN_FORGE_TOKEN"),
        _plugin("postgres", "Postgres", "not_loaded", next_command="repowise plugins"),
        _plugin("linear", "Linear", "not_installed", next_command="repowise plugins add linear"),
    ]
    monkeypatch.setattr(plugins_cmd, "_available", lambda _root, _env: available)
    ctx = CheckContext(repo_path=Path("."), repowise_dir=Path(".repowise"))
    rows = {r.id: r for r in plugin_rows(ctx)}

    # Linear: no reason here and not installed, so no row.
    assert list(rows) == ["plugin-sentry", "plugin-forge", "plugin-postgres"]
    sentry = rows["plugin-sentry"]
    assert sentry.name == "Plugin: Sentry" and sentry.level == "ok"
    assert sentry.detail == (
        "found sentry-sdk in requirements.txt; not installed; run repowise plugins add sentry"
    )
    assert rows["plugin-forge"].detail.startswith(
        "found remote on github.com; needs REPOWISE_PLUGIN_FORGE_TOKEN; run "
    )
    # Installed but not loading is the one row that asks for a look.
    assert rows["plugin-postgres"].level == "warn"


def test_doctor_ends_on_repowise_next(tmp_path) -> None:
    from repowise.cli.commands.doctor_cmd.command import _next_line
    from repowise.core.setup_state import write_setup_state

    assert _next_line(tmp_path, []) == "[dim]Next: [bold]repowise next[/bold] lists what is worth doing.[/dim]"
    (tmp_path / ".repowise").mkdir()
    write_setup_state(tmp_path, open=7)
    assert "lists the 7 setup steps left." in _next_line(tmp_path, [])
