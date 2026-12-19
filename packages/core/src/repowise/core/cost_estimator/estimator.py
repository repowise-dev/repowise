"""Cost orchestration — combines plans + heuristics/telemetry + pricing."""

from __future__ import annotations

from pathlib import Path

from .calibration import load_telemetry_averages
from .heuristics import (
    HEURISTIC_VARIANCE,
    heuristic_tokens,
    model_profile,
    sized_tokens,
)
from .pricing import lookup_cost, lookup_embedding_cost
from .types import CostEstimate, CostRange, PageTypePlan

# Page types rendered from structure. They make no provider call, so they cost
# zero tokens however many are produced. Checked before telemetry, because a
# repo indexed before this change carries historical LLM averages for these
# types that would otherwise price free pages as if a model still wrote them.
STRUCTURAL_PAGE_TYPES = frozenset(
    {"file_page", "symbol_spotlight", "api_contract", "infra_page", "scc_page"}
)


def _tokens_per_page(
    page_type: str,
    *,
    telemetry: dict[str, tuple[float, float]],
) -> tuple[float, float]:
    """Return ``(input, output)`` tokens for *page_type*.

    Structural types cost nothing. For the rest, prefer telemetry averages when
    available (they reflect this repo's actual prompt sizes) and fall back to
    heuristics for fresh repos and unknown page types.
    """
    if page_type in STRUCTURAL_PAGE_TYPES:
        return (0.0, 0.0)
    if page_type in telemetry:
        return telemetry[page_type]
    return heuristic_tokens(page_type)


def _plan_tokens(
    plan: PageTypePlan,
    *,
    telemetry: dict[str, tuple[float, float]],
    factors: tuple[float, float],
) -> tuple[float, float]:
    in_factor, out_factor = factors
    uncalibrated = plan.page_type not in STRUCTURAL_PAGE_TYPES and plan.page_type not in telemetry
    if plan.sizes and uncalibrated:
        plan_input = 0.0
        plan_output = 0.0
        for size in plan.sizes:
            size_in, size_out = sized_tokens(plan.page_type, size)
            plan_input += size_in * in_factor
            plan_output += size_out * out_factor
        return plan_input, plan_output
    inp, out = _tokens_per_page(plan.page_type, telemetry=telemetry)
    if uncalibrated:
        inp *= in_factor
        out *= out_factor
    return inp * plan.model_count, out * plan.model_count


def estimate_cost(
    plans: list[PageTypePlan],
    provider_name: str,
    model_name: str,
    *,
    repo_path: Path | str | None = None,
    embedder: str | None = None,
    embedding_model: str | None = None,
) -> CostEstimate:
    """Estimate token counts and USD cost from a generation plan.

    When ``repo_path`` points to a repo with prior generation telemetry
    in ``.repowise/wiki.db``, the estimate is calibrated against the
    actual averages from that repo. Otherwise the static heuristics in
    :mod:`heuristics` are used and a wider variance bracket is reported.

    With *embedder*, every planned page is also priced for embedding.
    """
    telemetry: dict[str, tuple[float, float]] = {}
    if repo_path is not None:
        telemetry = load_telemetry_averages(repo_path)
    is_calibrated = bool(telemetry)

    total_pages = sum(p.count for p in plans)
    total_input = 0.0
    total_output = 0.0
    in_factor, out_factor = model_profile(model_name)

    for plan in plans:
        plan_input, plan_output = _plan_tokens(
            plan, telemetry=telemetry, factors=(in_factor, out_factor)
        )
        total_input += plan_input
        total_output += plan_output

    # An unpriced model is estimated as free; the CLI gate has always done so.
    input_rate, output_rate = lookup_cost(model_name) or (0.0, 0.0)
    median_cost = (total_input / 1000) * input_rate + (total_output / 1000) * output_rate

    embed_tokens, embed_cost = _embedding_cost(total_pages, embedder, embedding_model)
    median_cost += embed_cost

    # Tighter variance when telemetry calibrated us; wider for cold-start.
    variance = 0.10 if is_calibrated else HEURISTIC_VARIANCE
    cost_range = CostRange(
        low=median_cost * (1.0 - variance),
        median=median_cost,
        high=median_cost * (1.0 + variance),
    )

    return CostEstimate(
        plans=plans,
        total_pages=total_pages,
        estimated_input_tokens=int(total_input),
        estimated_output_tokens=int(total_output),
        estimated_cost_usd=median_cost,
        provider_name=provider_name,
        model_name=model_name,
        cost_range=cost_range,
        is_calibrated=is_calibrated,
        embedder=embedder or "",
        estimated_embedding_tokens=embed_tokens,
        embedding_cost_usd=embed_cost,
    )


#: The page type of the first-look report's one model call.
FIRST_LOOK_CALL_TYPE = "first_look"


def estimate_first_look_cost(provider_name: str, model_name: str) -> CostEstimate:
    """What the first-look report's one model call costs on *model_name*.

    One call of a fixed size: the report caps every section, so a bigger repo
    sends the same amount.
    """
    plan = PageTypePlan(page_type=FIRST_LOOK_CALL_TYPE, count=1, level=0)
    return estimate_cost([plan], provider_name, model_name)


def _embedding_cost(pages: int, embedder: str | None, model: str | None) -> tuple[int, float]:
    """``(tokens, usd)`` to embed *pages* pages, priced at the per-input cap.

    Ceiling: every page is counted at the embed cap (about 4 characters per
    token), so this over-estimates; pages run shorter. Upgrade path: average
    the stored page lengths when a prior index exists.
    """
    if not embedder or not pages:
        return 0, 0.0
    from repowise.core.persistence.vector_store._base import embed_text_max_chars

    tokens = pages * (embed_text_max_chars() // 4)
    rate = lookup_embedding_cost(embedder, model) or 0.0
    return tokens, (tokens / 1000) * rate
