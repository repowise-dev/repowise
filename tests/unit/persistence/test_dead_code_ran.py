"""A dead-code finding whose code stored runtime evidence saw run is not deletion-ready."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import select

from repowise.core.analysis.dead_code.ran_veto import (
    RAN_FACTOR,
    RAN_LINE_PREFIX,
    RanIndex,
    enclosing_ids,
    withheld,
)
from repowise.core.persistence.crud import save_dead_code_findings, withhold_ran_findings
from repowise.core.persistence.models import (
    DeadCodeFinding,
    EvidenceErrorGroup,
    EvidenceRun,
    GraphNode,
    SymbolHotness,
)
from tests.unit.persistence.helpers import insert_repo

_LINE = f"{RAN_LINE_PREFIX}in production (x): not deletion-ready"


def test_enclosing_ids_walk_out_to_the_outermost_symbol():
    assert enclosing_ids("a.py::C::m") == ["a.py::C::m", "a.py::C"]
    assert enclosing_ids("a.py") == []


def test_index_matches_the_node_its_class_and_its_file():
    nodes = {"a.py::C::m": ("a.py", "m", 5), "a.py::C": ("a.py", "C", 3)}
    index = RanIndex.build({"a.py::C::m": _LINE}, nodes)
    assert index.line_for("unused_internal", "a.py", "m", 5) == _LINE
    assert index.line_for("unused_export", "a.py", "C", 3) == _LINE
    assert index.line_for("unreachable_file", "a.py", None, None) == _LINE
    assert index.line_for("zombie_package", "pkg", None, None) is None
    # Same name, another start line: another node.
    assert index.line_for("unused_internal", "a.py", "m", 9) is None


def test_zombie_package_matches_a_file_under_its_folder_only():
    index = RanIndex.build({"pkg/a.py::f": _LINE}, {"pkg/a.py::f": ("pkg/a.py", "f", 1)})
    assert index.line_for("zombie_package", "pkg", None, None) == _LINE
    assert index.line_for("zombie_package", "pk", None, None) is None


def test_an_id_the_graph_no_longer_holds_matches_nothing():
    # The method was renamed since: neither it nor its class nor its file is matched.
    index = RanIndex.build({"a.py::C::old": _LINE}, {"a.py::C": ("a.py", "C", 3)})
    assert index.line_for("unused_export", "a.py", "C", 3) is None
    assert index.line_for("unreachable_file", "a.py", None, None) is None


def test_withheld_scales_once_and_appends_one_line():
    confidence, evidence = withheld(1.0, ["static"], _LINE)
    assert confidence == RAN_FACTOR
    assert evidence == ["static", _LINE]
    assert withheld(confidence, evidence, _LINE) is None


# ---- stored rows -----------------------------------------------------------


def _finding(path: str, symbol: str | None, start: int | None, kind: str = "unused_export") -> dict:
    return {
        "kind": kind,
        "file_path": path,
        "symbol_name": symbol,
        "symbol_kind": "function" if symbol else None,
        "confidence": 1.0,
        "reason": "test",
        "last_commit_at": None,
        "commit_count_90d": 0,
        "lines": 3,
        "start_line": start,
        "end_line": start + 2 if start else None,
        "evidence": ["No file imports it"],
        "safe_to_delete": True,
        "primary_owner": None,
        "age_days": None,
    }


def _node(repo_id: str, node_id: str, path: str, name: str, start: int) -> GraphNode:
    return GraphNode(
        repository_id=repo_id,
        node_id=node_id,
        node_type="symbol",
        file_path=path,
        name=name,
        start_line=start,
    )


def _run(repo_id: str, run_id: str, kind: str, workload_class: str) -> EvidenceRun:
    return EvidenceRun(
        id=run_id,
        repository_id=repo_id,
        run_key=run_id,
        kind=kind,
        format="repowise-evidence-v1",
        source="cli",
        workload_name="api",
        workload_class=workload_class,
        measured_at=datetime(2026, 11, 30, tzinfo=UTC),
        window_start=datetime(2026, 11, 1, tzinfo=UTC) if workload_class == "production" else None,
        window_end=datetime(2026, 11, 30, tzinfo=UTC) if workload_class == "production" else None,
        commit_sha="a" * 40,
    )


def _error_group(repo_id: str, run_id: str, frames: list[str | None]) -> EvidenceErrorGroup:
    return EvidenceErrorGroup(
        run_id=run_id,
        group_key="fp:1",
        repository_id=repo_id,
        fingerprint="0" * 64,
        exc_type="KeyError",
        count=3,
        frames_json=json.dumps(
            [
                {"symbol_id": s, "reason": None if s else "library", "depth": i, "chain": 0}
                for i, s in enumerate(frames)
            ]
        ),
    )


def _hotness(repo_id: str, run_id: str, symbol_id: str, cls: str, freshness: str) -> SymbolHotness:
    return SymbolHotness(
        repository_id=repo_id,
        symbol_id=symbol_id,
        run_id=run_id,
        workload_name="api",
        workload_class=cls,
        freshness=freshness,
        measured_at=datetime(2026, 11, 30, tzinfo=UTC),
    )


async def _stored(session, repo_id: str) -> dict[str, DeadCodeFinding]:
    rows = await session.execute(
        select(DeadCodeFinding).where(DeadCodeFinding.repository_id == repo_id)
    )
    return {f"{r.file_path}:{r.symbol_name}": r for r in rows.scalars()}


async def test_a_function_on_a_production_error_stack_is_withheld_at_write(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [
            _node(repo.id, "a.py::used", "a.py", "used", 1),
            _run(repo.id, "r1", "error_event", "production"),
            _error_group(repo.id, "r1", [None, "a.py::used"]),
        ]
    )
    await async_session.flush()

    await save_dead_code_findings(
        async_session, repo.id, [_finding("a.py", "used", 1), _finding("a.py", "other", 9)]
    )

    rows = await _stored(async_session, repo.id)
    ran, other = rows["a.py:used"], rows["a.py:other"]
    assert ran.confidence == RAN_FACTOR
    assert ran.safe_to_delete is False
    assert json.loads(ran.evidence_json) == [
        "No file imports it",
        f"{RAN_LINE_PREFIX}in production over 2026-11-01 to 2026-11-30, deployed aaaaaaaaaaaa "
        "(KeyError on its stack in 'api'): not deletion-ready",
    ]
    assert (other.confidence, other.safe_to_delete) == (1.0, True)
    # A second pass (another evidence store) changes nothing.
    assert await withhold_ran_findings(async_session, repo.id) == 0


async def test_a_unit_test_or_stale_profile_row_never_withholds(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [
            _node(repo.id, "a.py::tested", "a.py", "tested", 1),
            _node(repo.id, "a.py::edited", "a.py", "edited", 10),
            _node(repo.id, "a.py::served", "a.py", "served", 20),
            _run(repo.id, "t", "profile", "unit_test"),
            _run(repo.id, "p", "profile", "entry_point"),
            _hotness(repo.id, "t", "a.py::tested", "unit_test", "current"),
            _hotness(repo.id, "p", "a.py::edited", "entry_point", "stale"),
            _hotness(repo.id, "p", "a.py::served", "entry_point", "body_unchanged"),
        ]
    )
    await async_session.flush()

    await save_dead_code_findings(
        async_session,
        repo.id,
        [
            _finding("a.py", "tested", 1),
            _finding("a.py", "edited", 10),
            _finding("a.py", "served", 20),
        ],
    )

    rows = await _stored(async_session, repo.id)
    assert rows["a.py:tested"].safe_to_delete is True
    assert rows["a.py:edited"].safe_to_delete is True
    served = rows["a.py:served"]
    assert served.safe_to_delete is False
    assert json.loads(served.evidence_json)[-1] == (
        f"{RAN_LINE_PREFIX}in the entry_point workload 'api' "
        "(profile measured 2026-11-30): not deletion-ready"
    )


async def test_evidence_stored_after_the_findings_withholds_them(async_session):
    repo = await insert_repo(async_session)
    await save_dead_code_findings(
        async_session,
        repo.id,
        [_finding("b.py", None, None, kind="unreachable_file"), _finding("b.py", "Box", 3)],
    )
    async_session.add_all(
        [
            _node(repo.id, "b.py::Box", "b.py", "Box", 3),
            _node(repo.id, "b.py::Box::open", "b.py", "open", 5),
            _run(repo.id, "r1", "error_event", "production"),
            _error_group(repo.id, "r1", ["b.py::Box::open"]),
        ]
    )
    await async_session.flush()

    assert await withhold_ran_findings(async_session, repo.id) == 2
    rows = await _stored(async_session, repo.id)
    assert {r.safe_to_delete for r in rows.values()} == {False}
    assert {r.confidence for r in rows.values()} == {RAN_FACTOR}


async def test_without_execution_evidence_rows_are_untouched(async_session):
    repo = await insert_repo(async_session)
    async_session.add_all(
        [
            _node(repo.id, "a.py::f", "a.py", "f", 1),
            _run(repo.id, "t", "profile", "unit_test"),
            _hotness(repo.id, "t", "a.py::f", "unit_test", "current"),
        ]
    )
    await async_session.flush()
    await save_dead_code_findings(async_session, repo.id, [_finding("a.py", "f", 1)])
    row = (await _stored(async_session, repo.id))["a.py:f"]
    assert (row.confidence, row.safe_to_delete, json.loads(row.evidence_json)) == (
        1.0,
        True,
        ["No file imports it"],
    )
    assert await withhold_ran_findings(async_session, repo.id) == 0
