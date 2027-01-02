from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.add import prepare_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.ingest import IndexedSymbol, resolve_location, symbol_lookup
from repowise.core.evidence.profile_formats import (
    SNIFF_BYTES,
    detect_profile_format,
    profile_formats,
)
from repowise.core.ingestion import FileTraverser
from repowise.core.ingestion.parser import ASTParser

FIXTURES = Path(__file__).parents[2] / "fixtures"
FIXTURE = FIXTURES / "evidence" / "jmh.json"
REPO = FIXTURES / "evidence" / "jmh_repo"
SHA = "a" * 40
MIDDLE_DOT = "·"
MOJIBAKE_DOT = "\u00c2\u00b7"
CART_JAVA = "src/jmh/java/com/acme/CartBench.java"
PARSE_KOTLIN = "src/jmh/kotlin/com/acme/kt/ParseBench.kt"


def _to_v1(data: Any, root: Path | None = None) -> dict:
    raw = data if isinstance(data, bytes) else json.dumps(data).encode()
    return profile_formats.get("jmh").to_v1(raw, root)


def _parsed(data: bytes, root: Path | None = REPO) -> list[dict]:
    doc = parse_evidence(json.dumps(profile_formats.get("jmh").to_v1(data, root)))
    assert (doc.kind, doc.tool_name) == ("benchmark", "jmh")
    return list(doc.entries)


def _metric(score: Any = 2.0, unit: str | None = "us/op", **extra: Any) -> dict:
    metric: dict[str, Any] = {"score": score, **extra}
    if unit is not None:
        metric["scoreUnit"] = unit
    return metric


def _result(**overrides: Any) -> dict:
    result: dict[str, Any] = {
        "jmhVersion": "1.37",
        "benchmark": "com.acme.CartBench.total",
        "mode": "avgt",
        "forks": 1,
        "measurementIterations": 3,
        "primaryMetric": _metric(),
        "secondaryMetrics": {},
    }
    result.update(overrides)
    return result


def _entry(root: Path | None = None, **overrides: Any) -> dict:
    return _to_v1([_result(**overrides)], root)["benchmarks"][0]


def _source_tree(root: Path, *relative: str) -> Path:
    for rel in relative:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("class Stub {}\n")
    return root


def _detect_without_jmh(head: bytes) -> str | None:
    sample = head[:SNIFF_BYTES]
    return next(
        (name for name, fmt in profile_formats.all() if name != "jmh" and fmt.sniff(sample)), None
    )


def test_jmh_json_output_is_sniffed_from_its_content() -> None:
    data = FIXTURE.read_bytes()
    assert detect_profile_format(data[:SNIFF_BYTES]) == "jmh"
    assert detect_profile_format(data) == "jmh"
    assert profile_formats.get("jmh").read is None
    assert profile_formats.get("jmh").needs_checkout


def test_jmh_is_registered_right_after_benchmarkdotnet() -> None:
    names = [name for name, _ in profile_formats.all()]
    assert names.index("jmh") == names.index("benchmarkdotnet") + 1


def test_a_byte_order_mark_does_not_hide_the_format() -> None:
    data = FIXTURE.read_bytes()
    assert detect_profile_format(b"\xef\xbb\xbf" + data) == "jmh"
    assert len(_parsed(b"\xef\xbb\xbf" + data)) == 3


def test_leading_whitespace_and_a_space_inside_the_opening_do_not_hide_the_format() -> None:
    data = FIXTURE.read_bytes()
    assert detect_profile_format(b"\n\n  " + data) == "jmh"
    assert detect_profile_format(b"[\n\n   {" + data.split(b"{", 1)[1]) == "jmh"


def test_compact_and_key_sorted_reserialisations_are_still_sniffed() -> None:
    parsed = json.loads(FIXTURE.read_bytes())
    compact = json.dumps(parsed, separators=(",", ":")).encode()
    sorted_keys = json.dumps(parsed, sort_keys=True).encode()
    sorted_compact = json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode()
    for data in (compact, sorted_keys, sorted_compact):
        assert detect_profile_format(data[:SNIFF_BYTES]) == "jmh"
        assert len(_parsed(data)) == 3


def test_a_result_with_long_jvm_arguments_is_still_sniffed() -> None:
    first = _result(jvmArgs=["-Dflag=" + "x" * 50 for _ in range(40)])
    data = json.dumps([first, _result()], indent=4).encode()
    assert detect_profile_format(data[:SNIFF_BYTES]) == "jmh"


