"""What a person recorded on a file is there again when the file is.

Each test indexes a small repository, triages everything found in one file,
and lets that file leave the index through the real update.
"""

from __future__ import annotations

import asyncio
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.main import cli
from repowise.core.persistence import create_engine, create_session_factory, crud, get_session
from repowise.core.persistence.database import resolve_db_url
from repowise.core.update_lock import release_own_update_lock

_HEADLESS = (
    "--no-prose",
    "--no-editor-setup",
    "--no-hook",
    "--no-workspace",
    "--embedder",
    "mock",
)

OLD = "billing/settlement.py"
NEW = "payments/settlement.py"

_BRANCHES = "".join(
    f"    if a > {i}:\n        for x in range(b):\n            if x % {i + 2} == 0 and c:\n"
    f"                if d or e:\n                    total += x * {i}\n"
    for i in range(12)
)
_SETTLEMENT = (
    f"def settle(a, b, c, d, e):\n    total = 0\n{_BRANCHES}    return total\n\n\n"
    "def unused_rate(x):\n    return x * 3\n"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@e.x", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _run(*args: str) -> str:
    done = CliRunner().invoke(cli, list(args), catch_exceptions=False)
    assert done.exit_code == 0, done.output
    return done.output


def _update(repo: Path) -> None:
    _run("update", str(repo), "--index-only")
    # Held until the process exits, which in a test is after the next update.
    release_own_update_lock(repo)


def _full_run(repo: Path) -> None:
    _run("init", str(repo), "--force", "--yes", *_HEADLESS)


def _sql(repo: Path, query: str, *params: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        rows = conn.execute(query, params).fetchall()
        conn.commit()
        return rows


def _dead_code(repo: Path) -> list[tuple]:
    return _sql(
        repo,
        "SELECT file_path, kind, symbol_name, status, note FROM dead_code_findings"
        " WHERE file_path IN (?, ?) ORDER BY 1, 2, 3",
        OLD,
        NEW,
    )


def _health(repo: Path) -> list[tuple]:
    """The dismissed kinds only: coverage and history can add others on a return."""
    return _sql(
        repo,
        "SELECT file_path, biomarker_type, function_name, status, status_note"
        " FROM health_findings WHERE file_path IN (?, ?) AND biomarker_type IN"
        " (SELECT biomarker_type FROM health_findings WHERE status != 'open')"
        " ORDER BY 1, 2, 3",
        OLD,
        NEW,
    )


def _coverage(repo: Path) -> list[tuple]:
    return _sql(repo, "SELECT file_path, line_coverage_pct FROM coverage_files ORDER BY 1")


def _marked_pages(repo: Path) -> list[tuple]:
    return _sql(
        repo,
        "SELECT id, freshness_status, human_notes FROM wiki_pages"
        " WHERE human_notes IS NOT NULL AND pinned",
    )


def _served(repo: Path) -> dict[str, set[str]]:
    """The paths each list hands out, over every status."""

    async def read() -> dict[str, set[str]]:
        engine = create_engine(resolve_db_url(repo))
        try:
            async with get_session(create_session_factory(engine)) as session:
                found = await crud.get_repository_by_path(session, str(repo))
                dead = await crud.get_dead_code_findings(
                    session, found.id, status="false_positive", min_confidence=0.0
                )
                health = await crud.get_health_findings(session, found.id, status="all")
                coverage = await crud.load_coverage_for_repo(session, found.id)
                return {
                    "dead": {row.file_path for row in dead},
                    "health": {row.file_path for row in health},
                    "coverage": {row.file_path for row in coverage},
                }
        finally:
            await engine.dispose()

    return asyncio.run(read())


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An indexed repository whose ``OLD`` findings are all dismissed with a note."""
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)
    root = tmp_path / "repo"
    for path, text in {
        ".gitignore": ".repowise/\n",
        "app/__init__.py": "",
        "app/util.py": "def helper(x):\n    return x + 1\n",
        "app/main.py": (
            "from app.util import helper\n\nif __name__ == '__main__':\n    helper(1)\n"
        ),
        "billing/__init__.py": "",
        OLD: _SETTLEMENT,
    }.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "init")
    _full_run(root)

    lcov = tmp_path / "lcov.info"
    lcov.write_text(
        f"SF:{OLD}\nDA:1,1\nDA:2,0\nend_of_record\nSF:app/util.py\nDA:1,1\nend_of_record\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(root)
    _run("coverage", "add", str(lcov))
    _sql(root, "UPDATE dead_code_findings SET status = 'false_positive', note = 'run by cron'")
    _sql(
        root,
        "UPDATE health_findings SET status = 'false_positive', status_note = 'accepted'"
        " WHERE file_path = ? AND biomarker_type != 'coverage_gradient'",
        OLD,
    )
    _sql(
        root,
        "UPDATE wiki_pages SET human_notes = 'see runbook', pinned = 1 WHERE id = ?",
        f"file_page:{OLD}",
    )
    assert _dead_code(root) and _health(root) and len(_coverage(root)) == 2
    return root


def _leave_by_branch(repo: Path) -> None:
    _git(repo, "checkout", "-qb", "feature")
    _git(repo, "rm", "-rq", "billing")
    _commit(repo, "drop billing")


def _return_by_branch(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")


def _leave_by_commit(repo: Path) -> None:
    _git(repo, "rm", "-rq", "billing")
    _commit(repo, "drop billing")


def _return_by_revert(repo: Path) -> None:
    _git(repo, "revert", "--no-edit", "HEAD")


def _leave_by_exclude(repo: Path) -> None:
    _set_excludes(repo, ["billing/"])


def _return_by_include(repo: Path) -> None:
    _set_excludes(repo, [])


def _set_excludes(repo: Path, patterns: list[str]) -> None:
    from repowise.core.repo_config import load_repo_config, save_repo_config

    config = load_repo_config(repo)
    config["exclude_patterns"] = patterns
    save_repo_config(repo, config)


@pytest.mark.parametrize("index", [_update, _full_run])
@pytest.mark.parametrize(
    ("leave", "come_back"),
    [
        (_leave_by_branch, _return_by_branch),
        (_leave_by_commit, _return_by_revert),
        (_leave_by_exclude, _return_by_include),
    ],
)
def test_a_file_that_returns_has_its_triage_and_coverage(
    repo: Path, leave, come_back, index
) -> None:
    dead, health, coverage = _dead_code(repo), _health(repo), _coverage(repo)

    leave(repo)
    index(repo)
    # A second run over the smaller tree must not take what the first one kept.
    index(repo)

    assert _served(repo) == {"dead": set(), "health": set(), "coverage": {"app/util.py"}}

    come_back(repo)
    index(repo)

    assert _dead_code(repo) == dead
    assert _health(repo) == health
    assert _coverage(repo) == coverage
    assert OLD in _served(repo)["coverage"]


def test_a_returned_file_keeps_a_dismissal_only_where_the_finding_still_matches(
    repo: Path,
) -> None:
    _leave_by_commit(repo)
    _update(repo)
    (repo / "billing").mkdir(exist_ok=True)
    (repo / "billing/__init__.py").write_text("", encoding="utf-8")
    (repo / OLD).write_text(
        _SETTLEMENT.replace("def unused_rate", "def other_rate"), encoding="utf-8"
    )
    _commit(repo, "bring billing back")
    _update(repo)

    status = {symbol: status for _path, _kind, symbol, status, _note in _dead_code(repo)}
    assert status["other_rate"] == "open"
    assert status["settle"] == "false_positive"


def test_a_renamed_file_takes_its_triage_notes_and_coverage_along(repo: Path) -> None:
    dead, health = _dead_code(repo), _health(repo)

    _git(repo, "mv", "billing", "payments")
    _commit(repo, "rename billing")
    _update(repo)

    assert _dead_code(repo) == [(NEW, *rest) for _old, *rest in dead]
    assert _health(repo) == [(NEW, *rest) for _old, *rest in health]
    assert _coverage(repo) == [("app/util.py", 100.0), (NEW, 50.0)]
    assert _marked_pages(repo) == [(f"file_page:{NEW}", "fresh", "see runbook")]


def test_the_json_export_leaves_dismissed_dead_code_out(repo: Path, tmp_path: Path) -> None:
    out = tmp_path / "export"
    _run("export", str(repo), "--format", "json", "--full", "--output", str(out))

    assert '"dead_code": []' in next(out.glob("*.json")).read_text(encoding="utf-8")
