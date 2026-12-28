"""``get_overview``'s ``next_actions``: the stored actions, compacted, never fatal."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from repowise.server.mcp_server.tool_overview.actions import compact_actions_view


async def _seed(session, rid: str) -> None:
    from repowise.core.persistence.models import DeadCodeFinding, GitCommit, SecurityFinding

    session.add(
        GitCommit(repository_id=rid, sha="head", author_name="Ada", author_email="ada@x.io",
                  committed_at=datetime(2026, 9, 28, 12, tzinfo=UTC), subject="chore: head")
    )  # fmt: skip
    session.add_all(
        DeadCodeFinding(repository_id=rid, kind="unused_export", file_path="src/dead.py",
                        symbol_name=f"f{i}", lines=10, confidence=0.9, safe_to_delete=True)
        for i in range(3)
    )  # fmt: skip
    session.add(
        SecurityFinding(repository_id=rid, file_path="src/settings.py", kind="hardcoded_secret",
                        severity="high", snippet='TOKEN = "sk_live_123"', line_number=4,
                        commit_sha="")
    )  # fmt: skip
    await session.commit()


@pytest.mark.asyncio
async def _setup(session, rid: str):
    """The live setup facts the overview reads for the fixture's checkout."""
    from repowise.core.persistence import crud
    from repowise.server.mcp_server.tool_overview.actions import setup_facts

    return await setup_facts(session, await crud.get_repository(session, rid))


@pytest.mark.asyncio
async def test_overview_carries_the_stored_actions(setup_mcp, session):
    from repowise.core.persistence.crud.analysis.actions import load_actions_view
    from repowise.server.mcp_server import get_overview

    await _seed(session, setup_mcp)
    view = await load_actions_view(session, setup_mcp, setup=await _setup(session, setup_mcp))
    lead = next(h for h in ("week", "quarter") if view["horizons"][h]["actions"])

    result = await get_overview()
    assert "next_actions_reason" not in result
    block = result["next_actions"]
    for horizon in ("week", "quarter"):
        by_tier = view["horizons"][horizon]["by_tier"]
        assert block[horizon]["total"] == by_tier.get("act_now", 0) + by_tier.get("plan", 0)
    # Rows for the nearest horizon only, in the order the UI reads them.
    assert [a["id"] for a in block[lead]["actions"]] == [
        a["id"] for a in view["horizons"][lead]["actions"][:3]
    ]
    for row in block[lead]["actions"]:
        assert set(row) - {"command", "plugin"} == {"id", "tier", "title", "impact", "target"}
        assert "command" not in row or row["tier"] == "improve_signal"
        assert None not in row["target"].values()

    full = (await get_overview(include=["actions"]))["next_actions"]
    for horizon in ("week", "quarter"):
        assert full[horizon]["by_tier"] == view["horizons"][horizon]["by_tier"]
    assert full["quarter"]["actions"], "the seed should produce actions"
    for row in full["quarter"]["actions"]:
        extra = {"command", "plugin"}
        assert set(row) - extra == {"id", "tier", "title", "impact", "done_when", "target"}


@pytest.mark.asyncio
async def test_every_handed_out_action_id_opens_in_get_health(setup_mcp, session):
    """An agent following Do next opens the id it was handed, details and all."""
    from repowise.core.agent_prompts.setup import SETUP_STEP_RULES
    from repowise.core.persistence.crud.analysis.actions import load_action
    from repowise.server.mcp_server import get_health, get_overview

    await _seed(session, setup_mcp)
    block = (await get_overview(include=["actions"]))["next_actions"]
    ids = {a["id"] for h in ("week", "quarter") for a in block[h]["actions"]}
    assert ids, "the seed should produce actions"
    for action_id in ids:
        full = await get_health(fix_id=action_id)
        assert full["mode"] == "action" and full["found"] is True
        # The same serialization the REST actions route renders from.
        setup = await _setup(session, setup_mcp)
        expected = (await load_action(session, setup_mcp, action_id, setup=setup)).as_dict()
        assert full["action"] == expected
        if expected["rule"] not in SETUP_STEP_RULES:  # a setup step is one command
            assert full["action"]["details"] and full["action"]["commands"]

    missing = await get_health(fix_id="act_0000000000000000")
    assert missing["mode"] == "action" and missing["found"] is False
    assert missing["action"] is None
    assert "act_" in missing["next_action"] and "fix1_" in missing["next_action"]