@pytest.mark.parametrize(
    "head",
    [
        b"[]",
        b"[{}]",
        b'[{"benchmark": "a.B.c"}]',
        b'[{"jmhVersion": "1.37"}]',
        b'{"jmhVersion": "1.37", "benchmark": "a.B.c"}',
        b'{"results": [{"jmhVersion": "1.37", "benchmark": "a.B.c"}]}',
        b'["jmhVersion", "benchmark"]',
        b"[1, 2, 3]",
        b'[{"event_id": "a", "platform": "python", "exception": {"values": []}}]',
        b'[{"id": "1", "title": "ZeroDivisionError", "shortId": "APP-1", "count": "3"}]',
        b'[{"name": "benchmark", "version": "jmhVersion"}]',
        b"jmhVersion benchmark",
    ],
    ids=lambda head: head[:30].decode(),
)
def test_other_json_and_near_misses_are_not_claimed(head: bytes) -> None:
    assert detect_profile_format(head) != "jmh"


def test_a_sentry_event_array_is_not_claimed() -> None:
    events = [
        {
            "event_id": "a" * 32,
            "platform": "python",
            "release": "1.0",
            "exception": {"values": [{"type": "ValueError", "value": "benchmark failed"}]},
        }
        for _ in range(3)
    ]
    data = json.dumps(events, indent=2).encode()
    assert detect_profile_format(data) != "jmh"
    assert detect_profile_format(data) == _detect_without_jmh(data)


def _other_fixture_files() -> list[Path]:
    roots = (FIXTURES / "evidence", FIXTURES / "go_bench")
    files = [p for root in roots for p in sorted(root.rglob("*")) if p.is_file()]
    return [p for p in files if p != FIXTURE and REPO not in p.parents]


def test_the_fixture_set_to_compare_is_not_empty() -> None:
    assert len(_other_fixture_files()) > 30


def test_no_other_fixture_is_claimed_by_jmh() -> None:
    claimed = [
        p.name for p in _other_fixture_files() if detect_profile_format(p.read_bytes()) == "jmh"
    ]
    assert claimed == []


def test_every_other_fixture_detects_as_it_did_without_jmh() -> None:
    changed = {
        str(p.relative_to(FIXTURES)): (
            detect_profile_format(p.read_bytes()),
            _detect_without_jmh(p.read_bytes()),
        )
        for p in _other_fixture_files()
        if detect_profile_format(p.read_bytes()) != _detect_without_jmh(p.read_bytes())
    }
    assert changed == {}


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (FIXTURES / "evidence" / "hyperfine.json", "hyperfine"),
        (FIXTURES / "evidence" / "pytest_benchmark.json", "pytest-benchmark"),
        (FIXTURES / "evidence" / "vitest_bench.json", "vitest-bench"),
        (FIXTURES / "evidence" / "criterion" / "sort" / "32" / "new" / "estimates.json", "criterion"),
        (FIXTURES / "go_bench" / "bench.json", "go-bench"),
        (FIXTURES / "go_bench" / "bench.txt", "go-bench"),
    ],
    ids=["hyperfine", "pytest-benchmark", "vitest-bench", "criterion", "go-json", "go-text"],
)
def test_neighbouring_benchmark_formats_keep_their_detection(path: Path, expected: str) -> None:
    assert detect_profile_format(path.read_bytes()[:SNIFF_BYTES]) == expected


def test_the_fixture_ingests_one_series_per_benchmark_and_mode() -> None:
    entries = _parsed(FIXTURE.read_bytes())
    assert [e["name"] for e in entries] == [
        "com.acme.CartBench.total (thrpt)",
        "com.acme.CartBench.total (avgt)",
        "com.acme.CartBench.totalWithParams (avgt) [kind=b, size=1000]",
    ]


def test_the_fixture_throughput_series_is_higher_is_better_in_ops_per_second() -> None:
    thrpt = _parsed(FIXTURE.read_bytes())[0]
    assert (thrpt["unit"], thrpt["lower_is_better"]) == ("ops/s", False)
    assert thrpt["mean"] == pytest.approx(1234567.5)
    assert (thrpt["min"], thrpt["median"], thrpt["max"]) == (1200000.0, 1234000.0, 1260000.0)
    assert thrpt["rounds"] == 3
    assert thrpt["bytes_per_op"] is None


def test_the_fixture_average_time_series_is_lower_is_better_in_nanoseconds() -> None:
    avgt = _parsed(FIXTURE.read_bytes())[1]
    assert (avgt["unit"], avgt["lower_is_better"]) == ("ns", True)
    assert avgt["mean"] == pytest.approx(812.0)
    assert avgt["min"] == pytest.approx(790.0)
    assert avgt["median"] == pytest.approx(810.0)
    assert avgt["max"] == pytest.approx(836.0)
    assert avgt["bytes_per_op"] == 1368.0
    assert avgt["rounds"] == 3


