"""Fix first's precision levers over plain rows (SPEC_W7 F1-F8 and the lift).

Each lever narrows what may be an item or moves its value; none touches a
score. Each test builds the smallest rows that show the lever firing and the
nearest case where it must not.
"""

from __future__ import annotations

import re

import pytest

from repowise.core.analysis.health.fix_first import build_fix_first, text
from repowise.core.analysis.health.fix_first.model import FixTarget
from repowise.core.analysis.health.worth import SIZE_MARKERS
from tests.unit.health.fix_first_rows import FINDINGS, METRICS

_COMPLEX = FINDINGS[1]  # run in src/core.py: CCN 14, 50 lines, nests 4 deep


def _finding(path: str = "src/core.py", **details) -> dict:
    return {
        **_COMPLEX,
        "file_path": path,
        "public_id": f"finding_{path}",
        "details": {"ccn": 14, "nloc": 50, "max_nesting": 4, "deepest_block": {"start": 20, "end": 30},
                    **details},
    }


def _metric(path: str = "src/core.py", **over) -> dict:
    return {**METRICS[0], "file_path": path, **over}


def _queue(findings, metrics=None, **over):
    return build_fix_first(
        metrics=metrics if metrics is not None else [_metric(f["file_path"]) for f in findings],
        findings=findings,
        **over,
    )


# --- F1: code that does not ship -------------------------------------------------


def test_stored_origin_excludes_vendored_docs_generated_and_tooling() -> None:
    origins = ("vendored", "docs_example", "generated", "tooling")
    findings = [_finding(f"src/{o}.py") for o in origins]
    metrics = [_metric(f"src/{o}.py", code_origin=o) for o in origins]
    queue = _queue(findings, metrics)
    assert queue.items == ()
    assert {o: queue.totals.excluded[o] for o in origins} == dict.fromkeys(origins, 1)


def test_production_origin_and_an_unrecorded_one_stay_eligible() -> None:
    findings = [_finding("src/a.py"), _finding("src/b.py")]
    metrics = [_metric("src/a.py", code_origin="production"), _metric("src/b.py")]
    assert len(_queue(findings, metrics).items) == 2


def test_test_origin_is_kept_under_scope_all() -> None:
    findings = [_finding("src/check.py")]
    metrics = [_metric("src/check.py", code_origin="test")]
    assert _queue(findings, metrics).totals.excluded["test"] == 1
    assert len(_queue(findings, metrics, scope="all").items) == 1


def test_a_vendored_directory_counts_as_vendored() -> None:
    queue = _queue([_finding("lib/vendor/x.py")])
    assert queue.totals.excluded["vendored"] == 1


def test_a_build_file_counts_as_tooling_by_stored_origin_or_by_path() -> None:
    stored = _queue([_finding("src/a.py")], [_metric("src/a.py", code_origin="build")])
    assert stored.items == () and stored.totals.excluded["tooling"] == 1
    # An index stored before build files were classed says production; the
    # path still decides.
    path = "ktor-server/build.gradle.kts"
    old = _queue([_finding(path)], [_metric(path, code_origin="production")])
    assert old.items == () and old.totals.excluded["tooling"] == 1
    assert len(_queue([_finding("src/build_info.py")]).items) == 1


def test_a_deprecated_function_is_no_item() -> None:
    queue = _queue([_finding(deprecated=True)])
    assert queue.items == () and queue.totals.excluded["deprecated"] == 1
    assert len(_queue([_finding()]).items) == 1


# --- F2: one long dispatch on one value -------------------------------------------


def _helper(path: str = "src/core.py", start: int = 25, end: int = 40) -> dict:
    """A verified duplicate: an Extract Helper plan stored at another file."""
    return {"public_id": f"refac3_h{start}", "refactoring_type": "extract_helper",
            "file_path": "src/other.py", "target_symbol": "other",
            "plan": {"occurrences": [
                {"file": "src/other.py", "line_start": 5, "line_end": 20},
                {"file": path, "line_start": start, "line_end": end}]}}


def _dry(path: str = "src/core.py", start: int = 25, end: int = 40) -> dict:
    return {"file_path": path, "biomarker_type": "dry_violation", "severity": "medium",
            "line_start": start, "line_end": end, "health_impact": 0.4,
            "public_id": f"finding_dry_{start}", "dimension": "maintainability",
            "details": {"clone_pair_count": 1}}


def test_a_dispatch_function_is_no_candidate() -> None:
    queue = _queue([_finding(dispatch_share=0.8)])
    assert queue.items == () and queue.totals.excluded["inherent_dispatch"] == 1


def test_a_lower_dispatch_share_stays() -> None:
    assert len(_queue([_finding(dispatch_share=0.5)]).items) == 1