@pytest.mark.asyncio
async def test_a_failed_read_is_omitted_with_a_reason(setup_mcp, monkeypatch):
    from repowise.core.persistence.crud.analysis import actions as mod
    from repowise.server.mcp_server import get_overview

    async def boom(session, repo_id, **_cut):
        raise RuntimeError("no such table: action_states")

    monkeypatch.setattr(mod, "load_actions_view", boom)
    result = await get_overview()

    assert "next_actions" not in result
    assert "RuntimeError" in result["next_actions_reason"]
    # The rest of the overview is untouched.
    assert result["title"] == "Test Repo Overview"
    assert result["key_modules"]


@pytest.mark.asyncio
async def test_a_stale_server_says_restart_rather_than_blaming_the_index(setup_mcp, monkeypatch):
    from repowise.core.persistence.crud.analysis import actions as mod
    from repowise.server.mcp_server import get_overview

    async def stale(session, repo_id, **_cut):
        raise ImportError("cannot import name 'x'", name="repowise.core.analysis.actions.model")

    monkeypatch.setattr(mod, "load_actions_view", stale)
    result = await get_overview()

    reason = result["next_actions_reason"]
    assert "restarting the server" in reason
    assert "from this index" not in reason


def test_compact_view_keeps_three_rows_and_names_unavailable_stores():
    rows = [
        {"id": f"act_{i}", "tier": "plan", "title": f"T{i}", "impact": "i", "done_when": "d",
         "target": {"kind": "file", "path": f"a{i}.py", "symbol": None}, "why": [], "rule": "x"}
        for i in range(5)
    ]  # fmt: skip
    view = {
        "anchor": "2026-09-28T12:00:00",
        "horizons": {
            "week": {"actions": rows, "total": 9, "hidden": 0, "by_tier": {"plan": 9}},
            "quarter": {"actions": [], "total": 0, "hidden": 0, "by_tier": {}},
        },
        "summary": {"week": "9 things worth doing this week.", "quarter": "Nothing."},
        "unavailable": {"security": "not computed", "performance": "read failed"},
    }

    block = compact_actions_view(view)

    # The agent reads counts; the sentence stays on the human surfaces.
    assert "summary" not in block

    assert [a["id"] for a in block["week"]["actions"]] == ["act_0", "act_1", "act_2"]
    assert block["week"]["total"] == 9
    assert block["week"]["actions"][0]["target"] == {"kind": "file", "path": "a0.py"}
    assert block["quarter"] == {"total": 0, "by_tier": {}, "actions": []}
    assert block["unavailable"] == ["performance", "security"]
    assert block["unavailable_reasons"] == {
        "performance": "read failed",
        "security": "not computed",
    }


def test_the_default_cut_is_one_horizon_with_one_line_impacts():
    long = "Changed often; " * 20
    row = {"id": "act_0", "tier": "plan", "title": "T", "impact": f"First. {long}",
           "done_when": "d", "target": {"kind": "file", "path": "a.py"}}
    wordy = {**row, "id": "act_1", "impact": long}
    view = {
        "horizons": {
            "week": {"actions": [], "total": 0, "by_tier": {}},
            "quarter": {"actions": [row, wordy], "total": 2, "by_tier": {"plan": 2}},
        },
    }  # fmt: skip

    block = compact_actions_view(view, full=False)

    # An empty week hands the rows to the quarter, as `repowise next` does.
    assert block["week"] == {"total": 0}
    first, second = block["quarter"]["actions"]
    assert set(first) == {"id", "tier", "title", "impact", "target"}
    assert first["impact"] == "First."
    assert len(second["impact"]) <= 140 and second["impact"].endswith("…")


def test_the_total_counts_work_rows_not_setup_rows():
    # The CLI counts act_now + plan; the overview said 14 where `repowise
    # next` said 9 because setup and tuning rows were in its total too.
    def row(i, tier):
        return {"id": f"act_{i}", "tier": tier, "title": f"T{i}", "impact": "x",
                "done_when": "d", "target": {"kind": "file", "path": f"a{i}.py"}}

    rows = [row(i, "plan") for i in range(3)] + [row(i, "improve_signal") for i in range(3, 5)]
    horizon = {"actions": rows, "total": 5, "by_tier": {"plan": 3, "improve_signal": 2}}
    view = {"horizons": {"week": horizon, "quarter": dict(horizon)},
            "setup": {"open": 2}}  # fmt: skip

    for full in (False, True):
        block = compact_actions_view(view, full=full)
        assert block["week"]["total"] == 3
        assert block["quarter"]["total"] == 3
        assert block["setup"]["open"] == 2


