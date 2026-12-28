"""Unit tests for cost estimator — verifies pricing for all current models."""

from __future__ import annotations

import pytest

from repowise.cli.cost_estimator import ModuleSize, PageTypePlan, estimate_cost, lookup_cost
from repowise.cli.cost_estimator.heuristics import heuristic_tokens, model_profile, sized_tokens

# ---------------------------------------------------------------------------
# Per-model pricing (input_rate, output_rate) per 1K tokens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "model,expected_input,expected_output",
    [
        # OpenAI GPT-5.4 family
        ("gpt-5.4-nano", 0.0002, 0.00125),
        ("gpt-5.4-mini", 0.00075, 0.0045),
        ("gpt-5.4", 0.0025, 0.015),
        ("gpt-5.6-luna", 0.0002, 0.0012),
        # The default. An unpriced model is estimated as free (lookup_cost
        # returns None), so this row is the guard.
        ("gpt-6-luna", 0.0001, 0.0005),
        ("gpt-6-sol", 0.002, 0.010),
        ("gpt-6.2-sol", 0.002, 0.010),
        ("gpt-6.1-terra", 0.001, 0.005),
        ("gpt-6.3-astra", 0.008, 0.04),
        # Gemini
        ("gemini-3.1-flash-lite-preview", 0.00025, 0.0015),
        ("gemini-3-flash-preview", 0.0005, 0.003),
        ("gemini-3.1-pro-preview", 0.002, 0.012),
        # Anthropic Claude
        ("claude-opus-4-6", 0.005, 0.025),
        ("claude-sonnet-4-6", 0.003, 0.015),
        ("claude-haiku-4-5", 0.001, 0.005),
        ("claude-haiku-5-5", 0.0001, 0.0005),
        ("claude-sonnet-5-5", 0.002, 0.01),
        ("claude-opus-5-5", 0.004, 0.02),
        ("claude-sonnet-5-6", 0.002, 0.01),
        ("claude-opus-5-6", 0.004, 0.02),
        ("claude-fable-5-2", 0.008, 0.04),
        # A suffixed id keeps its own price, not the older family's
        ("claude-opus-5-6-20261201", 0.004, 0.02),
        ("claude-sonnet-5-6-20261201", 0.002, 0.01),
        ("claude-fable-5-2-20261201", 0.008, 0.04),
        # Free/local models
        ("mock", 0.0, 0.0),
        ("llama3", 0.0, 0.0),
        ("codex_cli/default", 0.0, 0.0),
        ("codex_cli/gpt-5.5", 0.0, 0.0),
    ],
)
def test_lookup_cost(model, expected_input, expected_output):
    inp, out = lookup_cost(model)
    assert inp == pytest.approx(expected_input, rel=1e-6)
    assert out == pytest.approx(expected_output, rel=1e-6)


# ---------------------------------------------------------------------------
# estimate_cost integration
# ---------------------------------------------------------------------------


def test_estimate_cost_gpt54_nano():
    plans = [PageTypePlan("repo_overview", 1, 6)]
    est = estimate_cost(plans, "openai", "gpt-5.4-nano")
    inp, out = heuristic_tokens("repo_overview")
    expected = (inp / 1000) * 0.0002 + (out / 1000) * 0.00125
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-6)
    assert est.model_name == "gpt-5.4-nano"


def test_estimate_cost_claude_opus():
    plans = [PageTypePlan("repo_overview", 1, 6)]
    est = estimate_cost(plans, "anthropic", "claude-opus-4-6")
    inp, out = heuristic_tokens("repo_overview")
    assert est.estimated_input_tokens == int(inp * 1.5) == 45_000
    assert est.estimated_output_tokens == int(out * 1.75) == 8_750
    expected = (45_000 / 1000) * 0.005 + (8_750 / 1000) * 0.025
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-6)
    assert est.estimated_cost_usd == pytest.approx(0.44375, rel=1e-9)


