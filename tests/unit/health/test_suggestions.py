"""Tests for ``health/suggestions.py`` — deterministic refactoring text."""

from __future__ import annotations

from repowise.core.analysis.health.suggestions import (
    annotate_finding,
    suggestion_for,
)


def test_suggestion_known_biomarker_is_actionable():
    text = suggestion_for("brain_method")
    assert "split" in text.lower() or "extract" in text.lower()


def test_suggestion_unknown_biomarker_falls_back():
    text = suggestion_for("not_a_real_biomarker")
    assert text  # never empty
    assert "health-rules.json" in text  # fallback hints at suppression


def test_suggestion_for_a_renamed_marker_reads_its_current_template():
    assert suggestion_for("bumpy_road") == suggestion_for("repeated_nesting")
    assert "health-rules.json" not in suggestion_for("bumpy_road")


def test_every_registered_biomarker_has_its_own_action():
    # The Findings tab shows this sentence as each row's action line, so a
    # marker without one would fall back to the generic "review this" text.
    from repowise.core.analysis.health.biomarkers.registry import registered_biomarkers
    from repowise.core.analysis.health.suggestions import _TEMPLATES

    names = {d.name for d in registered_biomarkers()}
    names |= {"ungoverned_hotspot", "stale_governance", "contradictory_decision"}
    assert sorted(n for n in names if n not in _TEMPLATES) == []


def test_annotate_finding_adds_suggestion_field():
    out = annotate_finding({"biomarker_type": "nested_complexity", "severity": "high"})
    assert out["biomarker_type"] == "nested_complexity"
    assert "suggestion" in out
    assert out["suggestion"] == suggestion_for("nested_complexity")


def test_stale_governance_suggestion_claims_only_that_files_changed():
    text = suggestion_for("stale_governance")
    assert "hasn't been reviewed" not in text
    assert "changed since the decision was recorded" in text


def test_stale_governance_fix_first_fact_claims_only_that_files_changed():
    from repowise.core.analysis.health.fix_first.text import history_fact

    fact = history_fact("stale_governance", {})
    assert fact is not None
    assert "out of date" not in fact
    assert "predates changes" in fact


def test_prior_defect_suggestion_holds_for_a_file_with_one_fix():
    # The marker fires on a single fix, and every finding shares this text.
    text = suggestion_for("prior_defect").lower()
    assert "repeatedly" not in text
    assert "keep breaking" not in text
    assert "regression test" in text


def test_ownership_suggestion_holds_where_one_person_has_most_commits():
    # The marker also fires on three minor contributors beside a majority owner,
    # so naming an owner is advice only for a file that has none.
    text = suggestion_for("ownership_risk")
    assert "assign a clear owner" not in text.lower()
    assert "If nobody is responsible" in text
