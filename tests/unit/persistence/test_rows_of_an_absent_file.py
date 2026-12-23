"""Rows kept for a file outside the index: what stays, who sees it, where it moves."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from repowise.core.analysis.health.coverage import file_coverage
from repowise.core.analysis.health.finding_identity import (
    finding_public_id,
    legacy_finding_public_id,
)
from repowise.core.analysis.health.refactoring.identity import (
    REFACTORING_MODEL_VERSION,
    refactoring_public_id,
)
from repowise.core.persistence.crud import (
    get_coverage_summary,
    get_dead_code_findings,
    get_health_findings,
    load_coverage_for_repo,
    load_coverage_map,
    save_coverage_files,
    upsert_page,
)
from repowise.core.persistence.crud.analysis.coverage import has_branch_lines
from repowise.core.persistence.crud.analysis.file_renames import follow_file_renames
from repowise.core.persistence.models import (
    CoverageFile,
    DeadCodeFinding,
    GraphNode,
    HealthFinding,
    Page,
    RefactoringSuggestion,
)
from repowise.core.pipeline.persist import (
    _prune_stale_file_rows,
    mark_tombstone_pages,
    prune_deleted_file_rows,
)
from tests.unit.persistence.helpers import add_file_nodes, insert_repo, make_page_kwargs

GONE = "billing/old.py"
MOVED = "payments/new.py"
HERE = "app/main.py"
TRIAGED = ("acknowledged", "resolved", "false_positive")


def _dead(repo_id: str, path: str, status: str, symbol: str | None = "f", **kw) -> DeadCodeFinding:
    values = {"kind": "unused_export", "confidence": 0.9, "note": status, **kw}
    return DeadCodeFinding(
        repository_id=repo_id, file_path=path, symbol_name=symbol, status=status, **values
    )


def _health(repo_id: str, path: str, status: str, function: str = "f", rule=finding_public_id):
    row = HealthFinding(
        repository_id=repo_id,
        file_path=path,
        biomarker_type="complex_method",
        severity="high",
        function_name=function,
        details_json="{}",
        status=status,
        status_note=status,
    )
    row.public_id = rule(row)
    return row


def _coverage(repo_id: str, path: str, pct: float = 50.0) -> CoverageFile:
    return CoverageFile(
        repository_id=repo_id,
        file_path=path,
        source_format="lcov",
        line_coverage_pct=pct,
        covered_lines_json="[1]",
        total_coverable_lines=2,
        covered_line_count=1,
        branch_lines_json='{"1":[1,2]}',
    )


@pytest.fixture
async def repo_id(async_session) -> str:
    """``HERE`` is indexed; ``GONE`` has rows of every status and no file node."""
    rid = (await insert_repo(async_session)).id
    await add_file_nodes(async_session, rid, HERE)
    for path in (HERE, GONE):
        for status in ("open", *TRIAGED):
            async_session.add(_dead(rid, path, status, symbol=status))
            async_session.add(_health(rid, path, status, function=status))
    async_session.add(_coverage(rid, GONE))
    await async_session.flush()
    return rid


async def _rows(session, model) -> set[tuple[str, str]]:
    return set((await session.execute(select(model.file_path, model.status))).tuples())


@pytest.mark.parametrize("prune", ["full", "incremental"])
async def test_a_prune_takes_only_the_open_findings(
    async_session, repo_id, tmp_path: Path, prune
) -> None:
    if prune == "full":
        await _prune_stale_file_rows(async_session, repo_id, {HERE}, {HERE})
    else:
        (tmp_path / HERE).parent.mkdir()
        (tmp_path / HERE).write_text("x = 1\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        first, _ = await prune_deleted_file_rows(async_session, repo_id, tmp_path, live_hint={HERE})
        again, refused = await prune_deleted_file_rows(
            async_session, repo_id, tmp_path, live_hint={HERE}
        )
        assert (first, again, refused) == (1, 0, [])

    kept = {(HERE, "open"), *((path, s) for path in (HERE, GONE) for s in TRIAGED)}
    assert await _rows(async_session, DeadCodeFinding) == kept
    assert await _rows(async_session, HealthFinding) == kept
    assert (await async_session.scalars(select(CoverageFile.file_path))).all() == [GONE]


async def _seen(session, rid: str) -> dict[str, set[str]]:
    found = {"health all": await get_health_findings(session, rid, status="all")}
    for status in TRIAGED:
        found[f"health {status}"] = await get_health_findings(session, rid, status=status)
        found[f"dead {status}"] = await get_dead_code_findings(
            session, rid, status=status, min_confidence=0.0
        )
    found["coverage"] = await load_coverage_for_repo(session, rid)
    return {name: {row.file_path for row in rows} for name, rows in found.items()}


async def test_no_list_or_total_shows_a_file_until_it_is_back(async_session, repo_id) -> None:
    await _prune_stale_file_rows(async_session, repo_id, {HERE}, {HERE})

    seen = await _seen(async_session, repo_id)
    assert seen.pop("coverage") == set()
    assert set(map(frozenset, seen.values())) == {frozenset({HERE})}
    assert not await has_branch_lines(async_session, repo_id)
    assert (await get_coverage_summary(async_session, repo_id))["file_count"] == 0
    # The scorer still finds it, so a returning file is scored with it.
    assert set(await load_coverage_map(async_session, repo_id)) == {GONE}
    # A stored id still answers.
    by_id = await get_dead_code_findings(async_session, repo_id, status=None, min_confidence=0.0)
    assert GONE in {row.file_path for row in by_id}

    await add_file_nodes(async_session, repo_id, GONE)

    seen = await _seen(async_session, repo_id)
    assert seen.pop("coverage") == {GONE}
    assert set(map(frozenset, seen.values())) == {frozenset({HERE, GONE})}
    assert (await get_coverage_summary(async_session, repo_id))["file_count"] == 1


async def test_an_ingest_replaces_an_absent_files_coverage_only_by_name(
    async_session, repo_id
) -> None:
    async def ingest(*paths: str) -> dict[str, float]:
        files = [file_coverage(path, [1], [1]) for path in paths]
        await save_coverage_files(async_session, repo_id, files, source_format="lcov")
        rows = await async_session.execute(
            select(CoverageFile.file_path, CoverageFile.line_coverage_pct)
        )
        return dict(rows.tuples().all())

    assert await ingest(HERE) == {GONE: 50.0, HERE: 100.0}
    assert await ingest(GONE) == {GONE: 100.0}


async def test_a_dismissed_zombie_package_shows_while_its_folder_has_a_file(async_session) -> None:
    rid = (await insert_repo(async_session)).id
    async_session.add(_dead(rid, "lib", "false_positive", symbol=None, kind="zombie_package"))
    await add_file_nodes(async_session, rid, "lib/a.py", "library/b.py")

    async def shown() -> int:
        return len(
            await get_dead_code_findings(
                async_session, rid, status="false_positive", min_confidence=0.0
            )
        )

    assert await shown() == 1
    await async_session.execute(delete(GraphNode).where(GraphNode.node_id == "lib/a.py"))
    assert await shown() == 0


@pytest.mark.parametrize("rule", [finding_public_id, legacy_finding_public_id])
async def test_a_rename_moves_triaged_rows_under_the_id_the_new_path_gives(
    async_session, rule
) -> None:
    rid = (await insert_repo(async_session)).id
    async_session.add_all(
        [
            _dead(rid, GONE, "false_positive"),
            _dead(rid, GONE, "open", symbol="open"),
            _health(rid, GONE, "acknowledged", rule=rule),
            _coverage(rid, GONE),
        ]
    )
    await async_session.flush()

    assert await follow_file_renames(async_session, rid, {GONE: MOVED}) == 3

    assert await _rows(async_session, DeadCodeFinding) == {
        (MOVED, "false_positive"),
        (GONE, "open"),
    }
    (finding,) = await async_session.scalars(select(HealthFinding))
    expected = rule(_health(rid, MOVED, "acknowledged"))
    assert (finding.file_path, finding.public_id) == (MOVED, expected)
    assert (await async_session.scalars(select(CoverageFile.file_path))).all() == [MOVED]


async def test_a_row_the_new_path_already_has_wins(async_session) -> None:
    rid = (await insert_repo(async_session)).id
    async_session.add_all(
        [
            _dead(rid, GONE, "false_positive"),
            _dead(rid, MOVED, "acknowledged"),
            _coverage(rid, GONE, 10.0),
            _coverage(rid, MOVED, 90.0),
        ]
    )
    await async_session.flush()

    assert await follow_file_renames(async_session, rid, {GONE: MOVED}) == 0

    assert await _rows(async_session, DeadCodeFinding) == {
        (GONE, "false_positive"),
        (MOVED, "acknowledged"),
    }


async def test_a_rename_moves_only_the_plans_a_person_decided(async_session) -> None:
    rid = (await insert_repo(async_session)).id

    def plan(symbol: str, status: str, reason: str | None) -> RefactoringSuggestion:
        row = RefactoringSuggestion(
            repository_id=rid,
            file_path=GONE,
            refactoring_type="extract_method",
            target_symbol=symbol,
            plan_json='{"span": {"start": 1, "end": 9}, "suggested_name": "g"}',
            model_version=REFACTORING_MODEL_VERSION,
            status=status,
            status_reason=reason,
        )
        row.public_id = refactoring_public_id(row)
        return row

    async_session.add_all(
        [
            plan("dismissed", "false_positive", "user"),
            plan("done", "resolved", "user"),
            plan("vanished", "resolved", "not_detected"),
            plan("open", "open", None),
        ]
    )
    await async_session.flush()

    assert await follow_file_renames(async_session, rid, {GONE: MOVED}) == 2

    rows = (await async_session.scalars(select(RefactoringSuggestion))).all()
    assert {r.target_symbol for r in rows if r.file_path == MOVED} == {"dismissed", "done"}
    assert all(refactoring_public_id(r) == r.public_id for r in rows)


async def _pages(session, *paths: str, repo_id: str) -> None:
    for path in paths:
        kwargs = make_page_kwargs(repo_id, page_id=f"file_page:{path}", target_path=path)
        await upsert_page(session, **kwargs)
    await session.flush()


async def test_a_page_note_and_pin_follow_the_rename(async_session) -> None:
    rid = (await insert_repo(async_session)).id
    await _pages(async_session, GONE, MOVED, repo_id=rid)
    old = await async_session.get(Page, (rid, f"file_page:{GONE}"))
    old.human_notes, old.pinned = "see runbook", True

    await mark_tombstone_pages(async_session, rid, [(GONE, [MOVED])])

    new = await async_session.get(Page, (rid, f"file_page:{MOVED}"))
    assert (new.human_notes, new.pinned) == ("see runbook", True)
    assert (old.human_notes, old.pinned) == (None, False)


async def test_a_note_the_new_page_has_is_not_replaced(async_session) -> None:
    rid = (await insert_repo(async_session)).id
    await _pages(async_session, GONE, MOVED, repo_id=rid)
    old = await async_session.get(Page, (rid, f"file_page:{GONE}"))
    new = await async_session.get(Page, (rid, f"file_page:{MOVED}"))
    old.human_notes, new.human_notes = "old note", "new note"

    await mark_tombstone_pages(async_session, rid, [(GONE, [MOVED])])

    assert (old.human_notes, new.human_notes) == ("old note", "new note")