def test_the_fixture_parameterised_series_names_its_parameters_in_key_order() -> None:
    params = _parsed(FIXTURE.read_bytes())[2]
    assert params["mean"] == pytest.approx(52.4)
    assert (params["unit"], params["lower_is_better"]) == ("ns", True)


def test_the_tool_version_comes_from_the_first_result() -> None:
    doc = _to_v1(FIXTURE.read_bytes())
    assert doc["tool"] == {"name": "jmh", "version": "1.37"}
    assert doc["kind"] == "benchmark"
    assert _to_v1([_result(jmhVersion=None)])["tool"] == {"name": "jmh"}


def test_a_series_is_kept_when_the_checkout_is_not_given() -> None:
    entries = _parsed(FIXTURE.read_bytes(), None)
    assert len(entries) == 3
    assert {e["location"] for e in entries} == {None}


@pytest.mark.parametrize(
    ("unit", "score", "expected_unit", "expected"),
    [
        ("ns/op", 5.0, "ns", 5.0),
        ("us/op", 2.0, "ns", 2000.0),
        ("ms/op", 1.5, "ns", 1.5e6),
        ("s/op", 0.25, "ns", 2.5e8),
        ("min/op", 1.0, "ns", 6e10),
        ("hr/op", 1.0, "ns", 3.6e12),
        ("day/op", 1.0, "ns", 8.64e13),
        ("ops/s", 100.0, "ops/s", 100.0),
        ("ops/ms", 2.0, "ops/s", 2000.0),
        ("ops/us", 2.0, "ops/s", 2e6),
        ("ops/ns", 3.0, "ops/s", 3e9),
        ("ops/min", 120.0, "ops/s", 2.0),
        ("ops/hr", 7200.0, "ops/s", 2.0),
        ("ops/day", 86400.0, "ops/s", 1.0),
        ("furlongs/op", 7.0, "furlongs/op", 7.0),
        ("ops/fortnight", 7.0, "ops/fortnight", 7.0),
        ("B/op", 24.0, "B/op", 24.0),
        ("op/s", 7.0, "op/s", 7.0),
    ],
)
def test_scores_are_converted_to_the_series_unit(
    unit: str, score: float, expected_unit: str, expected: float
) -> None:
    entry = _entry(primaryMetric=_metric(score, unit))
    assert entry["unit"] == expected_unit
    assert entry["mean"] == pytest.approx(expected)


def test_percentiles_are_converted_with_the_same_factor_as_the_score() -> None:
    percentiles = {"0.0": 1.0, "50.0": 2.0, "100.0": 4.0}
    entry = _entry(primaryMetric=_metric(2.5, "us/op", scorePercentiles=percentiles))
    assert (entry["min"], entry["median"], entry["max"]) == (1000.0, 2000.0, 4000.0)
    rate = _entry(
        mode="thrpt", primaryMetric=_metric(120.0, "ops/min", scorePercentiles=percentiles)
    )
    assert rate["median"] == pytest.approx(2.0 / 60)


def test_a_missing_unit_leaves_the_unit_unset_and_the_score_as_is() -> None:
    entry = _entry(primaryMetric=_metric(3.0, None))
    assert (entry["unit"], entry["mean"]) == (None, 3.0)
    assert _entry(primaryMetric=_metric(3.0, None, scoreUnit=5))["unit"] is None


@pytest.mark.parametrize(
    ("mode", "lower_is_better"),
    [
        ("thrpt", False),
        ("avgt", True),
        ("sample", True),
        ("ss", True),
        ("all", None),
        ("", None),
        (None, None),
        (5, None),
    ],
)
def test_direction_follows_the_benchmark_mode(mode: Any, lower_is_better: bool | None) -> None:
    assert _entry(mode=mode)["lower_is_better"] is lower_is_better


def test_a_result_without_a_mode_key_has_no_direction() -> None:
    result = _result()
    del result["mode"]
    entry = _to_v1([result])["benchmarks"][0]
    assert entry["lower_is_better"] is None
    assert entry["name"] == "com.acme.CartBench.total"


def test_the_same_benchmark_in_two_modes_is_two_series() -> None:
    doc = _to_v1([_result(mode="thrpt"), _result(mode="avgt"), _result(mode="sample")])
    names = [b["name"] for b in doc["benchmarks"]]
    assert names == [
        "com.acme.CartBench.total (thrpt)",
        "com.acme.CartBench.total (avgt)",
        "com.acme.CartBench.total (sample)",
    ]
    assert len(parse_evidence(json.dumps(doc)).entries) == 3


def test_the_same_benchmark_with_different_parameters_is_different_series() -> None:
    doc = _to_v1([_result(params={"size": "10"}), _result(params={"size": "1000"})])
    assert [b["name"] for b in doc["benchmarks"]] == [
        "com.acme.CartBench.total (avgt) [size=10]",
        "com.acme.CartBench.total (avgt) [size=1000]",
    ]


