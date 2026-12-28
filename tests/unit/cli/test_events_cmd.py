"""`repowise events` against a real local index."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.events_cmd import events_command
from repowise.cli.helpers import run_async


async def _store(repo_path: Path) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.models import EngineEventRecord

    (repo_path / ".repowise").mkdir(exist_ok=True)
    engine = create_engine(
        f"sqlite+aiosqlite:///{(repo_path / '.repowise' / 'wiki.db').as_posix()}"
    )
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name="repo", local_path=str(repo_path))
            now = datetime.now(UTC)
            for i, (kind, age) in enumerate((("dead_code_growth", 30), ("test_reach_drop", 1))):
                session.add(
                    EngineEventRecord(
                        id=f"{i:032d}",
                        repository_id=repo.id,
                        kind=kind,
                        component="api",
                        severity="info",
                        occurred_at=now - timedelta(days=age),
                        stamp="s",
                        payload_json=json.dumps({"evidence": {"basis": "inferred", "share": 0.4}}),
                    )
                )
    finally:
        await engine.dispose()


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    run_async(_store(root))
    return root


def test_formats_and_filters(tmp_path):
    root = _repo(tmp_path)
    runner = CliRunner()

    got = runner.invoke(events_command, ["--path", str(root), "--format", "json"])
    assert got.exit_code == 0, got.output
    kinds = [e["data"]["repowise.kind"] for e in json.loads(got.output)["events"]]
    assert kinds == ["dead_code_growth", "test_reach_drop"]

    recent = runner.invoke(
        events_command, ["--path", str(root), "--since", "7d", "--format", "jsonl"]
    )
    lines = [json.loads(line) for line in recent.output.splitlines() if line.strip()]
    assert [e["id"] for e in lines] == [f"{1:032d}"]

    table = runner.invoke(events_command, ["--path", str(root), "--kind", "dead_code_growth"])
    assert table.exit_code == 0 and "dead_code_growth" in table.output
    assert "test_reach_drop" not in table.output

    bad = runner.invoke(events_command, ["--path", str(root), "--kind", "nope"])
    assert bad.exit_code != 0
    bad_since = runner.invoke(events_command, ["--path", str(root), "--since", "yesterday"])
    assert bad_since.exit_code != 0


def test_no_events_says_whether_runs_could_be_compared(tmp_path):
    root = _repo(tmp_path)
    got = CliRunner().invoke(events_command, ["--path", str(root), "--since", "2099-01-01"])
    assert got.exit_code == 0, got.output
    # No snapshot is stored, so no events is not a quiet history.
    assert "No events yet: 0 component snapshot(s) stored" in got.output


@pytest.mark.parametrize(
    "since",
    ["1000000000d", "100000000h", "9" * 5000 + "d"],
    ids=["timedelta-overflow", "date-underflow", "integer-conversion-limit"],
)
def test_since_outside_datetime_range_is_a_usage_error(tmp_path, since):
    result = CliRunner().invoke(events_command, ["--path", str(tmp_path), "--since", since])

    assert result.exit_code == 2
    assert "Invalid value for --since" in result.output


def test_a_workspace_root_reads_one_named_repo(tmp_path, monkeypatch):
    """From a workspace root events read the primary repo, say so, and take --repo."""
    _repo(tmp_path)
    (tmp_path / "other" / ".git").mkdir(parents=True)
    (tmp_path / ".repowise-workspace.yaml").write_text(
        "version: 1\ndefault_repo: repo\nrepos:\n"
        "  - path: repo\n    alias: repo\n    is_primary: true\n"
        "  - path: other\n    alias: other\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    runner = CliRunner()

    got = runner.invoke(events_command, [])
    assert got.exit_code == 0, got.output
    assert "events reads one repo: repo (primary) of 2" in got.output
    assert "dead_code_growth" in got.output and "2 event(s)" in got.output

    other = runner.invoke(events_command, ["--repo", "other"])
    assert "events reads one repo: other of 2" in other.output
    assert other.exit_code == 1 and "No index found" in other.output


def test_events_no_index_format_json_and_jsonl(tmp_path):
    root = tmp_path / "bare"
    (root / ".git").mkdir(parents=True)
    runner = CliRunner()

    for fmt in ("json", "jsonl"):
        result = runner.invoke(events_command, ["--path", str(root), "--format", fmt])
        assert result.exit_code == 1, result.output
        data = json.loads(result.output)
        assert "error" in data
        assert "No index found" in data["error"]