def test_estimate_cost_gemini_lite():
    # A model-written type: file_page renders from structure and is free.
    plans = [PageTypePlan("module_page", 10, 4)]
    est = estimate_cost(plans, "gemini", "gemini-3.1-flash-lite-preview")
    inp, out = heuristic_tokens("module_page")
    expected = (inp * 10 / 1000) * 0.00025 + (out * 10 / 1000) * 0.0015
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-6)


def test_structural_file_pages_are_free():
    inp, _out = heuristic_tokens("file_page")
    assert inp > 0  # a heuristic exists, but the estimator must not apply it
    est = estimate_cost(
        [PageTypePlan("file_page", 1000, 2)], "gemini", "gemini-3.1-flash-lite-preview"
    )
    assert est.total_pages == 1000
    assert est.estimated_cost_usd == 0.0


def test_estimate_cost_zero_for_mock():
    plans = [PageTypePlan("module_page", 5, 4)]
    est = estimate_cost(plans, "mock", "mock")
    assert est.estimated_cost_usd == 0.0


def test_embedding_is_part_of_the_estimate():
    """Every page is embedded, structural ones included, so all are priced."""
    from repowise.core.cost_estimator.pricing import lookup_embedding_cost
    from repowise.core.persistence.vector_store._base import EMBED_TEXT_MAX_CHARS

    plans = [PageTypePlan("file_page", 1000, 2)]
    est = estimate_cost(plans, "gemini", "gemini-3.1-flash-lite-preview", embedder="openai")
    tokens = 1000 * (EMBED_TEXT_MAX_CHARS // 4)
    assert est.estimated_embedding_tokens == tokens
    assert est.embedding_cost_usd == pytest.approx(tokens / 1000 * 0.00002)
    assert est.estimated_cost_usd == pytest.approx(est.embedding_cost_usd)
    assert est.cost_range.high > est.embedding_cost_usd

    assert lookup_embedding_cost("gemini") == 0.00015
    assert lookup_embedding_cost("openai", "text-embedding-3-large") == 0.00013
    assert lookup_embedding_cost("ollama", "anything") == 0.0
    assert lookup_embedding_cost("mock") == 0.0


def test_local_and_unpriced_embedding_adds_nothing():
    plans = [PageTypePlan("file_page", 10, 2)]
    for embedder in ("ollama", "mock", None):
        est = estimate_cost(plans, "mock", "mock", embedder=embedder)
        assert est.embedding_cost_usd == 0.0
        assert est.estimated_cost_usd == 0.0


def test_the_embedding_note_names_the_share():
    from repowise.cli.cost_gate import embedding_note

    plans = [PageTypePlan("file_page", 1000, 2)]
    note = embedding_note(estimate_cost(plans, "mock", "mock", embedder="gemini"))
    assert note == "Includes about $0.60 USD to embed 1,000 pages with gemini."
    few = [PageTypePlan("file_page", 3, 2)]
    tiny = embedding_note(estimate_cost(few, "mock", "mock", embedder="openai"))
    assert tiny == "Includes under $0.01 USD to embed 3 pages with openai."
    free = embedding_note(estimate_cost(plans, "mock", "mock", embedder="ollama"))
    assert free == "Embedding 1,000 pages with ollama adds no cost."
    assert embedding_note(estimate_cost(plans, "mock", "mock", embedder="mock")) is None
    assert embedding_note(estimate_cost(plans, "mock", "mock")) is None


# ---------------------------------------------------------------------------
# Telemetry-based calibration from .repowise/wiki.db
# ---------------------------------------------------------------------------


def test_calibration_from_wiki_db(tmp_path):
    """A .repowise/wiki.db with >=3 samples per page_type produces calibrated estimates."""
    import sqlite3

    from repowise.core.cost_estimator.calibration import load_telemetry_averages

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    db_file = repowise_dir / "wiki.db"

    with sqlite3.connect(db_file) as conn:
        conn.execute(
            """
            CREATE TABLE wiki_pages (
                id TEXT PRIMARY KEY,
                page_type TEXT,
                input_tokens INTEGER,
                output_tokens INTEGER
            )
            """
        )
        # 4 samples for module_page: avg input 20,000, avg output 3,000
        for i in range(4):
            conn.execute(
                "INSERT INTO wiki_pages VALUES (?, 'module_page', 20000, 3000)",
                (f"page-{i}",),
            )
        # 2 samples for flow_page: fewer than 3 samples, should not calibrate
        for i in range(2):
            conn.execute(
                "INSERT INTO wiki_pages VALUES (?, 'flow_page', 15000, 2000)",
                (f"flow-{i}",),
            )

    telemetry = load_telemetry_averages(tmp_path)
    assert "module_page" in telemetry
    assert telemetry["module_page"] == (20000.0, 3000.0)
    assert "flow_page" not in telemetry  # < 3 samples ignored

    plans = [PageTypePlan("module_page", 10, 4)]
    est = estimate_cost(plans, "openai", "gpt-5.4-nano", repo_path=tmp_path)
    assert est.is_calibrated is True
    assert est.estimated_input_tokens == 200000
    assert est.estimated_output_tokens == 30000
    expected = (200000 / 1000) * 0.0002 + (30000 / 1000) * 0.00125
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-6)
    # Calibrated runs have tighter variance (0.10)
    assert est.cost_range.low == pytest.approx(expected * 0.90, rel=1e-6)
    assert est.cost_range.high == pytest.approx(expected * 1.10, rel=1e-6)