def test_parameters_are_named_in_sorted_key_order_whatever_order_they_arrive() -> None:
    forward = _entry(params={"alpha": "1", "mid": "2", "zeta": "3"})["name"]
    backward = _entry(params={"zeta": "3", "mid": "2", "alpha": "1"})["name"]
    assert forward == backward == "com.acme.CartBench.total (avgt) [alpha=1, mid=2, zeta=3]"


@pytest.mark.parametrize("params", [{}, None, [], "size=1"])
def test_an_empty_or_malformed_params_value_adds_no_suffix(params: Any) -> None:
    assert _entry(params=params)["name"] == "com.acme.CartBench.total (avgt)"


def test_a_name_at_the_length_limit_is_kept_whole() -> None:
    benchmark = "a." + "B" * 499 + ".run"
    name = _entry(benchmark=benchmark)["name"]
    assert len(name) == 512
    assert name == f"{benchmark} (avgt)"


def test_a_name_over_the_length_limit_is_cut_and_ends_in_a_hash_of_the_whole_name() -> None:
    benchmark = "com.acme." + "B" * 600 + ".run"
    full = f"{benchmark} (avgt)"
    name = _entry(benchmark=benchmark)["name"]
    digest = hashlib.sha256(full.encode()).hexdigest()[:8]
    assert len(name) == 512
    assert name.endswith(f" #{digest}")
    assert name.startswith("com.acme.BBBB")


def test_long_names_that_differ_only_past_the_cut_stay_distinct_series() -> None:
    shared = "com.acme." + "B" * 600
    names = [_entry(benchmark=f"{shared}{tail}.run")["name"] for tail in ("X", "Y")]
    assert names[0] != names[1]
    assert {len(n) for n in names} == {512}
    assert _entry(benchmark=f"{shared}X.run")["name"] == names[0]


def test_a_long_parameter_list_is_cut_the_same_way() -> None:
    name = _entry(params={f"p{i:03d}": "v" * 20 for i in range(40)})["name"]
    assert len(name) == 512
    assert name.count(" #") == 1


def test_a_non_ascii_name_is_cut_by_characters_and_hashed() -> None:
    name = _entry(benchmark="com.acme." + "é" * 700 + ".run")["name"]
    assert len(name) == 512
    assert name[-9:-8] == "#"


@pytest.mark.parametrize("score", [float("nan"), float("inf"), float("-inf")])
def test_a_score_that_is_not_finite_is_dropped_not_stored(score: float) -> None:
    entry = _entry(
        primaryMetric=_metric(score, "us/op", scorePercentiles={"0.0": score, "50.0": 1.0})
    )
    assert entry["mean"] is None
    assert entry["min"] is None
    assert entry["median"] == 1000.0


def test_a_non_finite_score_in_the_raw_text_is_read_like_jmh_writes_it() -> None:
    text = json.dumps([_result()]).replace('"score": 2.0', '"score": NaN')
    entry = _to_v1(text.encode())["benchmarks"][0]
    assert entry["mean"] is None


@pytest.mark.parametrize("score", ["12.5", True, False, None, [1.0], {"v": 1}])
def test_a_score_that_is_not_a_number_is_dropped(score: Any) -> None:
    assert _entry(primaryMetric=_metric(score))["mean"] is None


def test_an_integer_score_is_read_as_a_number() -> None:
    assert _entry(primaryMetric=_metric(3))["mean"] == 3000.0


def test_missing_percentiles_leave_min_median_and_max_unset() -> None:
    entry = _entry(primaryMetric=_metric(2.0, "us/op"))
    assert (entry["min"], entry["median"], entry["max"]) == (None, None, None)
    entry = _entry(primaryMetric=_metric(2.0, "us/op", scorePercentiles=None))
    assert (entry["min"], entry["median"], entry["max"]) == (None, None, None)
    entry = _entry(primaryMetric=_metric(2.0, "us/op", scorePercentiles=[1, 2]))
    assert (entry["min"], entry["median"], entry["max"]) == (None, None, None)


def test_only_the_percentiles_that_exist_are_mapped() -> None:
    entry = _entry(primaryMetric=_metric(2.0, "ns/op", scorePercentiles={"50.0": 7.0, "99.0": 9.0}))
    assert (entry["min"], entry["median"], entry["max"]) == (None, 7.0, None)


def test_the_score_error_is_not_mapped_to_a_deviation() -> None:
    entry = _entry(primaryMetric=_metric(2.0, "ns/op", scoreError=0.5))
    assert entry.get("stddev") is None
    assert 0.5 not in entry.values()


