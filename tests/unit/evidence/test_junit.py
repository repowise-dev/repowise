"""JUnit XML test reports: read as test timings, placed on their test files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.evidence.add import (
    EvidenceRefusedError,
    evidence_report_dir,
    prepare_evidence,
    prepare_evidence_files,
)
from repowise.core.evidence.format_v1 import EvidenceFormatError, parse_evidence
from repowise.core.evidence.ingest import join_entries, place_test_entries, rebase_test_entries
from repowise.core.evidence.profile_formats import detect_profile_format, junit

# pytest --junitxml, default xunit2 family: no file attribute.
PYTEST_XUNIT2 = b"""<?xml version="1.0" encoding="utf-8"?>
<testsuites><testsuite name="pytest" errors="0" failures="1" skipped="1" tests="4" time="1.2">
<testcase classname="tests.test_cart.TestCart" name="test_adds[1-a]" time="0.900" />
<testcase classname="tests.test_cart.TestCart" name="test_removes" time="0.010"><failure message="x">boom</failure></testcase>
<testcase classname="tests.test_cart" name="test_module_level" time="0.002"><skipped message="s" /></testcase>
<testcase classname="tests.test_cart" name="test_errors" time="0.003"><error message="e" /></testcase>
</testsuite></testsuites>
"""

# junit_family=xunit1 adds file and line.
PYTEST_XUNIT1 = b"""<testsuite name="pytest" tests="1">
<testcase classname="tests.test_cart.TestCart" file="tests/test_cart.py" line="3" name="test_adds" time="0.5" />
</testsuite>
"""

# Maven Surefire / Gradle: one file per class; JUnit 5 names carry their argument list.
SUREFIRE = b"""<?xml version="1.0" encoding="UTF-8"?>
<!-- generated -->
<testsuite name="com.acme.CartTest" time="0.31" tests="2" errors="0" skipped="0" failures="0">
<properties><property name="java.version" value="21"/></properties>
<testcase name="addsItem()" classname="com.acme.CartTest" time="0.3"/>
<testcase name="totals(int)[1]" classname="com.acme.CartTest$Totals" time="0.01"/>
<system-out>noise</system-out>
</testsuite>
"""

# Vitest's junit reporter names the file as the classname.
VITEST = b"""<testsuites name="vitest tests" tests="1">
<testsuite name="src/cart.test.ts" tests="1">
<testcase classname="src/cart.test.ts" name="cart &gt; adds an item" time="0.004" />
</testsuite></testsuites>
"""

# jest-junit's default: a title, no file.
JEST = b"""<testsuites name="jest tests"><testsuite name="cart">
<testcase classname="cart adds an item" name="cart adds an item" time="0.004" />
</testsuite></testsuites>
"""


# jest-junit as ``evidence setup`` runs it: the classname is the file, repo-relative
# through the unit's path prefix.
JEST_SETUP = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="jest tests" tests="3"><testsuite name="cart" tests="2">
<testcase classname="web/src/cart.test.ts" name="cart adds an item" time="0.5" />
<testcase classname="web/src/cart.test.ts" name="cart removes an item" time="0.1" />
</testsuite><testsuite name="pay" tests="1">
<testcase classname="web/src/pay.test.ts" name="pay charges" time="0.2" />
</testsuite></testsuites>
"""

