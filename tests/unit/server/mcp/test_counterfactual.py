"""Per-tool counterfactual estimators — conservative, dict-only, never raise."""

from __future__ import annotations

from repowise.server.mcp_server._savings import counterfactual as cf


def test_get_context_sums_skeleton_full_tokens() -> None:
    result = {
        "targets": {
            "a.py": {"target": "a.py", "skeleton": {"tokens": 200, "full_tokens": 1500}},
            "b.py": {"target": "b.py", "skeleton": {"tokens": 80, "full_tokens": 900}},
            # No skeleton (small-file card / symbol target) → contributes nothing.
            "c.py": {"target": "c.py", "docs": {"summary": "x"}},
        },
        "_meta": {},
    }
    assert cf.replaced_tokens_for("get_context", result) == 2400


def test_get_context_no_skeletons_returns_zero() -> None:
    result = {"targets": {"a.py": {"target": "a.py"}}, "_meta": {}}
    assert cf.replaced_tokens_for("get_context", result) == 0


def test_search_codebase_floors_per_distinct_cited_path() -> None:
    result = {
        "results": [
            {"target_path": "src/a.py"},
            {"target_path": "src/b.py"},
            {"target_path": "src/a.py"},  # duplicate path — counted once
            {"target_path": ""},  # empty path — ignored
            {"title": "no path key"},  # missing path — ignored
        ],
        "_meta": {},
    }
    assert cf.replaced_tokens_for("search_codebase", result) == 2 * cf.SEARCH_FLOOR_PER_HIT


def test_search_codebase_counts_symbol_rows_by_path() -> None:
    """A symbol row has no target_path, so it used to earn nothing."""
    result = {
        "results": [
            {"type": "symbol", "path": "src/a.py", "file": "src/a.py"},
            {"page_type": "file_page", "path": "src/b.py"},
            {"page_type": "module_page", "target_path": "src"},  # pre-path payload shape
        ],
        "_meta": {},
    }
    assert cf.replaced_tokens_for("search_codebase", result) == 3 * cf.SEARCH_FLOOR_PER_HIT


def test_search_codebase_no_results_returns_zero() -> None:
    assert cf.replaced_tokens_for("search_codebase", {"results": [], "_meta": {}}) == 0


def test_unknown_tool_returns_zero() -> None:
    assert cf.replaced_tokens_for("list_repos", {"anything": 1}) == 0


def test_non_dict_result_returns_zero() -> None:
    assert cf.replaced_tokens_for("get_context", None) == 0
    assert cf.replaced_tokens_for("get_context", "oops") == 0


def test_malformed_skeleton_does_not_raise() -> None:
    result = {
        "targets": {
            "a.py": {"skeleton": {"full_tokens": "not-an-int"}},
            "b.py": {"skeleton": "not-a-dict"},
            "c.py": "not-a-dict",
        }
    }
    assert cf.replaced_tokens_for("get_context", result) == 0


def test_get_answer_counts_search_plus_cited_reads() -> None:
    result = {
        "answer": "The default is 2 (pkg/a.py).",
        "confidence": "high",
        "citations": ["pkg/a.py"],
        "fallback_targets": ["pkg/a.py", "pkg/b.py"],
    }
    # Only the cited file: a fallback the answer did not cite was not replaced.
    expected = cf.ANSWER_SEARCH_FLOOR + cf.ANSWER_READ_FLOOR_PER_FILE
    assert cf.replaced_tokens_for("get_answer", result) == expected


def test_get_answer_credits_the_real_read_of_each_cited_file() -> None:
    result = {"answer": "x", "confidence": "medium", "citations": ["a.py", "b.py"]}
    sizes = {"a.py": 3000, "b.py": None}
    # b.py cannot be read, so it falls back to the per-file floor.
    assert cf.answer_replaced_tokens(result, sizes.get) == (
        cf.ANSWER_SEARCH_FLOOR + 3000 + cf.ANSWER_READ_FLOOR_PER_FILE
    )


