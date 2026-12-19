from repowise.core.generation.cost_tracker import CostTracker


def test_unknown_model_is_not_charged_fallback_tier():
    tracker = CostTracker()
    cost = tracker.record("qwen2.5-coder-32b-instruct", input_tokens=60_000, output_tokens=12_500)
    assert cost == 0.0
    assert tracker.session_cost == 0.0
    assert tracker.session_tokens == 72_500
    assert tracker.has_unknown_model is True


def test_local_model_is_zero_without_unknown_flag():
    tracker = CostTracker()
    cost = tracker.record("ollama/qwen2.5-coder:32b", input_tokens=10_000, output_tokens=2_000)
    assert cost == 0.0
    assert tracker.has_unknown_model is False
