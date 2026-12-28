"""Tests for the ``coverage add`` command boundary."""

from __future__ import annotations

import json

import click
import pytest
from click.testing import CliRunner

from repowise.cli.commands import coverage_cmd
from repowise.cli.main import cli
from repowise.core.analysis.health.coverage import TestCoverage
from repowise.core.persistence.crud.analysis.coverage_map import TestMapWrite


@pytest.mark.parametrize(
    ("extra_args", "expected_verbose"),
    [([], False), (["--verbose"], True)],
)
def test_coverage_add_configures_logging_before_repo_resolution(
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    expected_verbose: bool,
) -> None:
    events: list[tuple[str, bool | None]] = []

    def fake_configure_cli_logging(*, verbose: bool = False) -> None:
        events.append(("logging", verbose))

    def fake_resolve_coverage_repo(_path: str | None) -> None:
        events.append(("repo", None))
        raise click.ClickException("stop after repo resolution")

    monkeypatch.setattr(coverage_cmd, "configure_cli_logging", fake_configure_cli_logging)
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", fake_resolve_coverage_repo)

    result = CliRunner().invoke(cli, ["coverage", "add", *extra_args])

    assert result.exit_code == 1
    assert "stop after repo resolution" in result.output
    assert events == [("logging", expected_verbose), ("repo", None)]


def test_coverage_add_help_lists_verbose() -> None:
    result = CliRunner().invoke(cli, ["coverage", "add", "--help"])

    assert result.exit_code == 0
    assert "--verbose" in result.output