def test_get_answer_credits_cited_reads_up_to_the_ceiling_in_citation_order() -> None:
    """An answer citing dozens of files does not stand in for opening all of them.
    Reads are credited in the order the answer names them until the ceiling; a
    file past it is never sized, so nothing marks it as read for a later call."""
    paths = [f"f{i}.py" for i in range(36)]
    result = {"answer": "x", "confidence": "high", "citations": paths}
    sized: list[str] = []

    def read_cost(path: str) -> int:
        sized.append(path)
        return 15_000

    assert cf.answer_replaced_tokens(result, read_cost) == (
        cf.ANSWER_SEARCH_FLOOR + cf.ANSWER_READ_CEILING
    )
    assert sized == paths[:3]


def test_get_answer_under_the_ceiling_credits_every_cited_read() -> None:
    result = {"answer": "x", "confidence": "high", "citations": ["a.py", "b.py", "a.py"]}
    sizes = {"a.py": 12_000, "b.py": 20_000}
    assert cf.answer_replaced_tokens(result, sizes.get) == cf.ANSWER_SEARCH_FLOOR + 32_000


def test_a_keyless_answer_caps_the_bodies_it_credits() -> None:
    paths = ["z.py", "m.py", "a.py", "q.py", "b.py", "c.py"]
    bodies = [{"path": path, "verified": True} for path in paths]
    result = {"answer": "", "degraded": "no-llm-provider", "symbol_bodies": bodies}
    sized: list[str] = []

    def read_cost(path: str) -> int:
        sized.append(path)
        return 10_000

    assert cf.answer_replaced_tokens(result, read_cost) == cf.ANSWER_READ_CEILING
    # In the order the bodies were served, not by name.
    assert sized == paths[:4]


def test_a_low_or_keyless_answer_credits_only_what_it_served() -> None:
    """A reply that tells the agent to go read does not replace those reads.
    It replaces the search for each file it points at, and a Read of each file
    whose whole body it inlined, as get_symbol credits."""
    result = {
        "answer": "No synthesis.",
        "degraded": "no-llm-provider",
        "confidence": "medium",
        "citations": ["a.py", "b.py", "c.py"],
        "best_guesses": [{"file": "d.py"}],
        "symbol_bodies": [
            {"path": "a.py", "verified": True},
            {"path": "b.py", "verified": True, "continuation": "repowise#1"},
        ],
    }
    sizes = {"a.py": 5000, "b.py": 7000}
    assert cf.answer_replaced_tokens(result, sizes.get) == 5000 + 3 * cf.SEARCH_FLOOR_PER_HIT
    low = {"answer": "maybe", "confidence": "low", "citations": ["a.py"]}
    assert cf.answer_replaced_tokens(low, sizes.get) == cf.SEARCH_FLOOR_PER_HIT


def test_get_answer_with_nothing_to_point_at_claims_nothing() -> None:
    assert cf.replaced_tokens_for("get_answer", {"answer": "", "confidence": "low"}) == 0
    assert cf.replaced_tokens_for("get_answer", {"answer": "x", "confidence": "high"}) == 0
    errored = {"error": "boom", "citations": ["a.py"], "confidence": "high", "answer": "x"}
    assert cf.replaced_tokens_for("get_answer", errored) == 0


def test_fixed_floor_tools_credit_successful_calls_only() -> None:
    assert cf.replaced_tokens_for("get_risk", {"targets": ["a.py"]}) == cf.RISK_FLOOR
    assert cf.replaced_tokens_for("get_risk", {"error": "nope"}) == 0
    assert cf.replaced_tokens_for("get_why", {"answer_basis": "decision"}) == cf.WHY_FLOOR
    assert cf.replaced_tokens_for("get_overview", {"architecture": {}}) == cf.OVERVIEW_FLOOR
    assert cf.replaced_tokens_for("get_health", {"summary": {}}) == cf.HEALTH_FLOOR


def test_get_context_module_credits_per_child_file() -> None:
    # A module card lists child files the agent would otherwise open one by one.
    result = {
        "targets": {
            "src/api": {
                "target": "src/api",
                "type": "module",
                "docs": {"files": [{"path": "src/api/a.py"}, {"path": "src/api/b.py"}]},
            }
        }
    }
    assert cf.replaced_tokens_for("get_context", result) == 2 * cf.CONTEXT_MODULE_FILE_FLOOR


