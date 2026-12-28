"""The gate that decides when `repowise update` rescans security findings
in full (#3072), and the full rescan itself.

Like ``test_health_rescore_gate.py``'s ``TestHealthAnalyzerChanged``, except
that a missing stamp counts as a change. A scanner version bump is the only
trigger here, there is no time cadence, since security findings do not decay
the way health scores do.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from click.testing import CliRunner
from sqlalchemy import text

from repowise.cli.commands.update_cmd import persistence
from repowise.cli.commands.update_cmd.persistence import (
    run_full_security_rescan,
    security_scanner_changed,
)
from repowise.cli.helpers import load_state, release_update_lock, save_state
from repowise.cli.main import cli
from repowise.core.analysis.security_scan import SECURITY_SCANNER_VERSION


class TestSecurityScannerChanged:
    def test_absent_stamp_is_a_change(self):
        """Unlike health's rule: the stamp postdates 0.55.0, so an unstamped
        store was written by an older scanner, and only the rescan stamps it."""
        assert security_scanner_changed({}) is True

    def test_matching_stamp_is_not_a_change(self):
        assert (
            security_scanner_changed({"security_scanner_version": SECURITY_SCANNER_VERSION})
            is False
        )

    @pytest.mark.parametrize(
        "stored", [SECURITY_SCANNER_VERSION - 1, SECURITY_SCANNER_VERSION + 1]
    )
    def test_any_different_stamp_is_a_change(self, stored):
        """Not `<`: a downgrade also leaves rows this scanner did not write."""
        assert security_scanner_changed({"security_scanner_version": stored}) is True


async def _rows(repo_path: Path) -> list[tuple]:
    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, create_session_factory, get_session

    engine = create_engine(get_db_url_for_repo(repo_path))
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        res = await session.execute(
            text(
                "SELECT file_path, kind, line_number, commit_sha FROM security_findings "
                "ORDER BY file_path, line_number, kind"
            )
        )
        rows = [tuple(r) for r in res.fetchall()]
    await engine.dispose()
    return rows


async def _seed_repo_with_a_stale_row(tmp_path: Path, *, with_history_row: bool) -> None:
    """A tiny repo with one file the current scanner has no finding for, plus
    a row as if an older scanner version wrote it there (the issue's repro)."""
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from repowise.core.persistence.models import Repository

    (tmp_path / ".repowise").mkdir(exist_ok=True)
    (tmp_path / "a.py").write_text("def b():\n    return 2\n", encoding="utf-8")

    from repowise.cli.helpers import get_db_url_for_repo

    engine = create_engine(get_db_url_for_repo(tmp_path))
    await init_db(engine)
    sf = create_session_factory(engine)
    async with get_session(sf) as session:
        session.add(Repository(id="repo-1", name="t", local_path=str(tmp_path)))
        await session.flush()
        await session.execute(
            text(
                "INSERT INTO security_findings "
                "(repository_id, file_path, kind, severity, snippet, line_number, "
                "commit_sha, detected_at) "
                "VALUES ('repo-1', 'a.py', 'hardcoded_secret', 'high', 'x', 1, "
                "'', datetime('now'))"
            )
        )
        if with_history_row:
            await session.execute(
                text(
                    "INSERT INTO security_findings "
                    "(repository_id, file_path, kind, severity, snippet, line_number, "
                    "commit_sha, detected_at) "
                    "VALUES ('repo-1', 'a.py', 'hardcoded_secret', 'high', 'x', 1, "
                    "'deadbeef', datetime('now'))"
                )
            )
    await engine.dispose()


class TestFullSecurityRescan:
    def test_a_stale_working_tree_row_is_replaced(self, tmp_path: Path) -> None:
        import asyncio

        asyncio.run(_seed_repo_with_a_stale_row(tmp_path, with_history_row=False))
        before = asyncio.run(_rows(tmp_path))
        assert ("a.py", "hardcoded_secret", 1, "") in before

        assert run_full_security_rescan(tmp_path, [], {}) is True

        after = asyncio.run(_rows(tmp_path))
        # The stale row named a finding the current scanner does not make for
        # this file's actual content; the rescan must not leave it standing.
        assert ("a.py", "hardcoded_secret", 1, "") not in after

    def test_a_history_row_survives_the_full_rescan(self, tmp_path: Path) -> None:
        import asyncio

        asyncio.run(_seed_repo_with_a_stale_row(tmp_path, with_history_row=True))
        assert run_full_security_rescan(tmp_path, [], {}) is True

        after = asyncio.run(_rows(tmp_path))
        # replace_findings only ever touches commit_sha='' (working-tree) rows.
        assert ("a.py", "hardcoded_secret", 1, "deadbeef") in after

    @pytest.mark.parametrize("missing", ["a.py", "b.py"])
    def test_a_file_without_its_text_means_a_parse_of_its_own(
        self, tmp_path: Path, missing: str
    ) -> None:
        import asyncio

        asyncio.run(_seed_repo_with_a_stale_row(tmp_path, with_history_row=False))
        (tmp_path / "b.py").write_text(_HASH, encoding="utf-8")
        parsed, sources, *_ = persistence._build_repo_graph(tmp_path, [], collect_sources=True)
        del sources[missing]

        assert run_full_security_rescan(
            tmp_path, [], {}, parsed_files=parsed, source_map=sources
        )

        assert asyncio.run(_rows(tmp_path)) == [("b.py", "weak_hash", 5, "")]


_HASH = "import hashlib\n\n\ndef f(x):\n    return hashlib.md5(x)\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("mode", [["--index-only"], ["--no-prose"]])
def test_an_update_that_builds_the_index_rescans_from_that_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: list[str]
) -> None:
    """The first update after an upgrade reads the repo once, not a second time to rescan."""
    import asyncio

    for name in ("a.py", "b.py"):
        (tmp_path / name).write_text(_HASH, encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "one")
    result = CliRunner().invoke(cli, ["init", str(tmp_path), "--yes", *mode])
    release_update_lock(tmp_path)
    assert result.exit_code == 0, result.output
    # As an older scanner left it: b.py's finding is one it did not make.
    _execute(tmp_path, "DELETE FROM security_findings WHERE file_path = 'b.py'")
    state = load_state(tmp_path)
    save_state(tmp_path, {**state, "security_scanner_version": SECURITY_SCANNER_VERSION - 1})
    (tmp_path / "a.py").write_text("X = 1\n" + _HASH, encoding="utf-8")
    _git(tmp_path, "commit", "-qam", "two")

    def second_build(*_args, **_kwargs):
        raise AssertionError("the rescan must use the files this update already parsed")

    monkeypatch.setattr(persistence, "_build_repo_graph", second_build)
    options = mode if mode == ["--index-only"] else []
    result = CliRunner().invoke(cli, ["update", str(tmp_path), *options])
    release_update_lock(tmp_path)

    assert result.exit_code == 0, result.output
    assert "rescan skipped" not in result.output
    assert asyncio.run(_rows(tmp_path)) == [
        ("a.py", "weak_hash", 6, ""),
        ("b.py", "weak_hash", 5, ""),
    ]
    assert load_state(tmp_path)["security_scanner_version"] == SECURITY_SCANNER_VERSION


def _execute(repo_path: Path, statement: str) -> None:
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(repo_path / ".repowise" / "wiki.db")) as db, db:
        db.execute(statement)