@pytest.mark.parametrize(
    ("forks", "iterations", "rounds"),
    [
        (0, 5, 5),
        (1, 5, 5),
        (3, 5, 15),
        (-1, 5, None),
        (None, 5, None),
        ("2", 5, None),
        (True, 5, None),
        (2, 0, None),
        (2, None, None),
        (2, "5", None),
        (2, True, None),
        (2.0, 5, None),
    ],
)
def test_rounds_are_iterations_across_forks_with_zero_forks_counting_as_one(
    forks: Any, iterations: Any, rounds: int | None
) -> None:
    assert _entry(forks=forks, measurementIterations=iterations)["rounds"] == rounds


def test_a_result_without_forks_or_iterations_keys_has_no_rounds() -> None:
    result = _result()
    del result["forks"]
    del result["measurementIterations"]
    assert _to_v1([result])["benchmarks"][0]["rounds"] is None


def _alloc(unit: str = "B/op", score: Any = 96.0) -> dict:
    return {"score": score, "scoreUnit": unit}


@pytest.mark.parametrize(
    "key",
    [
        MIDDLE_DOT + "gc.alloc.rate.norm",
        MOJIBAKE_DOT + "gc.alloc.rate.norm",
        "gc.alloc.rate.norm",
    ],
    ids=["middle-dot", "mojibake-middle-dot", "bare"],
)
def test_allocation_per_op_is_read_from_the_normalised_allocation_rate_in_any_key_spelling(
    key: str,
) -> None:
    assert _entry(secondaryMetrics={key: _alloc()})["bytes_per_op"] == 96.0


def test_allocation_per_op_is_read_when_other_secondary_metrics_come_first() -> None:
    secondary = {
        MIDDLE_DOT + "gc.alloc.rate": _alloc("MB/sec", 1500.0),
        MIDDLE_DOT + "gc.count": _alloc("counts", 3.0),
        MIDDLE_DOT + "gc.alloc.rate.norm": _alloc(),
    }
    assert _entry(secondaryMetrics=secondary)["bytes_per_op"] == 96.0


@pytest.mark.parametrize(
    "secondary",
    [
        {MIDDLE_DOT + "gc.alloc.rate.norm": _alloc("MB/op")},
        {MIDDLE_DOT + "gc.alloc.rate.norm": _alloc("B/sec")},
        {MIDDLE_DOT + "gc.alloc.rate.norm": {"score": 96.0}},
        {MIDDLE_DOT + "gc.alloc.rate.norm": _alloc(score="96")},
        {MIDDLE_DOT + "gc.alloc.rate.norm": _alloc(score=float("nan"))},
        {MIDDLE_DOT + "gc.alloc.rate.norm": "96"},
        {MIDDLE_DOT + "gc.alloc.rate": _alloc("B/op")},
        {MIDDLE_DOT + "gc.alloc.rate.norm.extra": _alloc()},
        {"x" + MIDDLE_DOT + "gc.alloc.rate.norm": _alloc()},
        {MIDDLE_DOT + "GC.ALLOC.RATE.NORM": _alloc()},
        {},
        None,
        [],
        "gc.alloc.rate.norm",
    ],
    ids=[
        "unit-mb-per-op",
        "unit-per-second",
        "no-unit",
        "string-score",
        "nan-score",
        "non-dict-metric",
        "rate-not-norm",
        "longer-key",
        "prefixed-key",
        "wrong-case",
        "empty",
        "none",
        "list",
        "string",
    ],
)
def test_allocation_per_op_is_unset_unless_the_normalised_rate_is_in_bytes_per_op(
    secondary: Any,
) -> None:
    assert _entry(secondaryMetrics=secondary)["bytes_per_op"] is None


def test_a_result_without_the_secondary_metrics_key_has_no_allocation() -> None:
    result = _result()
    del result["secondaryMetrics"]
    assert _to_v1([result])["benchmarks"][0]["bytes_per_op"] is None


def test_allocation_survives_ingest_validation_as_bytes_per_op() -> None:
    avgt = _parsed(FIXTURE.read_bytes())[1]
    assert avgt["bytes_per_op"] == 1368.0
    assert avgt["allocs_per_op"] is None


@pytest.mark.parametrize("metric", [None, [], "x", 5])
def test_a_malformed_primary_metric_still_yields_a_named_series(metric: Any) -> None:
    entry = _entry(primaryMetric=metric)
    assert entry["name"] == "com.acme.CartBench.total (avgt)"
    assert (entry["mean"], entry["unit"]) == (None, None)


@pytest.mark.parametrize("benchmark", [None, "", "   ", 5, ["a.B.c"]])
def test_a_result_without_a_usable_benchmark_name_has_no_name(benchmark: Any) -> None:
    entry = _entry(benchmark=benchmark)
    assert entry["name"] is None
    assert "path" not in entry