def test_a_duplicate_inside_the_dispatch_function_keeps_it() -> None:
    queue = _queue([_finding(dispatch_share=0.8)], plans=[_helper()])
    assert [i.target.symbol for i in queue.items] == ["run"]
    # A duplicate elsewhere in the file does not.
    away = _queue([_finding(dispatch_share=0.8)], plans=[_helper(start=200, end=220)])
    assert away.items == () and away.totals.excluded["inherent_dispatch"] == 1


def test_an_unverified_clone_finding_rescues_nothing() -> None:
    """``dry_violation`` also pairs import blocks and data literals."""
    queue = _queue([_finding(dispatch_share=0.8), _dry()])
    assert queue.items == () and queue.totals.excluded["inherent_dispatch"] == 1


def test_the_files_other_findings_still_compete() -> None:
    handler = {**_COMPLEX, "biomarker_type": "complex_conditional", "function_name": "load",
               "public_id": "finding_eh", "line_start": 70, "line_end": 70,
               "health_impact": 0.5, "details": {}}
    queue = _queue([_finding(dispatch_share=0.9), handler])
    assert [i.target.symbol for i in queue.items] == ["load"]
    assert queue.totals.excluded["inherent_dispatch"] == 0


def test_a_dispatch_function_plan_is_no_candidate() -> None:
    from tests.unit.health.fix_first_rows import PLANS, REFACTORING

    queue = build_fix_first(
        metrics=[_metric()], findings=[_finding(dispatch_share=0.7)],
        refactoring=REFACTORING[:1], plans=PLANS,
    )
    # The plan and then the finding it leaves behind: both on the dispatch.
    assert queue.items == () and queue.totals.excluded["inherent_dispatch"] == 2


# --- F3: small functions --------------------------------------------------------


def test_a_small_simple_function_is_no_candidate() -> None:
    queue = _queue([_finding(ccn=12, nloc=22)])
    assert queue.items == () and queue.totals.excluded["small_function"] == 1


def test_either_floor_keeps_a_function() -> None:
    assert len(_queue([_finding(ccn=12, nloc=30)]).items) == 1
    assert len(_queue([_finding(ccn=15, nloc=12)]).items) == 1


def test_a_finding_with_no_line_count_is_measured_by_its_span() -> None:
    short = {**_finding(ccn=6), "line_start": 10, "line_end": 25}
    del short["details"]["nloc"]
    assert _queue([short]).totals.excluded["small_function"] == 1
    long = {**short, "line_end": 70}
    assert len(_queue([long]).items) == 1


def test_a_small_function_outside_the_size_markers_is_judged_by_its_own_rule() -> None:
    condition = {**_finding(ccn=6, nloc=10), "biomarker_type": "complex_conditional"}
    assert _queue([condition]).totals.excluded["small_function"] == 0


# --- F4: every item names a concrete edit ----------------------------------------


def _extraction(start: int = 22, end: int = 34, ccn_removed: int = 3) -> dict:
    return {"public_id": f"refac2_x{start}", "refactoring_type": "extract_method",
            "file_path": "src/core.py", "target_symbol": "run",
            "evidence": {"slice_nloc": end - start, "ccn_removed": ccn_removed},
            "plan": {"span": {"start": start, "end": end}, "params": ["rows"],
                     "suggested_name": "total_rows"}}


def test_a_size_finding_starts_at_the_best_stored_extraction() -> None:
    plans = [_extraction(22, 34, 3), _extraction(40, 44, 1)]
    item = _queue([_finding()], plans=plans).items[0]
    assert item.action.steps[0].text == "Extract lines 22-34 of run into total_rows(rows)"
    assert item.action.steps[0].line == 22


def test_without_a_plan_a_size_finding_shows_its_place_and_no_step() -> None:
    queue = _queue([_finding()])
    item = queue.items[0]
    assert item is not None and queue.totals.excluded["no_concrete_step"] == 0
    assert item.action.steps == () and item.action.steps_total == 0
    assert item.target.file_path == "src/core.py"
    assert any(f.label == "size" and "CCN 14" in f.value for f in item.facts)
    assert "first_step" not in item.compact()


def test_a_plan_that_removes_too_little_is_no_step() -> None:
    # CCN 60: the bar is min(10% of 60, 5) = 5 decisions.
    finding = _finding(ccn=60, nloc=200)
    for removed, shown in ((4, False), (5, True)):
        item = _queue([finding], plans=[_extraction(22, 34, removed)]).items[0]
        assert bool(item.action.steps) is shown
        assert bool(item.source.plan_ids) is shown


def test_a_small_function_needs_a_tenth_of_its_ccn() -> None:
    # CCN 14: the bar is 1.4 decisions, under the 5-decision floor.
    assert _queue([_finding()], plans=[_extraction(22, 34, 1)]).items[0].action.steps == ()
    assert _queue([_finding()], plans=[_extraction(22, 34, 2)]).items[0].action.steps


