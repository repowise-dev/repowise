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

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .types import ModuleSize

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
    # One change summary: title, message, file list, facts and a capped diff.
    "change_summary": (2_500, 400),
}


# Variance bracket used to derive the low/high range. Plus/minus 25%
# captures roughly one standard deviation of observed variance in mixed
# real-world generation runs.
HEURISTIC_VARIANCE = 0.25


def heuristic_tokens(page_type: str) -> tuple[int, int]:
    """Return ``(input, output)`` tokens for *page_type*; safe default."""
    return _TOKEN_HEURISTICS.get(page_type, (10_000, 3_000))


_MODEL_PROFILES: dict[str, tuple[float, float]] = {
    "claude-": (1.5, 1.75),
    "gpt-5.6-luna": (1.0, 0.45),
}


def model_profile(model: str) -> tuple[float, float]:
    name = model.rsplit("/", 1)[-1].lower()
    matches = [prefix for prefix in _MODEL_PROFILES if name.startswith(prefix)]
    if not matches:
        return (1.0, 1.0)
    return _MODEL_PROFILES[max(matches, key=len)]


_FRAME_IN = 9_000


def sized_tokens(page_type: str, size: ModuleSize) -> tuple[int, int]:
    if page_type != "module_page":
        return heuristic_tokens(page_type)
    from repowise.core.generation.context.module_facts import module_budget

    cap_in, flat_out = _TOKEN_HEURISTICS["module_page"]
    excerpt_cap = module_budget(size.files, size.own_files, True).excerpt_tokens
    inp = _FRAME_IN + min(excerpt_cap, size.own_source_bytes // 4)
    return min(inp, cap_in), flat_out
