"""Repo-relative normalization of change-risk scores.

The raw :func:`change_risk.score_change` value is an offline-calibrated
0-10 model score, anchored to a single-commit corpus — which makes its
high/moderate/low *banding* portable only across repos whose typical commit
resembles that corpus. On a repo whose median commit is large, the diff-size
feature (``la``) dominates and the absolute band skews high (two-thirds of
commits reading "high" was measured on this very repo). The *ranking* is sound;
the absolute band is not.

This module normalizes a score **against the repo's own distribution** so the
surface can show a portable, honest signal: where a commit sits relative to the
rest of the repo's history. The raw score stays the stored source of truth; we
re-bucket only for display.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections.abc import Sequence
from dataclasses import dataclass

from ..risk_semantics import (
    REVIEW_PRIORITY_HIGH_PERCENTILE,
    REVIEW_PRIORITY_MODERATE_PERCENTILE,
)

# Tercile cut points on the repo-relative percentile (0-100). A commit in the
# top third of its repo's risk distribution is the review-priority tier.
_HIGH_PCT = REVIEW_PRIORITY_HIGH_PERCENTILE
_MODERATE_PCT = REVIEW_PRIORITY_MODERATE_PERCENTILE
#: Fewest sampled scores a change is ranked against. Below it a percentile says
#: too little to mean anything, so the change stays unranked.
MIN_RANK_SAMPLE = 8

_PRIORITY_CLASSIFICATIONS = {
    "low": "Below typical",
    "moderate": "Typical",
    "high": "Elevated",
}


def review_priority_classification(priority: str | None) -> str | None:
    """Return the human-facing label for a repo-relative review priority."""
    return _PRIORITY_CLASSIFICATIONS.get(priority) if priority is not None else None


def review_priority_band(percentile: float) -> str:
    """The tercile of a 0-100 repo-relative percentile: ``high`` | ``moderate`` | ``low``."""
    if percentile >= _HIGH_PCT:
        return "high"
    if percentile >= _MODERATE_PCT:
        return "moderate"
    return "low"


@dataclass
class RiskNormalizer:
    """Maps a raw change-risk score to its rank within one repo's distribution.

    Built once per request from the repo's full set of stored commit scores
    (bounded by the indexer's ``commit_limit``, so cheap to hold in memory).
    """

    scores: list[float]  # sorted ascending, ``None``/missing dropped

    @classmethod
    def from_scores(cls, scores: list[float | None]) -> RiskNormalizer:
        clean = sorted(float(s) for s in scores if s is not None)
        return cls(scores=clean)

    @property
    def count(self) -> int:
        return len(self.scores)

    def percentile(self, score: float | None) -> float:
        """Mid-rank percentile (0-100) of *score* within the repo distribution.

        Ties share the average rank, so identical scores get one percentile and
        the busiest repos don't pin every commit to 100. Returns 0.0 when there
        is no distribution to rank against.
        """
        n = len(self.scores)
        if n == 0 or score is None:
            return 0.0
        below = bisect_left(self.scores, score)
        equal = bisect_right(self.scores, score) - below
        return 100.0 * (below + 0.5 * equal) / n

    def cut(self, pct: float) -> float | None:
        """Lowest score whose percentile reaches *pct*, or ``None`` if none does.

        The inverse of :meth:`percentile` — lets a display surface draw the
        tercile boundaries on the *raw score* axis, where the distribution has
        shape (percentile ranks are uniform by construction, so a histogram of
        them says nothing).

        Defined by searching the scores rather than indexing at ``n * pct``, so
        ``priority(cut(p))`` is exactly the band at ``p``. Mid-rank percentiles
        pull tied runs *below* their positional index, and a chart that colours
        bins by comparing against the cut would otherwise disagree with the
        per-commit priority on the boundary bin.

        ``None`` when no score reaches *pct* — a fully tied repo has no
        elevated band, and the caller should draw no line rather than a
        misleading one.
        """
        lo, hi = 0, len(self.scores) - 1
        found: float | None = None
        while lo <= hi:  # percentile is monotone in score, so binary search
            mid = (lo + hi) // 2
            if self.percentile(self.scores[mid]) >= pct:
                found = self.scores[mid]
                hi = mid - 1
            else:
                lo = mid + 1
        return found

    @property
    def moderate_cut(self) -> float | None:
        """Score at the low/moderate boundary."""
        return self.cut(_MODERATE_PCT)

    @property
    def high_cut(self) -> float | None:
        """Score at the moderate/high boundary — the review-priority line."""
        return self.cut(_HIGH_PCT)

    def priority(self, score: float | None) -> str:
        """Repo-relative review priority: ``high`` | ``moderate`` | ``low``.

        Derived from the repo-relative percentile (terciles), NOT the absolute
        model-score band — so two-thirds of commits can never all read "high".
        """
        if score is None or not self.scores:
            return "low"
        return review_priority_band(self.percentile(score))

    def rank(
        self, score: float | None, *, min_sample: int = MIN_RANK_SAMPLE
    ) -> tuple[float | None, str | None]:
        """``(percentile, priority)`` of *score*, or ``(None, None)`` when unranked.

        A change is unranked when it has no score, or when fewer than
        *min_sample* scores were sampled: an honest "no cohort to rank against"
        rather than a percentile from too little history. Every surface that
        ranks one change goes through here, so the same change gets the same
        priority everywhere; a caller with its own cohort floor passes
        *min_sample*.
        """
        if score is None or self.count < min_sample:
            return None, None
        return self.percentile(score), self.priority(score)


#: How many earlier commits a stored commit ranks against: the depth of a live
#: change's baseline sample (``score_live_change``'s default ``baseline``), so a
#: commit row and ``repowise risk <sha>`` rank against the same span of history.
STORED_RANK_WINDOW = 200


def ranks_before(
    history: Sequence[tuple[str, float]],
    *,
    window: int = STORED_RANK_WINDOW,
    min_sample: int = MIN_RANK_SAMPLE,
) -> dict[str, tuple[float | None, str | None]]:
    """Each stored commit's percentile and priority among the commits before it.

    *history* is ``(sha, score)`` oldest first. A commit ranks against the
    *window* scored commits that precede it, never itself or anything after it,
    so its rank is fixed once it is indexed and does not move as later commits
    land. Fewer than *min_sample* earlier commits leaves it unranked,
    ``(None, None)``, by the same floor :meth:`RiskNormalizer.rank` applies to
    a live change.

    One sliding sorted window over the whole history, so ranking every stored
    row costs about ``len(history) * window`` element moves.
    """
    ranks: dict[str, tuple[float | None, str | None]] = {}
    earlier: list[float] = []  # sorted; the window before the current commit
    for i, (sha, score) in enumerate(history):
        ranks[sha] = RiskNormalizer(scores=earlier).rank(score, min_sample=min_sample)
        insort(earlier, score)
        if len(earlier) > window:
            del earlier[bisect_left(earlier, history[i - window][1])]
    return ranks