def test_a_weak_plan_does_not_lead_the_item() -> None:
    item = _queue([_finding(ccn=60, nloc=200)], plans=[_extraction(22, 34, 4)]).items[0]
    assert item.source.plan_ids == ()
    assert item.next_call.arguments == {"targets": ["src/core.py"], "include": ["biomarkers"]}


def test_a_plan_away_from_the_deepest_block_can_be_the_step() -> None:
    assert _queue([_finding()], plans=[_extraction(40, 48, 6)]).items[0].action.steps[0].line == 40


def test_a_plan_on_a_same_named_function_elsewhere_is_not_the_step() -> None:
    # run spans lines 10-60; a plan at 70-80 lifts from another `run`.
    item = _queue([_finding()], plans=[_extraction(70, 80, 6)]).items[0]
    assert item.action.steps == () and item.source.plan_ids == ()


def test_the_step_is_the_best_plan_that_passes() -> None:
    plans = [_extraction(40, 48, 1), _extraction(22, 34, 3)]
    step = _queue([_finding()], plans=plans).items[0].action.steps[0]
    assert (step.line, step.text) == (22, "Extract lines 22-34 of run into total_rows(rows)")


def test_a_staged_plan_is_judged_on_the_whole_split() -> None:
    # ccn_removed of a staged plan is every stage's; CCN 60 needs 5.
    staged = _extraction(40, 48, 5)
    staged["plan"]["stages"] = [{"span": {"start": 40, "end": 48}},
                                {"span": {"start": 18, "end": 25}}]
    assert _queue([_finding(ccn=60, nloc=200)], plans=[staged]).items[0].action.steps


def test_a_weak_plan_still_makes_a_finding_a_candidate() -> None:
    bare = _finding()
    bare["details"] = {k: v for k, v in bare["details"].items() if k != "deepest_block"}
    weak = _queue([bare], plans=[_extraction(40, 48, 1)])
    assert weak.items[0].action.steps == () and weak.totals.excluded["no_concrete_step"] == 0


def test_a_size_finding_with_no_concrete_step_is_no_candidate() -> None:
    bare = _finding()
    bare["details"] = {k: v for k, v in bare["details"].items() if k != "deepest_block"}
    queue = _queue([bare])
    assert queue.items == () and queue.totals.excluded["no_concrete_step"] == 1


def test_a_class_finding_without_a_plan_is_no_candidate() -> None:
    god = {**_finding(), "biomarker_type": "god_class", "function_name": "Store"}
    assert _queue([god]).totals.excluded["no_concrete_step"] == 1


def test_a_line_finding_names_its_line() -> None:
    handler = {**_finding(), "biomarker_type": "complex_conditional", "line_start": 77}
    step = _queue([handler]).items[0].action.steps[0]
    assert (step.line, step.file_path) == (77, "src/core.py")


def _opportunity(kind: str, plan: dict | None) -> tuple[dict, list[dict]]:
    from tests.unit.health.fix_first_rows import REFACTORING

    row = {**REFACTORING[0], "lead_refactoring_type": kind, "lead_biomarker": None,
           "details": {**REFACTORING[0]["details"], "steps": [
               {**REFACTORING[0]["details"]["steps"][0], "refactoring_type": kind,
                "plan_id": "refac2_k", "target_symbol": "Store.save"}]}}
    plans = [{"public_id": "refac2_k", "refactoring_type": kind, "plan": plan}] if plan else []
    return row, plans


def _refactor_queue(kind: str, plan: dict | None):
    row, plans = _opportunity(kind, plan)
    return build_fix_first(metrics=[_metric()], refactoring=[row], plans=plans)


def _step_text(kind: str, plan: dict) -> str:
    """A step's text as an opportunity lists it, led by any step."""
    from repowise.core.analysis.health.fix_first.build import _refactor_step

    row, _plans = _opportunity(kind, plan)
    return _refactor_step(1, row["details"]["steps"][0], {"plan": plan}).text


def test_a_move_step_names_its_destination() -> None:
    assert _step_text("move_method", {"to_class": "Ledger"}) == "Move Store.save to Ledger"


def test_break_cycle_needs_the_import_line() -> None:
    edges = [{"from": "src/a.py", "to": "src/b.py"}]
    assert _refactor_queue("break_cycle", {"cut_edges": edges}).totals.excluded[
        "no_concrete_step"] == 1
    lined = _refactor_queue("break_cycle", {"cut_edges": [{**edges[0], "line": 7}]})
    assert lined.lead.action.steps[0].text == "Cut the import of b.py in a.py (line 7)"


def test_a_cycle_inside_one_folder_is_never_a_cut_to_make() -> None:
    edges = [{"from": "src/a.py", "to": "src/b.py", "line": 7}]
    plan = {"cut_edges": edges, "inside_folder": True}
    assert _refactor_queue("break_cycle", plan).totals.excluded["no_concrete_step"] == 1
    text = _step_text("break_cycle", plan)
    assert text.startswith("Optional:") and "inside one folder" in text
    assert "Cut the import" not in text


