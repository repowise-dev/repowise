"""``get_health(include=["performance"])`` carries what stored runs measured.

With ranked evidence the ``performance_measured`` block lists, for each
workload's newest run, its functions ranked by self time (the cost) with their
basis (workload class, age, samples, where the run's time went, interval);
without it, one ``status`` token says why. Nothing else in any response moves.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

import pytest

from repowise.core.persistence.crud import replace_symbol_hotness, replace_workload_hotness
from repowise.core.persistence.models import EvidenceRun
from tests.unit.server.mcp import test_performance_levels

LOGIN = "src/auth/service.py::login"
SHARED = "src/shared.py::load"
MEASURED_AT = datetime(2026, 11, 15, tzinfo=UTC)

#: Five callers behind one shared helper, materialized into the queue.
materialized = test_performance_levels.materialized


#: Run id -> workload class of the runs the tests store.
RUNS = {"r1": "entry_point", "r2": "load_test", "r3": "unit_test"}


def _hot(symbol_id: str, *, run: str = "r1", rank: int = 1, **over) -> dict:
    """A ``workload_hotness`` row: ``self_share`` is the cost it ranks by."""
    return {
        "run_id": run,
        "symbol_id": symbol_id,
        "rank": rank,
        "tier": "ranked",
        "total_share": 0.3,
        "self_share": 0.1,
        "share_low": 0.08,
        "share_high": 0.12,
        "samples": 100,
        "freshness": "current",
        "ordering_only": False,
        **over,
    }


async def _seed(session, repo_id: str, rows: list[dict]) -> None:
    session.add_all(
        EvidenceRun(
            id=run_id,
            repository_id=repo_id,
            run_key=run_id,
            kind="profile",
            format="repowise-evidence-v1",
            source="cli",
            workload_name=f"w-{run_id}",
            workload_class=cls,
            value_kind="wall",
            unit="samples",
            commit_sha="c" * 40,
            measured_at=MEASURED_AT,
            total_value=1000.0,
            explained_value=950.0,
            repo_self_value=470.0,
            wait_value=300.0,
            library_value=120.0,
            unlisted_symbols=4,
        )
        for run_id, cls in RUNS.items()
    )
    await session.flush()
    # ``unranked_reason`` reads the per-function view.
    per_symbol = {r["symbol_id"]: r["freshness"] for r in rows}
    await replace_symbol_hotness(
        session, repo_id, [{"symbol_id": k, "freshness": v} for k, v in per_symbol.items()]
    )
    await replace_workload_hotness(session, repo_id, [r for r in rows if r["tier"] != "measured"])
    await session.commit()


async def _measured(**kw) -> dict:
    from repowise.server.mcp_server import get_health

    return (await get_health(include=["performance"], only=["performance_measured"], **kw))[
        "performance_measured"
    ]


def _size(result: dict) -> int:
    result.get("_meta", {}).pop("timing_ms", None)
    return len(json.dumps(result, default=str))


@pytest.mark.asyncio
async def test_health_keeps_function_waits_separate_from_self_and_run_waits(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, self_share=0, wait_share=0.26)])
    block = await _measured()
    assert block["rows"][0]["share"] == 0
    assert block["rows"][0]["wait_share"] == 0.26
    assert block["runs"][0]["wait_share"] == 0.3


@pytest.mark.asyncio
async def test_no_runtime_data_is_one_token_and_a_command(setup_mcp, materialized):
    assert await _measured() == {
        "basis": "unknown",
        "status": "no_runtime_data",
        "command": "repowise evidence setup --format json",
    }


@pytest.mark.asyncio
async def test_stale_and_not_ranked(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, tier="measured", freshness="stale")])
    assert (await _measured())["status"] == "stale"

    await replace_symbol_hotness(session, materialized, [{"symbol_id": LOGIN, "rank": 14, "freshness": "current"}])
    await session.commit()
    assert await _measured() == {"basis": "unknown", "status": "not_ranked"}


@pytest.mark.asyncio
async def test_not_ranked_says_why_for_the_newest_run(setup_mcp, session, materialized):
    from repowise.core.persistence.models import EvidenceSymbolCost

    await _seed(session, materialized, [_hot(LOGIN, tier="measured")])
    # The newest run that may lead (``r2``, by id at one time; ``r3`` is a unit-test
    # run, which never speaks for the program's) is short: its costliest function
    # holds 29 self samples, one under the floor.
    session.add(EvidenceSymbolCost(
        run_id="r2", symbol_id=LOGIN, repository_id=materialized, self_value=29.0, self_samples=29,
    ))
    await session.commit()
    assert await _measured() == {
        "basis": "unknown",
        "status": "not_ranked",
        "note": "w-r2: 1,000 samples, too few to rank any function (the costliest holds 29, "
        "ranking needs >= 30): profile a longer run or repeat the workload",
    }

    # Most of its time outside repo code: that is the reason, whatever the samples.
    run = await session.get(EvidenceRun, "r2")
    run.repo_self_value, run.library_value = 0.0, 900.0
    await session.commit()
    assert (await _measured())["note"] == (
        "w-r2: most time is outside repo code (repo code itself 0%, waits 30%, libraries 90%), "
        "so no function ranks. Libraries hold 90%: calling them less (caching, batching, fewer "
        "queries) moves it"
    )


@pytest.mark.asyncio
async def test_rows_carry_their_basis_and_cap(setup_mcp, session, materialized):
    rows = [_hot(LOGIN)]
    rows += [_hot(f"src/app.py::f{i}", rank=i + 2) for i in range(3)]
    rows += [_hot(SHARED, rank=5)]
    # A load test ranks the same function: it keeps its own row there.
    rows += [_hot(LOGIN, run="r2")]
    rows += [_hot("src/app.py::t", run="r3")]
    await _seed(session, materialized, rows)

    block = await _measured()
    assert block["basis"] == "measured"
    # Three per run, so the load test's row is not cut away by the other run's.
    # Runs measured at the same time come in a stable order (newest, then id).
    assert [(r["run_id"], r["symbol_id"]) for r in block["rows"]] == [
        ("r2", LOGIN), ("r1", LOGIN), ("r1", "src/app.py::f0"), ("r1", "src/app.py::f1"),
    ]
    assert (block["rows_total"], block["rows_emitted"], block["rows_reduced_reason"]) == (
        6,
        4,
        "limit",
    )
    row = next(r for r in block["rows"] if r["run_id"] == "r1")
    # The action row's MCP form: the cost and how to verify a fix, no
    # bookkeeping (lines, interval, samples, inclusive are the JSON form's).
    assert row == {"symbol_id": LOGIN, "run_id": "r1", "share": 0.1}
    # Unit-test runs are listed apart and never lead.
    assert [r["symbol_id"] for r in block["in_tests"]] == ["src/app.py::t"]
    assert block["in_tests_total"] == 1 and "in_tests_reduced_reason" not in block
    runs = {run["run_id"]: run for run in block["runs"]}
    assert set(runs) == {"r1", "r2", "r3"}
    assert runs["r1"]["workload_class"] == "entry_point"
    assert runs["r1"]["samples"] == 1000
    assert (runs["r1"]["repo_self_share"], runs["r1"]["wait_share"]) == (0.47, 0.3)
    assert "explained_share" not in runs["r1"]
    assert runs["r1"]["age_days"] is not None and runs["r1"]["commit"] == "c" * 12
    # No benchmark measures the rows: the workload's rerun, once on the run.
    assert runs["r1"]["verify"].startswith("repowise perf measure --save before -- <command that runs w-r1>")
    assert runs["r2"]["verify"].startswith("run the load again")
    assert "verify" not in runs["r3"]

    wide = await _measured(limit=10)
    assert len(wide["rows"]) == 6 and "rows_reduced_reason" not in wide
    # A function a production static cause sits on keeps its place and names the cause.
    shared = next(r for r in wide["rows"] if r["symbol_id"] == SHARED)
    assert wide["rows"].index(shared) == 5 and shared["on_static_findings"][0].startswith("perf")
    assert "on_static_findings" not in wide


@pytest.mark.asyncio
async def test_an_import_row_says_import_time_and_others_add_nothing(setup_mcp, session, materialized):
    module = "src/auth/service.py::<module>"
    await _seed(session, materialized, [_hot(module), _hot(LOGIN, rank=2)])
    rows = {r["symbol_id"]: r for r in (await _measured(limit=10))["rows"]}
    assert rows[module]["label"] == "import time" and "lines" not in rows[module]
    assert "label" not in rows[LOGIN]


@pytest.mark.asyncio
async def test_totals_count_past_the_page_cap(setup_mcp, session, materialized):
    """Twelve ranked functions: the page holds ten, the total says twelve."""
    await _seed(session, materialized, [_hot(f"src/app.py::f{i}", rank=i + 1) for i in range(12)])

    block = await _measured(limit=10)
    assert (block["rows_total"], block["rows_emitted"], block["rows_reduced_reason"]) == (
        12,
        10,
        "limit",
    )
    empty = await _measured(limit=0)
    assert (empty["rows"], empty["rows_total"]) == ([], 12)


@pytest.mark.asyncio
async def test_no_surface_word_hot_or_cold(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN), _hot("src/app.py::t", run="r3")])
    text = json.dumps(await _measured(limit=10))
    assert not re.search(r"\b(hot|cold)", text, re.IGNORECASE), text


@pytest.mark.asyncio
async def test_other_calls_do_not_move(setup_mcp, session, materialized):
    """Evidence reaches only ``include=["performance"]`` on the dashboard."""
    from repowise.server.mcp_server import get_health

    default = _size(await get_health())
    summary = _size(await get_health(include=["performance"], only=["performance_summary"]))
    targeted = await get_health(targets=["src/auth/service.py"], include=["performance"])
    assert "performance_measured" not in targeted

    await _seed(session, materialized, [_hot(LOGIN)])
    plain = await get_health()
    assert "performance_measured" not in plain
    assert _size(plain) == default
    assert _size(await get_health(include=["performance"], only=["performance_summary"])) == summary
    targeted = await get_health(targets=["src/auth/service.py"], include=["performance"])
    assert "performance_measured" not in targeted


@pytest.mark.asyncio
async def test_summary_names_the_queue_call_only_when_the_queue_is_not_here(
    setup_mcp, materialized
):
    from repowise.server.mcp_server import get_health

    full = await get_health(include=["performance"])
    assert "performance_opportunities" in full
    assert "next_call" not in full["performance_summary"]
    alone = await get_health(include=["performance"], only=["performance_summary"])
    assert alone["performance_summary"]["next_call"]["tool"] == "get_health"
    # ``limit=0`` lists no item, so the summary still points at the queue.
    totals_only = await get_health(include=["performance"], limit=0)
    assert totals_only["performance_opportunities"] == []
    assert totals_only["performance_summary"]["next_call"]["tool"] == "get_health"


@pytest.mark.asyncio
async def test_an_index_from_before_the_workload_view_says_to_update(setup_mcp, session, materialized):
    await _seed(session, materialized, [])
    ranked = {"symbol_id": LOGIN, "rank": 1, "tier": "ranked", "freshness": "current"}
    await replace_symbol_hotness(session, materialized, [{**ranked, "run_id": "r1"}])
    await session.commit()
    assert await _measured() == {
        "basis": "unknown", "status": "needs_update", "command": "repowise update",
    }


@pytest.mark.asyncio
async def test_a_thin_newest_run_beside_a_ranked_older_one_says_to_update(
    setup_mcp, session, materialized
):
    """Built, the view lists the older run that ranks, so an empty one was never built."""
    from datetime import timedelta

    await _seed(session, materialized, [])
    session.add(
        EvidenceRun(
            id="r1-new", repository_id=materialized, run_key="r1-new", kind="profile",
            format="repowise-evidence-v1", source="cli", workload_name="w-r1",
            workload_class="entry_point", measured_at=MEASURED_AT + timedelta(days=1),
        )
    )
    # Ranked in the older run of the workload only.
    ranked = {"symbol_id": LOGIN, "rank": 1, "tier": "ranked", "freshness": "current"}
    await replace_symbol_hotness(session, materialized, [{**ranked, "run_id": "r1"}])
    await session.commit()
    assert await _measured() == {
        "basis": "unknown", "status": "needs_update", "command": "repowise update",
    }


@pytest.mark.asyncio
async def test_a_measured_only_cause_stays_off_the_agent_surface(setup_mcp, session, materialized):
    """A cause minted from a measurement alone is work on the people's
    surfaces; the agent's default response does not change by one byte."""
    from repowise.core.persistence.crud import finalize_performance_opportunities
    from repowise.core.persistence.crud.analysis.fix_first import (
        clear_fix_first_cache,
        load_fix_first,
    )
    from repowise.core.persistence.crud.analysis.performance import measured_hotspot_ids
    from repowise.server.mcp_server import get_health, get_overview

    default = _size(await get_health())
    overview = _size(await get_overview())
    performance = await get_health(include=["performance"], limit=50)

    await _seed(session, materialized, [_hot("src/app.py::decode", tier="lead_candidate")])
    await finalize_performance_opportunities(session, materialized, analyzed_commit="c" * 40)
    await session.commit()
    clear_fix_first_cache()

    (minted,) = await measured_hotspot_ids(session, materialized)
    people = await load_fix_first(session, materialized, limit=None)
    assert minted in {i.source.opportunity_id for i in people.items}

    plain = await get_health()
    assert _size(plain) == default
    assert minted not in json.dumps(plain)
    after = await get_health(include=["performance"], limit=50)
    assert minted not in json.dumps(after)
    # Items, totals, facets and the summary all leave it out: only the
    # existing measured block is new.
    for block in (after, performance):
        block.pop("performance_measured", None)
        block.pop("_meta", None)
    # A rebuild writes its plans anew, so only their ids may differ.
    def plain(block: dict) -> str:
        return re.sub(r'"plan_id": "[0-9a-f]{32}"', '"plan_id": ""', json.dumps(block))

    assert plain(after) == plain(performance)
    assert len(json.dumps(after)) == len(json.dumps(performance))
    shown = await get_overview()
    assert _size(shown) == overview
    assert minted not in json.dumps(shown)


