"""What fixing findings is worth: the file rescored without them.

A finding's ``health_impact`` is its share of the file's deduction, not what
removing it recovers. The saturating category curve, the history cap and its
de-stacking, and the 1.0 floor all sit between the two: on a saturated
category one marker frees little, on a floored file nothing moves, and code
shape removed also lowers what history may take. So every expected gain is
the file scored again through :func:`.scoring.score_file`, never a sum of
impacts.

A removal is ``(finding, share)``: share 1.0 fixes the finding, a smaller one
shrinks its deduction before the curve (an extraction that takes out part of
a method's complexity).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from .biomarkers.base import BiomarkerResult
from .governance import GOVERNANCE_BIOMARKERS
from .history_refresh import as_biomarker_result
from .marks import counts_in_score
from .models import Severity
from .rows import field
from .scoring import (
    HISTORY_CATEGORY,
    biomarker_category,
    finding_is_advisory,
    score_file,
    severity_deduction,
)
from .shape_curve import continuous_base

Removal = Iterable[tuple[Any, float]]


def removal_gain(findings: Iterable[Any], removed: Removal) -> float:
    """Defect score the file gains when each removed finding loses its share.

    Scores the file twice per call. :class:`FileGains` prices many removals of one file.
    """
    before, after = _lifted(findings, removed)
    return _gained(score_file(before)[0]["defect"], after)


class FileGains:
    """:func:`removal_gain` of one finding at a time, for a file asked about many times."""

    def __init__(self, findings: Iterable[Any]) -> None:
        self._scored = {id(f): as_biomarker_result(f) for f in findings if _is_scored(f)}
        self._defect: float | None = None
        self._known: dict[tuple[int, float], float] = {}

    def of(self, finding: Any, share: float) -> float:
        key = id(finding), min(max(share, 0.0), 1.0)
        if key not in self._known:
            self._known[key] = self._price(*key)
        return self._known[key]

    def _price(self, removed: int, share: float) -> float:
        if share == 0.0 or removed not in self._scored:
            return 0.0
        if self._defect is None:
            self._defect = score_file(list(self._scored.values()))[0]["defect"]
        after = (
            _left(result, share if key == removed else 0.0) for key, result in self._scored.items()
        )
        return _gained(self._defect, [result for result in after if result is not None])


def _gained(before: float, after: list[BiomarkerResult]) -> float:
    return round(max(0.0, score_file(after)[0]["defect"] - before), 3)


def structure_freed(findings: Iterable[Any], removed: Removal) -> float:
    """Code-shape deduction the removal frees, for a caller that models the
    history half itself."""
    before, after = _lifted(findings, removed)
    return round(max(0.0, _structure(before) - _structure(after)), 3)


def _structure(results: list[BiomarkerResult]) -> float:
    _, deductions = score_file(results)
    return sum(
        d
        for r, d in zip(results, deductions, strict=True)
        if biomarker_category(r.biomarker_type) != HISTORY_CATEGORY
    )


def _lifted(
    findings: Iterable[Any], removed: Removal
) -> tuple[list[BiomarkerResult], list[BiomarkerResult]]:
    """The file's scored findings as the scorer takes them, before and after."""
    shares = {id(f): min(max(share, 0.0), 1.0) for f, share in removed}
    before: list[BiomarkerResult] = []
    after: list[BiomarkerResult] = []
    for f in filter(_is_scored, findings):
        result = as_biomarker_result(f)
        before.append(result)
        left = _left(result, shares.get(id(f), 0.0))
        if left is not None:
            after.append(left)
    return before, after


def _is_scored(finding: Any) -> bool:
    # Governance is written by a later pass that deducts nothing
    # (``history_refresh``); an advisory row deducts nothing, and the scorer
    # here has no language.
    return not (
        field(finding, "biomarker_type", "") in GOVERNANCE_BIOMARKERS
        or not counts_in_score(finding)
        or finding_is_advisory(finding)
    )


def _left(result: BiomarkerResult, share: float) -> BiomarkerResult | None:
    """*result* after a removal of *share* of it, ``None`` when nothing is left."""
    if share <= 0:
        return result
    return _shrunk(result, 1.0 - share) if share < 1.0 else None


def _shrunk(result: BiomarkerResult, keep: float) -> BiomarkerResult:
    """*result* with *keep* of its base deduction, critical scaling applied first."""
    base = result.deduction
    if base is None:
        base = continuous_base(
            result.biomarker_type,
            severity_deduction(result.severity),
            result.severity == Severity.CRITICAL,
            result.details,
        )
    return replace(result, deduction=base * keep)
