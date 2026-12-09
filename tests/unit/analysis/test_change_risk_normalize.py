"""Repo-relative change-risk normalization (RiskNormalizer)."""

from __future__ import annotations

import pytest

from repowise.core.analysis.change_risk import (
    MIN_RANK_SAMPLE,
    RiskNormalizer,
    ranks_before,
    review_priority_band,
    review_priority_classification,
)


def test_empty_distribution_is_low_zero() -> None:
    n = RiskNormalizer.from_scores([])
    assert n.count == 0
    assert n.percentile(5.0) == 0.0
    assert n.priority(5.0) == "low"


def test_none_score_is_neutral() -> None:
    n = RiskNormalizer.from_scores([1.0, 2.0, 3.0])
    assert n.percentile(None) == 0.0
    assert n.priority(None) == "low"


def test_none_values_dropped_from_distribution() -> None:
    n = RiskNormalizer.from_scores([1.0, None, 3.0, None])
    assert n.count == 2


def test_midrank_percentile_orders_monotonically() -> None:
    n = RiskNormalizer.from_scores([0.0, 2.0, 4.0, 6.0, 8.0, 10.0])
    # The lowest score sits below the middle; the top score near the ceiling.
    assert n.percentile(0.0) < n.percentile(6.0) < n.percentile(10.0)
    assert n.percentile(10.0) > 90.0
    assert n.percentile(0.0) < 10.0


def test_ties_share_one_percentile() -> None:
    # Heavy clustering (the skew case): everything equal -> all mid-ranked at 50,
    # so the absolute "high" band can't fire on the whole repo.
    n = RiskNormalizer.from_scores([7.0] * 10)
    assert n.percentile(7.0) == 50.0
    assert n.priority(7.0) == "moderate"


def test_priority_terciles() -> None:
    n = RiskNormalizer.from_scores([float(i) for i in range(1, 10)])  # 1..9
    # Bottom third low, middle moderate, top third high.
    assert n.priority(1.0) == "low"
    assert n.priority(5.0) == "moderate"
    assert n.priority(9.0) == "high"


@pytest.mark.parametrize(
    ("percentile", "band"),
    [
        (0.0, "low"),
        (33.0, "low"),
        (100.0 / 3.0, "moderate"),
        (66.0, "moderate"),
        (200.0 / 3.0, "high"),
        (100.0, "high"),
    ],
)
def test_band_terciles(percentile: float, band: str) -> None:
    assert review_priority_band(percentile) == band


def test_rank_needs_the_minimum_sample() -> None:
    short = RiskNormalizer.from_scores([float(i) for i in range(MIN_RANK_SAMPLE - 1)])
    assert short.rank(3.0) == (None, None)
    full = RiskNormalizer.from_scores([float(i) for i in range(MIN_RANK_SAMPLE)])
    assert full.rank(7.0) == (full.percentile(7.0), "high")
    # A caller with its own cohort floor passes it.
    assert full.rank(7.0, min_sample=MIN_RANK_SAMPLE + 1) == (None, None)
    assert short.rank(3.0, min_sample=2)[1] is not None


def test_rank_leaves_a_missing_score_unranked() -> None:
    n = RiskNormalizer.from_scores([float(i) for i in range(20)])
    assert n.rank(None) == (None, None)


def test_priority_is_repo_relative_not_absolute() -> None:
    # A repo whose commits are ALL high-absolute-risk: the top still reads
    # "high" but the bottom reads "low" — the band is portable.
    n = RiskNormalizer.from_scores([8.0, 8.2, 8.4, 8.6, 8.8, 9.0])
    assert n.priority(8.0) == "low"
    assert n.priority(9.0) == "high"


def test_cut_is_empty_on_empty_distribution() -> None:
    n = RiskNormalizer.from_scores([])
    assert n.cut(50.0) is None
    assert n.moderate_cut is None
    assert n.high_cut is None


@pytest.mark.parametrize(
    "scores",
    [
        [float(i) for i in range(1, 10)],  # small and evenly spaced
        [i / 7 for i in range(71)],  # dense, so mid-rank ties bite
        [8.0, 8.2, 8.4, 8.6, 8.8, 9.0],  # narrow band, all high-absolute
        [3.0, 3.0, 3.0, 7.0, 7.0, 7.0],  # heavy ties either side of the cut
    ],
)
def test_cuts_agree_with_priority_banding(scores: list[float]) -> None:
    # A chart draws the cuts and colours each bin by comparing against them.
    # If that comparison disagreed with priority() for even one score, a bar
    # and the row pill for the same commit would contradict each other.
    n = RiskNormalizer.from_scores(scores)
    assert n.moderate_cut is not None and n.high_cut is not None
    assert n.moderate_cut <= n.high_cut
    for s in scores:
        expected = (
            "high" if s >= n.high_cut else "moderate" if s >= n.moderate_cut else "low"
        )
        assert n.priority(s) == expected, s


def test_no_cut_when_every_score_ties() -> None:
    # Nothing reaches the top tercile, so there is no elevated line to draw.
    n = RiskNormalizer.from_scores([7.0] * 10)
    assert n.high_cut is None


def test_review_priority_classification() -> None:
    assert review_priority_classification("low") == "Below typical"
    assert review_priority_classification("moderate") == "Typical"
    assert review_priority_classification("high") == "Elevated"
    assert review_priority_classification(None) is None


def test_ranks_before_reads_only_earlier_commits() -> None:
    ranks = ranks_before([("a", 1.0), ("b", 3.0), ("c", 2.0), ("d", 3.0)], min_sample=1)

    assert ranks["a"] == (None, None)  # nothing before the first commit
    assert ranks["b"] == (100.0, "high")
    assert ranks["c"] == (50.0, "moderate")  # above 1.0, below 3.0
    # A tie with an earlier commit counts half, as RiskNormalizer ranks ties.
    assert ranks["d"] == (pytest.approx(250 / 3), "high")


def test_ranks_before_keeps_the_live_rank_floor() -> None:
    history = [(str(i), float(i)) for i in range(MIN_RANK_SAMPLE + 1)]

    ranks = ranks_before(history)

    assert all(ranks[str(i)] == (None, None) for i in range(MIN_RANK_SAMPLE))
    assert ranks[str(MIN_RANK_SAMPLE)] == (100.0, "high")


def test_ranks_before_slides_its_window() -> None:
    # With a window of two, the 9.0 three commits back no longer counts.
    ranks = ranks_before([("a", 9.0), ("b", 1.0), ("c", 2.0), ("d", 3.0)], window=2, min_sample=1)

    assert ranks["c"][0] == RiskNormalizer.from_scores([9.0, 1.0]).percentile(2.0)
    assert ranks["d"] == (100.0, "high")