def test_missing_wiki_db_keeps_heuristics(tmp_path):
    """When .repowise/wiki.db does not exist, cold-start heuristics are used."""
    plans = [PageTypePlan("module_page", 10, 4)]
    est = estimate_cost(plans, "openai", "gpt-5.4-nano", repo_path=tmp_path)
    assert est.is_calibrated is False
    inp, out = heuristic_tokens("module_page")
    assert est.estimated_input_tokens == inp * 10
    assert est.estimated_output_tokens == out * 10


def test_corrupt_or_non_sqlite_db_degrades_cleanly(tmp_path):
    """Corrupt or non-SQLite files degrade cleanly to empty telemetry."""
    from repowise.core.cost_estimator.calibration import load_telemetry_averages

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    (repowise_dir / "wiki.db").write_text("not a valid sqlite file")

    assert load_telemetry_averages(tmp_path) == {}


def _module_plan(sizes):
    return PageTypePlan("module_page", len(sizes), 4, sizes=sizes)


def _seed_telemetry(root, page_type="module_page", rows=4, inp=20000, out=3000):
    import sqlite3

    (root / ".repowise").mkdir()
    with sqlite3.connect(root / ".repowise" / "wiki.db") as conn:
        conn.execute(
            "CREATE TABLE wiki_pages (id TEXT PRIMARY KEY, page_type TEXT,"
            " input_tokens INTEGER, output_tokens INTEGER)"
        )
        for i in range(rows):
            conn.execute(
                "INSERT INTO wiki_pages VALUES (?, ?, ?, ?)", (f"p{i}", page_type, inp, out)
            )


def test_sized_tokens_for_a_small_module_size_the_input_and_keep_the_flat_output():
    assert sized_tokens("module_page", ModuleSize(3, 3, 6_000)) == (10_500, 6_000)


def test_sized_input_is_limited_by_the_source_the_page_owns():
    tiny = sized_tokens("module_page", ModuleSize(3, 3, 400))
    assert tiny[0] == 9_000 + 100
    assert sized_tokens("module_page", ModuleSize(3, 3, 10**9))[0] == 9_000 + 6_100


def test_sized_tokens_grow_with_module_size():
    small = sized_tokens("module_page", ModuleSize(3, 3, 6_000))
    mid = sized_tokens("module_page", ModuleSize(40, 10, 60_000))
    large = sized_tokens("module_page", ModuleSize(400, 40, 4_000_000))
    assert small[0] < mid[0] < large[0]
    flat_out = heuristic_tokens("module_page")[1]
    assert small[1] == mid[1] == large[1] == flat_out


