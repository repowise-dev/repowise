"""The date of the last commit is a fact about a file, not evidence for or against it."""

from __future__ import annotations

from datetime import timedelta

import pytest

from repowise.core.analysis.dead_code import DeadCodeAnalyzer
from repowise.core.analysis.dead_code.risk_factors import LIST_FLOOR, WEAK_DOUBT_CONFIDENCE
from tests.unit.dead_code._helpers import _build_graph, _now

_RECENT = {"commit_count_90d": 3, "last_commit_at": _now() - timedelta(days=10), "age_days": 100}
_STALE = {"commit_count_90d": 0, "last_commit_at": _now() - timedelta(days=700), "age_days": 730}


@pytest.mark.parametrize("git_row", [_RECENT, _STALE, {}, None])
def test_age_never_moves_a_finding(git_row):
    symbol = {"name": "gone", "kind": "function", "visibility": "public"}
    symbol |= {"start_line": 1, "end_line": 2, "language": "python"}
    files = {"pkg/lone.py": {}, "pkg/used.py": {"is_entry_point": True}}
    graph = _build_graph(
        nodes={path: {"language": "python", "symbols": [symbol], **data} for path, data in files.items()}
    )
    git_meta = {} if git_row is None else dict.fromkeys(files, git_row)
    report = DeadCodeAnalyzer(graph, git_meta_map=git_meta).analyze({"min_confidence": 0.0})
    scored = {(str(f.kind), f.file_path): f.confidence for f in report.findings}
    assert scored == {
        ("unreachable_file", "pkg/lone.py"): WEAK_DOUBT_CONFIDENCE,
        ("unused_export", "pkg/lone.py"): WEAK_DOUBT_CONFIDENCE,
    }
    assert scored["unreachable_file", "pkg/lone.py"] >= LIST_FLOOR
    file = next(f for f in report.findings if f.symbol_name is None)
    assert file.age_days == (git_row or {}).get("age_days")
    assert not any("commit" in line or "git" in line for line in file.evidence)
