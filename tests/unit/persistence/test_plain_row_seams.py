"""The plain-row folds a session reader hands its rows to answer as the reader does."""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import select

from repowise.core.persistence.models import HealthFileMetric
from tests.unit.persistence.helpers import insert_repo

_STORED = {
    "pkg/a.py": "production",
    "pkg/b.py": "generated",
    # A zombie package holding only a docs example takes that origin.
    "stress-test/src/main.rs": "docs_example",
    # One production file makes a zombie package production.
    "tools/bench/a.py": "production",
    "tools/bench/b.py": "test",
}


async def _stored_rows(session) -> dict[str, str | None]:
    """Every stored ``code_origin``, as a reader holding the metric rows has them."""
    rows = await session.execute(select(HealthFileMetric.file_path, HealthFileMetric.code_origin))
    return dict(rows.tuples().all())


async def _seed(session) -> str:
    repo = await insert_repo(session)
    for path, origin in _STORED.items():
        session.add(HealthFileMetric(repository_id=repo.id, file_path=path, code_origin=origin))
    await session.commit()
    return repo.id


async def test_finding_origins_over_plain_rows_match_the_session_reader(async_session):
    from repowise.core.analysis.dead_code.serving import finding_origins_from
    from repowise.core.code_origin import path_origin
    from repowise.core.persistence.crud.analysis.dead_code import finding_origins

    repo_id = await _seed(async_session)
    findings = [
        SimpleNamespace(file_path="pkg/a.py", kind="unreachable_file"),
        {"file_path": "pkg/b.py", "kind": "unused_export"},
        {"file_path": "docs/unscored.py", "kind": "unused_export"},
        {"file_path": "stress-test", "kind": "zombie_package"},
        {"file_path": "tools/bench/", "kind": "zombie_package"},
        {"file_path": "examples/empty", "kind": "zombie_package"},
    ]

    expected = {
        "pkg/a.py": "production",
        "pkg/b.py": "generated",
        "docs/unscored.py": path_origin("docs/unscored.py"),
        "stress-test": "docs_example",
        "tools/bench/": "production",
        "examples/empty": path_origin("examples/empty"),
    }
    assert await finding_origins(async_session, repo_id, findings) == expected
    assert finding_origins_from(findings, await _stored_rows(async_session)) == expected


async def test_a_zombie_package_reads_the_rows_its_folder_query_returned(async_session):
    """The session reader votes over what its folder read returned, so a file
    finding under the folder does not reorder the vote."""
    from repowise.core.analysis.dead_code.serving import folder_origin
    from repowise.core.persistence.crud.analysis.dead_code import finding_origins

    repo_id = await _seed(async_session)
    package = {"file_path": "stress-test", "kind": "zombie_package"}
    alone = await finding_origins(async_session, repo_id, [package])
    beside = await finding_origins(
        async_session,
        repo_id,
        [{"file_path": "stress-test/src/main.rs", "kind": "unreachable_file"}, package],
    )
    assert alone["stress-test"] == beside["stress-test"] == "docs_example"
    assert folder_origin("lib", ["test", None, "production"]) == "production"
    assert folder_origin("lib", ["generated", "test", "generated"]) == "generated"
    assert folder_origin("lib", [None]) == folder_origin("lib", [])


async def test_origins_of_reads_the_stored_origin_else_the_path(async_session):
    from repowise.core.code_origin import origins_of
    from repowise.core.evidence.ingest import load_origins

    repo_id = await _seed(async_session)
    paths = ["pkg/b.py", "pkg/a.py", "tests/test_a.py", "vendor/x/y.go"]
    stored = await _stored_rows(async_session)
    assert origins_of(paths, stored) == await load_origins(async_session, repo_id, paths)
    assert origins_of(paths, stored)["pkg/b.py"] == "generated"


def test_the_perf_readers_keep_their_earlier_names() -> None:
    from repowise.core.persistence.crud.analysis import performance

    assert performance._measured_functions is performance.measured_functions
    assert performance._query_readings is performance.query_readings
    assert performance._fold_rollups is performance.fold_rollups
    assert "hotspot_rows" in performance.__all__
