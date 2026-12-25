"""The remediation document's frozen shape: ids, vocabularies and the fixture."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from repowise.core.report.remediation.model import package_id, unit_id, validate

FIXTURE = Path(__file__).parents[2] / "fixtures" / "remediation" / "document_v1.json"


def _doc() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_fixture_is_valid() -> None:
    assert validate(_doc()) == []


def test_unit_id_is_stable_and_separates_fields() -> None:
    a = unit_id("shop", "complexity", "finding", "a.py::f")
    assert a == unit_id("shop", "complexity", "finding", "a.py::f")
    assert a.startswith("ru_") and len(a) == 15
    assert a != unit_id("shop", "complexity", "finding", "a.py::g")
    assert unit_id("ab", "c", "d", "e") != unit_id("a", "bc", "d", "e")


def test_package_id_is_deterministic() -> None:
    assert package_id("Shop", "Payments API", "security") == "wp-shop-payments-api-security"
    assert package_id("shop", None, "tests", 2) == "wp-shop-root-tests-2"
    assert package_id("shop", "x", "tests", rerun=2) == "wp-shop-x-tests-r2"


def test_validate_reports_bad_vocabulary_and_dangling_refs() -> None:
    doc = copy.deepcopy(_doc())
    doc["units"][0]["theme"] = "cloud"
    doc["packages"][0]["units"].append("ru_missing")
    doc["packages"][1]["depends_on"].append({"package": "wp-x", "rule": "dep.tests_first"})
    doc["quick_wins"].append("ru_nope")
    errors = validate(doc)
    assert any("theme" in e for e in errors)
    assert any("unknown unit ru_missing" in e for e in errors)
    assert any("unknown package wp-x" in e for e in errors)
    assert any("quick_wins" in e for e in errors)


def test_validate_reports_duplicate_package_ids() -> None:
    doc = _doc()
    doc["packages"].append(copy.deepcopy(doc["packages"][0]))
    assert "document: duplicate package ids" in validate(doc)
