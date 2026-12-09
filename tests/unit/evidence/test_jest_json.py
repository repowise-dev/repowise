"""Jest and Vitest JSON reports: sniffed, written as a v1 test-timing document.

``tests/fixtures/jest_json`` holds ``jest --json`` (jest 29) and ``vitest run
--reporter=json`` (vitest 3) over one file: a passing, a failing, a skipped, a
todo and a top-level test. Failure messages are blanked and the absolute path
replaced with ``/work/shop``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.ingest import IndexedSymbol, join_entries
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats

FIXTURE = Path(__file__).parents[2] / "fixtures" / "jest_json"
ROOT = Path("/work/shop")
CHECKOUT = "/work/shop"


def _tests(data: bytes, root: Path | None = ROOT) -> list[dict]:
    doc = profile_formats.get("jest-json").to_v1(data, root)
    assert doc["kind"] == "test_timing"
    parse_evidence(json.dumps(doc))
    return doc["tests"]


def _report(name: str, *cases: dict) -> bytes:
    suite = {"name": name, "assertionResults": list(cases)}
    return json.dumps({"numTotalTestSuites": 1, "testResults": [suite]}).encode()


def _case(title: str, status: str = "passed", duration: object = 5, *ancestors: str) -> dict:
    return {
        "ancestorTitles": list(ancestors),
        "title": title,
        "status": status,
        "duration": duration,
    }


@pytest.mark.parametrize("runner", ["jest", "vitest"])
def test_each_runners_report_is_timed_by_file_and_titles(runner: str) -> None:
    data = (FIXTURE / f"{runner}.json").read_bytes()

    assert detect_profile_format(data[:4096]) == "jest-json"
    tests = _tests(data)

    assert [(t["id"], t["outcome"]) for t in tests] == [
        ("src/cart.test.js::cart > adds an item", "passed"),
        ("src/cart.test.js::cart > totals > parse() handles [x]", "failed"),
        ("src/cart.test.js::cart > is skipped", "skipped"),
        ("src/cart.test.js::cart > is a todo", "skipped"),
        ("src/cart.test.js::renders", "passed"),
    ]
    assert {t["path"] for t in tests} == {"src/cart.test.js"}
    # A test that did not run is never timed as 0.
    assert [t["duration_s"] is None for t in tests] == [False, False, True, True, False]
    assert [t["first_in_class"] for t in tests] == [True, False, False, False, False]


def test_milliseconds_become_seconds_and_a_bad_duration_is_none() -> None:
    data = _report(
        f"{CHECKOUT}/a.test.js",
        _case("slow", duration=1500),
        _case("negative", duration=-1),
        _case("text", duration="5"),
    )

    assert [t["duration_s"] for t in _tests(data)] == [1.5, None, None]


def test_no_title_is_linked_to_a_function_of_the_same_name() -> None:
    """``it()`` callbacks have no symbol; a helper named like a title is not the test."""
    path = "a.test.js"
    helpers = ("renders", "parse", "cart")
    by_file = {path: {name: [IndexedSymbol(f"{path}::{name}", name, name, 1)] for name in helpers}}
    data = _report(
        f"{CHECKOUT}/{path}",
        _case("renders"),
        _case("parse() works"),
        _case("parse[0]"),
        _case("adds", "passed", 5, "cart"),
    )
    doc = parse_evidence(json.dumps(profile_formats.get("jest-json").to_v1(data, ROOT)))

    joined = join_entries(doc, by_file, {}, frozenset())

    assert [row["symbol_id"] for row in joined.rows] == [None] * 4
    assert joined.unlinked == {"unknown_symbol": 4}


@pytest.mark.parametrize(
    ("name", "root", "expected"),
    [
        (r"D:\work\shop\src\a.test.js", Path("d:/work/shop"), "src/a.test.js"),
        ("/elsewhere/src/a.test.js", ROOT, None),
        ("/work/shop-two/a.test.js", ROOT, None),
        ("/work/shop/../secret/a.test.js", ROOT, None),
        ("/work/shop/a.test.js", None, None),
    ],
)
def test_a_file_is_placed_only_inside_the_checkout(
    name: str, root: Path | None, expected: str | None
) -> None:
    (test,) = _tests(_report(name, _case("t")), root)

    assert test.get("path") == expected
    # An unplaced test keeps its timing, without the machine's own path in its id.
    assert test["id"] == ("t" if expected is None else f"{expected}::t")
    assert test["duration_s"] == 0.005


@pytest.mark.parametrize(
    "data",
    [
        b'{"numTotalTestSuites": 1, "testResults": [',
        b'{"numTotalTestSuites": 1}',
        _report("/work/shop/broken.test.js"),
    ],
)
def test_a_report_with_no_test_is_refused(data: bytes) -> None:
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("jest-json").to_v1(data, ROOT)
