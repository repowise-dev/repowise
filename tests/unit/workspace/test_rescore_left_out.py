"""A re-score of every file stands in for the changed files' own health pass.

When it fails, that pass runs after all and the store holds what an update without a
re-score writes. What neither pass could score stays owed.
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.analysis.health import HealthAnalyzer
from repowise.core.analysis.lineage import mint_lineage
from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle
from repowise.core.persistence import (
    create_engine,
    create_session_factory,
    get_session,
    init_db,
    upsert_repository,
)
from repowise.core.persistence.crud import replace_dead_code_findings
from repowise.core.persistence.database import resolve_db_url
from repowise.core.pipeline.incremental import rescore
from repowise.core.pipeline.incremental.graph_seed import _CACHE_NAME, save_health_usage
from repowise.core.pipeline.incremental.rescore import LeftOutPass, score_left_out
from repowise.core.workspace.update import get_head_commit, update_single_repo_index
from tests.unit.persistence.test_dead_code_ran import _error_group, _finding, _node, _run
from tests.unit.workspace.test_incremental_update import (
    _git,
    _make_git_repo,
    _mark_indexed,
    forbid_full_pipeline,  # noqa: F401 (fixture)
)

pytestmark = pytest.mark.usefixtures("forbid_full_pipeline")


def _branchy(name: str, branches: int) -> str:
    tests = "".join(f"    if a > {i}:\n        a += {i}\n" for i in range(branches))
    return f"def {name}(a):\n{tests}    return a\n"


@pytest.fixture(autouse=True)
def _one_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same commits in every repository, and each store in its own repository."""
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, "2026-01-05T12:00:00+0000")
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    monkeypatch.delenv("REPOWISE_DATABASE_URL", raising=False)


def _read(repo: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn:
        return sorted(conn.execute(sql).fetchall(), key=repr)


def _scored(repo: Path) -> dict[str, list[tuple]]:
    return {
        "metrics": _read(repo, "SELECT file_path, score, max_ccn FROM health_file_metrics"),
        "findings": _read(repo, "SELECT file_path, biomarker_type, severity FROM health_findings"),
        "symbols": _read(repo, "SELECT file_path, name, complexity_estimate FROM wiki_symbols"),
        "facts": _read(repo, "SELECT symbol_id, body_digest FROM function_facts"),
        "snapshots": _read(repo, "SELECT count(*) FROM health_snapshots"),
    }


def _lineage(repo: Path, name: str) -> object:
    [(lineage,)] = _read(
        repo, f"SELECT lineage_id FROM function_facts WHERE symbol_id LIKE '%::{name}'"
    )
    return lineage


def _repo_with_a_rename(tmp_path: Path, name: str) -> tuple[Path, object]:
    """An indexed repository, then a commit that renames a file with an edit; and the
    lineage its function had."""
    repo = _make_git_repo(tmp_path, name)
    _mark_indexed(repo, get_head_commit(repo))
    (repo / "busy.py").write_text(_branchy("busy", 12))
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "busy")
    asyncio.run(update_single_repo_index(repo, rescore_health=True))
    _mark_indexed(repo, get_head_commit(repo))
    lineage = _lineage(repo, "busy")
    assert lineage

    _git(repo, "mv", "busy.py", "hectic.py")
    (repo / "hectic.py").write_text(_branchy("busy", 13))
    (repo / "a.py").write_text(_branchy("alpha", 4))
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "rename")
    return repo, lineage


async def _fails(*_args, **_kwargs):
    raise RuntimeError("no memory")


def test_a_failed_rescore_leaves_what_an_update_without_one_stores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain, _ = _repo_with_a_rename(tmp_path, "plain")
    repo, lineage = _repo_with_a_rename(tmp_path, "failed")
    assert asyncio.run(update_single_repo_index(plain)).error is None
    monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)

    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_rescored, result.health_owed) == (None, False, True)
    # The changed files are scored, so their range is not owed: only the re-score is.
    assert result.pending_repair is None
    stored = _scored(repo)
    assert stored == _scored(plain)
    assert ("hectic.py", "busy", 14) in stored["symbols"]
    assert _lineage(repo, "busy") == lineage


