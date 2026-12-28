"""``repowise report`` and ``repowise mark`` at a workspace root (#7661)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.helpers import run_async
from tests.unit._cli_runner import split_runner
from tests.unit.cli.test_report_first_look_cmd import _index


async def _index_named(root: Path, name: str) -> None:
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.models import Repository

    await _index(root)
    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise' / 'wiki.db').as_posix()}")
    try:
        async with get_session(create_session_factory(engine)) as session:
            for repo in (await session.execute(Repository.__table__.select())).all():
                (await session.get(Repository, repo.id)).name = name
            await session.commit()
    finally:
        await engine.dispose()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    root = (tmp_path / "wsrep").resolve()
    for name in ("alpha", "beta"):
        run_async(_index_named(root / name, name))
    (root / ".repowise-workspace.yaml").write_text(
        "version: 1\n"
        "default_repo: alpha\n"
        "repos:\n"
        "- path: alpha\n"
        "  alias: alpha\n"
        "  is_primary: true\n"
        "- path: beta\n"
        "  alias: beta\n"
    )
    monkeypatch.chdir(root)
    return root


def _cli(*args: str):
    from repowise.cli.main import cli

    return CliRunner().invoke(cli, list(args))


def _repo_name(output: str) -> str:
    return json.loads(output[output.index("{") :])["repo"]["name"]


def test_report_at_a_workspace_root_reads_the_primary_repo(workspace: Path) -> None:
    result = _cli("report", "--format", "json")
    assert result.exit_code == 0, result.output
    assert _repo_name(result.stdout) == "alpha"


def test_report_repo_flag_reads_the_named_repo(workspace: Path) -> None:
    result = _cli("report", "repo", "--repo", "beta", "--format", "json")
    assert result.exit_code == 0, result.output
    assert _repo_name(result.stdout) == "beta"


def test_report_repo_path_still_reads_that_repo(workspace: Path) -> None:
    result = _cli("report", "repo", str(workspace / "beta"), "--format", "json")
    assert result.exit_code == 0, result.output
    assert _repo_name(result.stdout) == "beta"


def test_no_workspace_keeps_the_no_index_error_at_the_root(workspace: Path) -> None:
    result = _cli("report", "--no-workspace", "--format", "md")
    assert result.exit_code != 0
    assert "No index" in result.output


def test_mark_at_a_workspace_root_marks_in_the_primary_repo(workspace: Path) -> None:
    report = _cli("report", "--format", "json")
    doc = json.loads(report.stdout[report.stdout.index("{") :])
    item = next(i for s in doc["sections"] for i in s["items"])

    result = _cli("mark", item["id"], "done", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout[result.stdout.index("{") :])["status"] == "done"

    # The mark landed in the primary repo's report.
    out = _cli("report", "--format", "json").stdout
    again = json.loads(out[out.index("{") :])
    marked = [i for s in again["sections"] for i in s["items"] if i["id"] == item["id"]]
    assert marked and marked[0]["status"] == "done"


@pytest.mark.parametrize(
    "args",
    [
        ("report", "--format", "md"),
        ("report", "--prompt"),
        ("report", "--since-last"),
    ],
)
def test_workspace_notice_stays_off_stdout_reports(workspace: Path, args: tuple[str, ...]) -> None:
    from repowise.cli.main import cli

    result = split_runner().invoke(cli, list(args))
    assert result.exit_code == 0, result.output
    assert "[workspace]" not in result.stdout
    assert "[workspace]" in result.stderr


def test_unknown_repo_alias_under_mark_json_is_a_json_error(workspace: Path) -> None:
    from repowise.cli.main import cli

    result = split_runner().invoke(
        cli, ["mark", "fl_000000000000", "done", "--json", "--repo", "nope"]
    )
    assert result.exit_code != 0
    assert result.stdout.strip() == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "usage_error"
    assert "nope" in error["message"]