def test_get_context_module_credit_is_capped() -> None:
    # The child-page query is recursive, so a top-level module lists hundreds of
    # files; the agent would never have opened them all. Credit stays capped.
    many = [{"path": f"src/f{i}.py"} for i in range(500)]
    result = {"targets": {"src": {"target": "src", "type": "module", "docs": {"files": many}}}}
    assert cf.replaced_tokens_for("get_context", result) == cf.CONTEXT_MODULE_MAX


def test_get_risk_unions_may_break_and_missing_cochanges() -> None:
    # A file that both breaks and is a missed co-change partner is one file.
    # Two targets so the total clears RISK_FLOOR — otherwise the floor masks
    # whether the overlapping file was counted once or twice.
    result = {
        "targets": {"a.py": {}, "b.py": {}},
        "directive": {"may_break": ["c.py"], "missing_cochanges": ["c.py"]},
    }
    expected = 2 * cf.RISK_PER_TARGET + 1 * cf.RISK_PER_RELATED_FILE
    assert expected > cf.RISK_FLOOR
    assert cf.replaced_tokens_for("get_risk", result) == expected


def test_get_context_symbol_credits_fixed_floor() -> None:
    result = {"targets": {"Foo": {"target": "Foo", "type": "symbol", "docs": {"name": "Foo"}}}}
    assert cf.replaced_tokens_for("get_context", result) == cf.CONTEXT_SYMBOL_FLOOR


def test_get_context_mixed_targets_sum() -> None:
    # Skeleton file + module + symbol all contribute; error target is skipped.
    result = {
        "targets": {
            "a.py": {"target": "a.py", "type": "file", "skeleton": {"full_tokens": 1500}},
            "src/api": {
                "target": "src/api",
                "type": "module",
                "docs": {"files": [{"path": "x.py"}]},
            },
            "Foo": {"target": "Foo", "type": "symbol"},
            "gone.py": {"target": "gone.py", "error": "not found"},
        }
    }
    expected = 1500 + cf.CONTEXT_MODULE_FILE_FLOOR + cf.CONTEXT_SYMBOL_FLOOR
    assert cf.replaced_tokens_for("get_context", result) == expected


def test_get_context_skeleton_file_not_double_counted() -> None:
    # A file target carrying a skeleton counts once (full_tokens), never also
    # as a per-type floor.
    result = {
        "targets": {"a.py": {"target": "a.py", "type": "file", "skeleton": {"full_tokens": 900}}}
    }
    assert cf.replaced_tokens_for("get_context", result) == 900


def test_get_risk_scales_with_targets_and_blast() -> None:
    result = {
        "targets": {"a.py": {}, "b.py": {}},
        "directive": {"may_break": ["c.py"], "missing_cochanges": ["d.py", "e.py"]},
    }
    expected = 2 * cf.RISK_PER_TARGET + 3 * cf.RISK_PER_RELATED_FILE
    assert cf.replaced_tokens_for("get_risk", result) == expected


def test_get_risk_floors_when_signal_thin() -> None:
    assert cf.replaced_tokens_for("get_risk", {"targets": {}}) == cf.RISK_FLOOR
    assert cf.replaced_tokens_for("get_risk", {"error": "nope"}) == 0


def test_get_blast_radius_scales_and_caps() -> None:
    assert cf.replaced_tokens_for("get_blast_radius", {"total_impacted": 3}) == max(
        cf.BLAST_FLOOR, 3 * cf.BLAST_PER_IMPACTED
    )
    # No impact still floors a successful call.
    assert cf.replaced_tokens_for("get_blast_radius", {"total_impacted": 0}) == cf.BLAST_FLOOR
    # Huge fan-out is capped.
    assert cf.replaced_tokens_for("get_blast_radius", {"total_impacted": 10_000}) == cf.BLAST_MAX
    assert cf.replaced_tokens_for("get_blast_radius", {"error": "workspace only"}) == 0