def test_a_run_names_its_newer_unranked_run_only_when_it_has_one() -> None:
    from repowise.server.mcp_server.tool_health.pillars import _measured_run

    run = {
        "run_id": "r1", "workload_class": "entry_point", "workload_name": "w", "commit": "a" * 40,
        "age_days": 1, "samples": 10, "repo_self_share": 0.1, "wait_share": 0.5,
        "library_share": 0.0, "outside_production": 0, "value_kind": "wall",
        "ordering_only": False, "newer_run": None,
    }
    assert "newer_run" not in _measured_run(run)
    newer = {"run_id": "r2", "commit": "d" * 40, "measured_at": None, "reason": "ahead_of_index"}
    assert _measured_run({**run, "newer_run": newer})["newer_run"] == {
        "commit": "d" * 12, "reason": "ahead_of_index",
    }
    # A newer run that ranks nothing for a known reason says when it ran and why.
    note = "most time is outside repo code (repo code itself 0%), so no function ranks"
    newer = {
        "run_id": "r2", "commit": "d" * 40, "measured_at": "2026-11-16T09:30:00+00:00",
        "reason": "not_ranked", "note": note,
    }
    assert _measured_run({**run, "newer_run": newer})["newer_run"] == {
        "commit": "d" * 12, "measured_on": "2026-11-16", "reason": "not_ranked", "note": note,
    }