def test_the_lead_is_the_horizon_with_work_not_a_week_of_setup_rows():
    def row(i, tier):
        return {"id": f"act_{i}", "tier": tier, "title": f"T{i}", "impact": "x",
                "done_when": "d", "target": {"kind": "file", "path": f"a{i}.py"}}

    setup, plan = row(0, "improve_signal"), row(1, "plan")
    week = {"actions": [setup], "total": 1, "by_tier": {"improve_signal": 1}}
    quarter = {"actions": [plan, setup], "total": 2, "by_tier": {"plan": 1, "improve_signal": 1}}

    block = compact_actions_view({"horizons": {"week": week, "quarter": quarter}}, full=False)
    assert block["week"] == {"total": 0}
    assert block["quarter"]["total"] == 1
    assert [a["id"] for a in block["quarter"]["actions"]] == ["act_1", "act_0"]

    # No work anywhere: the setup rows still show.
    block = compact_actions_view({"horizons": {"week": week, "quarter": week}}, full=False)
    assert [a["id"] for a in block["week"]["actions"]] == ["act_0"]


def test_a_repository_wide_target_sends_no_empty_path():
    row = {"id": "act_0", "tier": "improve_signal", "title": "Add a coverage report",
           "impact": "x", "target": {"kind": "repo", "path": "", "symbol": None}}
    view = {"horizons": {"week": {"actions": [row], "total": 1, "by_tier": {}},
                         "quarter": {"actions": [], "total": 0, "by_tier": {}}}}  # fmt: skip

    (only,) = compact_actions_view(view, full=False)["week"]["actions"]

    assert only["target"] == {"kind": "repo"}


def test_a_setup_row_carries_its_command_and_other_rows_cost_what_they_did():
    target = {"kind": "repo", "path": "", "symbol": None}
    setup = {"id": "act_0", "tier": "improve_signal", "title": "Add a coverage report",
             "impact": "x", "done_when": "d", "target": target,
             "command": "repowise coverage setup"}
    plan = {**setup, "id": "act_1", "tier": "plan", "command": "repowise dead-code"}
    bare = {**setup, "id": "act_2", "command": None}
    view = {"horizons": {"week": {"actions": [setup, plan, bare], "total": 3, "by_tier": {}},
                         "quarter": {"actions": [], "total": 0, "by_tier": {}}}}  # fmt: skip

    lean = compact_actions_view(view, full=False)["week"]["actions"]
    full = compact_actions_view(view)["week"]["actions"]

    assert [row.get("command") for row in lean] == ["repowise coverage setup", None, None]
    assert "command" not in lean[1] and "command" not in lean[2]
    assert [row.get("command") for row in full] == [
        "repowise coverage setup", "repowise dead-code", None
    ]
    assert "command" not in full[2]


def _rung_rows(*rungs: int | None) -> list[dict]:
    target = {"kind": "repo", "path": "", "symbol": None}
    work = {"id": "act_w", "tier": "plan", "title": "Work", "impact": "x", "done_when": "d",
            "target": target}  # fmt: skip
    setup = [
        {**work, "id": f"act_{i}", "tier": "improve_signal", "title": f"Step {i}", "rung": rung}
        for i, rung in enumerate(rungs)
    ]
    return [work, *setup]


def _ids(view: dict, *, full: bool) -> list[str]:
    return [a["id"] for a in compact_actions_view(view, full=full)["week"]["actions"]]


def _view(rows: list[dict]) -> dict:
    return {"horizons": {"week": {"actions": rows, "total": len(rows), "by_tier": {}},
                         "quarter": {"actions": rows, "total": len(rows), "by_tier": {}}}}  # fmt: skip


def test_the_default_setup_slots_go_to_one_row_per_open_rung():
    # Written answers has two rows, the running system two plugins: a plain
    # cut spent both setup slots on rung 3 and no plugin reached the agent.
    view = _view(_rung_rows(3, 3, 5, 5))

    assert _ids(view, full=False) == ["act_w", "act_0", "act_2"]
    # Same number of rows as before: the second rung-3 row gave its place.
    assert len(_ids(view, full=False)) == 3


def test_with_more_open_rungs_than_slots_the_lowest_rungs_keep_them():
    view = _view(_rung_rows(1, 3, 4, 5))

    assert _ids(view, full=False) == ["act_w", "act_0", "act_1"]


def test_a_depth_row_never_takes_a_slot_from_a_ladder_rung():
    view = _view(_rung_rows(3, 7, 5))

    assert _ids(view, full=False) == ["act_w", "act_0", "act_2"]