def test_a_nameless_result_is_skipped_by_ingest_and_the_rest_are_kept() -> None:
    data = json.dumps([_result(benchmark=None), _result()]).encode()
    entries = _parsed(data)
    assert [e["name"] for e in entries] == ["com.acme.CartBench.total (avgt)"]


def test_non_object_items_among_results_are_ignored() -> None:
    doc = _to_v1([1, "x", None, [], _result()])
    assert [b["name"] for b in doc["benchmarks"]] == ["com.acme.CartBench.total (avgt)"]


def test_the_benchmark_name_is_stripped_of_surrounding_whitespace() -> None:
    assert _entry(benchmark="  com.acme.CartBench.total  ")["name"] == (
        "com.acme.CartBench.total (avgt)"
    )


def _location(entry: dict) -> tuple[str, str] | None:
    if "path" not in entry:
        return None
    assert entry["exact"] is True
    return entry["path"], entry["function"]


def test_a_java_benchmark_links_to_its_source_file_with_the_class_and_method_id() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.CartBench.total")
    assert _location(entry) == (CART_JAVA, "CartBench::total")


def test_a_kotlin_benchmark_links_to_its_source_file() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.kt.ParseBench.parse")
    assert _location(entry) == (PARSE_KOTLIN, "ParseBench::parse")


def test_a_nested_class_benchmark_links_to_the_outer_file_with_the_nested_class_id() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.CartBench$Nested.inner")
    assert _location(entry) == (CART_JAVA, "Nested::inner")


def test_the_series_name_keeps_the_dollar_of_a_nested_class() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.CartBench$Nested.inner")
    assert entry["name"] == "com.acme.CartBench$Nested.inner (avgt)"


def test_every_mode_of_a_linked_benchmark_links_to_the_same_function() -> None:
    entries = _to_v1(
        [_result(mode="thrpt"), _result(mode="avgt"), _result(mode="ss")], REPO
    )["benchmarks"]
    assert {_location(e) for e in entries} == {(CART_JAVA, "CartBench::total")}


def test_the_fixture_links_every_series_to_the_cart_benchmark_file() -> None:
    entries = _parsed(FIXTURE.read_bytes())
    assert [(e["location"]["path"], e["location"]["function"]) for e in entries] == [
        (CART_JAVA, "CartBench::total"),
        (CART_JAVA, "CartBench::total"),
        (CART_JAVA, "CartBench::totalWithParams"),
    ]
    assert all(e["location"]["exact"] is True for e in entries)


def test_linked_paths_are_repo_relative_with_forward_slashes() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.kt.ParseBench.parse")
    assert not entry["path"].startswith("/")
    assert "\\" not in entry["path"]


def test_two_files_that_both_match_the_class_leave_the_series_unlinked(tmp_path: Path) -> None:
    root = _source_tree(
        tmp_path,
        "module-a/src/main/java/com/acme/CartBench.java",
        "module-b/src/main/java/com/acme/CartBench.java",
    )
    entry = _entry(root=root, benchmark="com.acme.CartBench.total")
    assert _location(entry) is None
    assert entry["name"] == "com.acme.CartBench.total (avgt)"
    assert entry["mean"] == 2000.0


def test_a_java_and_a_kotlin_file_of_the_same_class_name_are_ambiguous(tmp_path: Path) -> None:
    root = _source_tree(
        tmp_path,
        "src/main/java/com/acme/CartBench.java",
        "src/main/kotlin/com/acme/CartBench.kt",
    )
    assert _location(_entry(root=root, benchmark="com.acme.CartBench.total")) is None


def test_the_package_picks_between_same_named_classes(tmp_path: Path) -> None:
    root = _source_tree(
        tmp_path,
        "src/main/java/com/acme/CartBench.java",
        "src/main/java/com/other/CartBench.java",
    )
    acme = _entry(root=root, benchmark="com.acme.CartBench.total")
    other = _entry(root=root, benchmark="com.other.CartBench.total")
    assert _location(acme) == ("src/main/java/com/acme/CartBench.java", "CartBench::total")
    assert _location(other) == (
        "src/main/java/com/other/CartBench.java",
        "CartBench::total",
    )


def test_a_benchmark_whose_class_is_not_in_the_checkout_stays_unlinked() -> None:
    entry = _entry(root=REPO, benchmark="com.other.Missing.run")
    assert _location(entry) is None
    assert entry["mean"] == 2000.0


def test_an_empty_checkout_leaves_every_series_unlinked(tmp_path: Path) -> None:
    entries = _to_v1(FIXTURE.read_bytes(), tmp_path)["benchmarks"]
    assert [_location(e) for e in entries] == [None, None, None]