# rspec_junit_formatter: one <testsuite>; the classname is the spec file dotted,
# each case names the spec as RSpec spells it.
RSPEC = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuite name="rspec" tests="2" failures="1" errors="0" skipped="0" time="0.007">
<testcase classname="spec.a_spec" name="A adds an item" file="./spec/a_spec.rb" time="0.005" />
<testcase classname="spec.a_spec" name="A removes an item" file="./spec/a_spec.rb" time="0.002"><failure message="expected 2, got 1">Failure/Error: expect(a.size).to eq(2)</failure></testcase>
</testsuite>
"""

# PHPUnit --log-junit: the suite and each case name the test file, as an absolute
# path; the classname is what places the cases on the indexed file.
PHPUNIT = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites><testsuite name="ATest" file="/repo/tests/ATest.php" tests="2" assertions="2" failures="1" errors="0" skipped="0" time="0.006">
<testcase name="testAdds" class="ATest" classname="ATest" file="/repo/tests/ATest.php" line="8" assertions="1" time="0.004" />
<testcase name="testRemoves" class="ATest" classname="ATest" file="/repo/tests/ATest.php" line="13" assertions="1" time="0.002"><failure type="PHPUnit\\Framework\\ExpectationFailedException">ATest::testRemoves
Failed asserting that false is true.</failure></testcase>
</testsuite></testsuites>
"""

# What ``cargo llvm-cov nextest --profile ci`` wrote (cargo-nextest 0.9.152): the
# classname is the test binary (crate, or crate::integration-test), the name the
# test's module path inside it.
NEXTEST = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites name="nextest-run" tests="3" skipped="0" failures="0" errors="0" uuid="540d67c4-0fa1-4997-a004-d185cec53707" timestamp="2026-11-27T19:48:04.591+05:30" time="0.012">
    <testsuite name="nx" tests="2" skipped="0" errors="0" failures="0">
        <testcase name="cart::tests::totals" classname="nx" timestamp="2026-11-27T19:48:04.591+05:30" time="0.006"/>
        <testcase name="tests::adds" classname="nx" timestamp="2026-11-27T19:48:04.591+05:30" time="0.006"/>
    </testsuite>
    <testsuite name="nx::basic" tests="1" skipped="0" errors="0" failures="0">
        <testcase name="integration" classname="nx::basic" timestamp="2026-11-27T19:48:04.597+05:30" time="0.006"/>
    </testsuite>