def test_sized_module_output_always_equals_the_flat_heuristic():
    flat_out = heuristic_tokens("module_page")[1]
    sizes = [
        ModuleSize(0, 0, 0),
        ModuleSize(1, 1, 1),
        ModuleSize(3, 3, 6_000),
        ModuleSize(40, 10, 60_000),
        ModuleSize(400, 40, 4_000_000),
        ModuleSize(10**6, 10**6, 10**12),
    ]
    assert all(sized_tokens("module_page", s)[1] == flat_out for s in sizes)
    est = estimate_cost([_module_plan(sizes)], "openai", "gpt-5.4-nano")
    assert est.estimated_output_tokens == flat_out * len(sizes)


def test_sized_tokens_never_exceed_the_flat_heuristic():
    cap_in, cap_out = heuristic_tokens("module_page")
    for size in (
        ModuleSize(0, 0, 0),
        ModuleSize(1, 1, 1),
        ModuleSize(400, 40, 4_000_000),
        ModuleSize(10**6, 10**6, 10**12),
    ):
        inp, out = sized_tokens("module_page", size)
        assert 0 < inp <= cap_in
        assert 0 < out <= cap_out


def test_sized_tokens_are_clamped_to_the_heuristic_when_it_is_lower(monkeypatch):
    from repowise.core.cost_estimator import heuristics

    monkeypatch.setitem(heuristics._TOKEN_HEURISTICS, "module_page", (9_500, 2_000))
    assert sized_tokens("module_page", ModuleSize(3, 3, 6_000)) == (9_500, 2_000)
    monkeypatch.setitem(heuristics._TOKEN_HEURISTICS, "module_page", (10_500, 2_207))
    assert sized_tokens("module_page", ModuleSize(3, 3, 6_000)) == (10_500, 2_207)
    monkeypatch.setitem(heuristics._TOKEN_HEURISTICS, "module_page", (10_499, 2_206))
    assert sized_tokens("module_page", ModuleSize(3, 3, 6_000)) == (10_499, 2_206)


def test_sized_estimate_is_clamped_through_estimate_cost(monkeypatch):
    from repowise.core.cost_estimator import heuristics

    monkeypatch.setitem(heuristics._TOKEN_HEURISTICS, "module_page", (9_500, 2_000))
    est = estimate_cost([_module_plan([ModuleSize(3, 3, 6_000)] * 3)], "openai", "gpt-5.4-nano")
    assert est.estimated_input_tokens == 9_500 * 3
    assert est.estimated_output_tokens == 2_000 * 3


def test_other_page_types_fall_back_to_heuristics():
    for page_type in ("flow_page", "onboarding", "repo_overview", "no_such_type"):
        assert sized_tokens(page_type, ModuleSize(5, 5, 100)) == heuristic_tokens(page_type)


def test_a_sized_plan_sums_each_modules_tokens():
    sizes = [ModuleSize(3, 3, 6_000), ModuleSize(40, 10, 60_000), ModuleSize(1, 1, 100)]
    est = estimate_cost([_module_plan(sizes)], "openai", "gpt-5.4-nano")
    pairs = [sized_tokens("module_page", s) for s in sizes]
    assert est.estimated_input_tokens == sum(p[0] for p in pairs)
    assert est.estimated_output_tokens == sum(p[1] for p in pairs)
    assert est.is_calibrated is False
    assert est.cost_range.low == pytest.approx(est.estimated_cost_usd * 0.75)
    assert est.cost_range.high == pytest.approx(est.estimated_cost_usd * 1.25)


