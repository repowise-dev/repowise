"""The stored changes per function, and the hotspots a moved bar gives from them."""

from __future__ import annotations

import json

from repowise.core.analysis.health.complexity import FunctionComplexity
from repowise.core.analysis.health.function_churn import (
    as_rows,
    function_mod_p80,
    measure,
    read_candidates,
    remeasure,
)
from repowise.core.analysis.health.history_refresh import refresh_history
from repowise.core.analysis.health.models import HealthFileMetricData
from repowise.core.ingestion.git_indexer.function_blame import BlameIndex


def _fc(name: str, start: int, ccn: int = 12) -> FunctionComplexity:
    return FunctionComplexity(
        name=name,
        start_line=start,
        end_line=start + 9,
        ccn=ccn,
        max_nesting=1,
        cognitive=0,
        nloc=10,
    )


def _blame(*changes: tuple[int, int]) -> BlameIndex:
    """``(start, n)``: *n* commits on the ten lines from *start*."""
    return BlameIndex(
        lines={start + i: (f"{start}-{i % n}", 0) for start, n in changes for i in range(10)}
    )


def test_same_named_functions_each_keep_their_count() -> None:
    twins = [_fc("run", 1, ccn=2), _fc("run", 11, ccn=2), _fc("run", 21)]
    counts, candidates = measure(twins, twins, _blame((1, 2), (11, 3), (21, 7)))
    rows = as_rows(counts, candidates)
    assert [row if isinstance(row, int) else row[0] for row in rows] == [7, 2, 3]
    assert function_mod_p80({"a.py": rows}) == 7


def test_only_a_function_some_bar_can_reach_keeps_its_shape() -> None:
    functions = [_fc("simple", 1, ccn=2), _fc("quiet", 11), _fc("busy", 21), _fc("untouched", 31)]
    counts, candidates = measure(functions, functions, _blame((1, 9), (11, 4), (21, 5)))
    assert sorted(counts) == [4, 9]
    assert [c.function_name for c in candidates] == ["busy"]


def test_what_is_stored_reads_back() -> None:
    functions = [_fc("a", 1), _fc("b", 11)]
    _, candidates = measure(functions, functions, _blame((1, 6), (11, 8)))
    candidates[0].details = {"symbol_line": 1}
    candidates[1].details = {"test_code": True, "symbol_line": 11, "symbol_index": 1}
    rows = json.loads(json.dumps(as_rows([3], candidates)))
    assert rows[0] == [6, "a", 1, 10, 12, 1]
    assert read_candidates(rows) == candidates


def test_a_new_walk_keeps_the_counts_and_takes_its_own_complexity() -> None:
    rows = [[8, "run", 11, 20, 12, 1], [6, "gone", 40, 49, 12, 1], [5, "easy", 60, 69, 12, 1], 2]
    counts, candidates = remeasure(rows, [_fc("run", 1), _fc("run", 13, 16), _fc("easy", 60, 3)])
    assert sorted(counts) == [2, 5, 6]
    assert [(c.changes, c.line_start, c.ccn) for c in candidates] == [(8, 13, 16)]


def _refresh(churn, p80, findings=(), config=None):
    metric = HealthFileMetricData(
        file_path="a.py",
        score=10.0,
        max_ccn=12,
        max_nesting=1,
        nloc=100,
        has_test_file=True,
        module="a",
    )
    (out,) = refresh_history(
        metrics=[metric],
        findings_by_path={"a.py": list(findings)},
        git_meta_by_path={"a.py": {"commit_count_total": 9}},
        languages={"a.py": "python"},
        config=config,
        function_churn=churn,
        repo_function_mod_p80=p80,
    )
    return out


_CHURN = {"a.py": [[6, "run", 1, 10, 12, 1]]}


def test_a_moved_bar_judges_an_unchanged_file_again() -> None:
    low = _refresh(_CHURN, 5)
    (finding,) = low.findings
    assert (finding.function_name, finding.details["repo_p80"]) == ("run", 5)
    assert low.score < 10
    gone = _refresh(_CHURN, 7, low.findings)
    assert (gone.findings, gone.score) == ([], 10.0)
    assert _refresh(_CHURN, 5, gone.findings) == low


def test_an_index_without_counts_keeps_its_findings() -> None:
    stored = _refresh(_CHURN, 5).findings
    assert _refresh(None, 9, stored).findings == stored


def test_a_switched_off_rule_stays_off() -> None:
    assert _refresh(_CHURN, 5, config={"disabled_biomarkers": ["function_hotspot"]}).findings == []


def test_a_false_positive_deducts_nothing_under_a_new_bar() -> None:
    (finding,) = _refresh(_CHURN, 5).findings
    finding.status, finding.public_id = "false_positive", None
    from repowise.core.analysis.health.finding_identity import finding_public_id

    finding.public_id = finding_public_id(finding)
    judged = _refresh(_CHURN, 6, [finding])
    assert [f.details["repo_p80"] for f in judged.findings] == [6]
    assert (judged.score, judged.findings[0].health_impact) == (10.0, 0.0)