def test_only_a_production_run_names_its_window_as_its_rows_claim() -> None:
    from repowise.server.mcp_server.tool_health.pillars import _measured_run

    run = {
        "run_id": "r1", "workload_class": "load_test", "workload_name": "api", "commit": None,
        "age_days": 1, "samples": 10, "repo_self_share": 0.1, "wait_share": 0.5,
        "library_share": 0.0, "outside_production": 0, "value_kind": "wall",
        "ordering_only": False, "newer_run": None,
    }
    assert "window" not in _measured_run(run)
    claim = "in production over 2026-10-30 to 2026-11-26, deployed commit unknown"
    window = {"start": None, "end": None, "base_commit": None, "claim": claim}
    production = _measured_run({**run, "workload_class": "production", "window": window})
    # One short string, not the REST object: the agent reads the claim.
    assert production["window"] == claim


async def test_benchmarks_list_compact_with_the_function_each_measures(monkeypatch) -> None:
    from types import SimpleNamespace

    from repowise.server.mcp_server.tool_health import pillars

    row = {
        "run_id": "b1", "benchmark": "BenchmarkGetMapFromFormData/Small",
        "benchmark_symbol_id": "context_test.go::BenchmarkGetMapFromFormData",
        "measures": "context.go::getMapFromFormData", "time": 105.1, "unit": "ns",
        "allocs_per_op": 1.0, "bytes_per_op": 48.0,
    }
    unnamed = {**row, "benchmark": "Benchmark404", "measures": None, "allocs_per_op": None}
    run = {"run_id": "b1", "workload_class": "benchmark", "workload_name": "go bench results .",
           "commit": "c" * 40, "measured_at": None, "age_days": 2}
    other = {**run, "run_id": "b0"}
    view = {"benchmarks": {"runs": [run, other], "rows": [row, unnamed], "total": 7}}

    async def fake(*_a, **_k):
        return view

    monkeypatch.setattr(pillars, "measured_costs", fake)
    block = await pillars._measured_block(None, "repo", SimpleNamespace(limit=10, limit_explicit=False))
    assert block == {
        "basis": "measured",
        # Only the run a shown row came from.
        "runs": [{"run_id": "b1", "workload_class": "benchmark",
                  "workload_name": "go bench results .", "commit": "c" * 12, "age_days": 2}],
        "benchmarks": [
            {"benchmark": "BenchmarkGetMapFromFormData/Small",
             "measures": "context.go::getMapFromFormData", "run_id": "b1", "time": 105.1,
             "unit": "ns", "allocs_per_op": 1.0},
            {"benchmark": "Benchmark404", "run_id": "b1", "time": 105.1, "unit": "ns"},
        ],
        "benchmarks_total": 7,
    }


