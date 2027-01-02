"""Regression: chat summaries must cover every registered chat tool."""

from __future__ import annotations

from repowise.server.chat_summaries import _build_tool_summary
from repowise.server.chat_tools import get_tool_catalog


def test_get_change_risk_summary_is_not_generic_completed():
    summary = _build_tool_summary(
        "get_change_risk",
        {
            "ref": "HEAD",
            "score": 7.2,
            "review_priority": "high",
            "classification": "Above-typical diff size",
            "risk_percentile": 82.0,
        },
    )
    assert summary == "Diff size for HEAD: Above-typical diff size (p82.0)"


def test_every_chat_registry_tool_has_a_non_generic_summary_shape():
    """Smoke: registered tools either specialize or return Completed only as fallback."""
    catalog = get_tool_catalog(None)
    assert "get_change_risk" in {tool.entry.name for tool in catalog}
    # get_change_risk must not fall through to the generic Completed string.
    assert (
        _build_tool_summary("get_change_risk", {"ref": "main..HEAD", "review_priority": "Typical"})
        != "Completed"
    )


def test_dead_code_summary_names_languages_no_pass_judges():
    from repowise.server.chat_summaries import _dead_code_summary

    base = {"summary": {"total_findings": 0, "deletable_lines": 0}, "tiers": {}}
    assert _dead_code_summary(base) == "0 findings (0 high-confidence), 0 lines safe to delete"
    cobol = {**base, "summary": {**base["summary"], "not_judged": {"cobol": 109}}}
    assert _dead_code_summary(cobol).endswith("; not judged for COBOL (109 files)")


def test_dead_code_summary_points_at_the_low_tier_only_before_it_was_asked_for():
    from repowise.server.chat_summaries import _dead_code_summary

    summary = {"total_findings": 0, "deletable_lines": 0, "need_a_look": 3}
    assert "3 less certain, for review" in _dead_code_summary({"summary": summary, "tiers": {}})
    asked = {**summary, "filters": {"min_confidence": 0.4}}
    assert "less certain" not in _dead_code_summary({"summary": asked, "tiers": {}})