def test_a_missing_checkout_directory_leaves_the_series_unlinked(tmp_path: Path) -> None:
    entry = _entry(root=tmp_path / "does-not-exist")
    assert _location(entry) is None


def test_no_checkout_leaves_the_series_unlinked() -> None:
    assert _location(_entry(root=None)) is None


def test_generated_sources_under_build_are_ignored(tmp_path: Path) -> None:
    root = _source_tree(
        tmp_path,
        "src/jmh/java/com/acme/CartBench.java",
        "build/generated/jmh/com/acme/CartBench.java",
    )
    entry = _entry(root=root, benchmark="com.acme.CartBench.total")
    assert _location(entry) == (
        "src/jmh/java/com/acme/CartBench.java",
        "CartBench::total",
    )


def test_a_class_that_exists_only_under_build_output_stays_unlinked(tmp_path: Path) -> None:
    root = _source_tree(tmp_path, "build/generated/jmh/com/acme/CartBench.java")
    assert _location(_entry(root=root, benchmark="com.acme.CartBench.total")) is None


def test_a_class_that_exists_only_under_target_output_stays_unlinked(tmp_path: Path) -> None:
    root = _source_tree(tmp_path, "target/generated-sources/com/acme/CartBench.java")
    assert _location(_entry(root=root, benchmark="com.acme.CartBench.total")) is None


@pytest.mark.parametrize(
    "relative",
    [
        "src/com/acme/CartBench.scala",
        "src/com/acme/CartBench.groovy",
        "src/com/acme/CartBench.py",
        "src/com/acme/CartBench.txt",
        "src/com/acme/CartBench",
        "src/com/acme/CartBench.java.bak",
    ],
)
def test_only_java_and_kotlin_sources_are_linked(tmp_path: Path, relative: str) -> None:
    root = _source_tree(tmp_path, relative)
    assert _location(_entry(root=root, benchmark="com.acme.CartBench.total")) is None


def test_a_file_in_the_wrong_package_directory_does_not_link(tmp_path: Path) -> None:
    root = _source_tree(tmp_path, "src/main/java/org/elsewhere/CartBench.java")
    assert _location(_entry(root=root, benchmark="com.acme.CartBench.total")) is None


@pytest.mark.parametrize(
    "benchmark",
    ["Bench", ".total", "com.acme.", "com..acme.CartBench.total"],
)
def test_a_benchmark_name_that_does_not_split_into_class_and_method_stays_unlinked(
    benchmark: str,
) -> None:
    entry = _entry(root=REPO, benchmark=benchmark)
    assert _location(entry) is None


def test_a_class_in_the_default_package_links_by_its_simple_name(tmp_path: Path) -> None:
    root = _source_tree(tmp_path, "src/jmh/java/CartBench.java")
    entry = _entry(root=root, benchmark="CartBench.total")
    assert _location(entry) == ("src/jmh/java/CartBench.java", "CartBench::total")


@pytest.mark.parametrize(
    "benchmark",
    ["com.acme.CartBench$.total", "com.acme.A$$B.total", "com.acme.CartBench$Nested$.total"],
)
def test_a_class_name_with_an_empty_dollar_part_stays_unlinked(benchmark: str) -> None:
    entry = _entry(root=REPO, benchmark=benchmark)
    assert _location(entry) is None
    assert entry["mean"] == 2000.0


def test_a_dollar_inside_the_method_name_still_links() -> None:
    entry = _entry(root=REPO, benchmark="com.acme.CartBench.lambda$total")
    assert _location(entry) == (CART_JAVA, "CartBench::lambda$total")


def test_a_deeply_nested_class_links_by_its_innermost_class(tmp_path: Path) -> None:
    root = _source_tree(tmp_path, "src/jmh/java/com/acme/CartBench.java")
    entry = _entry(root=root, benchmark="com.acme.CartBench$A$B.run")
    assert _location(entry) == ("src/jmh/java/com/acme/CartBench.java", "B::run")


def _indexed_symbols(root: Path) -> dict[str, dict[str, list[IndexedSymbol]]]:
    by_file: dict[str, dict[str, list[IndexedSymbol]]] = {}
    for info in FileTraverser(root).traverse():
        parsed = ASTParser().parse_file(info, Path(info.abs_path).read_bytes())
        by_file[info.path] = symbol_lookup(
            IndexedSymbol(s.id, s.qualified_name, s.name, s.start_line) for s in parsed.symbols
        )
    return by_file


def _resolved(by_file: dict, location: dict) -> str | None:
    symbol_id, reason = resolve_location(location, by_file)
    assert reason is None, reason
    return symbol_id