def test_small_modules_estimate_below_large_ones():
    small = [ModuleSize(3, 3, 6_000)] * 4
    large = [ModuleSize(200, 40, 2_000_000)] * 4
    lo = estimate_cost([_module_plan(small)], "openai", "gpt-5.4-nano")
    hi = estimate_cost([_module_plan(large)], "openai", "gpt-5.4-nano")
    assert lo.estimated_cost_usd < hi.estimated_cost_usd
    assert lo.estimated_input_tokens < hi.estimated_input_tokens
    assert lo.estimated_output_tokens == hi.estimated_output_tokens == 4 * 6_000


def test_a_small_module_plan_is_cheaper_than_the_flat_estimate():
    sized = estimate_cost([_module_plan([ModuleSize(3, 3, 6_000)] * 10)], "openai", "gpt-5.4-nano")
    flat = estimate_cost([PageTypePlan("module_page", 10, 4)], "openai", "gpt-5.4-nano")
    assert sized.estimated_cost_usd < flat.estimated_cost_usd


def test_a_plan_without_sizes_estimates_exactly_as_before():
    est = estimate_cost([PageTypePlan("module_page", 10, 4)], "openai", "gpt-5.4-nano")
    assert est.estimated_input_tokens == 450_000
    assert est.estimated_output_tokens == 60_000
    expected = 450 * 0.0002 + 60 * 0.00125
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-9)
    assert est.cost_range.low == pytest.approx(expected * 0.75, rel=1e-9)
    assert est.cost_range.high == pytest.approx(expected * 1.25, rel=1e-9)


def test_a_full_plan_without_sizes_keeps_its_flat_numbers():
    plans = [
        PageTypePlan("file_page", 50, 2),
        PageTypePlan("module_page", 7, 4),
        PageTypePlan("repo_overview", 1, 6),
        PageTypePlan("onboarding", 4, 6, free=1),
    ]
    est = estimate_cost(plans, "openai", "gpt-5.4-nano")
    assert est.estimated_input_tokens == 7 * 45_000 + 30_000 + 3 * 15_000
    assert est.estimated_output_tokens == 7 * 6_000 + 5_000 + 3 * 3_500


def test_structural_types_with_sizes_stay_free():
    plan = PageTypePlan("file_page", 2, 2, sizes=[ModuleSize(3, 3, 9_000)] * 2)
    est = estimate_cost([plan], "openai", "gpt-5.4-nano")
    assert est.estimated_input_tokens == 0
    assert est.estimated_output_tokens == 0
    assert est.estimated_cost_usd == 0.0


def test_free_onboarding_slots_are_unaffected_by_sized_module_pages():
    onboarding = PageTypePlan("onboarding", 4, 6, free=1)
    sized = _module_plan([ModuleSize(3, 3, 6_000)] * 2)
    both = estimate_cost([sized, onboarding], "openai", "gpt-5.4-nano")
    only_sized = estimate_cost([sized], "openai", "gpt-5.4-nano")
    assert both.estimated_input_tokens - only_sized.estimated_input_tokens == 3 * 15_000
    assert both.estimated_output_tokens - only_sized.estimated_output_tokens == 3 * 3_500


def test_telemetry_wins_over_sizes(tmp_path):
    _seed_telemetry(tmp_path)
    sizes = [ModuleSize(3, 3, 6_000)] * 10
    with_sizes = estimate_cost([_module_plan(sizes)], "openai", "gpt-5.4-nano", repo_path=tmp_path)
    without = estimate_cost(
        [PageTypePlan("module_page", 10, 4)], "openai", "gpt-5.4-nano", repo_path=tmp_path
    )
    assert with_sizes.is_calibrated is True
    assert with_sizes.estimated_input_tokens == without.estimated_input_tokens == 200_000
    assert with_sizes.estimated_output_tokens == without.estimated_output_tokens == 30_000
    assert with_sizes.estimated_cost_usd == without.estimated_cost_usd
    assert with_sizes.cost_range == without.cost_range