def test_split_file_needs_named_groups() -> None:
    unnamed = {"groups": [{"symbols": ["a", "b"]}]}
    assert _refactor_queue("split_file", unnamed).totals.excluded["no_concrete_step"] == 1
    named = {"groups": [{"name": "io", "symbols": ["read"]}, {"name": "ui", "symbols": ["draw"]}]}
    assert _refactor_queue("split_file", named).items[0].action.steps[0].text == (
        "Split core.py into io, ui"
    )


def test_an_extract_method_step_without_a_span_is_no_candidate() -> None:
    assert _refactor_queue("extract_method", {"params": []}).totals.excluded[
        "no_concrete_step"] == 1


# --- F7: string building in a bounded loop -------------------------------------


def _concat(**facets) -> dict:
    from tests.unit.health.fix_first_rows import _perf

    row = _perf("perf3_concat", "", biomarker_type="string_concat_in_loop", boundary_kind=None,
                fix_strategy="buffer_string_accumulation")
    row["details"] = {**row["details"], "facets": {**row["details"]["facets"], **facets}}
    return row


def _perf_queue(*rows):
    return build_fix_first(metrics=[_metric("src/repo.py")], performance=list(rows))


def test_string_concat_needs_a_loop_that_grows() -> None:
    assert len(_perf_queue(_concat()).items) == 1
    for magnitude, reason in (("bounded", "unconfirmed_cost"), ("unknown", "unmeasured_cost")):
        queue = _perf_queue(_concat(loop_magnitude=magnitude))
        assert queue.items == () and queue.totals.excluded[reason] == 1


# --- F8: only a cause we are sure of is an item --------------------------------------

_GROWS = {"loop_magnitude": "grows_with_data", "growth_source": "loop"}


def _row(role: str, facets: dict) -> dict:
    from tests.unit.health.fix_first_rows import _perf

    row = _perf("perf3_v", "src/db.py::fetch", execution_role=role)
    row["details"] = {**row["details"], "facets": facets}
    return row


def _value(role: str = "unknown", **facets) -> str:
    item = _perf_queue(_row(role, facets)).items[0]
    return next(f.value for f in item.why_ranked if f.factor in ("value", "value within later"))


def _excluded(role: str = "unknown", **facets) -> dict:
    queue = _perf_queue(_row(role, facets))
    assert queue.items == ()
    return {k: n for k, n in queue.totals.excluded.items() if n}


def test_an_unmeasured_loop_is_never_an_item() -> None:
    for role in ("request", "unknown"):
        for reach in ("entry_reachable", "unknown"):
            assert _excluded(role, loop_magnitude="unknown", exposure=reach) == {
                "unmeasured_cost": 1
            }


def test_growth_only_a_registry_or_a_migration_shows_is_never_an_item() -> None:
    for source in ("registry", "cold_path", None):
        facets = {**_GROWS, "growth_source": source, "exposure": "entry_reachable"}
        assert _excluded("request", **facets) == {"unconfirmed_cost": 1}


def test_only_a_loop_known_to_grow_leads() -> None:
    assert _perf_queue(_row("request", _GROWS)).items[0].tier != "later"


# --- lift: a duplicate inside the function ---------------------------------------


def _ranked(item, factor: str) -> str:
    return next(f.value for f in item.why_ranked if f.factor == factor)


def test_a_duplicate_inside_lifts_a_complexity_unit_one_step() -> None:
    plain = _queue([_finding()]).items[0]
    lifted = _queue([_finding()], plans=[_helper()]).items[0]
    # CCN 14 is near the bar, so both are later; the lift still orders them.
    value = "value within later"
    assert int(_ranked(lifted, value)) == int(_ranked(plain, value)) + 1
    assert _ranked(lifted, "duplicate inside") == "yes"
    assert text.CLONED in lifted.why and text.CLONED not in plain.why


def test_a_duplicate_elsewhere_in_the_file_does_not_lift() -> None:
    item = _queue([_finding()], plans=[_helper(start=200, end=220)]).items[0]
    assert _ranked(item, "duplicate inside") == "no"


def test_an_unverified_clone_finding_does_not_lift() -> None:
    item = _queue([_finding(), _dry()]).items[0]
    assert _ranked(item, "duplicate inside") == "no"


def test_a_duplicate_does_not_lift_a_line_finding() -> None:
    handler = {**_finding(), "biomarker_type": "complex_conditional", "line_start": 30}
    item = _queue([handler], plans=[_helper()]).items[0]
    assert _ranked(item, "duplicate inside") == "no"


# --- may_lead: a cause that has not cleared the bar never leads ----------------