@pytest.mark.asyncio
async def test_a_slower_benchmark_adds_one_line(setup_mcp, session, materialized):
    """Only a slower workload adds ``slower``; with none the block is unchanged
    (``test_no_runtime_data_is_one_token_and_a_command`` pins it whole)."""
    from repowise.core.persistence.models import EvidenceBenchmarkResult

    for i, (commit, median) in enumerate([("a", 100), ("a", 101), ("a", 99), ("b", 180)]):
        run_id = f"b{i}"
        session.add(
            EvidenceRun(
                id=run_id, repository_id=materialized, run_key=run_id, kind="benchmark",
                format="go-bench", source="cli", workload_name="go bench",
                workload_class="benchmark", commit_sha=commit * 40,
                measured_at=datetime(2026, 11, 10 + i, tzinfo=UTC),
            )
        )
        await session.flush()
        session.add(
            EvidenceBenchmarkResult(
                run_id=run_id, benchmark_key="pkg.BenchmarkRoute", repository_id=materialized,
                unit="ns", lower_is_better=True, median=median, min=median, max=median,
            )
        )
        await session.flush()

    [line] = (await _measured())["slower"]
    assert line.startswith('"go bench": 1 benchmark slower than the band of 3 earlier runs')
    assert "BenchmarkRoute 1.80x" in line


