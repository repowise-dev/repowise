"""Pricing-table lookups for the cost tracker.

Regression guard for the nano tier: an unlisted model silently falls back to
the Sonnet-tier default rate, which overstates a cheap indexing run by ~40x.
"""

from __future__ import annotations

import pytest

from repowise.core.cost_estimator.pricing import lookup_cost
from repowise.core.generation.cost_tracker import (
    _FALLBACK_PRICING,
    _family_pricing,
    get_model_pricing,
    resolve_model_pricing,
)
from repowise.core.providers.llm.specs import PROVIDER_SPECS


def test_nano_models_priced_at_nano_rate_not_fallback() -> None:
    # Each generation is priced from its own published rate; what matters is
    # that neither lands on the Sonnet-tier fallback.
    for model, expected in (
        ("gpt-5-nano", {"input": 0.05, "output": 0.40}),
        ("gpt-5.4-nano", {"input": 0.20, "output": 1.25}),
    ):
        pricing = get_model_pricing(model)
        assert pricing == expected
        assert pricing != _FALLBACK_PRICING


def test_luna_priced_from_its_own_row_not_the_gpt5_flagship_tier() -> None:
    """This model's failure mode is over-pricing, not the fallback.

    ``gpt-5.6-luna`` carries no "nano"/"mini" qualifier, so with no exact row
    ``_family_pricing``'s gpt-5 branch prices it at the flagship $2.50/$15,
    12.5x over on output, and nowhere near ``_FALLBACK_PRICING``, so the usual
    "not the fallback" assertion would pass while the number was wrong. Assert
    the exact published rate instead.
    """
    assert get_model_pricing("gpt-5.6-luna") == {"input": 0.20, "output": 1.20}


@pytest.mark.parametrize(
    "model",
    [
        model
        for name in ("openai", "anthropic", "gemini", "deepseek", "openrouter")
        for model in PROVIDER_SPECS[name].models
    ],
)
def test_every_listed_paid_model_has_a_rate_in_both_tables(model: str) -> None:
    """A picker model missing from a table estimates as free and records the fallback."""
    rates = lookup_cost(model)
    assert rates is not None and rates != (0.0, 0.0)
    assert resolve_model_pricing(model) is not None


def test_unknown_model_still_falls_back() -> None:
    assert get_model_pricing("totally-made-up-model-9000") == _FALLBACK_PRICING


def test_subscription_cli_models_are_zero_cost() -> None:
    """A Claude subscription is not metered API spend in the runtime ledger."""
    for model in (
        "codex_cli/gpt-5.5",
        "claude_cli/claude-haiku-4-5",
        "opencode/anthropic/claude-sonnet-4-6",
    ):
        assert get_model_pricing(model) == {"input": 0.0, "output": 0.0}


def test_dated_opus_variant_prices_at_opus_tier_not_sonnet_fallback() -> None:
    # An Opus session id the exact table misses (dated / future point release)
    # must resolve to the Opus tier, not the Sonnet-priced fallback — otherwise
    # an Opus user's savings are undercounted ~5x.
    for model in ("claude-opus-4-8-20260514", "claude-opus-4-9", "claude-opus-5"):
        pricing = get_model_pricing(model)
        assert pricing == {"input": 5.0, "output": 25.0}
        assert pricing != _FALLBACK_PRICING


def test_family_prefix_covers_sonnet_and_haiku_variants() -> None:
    # Sonnet's tier is byte-identical to _FALLBACK_PRICING, so assert the family
    # matcher actually resolved it rather than the value alone.
    assert _family_pricing("claude-sonnet-4-9") == {"input": 3.0, "output": 15.0}
    assert _family_pricing("totally-made-up-model-9000") is None
    assert get_model_pricing("claude-haiku-5") == {"input": 1.0, "output": 5.0}


def test_haiku_5_5_is_priced_below_the_haiku_family_rate() -> None:
    assert get_model_pricing("claude-haiku-5-5") == {"input": 0.1, "output": 0.5}


def test_gpt5_variants_resolve_by_tier_qualifier() -> None:
    assert get_model_pricing("gpt-5.5-nano") == {"input": 0.20, "output": 1.25}
    assert get_model_pricing("gpt-5.5-mini") == {"input": 0.75, "output": 4.50}
    # A plain future gpt-5 variant gets the base GPT-5 tier, not the fallback.
    assert get_model_pricing("gpt-5.5") == {"input": 2.50, "output": 15.0}


async def test_cost_tracker_record_unknown_model_does_not_charge_fallback() -> None:
    from repowise.core.generation.cost_tracker import CostTracker

    tracker = CostTracker()
    cost = await tracker.record(
        model="qwen2.5-coder-32b-instruct",
        input_tokens=60_000,
        output_tokens=12_500,
        operation="doc_generation",
    )

    assert cost == 0.0
    assert tracker.session_cost == 0.0
    assert tracker.session_tokens == 72_500
    assert tracker.has_unknown_pricing is True
    assert tracker.unpriced_calls == 1