def _lazy(may_lead: bool) -> dict:
    from tests.unit.health.fix_first_rows import _perf

    row = _perf("perf3_lazy", "src/db.py::fetch", biomarker_type="lazy_load_in_loop")
    row["details"] = {**row["details"], "may_lead": may_lead}
    return row


def test_a_cause_that_may_not_lead_is_listed_second() -> None:
    small = _finding("src/core.py", ccn=16, nloc=40)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[small],
        performance=[_lazy(False)],
    )
    assert [i.kind for i in queue.items] == ["finding", "perf_fix"]
    assert next(f.value for f in queue.items[1].why_ranked if f.factor == "value") == "4"


def test_a_cause_that_may_lead_still_leads() -> None:
    small = _finding("src/core.py", ccn=16, nloc=40)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[small],
        performance=[_lazy(True)],
    )
    assert [i.kind for i in queue.items] == ["perf_fix", "finding"]


def test_a_lone_cause_that_may_not_lead_is_still_shown() -> None:
    queue = build_fix_first(metrics=[_metric("src/repo.py")], performance=[_lazy(False)])
    assert [i.kind for i in queue.items] == ["perf_fix"]


# --- wording: why, context, labels ----------------------------------------------


def test_why_says_why_it_matters_not_the_titles_size() -> None:
    huge = _finding(ccn=249, nloc=1280, max_nesting=7)
    item = _queue([huge]).items[0]
    assert item.title == "Break up run (CCN 249, 1,280 lines)"
    assert "249" not in item.why and "1,280" not in item.why and "CCN" not in item.why
    assert item.why == (
        "run has many paths; easier to read and change once split; "
        "its file is used by 9 files, changed 12 times in 90 days."
    )


def test_break_up_why_says_what_the_split_buys_not_defects() -> None:
    """A split is a readability and change-cost claim: every phrase a Break up
    why can carry says what improves and names no defect."""
    defect = re.compile(r"bug|defect|fail|error|risk", re.IGNORECASE)
    phrases = [text.PROBLEM[m] for m in sorted(SIZE_MARKERS)] + [text.PROBLEM["god_class"]]
    for phrase in [*phrases, text.CLONED]:
        assert not defect.search(phrase), phrase
    assert all(phrase.endswith(text.SPLIT_GAIN) for phrase in phrases)
    item = _queue([_finding(ccn=249, nloc=1280, max_nesting=7)]).items[0]
    assert item.title.startswith("Break up run")
    assert not defect.search(f"{item.title} {item.why}")


def test_why_names_coverage_when_a_report_measured_it() -> None:
    covered = _queue([_finding()], [_metric(line_coverage_pct=41.6)]).items[0]
    assert covered.why.endswith("tests run 42% of its lines.")
    bare = _queue([_finding()], [_metric(line_coverage_pct=0.0)]).items[0]
    assert bare.why.endswith("no test runs it.")
    assert "test" not in _queue([_finding()]).items[0].why


def test_context_is_short_plain_sentences() -> None:
    scatter = {"file_path": "src/core.py", "biomarker_type": "co_change_scatter",
               "severity": "high", "health_impact": 2.0, "public_id": "finding_s",
               "dimension": "defect", "reason": "co-changes with 35 distinct files (top 3.7%)",
               "details": {"scatter": 35, "co_change_scatter_pct": 96.3}}
    hotspot = {**scatter, "biomarker_type": "function_hotspot", "function_name": "run",
               "health_impact": 1.0, "public_id": "finding_fh",
               "reason": "run has been modified across 3 commits (repo p80=2)",
               "details": {"modification_count": 3, "repo_p80": 2, "ccn": 14}}
    item = _queue([_finding(), scatter, hotspot], [_metric(contributor_count=3)]).items[0]
    assert [(c.label, c.value) for c in item.context] == [
        ("recent changes", "changed 12 times in 90 days; 3 people have worked on it"),
        ("ripple", "it changes together with 35 other files"),
        ("keeps changing", "run changed in at least 3 commits"),
    ]
    for c in item.context:
        assert "%" not in c.value and "p80" not in c.value and "top " not in c.value


def test_no_text_field_carries_a_marker_id() -> None:
    from repowise.core.analysis.health.scoring import _BIOMARKER_CATEGORY

    queue = _queue([_finding(), {**_finding("src/b.py"), "biomarker_type": "error_handling",
                                 "line_start": 9}])
    for item in queue.items:
        texts = [item.title, item.why, item.gain.text, item.action.summary,
                 *(s.text for s in item.action.steps), *(f.value for f in item.facts),
                 *(c.value for c in item.context), *(r.value for r in item.why_ranked)]
        for value in texts:
            assert not any(m in value for m in _BIOMARKER_CATEGORY if "_" in m), value
    assert ("finding", "Complex method") in [(f.label, f.value) for f in queue.items[0].facts]


