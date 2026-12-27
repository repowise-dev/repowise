"""Public dataclasses for the cost estimator."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class PageTypePlan:
    """Count of pages to generate for a given page type."""

    page_type: str
    count: int
    level: int
    # file_page only: ``(glob, documented, eligible)`` per folder-coverage rule.
    folder_coverage: list[tuple[str, int, int]] = field(default_factory=list)
    # Of ``count``, the pages rendered from facts with no model call (an
    # onboarding slot marked deterministic). Structural types are free whole.
    free: int = 0
    # Optional per-page size hints used by cold-start heuristics so a plan of
    # small modules is priced below a plan of large ones. ``None`` preserves
    # the unscaled baseline heuristic for callers without size signals.
    avg_files_per_page: float | None = None
    avg_symbols_per_page: float | None = None

    @property
    def model_count(self) -> int:
        """Pages of this type a model writes."""
        from .estimator import STRUCTURAL_PAGE_TYPES

        return 0 if self.page_type in STRUCTURAL_PAGE_TYPES else self.count - self.free


@dataclass
class CostRange:
    """Low / median / high cost estimate.

    The median is the best single point estimate. ``low`` and ``high``
    bracket the typical variance observed in real runs (roughly ±25%
    when only heuristics are used; tighter when telemetry calibration
    is available).
    """

    low: float
    median: float
    high: float


@dataclass
class CostEstimate:
    """Estimated cost for a generation run."""

    plans: list[PageTypePlan] = field(default_factory=list)
    total_pages: int = 0
    estimated_input_tokens: int = 0
    estimated_output_tokens: int = 0
    estimated_cost_usd: float = 0.0
    provider_name: str = ""
    model_name: str = ""
    # Range output — median equals ``estimated_cost_usd`` for backwards
    # compatibility with existing callers.
    cost_range: CostRange | None = None
    # True when the estimate was calibrated against historical
    # ``wiki_pages`` rows for this repo (tighter than heuristics alone).
    is_calibrated: bool = False
    # Embedding is part of the bill: ``estimated_cost_usd`` and the range
    # include it. Empty ``embedder`` means the caller did not price it.
    embedder: str = ""
    estimated_embedding_tokens: int = 0
    embedding_cost_usd: float = 0.0