def test_a_rescore_follows_a_function_through_the_rename(tmp_path: Path) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")

    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_rescored) == (None, True)
    assert _lineage(repo, "busy") == lineage


def _facts_of(repo: Path, path: str) -> list[tuple]:
    return _read(repo, f"SELECT symbol_id FROM function_facts WHERE symbol_id LIKE '{path}::%'")


def _waiting(repo: Path) -> list[tuple]:
    """The function rows of code that is not in the index."""
    return _read(
        repo,
        "SELECT symbol_id FROM function_facts WHERE symbol_id NOT IN "
        "(SELECT node_id FROM graph_nodes)",
    )


def _update_without_health(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def _broken(*_args, **_kwargs):
        raise RuntimeError("no walker")

    with monkeypatch.context() as failing:
        failing.setattr(HealthAnalyzer, "analyze", _broken)
        result = asyncio.run(update_single_repo_index(repo))
    assert (result.error, result.pending_repair["steps"]) == (None, ["Health analysis"])


@pytest.mark.parametrize("rescored", [False, True], ids=["the change alone", "every file"])
def test_the_health_write_after_a_failed_one_still_pairs_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rescored: bool
) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")
    _update_without_health(repo, monkeypatch)
    # The old rows wait for the write that pairs them.
    assert _facts_of(repo, "busy.py") == [("busy.py::busy",)]

    assert asyncio.run(update_single_repo_index(repo, rescore_health=rescored)).error is None

    assert _lineage(repo, "busy") == lineage
    assert _facts_of(repo, "busy.py") == _waiting(repo) == []


@pytest.mark.parametrize("due", [False, True], ids=["the change alone", "for a failed re-score"])
def test_a_pass_that_could_not_read_the_new_file_leaves_the_old_rows_for_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, due: bool
) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")
    analyze = HealthAnalyzer.analyze

    def _unread(self, *args, **kwargs):
        report = analyze(self, *args, **kwargs)
        report.incomplete = frozenset({"hectic.py"})
        report.function_facts = [
            row for row in report.function_facts if not row["symbol_id"].startswith("hectic.py")
        ]
        return report

    with monkeypatch.context() as failing:
        failing.setattr(HealthAnalyzer, "analyze", _unread)
        failing.setattr(rescore, "rescore_health_from_store", _fails)
        result = asyncio.run(update_single_repo_index(repo, rescore_health=due))
    assert result.pending_repair["steps"] == ["Health analysis"]
    assert _facts_of(repo, "busy.py") == [("busy.py::busy",)]

    assert asyncio.run(update_single_repo_index(repo)).error is None

    assert _lineage(repo, "busy") == lineage
    assert _facts_of(repo, "busy.py") == _waiting(repo) == []


@pytest.mark.parametrize("rescored", [False, True], ids=["the change alone", "every file"])
def test_the_rows_of_a_deleted_file_go_with_the_health_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rescored: bool
) -> None:
    repo, _ = _repo_with_a_rename(tmp_path, "repo")
    _git(repo, "rm", "hectic.py")
    _git(repo, "commit", "-m", "delete")
    _update_without_health(repo, monkeypatch)
    assert _facts_of(repo, "busy.py") == [("busy.py::busy",)]

    assert asyncio.run(update_single_repo_index(repo, rescore_health=rescored)).error is None

    assert _facts_of(repo, "busy.py") == _waiting(repo) == []