def test_a_module_scope_cause_reads_module_scope_of_its_file() -> None:
    from tests.unit.health.fix_first_rows import _perf

    row = _perf("perf3_mod", "src/db.py::fetch", intervention_symbol="src/repo.py::__module__")
    row["details"]["plan"]["steps"][0]["symbol"] = "src/repo.py::__module__"
    item = _perf_queue(row).items[0]
    assert item.title == "Batch the database calls loops make in module scope of repo.py"
    assert "__module__" not in item.why and "__module__" not in item.action.steps[0].text
    assert item.target.symbol is None


# --- the strongest performance fixes share the top value band ---------------------


def test_a_production_reachable_growing_db_loop_is_in_the_top_band() -> None:
    from repowise.core.analysis.health.queue.value import VALUE_MAX

    # Request or message, then a scheduled job, then no role evidence but a
    # reaching entry point; a cold role is never an item.
    assert _value("request", **_GROWS) == _value("event_consumer", **_GROWS) == str(VALUE_MAX)
    assert _value("scheduled_job", **_GROWS) == "3"
    assert _value("unknown", **_GROWS, exposure="entry_reachable") == "2"
    assert _excluded("cli", **_GROWS) == {"cold_role": 1}


def test_it_outranks_a_large_function_that_needs_judgment_on_score() -> None:
    from tests.unit.health.fix_first_rows import _perf

    huge = _finding(ccn=249, nloc=1280, max_nesting=7)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[huge],
        performance=[_perf("perf3_top", "src/db.py::fetch")],
    )
    # Both sit in the top band; the perf fix is listed beside the large function.
    assert {i.kind for i in queue.items[:2]} == {"finding", "perf_fix"}


def test_with_no_role_and_no_reach_it_is_no_item() -> None:
    assert _excluded(**_GROWS, exposure="not_entry_reachable") == {"unconfirmed_cost": 1}


# --- titles and steps name what they mean -----------------------------------------


def test_an_extract_class_step_names_the_members_it_moves() -> None:
    plan = {"groups": [{"methods": ["load", "save", "flush"], "fields": ["db"]},
                       {"methods": ["render"], "fields": ["tpl"]}]}
    assert _step_text("extract_class", plan) == "Move render out of Store.save into a new class"


def test_only_a_size_finding_is_titled_break_up() -> None:
    wide = {**_finding(ccn=12, nloc=40, max_nesting=8), "biomarker_type": "complex_conditional"}
    item = _queue([wide]).items[0]
    assert item.title == "Simplify the condition in run"


# --- kinds the baseline raters found not worth doing -------------------------------


def test_extract_class_and_move_method_plans_wait_for_their_audit() -> None:
    plan = {"groups": [{"methods": ["load", "save"], "fields": ["db"]}]}
    split = _refactor_queue("extract_class", plan)
    assert split.items == () and split.totals.excluded["kind_unaudited"] == 1
    moved = _refactor_queue("move_method", {"to_class": "Ledger"})
    assert moved.items == () and moved.totals.excluded["kind_unaudited"] == 1
    assert moved.totals.excluded["low_value_kind"] == 0


def test_large_method_findings_are_low_value() -> None:
    queue = _queue([{**_finding(), "biomarker_type": "large_method"}])
    assert queue.items == () and queue.totals.excluded["low_value_kind"] == 1


@pytest.mark.parametrize("marker", ["low_cohesion", "error_handling", "dry_violation"])
def test_an_advisory_finding_is_no_fix_first_item(marker) -> None:
    """It costs the file nothing, so there is nothing to rank or count."""
    queue = _queue([{**_finding(), "biomarker_type": marker, "dimension": "advisory"}])
    assert queue.items == () and sum(queue.totals.excluded.values()) == 0


def test_a_split_file_plan_and_a_complex_method_stay() -> None:
    named = {"groups": [{"name": "io", "symbols": ["read"]}]}
    assert len(_refactor_queue("split_file", named).items) == 1
    assert len(_queue([_finding()]).items) == 1


def test_a_rust_panic_path_is_no_fix_first_candidate() -> None:
    """An unwrap or panic is a crash path, not a failure the handler hides."""
    rows = [
        {**_finding(f"src/{kind}.rs"), "biomarker_type": "error_handling", "line_start": 9,
         "details": {"kind": kind}}
        for kind in ("unsafe_unwrap", "panic_macro")
    ]
    queue = _queue(rows)
    assert queue.items == () and queue.totals.excluded["low_value_kind"] == 2
    swallowed = {**rows[0], "file_path": "src/a.py", "details": {"kind": "swallowed_catch"}}
    assert [i.target.file_path for i in _queue([swallowed]).items] == ["src/a.py"]


def test_a_perf_step_names_its_function_unless_the_action_already_does() -> None:
    from repowise.core.analysis.health.fix_first.build import _perf_step_text

    quoted = {"action": "Batch the per-row session.get calls", "symbol": "src/db.py::Store.get"}
    assert _perf_step_text(quoted, "src/db.py") == f"{quoted['action']} (Store.get)"
    named = {"action": "Pass every key to get at once", "symbol": "src/db.py::Store.get"}
    assert _perf_step_text(named, "src/db.py") == named["action"]