async def test_cost_tracker_record_local_and_known_models_remain_known() -> None:
    from repowise.core.generation.cost_tracker import CostTracker

    tracker = CostTracker()
    local_cost = await tracker.record(
        model="ollama/qwen3:8b",
        input_tokens=10_000,
        output_tokens=2_000,
        operation="doc_generation",
    )
    assert local_cost == 0.0
    assert tracker.has_unknown_pricing is False

    known_cost = await tracker.record(
        model="claude-sonnet-4-6",
        input_tokens=10_000,
        output_tokens=2_000,
        operation="doc_generation",
    )
    expected = (10_000 * 3.0 + 2_000 * 15.0) / 1_000_000
    assert known_cost == pytest.approx(expected)
    assert tracker.session_cost == pytest.approx(expected)
    assert tracker.session_tokens == 24_000
    assert tracker.has_unknown_pricing is False


def test_costs_command_shows_price_unknown_and_partial_total(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import json
    from pathlib import Path

    from click.testing import CliRunner
    from repowise.cli.commands import costs_cmd
    from repowise.cli.commands.costs_cmd import costs_command
    from repowise.core.generation.cost_tracker import CostTracker
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )
    from repowise.core.persistence.models import LlmCost, Repository
    from rich.console import Console

    repo_dir = tmp_path / "repo"
    (repo_dir / ".repowise").mkdir(parents=True)
    db_path = repo_dir / ".repowise" / "repowise.db"
    db_url = f"sqlite+aiosqlite:///{db_path}"

    async def _seed() -> None:
        engine = create_engine(db_url)
        await init_db(engine)
        sf = create_session_factory(engine)
        try:
            async with get_session(sf) as session:
                repo = Repository(id="r1", name="repo", local_path=str(repo_dir))
                session.add(repo)
                await session.flush()
                # Legacy row with pricing_known=None must still count as known.
                session.add(
                    LlmCost(
                        repository_id="r1",
                        model="gpt-4o-mini",
                        operation="doc_generation",
                        input_tokens=100_000,
                        output_tokens=0,
                        cost_usd=0.015,
                    )
                )
                await session.commit()

            tracker = CostTracker(session_factory=sf, repo_id="r1")
            await tracker.record(
                model="claude-sonnet-4-6",
                input_tokens=10_000,
                output_tokens=2_000,
                operation="doc_generation",
            )
            await tracker.record(
                model="qwen2.5-coder-32b-instruct",
                input_tokens=60_000,
                output_tokens=12_500,
                operation="doc_generation",
            )
        finally:
            await engine.dispose()

    asyncio.run(_seed())

    monkeypatch.setattr(costs_cmd, "get_db_url_for_repo", lambda _p: db_url)
    buf_console = Console(force_terminal=False, width=120, record=True)
    monkeypatch.setattr(costs_cmd, "console", buf_console)

    runner = CliRunner()
    result = runner.invoke(costs_command, [str(Path(repo_dir)), "--by", "model"])
    assert result.exit_code == 0, result.output
    rendered = buf_console.export_text()

    assert "qwen2.5-coder-32b-instruct" in rendered
    assert "60,000" in rendered
    assert "12,500" in rendered
    assert "price unknown" in rendered.lower()
    assert "partial" in rendered.lower()
    # Known total is $0.0150 (legacy gpt-4o-mini) + $0.0600 (sonnet) = $0.0750
    assert "$0.0750" in rendered
    # Must NOT contain the invented $3/$15 cost for qwen ($0.3675)
    assert "$0.3675" not in rendered

    json_result = runner.invoke(
        costs_command, [str(Path(repo_dir)), "--by", "model", "--format", "json"]
    )
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert payload["totals"]["cost_partial"] is True
    assert payload["totals"]["unpriced_calls"] == 1
    assert payload["totals"]["cost_usd"] == pytest.approx(0.075)


def test_generate_run_summary_formats_unknown_and_partial_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from repowise.cli.commands.generate_cmd import command as gen_cmd
    from rich.console import Console

    def _run_report(cost_usd: float, tokens: int, has_unknown_pricing: bool) -> str:
        buf = Console(force_terminal=False, width=120, record=True)
        monkeypatch.setattr(gen_cmd, "console", buf)
        outcome = SimpleNamespace(
            plan=SimpleNamespace(generate_ids=set()),
            cost_usd=cost_usd,
            tokens=tokens,
            has_unknown_pricing=has_unknown_pricing,
        )
        gen_cmd._report_outcome(outcome, elapsed=1.0)
        return buf.export_text()

    assert _run_report(0.367, 72_500, False).strip() == "Cost: $0.367 (72,500 tokens)."
    unknown_out = _run_report(0.0, 72_500, True)
    assert "price unknown" in unknown_out.lower()
    assert "72,500 tokens" in unknown_out
    assert "$0.000" not in unknown_out

    partial_out = _run_report(0.06, 84_500, True)
    assert "$0.060" in partial_out
    assert "partial" in partial_out.lower()
    assert "price unknown" in partial_out.lower()
    assert "84,500 tokens" in partial_out