def _no_discovered_reports(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Point the command at an empty repo so auto-discovery finds nothing."""
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", lambda _p: tmp_path)
    monkeypatch.setattr(coverage_cmd, "_discover_context_reports", lambda _p: [])


def test_coverage_add_exits_non_zero_when_it_discovers_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """
    A refresh is scripted as `coverage add ... || exit 1`, so a run that stored
    nothing has to be distinguishable from a complete one by its exit status.
    """
    _no_discovered_reports(monkeypatch, tmp_path)

    result = CliRunner().invoke(cli, ["coverage", "add"])

    assert result.exit_code == 1
    assert "No coverage report found" in result.output


@pytest.mark.parametrize(
    ("stored", "expected_exit"),
    [(("ingested", 3), 0), (("partial", 1), 0), (("unmapped", 0), 1), (("no_index", None), 1)],
)
def test_coverage_add_exit_status_follows_whether_anything_was_stored(
    monkeypatch: pytest.MonkeyPatch, tmp_path, stored: tuple, expected_exit: int
) -> None:
    """
    Every no-op branch inside the ingest returns an outcome that stored nothing
    -- no index, no indexed files, nothing mapped, or --strict with unmapped
    report files. This pins
    the wiring that turns that answer into the process exit status.
    """
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", lambda _p: tmp_path)

    def fake_run_async(coro):
        coro.close()  # never awaited; the DB is not part of this test
        return stored

    monkeypatch.setattr(coverage_cmd, "run_async", fake_run_async)

    report = tmp_path / "lcov.info"
    report.write_text("TN:", encoding="utf-8")

    result = CliRunner().invoke(cli, ["coverage", "add", str(report)])

    assert result.exit_code == expected_exit


def _coverage_add_source() -> str:
    """Source of the `coverage add` callback (Click wraps it in a Command)."""
    import inspect

    return inspect.getsource(coverage_cmd.coverage_add.callback)


def test_strict_counts_unmapped_before_the_resolved_files_branch() -> None:
    """Total mapping loss on the aggregate leg must still be able to trip --strict.

    The count used to be read inside `if resolved.files:`, so the one run where
    every report file failed to map was also the run that saw zero unmapped
    files. With a per-test map present, `map_records` is non-empty, the
    "nothing mapped" branch is skipped, and a --strict run exited 0 having
    stored no per-file coverage at all.

    This is a structural guard, not a behavioural one: the branch lives in the
    async closure that needs a DB session, so this pins the ordering that makes
    the branch reachable rather than the branch itself.
    """
    source = _coverage_add_source()

    assert source.index("unmapped = len(skipped)") < source.index("if resolved.files:"), (
        "the unmapped count must be computed before the resolved.files branch"
    )


def test_strict_failure_is_reported_before_the_success_guidance() -> None:
    """A failing --strict run must not first advise running `repowise health`."""
    source = _coverage_add_source()

    assert source.index("if strict and unmapped:") < source.index(
        "to fold coverage into the defect "
    )


def test_coverage_add_help_documents_strict() -> None:
    result = CliRunner().invoke(cli, ["coverage", "add", "--help"])

    assert result.exit_code == 0
    assert "--strict" in result.output


def test_coverage_add_stamps_live_head_not_stored_column(tmp_path, monkeypatch) -> None:
    """Regression for #1747: coverage describes the working tree, so it must be
    stamped with the live HEAD, not the stored ``head_commit`` column.

    The stored column names the last *indexed* commit. Commit, run tests, then
    ``coverage add`` without an intervening ``repowise update``: the coverage
    describes the working tree, the column names the older indexed commit, and
    they differ. This test fails on main, which stamps the stale column.
    """
    import git as gitpython

    from repowise.cli.commands import coverage_cmd

    # A real repo with one commit; the stored column will claim an older sha.
    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("x = 1\n")
    repo.index.add(["src/foo.py"])
    repo.index.commit("feat: add foo")
    live_head = repo.head.commit.hexsha
    repo.close()

    lcov = tmp_path / "coverage" / "lcov.info"
    lcov.parent.mkdir()
    lcov.write_text("TN:\nSF:src/foo.py\nDA:1,2\nLF:1\nLH:1\nend_of_record\n")

    class _FakeRepoRow:
        id = "repo-1"
        head_commit = "0" * 40  # stale: the indexed commit, not live HEAD

    recorded: dict = {}

    async def _fake_save_coverage_files(session, repository_id, files, **kwargs):
        recorded["sha"] = kwargs.get("ingested_commit_sha")

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def _fake_get_repository_by_path(session, local_path):
        return _FakeRepoRow()

    monkeypatch.setattr(
        "repowise.core.persistence.crud.get_repository_by_path",
        _fake_get_repository_by_path,
    )
    monkeypatch.setattr(
        "repowise.core.persistence.crud.save_coverage_files", _fake_save_coverage_files
    )
    async def _fake_repo_file_keys(session, repo_id):
        return {"src/foo.py"}

    monkeypatch.setattr(coverage_cmd, "_repo_file_keys", _fake_repo_file_keys)
    monkeypatch.setattr(coverage_cmd, "get_db_url_for_repo", lambda path: "sqlite:///:memory:")
    monkeypatch.setattr("repowise.core.persistence.database.has_db_store", lambda _p=None: True)

    async def _no_reconcile(_url):
        return None

    monkeypatch.setattr(coverage_cmd, "reconcile_schema_best_effort", _no_reconcile)
    monkeypatch.setattr("repowise.core.persistence.create_engine", lambda url: object())
    monkeypatch.setattr("repowise.core.persistence.create_session_factory", lambda engine: object())
    monkeypatch.setattr("repowise.core.persistence.get_session", lambda sf: _FakeSession())

    result = CliRunner().invoke(
        cli, ["coverage", "add", str(lcov), "--path", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert recorded["sha"] == live_head
    assert recorded["sha"] != _FakeRepoRow.head_commit


def test_coverage_add_stamps_a_leftover_report_at_the_commit_it_measured(
    tmp_path, monkeypatch
) -> None:
    """Regression for the P1 on #3935: the stamp follows the reports that gave
    rows, not every file discovery turned up.

    Two commits a week apart, a report from the first afternoon, and an empty
    leftover from months ago sitting in the same directory. The aggregate is
    measured at the first commit, so that is what gets stamped — live HEAD
    would strand the drift check on a tree the report never saw. The leftover
    is skipped by the parser, so its date must not enter the arithmetic: had it,
    no commit would predate it and the writer would fall back to live HEAD.
    """
    import os
    from datetime import UTC, datetime

    import git as gitpython

    from repowise.cli.commands import coverage_cmd

    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "foo.py").write_text("x = 1\n")
    repo.index.add(["src/foo.py"])
    july = int(datetime(2026, 7, 3, 12, 0, tzinfo=UTC).timestamp())
    measured_at_commit = repo.index.commit(
        "feat: add foo",
        commit_date=datetime.fromtimestamp(july, UTC).strftime("%Y-%m-%d %H:%M:%S +0000"),
        author_date=datetime.fromtimestamp(july, UTC).strftime("%Y-%m-%d %H:%M:%S +0000"),
    ).hexsha

    lcov = tmp_path / "coverage" / "lcov.info"
    lcov.parent.mkdir()
    lcov.write_text("TN:\nSF:src/foo.py\nDA:1,2\nLF:1\nLH:1\nend_of_record\n")
    # Written by the suite an hour after that commit.
    run = july + 3600
    os.utime(lcov, (run, run))
    # A leftover nobody deleted, months older and yielding nothing.
    stale = tmp_path / "coverage" / "stale.info"
    stale.write_text("")
    old = int(datetime(2020, 1, 1, tzinfo=UTC).timestamp())
    os.utime(stale, (old, old))

    (tmp_path / "src" / "bar.py").write_text("y = 2\n")
    repo.index.add(["src/bar.py"])
    live_head = repo.index.commit("feat: add bar").hexsha
    repo.close()

    class _FakeRepoRow:
        id = "repo-1"
        head_commit = None

    recorded: dict = {}

    async def _fake_save_coverage_files(session, repository_id, files, **kwargs):
        recorded["sha"] = kwargs.get("ingested_commit_sha")

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    async def _fake_get_repository_by_path(session, local_path):
        return _FakeRepoRow()

    monkeypatch.setattr(
        "repowise.core.persistence.crud.get_repository_by_path",
        _fake_get_repository_by_path,
    )
    monkeypatch.setattr(
        "repowise.core.persistence.crud.save_coverage_files", _fake_save_coverage_files
    )

    async def _fake_repo_file_keys(session, repo_id):
        return {"src/foo.py", "src/bar.py"}

    monkeypatch.setattr(coverage_cmd, "_repo_file_keys", _fake_repo_file_keys)
    monkeypatch.setattr(coverage_cmd, "get_db_url_for_repo", lambda path: "sqlite:///:memory:")
    monkeypatch.setattr("repowise.core.persistence.database.has_db_store", lambda _p=None: True)

    async def _no_reconcile(_url):
        return None

    monkeypatch.setattr(coverage_cmd, "reconcile_schema_best_effort", _no_reconcile)
    monkeypatch.setattr("repowise.core.persistence.create_engine", lambda url: object())
    monkeypatch.setattr(
        "repowise.core.persistence.create_session_factory", lambda engine: object()
    )
    monkeypatch.setattr("repowise.core.persistence.get_session", lambda sf: _FakeSession())

    result = CliRunner().invoke(
        cli, ["coverage", "add", str(lcov), str(stale), "--path", str(tmp_path)]
    )

    assert result.exit_code == 0, result.output
    assert recorded["sha"] == measured_at_commit
    assert recorded["sha"] != live_head


def _fake_ingest(monkeypatch: pytest.MonkeyPatch, tmp_path, keys: set[str]) -> list:
    """Run `coverage add` against *tmp_path* with *keys* indexed; returns the stored rows."""

    class _Row:
        id = "repo-1"
        head_commit = None

    class _Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Engine:
        async def dispose(self):
            return None

    stored: list = []

    async def _save(session, repository_id, files, **kwargs):
        stored.extend(files)

    async def _repo(session, local_path):
        return _Row()

    async def _keys(session, repo_id):
        return keys

    async def _noop(_url):
        return None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", lambda _p: tmp_path)
    monkeypatch.setattr(coverage_cmd, "_repo_file_keys", _keys)
    monkeypatch.setattr(coverage_cmd, "get_db_url_for_repo", lambda path: "sqlite:///:memory:")
    monkeypatch.setattr("repowise.core.persistence.database.has_db_store", lambda _p=None: True)
    monkeypatch.setattr(coverage_cmd, "reconcile_schema_best_effort", _noop)
    monkeypatch.setattr("repowise.cli.helpers.reconcile_schema_best_effort", _noop)
    monkeypatch.setattr("repowise.core.persistence.crud.get_repository_by_path", _repo)
    monkeypatch.setattr("repowise.core.persistence.crud.save_coverage_files", _save)
    monkeypatch.setattr("repowise.core.persistence.create_engine", lambda url: _Engine())
    monkeypatch.setattr("repowise.core.persistence.create_session_factory", lambda e: object())
    monkeypatch.setattr("repowise.core.persistence.get_session", lambda sf: _Session())
    return stored


def _lcov(path, source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"SF:{source}\nDA:1,1\nend_of_record\n", encoding="utf-8")


def test_coverage_add_expands_a_glob(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"a.py", "b.py"})
    _lcov(tmp_path / "artifacts" / "one" / "lcov.info", "a.py")
    _lcov(tmp_path / "artifacts" / "two" / "lcov.info", "b.py")

    result = CliRunner().invoke(cli, ["coverage", "add", "artifacts/**/lcov.info"])

    assert result.exit_code == 0, result.output
    assert sorted(f.file_path for f in stored) == ["a.py", "b.py"]


def test_coverage_add_applies_a_prefix_to_every_match(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"web/src/a.ts", "src/a.ts"})
    _lcov(tmp_path / "web" / "coverage" / "lcov.info", "src/a.ts")

    result = CliRunner().invoke(cli, ["coverage", "add", "web/*/lcov.info=web"])

    assert result.exit_code == 0, result.output
    assert [f.file_path for f in stored] == ["web/src/a.ts"]


def test_coverage_add_rejects_an_argument_matching_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"a.py"})

    result = CliRunner().invoke(cli, ["coverage", "add", "nope/**/lcov.info"])

    assert result.exit_code == 2
    assert "no coverage report matches nope/**/lcov.info" in result.output


def test_coverage_add_adds_the_repo_hook_and_says_so(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    import json

    from repowise.cli.commands.augment_cmd import coverage_reingest
    from repowise.cli.editor_integrations import claude_config

    _fake_ingest(monkeypatch, tmp_path, {"a.py"})
    _lcov(tmp_path / "lcov.info", "a.py")
    (tmp_path / ".repowise").mkdir(exist_ok=True)
    (tmp_path / ".repowise" / "wiki.db").write_bytes(b"")
    user = tmp_path / "user-settings.json"
    entry = {"matcher": "Read", "hooks": [{"command": claude_config._AUGMENT_HOOK_COMMAND}]}
    user.write_text(json.dumps({"hooks": {"PostToolUse": [entry]}}), encoding="utf-8")
    monkeypatch.setattr(claude_config, "_claude_code_settings_path", lambda: user)
    monkeypatch.setattr(coverage_reingest, "last_ingest_time", lambda _db: 1.0)
    monkeypatch.delenv("REPOWISE_HOOK_COVERAGE_REINGEST", raising=False)
    config = tmp_path / ".repowise" / "config.yaml"

    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info"])  # off by default
    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".claude" / "settings.local.json").exists()

    config.write_text("hooks:\n  coverage_reingest: true\n", encoding="utf-8")
    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info"])

    assert result.exit_code == 0, result.output
    assert "this repository only" in result.output
    assert (tmp_path / ".claude" / "settings.local.json").is_file()

    (tmp_path / ".repowise" / "config.yaml").write_text(
        "hooks:\n  coverage_reingest: false\n", encoding="utf-8"
    )
    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info"])
    assert "Removed the coverage re-ingest hook" in result.output
    assert not (tmp_path / ".claude" / "settings.local.json").exists()


def test_init_and_update_keep_the_repo_hook_in_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """Both store coverage, so both sync the hook: update on every outcome, init after setup."""
    import inspect

    from repowise.cli.commands.augment_cmd import coverage_reingest
    from repowise.cli.commands.init_cmd import _finish as init_finish
    from repowise.cli.commands.update_cmd import command as update_command

    calls: list = []
    monkeypatch.setattr(coverage_reingest, "sync_repo_hook", lambda repo, _c: calls.append(repo))
    monkeypatch.setattr(
        "repowise.cli.editor_setup.refresh_editor_project_files", lambda *a, **k: None
    )
    update_command._refresh_editor_stamp(tmp_path, None)
    assert calls == [tmp_path]
    assert "sync_repo_hook(repo_path, console)" in inspect.getsource(init_finish._write_editor_files)


def _coverage_data(path, context: str | None, source) -> None:
    """A real coverage.py ``.coverage`` with lines 1-2 of *source* run under *context*."""
    coverage = pytest.importorskip("coverage")
    data = coverage.CoverageData(basename=str(path))
    if context:
        data.set_context(context)
    data.add_lines({str(source): [1, 2]})
    data.write()


def test_coverage_add_dot_coverage_builds_the_map_and_says_why_no_per_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})
    mapped: list = []

    async def _save_map(session, repository_id, records, **kwargs):
        mapped.extend(records)
        return TestMapWrite(written=len(records))

    monkeypatch.setattr("repowise.core.persistence.crud.save_test_coverage", _save_map)
    _coverage_data(tmp_path / ".coverage", "tests/test_a.py::test_one|run", tmp_path / "src" / "a.py")

    result = CliRunner().invoke(cli, ["coverage", "add", ".coverage"])

    assert result.exit_code == 0, result.output
    # No executable-line set in the file, so no per-file row; the map is built.
    assert stored == []
    assert [(r.file_path, r.covered_lines) for r in mapped] == [("src/a.py", [1, 2])]
    assert "coverage lcov" in " ".join(result.output.split())


def test_a_map_only_ingest_reports_the_files_it_mapped(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})

    async def _save_map(session, repository_id, records, **kwargs):
        return TestMapWrite(written=len(records))

    monkeypatch.setattr("repowise.core.persistence.crud.save_test_coverage", _save_map)
    _coverage_data(tmp_path / ".coverage", "tests/test_a.py::test_one|run", tmp_path / "src" / "a.py")
    seen = _outcomes(monkeypatch)

    result = CliRunner().invoke(cli, ["coverage", "add", ".coverage"])

    assert result.exit_code == 0, result.output
    assert seen == [{"outcome": "ingested", "files_matched_bucket": "1-9"}]


def test_coverage_add_dot_coverage_without_contexts_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})
    _coverage_data(tmp_path / ".coverage", None, tmp_path / "src" / "a.py")

    result = CliRunner().invoke(cli, ["coverage", "add", ".coverage"])

    output = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert stored == []
    assert "coverage lcov" in output
    assert "Nothing was stored." in output
    # The paths were never the problem, so no prefix advice.
    assert "strip_prefix" not in output


_MONOREPO_KEYS = {"web/src/a.py", "api/src/a.py", "web/src/b.py", "api/src/b.py", "web/src/c.py"}


def _package_report(tmp_path) -> None:
    """A web package's lcov, paths from the package root: two tie, one maps."""
    (tmp_path / "lcov.info").write_text(
        "".join(f"SF:src/{n}.py\nDA:1,1\nend_of_record\n" for n in "abc"), encoding="utf-8"
    )


def test_coverage_add_stores_nothing_from_a_partial_mapping_and_suggests_a_prefix(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, _MONOREPO_KEYS)
    _package_report(tmp_path)

    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info"])

    output = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert stored == []
    assert "nothing was stored" in output
    assert "set coverage.path_prefix: web in .repowise/config.yaml" in output
    assert "--allow-partial" in output


def test_coverage_add_allow_partial_stores_the_flagged_fragment(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, _MONOREPO_KEYS)
    _package_report(tmp_path)

    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info", "--allow-partial"])

    assert result.exit_code == 0, result.output
    assert [f.file_path for f in stored] == ["web/src/c.py"]
    assert "flagged partial" in " ".join(result.output.split())


def test_coverage_add_withholds_a_partial_per_test_map(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})
    mapped: list = []

    async def _save_map(session, repository_id, records, **kwargs):
        mapped.extend(records)
        return TestMapWrite(written=len(records))

    monkeypatch.setattr("repowise.core.persistence.crud.save_test_coverage", _save_map)
    coverage = pytest.importorskip("coverage")
    data = coverage.CoverageData(basename=str(tmp_path / ".coverage"))
    data.set_context("tests/test_a.py::test_one|run")
    data.add_lines({str(tmp_path / n): [1] for n in ("src/a.py", "gone/b.py", "gone/c.py")})
    data.write()

    result = CliRunner().invoke(cli, ["coverage", "add", ".coverage"])

    assert result.exit_code == 1, result.output
    assert mapped == []
    assert "More than half the per-test map did not map" in " ".join(result.output.split())


