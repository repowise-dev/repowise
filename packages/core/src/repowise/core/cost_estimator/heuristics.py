"""Per-page-type token heuristics.

These default averages were recalibrated after observing a real run on
the repowise repo where the prior estimate (4000/2500 per ``file_page``)
was ~5-8× under-estimating actual input tokens. Real pages include the
full Jinja2-rendered context: file path + symbol signatures + imports +
exports + source snippet + dep summaries + RAG context + git metadata.

The estimator prefers SQLite telemetry when available
(see :mod:`calibration`); these heuristics are the cold-start fallback.
"""

from __future__ import annotations

# (input_tokens, output_tokens) per page. Heuristics that bias slightly
# high — better to over-estimate cost than surprise the user with a
# bill that's an order of magnitude over the quote.
_TOKEN_HEURISTICS: dict[str, tuple[int, int]] = {
    "api_contract": (8_000, 3_000),
    "symbol_spotlight": (8_000, 2_500),
    "file_page": (25_000, 5_000),
    "module_page": (45_000, 6_000),
    "repo_overview": (30_000, 5_000),
    "infra_page": (4_000, 2_000),
    "onboarding": (15_000, 3_500),
    # Fourteen steps, five of them with source excerpts, and a 700-word page.
    "flow_page": (9_000, 2_500),
    # One decision-extraction call: a batch of commits, PR bodies or comments.
    "decision_call": (5_000, 2_500),
    # The one first-look report call: capped sections of facts, about 30 short
    # paragraphs back, plus low-effort thinking counted as output.
    "first_look": (8_000, 3_500),
}


# Variance bracket used to derive the low/high range. Plus/minus 25%
# captures roughly one standard deviation of observed variance in mixed
# real-world generation runs.
HEURISTIC_VARIANCE = 0.25


# Cold-start reference sizes representing the large repowise modules and repo
# that ``_TOKEN_HEURISTICS`` were calibrated against. Pages smaller than the
# reference scale down (floored at ``_MIN_SIZE_SCALE`` to cover fixed prompt
# framing and minimum output); pages at or above keep the baseline heuristic.
# Fixed-size call types (``first_look``, ``decision_call``) are omitted so
# they never scale with module or repo size.
_REFERENCE_FILES_PER_PAGE: dict[str, float] = {
    "module_page": 20.0,
    "repo_overview": 120.0,
    "onboarding": 120.0,
}
_REFERENCE_SYMBOLS_PER_PAGE: dict[str, float] = {
    "module_page": 200.0,
    "repo_overview": 1_200.0,
    "onboarding": 1_200.0,
}
_MIN_SIZE_SCALE = 0.25


def _size_scale(
    page_type: str,
    avg_files: float | None,
    avg_symbols: float | None,
) -> float:
    """Scale factor in ``[_MIN_SIZE_SCALE, 1.0]`` from module/repo size.

    Uses the larger of the file-count and symbol-count ratios so a single
    large file with many symbols is never under-quoted as tiny. Returns
    ``1.0`` when *page_type* has no reference size or no size signal is given.
    """
    ref_files = _REFERENCE_FILES_PER_PAGE.get(page_type)
    ref_symbols = _REFERENCE_SYMBOLS_PER_PAGE.get(page_type)
    if ref_files is None and ref_symbols is None:
        return 1.0

    ratios: list[float] = []
    if ref_files is not None and avg_files is not None:
        ratios.append(max(0.0, avg_files) / ref_files)
    if ref_symbols is not None and avg_symbols is not None:
        ratios.append(max(0.0, avg_symbols) / ref_symbols)
    if not ratios:
        return 1.0

    return min(1.0, max(_MIN_SIZE_SCALE, max(ratios)))


def heuristic_tokens(
    page_type: str,
    *,
    avg_files: float | None = None,
    avg_symbols: float | None = None,
) -> tuple[int, int]:
    """Return ``(input, output)`` tokens for *page_type*; safe default.

    When *avg_files* or *avg_symbols* is supplied for a scalable model-written
    type, the cold-start baseline is scaled down proportionally (floored at
    ``_MIN_SIZE_SCALE``). Omitting both returns the unscaled baseline.
    """
    inp, out = _TOKEN_HEURISTICS.get(page_type, (10_000, 3_000))
    scale = _size_scale(page_type, avg_files, avg_symbols)
    if scale == 1.0:
        return (inp, out)
    return (round(inp * scale), round(out * scale))
