"""``step_findings`` adds, for a row called through thin wrappers, the function
past them that drives most of it, and the loop findings that name that one."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from repowise.core.evidence.action_row import row_explain
from repowise.core.persistence.crud import step_findings
from repowise.core.persistence.models import EvidenceSymbolCost, HealthFinding
from tests.unit.persistence.helpers import insert_repo

ROW = "models/model.py::Conversation::_stats"
USER = "models/model.py::Conversation::user_stats"
ADMIN = "models/model.py::Conversation::admin_stats"
RECORD = "repos/conversations.py::Repo::_record"
PAGE = "repos/conversations.py::Repo::page"
INSIDE = [{"name": "Session.scalar", "kind": "library", "share": 0.7}]
HALVES = [
    {"symbol": USER, "name": "Conversation.user_stats", "share": 0.5},
    {"symbol": ADMIN, "name": "Conversation.admin_stats", "share": 0.5},
]


def _cost(repo_id: str, symbol: str, total: float, drivers=()) -> EvidenceSymbolCost:
    return EvidenceSymbolCost(
        run_id="r1",
        symbol_id=symbol,
        repository_id=repo_id,
        self_value=0.0,
        total_value=total,
        drivers_json=json.dumps([{"symbol": s, "share": share} for s, share in drivers]),
    )


async def _seed(session, record_share: float = 0.95, page_share: float = 1.0) -> str:
    repo = await insert_repo(session)
    session.add_all(
        [
            _cost(repo.id, ROW, 10.0, [(USER, 0.5), (ADMIN, 0.5)]),
            # Each wrapper only calls the row: all its time is the row's.
            _cost(repo.id, USER, 5.0, [(RECORD, record_share), ("x.py::detail", 0.05)]),
            _cost(repo.id, ADMIN, 5.0, [(RECORD, record_share), ("x.py::detail", 0.05)]),
            _cost(repo.id, RECORD, 20.0, [(PAGE, page_share), ("x.py::other", 1 - page_share)]),
            _cost(repo.id, PAGE, 30.0),
            HealthFinding(
                repository_id=repo.id,
                file_path="repos/conversations.py",
                biomarker_type="io_in_loop",
                severity="medium",
                function_name="page",
                dimension="performance",
                status="open",
                reason="a database call is reached once per loop iteration",
                details_json=json.dumps(
                    {
                        "boundary_kind": "db",
                        "cross_function": True,
                        "path": [PAGE, RECORD, "models/model.py::Conversation::annotated"],
                    }
                ),
            ),
        ]
    )
    await session.flush()
    return repo.id


def _row(run_id: str | None = "r1") -> SimpleNamespace:
    return SimpleNamespace(
        symbol_id=ROW, drivers_json=json.dumps(HALVES), inside_json=None, run_id=run_id
    )


def _explain(findings, run_id: str | None = "r1"):
    return row_explain(ROW, INSIDE, HALVES, "api", "load_test", findings, run_id=run_id)


async def test_a_loop_above_two_wrappers_makes_the_read_an_n_plus_one(async_session) -> None:
    repo_id = await _seed(async_session)
    facts = await step_findings(async_session, repo_id, [_row()])
    assert [f for f in facts if f.get("kind") == "driven_above"] == [
        {
            "kind": "driven_above",
            "symbol": ROW,
            "run_id": "r1",
            "drivers": {RECORD: 0.9498},
            "driven_by": {RECORD: [PAGE]},
        }
    ]
    # The loop names neither the row nor its callers: it is read for the function above them.
    assert any(f.get("kind") == "io_in_loop" for f in facts)
    step = _explain(facts)
    assert "once per item of a loop in Repo.page (N+1)" in step.next


async def test_the_fact_speaks_only_for_its_own_run(async_session) -> None:
    repo_id = await _seed(async_session)
    facts = await step_findings(async_session, repo_id, [_row()])
    assert _explain(facts, run_id="r2").reason == "db_read"
    assert _explain(facts, run_id=None).reason == "db_read"


async def test_a_function_above_driving_under_half_names_no_loop(async_session) -> None:
    # The wrappers' other caller drives most of them: the loop holds under half the row.
    repo_id = await _seed(async_session, record_share=0.45)
    facts = await step_findings(async_session, repo_id, [_row()])
    assert not [f for f in facts if f.get("kind") in ("driven_above", "io_in_loop")]
    assert _explain(facts).reason == "db_read"


async def test_a_row_with_no_run_reads_no_costs(async_session) -> None:
    repo_id = await _seed(async_session)
    facts = await step_findings(async_session, repo_id, [_row(run_id=None)])
    assert not [f for f in facts if f.get("kind") in ("driven_above", "io_in_loop")]


# 0.6: ``page`` drove most of ``_record``, yet ``_record`` spent over half its time off the
# row, so ``page``'s part may all be that other work.
@pytest.mark.parametrize("share", [0.3, 0.5, 0.6])
async def test_a_loop_whose_function_did_not_drive_the_caller_names_nothing(
    async_session, share: float
) -> None:
    # ``_record`` ran mostly (or, rounded, maybe half) from elsewhere: its call in the loop is
    # not shown to be what was measured.
    repo_id = await _seed(async_session, page_share=share)
    facts = await step_findings(async_session, repo_id, [_row()])
    assert _explain(facts).reason == "db_read"


async def test_a_loop_past_the_wrappers_that_reads_no_database_names_nothing(
    async_session,
) -> None:
    repo_id = await _seed(async_session)
    facts = await step_findings(async_session, repo_id, [_row()])
    facts = [{**f, "boundary": "network"} if f.get("kind") == "io_in_loop" else f for f in facts]
    assert _explain(facts).reason == "db_read"


def test_a_loop_on_a_main_driver_keeps_its_owner_beside_one_above() -> None:
    from repowise.core.evidence.next_step import static_finding

    def loop(path: list[str]) -> dict:
        return static_finding(
            path[0].split("::")[0],
            path[0].rsplit("::", 1)[-1],
            "io_in_loop",
            "a database call per item",
            {"boundary_kind": "db", "cross_function": True, "path": path},
        )

    drivers = [{"symbol": USER, "name": "Conversation.user_stats", "share": 0.6}]
    above = {"kind": "driven_above", "symbol": ROW, "run_id": "r1"}
    above |= {"drivers": {RECORD: 0.9}, "driven_by": {RECORD: [PAGE]}}
    # Sorted first, the loop past the wrappers never displaces the one on the driver.
    findings = [loop([PAGE, RECORD, ROW]), loop(["z.py::Z::each", USER, ROW]), above]
    step = row_explain(ROW, INSIDE, drivers, "api", "load_test", findings, run_id="r1")
    assert "loop in Z.each (N+1)" in step.next