def test_the_checkout_is_given_to_the_format_and_the_run_sniffs_as_jmh() -> None:
    prepared = prepare_evidence(
        FIXTURE.read_bytes(), name=FIXTURE, checkout_root=REPO, commit=SHA
    )
    assert prepared.format == "jmh"
    assert prepared.doc is not None
    assert {e["location"]["path"] for e in prepared.doc.entries} == {CART_JAVA}


def test_a_linked_java_entry_resolves_to_the_indexed_method_symbol() -> None:
    prepared = prepare_evidence(
        FIXTURE.read_bytes(), name=FIXTURE, checkout_root=REPO, commit=SHA
    )
    assert prepared.doc is not None
    by_file = _indexed_symbols(REPO)
    resolved = [_resolved(by_file, e["location"]) for e in prepared.doc.entries]
    assert resolved == [
        f"{CART_JAVA}::CartBench::total",
        f"{CART_JAVA}::CartBench::total",
        f"{CART_JAVA}::CartBench::totalWithParams",
    ]


def test_a_linked_kotlin_entry_resolves_to_the_indexed_method_symbol() -> None:
    data = json.dumps([_result(benchmark="com.acme.kt.ParseBench.parse")]).encode()
    prepared = prepare_evidence(data, name="jmh.json", checkout_root=REPO, commit=SHA)
    assert prepared.doc is not None
    (entry,) = prepared.doc.entries
    assert _resolved(_indexed_symbols(REPO), entry["location"]) == f"{PARSE_KOTLIN}::ParseBench::parse"


def test_a_linked_nested_class_entry_resolves_to_the_indexed_inner_method() -> None:
    data = json.dumps([_result(benchmark="com.acme.CartBench$Nested.inner")]).encode()
    prepared = prepare_evidence(data, name="jmh.json", checkout_root=REPO, commit=SHA)
    assert prepared.doc is not None
    (entry,) = prepared.doc.entries
    assert _resolved(_indexed_symbols(REPO), entry["location"]) == f"{CART_JAVA}::Nested::inner"


@pytest.mark.parametrize(
    "data",
    [b"", b"   ", b"not json", b"{", b"\xff\xfe\x00", b"{}", b'"text"', b"42", b"null", b"true"],
    ids=["empty", "blank", "text", "truncated", "binary", "object", "string", "number", "null", "bool"],
)
def test_a_file_that_is_not_a_list_is_refused_with_the_command_that_writes_one(
    data: bytes,
) -> None:
    with pytest.raises(EvidenceFormatError, match="not JMH JSON: not a list of results") as caught:
        _to_v1(data)
    assert "-rf json" in str(caught.value.hint)


def test_an_object_wrapping_the_results_is_refused() -> None:
    with pytest.raises(EvidenceFormatError, match="not a list of results"):
        _to_v1({"results": [_result()]})


def test_deeply_nested_json_is_refused_rather_than_crashing() -> None:
    with pytest.raises(EvidenceFormatError, match="not a list of results"):
        _to_v1(b"[" * 200000)


@pytest.mark.parametrize("doc", [[], [1, 2], ["a"], [None], [[]], [[_result()]]])
def test_a_list_without_result_objects_is_refused(doc: list) -> None:
    with pytest.raises(EvidenceFormatError, match="the file holds no JMH benchmark results"):
        _to_v1(doc)


def test_a_byte_order_mark_in_front_of_a_list_is_read() -> None:
    data = b"\xef\xbb\xbf" + json.dumps([_result()]).encode()
    assert _to_v1(data)["benchmarks"][0]["name"] == "com.acme.CartBench.total (avgt)"


def test_a_forced_input_format_refuses_a_non_jmh_file_with_a_format_error() -> None:
    with pytest.raises(Exception, match="JMH"):
        prepare_evidence(
            b'{"results": []}',
            name="x.json",
            checkout_root=REPO,
            commit=SHA,
            input_format_name="jmh",
        )


def test_converting_does_not_depend_on_the_input_order_of_a_results_keys() -> None:
    shuffled = json.loads(FIXTURE.read_bytes())
    reordered = [dict(reversed(list(item.items()))) for item in shuffled]
    assert _parsed(json.dumps(reordered).encode()) == _parsed(FIXTURE.read_bytes())


def test_a_large_result_set_converts_and_links_with_one_checkout_walk(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import repowise.core.fs_walk as fs_walk

    calls: list[Path] = []
    real = fs_walk.walk_repo

    def counting(root: Path, *args: Any, **kwargs: Any):
        calls.append(root)
        return real(root, *args, **kwargs)

    monkeypatch.setattr(fs_walk, "walk_repo", counting)
    results = [_result(benchmark=f"com.acme.CartBench.m{i}") for i in range(500)]
    doc = _to_v1(results, REPO)
    assert len(doc["benchmarks"]) == 500
    assert len(calls) == 1