def test_a_span_that_awaits_is_extracted_into_an_awaited_async_helper() -> None:
    from repowise.core.analysis.health.fix_first import text

    assert text.signature("load_rows", ["db"], ["rows"]) == "load_rows(db) -> rows"
    assert text.signature("load_rows", ["db"], ["rows"], is_async=True) == (
        "async load_rows(db) -> rows, awaited at the call site"
    )
    assert text.signature(None, ["db"], [], is_async=True) == (
        "async <name>(db), awaited at the call site; name it for what the lines do"
    )


# --- a measured hotspot with a next step leads (founder D2) ---------------------


def _hotspot(opp: str, fn: str, share: float, step: bool) -> dict:
    from tests.unit.health.fix_first_rows import _perf

    # Stored as finalize stores it: ``investigate`` with no step, else the
    # step's rule at the top level (``crud.agent_hidden``).
    row = _perf(opp, "", biomarker_type="measured_hotspot", boundary_kind=None,
                execution_role="unknown", fix_strategy="reduce_measured_self_time",
                intervention_symbol=f"src/repo.py::{fn}", affected_call_sites_total=1,
                affected_files_total=1,
                actionability_state="plan_ready" if step else "investigate")
    row["details"] = {
        **row["details"],
        **({"measured_step": "filesystem"} if step else {}),
        "facets": {"confirmed": "measured", "measured": "serve", "loop_magnitude": "unknown",
                   "actionability_confidence": "high"},
        "may_lead": step,
        "plan": {"effort_bucket": "M", "steps": [
            {"order": 1, "action": f"Find the work {fn} repeats", "symbol": f"src/repo.py::{fn}",
             "file_path": "src/repo.py", "line": None, "applicability": "judgment"}]},
        "measured_row": {
            "symbol_id": f"src/repo.py::{fn}", "share": share, "tests": None,
            "caller_shares": {"src/main.py::main": 0.9},
            "next_step": {"rule": "filesystem", "why": "stat per entry", "next": "use scandir"}
            if step else None,
            "verify": "repowise perf measure -- serve",
        },
    }
    return row


def test_the_largest_measured_hotspot_with_a_step_leads_over_static_work() -> None:
    big = _finding("src/core.py", ccn=40, nloc=300)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[big],
        performance=[_hotspot("perf4_a", "small", 0.06, True),
                     _hotspot("perf4_b", "large", 0.2, True),
                     _hotspot("perf4_c", "nostep", 0.5, False)],
    )
    lead = queue.items[0]
    assert lead.target == FixTarget("src/repo.py", "large", None)
    assert lead.action.steps[0].text == "Use scandir"
    assert lead.why == "stat per entry."
    assert lead.verify.command == "repowise perf measure -- serve"
    assert ("driven by", "main 90%") in [(f.label, f.value) for f in lead.facts]
    # The other hotspot with a step follows it by share (F-L39-6); the
    # stepless one does not lift, and keeps its place by value.
    assert queue.items[1].target.symbol == "small"
    assert [i.target.symbol for i in queue.items].index("nostep") > 1


def test_every_measured_hotspot_with_a_step_lifts_over_static_work_by_share() -> None:
    big = _finding("src/core.py", ccn=40, nloc=300)
    for shares in ((0.03, 0.12, 0.06), (0.12, 0.06, 0.03)):
        queue = build_fix_first(
            metrics=[_metric(), _metric("src/repo.py")], findings=[big],
            performance=[
                _hotspot(f"perf5_{n}", n, s, True)
                for n, s in zip(("a_fn", "b_fn", "c_fn"), shares, strict=True)
            ],
        )
        lifted = [i.target.symbol for i in queue.items[:3]]
        want = [n for _, n in sorted(zip(shares, ("a_fn", "b_fn", "c_fn"), strict=True), reverse=True)]
        assert lifted == want
        assert queue.items[3].kind == "finding"


def test_a_measured_import_with_a_step_is_named_by_its_file() -> None:
    big = _finding("src/core.py", ccn=40, nloc=300)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[big],
        performance=[_hotspot("perf4_m", "<module>", 0.2, True)],
    )
    lead = queue.items[0]
    assert lead.title == "Speed up the import of repo.py"
    assert lead.target == FixTarget("src/repo.py", None, None)


def test_no_measured_hotspot_with_a_step_leaves_the_order_alone() -> None:
    big = _finding("src/core.py", ccn=40, nloc=300)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[big],
        performance=[_hotspot("perf4_c", "nostep", 0.5, False)],
    )
    assert queue.items[0].kind == "finding"


