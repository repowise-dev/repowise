"""Unit tests for cost estimator — verifies pricing for all current models."""

from __future__ import annotations

import pytest

from repowise.cli.cost_estimator import PageTypePlan, estimate_cost, lookup_cost
from repowise.cli.cost_estimator.heuristics import heuristic_tokens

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
    expected = (inp / 1000) * 0.005 + (out / 1000) * 0.025
    assert est.estimated_cost_usd == pytest.approx(expected, rel=1e-6)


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


# ---------------------------------------------------------------------------
# Cold-start size scaling (#7327)
# ---------------------------------------------------------------------------


def test_small_module_plan_estimates_below_large_module_plan():
    """Cold-start estimate scales with module size instead of one constant."""
    small = [
        PageTypePlan(
            "module_page",
            4,
            4,
            avg_files_per_page=2.0,
            avg_symbols_per_page=20.0,
        )
    ]
    large = [
        PageTypePlan(
            "module_page",
            4,
            4,
            avg_files_per_page=20.0,
            avg_symbols_per_page=200.0,
        )
    ]
    est_small = estimate_cost(small, "openai", "gpt-5.6-luna")
    est_large = estimate_cost(large, "openai", "gpt-5.6-luna")

    assert est_small.is_calibrated is False
    assert est_large.is_calibrated is False
    assert est_small.estimated_input_tokens < est_large.estimated_input_tokens
    assert est_small.estimated_output_tokens < est_large.estimated_output_tokens
    assert est_small.estimated_cost_usd < est_large.estimated_cost_usd * 0.5


def test_microdot_scale_repo_estimates_near_real_spend():
    """A microdot-scale repo (4 small module pages) quotes ~$0.02-$0.05, not $0.08-$0.13."""
    plans = [
        PageTypePlan("file_page", 118, 2),
        PageTypePlan(
            "module_page",
            4,
            4,
            avg_files_per_page=2.0,
            avg_symbols_per_page=25.0,
        ),
        PageTypePlan(
            "repo_overview",
            1,
            6,
            avg_files_per_page=8.0,
            avg_symbols_per_page=100.0,
        ),
        PageTypePlan(
            "onboarding",
            3,
            6,
            free=1,
            avg_files_per_page=8.0,
            avg_symbols_per_page=100.0,
        ),
    ]
    est = estimate_cost(plans, "gemini", "gemini-3.1-flash-lite-preview")
    assert 0.02 <= est.estimated_cost_usd <= 0.05
    assert est.cost_range.high < 0.07


def test_symbol_count_prevents_underquoting_large_single_file_module():
    """A 1-file module with many symbols keeps the full baseline heuristic."""
    base_in, base_out = heuristic_tokens("module_page")
    plan = [
        PageTypePlan(
            "module_page",
            1,
            4,
            avg_files_per_page=1.0,
            avg_symbols_per_page=250.0,
        )
    ]
    est = estimate_cost(plan, "openai", "gpt-5.6-luna")
    assert est.estimated_input_tokens == base_in
    assert est.estimated_output_tokens == base_out


def test_scaled_other_model_types_and_fixed_call_types():
    """repo_overview and onboarding scale; fixed-size call types do not."""
    small_overview = estimate_cost(
        [PageTypePlan("repo_overview", 1, 6, avg_files_per_page=5.0, avg_symbols_per_page=40.0)],
        "openai",
        "gpt-5.6-luna",
    )
    large_overview = estimate_cost(
        [PageTypePlan("repo_overview", 1, 6, avg_files_per_page=150.0, avg_symbols_per_page=1500.0)],
        "openai",
        "gpt-5.6-luna",
    )
    assert small_overview.estimated_cost_usd < large_overview.estimated_cost_usd

    small_onboarding = estimate_cost(
        [PageTypePlan("onboarding", 2, 6, avg_files_per_page=5.0, avg_symbols_per_page=40.0)],
        "openai",
        "gpt-5.6-luna",
    )
    large_onboarding = estimate_cost(
        [PageTypePlan("onboarding", 2, 6, avg_files_per_page=150.0, avg_symbols_per_page=1500.0)],
        "openai",
        "gpt-5.6-luna",
    )
    assert small_onboarding.estimated_cost_usd < large_onboarding.estimated_cost_usd

    # Fixed-size call types ignore module/repo size hints.
    base_in, base_out = heuristic_tokens("first_look")
    fixed = estimate_cost(
        [PageTypePlan("first_look", 1, 0, avg_files_per_page=2.0, avg_symbols_per_page=10.0)],
        "openai",
        "gpt-5.6-luna",
    )
    assert fixed.estimated_input_tokens == base_in
    assert fixed.estimated_output_tokens == base_out