@pytest.mark.parametrize("rescored", [False, True], ids=["the change alone", "every file"])
@pytest.mark.parametrize("moved", [True, False], ids=["moved", "deleted"])
def test_an_uncommitted_deletion_waits_for_the_commit_that_says_what_became_of_it(
    tmp_path: Path, moved: bool, rescored: bool
) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")
    asyncio.run(update_single_repo_index(repo))
    _mark_indexed(repo, get_head_commit(repo))
    body = (repo / "hectic.py").read_text()
    (repo / "hectic.py").unlink()
    result = asyncio.run(update_single_repo_index(repo, include_working_tree=True))
    # Health is stored, and nothing says yet whether the function is gone or on its way.
    assert (result.error, result.pending_repair) == (None, None)
    assert _facts_of(repo, "hectic.py") == [("hectic.py::busy",)]

    if moved:
        (repo / "frantic.py").write_text(body)
    _git(repo, "add", "-A", ":!.repowise")
    _git(repo, "commit", "-m", "settle")
    assert asyncio.run(update_single_repo_index(repo, rescore_health=rescored)).error is None

    assert _facts_of(repo, "hectic.py") == _waiting(repo) == []
    if moved:
        assert _lineage(repo, "busy") == lineage


@pytest.mark.parametrize("known", [True, False], ids=["", "stored before lineage"])
def test_a_function_that_moved_on_leaves_no_row_waiting(tmp_path: Path, known: bool) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")
    asyncio.run(update_single_repo_index(repo))
    _mark_indexed(repo, get_head_commit(repo))
    if not known:
        with closing(sqlite3.connect(repo / ".repowise" / "wiki.db")) as conn, conn:
            conn.execute("UPDATE function_facts SET lineage_id = NULL")
        lineage = mint_lineage("hectic.py::busy", None)
    (repo / "hectic.py").rename(repo / "frantic.py")

    result = asyncio.run(update_single_repo_index(repo, include_working_tree=True))

    assert (result.error, _lineage(repo, "busy")) == (None, lineage)
    # Its row could hand the lineage to a second function, a copy added later.
    assert _facts_of(repo, "hectic.py") == []


def test_an_update_stopped_before_its_rescore_keeps_the_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, lineage = _repo_with_a_rename(tmp_path, "repo")

    class _Killed(BaseException):
        pass

    async def _stop(*_args, **_kwargs):
        raise _Killed

    with monkeypatch.context() as stopped:
        stopped.setattr(rescore, "rescore_health_from_store", _stop)
        with pytest.raises(_Killed):
            asyncio.run(update_single_repo_index(repo, rescore_health=True))
    assert asyncio.run(update_single_repo_index(repo)).error is None

    assert _lineage(repo, "busy") == lineage
    assert _facts_of(repo, "busy.py") == _waiting(repo) == []


def test_what_no_pass_could_score_is_owed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _ = _repo_with_a_rename(tmp_path, "repo")
    before = _read(repo, "SELECT score FROM health_file_metrics WHERE file_path = 'a.py'")
    monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)
    monkeypatch.setattr(rescore, "_store_left_out", _fails)

    result = asyncio.run(update_single_repo_index(repo, rescore_health=True))

    assert (result.error, result.health_owed) == (None, True)
    assert result.pending_repair["steps"] == ["Health analysis"]
    assert _read(repo, "SELECT score FROM health_file_metrics WHERE file_path = 'a.py'") == before


def test_complexity_that_was_not_measured_keeps_the_stored_one_until_a_pass_scores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, _ = _repo_with_a_rename(tmp_path, "repo")
    stored = _read(repo, "SELECT complexity_estimate FROM wiki_symbols WHERE name = 'alpha'")

    def _broken(*_args, **_kwargs):
        raise RuntimeError("no walker")

    monkeypatch.setattr(HealthAnalyzer, "measure_complexity", _broken)
    with monkeypatch.context() as failing:
        failing.setattr(rescore, "rescore_health_from_store", _fails)
        failing.setattr(rescore, "_store_left_out", _fails)
        asyncio.run(update_single_repo_index(repo, rescore_health=True))
    kept = _read(repo, "SELECT complexity_estimate FROM wiki_symbols WHERE name = 'alpha'")
    assert kept == stored

    # The pass that stands in writes the symbols of the files nobody measured.
    other, _ = _repo_with_a_rename(tmp_path, "other")
    monkeypatch.setattr(rescore, "rescore_health_from_store", _fails)
    asyncio.run(update_single_repo_index(other, rescore_health=True))
    assert _read(other, "SELECT complexity_estimate FROM wiki_symbols WHERE name = 'alpha'") == [
        (5,)
    ]