def test_get_execution_flows_scales_with_trace_nodes() -> None:
    # 5 + 3 = 8 nodes, chosen so the scaled value clears FLOWS_FLOOR — otherwise
    # max() collapses and the test would pass with the scaling deleted.
    result = {"flows": [{"trace": [1, 2, 3, 4, 5]}, {"depth": 2}]}
    scaled = 8 * cf.FLOWS_PER_NODE
    assert scaled > cf.FLOWS_FLOOR
    assert cf.replaced_tokens_for("get_execution_flows", result) == scaled
    assert cf.replaced_tokens_for("get_execution_flows", {"flows": []}) == 0
    assert cf.replaced_tokens_for("get_execution_flows", {"error": "no entry"}) == 0


def test_newly_covered_tools_credit_successful_calls() -> None:
    # Item 7: tools that previously fell through and could only ever take a
    # dead-end debit now earn a floor on success.
    assert cf.replaced_tokens_for("get_change_risk", {"summary": "x"}) == cf.CHANGE_RISK_FLOOR
    assert cf.replaced_tokens_for("get_architecture", {"layers": []}) == cf.ARCHITECTURE_FLOOR
    assert cf.replaced_tokens_for("get_dependency_path", {"path": []}) == cf.DEPENDENCY_FLOOR
    assert cf.replaced_tokens_for("get_conformance", {"contracts": []}) == cf.CONFORMANCE_FLOOR
    assert cf.replaced_tokens_for("get_change_risk", {"error": "bad revspec"}) == 0


def test_generate_refactoring_code_is_grounded_in_the_spans_it_read() -> None:
    """The spans fed to the model are exactly what a hand refactor would read."""
    result = {"spans": [{"source": "x" * 8000}, {"source": "y" * 4000}]}
    assert cf.replaced_tokens_for("generate_refactoring_code", result) == 3000
    # …floored for a tiny span, capped for an enormous one, zero without them.
    assert cf.replaced_tokens_for("generate_refactoring_code", {"spans": [{"source": "x"}]}) == (
        cf.REFACTOR_FLOOR
    )
    assert cf.replaced_tokens_for(
        "generate_refactoring_code", {"spans": [{"source": "x" * 900_000}]}
    ) == cf.REFACTOR_MAX
    assert cf.replaced_tokens_for("generate_refactoring_code", {"spans": []}) == 0
    assert cf.replaced_tokens_for("generate_refactoring_code", {"spans": [{"file": "a.py"}]}) == 0
    assert cf.replaced_tokens_for("generate_refactoring_code", {"error": "disabled"}) == 0


def test_list_repos_scales_with_the_repos_it_named() -> None:
    assert cf.replaced_tokens_for("list_repos", {"repos": [{}] * 10}) == 400
    assert cf.replaced_tokens_for("list_repos", {"repos": [{}]}) == cf.REPOS_FLOOR
    assert cf.replaced_tokens_for("list_repos", {"repos": [{}] * 500}) == cf.REPOS_MAX
    assert cf.replaced_tokens_for("list_repos", {"repos": []}) == 0
    assert cf.replaced_tokens_for("list_repos", {"error": "no index"}) == 0


def test_dead_end_records_debit_row(tmp_path, monkeypatch) -> None:
    """An error response writes raw=0/distilled=N — a negative net at
    aggregation, so the ledger stops only ever crediting (E11)."""
    from repowise.core.distill.store import (
        OMISSIONS_DB_FILENAME,
        OMISSIONS_DIRNAME,
        OmissionStore,
    )
    from repowise.server.mcp_server._savings.recorder import record_mcp_dead_end

    db_dir = tmp_path / ".repowise" / OMISSIONS_DIRNAME
    db_dir.mkdir(parents=True)
    db_path = db_dir / OMISSIONS_DB_FILENAME
    OmissionStore(db_path).close()  # create the sidecar

    assert record_mcp_dead_end(tmp_path, "get_symbol", 350) is True

    store = OmissionStore(db_path)
    try:
        summary = store.savings_summary()
        per = summary["per_filter"]["get_symbol"]
        assert per["raw_tokens"] == 0
        assert per["distilled_tokens"] == 350
        assert per["saved_tokens"] == -350
    finally:
        store.close()