def test_calibrated_path_unchanged_with_size_hints(tmp_path):
    """Telemetry averages win over cold-start size scaling, and 3-sample rule holds."""
    import sqlite3

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    with sqlite3.connect(repowise_dir / "wiki.db") as conn:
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
        for i in range(3):
            conn.execute(
                "INSERT INTO wiki_pages VALUES (?, 'module_page', 18000, 2500)",
                (f"m-{i}",),
            )
        # Only 2 samples for repo_overview: must NOT calibrate.
        for i in range(2):
            conn.execute(
                "INSERT INTO wiki_pages VALUES (?, 'repo_overview', 99000, 9000)",
                (f"r-{i}",),
            )

    plans = [
        PageTypePlan(
            "module_page",
            4,
            4,
            avg_files_per_page=2.0,
            avg_symbols_per_page=20.0,
        ),
        PageTypePlan(
            "repo_overview",
            1,
            6,
            avg_files_per_page=10.0,
            avg_symbols_per_page=100.0,
        ),
        PageTypePlan("file_page", 50, 2),
    ]
    est = estimate_cost(plans, "openai", "gpt-5.6-luna", repo_path=tmp_path)
    assert est.is_calibrated is True
    # module_page uses telemetry (18,000 / 2,500) * 4 = 72,000 / 10,000
    # repo_overview ignores 2-sample telemetry and uses cold-start scaled heuristic
    scaled_ov_in, scaled_ov_out = heuristic_tokens(
        "repo_overview", avg_files=10.0, avg_symbols=100.0
    )
    assert est.estimated_input_tokens == 72_000 + scaled_ov_in
    assert est.estimated_output_tokens == 10_000 + scaled_ov_out
    assert est.cost_range.low == pytest.approx(est.estimated_cost_usd * 0.90, rel=1e-6)
    assert est.cost_range.high == pytest.approx(est.estimated_cost_usd * 1.10, rel=1e-6)


def test_build_generation_plan_populates_size_hints():
    """build_generation_plan attaches file/symbol size hints to model-written plans."""
    from dataclasses import dataclass, field
    from unittest.mock import MagicMock

    import networkx as nx

    from repowise.core.cost_estimator import build_generation_plan

    @dataclass
    class _FileInfo:
        path: str
        abs_path: str
        language: str = "python"
        is_test: bool = False
        is_api_contract: bool = False
        is_entry_point: bool = False
        size_bytes: int = 500

    @dataclass
    class _Symbol:
        name: str
        visibility: str = "public"
        kind: str = "function"
        start_line: int = 1
        end_line: int = 10
        qualified_name: str = ""
        signature: str = "def f():"
        id: str = ""
        docstring: str | None = None
        language: str = "python"
        parent_name: str | None = None
        complexity_estimate: int = 1

    @dataclass
    class _ParsedFile:
        file_info: _FileInfo
        symbols: list = field(default_factory=list)

    @dataclass
    class _Config:
        top_symbol_percentile: float = 0.10
        max_file_pages: int | None = None
        file_page_min_symbols: int = 1
        max_pages_pct: float = 0.10
        folder_coverage: tuple = ()

    files = [
        _ParsedFile(
            file_info=_FileInfo(path=f"pkg/mod_{i}.py", abs_path=f"/r/pkg/mod_{i}.py"),
            symbols=[_Symbol(name=f"fn_{i}_{j}", qualified_name=f"mod_{i}.fn_{i}_{j}") for j in range(3)],
        )
        for i in range(4)
    ]
    graph = nx.DiGraph()
    for pf in files:
        graph.add_node(pf.file_info.path, symbol_count=len(pf.symbols), language="python")

    builder = MagicMock()
    builder.graph.return_value = graph
    builder.pagerank.return_value = {pf.file_info.path: 0.25 for pf in files}
    builder.betweenness_centrality.return_value = {pf.file_info.path: 0.0 for pf in files}
    builder.strongly_connected_components.return_value = []
    builder.symbol_uses.return_value = {}

    plans = build_generation_plan(files, builder, _Config())
    by_type = {p.page_type: p for p in plans}

    assert by_type["repo_overview"].avg_files_per_page == pytest.approx(4.0)
    assert by_type["repo_overview"].avg_symbols_per_page == pytest.approx(12.0)
    if "module_page" in by_type:
        assert by_type["module_page"].avg_files_per_page is not None
        assert by_type["module_page"].avg_files_per_page > 0
        assert by_type["module_page"].avg_symbols_per_page is not None
        assert by_type["module_page"].avg_symbols_per_page > 0
    if "file_page" in by_type:
        assert by_type["file_page"].avg_files_per_page is None