def test_measured_hotspots_without_a_step_are_listed_by_self_share() -> None:
    # Ties in value and worth fall to the item id: whichever way the shares
    # sit, the run's measurement orders the stepless items (F-NS-5).
    names = ("get_tags", "search", "top_menu")
    for shares in ((0.04, 0.09, 0.10), (0.10, 0.09, 0.04), (0.09, 0.04, 0.10)):
        queue = build_fix_first(
            metrics=[_metric("src/repo.py")],
            performance=[
                _hotspot(f"perf4_{n}", n, s, False) for n, s in zip(names, shares, strict=True)
            ],
        )
        want = [n for _, n in sorted(zip(shares, names, strict=True), reverse=True)]
        assert [i.target.symbol for i in queue.items] == want


def test_a_measured_hotspot_with_a_step_still_leads_stepless_ones_by_share() -> None:
    for low, high in (("b_fn", "c_fn"), ("c_fn", "b_fn")):
        queue = build_fix_first(
            metrics=[_metric("src/repo.py")],
            performance=[
                _hotspot("perf4_a", "stepped", 0.03, True),
                _hotspot(f"perf4_{low}", low, 0.04, False),
                _hotspot(f"perf4_{high}", high, 0.10, False),
            ],
        )
        assert [i.target.symbol for i in queue.items] == ["stepped", high, low]


def test_share_never_moves_a_stepless_item_across_tiers() -> None:
    sure = _hotspot("perf4_sure", "sure", 0.04, False)
    unsure = _hotspot("perf4_unsure", "unsure", 0.10, False)
    unsure["details"]["facets"]["actionability_confidence"] = "low"
    queue = build_fix_first(metrics=[_metric("src/repo.py")], performance=[sure, unsure])
    reasons = {
        i.target.symbol: next(f.value for f in i.why_ranked if f.factor == "tier")
        for i in queue.items
    }
    assert reasons["sure"].endswith("ranked as now")
    assert reasons["unsure"].endswith("ranked as next")
    assert [i.target.symbol for i in queue.items] == ["sure", "unsure"]
    assert {i.tier for i in queue.items} == {"investigate"}


def test_a_measured_hotspot_without_a_step_is_labelled_investigate_where_it_ranks() -> None:
    # F-L46-2: no rule names what its time is, so it is no "now" work and not
    # due; get_health leaves the same item out. Only the label moves.
    big = _finding("src/core.py", ccn=40, nloc=300)
    queue = build_fix_first(
        metrics=[_metric(), _metric("src/repo.py")], findings=[big],
        performance=[_hotspot("perf4_s", "stepped", 0.2, True),
                     _hotspot("perf4_n", "nostep", 0.5, False)],
    )
    assert [(i.target.symbol, i.tier) for i in queue.items] == [
        ("stepped", "now"),
        ("run", "next"),
        ("nostep", "investigate"),
    ]
    assert queue.counts(0).due == 2
    # Not due, so the compact row carries no inline plan.
    assert "first_step" not in queue.items[2].compact()


def test_a_measured_hotspot_whose_row_did_not_load_still_reads_investigate() -> None:
    # A failed read of the run leaves the hotspot without its row (and its
    # share); get_health still leaves it out, so it is no now item here either.
    rowless = _hotspot("perf4_r", "rowless", 0.5, False)
    del rowless["details"]["measured_row"]
    # Stored before hotspots carried a row: no ``may_lead`` key either.
    older = _hotspot("perf4_o", "older", 0.4, False)
    del older["details"]["measured_row"], older["details"]["may_lead"]
    queue = build_fix_first(metrics=[_metric("src/repo.py")], performance=[rowless, older])
    assert [i.tier for i in queue.items] == ["investigate", "investigate"]
    assert queue.counts(0).due == 0


def test_an_investigate_item_offers_what_its_run_says_not_the_plan_fix() -> None:
    # No rule names a fix, so the plan's generic "find the work and cut it"
    # is no step to offer: the item says what the run measured inside it, as
    # the measured table prints it, else to profile it.
    said = _hotspot("perf4_v", "said", 0.5, False)
    said["details"]["measured_row"]["verdict"] = {
        "kind": "investigate",
        "reason": "96% of its time is its own code, and no callee names the cost",
    }
    silent = _hotspot("perf4_q", "silent", 0.4, False)
    stepped = _hotspot("perf4_s", "stepped", 0.2, True)
    queue = build_fix_first(metrics=[_metric("src/repo.py")], performance=[said, silent, stepped])
    by = {i.target.symbol: i for i in queue.items}
    note = "96% of its time is its own code, and no callee names the cost"
    assert by["said"].action.summary == note
    assert [(s.order, s.text, s.mechanical) for s in by["said"].action.steps] == [(1, note, False)]
    assert by["silent"].action.steps[0].text == "Profile it to find the repeated work"
    # A hotspot that leads keeps its row's step.
    assert by["stepped"].action.steps[0].text == "Use scandir"