def test_a_file_card_without_a_skeleton_earns_the_file_floor() -> None:
    """Skeleton-by-default went away on 2026-08-11 and nothing replaced the
    credit, so the commonest ``get_context`` call earned nothing at all."""
    result = {"targets": {"a.py": {"target": "a.py", "type": "file"}}, "_meta": {}}
    assert cf.replaced_tokens_for("get_context", result) == cf.CONTEXT_FILE_FLOOR


def test_a_skeleton_still_wins_over_the_file_floor() -> None:
    """The floor is the fallback, never an addition: an exact size beats it."""
    result = {
        "targets": {"a.py": {"target": "a.py", "type": "file", "skeleton": {"full_tokens": 4321}}},
        "_meta": {},
    }
    assert cf.replaced_tokens_for("get_context", result) == 4321


def test_a_file_card_credits_one_read_of_its_file_when_it_can_be_read() -> None:
    result = {
        "targets": {
            "a.py": {"type": "file"},
            "b.py": {"type": "file", "skeleton": {"full_tokens": 4321}},
            "c.py::C": {"type": "symbol", "skeleton": {"full_tokens": 99, "of_file": "c.py"}},
            "a.py::A": {"type": "symbol", "skeleton": {"full_tokens": 99, "of_file": "a.py"}},
            "empty.py": {"type": "file"},
            "gone.py": {"type": "file"},
        }
    }
    sizes = {"a.py": 9000, "b.py": 4500, "c.py": 2000, "empty.py": 0}
    # a.py is read once however many cards cover it; an empty file costs nothing.
    assert cf.context_replaced_tokens(result, sizes.get) == (
        9000 + 4500 + 2000 + cf.CONTEXT_FILE_FLOOR
    )


def test_get_why_credits_each_file_whose_history_it_serves() -> None:
    path_mode = {"mode": "path", "path": "a.py", "answer_basis": "archaeology"}
    assert cf.replaced_tokens_for("get_why", path_mode) == cf.WHY_FLOOR + cf.WHY_PER_FILE
    anchored = {
        "mode": "search",
        "answer_basis": "rationale",
        "target_context": {"a.py": {"origin": {}}, "b.py": {}},
    }
    # An empty card served no history.
    assert cf.replaced_tokens_for("get_why", anchored) == cf.WHY_FLOOR + cf.WHY_PER_FILE
    many = {
        "mode": "path",
        "answer_basis": "archaeology",
        "target_context": {f"f{i}.py": {"origin": 1} for i in range(40)},
    }
    assert cf.replaced_tokens_for("get_why", many) == cf.WHY_MAX
    assert cf.replaced_tokens_for("get_why", {"mode": "path", "error": "nope"}) == 0


def test_change_risk_declares_from_the_scored_file_count() -> None:
    assert cf.change_risk_replaced_tokens(0) == cf.CHANGE_RISK_FLOOR
    assert cf.change_risk_replaced_tokens(2) == cf.CHANGE_RISK_FLOOR + 2 * cf.CHANGE_RISK_PER_FILE
    assert cf.change_risk_replaced_tokens(10_000) == cf.CHANGE_RISK_MAX


def test_a_failed_file_target_earns_nothing() -> None:
    result = {"targets": {"a.py": {"target": "a.py", "type": "file", "error": "nope"}}, "_meta": {}}
    assert cf.replaced_tokens_for("get_context", result) == 0


def test_change_risk_scales_with_the_files_in_the_diff() -> None:
    """The flat floor credited 500 against live delivered sizes of 4,439-4,671,
    so the tool recorded itself as a net cost on every call it answered."""
    three = {"summary": "x", "features": {"nf": 3}}
    assert cf.replaced_tokens_for("get_change_risk", three) == (
        cf.CHANGE_RISK_FLOOR + 3 * cf.CHANGE_RISK_PER_FILE
    )


def test_change_risk_is_capped_on_a_huge_diff() -> None:
    huge = {"summary": "x", "features": {"nf": 500}}
    assert cf.replaced_tokens_for("get_change_risk", huge) == cf.CHANGE_RISK_MAX