def test_include_actions_lists_every_setup_row_in_the_lead_horizon_only():
    view = _view(_rung_rows(1, 3, 4, 5, 5, 7))

    block = compact_actions_view(view, full=True)

    assert [a["id"] for a in block["week"]["actions"]] == [
        "act_w", "act_0", "act_1", "act_2", "act_3", "act_4", "act_5"
    ]
    assert [a["id"] for a in block["quarter"]["actions"]] == ["act_w", "act_0", "act_1"]


def test_a_suggested_plugin_row_names_its_plugin_and_other_rows_do_not():
    target = {"kind": "repo", "path": "", "symbol": None}
    suggested = {"id": "act_0", "tier": "improve_signal", "title": "Connect Sentry",
                 "impact": "x", "done_when": "d", "target": target,
                 "command": "repowise plugins add sentry", "plugin": "sentry"}  # fmt: skip
    other = {**suggested, "id": "act_1", "plugin": None}
    view = {"horizons": {"week": {"actions": [suggested, other], "total": 2, "by_tier": {}},
                         "quarter": {"actions": [], "total": 0, "by_tier": {}}}}  # fmt: skip

    for full in (False, True):
        rows = compact_actions_view(view, full=full)["week"]["actions"]
        assert rows[0]["plugin"] == "sentry"
        assert "plugin" not in rows[1]


def test_budget_sheds_the_block_before_the_protected_ones():
    from repowise.server.mcp_server._budget.contracts import _CONTRACTS

    contract = _CONTRACTS["get_overview"]
    order = contract.shed_order
    assert order.index("next_actions.quarter.actions[]") < order.index("next_actions")
    assert "next_actions" not in contract.protected



def _factory(url: str):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from repowise.core.persistence import create_engine

    return async_sessionmaker(create_engine(url))


def _record(monkeypatch, gate=None):
    """Stand-ins for the two slow blocks that note the session each read on."""
    from repowise.server.mcp_server.tool_overview import tool

    seen: dict = {}

    async def code_health(session, _repo):
        seen["code_health"] = session
        if gate is not None:
            await gate.wait()  # finishes only if next_actions runs meanwhile
        return {"average_health": 7.0}

    async def next_actions(session, _repo, full=False, alias=None):
        seen["next_actions"] = session
        if gate is not None:
            gate.set()
        return {}, None

    monkeypatch.setattr(tool, "_build_code_health", code_health)
    monkeypatch.setattr(tool, "_build_next_actions", next_actions)
    return seen


@pytest.mark.asyncio
async def test_on_a_file_store_the_slow_blocks_read_together_on_their_own_sessions(
    tmp_path, monkeypatch
):
    import asyncio

    from repowise.server.mcp_server.tool_overview.tool import _slow_reads

    seen = _record(monkeypatch, gate=asyncio.Event())
    caller = object()
    slow = _slow_reads(caller, _factory(f"sqlite+aiosqlite:///{(tmp_path / 'w.db').as_posix()}"), None)
    health, actions = await asyncio.wait_for(slow, timeout=10)

    assert health == {"average_health": 7.0} and actions == ({}, None)
    assert seen["code_health"] is not caller and seen["next_actions"] is not caller
    assert seen["code_health"] is not seen["next_actions"]


@pytest.mark.asyncio
async def test_on_a_shared_connection_they_read_in_turn_on_the_callers_session(monkeypatch):
    from repowise.server.mcp_server.tool_overview.tool import _slow_reads

    seen = _record(monkeypatch)
    caller = object()
    slow = _slow_reads(caller, _factory("sqlite+aiosqlite:///:memory:"), None)
    assert seen == {}, "nothing reads before the caller's own reads are done"
    await slow
    assert seen == {"code_health": caller, "next_actions": caller}


@pytest.mark.asyncio
async def test_a_failed_overview_leaves_no_slow_read_running(tmp_path, monkeypatch):
    import asyncio

    from repowise.server.mcp_server.tool_overview.tool import _abandon, _slow_reads

    _record(monkeypatch, gate=asyncio.Event())
    from repowise.server.mcp_server.tool_overview import tool

    async def stuck(session, _repo, full=False, alias=None):
        await asyncio.Event().wait()

    monkeypatch.setattr(tool, "_build_next_actions", stuck)
    before = asyncio.all_tasks()
    slow = _slow_reads(object(), _factory(f"sqlite+aiosqlite:///{(tmp_path / 'w.db').as_posix()}"), None)
    await asyncio.sleep(0)
    await _abandon(slow)

    assert slow.done()
    assert asyncio.all_tasks() <= before
    # The fallback is a coroutine that never started; abandoning closes it.
    lazy = _slow_reads(object(), _factory("sqlite+aiosqlite:///:memory:"), None)
    await _abandon(lazy)
    assert lazy.cr_frame is None