</testsuites>
"""


def _doc(data: bytes):
    return parse_evidence(json.dumps(junit.to_v1(data)))


@pytest.mark.parametrize(
    "data", [PYTEST_XUNIT2, PYTEST_XUNIT1, SUREFIRE, VITEST, JEST, NEXTEST, RSPEC, PHPUNIT]
)
def test_every_runner_shape_is_detected_as_junit(data: bytes) -> None:
    assert detect_profile_format(data) == "junit"


def test_other_xml_is_not_junit() -> None:
    assert detect_profile_format(b'<?xml version="1.0"?><coverage line-rate="1"/>') is None


@pytest.mark.parametrize("encoding", ["utf-16-le", "utf-16-be"])
def test_utf16_junit_is_detected_and_read(encoding: str) -> None:
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>'
        '<testsuite><testcase name="adds" time="1"/></testsuite>'
    )
    bom = b"\xff\xfe" if encoding == "utf-16-le" else b"\xfe\xff"
    data = bom + xml.encode(encoding)

    assert detect_profile_format(data) == "junit"
    (entry,) = _doc(data).entries
    assert entry["test_id"] == "adds"
    assert entry["duration_s"] == 1.0
    assert entry["outcome"] == "passed"


def test_utf16_unrelated_xml_is_not_detected_as_junit() -> None:
    assert detect_profile_format('<?xml version="1.0"?><coverage/>'.encode("utf-16")) is None


def test_pytest_cases_keep_their_classname_until_placed() -> None:
    doc = _doc(PYTEST_XUNIT2)

    assert doc.kind == "test_timing"
    assert [(e["test_id"], e["outcome"], e["duration_s"]) for e in doc.entries] == [
        ("tests.test_cart.TestCart::test_adds[1-a]", "passed", 0.9),
        ("tests.test_cart.TestCart::test_removes", "failed", 0.01),
        ("tests.test_cart::test_module_level", "skipped", 0.002),
        ("tests.test_cart::test_errors", "error", 0.003),
    ]
    # Class or module fixtures run inside the first test of each classname.
    assert [e["first_in_class"] for e in doc.entries] == [True, False, False, True]


def test_skipped_cases_do_not_consume_first_in_class_marker() -> None:
    data = b'''<testsuite>
      <testcase classname="CartTest" name="skip" time="0"><skipped/></testcase>
      <testcase classname="CartTest" name="runs" time="1"/>
      <testcase classname="CartTest" name="runs_again" time="2"/>
      <testcase classname="OnlySkipped" name="skip" time="0"><skipped/></testcase>
    </testsuite>'''

    entries = _doc(data).entries
    assert [e["outcome"] for e in entries] == ["skipped", "passed", "passed", "skipped"]
    assert [e["duration_s"] for e in entries] == [0.0, 1.0, 2.0, 0.0]
    assert [e["first_in_class"] for e in entries] == [False, True, False, False]


def test_a_disabled_googletest_case_did_not_run() -> None:
    data = b'''<testsuites name="AllTests"><testsuite name="Cart">
      <testcase name="DISABLED_Later" status="notrun" result="suppressed" time="0." classname="Cart"/>
      <testcase name="Adds" status="run" result="completed" time="0.01" classname="Cart"/>
    </testsuite></testsuites>'''

    entries = _doc(data).entries
    assert [e["outcome"] for e in entries] == ["skipped", "passed"]
    assert [e["first_in_class"] for e in entries] == [False, True]


def test_nextest_cases_keep_their_binary_and_are_never_placed_by_it() -> None:
    doc = _doc(NEXTEST)

    assert doc.kind == "test_timing"
    assert [(e["test_id"], e["outcome"], e["duration_s"]) for e in doc.entries] == [
        ("nx::cart::tests::totals", "passed", 0.006),
        ("nx::tests::adds", "passed", 0.006),
        ("nx::basic::integration", "passed", 0.006),
    ]
    # The classname is a crate, not a module path: a file named like the crate
    # never takes the crate's tests.
    placed = place_test_entries(doc, ["src/nx.rs", "src/lib.rs", "src/cart.rs", "tests/basic.rs"])
    assert [e.get("test_file") for e in placed.entries] == [None, None, None]


def test_combined_nextest_reports_stay_unplaced_with_same_stem_decoy() -> None:
    first = b"""<testsuites name="nextest-run">
      <testsuite name="cart"><testcase name="adds" classname="cart" time="1"/></testsuite>
    </testsuites>"""
    second = b"""<testsuites name="nextest-run">
      <testsuite name="cart">
        <testsuite name="nested"><testcase name="removes" classname="cart" time="1"/></testsuite>
      </testsuite>
    </testsuites>"""

    single_placed = place_test_entries(_doc(first), ["src/cart.rs"])
    assert [e.get("test_file") for e in single_placed.entries] == [None]

    combined = junit.combine([first, second])
    assert [e.get("test_file") for e in place_test_entries(_doc(combined), ["src/cart.rs"]).entries] == [
        None,
        None,
    ]
    # Re-combining preserves the per-suite nextest marker.
    recombined = junit.combine([junit.combine([first]), second])
    assert [e.get("test_file") for e in place_test_entries(_doc(recombined), ["src/cart.rs"]).entries] == [
        None,
        None,
    ]


def test_combined_mixed_nextest_and_ordinary_junit_keeps_ordinary_placement() -> None:
    nextest = b"""<testsuites name="nextest-run">
      <testsuite name="cart"><testcase name="adds" classname="cart" time="1"/></testsuite>
    </testsuites>"""
    ordinary = b"""<testsuites>
      <testsuite name="pytest">
        <testcase classname="tests.test_cart.TestCart" name="test_adds" time="0.5"/>
      </testsuite>
    </testsuites>"""

    combined = junit.combine([nextest, ordinary])
    placed = place_test_entries(_doc(combined), ["src/cart.rs", "tests/test_cart.py"])
    assert [e.get("test_file") for e in placed.entries] == [None, "tests/test_cart.py"]


def test_a_case_that_names_its_file_gets_a_path_id() -> None:
    (entry,) = _doc(PYTEST_XUNIT1).entries

    assert entry["test_id"] == "tests/test_cart.py::TestCart::test_adds"
    assert entry["test_file"] == "tests/test_cart.py"
    assert entry["location"] == {
        "path": "tests/test_cart.py", "function": "TestCart::test_adds", "line": None, "exact": True,
    }
    assert entry["classname"] is None


def test_root_suite_file_matches_wrapped_suite_and_keeps_specific_overrides() -> None:
    suite = b'''<testsuite file="test/cart.test.ts">
      <testcase name="adds" classname="cart suite" time="1"/>
      <testsuite file="test/nested.test.ts">
        <testcase name="nested" classname="nested suite" time="2"/>
        <testcase name="explicit" classname="nested suite" file="test/other.test.ts" time="3"/>
      </testsuite>
    </testsuite>'''
    standalone = _doc(suite).entries
    wrapped = _doc(b"<testsuites>" + suite + b"</testsuites>").entries

    assert [(e["test_id"], e["test_file"]) for e in standalone] == [
        ("test/cart.test.ts::adds", "test/cart.test.ts"),
        ("test/nested.test.ts::nested", "test/nested.test.ts"),
        ("test/other.test.ts::explicit", "test/other.test.ts"),
    ]
    assert [(e["test_id"], e["test_file"]) for e in wrapped] == [
        (e["test_id"], e["test_file"]) for e in standalone
    ]


def test_a_path_classname_is_the_file() -> None:
    (entry,) = _doc(VITEST).entries

    assert entry["test_id"] == "src/cart.test.ts::cart > adds an item"
    assert entry["test_file"] == "src/cart.test.ts"


def test_jest_junit_as_setup_runs_it_names_each_file() -> None:
    entries = _doc(JEST_SETUP).entries

    assert [e["test_id"] for e in entries] == [
        "web/src/cart.test.ts::cart adds an item",
        "web/src/cart.test.ts::cart removes an item",
        "web/src/pay.test.ts::pay charges",
    ]
    assert {e["test_file"] for e in entries} == {"web/src/cart.test.ts", "web/src/pay.test.ts"}
    # Setup shared by a file runs in its first test.
    assert [e["first_in_class"] for e in entries] == [True, False, True]


def test_rspec_and_phpunit_cases_land_on_their_test_files() -> None:
    rspec = place_test_entries(_doc(RSPEC), {"spec/a_spec.rb", "lib/a.rb"})
    # PHPUnit writes absolute file paths; the classname places the cases.
    phpunit = place_test_entries(_doc(PHPUNIT), {"tests/ATest.php", "src/A.php"})

    assert [(e["test_id"], e["test_file"], e["outcome"]) for e in rspec.entries] == [
        ("spec/a_spec.rb::a_spec::A adds an item", "spec/a_spec.rb", "passed"),
        ("spec/a_spec.rb::a_spec::A removes an item", "spec/a_spec.rb", "failed"),
    ]
    assert [(e["test_id"], e["test_file"], e["outcome"]) for e in phpunit.entries] == [
        ("tests/ATest.php::ATest::testAdds", "tests/ATest.php", "passed"),
        ("tests/ATest.php::ATest::testRemoves", "tests/ATest.php", "failed"),
    ]


def test_placing_joins_dotted_names_to_indexed_files() -> None:
    files = {"tests/test_cart.py", "src/test/java/com/acme/CartTest.java", "src/cart.py"}

    pytest_doc = place_test_entries(_doc(PYTEST_XUNIT2), files)
    java_doc = place_test_entries(_doc(SUREFIRE), files)

    assert [e["test_id"] for e in pytest_doc.entries] == [
        "tests/test_cart.py::TestCart::test_adds[1-a]",
        "tests/test_cart.py::TestCart::test_removes",
        "tests/test_cart.py::test_module_level",
        "tests/test_cart.py::test_errors",
    ]
    assert pytest_doc.entries[0]["location"]["function"] == "TestCart::test_adds"
    assert [(e["test_id"], e["location"]["function"]) for e in java_doc.entries] == [
        ("src/test/java/com/acme/CartTest.java::CartTest::addsItem()", "CartTest::addsItem"),
        (
            "src/test/java/com/acme/CartTest.java::CartTest::Totals::totals(int)[1]",
            "CartTest::Totals::totals",
        ),
    ]


def test_a_name_two_files_end_with_is_not_guessed() -> None:
    doc = place_test_entries(_doc(PYTEST_XUNIT2), {"a/tests/test_cart.py", "b/tests/test_cart.py"})

    assert all(e["classname"] and e["location"] is None for e in doc.entries)


def test_an_unplaced_test_keeps_its_timing_and_is_counted() -> None:
    doc = place_test_entries(_doc(JEST), {"src/cart.ts"})

    joined = join_entries(doc, {}, {}, frozenset())

    assert joined.matched == 1
    assert joined.unlinked == {"unplaced": 1}
    (row,) = joined.rows
    assert (row["test_id"], row["symbol_id"], row["duration_s"], row["first_in_class"]) == (
        "cart adds an item::cart adds an item", None, 0.004, True,
    )


def test_reports_combine_into_one_run_and_other_xml_is_left_out() -> None:
    combined = junit.combine([SUREFIRE, b"<failsafe-summary result='0'/>", VITEST])

    assert detect_profile_format(combined) == "junit"
    assert len(_doc(combined).entries) == 3


def test_a_directory_with_no_junit_report_is_refused() -> None:
    with pytest.raises(EvidenceFormatError):
        junit.combine([b"<failsafe-summary result='0'/>"])


def test_an_absolute_path_is_never_stored() -> None:
    data = rb"""<testsuite><testcase classname="/home/u/repo/src/a.test.ts" name="adds"
    file="/home/u/repo/src/a.test.ts" time="1"/><testcase classname="C:\w\a.test.ts" name="b"/>
    </testsuite>"""

    doc = _doc(data)

    assert [(e["test_id"], e["test_file"], e["classname"]) for e in doc.entries] == [
        ("adds", None, None),
        ("b", None, None),
    ]


@pytest.mark.parametrize(
    "data",
    [
        b"<testsuite",
        b"<coverage/>",
        b'<!DOCTYPE t [<!ENTITY a "aaaa">]><testsuite><testcase name="&a;"/></testsuite>',
    ],
)
def test_a_file_that_is_not_junit_is_refused(data: bytes) -> None:
    with pytest.raises(EvidenceFormatError):
        junit.to_v1(data)


def test_a_converted_report_needs_the_commit(tmp_path: Path) -> None:
    with pytest.raises(EvidenceRefusedError) as refused:
        prepare_evidence(SUREFIRE, name="r.xml", checkout_root=tmp_path)

    assert refused.value.option == "--commit"


_ENTITY_REPORT = '<!DOCTYPE t [<!ENTITY a "aaaa">]><testsuite><testcase name="&a;"/></testsuite>'


@pytest.mark.parametrize(
    "data",
    [
        b"\xff\xfe" + _ENTITY_REPORT.encode("utf-16-le"),
        ('<?xml version="1.0" encoding="UTF-16"?>' + _ENTITY_REPORT).encode("utf-16"),
        _ENTITY_REPORT.encode("utf-16-be"),
    ],
    ids=["utf16_bom", "utf16_declared", "utf16_be_no_bom"],
)
def test_a_document_type_is_refused_in_any_encoding(data: bytes) -> None:
    with pytest.raises(EvidenceFormatError, match="document type"):
        junit.to_v1(data)


def test_a_utf16_report_without_a_document_type_reads() -> None:
    data = '<testsuite><testcase classname="a.b" name="t" time="1"/></testsuite>'.encode("utf-16")

    assert [e["test_id"] for e in _doc(data).entries] == ["a.b::t"]


def test_a_file_with_a_document_type_in_a_report_directory_is_left_out() -> None:
    testng = b'<!DOCTYPE testng-results SYSTEM "x.dtd"><testng-results/>'

    combined = junit.combine([testng, SUREFIRE])

    assert len(_doc(combined).entries) == 2


def test_an_absolute_file_falls_back_to_the_classname() -> None:
    data = b"""<testsuite>
    <testcase classname="tests.test_a.TestA" name="test_add" file="/ci/repo/tests/test_a.py"/>
    <testcase classname="tests.test_b.TestB" name="test_add" file="/ci/repo/tests/test_b.py"/>
    </testsuite>"""

    doc = place_test_entries(_doc(data), {"tests/test_a.py", "tests/test_b.py"})

    assert [e["test_id"] for e in doc.entries] == [
        "tests/test_a.py::TestA::test_add",
        "tests/test_b.py::TestB::test_add",
    ]
    assert doc.skipped == {}


def test_report_files_read_as_one_run_and_other_files_are_left_out(tmp_path: Path) -> None:

    prepared = prepare_evidence_files(
        [
            ("TEST-com.acme.CartTest.xml", SUREFIRE),
            ("com.acme.CartTest.txt", b"Tests run: 2, Failures: 0"),
            ("failsafe-summary.xml", b"<failsafe-summary result='0'/>"),
            ("vitest.xml", VITEST),
        ],
        checkout_root=tmp_path,
        commit="a" * 40,
    )

    assert prepared.format == "junit"
    assert len(prepared.doc.entries) == 3


def test_a_unit_below_the_root_names_its_tests_from_the_reports_directory() -> None:
    # Vitest in web/ names src/cart.test.ts and writes web/junit.xml.
    files = {"web/src/cart.test.ts", "src/other.ts"}

    (entry,) = rebase_test_entries(_doc(VITEST), files, "web").entries

    assert entry["test_id"] == "web/src/cart.test.ts::cart > adds an item"
    assert (entry["test_file"], entry["location"]["path"]) == ("web/src/cart.test.ts",) * 2


def test_the_reports_directory_wins_over_a_root_file_of_the_same_name() -> None:
    files = {"src/cart.test.ts", "web/src/cart.test.ts"}
    assert rebase_test_entries(_doc(VITEST), files, "web").entries[0]["test_file"] == "web/src/cart.test.ts"
    # Only the root file: the path is kept as given.
    assert rebase_test_entries(_doc(VITEST), {"src/cart.test.ts"}, "web").entries[0]["test_file"] == "src/cart.test.ts"
    # Neither path indexed: nothing to rebase onto.
    assert rebase_test_entries(_doc(VITEST), set(), "web").entries[0]["test_file"] == "src/cart.test.ts"


def test_the_report_directory_is_where_every_file_is(tmp_path: Path) -> None:
    web = tmp_path / "web"
    root_report, web_report = tmp_path / "junit.xml", web / "junit.xml"

    assert evidence_report_dir([web_report], tmp_path) == "web"
    assert evidence_report_dir([web_report, web / "b.xml"], tmp_path) == "web"
    # The root, several directories, or outside the checkout: none.
    assert evidence_report_dir([root_report], tmp_path) == ""
    assert evidence_report_dir([web_report, root_report], tmp_path) == ""
    assert evidence_report_dir([web_report], tmp_path / "other") == ""


def test_the_report_directory_is_part_of_the_run_key() -> None:
    from repowise.core.evidence.ingest import RunProvenance, run_key

    provenance = RunProvenance(
        workload_name="w", workload_class="unit_test", commit_sha="c", checkout_root="r", dirty=False
    )
    keys = {run_key("x", provenance, "test_timing", "c", d) for d in ("", "web", "api")}
    assert len(keys) == 3
    # Only test paths are read from the directory: a profile keeps one key.
    assert run_key("x", provenance, "profile", "c", "web") == run_key("x", provenance, "profile", "c")
    # A run read from the root keeps the key it always had.
    assert run_key("x", provenance, "test_timing", "c") == run_key("x", provenance, "test_timing", "c", "")


# Real reports of one small project: Vitest 3.2 (`--reporter=junit`), Jest 30
# with jest-junit 16 as `evidence setup` runs it (JEST_JUNIT_CLASSNAME={filepath})
# and Mocha 11's xunit reporter with relative paths.
JS_REPORTS = Path(__file__).resolve().parents[2] / "fixtures" / "junit_js"


def _lookup(path: str, *names: str) -> dict:
    from repowise.core.evidence.ingest import IndexedSymbol, symbol_lookup

    return {path: symbol_lookup(IndexedSymbol(f"{path}::{n}", n, n, i + 1) for i, n in enumerate(names))}


@pytest.mark.parametrize(
    ("report", "path", "cases"),
    [("vitest.xml", "test/cart.test.ts", 5), ("jest.xml", "test/cart.test.js", 3),
     ("mocha.xml", "test/cart.test.js", 1)],
)
def test_js_cases_join_their_test_file_never_a_helper_of_the_same_name(report, path, cases) -> None:
    doc = _doc((JS_REPORTS / report).read_bytes())
    # The test file declares a helper named like one of its cases (`parse`).
    joined = join_entries(doc, _lookup(path, "parse"), {path: "test"}, frozenset())

    assert (joined.matched, dict(joined.unlinked)) == (cases, {})
    assert {r["symbol_id"] for r in joined.rows} == {f"{path}::__module__"}
    assert all(r["test_id"].startswith(f"{path}::") for r in joined.rows)


def test_a_js_case_of_a_file_the_index_lacks_is_kept_without_it() -> None:
    joined = join_entries(_doc(VITEST), {}, {}, frozenset())

    assert joined.unlinked == {"unknown_file": 1}
    assert joined.rows[0]["symbol_id"] is None


def test_a_pytest_case_still_joins_its_own_function() -> None:
    doc = _doc(PYTEST_XUNIT1)
    path = doc.entries[0]["test_file"]
    functions = [e["location"]["function"] for e in doc.entries if e["location"]]

    joined = join_entries(doc, _lookup(path, *functions), {path: "test"}, frozenset())

    assert {r["symbol_id"] for r in joined.rows} == {f"{path}::{f}" for f in functions}


def test_only_javascript_and_typescript_cases_join_their_file() -> None:
    report = b"""<testsuite>
<testcase classname="src/calc_test.cc" name="parse" time="0.1"/>
<testcase classname="web/Cart.Test.TS" name="adds" time="0.1"/>
</testsuite>"""
    lookup = {**_lookup("src/calc_test.cc", "parse"), **_lookup("web/Cart.Test.TS", "adds")}

    joined = join_entries(_doc(report), lookup, {}, frozenset())

    # A C++ case keeps the name lookup; an upper-case TypeScript suffix is still TypeScript.
    assert [r["symbol_id"] for r in joined.rows] == [
        "src/calc_test.cc::parse", "web/Cart.Test.TS::__module__",
    ]


def test_a_v1_test_that_names_its_function_keeps_it() -> None:
    doc = parse_evidence(json.dumps({
        "format": "repowise-evidence-v1", "kind": "test_timing", "tool": {"name": "junit"},
        "tests": [{"id": "test/cart.test.js::addsItem", "path": "test/cart.test.js",
                   "function": "addsItem", "duration_s": 0.1, "outcome": "passed"}],
    }))

    joined = join_entries(doc, _lookup("test/cart.test.js", "addsItem"), {}, frozenset())

    assert joined.rows[0]["symbol_id"] == "test/cart.test.js::addsItem"
