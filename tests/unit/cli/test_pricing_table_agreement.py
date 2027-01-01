"""The quoted estimate and the live counter must price a model the same way.

The pre-run estimate ("$1.19 - $1.98, median $1.59") comes from
``cost_estimator/pricing.py``, in USD per **1K** tokens. The live counter that
ticks up during the run comes from ``generation/cost_tracker.py``, in USD per
**1M** tokens. Two hand-maintained tables in different units, feeding two
numbers a user compares directly, is a 1000x error waiting for someone to add a
row to one of them.

The tables agree today. This is the guard that says so, because the failure
mode is silent: an estimate that is wrong by three orders of magnitude still
renders as a plausible dollar figure, and it is shown *before* the user commits
to spending.

Only models present in both tables are compared. Each deliberately carries rows
the other does not — the estimator prices what an index plan can select, the
tracker prices what a session transcript can report — and requiring identical
membership would be a different, unwanted constraint.
"""

from __future__ import annotations

import pytest

from repowise.core.cost_estimator.pricing import _COST_TABLE_EXACT, lookup_cost
from repowise.core.generation.cost_tracker import _PRICING, get_model_pricing

_SHARED_MODELS = sorted(set(_COST_TABLE_EXACT) & set(_PRICING))


def test_the_two_tables_actually_overlap() -> None:
    """Otherwise the parametrised test below would vacuously pass on zero cases."""
    assert len(_SHARED_MODELS) >= 5, _SHARED_MODELS


@pytest.mark.parametrize("model", _SHARED_MODELS)
def test_estimate_and_live_counter_price_a_model_identically(model: str) -> None:
    """Per-1K x 1000 must equal per-MTok, for both directions of the bill."""
    est_input, est_output = lookup_cost(model)
    live = get_model_pricing(model)

    assert est_input * 1000 == pytest.approx(live["input"]), (
        f"{model}: estimate says ${est_input * 1000:.4f}/MTok input, "
        f"live counter says ${live['input']:.4f}/MTok"
    )
    assert est_output * 1000 == pytest.approx(live["output"]), (
        f"{model}: estimate says ${est_output * 1000:.4f}/MTok output, "
        f"live counter says ${live['output']:.4f}/MTok"
    )


def test_the_default_model_is_priced_by_both() -> None:
    """The one model almost every run actually uses.

    A default that only one table knows is the case where the mismatch reaches
    the most users, so it is asserted by name rather than left to the overlap.
    """
    import inspect

    from repowise.core.providers.llm.openai import OpenAIProvider

    # Read from the constructor signature rather than repeating the name, so
    # bumping the default (as #1594 did) fails here instead of silently
    # pricing the new default off the fallback tier.
    default = inspect.signature(OpenAIProvider.__init__).parameters["model"].default
    assert isinstance(default, str) and default

    assert default in _COST_TABLE_EXACT, f"{default} missing from the estimator table"
    assert default in _PRICING, f"{default} missing from the live cost table"


# Router slugs name a point release with a dot where our tables use a dash, so
# the exact row was missed and the family prefix answered instead. For Haiku
# that prefix is $1/$5, ten times the real $0.10/$0.50.
_DOTTED_CLAUDE_IDS = [
    "claude-haiku-5.5",
    "claude-sonnet-5.5",
    "claude-opus-5.6",
    "claude-fable-5.2",
]


@pytest.mark.parametrize("model", _DOTTED_CLAUDE_IDS)
def test_a_dotted_claude_id_prices_as_its_dashed_row(model: str) -> None:
    dashed = model.replace(".", "-")
    assert lookup_cost(model) == lookup_cost(dashed), model
    assert get_model_pricing(model) == get_model_pricing(dashed), model


@pytest.mark.parametrize("model", _DOTTED_CLAUDE_IDS)
def test_a_routed_dotted_claude_id_prices_as_its_dashed_row(model: str) -> None:
    """The same id behind the vendor prefix a router puts in front of it."""
    routed, dashed = f"anthropic/{model}", model.replace(".", "-")
    assert lookup_cost(routed) == lookup_cost(dashed), routed
    assert get_model_pricing(routed) == get_model_pricing(dashed), routed


def test_a_dotted_id_does_not_land_on_the_family_rate() -> None:
    """The regression itself: $1/$5 for a model that bills $0.10/$0.50."""
    assert get_model_pricing("anthropic/claude-haiku-5.5") == {"input": 0.1, "output": 0.5}
    assert lookup_cost("anthropic/claude-haiku-5.5") == (0.0001, 0.0005)


def test_fable_5_and_5_1_have_a_row() -> None:
    """Fable 5 and 5.1 are $10/$50 and were absent, which priced them as nothing."""
    for suffix in ("5", "5-1"):
        model = f"claude-fable-{suffix}"
        assert get_model_pricing(model) == {"input": 10.0, "output": 50.0}, model
        assert lookup_cost(model) == (0.01, 0.05), model