# --- One function at a time ---------------------------------------------------


def _left_out(analyze, *, changed: bool = True) -> LeftOutPass:
    diffs = [SimpleNamespace(path="a.py", old_path=None, status="modified")] if changed else []
    return LeftOutPass(
        file_diffs=diffs, base_ref=None, blame={}, measured=set(), analyze=analyze
    )


async def _store_with_a_finding_of_code_that_ran(repo: Path) -> None:
    (repo / ".repowise").mkdir()
    engine = create_engine(resolve_db_url(repo))
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            stored = await upsert_repository(session, name=repo.name, local_path=str(repo))
            await replace_dead_code_findings(session, stored.id, [_finding("a.py", "used", 1)])
            session.add_all(
                [
                    _node(stored.id, "a.py::used", "a.py", "used", 1),
                    _run(stored.id, "r1", "error_event", "production"),
                ]
            )
            await session.flush()
            session.add(_error_group(stored.id, "r1", ["a.py::used"]))
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    ("changed", "owed"),
    [(True, ["Health analysis"]), (False, [])],
    ids=["the pass gave no report", "no file changed"],
)
async def test_code_seen_running_is_never_safe_to_delete_without_a_health_write(
    tmp_path: Path, changed: bool, owed: list[str]
) -> None:
    await _store_with_a_finding_of_code_that_ran(tmp_path)
    safe = "SELECT safe_to_delete FROM dead_code_findings"
    assert _read(tmp_path, safe) == [(1,)]
    failed: list[str] = []

    await score_left_out(
        tmp_path, _left_out(lambda: None, changed=changed), [], failed_steps=failed
    )

    assert _read(tmp_path, safe) == [(0,)]
    assert failed == owed


async def test_an_unreadable_store_is_said_and_stops_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _store_with_a_finding_of_code_that_ran(tmp_path)
    monkeypatch.setattr("repowise.core.persistence.crud.refresh_ran_findings", _fails)
    said: list[str] = []

    await score_left_out(tmp_path, _left_out(lambda: None), [], log=said.append)

    assert said == ["[yellow]Run evidence not checked: no memory[/yellow]"]


async def test_a_pass_that_could_not_read_all_is_stored_and_owed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept: list[object] = []

    async def _store(_repo_path, _left_out, report, *_rest):
        kept.append(report)

    monkeypatch.setattr(rescore, "_store_left_out", _store)
    report = SimpleNamespace(incomplete=frozenset({"a.py"}))
    failed: list[str] = []

    await score_left_out(tmp_path, _left_out(lambda: report), [], failed_steps=failed)

    assert (kept, failed) == ([report], ["Health analysis"])


def test_health_usage_is_added_to_the_stored_snapshot(tmp_path: Path) -> None:
    path = tmp_path / ".repowise" / _CACHE_NAME
    path.parent.mkdir()
    judged_by = SimpleNamespace(usage=SimpleNamespace(_asdict=lambda: {"dependents": {"a.py": 2}}))

    save_health_usage(tmp_path, judged_by)
    assert not path.exists()  # no snapshot to add it to

    dump_sealed_pickle(path, {"edges": [1], "health_usage": None}, domain=_CACHE_NAME)
    save_health_usage(tmp_path, judged_by)
    kept = load_sealed_pickle(path, domain=_CACHE_NAME)
    assert kept == {"edges": [1], "health_usage": {"dependents": {"a.py": 2}}}

    # One that cannot be read must not be trusted by the next update.
    path.write_bytes(b"broken")
    save_health_usage(tmp_path, judged_by)
    assert not path.exists()