def test_fewer_than_three_samples_still_uses_sizes(tmp_path):
    _seed_telemetry(tmp_path, rows=2)
    sizes = [ModuleSize(3, 3, 6_000)] * 4
    est = estimate_cost([_module_plan(sizes)], "openai", "gpt-5.4-nano", repo_path=tmp_path)
    assert est.is_calibrated is False
    assert est.estimated_input_tokens == 4 * 10_500
    assert est.estimated_output_tokens == 4 * 6_000


def test_telemetry_for_another_type_leaves_module_pages_sized(tmp_path):
    _seed_telemetry(tmp_path, page_type="flow_page", rows=3, inp=1000, out=500)
    sizes = [ModuleSize(3, 3, 6_000)] * 2
    est = estimate_cost([_module_plan(sizes)], "openai", "gpt-5.4-nano", repo_path=tmp_path)
    assert est.is_calibrated is True
    assert est.estimated_input_tokens == 2 * 10_500
    assert est.estimated_output_tokens == 2 * 6_000


def _all_paths_plans():
    return [
        PageTypePlan(
            "module_page", 2, 4, sizes=[ModuleSize(3, 3, 6_000), ModuleSize(40, 10, 60_000)]
        ),
        PageTypePlan("module_page", 5, 4),
        PageTypePlan("repo_overview", 1, 6),
        PageTypePlan("onboarding", 1, 6),
        PageTypePlan("no_such_type", 3, 5),
        PageTypePlan("file_page", 50, 2),
    ]


def test_model_profile_defaults_for_unknown_models():
    for model in ("gpt-5.4-nano", "gemini-3.1-flash-lite-preview", "mock", "", "gpt-5.6", "llama3"):
        assert model_profile(model) == (1.0, 1.0)


def test_model_profile_known_prefixes():
    assert model_profile("claude-sonnet-4-6") == (1.5, 1.75)
    assert model_profile("gpt-5.6-luna") == (1.0, 0.45)
    assert model_profile("gpt-5.6-luna-2026-11") == (1.0, 0.45)


def test_model_profile_strips_any_provider_prefix():
    assert model_profile("anthropic/claude-haiku-5-5") == model_profile("claude-haiku-5-5")
    assert model_profile("claude_cli/claude-haiku-5-5") == (1.5, 1.75)
    assert model_profile("opencode/anthropic/claude-sonnet-4-6") == (1.5, 1.75)
    assert model_profile("openai/gpt-5.6-luna") == (1.0, 0.45)


def test_model_profile_is_case_insensitive():
    assert model_profile("CLAUDE-Sonnet-4-6") == (1.5, 1.75)
    assert model_profile("Anthropic/Claude-Opus-4-6") == (1.5, 1.75)
    assert model_profile("GPT-5.6-LUNA") == (1.0, 0.45)


def test_model_profile_picks_the_longest_matching_prefix(monkeypatch):
    from repowise.core.cost_estimator import heuristics

    monkeypatch.setitem(heuristics._MODEL_PROFILES, "claude-haiku-", (0.5, 0.5))
    assert model_profile("claude-haiku-5-5") == (0.5, 0.5)
    assert model_profile("claude-sonnet-4-6") == (1.5, 1.75)


def test_unknown_model_estimates_exactly_as_before(monkeypatch):
    from repowise.core.cost_estimator import estimator

    est = estimate_cost(_all_paths_plans(), "openai", "gpt-5.4-nano")
    monkeypatch.setattr(estimator, "model_profile", lambda _m: (1.0, 1.0))
    baseline = estimate_cost(_all_paths_plans(), "openai", "gpt-5.4-nano")
    assert est.estimated_input_tokens == baseline.estimated_input_tokens
    assert est.estimated_output_tokens == baseline.estimated_output_tokens
    assert est.estimated_cost_usd == baseline.estimated_cost_usd
    assert est.cost_range == baseline.cost_range