def test_coverage_add_maps_a_package_per_test_lcov_like_its_aggregate(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    keys = {
        "packages/web/src/a.py",
        "packages/api/src/a.py",
        "packages/web/src/b.py",
        "packages/api/src/b.py",
    }
    stored = _fake_ingest(monkeypatch, tmp_path, keys)
    mapped: list = []

    async def _save_map(session, repository_id, records, **kwargs):
        mapped.extend(records)
        return TestMapWrite(written=len(records))

    monkeypatch.setattr("repowise.core.persistence.crud.save_test_coverage", _save_map)
    report = tmp_path / "packages" / "web" / "coverage" / "lcov.info"
    report.parent.mkdir(parents=True)
    report.write_text(
        "".join(
            f"TN:tests/test_{n}.py::test_one|run\nSF:src/{n}.py\nDA:1,1\nend_of_record\n"
            for n in "ab"
        ),
        encoding="utf-8",
    )

    result = CliRunner().invoke(cli, ["coverage", "add", "packages/web/coverage/lcov.info"])

    assert result.exit_code == 0, result.output
    expected = ["packages/web/src/a.py", "packages/web/src/b.py"]
    assert sorted(f.file_path for f in stored) == expected
    assert sorted(r.file_path for r in mapped) == expected


def _outcomes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Capture what ``coverage add`` reports for its ``command_run`` event."""
    from repowise.cli.platform import telemetry

    seen: list[dict] = []
    monkeypatch.setattr(telemetry, "add_command_outcome", lambda **f: seen.append(f))
    return seen


def test_coverage_add_reports_no_report_when_discovery_finds_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _no_discovered_reports(monkeypatch, tmp_path)
    seen = _outcomes(monkeypatch)

    CliRunner().invoke(cli, ["coverage", "add"])

    assert seen == [{"outcome": "no_report"}, {"failure_reason": "no_report"}]


def test_coverage_add_reports_an_ingest_and_a_bucket_of_matched_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"secret/a.py", "secret/b.py"})
    _lcov(tmp_path / "one" / "lcov.info", "secret/a.py")
    _lcov(tmp_path / "two" / "lcov.info", "secret/b.py")
    seen = _outcomes(monkeypatch)

    result = CliRunner().invoke(cli, ["coverage", "add", "*/lcov.info"])

    assert result.exit_code == 0, result.output
    assert seen == [{"outcome": "ingested", "files_matched_bucket": "1-9"}]


@pytest.mark.parametrize(
    ("args", "outcome"),
    [(["lcov.info"], "mostly_unmapped"), (["lcov.info", "--allow-partial"], "partial")],
)
def test_coverage_add_reports_a_partial_mapping(
    monkeypatch: pytest.MonkeyPatch, tmp_path, args: list[str], outcome: str
) -> None:
    _fake_ingest(monkeypatch, tmp_path, _MONOREPO_KEYS)
    _package_report(tmp_path)
    seen = _outcomes(monkeypatch)

    CliRunner().invoke(cli, ["coverage", "add", *args])

    assert seen[0] == {"outcome": outcome, "files_matched_bucket": "1-9"}
    # A run that stored nothing ends with the reason it stopped.
    assert seen[1:] == ([] if outcome == "partial" else [{"failure_reason": outcome}])


def test_coverage_add_reports_a_report_that_maps_nowhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})
    _lcov(tmp_path / "lcov.info", "elsewhere/z.py")
    seen = _outcomes(monkeypatch)

    result = CliRunner().invoke(cli, ["coverage", "add", "lcov.info"])

    assert result.exit_code == 1
    assert seen == [
        {"outcome": "mostly_unmapped", "files_matched_bucket": "0"},
        {"failure_reason": "mostly_unmapped"},
    ]


def test_every_outcome_that_stores_nothing_has_a_failure_reason() -> None:
    from repowise.cli.commands.coverage_cmd import _FAILURE_REASONS, _STORED, INGEST_OUTCOMES
    from repowise.cli.errors import FAILURE_REASONS

    assert set(_FAILURE_REASONS) == INGEST_OUTCOMES - _STORED
    assert set(_FAILURE_REASONS.values()) <= FAILURE_REASONS.keys()


def test_every_ingest_outcome_is_documented() -> None:
    from pathlib import Path

    doc = (Path(__file__).resolve().parents[3] / "docs" / "reference" / "TELEMETRY.md").read_text(
        encoding="utf-8"
    )
    section = doc.split("`coverage add` reports", 1)[1].split("\n\n", 1)[0]
    for outcome in coverage_cmd.INGEST_OUTCOMES:
        assert f"`{outcome}`" in section, outcome
    assert "`files_matched_bucket`" in section


def test_coverage_export_writes_the_stored_map_and_fails_without_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from repowise.core.persistence.crud.analysis import coverage_map

    _fake_ingest(monkeypatch, tmp_path, set())
    stored = coverage_map.per_test_map_from_records(
        [TestCoverage(test_id="t1", file_path="src/a.py", covered_lines=[1, 2])], "coverage.py"
    )
    found: list = [None]

    async def _get(session, repository_id):
        return found[0]

    monkeypatch.setattr(coverage_map, "get_per_test_map", _get)

    missing = CliRunner().invoke(cli, ["coverage", "export"])
    assert missing.exit_code == 1
    assert "No per-test map" in missing.output

    found[0] = stored
    result = CliRunner().invoke(cli, ["coverage", "export", "-o", "map.json.gz"])
    assert result.exit_code == 0, result.output
    raw = (tmp_path / "map.json.gz").read_bytes()
    assert coverage_map.load_per_test_map(raw, max_bytes=1_000_000) == stored
    assert "1 tests, 1 test-file pairs" in result.output


def test_coverage_export_reads_a_per_test_report_without_an_index(tmp_path, monkeypatch) -> None:
    from repowise.core.persistence.crud.analysis import coverage_map

    monkeypatch.chdir(tmp_path)
    (tmp_path / "tests.lcov").write_text(
        "TN:t1\nSF:src/a.py\nDA:1,1\nDA:2,1\nend_of_record\n", encoding="utf-8"
    )

    result = CliRunner().invoke(cli, ["coverage", "export", "tests.lcov", "-o", "map.json.gz"])

    assert result.exit_code == 0, result.output
    tmap = coverage_map.load_per_test_map(
        (tmp_path / "map.json.gz").read_bytes(), max_bytes=1_000_000
    )
    assert tmap.tests == (("t1", None),)
    assert tmap.sources == {"src/a.py": (1, '[[0,"1-2"]]')}
    plain = tmp_path / "plain.lcov"
    plain.write_text("SF:src/a.py\nDA:1,1\nend_of_record\n", encoding="utf-8")
    assert CliRunner().invoke(cli, ["coverage", "export", str(plain)]).exit_code == 1
    absent = CliRunner().invoke(cli, ["coverage", "export", "nowhere.coverage"])
    assert absent.exit_code == 2
    assert "does not exist" in absent.output
    assert "No per-test map" not in absent.output


def _status_index(tmp_path) -> str:
    """An index whose report names three of four production files (#5873)."""
    import asyncio

    from repowise.core.analysis.health.coverage import file_coverage
    from repowise.core.analysis.health.coverage.discovery import (
        CoverageProvenance,
        CoverageScope,
    )
    from repowise.core.persistence import create_session_factory, get_session
    from repowise.core.persistence.database import create_engine, init_db
    from repowise.core.persistence.models import HealthFileMetric, Repository
    from tests.unit.persistence.helpers import save_indexed_coverage

    url = f"sqlite+aiosqlite:///{tmp_path / 'wiki.db'}"

    async def build() -> None:
        engine = create_engine(url)
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(Repository(
                    id="r1",
                    name="calc",
                    local_path=str(tmp_path),
                    url="",
                    settings_json=json.dumps({"exclude_patterns": ["src/calc/vendor/"]}),
                ))
                await session.flush()
                for path, origin, nloc in [
                    ("src/calc/a.py", "production", 4),
                    ("src/calc/b.py", "production", 4),
                    ("src/calc/c.py", "production", 4),
                    ("src/calc/d.py", "production", 4),
                    ("src/calc/[slug].py", "production", 4),
                    ("src/calc/gen/parser.py", "production", 40),
                    ("src/calc/gen/keep.py", "production", 4),
                    ("src/calc/vendor/lib.py", "production", 40),
                    ("src/calc/__init__.py", "production", 0),
                    ("tests/test_calc.py", "test", 6),
                    ("web/app.ts", "production", 5),
                ]:
                    session.add(HealthFileMetric(
                        repository_id="r1", file_path=path, code_origin=origin, nloc=nloc
                    ))
                files = [file_coverage(f"src/calc/{n}.py", [1, 2], [1, 2]) for n in "abc"]
                # Ingested with ``coverage.ignore: ["src/calc/gen/", "!src/calc/gen/keep.py"]``.
                scope = CoverageScope(
                    report_formats=("lcov",), ignore=("src/calc/gen/", "!src/calc/gen/keep.py")
                )
                await save_indexed_coverage(
                    session,
                    "r1",
                    files,
                    source_format="lcov",
                    provenance=CoverageProvenance(source_formats=("lcov",), scope=scope),
                )
        finally:
            await engine.dispose()

    asyncio.run(build())
    return url


def test_coverage_status_names_indexed_production_files_the_report_leaves_out(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _status_index(tmp_path)
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", lambda repo, fmt="table": tmp_path)
    monkeypatch.setattr(coverage_cmd, "get_db_url_for_repo", lambda path: url)
    monkeypatch.setattr("repowise.core.persistence.database.has_db_store", lambda _p=None: True)

    text = CliRunner().invoke(cli, ["coverage", "status"])
    assert text.exit_code == 0, text.output
    assert "Files:  3" in text.output
    # The empty module has nothing to cover, the test file is not production, a
    # .ts file is not a type this Python report measured, coverage.ignore left out
    # src/calc/gen/ except keep.py, and the repository's exclude_patterns keep out
    # src/calc/vendor/.
    # Brackets in a path survive the console's markup.
    assert (
        "Not in the report: 3 indexed production file(s) "
        "(src/calc/[slug].py, src/calc/d.py, src/calc/gen/keep.py)" in text.output
    )

    as_json = CliRunner().invoke(cli, ["coverage", "status", "--format", "json"])
    coverage = json.loads(as_json.output)["coverage"]
    assert coverage["unreported_file_count"] == 3
    assert coverage["unreported_files"] == [
        "src/calc/[slug].py",
        "src/calc/d.py",
        "src/calc/gen/keep.py",
    ]
    assert coverage["file_count"] == 3


def test_coverage_unindexed_repo_reports_no_index_and_creates_no_store(tmp_path) -> None:
    cov_file = tmp_path / "coverage.lcov"
    cov_file.write_text("TN:\nSF:src/a.py\nDA:1,1\nend_of_record\n")

    # 1. coverage add returns exit code 1 and prints warning
    add_result = CliRunner().invoke(cli, ["coverage", "add", str(cov_file), "--path", str(tmp_path)])
    assert add_result.exit_code == 1, add_result.output
    assert "No index yet. Run `repowise init`" in add_result.output

    # 2. coverage status returns exit code 0 and prints notice
    status_result = CliRunner().invoke(cli, ["coverage", "status", "--path", str(tmp_path)])
    assert status_result.exit_code == 0, status_result.output
    assert "No index yet. Run `repowise init`." in status_result.output

    # 3. coverage status --format json returns exit code 0 with indexed: False
    json_result = CliRunner().invoke(cli, ["coverage", "status", "--path", str(tmp_path), "--format", "json"])
    assert json_result.exit_code == 0, json_result.output
    data = json.loads(json_result.output[json_result.output.index("{") :])
    assert data["indexed"] is False

    # 4. No .repowise/wiki.db file is created
    assert not (tmp_path / ".repowise" / "wiki.db").exists()


def test_a_dot_coverage_beside_its_report_is_named_for_the_map_it_built(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})

    async def _save_map(session, repository_id, records, **kwargs):
        return TestMapWrite(written=len(records))

    monkeypatch.setattr("repowise.core.persistence.crud.save_test_coverage", _save_map)
    _coverage_data(tmp_path / ".coverage", "tests/test_a.py::test_one|run", tmp_path / "src" / "a.py")
    (tmp_path / "coverage.xml").write_text(
        '<coverage><packages><package><classes><class filename="src/a.py"><lines>'
        '<line number="1" hits="1"/><line number="2" hits="0"/></lines></class></classes>'
        "</package></packages></coverage>"
    )

    result = CliRunner().invoke(cli, ["coverage", "add", "coverage.xml", ".coverage"])

    output = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    # What setup's ingest line passes: the file did its job, nothing reads as a mistake.
    assert ".coverage: used for the test-to-code map; per-file coverage comes from coverage.xml." in output
    assert "gives no per-file coverage" not in output


def test_the_per_test_map_hint_names_pytest_only_where_pytest_runs(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url = _status_index(tmp_path)
    monkeypatch.setattr(coverage_cmd, "_resolve_coverage_repo", lambda repo, fmt="table": tmp_path)
    monkeypatch.setattr(coverage_cmd, "get_db_url_for_repo", lambda path: url)
    monkeypatch.setattr("repowise.core.persistence.database.has_db_store", lambda _p=None: True)
    (tmp_path / "package.json").write_text('{"name": "w", "scripts": {"test": "mocha"}}')

    node = CliRunner().invoke(cli, ["coverage", "status"])
    assert node.exit_code == 0, node.output
    assert "pytest" not in node.output

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "calc"\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text("def test_a():\n    pass\n")
    python = CliRunner().invoke(cli, ["coverage", "status"])
    assert "No test-to-code map yet - record one with pytest --cov" in " ".join(python.output.split())


def test_coverage_add_notes_empty_jacoco_report_by_relative_path_and_ingests_rest(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"core/src/main/java/com/acme/App.java"})
    empty_xml = tmp_path / "empty" / "target" / "site" / "jacoco" / "jacoco.xml"
    empty_xml.parent.mkdir(parents=True)
    empty_xml.write_text('<?xml version="1.0"?><report name="empty"/>', encoding="utf-8")

    real_xml = tmp_path / "core" / "target" / "site" / "jacoco" / "jacoco.xml"
    real_xml.parent.mkdir(parents=True)
    real_xml.write_text(
        '<?xml version="1.0"?><report name="core">'
        '<package name="com/acme"><sourcefile name="App.java">'
        '<line nr="1" mi="0" ci="1"/>'
        "</sourcefile></package></report>",
        encoding="utf-8",
    )

    result = CliRunner().invoke(cli, ["coverage", "add", "**/target/site/jacoco/jacoco.xml"])

    output = " ".join(result.output.split())
    assert result.exit_code == 0, result.output
    assert "empty/target/site/jacoco/jacoco.xml: measured no files, skipped" in output
    assert "no coverage entries" not in output
    assert [f.file_path for f in stored] == ["core/src/main/java/com/acme/App.java"]


def test_coverage_add_when_only_empty_or_unrecognized_reports_stores_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"core/src/main/java/com/acme/App.java"})
    empty_xml = tmp_path / "empty" / "target" / "site" / "jacoco" / "jacoco.xml"
    empty_xml.parent.mkdir(parents=True)
    empty_xml.write_text('<?xml version="1.0"?><report name="empty"/>', encoding="utf-8")
    bad_report = tmp_path / "bad.xml"
    bad_report.write_text("not a report", encoding="utf-8")

    result = CliRunner().invoke(cli, ["coverage", "add", str(empty_xml), str(bad_report)])

    output = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert stored == []
    assert "empty/target/site/jacoco/jacoco.xml: measured no files, skipped" in output
    assert "bad.xml: no coverage entries (detected=unknown)" in output
    assert "Nothing was stored." in output


def test_coverage_add_forced_format_on_mismatched_content_keeps_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    stored = _fake_ingest(monkeypatch, tmp_path, {"src/a.py"})
    bad_report = tmp_path / "mismatched.xml"
    bad_report.write_text('<?xml version="1.0"?><report name="empty"/>', encoding="utf-8")

    result = CliRunner().invoke(
        cli, ["coverage", "add", "--format", "lcov", str(bad_report)]
    )

    output = " ".join(result.output.split())
    assert result.exit_code == 1, result.output
    assert stored == []
    assert "mismatched.xml: no coverage entries (detected=lcov)" in output
    assert "measured no files, skipped" not in output
    assert "Nothing was stored." in output
