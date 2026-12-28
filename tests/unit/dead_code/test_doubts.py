"""One way to record what speaks against a finding."""

from __future__ import annotations

from itertools import permutations

import pytest

from repowise.core.analysis.dead_code.models import DeadCodeFindingData, DeadCodeKind
from repowise.core.analysis.dead_code.risk_factors import (
    DOUBT_CONFIDENCE,
    SAFE_CONFIDENCE_THRESHOLD,
    Doubt,
)


def _finding() -> DeadCodeFindingData:
    return DeadCodeFindingData(
        kind=DeadCodeKind.UNUSED_EXPORT,
        file_path="src/a.py",
        symbol_name="run",
        symbol_kind="function",
        confidence=1.0,
        reason="",
        last_commit_at=None,
        commit_count_90d=0,
        lines=1,
        evidence=[],
        safe_to_delete=True,
        primary_owner=None,
        age_days=None,
    )


def test_doubts_in_any_order_give_one_confidence_and_every_line():
    doubts = (Doubt.UNPROVEN_ABSENCE, Doubt.PUBLISHED_API, Doubt.NAMED_BY_PATH)
    for order in permutations(doubts):
        finding = _finding()
        for doubt in order:
            finding.doubt(doubt, doubt.name)
        assert finding.confidence == DOUBT_CONFIDENCE[Doubt.PUBLISHED_API]
        assert finding.safe_to_delete is False
        assert finding.evidence == [doubt.name for doubt in order]


@pytest.mark.parametrize("doubt", Doubt)
def test_every_doubt_has_a_grade_below_deletion_ready(doubt):
    assert DOUBT_CONFIDENCE[doubt] < SAFE_CONFIDENCE_THRESHOLD
