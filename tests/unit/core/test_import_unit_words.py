"""A Go or Swift import names a package or module, so an importer count is not the file's."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from repowise.core.analysis.health.biomarkers.base import FileContext, users_text
from repowise.core.analysis.health.biomarkers.brain_method import BrainMethodDetector
from repowise.core.analysis.health.biomarkers.untested_hotspot import UntestedHotspotDetector
from repowise.core.analysis.health.fix_first import text
from repowise.core.analysis.patch_coverage import risk_words
from repowise.core.analysis.patch_coverage.risk import IndexFacts, assess_file_risk
from repowise.core.analysis.risk_semantics import dependents_clause
from repowise.core.generation.page_generator.front_page import _CODE_BUILT
from repowise.core.ingestion.languages.registry import REGISTRY
from repowise.server.mcp_server.tool_risk.history import coupling_count, risk_summary


@pytest.mark.parametrize(
    ("path", "unit"),
    [("model/user.go", "package"), ("Models/Zed.swift", "module"), ("a/b.py", ""), ("x", "")],
)
def test_import_unit_is_read_from_the_language(path, unit):
    assert REGISTRY.import_unit(path) == unit


def test_a_count_names_whose_users_it_counts():
    assert dependents_clause(13) == "13 direct dependents"
    assert dependents_clause(13, "package") == "its package has 13 direct dependents"
    assert text.uses_it(13, unit="package") == "its package is used by 13 files"
    assert text.uses_it(13, function=True) == "its file is used by 13 files"
    assert text.users_label("a.swift", function=True) == "files that use its module"


def test_a_zero_is_not_read_as_unused():
    said = dependents_clause(0, "module")
    assert "0" not in said
    assert "not known" in said


def _summary(target: str, count: int) -> str:
    card = {
        "commit_count_capped": False,
        "primary_owner": "Ann",
        "bus_factor": 2,
        "risk_type": "stable",
        "hotspot_score": 0.1,
        "is_hotspot": False,
        "trend": "stable",
        "change_pattern": "feature-active",
        "owner_pct": 0.5,
        "owner_line_pct": None,
    }
    return risk_summary(target, SimpleNamespace(commit_count_total=3), card, None, count, 0)


def test_risk_summary_and_coupling_follow_the_unit():
    assert "its package has 13 direct dependents" in _summary("model/subscription.go", 13)
    plain = _summary("a.py", 13)
    assert "13 direct dependents" in plain
    assert "its " not in plain
    assert coupling_count("model/subscription.go", 13) == 0
    assert coupling_count("a.py", 13) == 13


def test_the_package_sentence_still_counts_as_built_from_code():
    assert _CODE_BUILT.search("`user.go` is in a package imported by 13 files.")


def _central(path: str) -> FileContext:
    return FileContext(
        file_path=path,
        language="go",
        nloc=200,
        has_test_file=False,
        module=None,
        dependents_count=13,
        git_meta={"is_hotspot": True, "commit_count_90d": 9},
    )


def test_a_finding_names_the_package_its_dependents_use():
    go, py = _central("model/user.go"), _central("a.py")
    assert users_text(go) == "13 dependents of its package"
    assert users_text(py) == "13 dependents"
    assert UntestedHotspotDetector().gate(go)["dependents_of"] == "package"
    assert "dependents_of" not in UntestedHotspotDetector().gate(py)
    assert BrainMethodDetector().gate(go)["dependents_of"] == "package"


def test_patch_coverage_risk_names_the_package():
    index = IndexFacts(hotspot=True, bug_magnet=False, dependents=13)
    assert risk_words(assess_file_risk("model/user.go", None, index)).endswith("dependents of its package")
    assert assess_file_risk("a.py", None, index).to_dict().get("dependents_of") is None