def test_unknown_model_matches_raw_heuristics():
    sizes = [ModuleSize(3, 3, 6_000), ModuleSize(40, 10, 60_000)]
    est = estimate_cost(_all_paths_plans(), "openai", "gpt-5.4-nano")
    sized = [sized_tokens("module_page", s) for s in sizes]
    flat_in = (
        heuristic_tokens("module_page")[0] * 5
        + heuristic_tokens("repo_overview")[0]
        + heuristic_tokens("onboarding")[0]
        + heuristic_tokens("no_such_type")[0] * 3
    )
    flat_out = (
        heuristic_tokens("module_page")[1] * 5
        + heuristic_tokens("repo_overview")[1]
        + heuristic_tokens("onboarding")[1]
        + heuristic_tokens("no_such_type")[1] * 3
    )
    assert est.estimated_input_tokens == sum(p[0] for p in sized) + flat_in
    assert est.estimated_output_tokens == sum(p[1] for p in sized) + flat_out


def test_provider_prefixed_model_estimates_like_the_bare_name():
    bare = estimate_cost(_all_paths_plans(), "anthropic", "claude-sonnet-4-6")
    prefixed = estimate_cost(_all_paths_plans(), "anthropic", "anthropic/claude-sonnet-4-6")
    upper = estimate_cost(_all_paths_plans(), "anthropic", "CLAUDE-SONNET-4-6")
    assert (
        bare.estimated_input_tokens
        == prefixed.estimated_input_tokens
        == upper.estimated_input_tokens
    )
    assert (
        bare.estimated_output_tokens
        == prefixed.estimated_output_tokens
        == upper.estimated_output_tokens
    )


def test_sized_module_golden_on_claude():
    est = estimate_cost([_module_plan([ModuleSize(3, 3, 6_000)])], "anthropic", "claude-sonnet-4-6")
    assert est.estimated_input_tokens == 15_750
    assert est.estimated_output_tokens == 10_500
    assert est.estimated_cost_usd == pytest.approx(15.75 * 0.003 + 10.5 * 0.015, rel=1e-9)
    assert est.estimated_cost_usd == pytest.approx(0.20475, rel=1e-9)
    assert est.cost_range.low == pytest.approx(0.20475 * 0.75, rel=1e-9)
    assert est.cost_range.high == pytest.approx(0.20475 * 1.25, rel=1e-9)


def test_sized_module_golden_on_luna():
    est = estimate_cost([_module_plan([ModuleSize(3, 3, 6_000)])], "openai", "gpt-5.6-luna")
    assert est.estimated_input_tokens == 10_500
    assert est.estimated_output_tokens == 2_700
    assert est.estimated_cost_usd == pytest.approx(10.5 * 0.0002 + 2.7 * 0.0012, rel=1e-9)
    assert est.estimated_cost_usd == pytest.approx(0.00534, rel=1e-9)


def test_profile_is_applied_after_the_sized_cap(monkeypatch):
    from repowise.core.cost_estimator import heuristics

    monkeypatch.setitem(heuristics._TOKEN_HEURISTICS, "module_page", (9_500, 2_000))
    est = estimate_cost(
        [_module_plan([ModuleSize(3, 3, 6_000)] * 2)], "anthropic", "claude-sonnet-4-6"
    )
    assert est.estimated_input_tokens == int(9_500 * 1.5 * 2)
    assert est.estimated_output_tokens == int(2_000 * 1.75 * 2)


def test_heuristic_fallback_type_is_scaled():
    claude = estimate_cost([PageTypePlan("repo_overview", 1, 6)], "anthropic", "claude-opus-4-6")
    assert claude.estimated_input_tokens == 45_000
    assert claude.estimated_output_tokens == 8_750
    luna = estimate_cost([PageTypePlan("repo_overview", 1, 6)], "openai", "gpt-5.6-luna")
    assert luna.estimated_input_tokens == 30_000
    assert luna.estimated_output_tokens == 2_250
    assert luna.estimated_cost_usd == pytest.approx(30 * 0.0002 + 2.25 * 0.0012, rel=1e-9)


def test_unsized_module_plan_is_scaled_per_page():
    est = estimate_cost([PageTypePlan("module_page", 10, 4)], "anthropic", "claude-sonnet-4-6")
    assert est.estimated_input_tokens == 675_000
    assert est.estimated_output_tokens == 105_000


