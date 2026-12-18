"""Progress against a baseline: unit states, frozen packages, relocation and KPIs."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from repowise.core.report.remediation.delta import (
    compute_delta,
    freeze_packages,
    index_file_states,
    index_plan_payoffs,
    run_number,
)
from repowise.core.report.remediation.model import DELTA_STATES, package_id, validate

FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"

SECRET = "ru_71eedb39ad74"  # security, src/payments/config.py
ALLOCATE = "ru_270b836b8c6a"  # fix_first finding on allocate, src/loans/schedule.py
LATE_FEE = "ru_237005b4788c"  # refactoring extract_method on late_fee, plan rp_51c0aa
CHAR_TESTS = "ru_3dcc6c3045fd"  # coverage, characterization tests for allocate
OLD_RATE = "ru_fef028722da4"  # dead_code, src/loans/rates.py
UPGRADE = "ru_fbbfc6b269a3"  # advisories, portal


def _doc() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _unit(doc: dict, uid: str) -> dict:
    return next(u for u in doc["units"] if u["id"] == uid)


def _drop(doc: dict, *uids: str) -> dict:
    doc["units"] = [u for u in doc["units"] if u["id"] not in uids]
    return doc


def _analysed(_repo: str, _path: str) -> str:
    return "analysed"


def _changed(_repo: str, _path: str) -> bool:
    return True


def _states(delta: dict) -> dict[str, str]:
    return {row["id"]: row["state"] for row in delta["units"]}


def _moved_unit(doc: dict, uid: str, new_id: str, path: str, symbol: str) -> dict:
    unit = copy.deepcopy(_unit(doc, uid))
    unit["id"] = new_id
    unit["locations"] = [{"path": path, "symbol": symbol, "line_start": 1, "line_end": 9}]
    return unit


def test_identical_rerun_leaves_every_unit_open() -> None:
    delta = compute_delta(_doc(), _doc(), file_state=_analysed)
    assert delta["comparable"] is True and delta["comparable_reason"] is None
    assert set(_states(delta).values()) == {"open"}
    assert delta["new_units"] == [] and delta["relocated"] == {}
    assert delta["run"] == 2 and delta["baseline"]["run"] == 1
    assert set(delta["counts"]) == {*DELTA_STATES, "new", "relocated"}
    assert delta["repos"] == {"compared": ["lending", "portal"], "left_out": [], "added": []}


def test_every_state_with_its_evidence() -> None:
    baseline, current = _doc(), _doc()
    _drop(current, SECRET, ALLOCATE, LATE_FEE, OLD_RATE, UPGRADE)
    _unit(current, CHAR_TESTS).update(status="false_positive", status_reason="covered by e2e")
    current["repos"] = [r for r in current["repos"] if r["alias"] != "portal"]
    files = {
        "src/payments/config.py": "missing",
        "src/loans/schedule.py": "analysed",
        "src/loans/rates.py": "parse_error",
    }
    delta = compute_delta(
        baseline, current, file_state=lambda _r, p: files[p], file_changed=_changed
    )
    rows = {row["id"]: row for row in delta["units"]}

    assert _states(delta) == {
        SECRET: "resolved_removed",
        ALLOCATE: "resolved_verified",
        LATE_FEE: "unknown",  # a plan that vanished, no payoff and no measure
        CHAR_TESTS: "withdrawn",
        OLD_RATE: "unknown",  # its file failed to parse in the re-run
        UPGRADE: "not_assessed",  # its repo is not in the re-run
    }
    assert rows[CHAR_TESTS]["reason"] == "covered by e2e"
    assert "parse_error" in rows[OLD_RATE]["evidence"][0]
    assert delta["repos"]["left_out"] == ["portal"]
    assert delta["counts"]["resolved_verified"] == 1 and delta["counts"]["unknown"] == 2


def test_plan_payoff_applied_verifies_a_plan() -> None:
    current = _drop(_doc(), LATE_FEE)
    calls = []

    def payoff(repo: str, plan_id: str):
        calls.append((repo, plan_id))
        return {"outcome": "applied", "new_symbol": "src/loans/schedule.py::compute_grace_days"}

    delta = compute_delta(_doc(), current, file_state=_analysed, payoff=payoff)
    assert _states(delta)[LATE_FEE] == "resolved_verified"
    assert ("lending", "rp_51c0aa") in calls
    assert delta["relocated"] == {}


def test_measured_facts_moving_verify_a_plan() -> None:
    current = _drop(_doc(), LATE_FEE)
    peer = _moved_unit(_doc(), ALLOCATE, "ru_000000000001", "src/loans/schedule.py", "late_fee")
    peer["kind"] = "long_method"
    peer["facts"]["ccn"] = 5
    current["units"].append(peer)
    delta = compute_delta(_doc(), current, file_state=_analysed)
    row = next(r for r in delta["units"] if r["id"] == LATE_FEE)
    assert row["state"] == "resolved_verified" and "CCN 9 -> 5" in row["evidence"][0]
    assert delta["new_units"] == ["ru_000000000001"]


def test_stamp_mismatch_lists_units_but_counts_no_progress() -> None:
    current = _drop(_doc(), SECRET, ALLOCATE)
    current["generator"]["stamp"] = "h9.p9.g9.c9.s9"
    files = {"src/payments/config.py": "missing", "src/loans/schedule.py": "analysed"}
    delta = compute_delta(_doc(), current, file_state=lambda _r, p: files[p], file_changed=_changed)
    assert delta["comparable"] is False and "stamp" in delta["comparable_reason"]
    assert _states(delta)[SECRET] == "unknown" and _states(delta)[ALLOCATE] == "unknown"
    assert delta["counts"]["resolved_verified"] == delta["counts"]["resolved_removed"] == 0
    assert all(p["units_resolved"] == 0 for p in delta["packages"])


def test_lost_input_makes_its_layer_not_assessed() -> None:
    baseline, current = _doc(), _drop(_doc(), CHAR_TESTS, ALLOCATE)
    baseline["repos"][0]["inputs"] = {"coverage": True}
    current["repos"][0]["inputs"] = {"coverage": False}
    delta = compute_delta(baseline, current, file_state=_analysed, file_changed=_changed)
    assert _states(delta)[CHAR_TESTS] == "not_assessed"
    assert _states(delta)[ALLOCATE] == "resolved_verified"  # health needs no coverage input
    assert delta["inputs"]["lost"] == {"lending": ["coverage"]}


def test_another_finding_precision_version_never_resolves_a_vanished_unit() -> None:
    current = _drop(_doc(), OLD_RATE)
    current["finding_precision"]["version"] = "2027-01-10"
    delta = compute_delta(_doc(), current, file_state=_analysed)
    assert _states(delta)[OLD_RATE] == "not_assessed"
    # A unit still detected under another table was judged by other rules too.
    assert set(_states(delta).values()) == {"not_assessed"}
    assert delta["inputs"]["finding_precision"] == {
        "baseline": "2026-12-16",
        "current": "2027-01-10",
    }


def test_split_file_relocates_rather_than_resolving() -> None:
    base = _doc()
    current = _drop(_doc(), ALLOCATE)
    moved = _moved_unit(base, ALLOCATE, "ru_aaaaaaaaaaaa", "src/loans/allocation.py", "allocate")
    current["units"].append(moved)
    delta = compute_delta(base, current, file_state=_analysed)
    row = next(r for r in delta["units"] if r["id"] == ALLOCATE)
    assert row["state"] == "open" and row["relocated_to"] == "ru_aaaaaaaaaaaa"
    assert delta["relocated"] == {ALLOCATE: "ru_aaaaaaaaaaaa"}
    assert delta["new_units"] == [] and delta["counts"]["relocated"] == 1

    kept, left = freeze_packages(base, current["units"], relocated=delta["relocated"])
    complexity = next(p for p in kept if p["id"] == "wp-lending-loans-complexity")
    assert complexity["units"] == ["ru_aaaaaaaaaaaa", LATE_FEE]
    assert complexity["baseline_units"] == [ALLOCATE, LATE_FEE]
    assert left == []


def test_superseded_payoff_relocates_to_its_new_symbol() -> None:
    base = _doc()
    current = _drop(_doc(), LATE_FEE)
    current["units"].append(
        _moved_unit(base, LATE_FEE, "ru_bbbbbbbbbbbb", "src/loans/fees.py", "compute_late_fee")
    )

    def payoff(_repo: str, _plan: str):
        return {"outcome": "superseded", "new_symbol": "src/loans/fees.py::compute_late_fee"}

    delta = compute_delta(base, current, file_state=_analysed, payoff=payoff)
    assert delta["relocated"] == {LATE_FEE: "ru_bbbbbbbbbbbb"}
    assert _states(delta)[LATE_FEE] == "open"


def test_ambiguous_successor_does_not_relocate() -> None:
    base = _doc()
    current = _drop(_doc(), ALLOCATE)
    for n, path in enumerate(("src/loans/a.py", "src/loans/b.py")):
        current["units"].append(_moved_unit(base, ALLOCATE, f"ru_cccccccccc0{n}", path, "allocate"))
    delta = compute_delta(base, current, file_state=_analysed, file_changed=_changed)
    assert delta["relocated"] == {}
    assert _states(delta)[ALLOCATE] == "resolved_verified"
    assert len(delta["new_units"]) == 2


def test_earned_points_and_hours_come_from_the_baseline_estimate() -> None:
    base = _doc()
    _unit(base, ALLOCATE)["effort"] = {"hours": [10.0, 15.0, 22.5], "breakdown": {}}
    _unit(base, LATE_FEE)["effort"] = {"hours": [2.0, 3.0, 4.5], "breakdown": {}}
    current = _drop(_doc(), ALLOCATE)
    # The re-run estimates differently: the burn-down still reads the baseline.
    _unit(current, LATE_FEE)["effort"] = {"hours": [99.0, 99.0, 99.0], "breakdown": {}}
    delta = compute_delta(base, current, file_state=_analysed, file_changed=_changed)
    row = next(p for p in delta["packages"] if p["id"] == "wp-lending-loans-complexity")
    assert (row["units_resolved"], row["units_total"]) == (1, 2)
    assert (row["size_points_resolved"], row["size_points_total"]) == (3, 4)  # L=3 of L+S
    assert row["hours_resolved"] == [10.0, 15.0, 22.5]
    assert row["hours_total"] == [12.0, 18.0, 27.0]
    unsized = next(p for p in delta["packages"] if p["id"] == "wp-lending-loans-tests")
    assert unsized["hours_total"] is None and unsized["hours_resolved"] is None


def test_new_units_go_to_rerun_packages_and_baseline_packages_keep_their_ids() -> None:
    base = _doc()
    current = _doc()
    fresh = _moved_unit(base, OLD_RATE, "ru_dddddddddddd", "src/loans/fees.py", "legacy_fee")
    current["units"].append(fresh)
    kept, left = freeze_packages(base, current["units"])
    assert [p["id"] for p in kept] == [p["id"] for p in base["packages"]]
    assert [u["id"] for u in left] == ["ru_dddddddddddd"]
    run = run_number(base) + 1
    assert package_id("lending", "loans", "dead-code", rerun=run) == "wp-lending-loans-dead-code-r2"

    # The next re-run counts on from the one before it.
    current["delta"] = compute_delta(base, current, file_state=_analysed)
    assert current["delta"]["run"] == 2 and run_number(current) + 1 == 3


def test_frozen_package_keeps_units_a_rerun_would_regroup() -> None:
    base = _doc()
    current = _drop(_doc(), OLD_RATE)
    _unit(current, ALLOCATE)["component"] = "scheduling"  # the re-run derives another component
    kept, left = freeze_packages(base, current["units"])
    dead = next(p for p in kept if p["id"] == "wp-lending-loans-dead-code")
    assert dead["units"] == [] and dead["baseline_units"] == [OLD_RATE]
    assert ALLOCATE in next(p for p in kept if p["id"] == "wp-lending-loans-complexity")["units"]
    assert left == []
    doc = {**current, "packages": kept, "quick_wins": [LATE_FEE]}
    assert validate(doc) == []


def test_kpis_compare_only_repos_in_both_runs() -> None:
    base = _doc()
    current = _drop(_doc(), OLD_RATE, UPGRADE)
    current["repos"] = [r for r in current["repos"] if r["alias"] != "portal"]
    current["portfolio"] = [r for r in current["portfolio"] if r["repo"] != "portal"]
    current["portfolio"][0]["health"]["avg"] = 7.6
    current["portfolio"][0]["critical_risks"]["live_secrets"] = 0
    delta = compute_delta(base, current, file_state=_analysed)
    kpis = {(k["repo"], k["kpi"]): k for k in delta["kpis"]}
    assert {repo for repo, _ in kpis} == {"lending"}
    assert kpis[("lending", "health_avg")] == {
        "repo": "lending",
        "kpi": "health_avg",
        "before": 7.2,
        "after": 7.6,
        "better": "higher",
        "comparable": True,
    }
    assert kpis[("lending", "live_secrets")]["after"] == 0
    assert kpis[("lending", "dead_lines_high_tier")]["before"] == 26
    assert kpis[("lending", "dead_lines_high_tier")]["after"] == 0
    assert kpis[("lending", "test_reach_inferred_share")]["before"] == 0.58
    assert ("lending", "test_reach_measured_pct") not in kpis


@pytest.mark.asyncio
async def test_index_readers_answer_from_graph_nodes_and_payoffs(tmp_path: Path) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import (
        GraphNode,
        RefactoringPayoff,
        RefactoringSuggestion,
    )

    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    for name in ("excluded.py", "ok.py", "bad.py"):
        (root / "src" / name).write_text("x = 1\n", encoding="utf-8")
    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(root))
        session.add_all(
            [
                GraphNode(repository_id=repo.id, node_id="src/ok.py", node_type="file"),
                GraphNode(
                    repository_id=repo.id, node_id="src/bad.py", node_type="file", has_error=True
                ),
                GraphNode(repository_id=repo.id, node_id="src/ok.py::f", node_type="function"),
                # A stale node for a file deleted since: the deletion wins.
                GraphNode(repository_id=repo.id, node_id="src/stale.py", node_type="file"),
            ]
        )
        plan = RefactoringSuggestion(
            repository_id=repo.id,
            refactoring_type="extract_method",
            file_path="src/ok.py",
            target_symbol="f",
            status="resolved",
        )
        session.add(plan)
        await session.flush()
        session.add(
            RefactoringPayoff(
                suggestion_id=plan.id,
                repository_id=repo.id,
                outcome="superseded",
                new_symbol="src/ok.py::g",
            )
        )
        plan_id = plan.id
        repo_id = repo.id

    async with get_session(factory) as session:
        ctx = SimpleNamespace(session=session, repository_id=repo_id, repo_root=root)
        state = await index_file_states({"app": ctx})
        payoff = await index_plan_payoffs({"app": ctx})

    assert state("app", "src/ok.py") == "analysed"
    assert state("app", "src/bad.py") == "parse_error"
    assert state("app", "src/excluded.py") == "not_indexed"
    assert state("app", "src/gone.py") == "missing"
    assert state("app", "src/stale.py") == "missing"
    assert state("other", "src/ok.py") == "not_indexed"
    assert payoff("app", plan_id) == {"outcome": "superseded", "new_symbol": "src/ok.py::g"}
    assert payoff("app", "nope") is None
    await engine.dispose()


def test_a_finding_gone_from_an_unchanged_file_is_not_progress() -> None:
    current = _drop(_doc(), ALLOCATE)
    unchanged = compute_delta(_doc(), current, file_state=_analysed, file_changed=lambda *_: False)
    row = next(r for r in unchanged["units"] if r["id"] == ALLOCATE)
    assert row["state"] == "unknown" and "unchanged" in row["evidence"][0]
    cannot_tell = compute_delta(_doc(), current, file_state=_analysed)
    assert _states(cannot_tell)[ALLOCATE] == "unknown"


def test_a_measure_counts_only_for_what_the_unit_is_about() -> None:
    current = _drop(_doc(), ALLOCATE)
    peer = _moved_unit(_doc(), CHAR_TESTS, "ru_000000000002", "src/loans/schedule.py", "allocate")
    peer["facts"]["coverage"] = {"pct": 80.0, "basis": "measured"}
    current["units"].append(peer)
    # Better coverage on allocate does not show its complexity was reduced.
    delta = compute_delta(_doc(), current, file_state=_analysed)
    assert _states(delta)[ALLOCATE] == "unknown"


def test_a_mark_in_the_baseline_stays_withdrawn_when_the_unit_is_gone() -> None:
    base = _doc()
    _unit(base, OLD_RATE).update(status="ack", status_reason="kept for the plugin API")
    delta = compute_delta(base, _drop(_doc(), OLD_RATE), file_state=_analysed)
    row = next(r for r in delta["units"] if r["id"] == OLD_RATE)
    assert row["state"] == "withdrawn" and row["reason"] == "kept for the plugin API"


def test_an_out_of_scope_unit_claims_no_successor() -> None:
    base, current = _doc(), _drop(_doc(), CHAR_TESTS)
    base["repos"][0]["inputs"] = {"coverage": True}
    moved = _moved_unit(base, CHAR_TESTS, "ru_eeeeeeeeeeee", "src/loans/alloc.py", "allocate")
    current["units"].append(moved)
    delta = compute_delta(base, current, file_state=_analysed)
    assert _states(delta)[CHAR_TESTS] == "not_assessed"
    assert delta["relocated"] == {} and delta["new_units"] == ["ru_eeeeeeeeeeee"]


def test_a_package_with_an_unsized_unit_reports_no_hours() -> None:
    base = _doc()
    _unit(base, ALLOCATE)["effort"] = {"hours": [10.0, 15.0, 22.5], "breakdown": {}}
    delta = compute_delta(base, _doc(), file_state=_analysed)
    row = next(p for p in delta["packages"] if p["id"] == "wp-lending-loans-complexity")
    assert row["hours_total"] is None and row["hours_resolved"] is None


def test_changed_since_baseline_reads_git(tmp_path: Path) -> None:
    import subprocess

    from repowise.core.report.remediation.delta import changed_since_baseline

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=tmp_path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init", "-q")
    (tmp_path / "a.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("b = 1\n", encoding="utf-8")
    git("add", "a.py", "b.py")
    git("commit", "-q", "-m", "one")
    first = git("rev-parse", "HEAD")
    (tmp_path / "a.py").write_text("a = 2\n", encoding="utf-8")
    git("commit", "-q", "-am", "two")

    ctx = SimpleNamespace(repo_root=tmp_path, head_commit=git("rev-parse", "HEAD"))
    base = {"repos": [{"alias": "app", "head_commit": first}]}
    changed = changed_since_baseline({"app": ctx}, base)
    assert changed("app", "a.py") is True and changed("app", "b.py") is False
    lost = changed_since_baseline(
        {"app": ctx}, {"repos": [{"alias": "app", "head_commit": "f" * 40}]}
    )
    assert lost("app", "a.py") is None


def test_an_input_the_rerun_says_it_lacks_is_lost_without_a_baseline_record() -> None:
    current = _drop(_doc(), CHAR_TESTS)
    current["repos"][0]["inputs"] = {"coverage": False}
    delta = compute_delta(_doc(), current, file_state=_analysed, file_changed=_changed)
    assert _states(delta)[CHAR_TESTS] == "not_assessed"


def test_a_same_name_unit_in_the_same_file_is_not_a_move() -> None:
    base = _doc()
    current = _drop(_doc(), ALLOCATE)
    current["units"].append(
        _moved_unit(base, ALLOCATE, "ru_ffffffffffff", "src/loans/schedule.py", "allocate")
    )
    delta = compute_delta(base, current, file_state=_analysed, file_changed=_changed)
    assert delta["relocated"] == {} and delta["new_units"] == ["ru_ffffffffffff"]


def test_a_payoff_new_symbol_pins_its_file() -> None:
    base = _doc()
    current = _drop(_doc(), LATE_FEE)
    for uid, path in (("ru_111111111111", "src/loans/fees.py"), ("ru_222222222222", "src/x.py")):
        current["units"].append(_moved_unit(base, LATE_FEE, uid, path, "compute_late_fee"))

    def payoff(_repo: str, _plan: str):
        return {"outcome": "target_changed", "new_symbol": "src/loans/fees.py::compute_late_fee"}

    delta = compute_delta(base, current, file_state=_analysed, payoff=payoff)
    assert delta["relocated"] == {LATE_FEE: "ru_111111111111"}


def test_a_mark_on_the_moved_unit_withdraws_the_baseline_unit() -> None:
    base = _doc()
    current = _drop(_doc(), ALLOCATE)
    moved = _moved_unit(base, ALLOCATE, "ru_aaaaaaaaaaaa", "src/loans/allocation.py", "allocate")
    moved.update(status="false_positive", status_reason="generated code")
    current["units"].append(moved)
    row = compute_delta(base, current, file_state=_analysed)["units"][1]
    assert row == {
        "id": ALLOCATE,
        "state": "withdrawn",
        "reason": "generated code",
        "evidence": ["marked false_positive"],
        "relocated_to": "ru_aaaaaaaaaaaa",
    }


def test_frozen_unit_lists_carry_over_from_a_rerun_baseline() -> None:
    base = _doc()
    run2 = _drop(_doc(), OLD_RATE)
    run2["packages"], _ = freeze_packages(base, run2["units"])
    run3_units = _drop(_doc(), OLD_RATE)["units"]
    kept, _ = freeze_packages(run2, run3_units)
    dead = next(p for p in kept if p["id"] == "wp-lending-loans-dead-code")
    assert dead["baseline_units"] == [OLD_RATE] and dead["units"] == []


_FRESH = {"file_state": _analysed, "file_changed": _changed}


def _applied(_repo: str, _plan: str) -> dict:
    return {"outcome": "applied"}


def _rerun(base: dict, current: dict) -> dict:
    delta = compute_delta(base, current, payoff=_applied, **_FRESH)
    current["packages"], _ = freeze_packages(base, current["units"], relocated=delta["relocated"])
    current["delta"] = compute_delta(base, current, payoff=_applied, **_FRESH)
    return next(p for p in current["delta"]["packages"] if p["id"] == "wp-lending-loans-complexity")


def test_a_second_rerun_keeps_units_resolved_in_the_first() -> None:
    run2, run3, back = _drop(_doc(), ALLOCATE), _drop(_doc(), ALLOCATE, LATE_FEE), _doc()
    first = _rerun(_doc(), run2)
    assert (first["units_resolved"], first["units_total"]) == (1, 2)
    # LATE_FEE is sized anew in the first re-run: the baseline size still counts.
    _unit(run2, LATE_FEE)["size"]["bucket"] = "XL"
    second = _rerun(run2, run3)
    assert (second["units_resolved"], second["units_total"]) == (2, 2)
    assert (second["size_points_resolved"], second["size_points_total"]) == (4, 4)
    # A unit that comes back is not resolved any more.
    assert _rerun(run2, back)["resolved_units"] == []


def test_a_relocated_unit_resolved_later_counts_once() -> None:
    run2 = _drop(_doc(), ALLOCATE)
    run2["units"].append(
        _moved_unit(_doc(), ALLOCATE, "ru_aaaaaaaaaaaa", "src/loans/allocation.py", "allocate")
    )
    assert _rerun(_doc(), run2)["resolved_units"] == []
    row = _rerun(run2, _drop(_doc(), ALLOCATE))
    assert row["resolved_units"] == [ALLOCATE] and row["units_total"] == 2


def test_malformed_estimates_and_locations_do_not_crash() -> None:
    base = _doc()
    _unit(base, ALLOCATE)["effort"] = {"hours": [1.0, None, 3.0], "breakdown": {}}
    _unit(base, LATE_FEE)["effort"] = {"hours": [1.0, 2.0], "breakdown": {}}
    _unit(base, SECRET)["locations"] = [None]
    delta = compute_delta(base, _drop(_doc(), SECRET, ALLOCATE), file_state=_analysed)
    row = next(p for p in delta["packages"] if p["id"] == "wp-lending-loans-complexity")
    assert row["hours_total"] is None
    assert _states(delta)[SECRET] == "unknown"


def test_dead_lines_kpi_is_not_comparable_when_its_units_were_not_assessed() -> None:
    current = _drop(_doc(), OLD_RATE)
    files = {"src/loans/rates.py": "parse_error"}
    delta = compute_delta(_doc(), current, file_state=lambda _r, p: files.get(p, "analysed"))
    dead = next(
        k for k in delta["kpis"] if k["kpi"] == "dead_lines_high_tier" and k["repo"] == "lending"
    )
    assert (dead["before"], dead["after"], dead["comparable"]) == (26, 0, False)
    health = next(k for k in delta["kpis"] if k["kpi"] == "health_avg" and k["repo"] == "lending")
    assert health["comparable"] is True


def test_a_unit_has_one_owner_and_returns_to_the_package_it_moved_in() -> None:
    from repowise.core.report.remediation.delta import freeze_packages

    def unit(uid: str) -> dict:
        return {"id": uid, "size": {"bucket": "S"}, "effort": None}

    base = {
        "units": [unit("a"), unit("c")],
        "packages": [{"id": "A", "units": ["a"]}, {"id": "C", "units": ["c"]}],
    }
    # "a" closes, comes back, and "c" is read as having moved onto it: A keeps it.
    first, _ = freeze_packages(base, [unit("c")])
    second, fresh = freeze_packages(
        {"units": [unit("c")], "packages": first}, [unit("a")], relocated={"c": "a"}
    )
    assert [p["units"] for p in second] == [["a"], []] and fresh == []

    # "c" moves to "d", "d" goes away, then "d" returns to the same package.
    moved, _ = freeze_packages(base, [unit("d")], relocated={"c": "d"})
    gone, _ = freeze_packages({"units": [unit("d")], "packages": moved}, [])
    back, fresh = freeze_packages({"units": [], "packages": gone}, [unit("d")])
    assert [p["units"] for p in back] == [[], ["d"]] and fresh == []


def test_a_deleted_file_still_imported_is_open_not_removed() -> None:
    baseline, current = _doc(), _drop(_doc(), OLD_RATE)
    users = {"src/loans/rates.py": ["src/loans/schedule.py"]}
    delta = compute_delta(
        baseline,
        current,
        file_state=lambda _r, p: "missing" if p == "src/loans/rates.py" else "analysed",
        referenced=lambda _r, p: users.get(p, []),
    )
    row = next(r for r in delta["units"] if r["id"] == OLD_RATE)
    assert row["state"] == "open"
    assert row["evidence"] == [
        "src/loans/rates.py was deleted, still referenced from src/loans/schedule.py"
    ]
    assert row["still_referenced_from"] == ["src/loans/schedule.py"]
    users.clear()
    delta = compute_delta(
        baseline,
        current,
        file_state=lambda _r, p: "missing" if p == "src/loans/rates.py" else "analysed",
        referenced=lambda _r, p: users.get(p, []),
    )
    assert _states(delta)[OLD_RATE] == "resolved_removed"


async def test_index_references_match_an_unresolved_import_to_the_deleted_module(
    tmp_path: Path,
) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.database import get_session
    from repowise.core.persistence.models import GraphEdge
    from repowise.core.report.remediation.delta import index_references

    engine = create_engine(f"sqlite+aiosqlite:///{(tmp_path / 'wiki.db').as_posix()}")
    await init_db(engine)
    factory = create_session_factory(engine)
    main = "src/main/java/dev/jbang/Main.java"
    async with get_session(factory) as session:
        repo = await upsert_repository(session, name="repo", local_path=str(tmp_path))
        repo_id = repo.id
        session.add_all(
            GraphEdge(repository_id=repo_id, source_node_id=src, target_node_id=dst, edge_type=kind)
            for src, dst, kind in (
                (main, "external:dev.jbang.catalog.Alias", "imports"),
                (main, "external:os", "imports"),
                ("src/x.py", "external:dev.jbang.catalog.Alias", "co_changes"),
            )
        )

    async with get_session(factory) as session:
        ctx = SimpleNamespace(session=session, repository_id=repo_id, repo_root=tmp_path)
        referenced = await index_references({"app": ctx})

    assert referenced("app", "src/main/java/dev/jbang/catalog/Alias.java") == [main]
    assert referenced("app", "src/main/java/dev/jbang/cli/Alias.java") == []
    assert referenced("app", "lib/os.py") == []  # a one-segment name is too loose to match
    assert referenced("other", "src/main/java/dev/jbang/catalog/Alias.java") == []
    await engine.dispose()


def test_kpi_moves_print_on_each_metrics_own_scale() -> None:
    from repowise.core.report.remediation.render import render_markdown

    baseline, current = _doc(), _doc()
    lending = current["portfolio"][0]
    lending["at_risk_share"] = 0.2619
    lending["health"]["hotspot"] = 5.25
    lending["critical_risks"]["reached_advisories"] = None
    current["delta"] = compute_delta(baseline, current, file_state=_analysed)
    text = render_markdown(current)
    before = baseline["portfolio"][0]
    assert f"| lending | code at risk | {before['at_risk_share'] * 100:.0f}% | 26% |" in text
    assert "| lending | hotspot health |" in text and "| 5.2 of 10 |" in text
    moves = text.split("**Since baseline**")[1].split("**Roadmap**")[0]
    assert "0.2619" not in moves and "n/a" not in moves
    assert "Not checked in one of the two runs, so not compared: lending reached advisories." in (
        text
    )