@pytest.mark.asyncio
async def test_a_row_says_what_to_do_from_what_its_run_measured_inside_it(
    setup_mcp, session, materialized
):
    """The action row's MCP form: ``next`` from what the run measured inside the
    function; ``why``, owner and tests stay with the JSON form and ``get_context``."""
    import json as _json

    from repowise.core.persistence.models import EvidenceSymbolCost

    await _seed(session, materialized, [_hot(LOGIN), _hot(SHARED, rank=2)])
    inside = [
        {"name": "is_file", "kind": "library", "share": 0.7,
         "leaf": {"name": "stat", "kind": "native", "share": 0.7}},
    ]
    session.add(
        EvidenceSymbolCost(
            run_id="r1", symbol_id=LOGIN, repository_id=materialized, inside_json=_json.dumps(inside)
        )
    )
    await session.commit()

    block = await _measured()
    login, shared = block["rows"]
    assert login["symbol_id"] == LOGIN and login["next"].startswith("cache the answer")
    assert "next" not in shared
    assert not {"why", "owner", "tests", "lines", "share_low", "verify"} & set(login)
    (run,) = block["runs"]
    assert run["verify"].startswith("repowise perf measure --save before -- <command that runs w-r1>")


@pytest.mark.asyncio
async def test_a_measured_cause_that_leads_with_a_next_step_is_on_the_agent_surface(
    setup_mcp, session, materialized
):
    """A cause minted from a measurement whose run says what to do leads Fix
    first, and get_health (Fix first, the perf page, the counts) and
    get_overview's Do next carry it; the generated agent files do not."""
    from repowise.core.persistence.crud import finalize_performance_opportunities
    from repowise.core.persistence.crud.analysis.fix_first import clear_fix_first_cache
    from repowise.core.persistence.crud.analysis.performance import measured_hotspot_ids
    from repowise.core.persistence.models import EvidenceSymbolCost
    from repowise.server.mcp_server import get_health, get_overview

    before = await get_health(include=["performance"], limit=50)
    hot = "src/app.py::decode"
    await _seed(session, materialized, [_hot(hot, tier="lead_candidate")])
    inside = [
        {"name": "is_file", "kind": "library", "share": 0.6,
         "leaf": {"name": "stat", "kind": "native", "share": 0.6}},
        {"name": "rglob", "kind": "library", "share": 0.3},
    ]
    session.add(
        EvidenceSymbolCost(
            run_id="r1", symbol_id=hot, repository_id=materialized,
            inside_json=json.dumps(inside),
        )
    )
    await session.flush()
    await finalize_performance_opportunities(session, materialized, analyzed_commit="c" * 40)
    await session.commit()
    clear_fix_first_cache()

    (minted,) = await measured_hotspot_ids(session, materialized)
    assert await measured_hotspot_ids(session, materialized, without_step=True) == frozenset()

    after = await get_health(include=["performance"], limit=50)
    lead = after["fix_first"]["lead"]
    assert lead["next_call"]["arguments"]["opportunity_id"] == minted
    assert "os.scandir" in lead["first_step"]["action"] and lead["verify"]["command"]
    # The perf page and its counts carry it too: one more cause than before.
    assert minted in json.dumps(after["performance_opportunities"])
    assert (
        after["performance_opportunities_total"] == before["performance_opportunities_total"] + 1
    )
    week = (await get_overview())["next_actions"]["week"]["actions"]
    assert week[0]["title"] == "Speed up decode"