def test_telemetry_calibrated_types_ignore_the_profile(tmp_path):
    _seed_telemetry(tmp_path)
    plans = [PageTypePlan("module_page", 10, 4)]
    for model in ("claude-sonnet-4-6", "gpt-5.6-luna", "gpt-5.4-nano"):
        est = estimate_cost(plans, "x", model, repo_path=tmp_path)
        assert est.is_calibrated is True
        assert est.estimated_input_tokens == 200_000
        assert est.estimated_output_tokens == 30_000


def test_telemetry_ignores_profile_even_for_a_sized_plan(tmp_path):
    _seed_telemetry(tmp_path)
    est = estimate_cost(
        [_module_plan([ModuleSize(3, 3, 6_000)] * 2)],
        "anthropic",
        "claude-sonnet-4-6",
        repo_path=tmp_path,
    )
    assert est.estimated_input_tokens == 40_000
    assert est.estimated_output_tokens == 6_000


def test_calibrated_run_still_scales_uncalibrated_types(tmp_path):
    _seed_telemetry(tmp_path)
    plans = [PageTypePlan("module_page", 1, 4), PageTypePlan("repo_overview", 1, 6)]
    est = estimate_cost(plans, "anthropic", "claude-opus-4-6", repo_path=tmp_path)
    assert est.estimated_input_tokens == 20_000 + 45_000
    assert est.estimated_output_tokens == 3_000 + 8_750


def test_structural_types_stay_free_under_any_profile():
    plans = [
        PageTypePlan("file_page", 500, 2),
        PageTypePlan("symbol_spotlight", 300, 1),
        PageTypePlan("api_contract", 20, 0),
        PageTypePlan("infra_page", 10, 7),
        PageTypePlan("scc_page", 5, 3),
    ]
    for model in ("claude-opus-4-6", "anthropic/claude-sonnet-4-6", "gpt-5.6-luna"):
        est = estimate_cost(plans, "x", model)
        assert est.estimated_input_tokens == 0
        assert est.estimated_output_tokens == 0
        assert est.estimated_cost_usd == 0.0


def test_model_profile_is_reexported_from_core():
    from repowise.core.cost_estimator import model_profile as core_model_profile

    assert core_model_profile is model_profile


def test_decision_and_first_look_calls_scale_on_claude():
    decision = estimate_cost(
        [PageTypePlan("decision_call", 1, 0)], "anthropic", "claude-sonnet-4-6"
    )
    assert decision.estimated_input_tokens == 7_500
    assert decision.estimated_output_tokens == 4_375
    first_look = estimate_cost([PageTypePlan("first_look", 1, 0)], "anthropic", "claude-sonnet-4-6")
    assert first_look.estimated_input_tokens == 12_000
    assert first_look.estimated_output_tokens == 6_125


def test_first_look_estimate_scales_on_claude_and_luna():
    from repowise.core.cost_estimator import estimate_first_look_cost

    claude = estimate_first_look_cost("anthropic", "claude-haiku-5-5")
    assert claude.estimated_input_tokens == 12_000
    assert claude.estimated_output_tokens == 6_125
    luna = estimate_first_look_cost("openai", "gpt-5.6-luna")
    assert luna.estimated_input_tokens == 8_000
    assert luna.estimated_output_tokens == 1_575


def test_gpt_5_6_without_luna_suffix_uses_the_default_profile():
    assert model_profile("gpt-5.6") == (1.0, 1.0)
    assert model_profile("gpt-5.6-sol") == (1.0, 1.0)
    est = estimate_cost([PageTypePlan("repo_overview", 1, 6)], "openai", "gpt-5.6")
    assert est.estimated_input_tokens == 30_000
    assert est.estimated_output_tokens == 5_000


def test_claude_prefix_requires_the_dash():
    assert model_profile("claudette") == (1.0, 1.0)