def test_change_risk_falls_back_to_the_floor_without_a_file_count() -> None:
    """A payload with no ``features.nf`` keeps the old behaviour rather than
    guessing a diff size."""
    assert cf.replaced_tokens_for("get_change_risk", {"summary": "x"}) == cf.CHANGE_RISK_FLOOR
    assert cf.replaced_tokens_for("get_change_risk", {"features": {"nf": 0}}) == (
        cf.CHANGE_RISK_FLOOR
    )
    assert cf.replaced_tokens_for("get_change_risk", {"features": {"nf": "three"}}) == (
        cf.CHANGE_RISK_FLOOR
    )


def test_health_scales_with_the_files_it_judged() -> None:
    """A flat 400 credited less than a third of one median source file, on a
    tool whose whole job is telling you about several of them."""
    result = {"targets": [{"path": "a.py"}, {"path": "b.py"}, {"path": "c.py"}]}
    assert cf.replaced_tokens_for("get_health", result) == (
        cf.HEALTH_FLOOR + 3 * cf.HEALTH_PER_FILE
    )


def test_health_reads_repository_mode_metrics_too() -> None:
    """Targets mode names ``targets``; repository mode names ``metrics``."""
    result = {"metrics": [{"path": "a.py"}, {"path": "b.py"}]}
    assert cf.replaced_tokens_for("get_health", result) == (
        cf.HEALTH_FLOOR + 2 * cf.HEALTH_PER_FILE
    )


def test_health_is_capped_and_falls_back_to_its_floor() -> None:
    assert cf.replaced_tokens_for("get_health", {"targets": [{}] * 500}) == cf.HEALTH_MAX
    assert cf.replaced_tokens_for("get_health", {"summary": "x"}) == cf.HEALTH_FLOOR
    assert cf.replaced_tokens_for("get_health", {"error": "no index"}) == 0


def test_the_raised_floors_stay_under_the_artifact_they_stand_for() -> None:
    """The bar these floors are set against, asserted so a later bump has to
    argue with a measurement rather than with a feeling.

    Measured on this repository: the README is 15,941 estimated tokens; a
    ``git log -p -5`` on one hot file is 4,834-7,108; the median source file
    across 4,115 of them is 1,296 and a capped grep is 1,584.
    """
    assert cf.OVERVIEW_FLOOR < 15_941, "get_overview must undersell one README"
    assert cf.WHY_FLOOR < 4_834, "get_why must undersell one git log -p"
    assert cf.WHY_PER_FILE < 2_054, "a file's history must undersell its git log -p median"
    assert cf.RISK_PER_TARGET < 1_296 + 1_584, "a target is a read plus a grep"
    assert cf.HEALTH_PER_FILE < 1_296, "a judged file must undersell reading it"
    assert cf.CONTEXT_FILE_FLOOR < 620, "the file floor must sit under the p25"


def test_get_why_that_served_nothing_claims_nothing() -> None:
    """A "no recorded rationale" reply replaced no search, so it earns no floor."""
    miss = {"mode": "search", "decisions": [], "try_instead": ["get_answer"], "reason": "x"}
    assert cf.replaced_tokens_for("get_why", miss) == 0
    # Path mode with no decision and empty archaeology: no basis, no file credit.
    empty_path = {"mode": "path", "path": "a.py", "git_archaeology": {"triggered": True}}
    assert cf.replaced_tokens_for("get_why", empty_path) == 0
    unknown_ref = {"mode": "reference", "resolved": False, "decisions": []}
    assert cf.replaced_tokens_for("get_why", unknown_ref) == 0
    evidence_only = {"mode": "reference", "resolved": True, "evidence_refs": [{"id": "ev_1"}]}
    assert cf.replaced_tokens_for("get_why", evidence_only) == cf.WHY_FLOOR
    # The dashboard never carries a basis: it is judged by what it lists.
    empty_store = {"mode": "health", "counts": {"active": 0}, "stale_decisions": []}
    assert cf.replaced_tokens_for("get_why", empty_store) == 0
    counted = {"mode": "health", "counts": {"active": 4}, "stale_decisions": []}
    assert cf.replaced_tokens_for("get_why", counted) == cf.WHY_FLOOR
    listed = {"mode": "health", "counts": {}, "ungoverned_hotspots": [{"path": "a.py"}]}
    assert cf.replaced_tokens_for("get_why", listed) == cf.WHY_FLOOR