async def _seed_statements(session, repo_id: str, rows: list[tuple]) -> None:
    from repowise.core.persistence.models import EvidenceStatementStats

    session.add(
        EvidenceRun(
            id="s1", repository_id=repo_id, run_key="s1", kind="statement_stats",
            format="repowise-evidence-v1", source="plugin", workload_name="orders-db",
            workload_class="production", value_kind="wall", unit="ms", environment="prod",
            commit_sha="d" * 40, measured_at=MEASURED_AT,
        )
    )
    await session.flush()
    session.add_all(
        EvidenceStatementStats(
            run_id="s1", statement_fp=f"{i:016x}", repository_id=repo_id, symbol_id=sid,
            issuer=issuer, calls=calls, total_ms=ms, mean_ms=ms / calls,
        )
        for i, (sid, issuer, calls, ms) in enumerate(rows)
    )
    await session.commit()


@pytest.mark.asyncio
async def test_production_statements_list_compactly_beside_no_profile(setup_mcp, session, materialized):
    """Only a production statement run: its functions are measured rows with
    calls and mean, the next window is the run's verify, and the share on no
    single function is named by what the join found."""
    await _seed_statements(
        session,
        materialized,
        [
            (LOGIN, "function", 40, 600.0),
            (SHARED, "function", 10, 200.0),
            (None, "ambiguous", 3, 150.0),
            (None, "database_schedule", 1, 50.0),
        ],
    )
    block = await _measured()
    assert block["basis"] == "measured" and "rows" not in block
    login, shared = block["statements"]
    assert login == {"symbol_id": LOGIN, "run_id": "s1", "share": 0.6, "calls": 40, "mean_ms": 15.0}
    assert (shared["symbol_id"], shared["share"], shared["mean_ms"]) == (SHARED, 0.2, 20.0)
    # A production static cause on the function is named, as on a profile row.
    assert shared["on_static_findings"][0].startswith("perf")
    assert block["statements_total"] == 2
    (run,) = block["runs"]
    assert run == {
        "run_id": "s1", "workload_class": "production", "workload_name": "orders-db",
        "commit": "d" * 12, "age_days": run["age_days"],
        "verify": "compare this row in the next orders-db window",
        "unattributed": {"ambiguous": 0.15, "database_schedule": 0.05},
        "window": f"in production, window unknown, deployed {'d' * 12}",
    }


