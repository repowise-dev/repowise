"""A dead-code finding whose code stored runtime evidence saw run is not deletion-ready."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import select

from repowise.core.analysis.dead_code.deletion_gate import deletion_verdict
from repowise.core.analysis.dead_code.ran_veto import (
    RAN_FACTOR,
    RAN_LINE_PREFIX,
    RanIndex,
    enclosing_ids,
    stored_ran_line,
    withheld,
)
from repowise.core.analysis.dead_code.serving import serialize_finding
from repowise.core.persistence.crud import replace_dead_code_findings, withhold_ran_findings
from repowise.core.persistence.models import (
    DeadCodeFinding,
    EvidenceErrorGroup,
    EvidenceRun,
    EvidenceSymbolCost,
    FunctionFact,
    GraphNode,
)
from tests.unit.persistence.helpers import insert_repo

_LINE = f"{RAN_LINE_PREFIX}in production (x): not safe to delete"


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


def test_overloads_declared_on_one_line_are_never_matched():
    nodes = {"A.java::A::f(int)": ("A.java", "f", 4)}
    index = RanIndex.build({"A.java::A::f(int)": _LINE}, nodes, {("A.java", "f", 4)})
    assert index.line_for("unused_internal", "A.java", "f", 4) is None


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


def _run(repo_id: str, run_id: str, kind: str, workload_class: str, day: int = 30) -> EvidenceRun:
    production = workload_class == "production"
    return EvidenceRun(
        id=run_id,
        repository_id=repo_id,
        run_key=run_id,
        kind=kind,
        format="repowise-evidence-v1",
        source="cli",
        workload_name="api",
        workload_class=workload_class,
        measured_at=datetime(2026, 11, day, tzinfo=UTC),
        window_start=datetime(2026, 11, 1, tzinfo=UTC) if production else None,
        window_end=datetime(2026, 11, day, tzinfo=UTC) if production else None,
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


def _cost(repo_id: str, run_id: str, symbol_id: str, digest: str | None) -> EvidenceSymbolCost:
    return EvidenceSymbolCost(
        run_id=run_id, symbol_id=symbol_id, repository_id=repo_id, body_digest=digest
    )


def _fact(repo_id: str, symbol_id: str, digest: str) -> FunctionFact:
    return FunctionFact(repository_id=repo_id, symbol_id=symbol_id, body_digest=digest)


async def _stored(session, repo_id: str) -> dict[str, DeadCodeFinding]:
    rows = await session.execute(
        select(DeadCodeFinding).where(DeadCodeFinding.repository_id == repo_id)
    )
    return {f"{r.file_path}:{r.symbol_name}": r for r in rows.scalars()}


def _columns(row: DeadCodeFinding) -> tuple:
    return tuple(getattr(row, c.key) for c in DeadCodeFinding.__table__.columns)


async def test_a_function_on_a_production_error_stack_is_withheld(async_session):
    repo = await insert_repo(async_session)
    await replace_dead_code_findings(
        async_session, repo.id, [_finding("a.py", "used", 1), _finding("a.py", "other", 9)]
    )
    untouched = _columns((await _stored(async_session, repo.id))["a.py:other"])
    async_session.add_all(
        [
            _node(repo.id, "a.py::used", "a.py", "used", 1),
            _run(repo.id, "r1", "error_event", "production"),
            _error_group(repo.id, "r1", [None, "a.py::used"]),
        ]
    )
    await async_session.flush()

    assert await withhold_ran_findings(async_session, repo.id) == 1

    rows = await _stored(async_session, repo.id)
    ran = rows["a.py:used"]
    line = (
        f"{RAN_LINE_PREFIX}in production over 2026-11-01 to 2026-11-30, deployed aaaaaaaaaaaa "
        "(KeyError on its stack in 'api'): not safe to delete"
    )
    assert ran.confidence == RAN_FACTOR
    assert ran.safe_to_delete is False
    assert json.loads(ran.evidence_json) == ["No file imports it", line]
    assert _columns(rows["a.py:other"]) == untouched
    # A second pass (another evidence store) changes nothing.
    assert await withhold_ran_findings(async_session, repo.id) == 0
    # A lookup by id says which run saw it; a list row and an untouched finding do not.
    assert serialize_finding(ran, detail=True)["ran"] == line
    assert "ran" not in serialize_finding(ran)
    assert "ran" not in serialize_finding(rows["a.py:other"], detail=True)
    assert stored_ran_line(rows["a.py:other"].evidence_json) is None


async def test_only_a_leading_profile_at_the_current_body_withholds(async_session):
    repo = await insert_repo(async_session)
    await replace_dead_code_findings(
        async_session,
        repo.id,
        [
            _finding("a.py", "tested", 1),
            _finding("a.py", "edited", 10),
            _finding("a.py", "served", 20),
            _finding("a.py", "benched", 30),
        ],
    )
    async_session.add_all(
        [
            _node(repo.id, "a.py::tested", "a.py", "tested", 1),
            _node(repo.id, "a.py::edited", "a.py", "edited", 10),
            _node(repo.id, "a.py::served", "a.py", "served", 20),
            _node(repo.id, "a.py::benched", "a.py", "benched", 30),
            _fact(repo.id, "a.py::tested", "d1"),
            _fact(repo.id, "a.py::edited", "new"),
            _fact(repo.id, "a.py::served", "d3"),
            _fact(repo.id, "a.py::benched", "d4"),
            _run(repo.id, "t", "profile", "unit_test"),
            _run(repo.id, "b", "profile", "benchmark"),
            _run(repo.id, "p", "profile", "entry_point"),
            _cost(repo.id, "t", "a.py::tested", "d1"),
            _cost(repo.id, "b", "a.py::benched", "d4"),
            _cost(repo.id, "p", "a.py::edited", "old"),
            _cost(repo.id, "p", "a.py::served", "d3"),
            # The unit-test run measured it too: the entry-point run still counts.
            _cost(repo.id, "t", "a.py::served", "d3"),
        ]
    )
    await async_session.flush()

    assert await withhold_ran_findings(async_session, repo.id) == 1

    rows = await _stored(async_session, repo.id)
    assert {k for k, r in rows.items() if not r.safe_to_delete} == {"a.py:served"}
    assert json.loads(rows["a.py:served"].evidence_json)[-1] == (
        f"{RAN_LINE_PREFIX}in the entry_point workload 'api' "
        "(profile measured 2026-11-30): not safe to delete"
    )


async def test_a_class_and_a_file_whose_method_ran_are_withheld(async_session):
    repo = await insert_repo(async_session)
    await replace_dead_code_findings(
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
    await replace_dead_code_findings(async_session, repo.id, [_finding("a.py", "f", 1)])
    before = _columns((await _stored(async_session, repo.id))["a.py:f"])
    async_session.add_all(
        [
            _node(repo.id, "a.py::f", "a.py", "f", 1),
            _fact(repo.id, "a.py::f", "d"),
            _run(repo.id, "t", "profile", "unit_test"),
            _cost(repo.id, "t", "a.py::f", "d"),
        ]
    )
    await async_session.flush()
    assert await withhold_ran_findings(async_session, repo.id) == 0
    assert _columns((await _stored(async_session, repo.id))["a.py:f"]) == before


async def test_overloads_on_one_line_leave_the_finding_alone(async_session):
    repo = await insert_repo(async_session)
    await replace_dead_code_findings(async_session, repo.id, [_finding("A.java", "f", 4)])
    before = _columns((await _stored(async_session, repo.id))["A.java:f"])
    async_session.add_all(
        [
            _node(repo.id, "A.java::f(int)", "A.java", "f", 4),
            _node(repo.id, "A.java::f(String)", "A.java", "f", 4),
            _run(repo.id, "r1", "error_event", "production"),
            _error_group(repo.id, "r1", ["A.java::f(int)"]),
        ]
    )
    await async_session.flush()
    assert await withhold_ran_findings(async_session, repo.id) == 0
    assert _columns((await _stored(async_session, repo.id))["A.java:f"]) == before


async def test_a_profile_rebuild_applies_the_rule(async_session):
    from repowise.core.evidence.hotness import refresh_symbol_hotness

    repo = await insert_repo(async_session)
    await replace_dead_code_findings(async_session, repo.id, [_finding("a.py", "f", 1)])
    async_session.add_all(
        [
            _node(repo.id, "a.py::f", "a.py", "f", 1),
            _fact(repo.id, "a.py::f", "d"),
            _run(repo.id, "p", "profile", "production"),
            _cost(repo.id, "p", "a.py::f", "d"),
        ]
    )
    await async_session.flush()

    await refresh_symbol_hotness(async_session, repo.id, head_commit=None, repo_path=None)

    row = (await _stored(async_session, repo.id))["a.py:f"]
    assert (row.confidence, row.safe_to_delete) == (RAN_FACTOR, False)
    assert stored_ran_line(row.evidence_json) == (
        f"{RAN_LINE_PREFIX}in production over 2026-11-01 to 2026-11-30, deployed aaaaaaaaaaaa "
        "(profile of 'api'): not safe to delete"
    )


def test_an_older_stored_line_reads_in_todays_words() -> None:
    stored = json.dumps(["No importer", f"{RAN_LINE_PREFIX}in production (profile): not deletion-ready"])

    line = f"{RAN_LINE_PREFIX}in production (profile): not safe to delete"
    assert stored_ran_line(stored) == line
    row = {"kind": "unused_export", "file_path": "a.py", "confidence": 0.3, "evidence_json": stored}
    assert deletion_verdict(row).reasons[0] == line