def test_get_risk_on_unresolved_targets_claims_nothing() -> None:
    unresolved = {"resolved": False, "unresolved_reason": "no_such_path"}
    assert cf.replaced_tokens_for("get_risk", {"targets": {"nope.py": unresolved}}) == 0
    mixed = {"targets": {"nope.py": unresolved, "a.py": {"trend": "stable"}}}
    assert cf.replaced_tokens_for("get_risk", mixed) == cf.RISK_PER_TARGET


def test_get_health_on_unresolved_targets_claims_nothing() -> None:
    missed = {
        "targets": ["nope.py"],
        "metrics": [],
        "unresolved": [{"target": "nope.py", "reason": "no_such_path"}],
    }
    assert cf.replaced_tokens_for("get_health", missed) == 0
    half = {**missed, "targets": ["nope.py", "a.py"], "metrics": [{"path": "a.py"}]}
    assert cf.replaced_tokens_for("get_health", half) == cf.HEALTH_FLOOR + cf.HEALTH_PER_FILE


def test_empty_diff_and_unmatched_lookups_claim_nothing() -> None:
    nothing = {"ref": "HEAD", "status": "nothing_to_score", "warning": "x"}
    assert cf.replaced_tokens_for("get_change_risk", nothing) == 0
    unmatched = {"targets": [], "total_impacted": 0, "unresolved_targets": ["x"]}
    assert cf.replaced_tokens_for("get_blast_radius", unmatched) == 0
    no_finding = {"mode": "finding", "finding": None, "resolved": False}
    assert cf.replaced_tokens_for("get_dead_code", no_finding) == 0
    # A clean sweep is still an answer the agent would have had to work out.
    assert cf.replaced_tokens_for("get_dead_code", {"summary": {"total_findings": 0}}) == (
        cf.DEAD_CODE_FLOOR
    )


def test_search_lines_credit_the_capped_grep_they_replaced() -> None:
    """Lines mode is the grep replacement; it used to read only ``results`` and earn 0."""
    lines = [{"path": "a.py", "line": 3, "kind": "definition", "text": "def f():"}]
    assert cf.replaced_tokens_for("search_codebase", {"lines": lines, "_meta": {}}) == (
        cf.SEARCH_GREP_TOKENS
    )
    both = {"lines": lines, "results": [{"path": "a.py"}, {"path": "b.py"}], "_meta": {}}
    assert cf.replaced_tokens_for("search_codebase", both) == (
        cf.SEARCH_GREP_TOKENS + 2 * cf.SEARCH_FLOOR_PER_HIT
    )
    # No lines served, no grep replaced.
    assert cf.replaced_tokens_for("search_codebase", {"lines": [], "results": []}) == 0


def test_a_complete_references_block_credits_a_search_hit_per_file() -> None:
    def card(complete: bool) -> dict:
        return {
            "targets": {
                "a.py::f": {
                    "type": "symbol",
                    "references": {
                        "complete": complete,
                        "files": {"a.py": {"definition": [3]}, "b.py": {"call": [9, 12]}},
                    },
                }
            }
        }

    assert cf.context_replaced_tokens(card(True)) == (
        cf.CONTEXT_SYMBOL_FLOOR + 2 * cf.SEARCH_FLOOR_PER_HIT
    )
    # An incomplete list names only some of the files: no extra credit.
    assert cf.context_replaced_tokens(card(False)) == cf.CONTEXT_SYMBOL_FLOOR


def test_a_file_referencing_two_targets_is_one_search_hit() -> None:
    def symbol(files: list[str]) -> dict:
        return {
            "type": "symbol",
            "references": {"complete": True, "files": {f: {"call": [1]} for f in files}},
        }

    result = {"targets": {"a.py::f": symbol(["a.py", "b.py"]), "a.py::g": symbol(["b.py"])}}
    assert cf.context_replaced_tokens(result) == (
        2 * cf.CONTEXT_SYMBOL_FLOOR + 2 * cf.SEARCH_FLOOR_PER_HIT
    )