@pytest.mark.asyncio
async def test_statements_on_no_single_function_read_not_ranked(setup_mcp, session, materialized):
    await _seed_statements(session, materialized, [(None, "ambiguous", 3, 150.0)])
    block = await _measured()
    # Nothing is ranked, and the window's run still says where its time went.
    assert (block["basis"], block["status"]) == ("unknown", "not_ranked")
    assert "statements" not in block and "statements_total" not in block
    (run,) = block["runs"]
    assert (run["run_id"], run["unattributed"]) == ("s1", {"ambiguous": 1.0})


@pytest.mark.asyncio
async def test_production_routes_list_compactly_beside_no_profile(setup_mcp, session, materialized):
    """Only a production route run: its handlers are measured rows with the
    route, requests, mean and p95; the next window is the run's verify."""
    from repowise.core.persistence.models import EvidenceRouteLatency

    session.add(
        EvidenceRun(
            id="q1", repository_id=materialized, run_key="q1", kind="route_latency",
            format="repowise-evidence-v1", source="plugin", workload_name="api",
            workload_class="production", value_kind="wall", unit="ms", environment="prod",
            commit_sha="d" * 40, measured_at=MEASURED_AT,
        )
    )
    await session.flush()
    session.add_all(
        EvidenceRouteLatency(
            run_id="q1", method="GET", route=route, repository_id=materialized,
            handler_symbol_id=sid, request_count=count, p50_ms=None, p95_ms=p95, total_ms=ms,
            error_count=None,
        )
        for route, sid, count, p95, ms in [
            ("/login", LOGIN, 40, 30.0, 600.0),
            ("/other", None, 5, None, 400.0),
        ]
    )
    await session.commit()
    block = await _measured()
    assert block["basis"] == "measured" and "rows" not in block and "statements" not in block
    (login,) = block["routes"]
    assert login == {
        "symbol_id": LOGIN, "run_id": "q1", "share": 0.6, "route": "GET /login",
        "requests": 40, "mean_ms": 15.0, "p95_ms": 30.0,
    }
    assert block["routes_total"] == 1
    (run,) = block["runs"]
    assert run["verify"] == "compare this row in the next api window"
    assert run["unattributed"] == {"unjoined": 0.4}


@pytest.mark.asyncio
async def test_a_run_says_when_repo_code_barely_explains_it_and_what_changed(
    setup_mcp, session, materialized
):
    from sqlalchemy import update

    from repowise.core.persistence.models import EvidenceSymbolCost

    await _seed(session, materialized, [_hot(LOGIN), _hot(SHARED, run="r2")])
    await session.execute(update(EvidenceRun).where(EvidenceRun.id == "r1").values(repo_self_value=40.0))
    # Both runs recorded calls, so neither says it recorded none.
    own = json.dumps([{"name": "(own code)", "kind": "own", "share": 1.0}])
    session.add_all(
        EvidenceSymbolCost(run_id=run, symbol_id=sid, repository_id=materialized, inside_json=own)
        for run, sid in (("r1", LOGIN), ("r2", SHARED))
    )
    stale = {**_hot("src/app.py::gone", self_share=0.2, freshness="stale"), "rank": None}
    await replace_symbol_hotness(session, materialized, [_hot(LOGIN), _hot(SHARED, run="r2"), stale])
    await session.commit()

    runs = {run["run_id"]: run for run in (await _measured())["runs"]}
    assert runs["r1"]["note"].startswith("faster code of its own moves this run little")
    assert runs["r1"]["changed_since"] == [{"symbol_id": "src/app.py::gone", "share": 0.2}]
    # A run repo code explains, with nothing changed, carries neither key.
    assert "note" not in runs["r2"] and "changed_since" not in runs["r2"]


async def test_a_run_with_no_calls_stored_says_why_its_rows_have_no_step(
    setup_mcp, session, materialized
):
    """The note reaches the agent on the run that stored no calls, once, and the
    run that did store them, and every row, read as without it."""
    from repowise.core.evidence.status import NO_CALLS_NOTE
    from repowise.core.persistence.models import EvidenceSymbolCost

    await _seed(session, materialized, [_hot(LOGIN), _hot(SHARED, run="r2")])
    before = await _measured()
    session.add(
        EvidenceSymbolCost(
            run_id="r2", symbol_id=SHARED, repository_id=materialized,
            drivers_json=json.dumps([{"symbol": LOGIN, "share": 1.0}]),
        )
    )
    await session.commit()

    after = await _measured()
    runs = {run["run_id"]: run for run in after["runs"]}
    assert runs["r1"]["note"] == NO_CALLS_NOTE
    assert "note" not in runs["r2"]
    assert json.dumps(after["rows"], sort_keys=True).count(NO_CALLS_NOTE) == 0
    assert [r["symbol_id"] for r in after["rows"]] == [r["symbol_id"] for r in before["rows"]]


def test_a_run_passes_its_covering_function_through_unchanged() -> None:
    """The run's ``covering`` reaches the agent as stored; a run without one has no key."""
    from repowise.server.mcp_server.tool_health.pillars import _MEASURED_RUN_FIELDS, _measured_run

    run = {f: None for f in _MEASURED_RUN_FIELDS} | {
        "workload_name": "w", "workload_class": "entry_point", "ordering_only": False,
    }
    held = [{"symbol_id": "src/app.py::load", "share": 0.5, "through": "src/app.py::inner",
             "reason": "holds 50% of the run"}]
    assert _measured_run({**run, "covering": held})["covering"] == held
    assert "covering" not in _measured_run(run)


@pytest.mark.asyncio
async def test_no_note_when_a_function_clears_the_floor_or_the_run_is_partial(
    setup_mcp, session, materialized
):
    from repowise.core.persistence.crud import unranked_notes
    from repowise.core.persistence.models import EvidenceSymbolCost

    await _seed(session, materialized, [_hot(LOGIN, tier="measured")])
    # One row counts 12 samples; another has no count, so its 80 (unit: samples) is
    # what ranking reads: a function clears the floor and the run is unranked for
    # another reason, so neither note applies.
    session.add_all([
        EvidenceSymbolCost(run_id="r3", symbol_id=LOGIN, repository_id=materialized,
                           self_value=12.0, self_samples=12),
        EvidenceSymbolCost(run_id="r3", symbol_id=SHARED, repository_id=materialized,
                           self_value=80.0),
    ])
    await session.commit()
    assert "note" not in await _measured()

    # A partly mapped run never ranks by design; its (partial) mark says why.
    run = await session.get(EvidenceRun, "r2")
    run.repo_self_value = 0.0
    await session.commit()
    assert list(await unranked_notes(session, materialized, [run], min_samples=30)) == ["r2"]
    run.mapping_partial = True
    await session.commit()
    assert await unranked_notes(session, materialized, [run], min_samples=30) == {}


@pytest.mark.asyncio
async def test_a_run_stored_with_its_command_verifies_with_that_command(
    setup_mcp, session, materialized
):
    await _seed(session, materialized, [_hot(LOGIN)])
    run = await session.get(EvidenceRun, "r1")
    run.workload_command = "black src"
    await session.commit()

    (run,) = (await _measured())["runs"]

    assert run["verify"] == (
        "repowise perf measure --save before -- black src\n"
        "repowise perf measure --against before -- black src"
    )
    # The command reaches the verify line only: the run's fields are as they were.
    assert "workload_command" not in run and run["workload_name"] == "w-r1"


@pytest.mark.asyncio
async def test_a_load_test_run_with_a_command_reads_as_before(setup_mcp, session, materialized):
    await _seed(session, materialized, [_hot(LOGIN, run="r2")])
    before = await _measured()
    run = await session.get(EvidenceRun, "r2")
    run.workload_command = "locust -f load.py"
    await session.commit()

    # Only an entry point's verify reruns a command: a load test's block is byte-identical.
    assert json.dumps(await _measured(), sort_keys=True, default=str) == json.dumps(
        before, sort_keys=True, default=str
    )
