from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.add import EvidenceRefusedError, input_format, prepare_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.ingest import IndexedSymbol, resolve_location, symbol_lookup
from repowise.core.evidence.profile_formats import (
    SNIFF_BYTES,
    detect_profile_format,
    profile_formats,
)
from repowise.core.ingestion.parser import ASTParser
from tests.unit.ingestion.parser._helpers import _make_file_info

FIXTURES = Path(__file__).parents[2] / "fixtures"
REPORT = FIXTURES / "evidence" / "benchmarkdotnet-report-full.json"
SOURCES = FIXTURES / "benchmarkdotnet"
COMMIT = "a" * 40
BOM = b"\xef\xbb\xbf"

TOTAL = "Shop.CartBench.Total"
COUNT = "Shop.CartBench.Count"
SORT_10 = "Shop.Sorting.SortBench.Sort(Size: 10)"
SORT_1000 = "Shop.Sorting.SortBench.Sort(Size: 1000)"


def _convert_raw(data: bytes, root: Path | None = SOURCES) -> dict:
    return profile_formats.get("benchmarkdotnet").to_v1(data, root)


def _convert(data: bytes, root: Path | None = SOURCES) -> list[dict]:
    doc = parse_evidence(json.dumps(_convert_raw(data, root)))
    assert (doc.kind, doc.tool_name) == ("benchmark", "benchmarkdotnet")
    return list(doc.entries)


def _by_name(root: Path | None = SOURCES) -> dict[str, dict]:
    return {e["name"]: e for e in _convert(REPORT.read_bytes(), root)}


def _host(**fields) -> dict:
    return {"BenchmarkDotNetCaption": "BenchmarkDotNet", "BenchmarkDotNetVersion": "0.14.0", **fields}


def _stats(**fields) -> dict:
    return {"N": 15, "Min": 1.0, "Median": 2.0, "Mean": 2.5, "Max": 4.0, "StandardDeviation": 0.5, **fields}


def _bench(
    method: str = "Work",
    *,
    namespace: str | None = "Shop",
    type_: str = "Bench",
    full_name: str | None = None,
    statistics: object = "default",
    memory: object = None,
) -> dict:
    if full_name is None:
        full_name = ".".join(part for part in (namespace, type_, method) if part)
    return {
        "Namespace": namespace,
        "Type": type_,
        "Method": method,
        "FullName": full_name,
        "Statistics": _stats() if statistics == "default" else statistics,
        "Memory": memory,
    }


def _report(*benchmarks: dict, host: object = "default") -> bytes:
    doc = {
        "Title": "report",
        "HostEnvironmentInfo": _host() if host == "default" else host,
        "Benchmarks": list(benchmarks),
    }
    return json.dumps(doc, indent=2).encode()


def _location(tmp_path: Path, sources: dict[str, str], **bench) -> dict | None:
    for relative, text in sources.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    (entry,) = _convert(_report(_bench(**bench)), tmp_path)
    return entry["location"]


def _cs_symbol_ids(root: Path) -> dict[str, dict[str, list[IndexedSymbol]]]:
    parser = ASTParser()
    by_file = {}
    for source in sorted(root.rglob("*.cs")):
        relative = source.relative_to(root).as_posix()
        parsed = parser.parse_file(_make_file_info(relative, "csharp"), source.read_bytes())
        by_file[relative] = symbol_lookup(
            IndexedSymbol(s.id, s.qualified_name, s.name, s.start_line) for s in parsed.symbols
        )
    return by_file


def test_the_full_json_export_is_sniffed_as_benchmarkdotnet() -> None:
    data = REPORT.read_bytes()
    assert detect_profile_format(data[:SNIFF_BYTES]) == "benchmarkdotnet"
    assert input_format(None, data) == "benchmarkdotnet"


def test_a_byte_order_mark_does_not_hide_the_format() -> None:
    assert detect_profile_format((BOM + REPORT.read_bytes())[:SNIFF_BYTES]) == "benchmarkdotnet"
    assert len(_convert(BOM + REPORT.read_bytes())) == 4


def test_compact_and_indented_exports_are_both_sniffed() -> None:
    doc = json.loads(REPORT.read_bytes())
    compact = json.dumps(doc, separators=(",", ":")).encode()
    indented = json.dumps(doc, indent=4).encode()
    tabbed = json.dumps(doc, indent="\t").encode()
    for data in (compact, indented, tabbed):
        assert detect_profile_format(data[:SNIFF_BYTES]) == "benchmarkdotnet"


def test_leading_whitespace_before_the_object_is_tolerated() -> None:
    data = b"\n\r\n  " + REPORT.read_bytes()
    assert detect_profile_format(data[:SNIFF_BYTES]) == "benchmarkdotnet"


def test_a_host_section_longer_than_the_sniff_window_is_sniffed_by_its_caption() -> None:
    doc = json.loads(REPORT.read_bytes())
    doc["HostEnvironmentInfo"]["OsVersion"] = "x" * 6000
    data = json.dumps(doc).encode()
    assert data.find(b'"Benchmarks"') > SNIFF_BYTES
    assert detect_profile_format(data[:SNIFF_BYTES]) == "benchmarkdotnet"
    assert len(_convert(data)) == 4


def test_a_report_whose_host_section_lacks_caption_and_version_is_sniffed_by_its_benchmarks_list() -> None:
    data = json.dumps(
        {"HostEnvironmentInfo": {"OsVersion": "Linux"}, "Benchmarks": [_bench()]}
    ).encode()
    assert detect_profile_format(data[:SNIFF_BYTES]) == "benchmarkdotnet"


def test_a_report_with_only_a_benchmarks_list_is_not_claimed() -> None:
    data = json.dumps({"Benchmarks": [_bench()]}).encode()
    assert detect_profile_format(data[:SNIFF_BYTES]) != "benchmarkdotnet"


def test_a_host_section_without_any_marker_is_not_claimed() -> None:
    data = json.dumps({"HostEnvironmentInfo": {"OsVersion": "Linux"}, "Other": []}).encode()
    assert detect_profile_format(data[:SNIFF_BYTES]) != "benchmarkdotnet"


def test_a_lowercase_benchmarks_key_is_not_claimed() -> None:
    data = json.dumps({"hostenvironmentinfo": _host(), "benchmarks": [_bench()]}).encode()
    assert detect_profile_format(data[:SNIFF_BYTES]) != "benchmarkdotnet"


def test_text_that_merely_quotes_the_markers_is_not_claimed() -> None:
    quoted = json.dumps({"note": '"HostEnvironmentInfo": {"BenchmarkDotNetVersion": "1"}'}).encode()
    assert detect_profile_format(quoted[:SNIFF_BYTES]) != "benchmarkdotnet"
    not_an_object = b'["HostEnvironmentInfo": {"BenchmarkDotNetVersion": "1"}]'
    assert detect_profile_format(not_an_object) != "benchmarkdotnet"
    prefixed = b'log line\n{"HostEnvironmentInfo": {"BenchmarkDotNetVersion": "1"}}'
    assert detect_profile_format(prefixed) != "benchmarkdotnet"


@pytest.mark.parametrize("head", [b"", b"{", b"   ", BOM, b"{}", b"[]", b"null"])
def test_trivial_heads_are_not_claimed(head: bytes) -> None:
    assert detect_profile_format(head) != "benchmarkdotnet"


def test_every_other_fixture_is_detected_as_it_was_before() -> None:
    expected = {
        FIXTURES / "evidence" / "hyperfine.json": "hyperfine",
        FIXTURES / "evidence" / "pytest_benchmark.json": "pytest-benchmark",
        FIXTURES / "evidence" / "vitest_bench.json": "vitest-bench",
        FIXTURES / "evidence" / "app.prof": "pstats",
        FIXTURES / "evidence" / "pprof_rust" / "profile.pb.gz": "pprof",
        FIXTURES / "go_bench" / "bench.json": "go-bench",
        FIXTURES / "go_bench" / "bench.txt": "go-bench",
        FIXTURES / "go_bench" / "test.json": "go-test-json",
    }
    for path, name in expected.items():
        assert detect_profile_format(path.read_bytes()[:SNIFF_BYTES]) == name, path.name


def test_no_other_fixture_file_is_claimed_as_benchmarkdotnet() -> None:
    claimed = [
        path.relative_to(FIXTURES).as_posix()
        for path in sorted(FIXTURES.rglob("*"))
        if path.is_file()
        and path != REPORT
        and "__pycache__" not in path.parts
        and detect_profile_format(path.read_bytes()[:SNIFF_BYTES]) == "benchmarkdotnet"
    ]
    assert claimed == []


def test_the_format_asks_for_the_checkout_and_is_registered_after_criterion() -> None:
    assert profile_formats.get("benchmarkdotnet").needs_checkout
    names = profile_formats.names
    assert names.index("benchmarkdotnet") == names.index("criterion") + 1


def test_the_export_is_one_series_per_measured_benchmark() -> None:
    entries = _convert(REPORT.read_bytes())
    assert [e["name"] for e in entries] == [TOTAL, COUNT, SORT_10, SORT_1000]


def test_medians_and_statistics_match_the_report() -> None:
    report = json.loads(REPORT.read_bytes())
    expected = {
        b["FullName"]: b["Statistics"] for b in report["Benchmarks"] if b["Statistics"] is not None
    }
    by_name = _by_name()
    assert set(by_name) == set(expected)
    for name, stats in expected.items():
        entry = by_name[name]
        assert entry["median"] == stats["Median"]
        assert entry["mean"] == stats["Mean"]
        assert entry["min"] == stats["Min"]
        assert entry["max"] == stats["Max"]
        assert entry["stddev"] == stats["StandardDeviation"]
        assert entry["rounds"] == stats["N"]
    assert by_name[TOTAL]["median"] == 28.71
    assert by_name[SORT_1000]["median"] == 18211.5


def test_time_is_nanoseconds_and_lower_is_better() -> None:
    for entry in _by_name().values():
        assert (entry["unit"], entry["lower_is_better"]) == ("ns", True)


def test_the_tool_carries_the_benchmarkdotnet_version_of_the_host() -> None:
    report = json.loads(REPORT.read_bytes())
    raw = _convert_raw(REPORT.read_bytes())
    assert raw["tool"] == {
        "name": "benchmarkdotnet",
        "version": report["HostEnvironmentInfo"]["BenchmarkDotNetVersion"],
    }
    assert raw["tool"]["version"] == "0.14.0"
    assert raw["format"] == "repowise-evidence-v1"
    assert raw["kind"] == "benchmark"


def test_bytes_per_op_comes_from_the_memory_diagnoser_and_is_absent_without_it() -> None:
    by_name = _by_name()
    assert by_name[TOTAL]["bytes_per_op"] == 96
    assert by_name[SORT_10]["bytes_per_op"] is None
    assert by_name[SORT_1000]["bytes_per_op"] is None
    assert all(e["allocs_per_op"] is None for e in by_name.values())


def test_zero_allocation_is_kept_as_zero_not_missing() -> None:
    entry = _by_name()[COUNT]
    assert entry["bytes_per_op"] == 0
    assert entry["bytes_per_op"] is not None


@pytest.mark.parametrize(
    "memory",
    [None, {}, {"BytesAllocatedPerOperation": None}, {"BytesAllocatedPerOperation": "96"},
     {"BytesAllocatedPerOperation": True}, [], "memory"],
    ids=["null", "empty", "null-bytes", "string-bytes", "bool-bytes", "list", "string"],
)
def test_unusable_memory_blocks_leave_bytes_per_op_missing(memory) -> None:
    raw = _convert_raw(_report(_bench(memory=memory)), None)
    assert raw["benchmarks"][0]["bytes_per_op"] is None


@pytest.mark.parametrize("value", [0, 96, 1048576, 12.5])
def test_bytes_per_op_passes_numbers_through(value) -> None:
    memory = {"BytesAllocatedPerOperation": value}
    raw = _convert_raw(_report(_bench(memory=memory)), None)
    assert raw["benchmarks"][0]["bytes_per_op"] == value


def test_a_benchmark_without_statistics_is_skipped_and_counted_as_failed() -> None:
    raw = _convert_raw(REPORT.read_bytes())
    assert raw["skipped"] == {"failed": 1}
    assert "Shop.Sorting.SortBench.Broken" not in [b["name"] for b in raw["benchmarks"]]
    doc = parse_evidence(json.dumps(raw))
    assert doc.skipped == {"failed": 1}


def test_every_failed_benchmark_is_counted_and_a_clean_report_has_no_skip_section() -> None:
    failed = _report(
        _bench("A", statistics=None),
        _bench("B"),
        _bench("C", statistics=None),
        _bench("D", statistics="not-an-object"),
        _bench("E", statistics=[]),
    )
    raw = _convert_raw(failed, None)
    assert raw["skipped"] == {"failed": 4}
    assert [b["name"] for b in raw["benchmarks"]] == ["Shop.Bench.B"]
    assert "skipped" not in _convert_raw(_report(_bench("A")), None)


def test_a_report_where_every_benchmark_failed_still_converts_with_the_count() -> None:
    raw = _convert_raw(_report(_bench(statistics=None)), None)
    assert raw["benchmarks"] == []
    assert raw["skipped"] == {"failed": 1}


def test_parameterized_cases_are_separate_series() -> None:
    by_name = _by_name()
    assert SORT_10 in by_name and SORT_1000 in by_name
    assert by_name[SORT_10]["median"] != by_name[SORT_1000]["median"]
    assert by_name[SORT_10]["median"] == 104.382
    assert by_name[SORT_1000]["median"] == 18211.5


def test_parameterized_cases_link_to_the_same_method() -> None:
    by_name = _by_name()
    assert by_name[SORT_10]["location"] == by_name[SORT_1000]["location"]
    assert by_name[SORT_10]["location"]["function"] == "SortBench::Sort"


@pytest.mark.parametrize(
    "stats",
    [{}, {"Median": "2.0"}, {"Median": None}, {"Median": True}],
    ids=["empty", "string", "null", "bool"],
)
def test_non_numeric_statistics_become_missing_values_never_text(stats) -> None:
    raw = _convert_raw(_report(_bench(statistics=stats)), None)
    assert raw["benchmarks"][0]["median"] is None
    assert "skipped" not in raw


def test_a_missing_host_section_still_converts_without_a_version() -> None:
    raw = _convert_raw(_report(_bench(), host=None), None)
    assert raw["tool"] == {"name": "benchmarkdotnet", "version": None}
    assert len(raw["benchmarks"]) == 1


def test_a_non_string_version_is_not_recorded() -> None:
    raw = _convert_raw(_report(_bench(), host={"BenchmarkDotNetVersion": 14}), None)
    assert raw["tool"]["version"] is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not json",
        b"\xff\xfe\x00{",
        b"[]",
        b"[1, 2]",
        b"null",
        b'"text"',
        b"{}",
        b'{"HostEnvironmentInfo": {}}',
        b'{"Benchmarks": null}',
        b'{"Benchmarks": {}}',
        b'{"Benchmarks": "x"}',
        b'{"Benchmarks": 3}',
        b'{"Benchmarks": [',
    ],
)
def test_input_that_is_not_a_benchmarkdotnet_export_is_refused(data: bytes) -> None:
    with pytest.raises(EvidenceFormatError, match="BenchmarkDotNet"):
        _convert_raw(data, None)


@pytest.mark.parametrize("item", [None, 3, "text", [], [{"Statistics": {}}]])
def test_a_benchmarks_item_that_is_not_an_object_is_refused(item) -> None:
    data = json.dumps(
        {"HostEnvironmentInfo": _host(), "Benchmarks": [_bench(), item]}
    ).encode()
    with pytest.raises(EvidenceFormatError, match="not an object"):
        _convert_raw(data, None)


def test_the_refusal_names_the_exporter_that_writes_the_right_file() -> None:
    with pytest.raises(EvidenceFormatError) as raised:
        _convert_raw(b"{}", None)
    assert "JsonExporter.Full" in str(raised.value) or "JsonExporter.Full" in repr(
        getattr(raised.value, "hint", "")
    )


def test_an_empty_benchmarks_list_converts_to_an_empty_document() -> None:
    raw = _convert_raw(_report(), None)
    assert raw["benchmarks"] == []
    assert "skipped" not in raw


def test_the_export_ingests_end_to_end_with_detection_and_the_checkout() -> None:
    prepared = prepare_evidence(
        REPORT.read_bytes(), name="report-full.json", checkout_root=SOURCES, commit=COMMIT
    )
    assert prepared.doc is not None
    assert prepared.doc.tool_name == "benchmarkdotnet"
    assert prepared.doc.skipped == {"failed": 1}
    medians = {e["name"]: e["median"] for e in prepared.doc.entries}
    assert medians == {TOTAL: 28.71, COUNT: 1.2561, SORT_10: 104.382, SORT_1000: 18211.5}


def test_ingesting_without_a_checkout_is_refused_like_the_other_checkout_formats() -> None:
    with pytest.raises(EvidenceRefusedError, match="checkout"):
        prepare_evidence(
            REPORT.read_bytes(), name="report-full.json", checkout_root=None, commit=COMMIT
        )


def test_benchmarks_link_to_the_method_with_an_exact_type_qualified_function() -> None:
    by_name = _by_name()
    assert by_name[TOTAL]["location"] == {
        "path": "Shop/CartBench.cs", "function": "CartBench::Total", "line": None, "exact": True,
    }
    assert by_name[COUNT]["location"]["function"] == "CartBench::Count"
    assert by_name[SORT_10]["location"] == {
        "path": "Shop/Sorting/SortBench.cs", "function": "SortBench::Sort", "line": None,
        "exact": True,
    }


def test_a_linked_entry_resolves_to_the_real_csharp_symbol() -> None:
    by_file = _cs_symbol_ids(SOURCES)
    resolved = {
        name: resolve_location(entry["location"], by_file)
        for name, entry in _by_name().items()
    }
    assert resolved == {
        TOTAL: ("Shop/CartBench.cs::CartBench::Total", None),
        COUNT: ("Shop/CartBench.cs::CartBench::Count", None),
        SORT_10: ("Shop/Sorting/SortBench.cs::SortBench::Sort", None),
        SORT_1000: ("Shop/Sorting/SortBench.cs::SortBench::Sort", None),
    }


def test_the_same_method_name_on_another_type_is_never_the_resolved_symbol() -> None:
    by_file = _cs_symbol_ids(SOURCES)
    location = dict(_by_name()[TOTAL]["location"])
    location["path"] = "Shop/Cart.cs"
    assert resolve_location(location, by_file) == (None, "unknown_symbol")


def test_the_linked_file_is_ingested_by_the_pipeline_as_its_own_symbol() -> None:
    prepared = prepare_evidence(
        REPORT.read_bytes(), name="report-full.json", checkout_root=SOURCES, commit=COMMIT
    )
    assert prepared.doc is not None
    by_file = _cs_symbol_ids(SOURCES)
    ids = {
        e["name"]: resolve_location(e["location"], by_file)[0] for e in prepared.doc.entries
    }
    assert all(ids.values())
    assert len(set(ids.values())) == 3


def test_a_file_scoped_namespace_links(tmp_path: Path) -> None:
    source = "namespace Shop;\n\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}) == {
        "path": "Bench.cs", "function": "Bench::Work", "line": None, "exact": True,
    }


def test_a_block_namespace_links(tmp_path: Path) -> None:
    source = "namespace Shop\n{\n    public class Bench\n    {\n        public void Work() { }\n    }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source})["function"] == "Bench::Work"


def test_a_block_namespace_with_the_brace_on_the_same_line_links(tmp_path: Path) -> None:
    source = "namespace Shop {\n    public class Bench {\n        public void Work() { }\n    }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source})["function"] == "Bench::Work"


def test_a_dotted_namespace_must_match_in_full(tmp_path: Path) -> None:
    source = "namespace Shop.Sorting;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}, namespace="Shop") is None


def test_a_longer_namespace_does_not_match_its_prefix(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}, namespace="Shop.Sorting") is None


def test_a_class_in_the_global_namespace_links_to_a_file_without_a_namespace(
    tmp_path: Path,
) -> None:
    source = "public class Bench\n{\n    public void Work() { }\n}\n"
    location = _location(tmp_path, {"Bench.cs": source}, namespace=None)
    assert location == {"path": "Bench.cs", "function": "Bench::Work", "line": None, "exact": True}


def test_an_empty_namespace_is_the_global_namespace(tmp_path: Path) -> None:
    source = "public class Bench\n{\n    public void Work() { }\n}\n"
    location = _location(
        tmp_path, {"Bench.cs": source}, namespace="", full_name="Bench.Work"
    )
    assert location["path"] == "Bench.cs"


def test_a_global_benchmark_does_not_link_to_a_file_that_declares_a_namespace(
    tmp_path: Path,
) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}, namespace=None) is None


def test_a_nested_type_is_linked_by_its_innermost_type(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "public class Outer\n{\n"
        "    public class Inner\n    {\n        public void Work() { }\n    }\n}\n"
    )
    location = _location(
        tmp_path, {"Outer.cs": source}, type_="Inner", full_name="Shop.Outer+Inner.Work"
    )
    assert location == {"path": "Outer.cs", "function": "Inner::Work", "line": None, "exact": True}


def test_a_nested_type_needs_every_type_of_the_chain_in_the_file(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Inner\n{\n    public void Work() { }\n}\n"
    assert (
        _location(tmp_path, {"Inner.cs": source}, type_="Inner", full_name="Shop.Outer+Inner.Work")
        is None
    )


def test_a_doubly_nested_type_links(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "public class A\n{\n    public class B\n    {\n        public class C\n        {\n"
        "            public void Work() { }\n        }\n    }\n}\n"
    )
    location = _location(
        tmp_path, {"A.cs": source}, type_="C", full_name="Shop.A+B+C.Work"
    )
    assert location["function"] == "C::Work"


def test_a_generic_type_links_without_its_type_arguments(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Generic<T>\n{\n    public void Work() { }\n}\n"
    location = _location(
        tmp_path,
        {"Generic.cs": source},
        type_="Generic<Int32>",
        full_name="Shop.Generic<Int32>.Work",
    )
    assert location == {
        "path": "Generic.cs", "function": "Generic::Work", "line": None, "exact": True,
    }


def test_a_struct_and_a_record_are_found_as_types(tmp_path: Path) -> None:
    struct_source = "namespace Shop;\npublic struct Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path / "s", {"Bench.cs": struct_source})["function"] == "Bench::Work"
    record_source = "namespace Shop;\npublic record Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path / "r", {"Bench.cs": record_source})["function"] == "Bench::Work"


def test_an_overloaded_method_is_not_linked(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\npublic class Bench\n{\n"
        "    public void Work() { }\n    public void Work(int count) { }\n}\n"
    )
    assert _location(tmp_path, {"Bench.cs": source}) is None


def test_a_method_declared_in_two_files_is_not_linked(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"A/Bench.cs": source, "B/Bench.cs": source}) is None


def test_a_partial_class_is_linked_to_the_one_file_that_declares_the_method(
    tmp_path: Path,
) -> None:
    declares = "namespace Shop;\npublic partial class Bench\n{\n    public void Work() { }\n}\n"
    other = "namespace Shop;\npublic partial class Bench\n{\n    public void Other() { }\n}\n"
    location = _location(tmp_path, {"Bench.Work.cs": declares, "Bench.Other.cs": other})
    assert location["path"] == "Bench.Work.cs"


def test_a_method_missing_from_the_source_is_not_linked(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Other() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}) is None


def test_a_type_missing_from_the_source_is_not_linked(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Different\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Different.cs": source}) is None


def test_a_type_whose_name_only_starts_with_the_benchmark_type_is_not_linked(
    tmp_path: Path,
) -> None:
    source = "namespace Shop;\npublic class BenchExtras\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"BenchExtras.cs": source}) is None


def test_a_method_whose_name_only_ends_with_the_benchmark_method_is_not_linked(
    tmp_path: Path,
) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void DoWork() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}) is None


def test_calls_to_the_method_are_not_mistaken_for_declarations(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\npublic class Bench\n{\n"
        "    public void Work() { }\n\n"
        "    public int Run()\n    {\n"
        "        Work();\n        this.Work();\n        var value = Work2();\n"
        "        return Count(Work);\n    }\n}\n"
    )
    assert _location(tmp_path, {"Bench.cs": source}) is not None


def test_returning_a_call_to_the_method_is_not_a_second_declaration(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\npublic class Bench\n{\n"
        "    public int Work() => 1;\n\n"
        "    public int Run()\n    {\n        return Work();\n    }\n\n"
        "    public async System.Threading.Tasks.Task<int> Later()\n    {\n"
        "        return await Work2();\n    }\n}\n"
    )
    assert _location(tmp_path, {"Bench.cs": source}) is not None


def test_a_generic_method_and_a_task_returning_method_are_declarations(tmp_path: Path) -> None:
    generic = "namespace Shop;\npublic class Bench\n{\n    public T Work<T>() => default;\n}\n"
    assert _location(tmp_path / "g", {"Bench.cs": generic})["function"] == "Bench::Work"
    task = (
        "namespace Shop;\npublic class Bench\n{\n"
        "    public async System.Threading.Tasks.Task<List<int>> Work() => null;\n}\n"
    )
    assert _location(tmp_path / "t", {"Bench.cs": task})["function"] == "Bench::Work"
    array = "namespace Shop;\npublic class Bench\n{\n    public int[] Work() => null;\n}\n"
    assert _location(tmp_path / "a", {"Bench.cs": array})["function"] == "Bench::Work"


@pytest.mark.parametrize("ignored", ["bin", "obj", ".git", ".vs", "node_modules"])
def test_generated_and_vendored_directories_are_not_scanned(tmp_path: Path, ignored: str) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    location = _location(tmp_path, {"src/Bench.cs": source, f"{ignored}/Debug/Bench.g.cs": source})
    assert location["path"] == "src/Bench.cs"


def test_a_method_found_only_under_bin_or_obj_is_not_linked(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"obj/Debug/Bench.g.cs": source, "bin/Bench.cs": source}) is None


def test_a_nested_bin_directory_is_ignored_at_any_depth(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    sources = {"a/b/Bench.cs": source, "a/b/c/bin/Bench.cs": source}
    assert _location(tmp_path, sources)["path"] == "a/b/Bench.cs"


def test_only_csharp_files_are_scanned(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    sources = {"Bench.cs": source, "Bench.txt": source, "Bench.fs": source, "Bench.csx": source}
    assert _location(tmp_path, sources)["path"] == "Bench.cs"


def test_a_source_with_a_byte_order_mark_links(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    (tmp_path / "Bench.cs").write_bytes(BOM + source.encode("utf-8"))
    (entry,) = _convert(_report(_bench()), tmp_path)
    assert entry["location"]["path"] == "Bench.cs"


def test_a_source_with_crlf_line_endings_links(tmp_path: Path) -> None:
    source = "namespace Shop\r\n{\r\n    public class Bench\r\n    {\r\n        public void Work() { }\r\n    }\r\n}\r\n"
    (tmp_path / "Bench.cs").write_bytes(source.encode("utf-8"))
    (entry,) = _convert(_report(_bench()), tmp_path)
    assert entry["location"]["function"] == "Bench::Work"


def test_a_source_that_is_not_valid_utf8_does_not_break_linking(tmp_path: Path) -> None:
    good = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    (tmp_path / "Bench.cs").write_text(good, encoding="utf-8")
    (tmp_path / "Latin.cs").write_bytes(b"namespace X;\n// caf\xe9\npublic class Y { }\n")
    (entry,) = _convert(_report(_bench()), tmp_path)
    assert entry["location"]["path"] == "Bench.cs"


def test_an_unreadable_checkout_directory_leaves_the_series_unlinked(tmp_path: Path) -> None:
    (entry,) = _convert(_report(_bench()), tmp_path / "does-not-exist")
    assert entry["location"] is None
    assert entry["median"] == 2.0


def test_an_empty_checkout_leaves_the_series_unlinked(tmp_path: Path) -> None:
    (entry,) = _convert(_report(_bench()), tmp_path)
    assert entry["location"] is None


def test_no_checkout_root_leaves_every_series_unlinked_but_keeps_its_numbers() -> None:
    by_name = _by_name(None)
    assert all(e["location"] is None for e in by_name.values())
    assert by_name[TOTAL]["median"] == 28.71
    assert by_name[TOTAL]["bytes_per_op"] == 96


@pytest.mark.parametrize(
    "bench",
    [
        {"full_name": "Shop.Other.Work"},
        {"full_name": "Work"},
        {"full_name": "Shop.Bench.Different"},
        {"method": "Wo rk", "full_name": "Shop.Bench.Wo rk"},
        {"method": "1Work", "full_name": "Shop.Bench.1Work"},
        {"namespace": "Other", "full_name": "Shop.Bench.Work"},
    ],
    ids=[
        "type-differs-from-full-name", "bare-full-name", "method-differs-from-full-name",
        "method-not-an-identifier", "method-starts-with-digit", "namespace-differs-from-full-name",
    ],
)
def test_inconsistent_or_unparseable_names_never_produce_a_wrong_link(
    tmp_path: Path, bench: dict
) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    assert _location(tmp_path, {"Bench.cs": source}, **bench) is None


def test_arguments_in_the_full_name_do_not_stop_the_link(tmp_path: Path) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work(int a, string b) { }\n}\n"
    location = _location(tmp_path, {"Bench.cs": source}, full_name="Shop.Bench.Work(int, string)")
    assert location["function"] == "Bench::Work"


@pytest.mark.parametrize(
    "field",
    ["Namespace", "Type", "Method", "FullName"],
)
def test_a_name_field_of_the_wrong_json_type_leaves_the_series_unlinked(
    tmp_path: Path, field: str
) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    (tmp_path / "Bench.cs").write_text(source)
    bench = _bench()
    bench[field] = 7
    data = _report(bench)
    if field == "FullName":
        assert _convert_raw(data, tmp_path)["benchmarks"][0]["name"] == 7
        return
    (entry,) = _convert(data, tmp_path)
    assert entry["location"] is None
    assert entry["median"] == 2.0


def test_each_benchmark_is_located_from_one_scan_of_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from repowise.core.evidence.profile_formats import benchmarkdotnet as module

    source = "namespace Shop;\npublic class Bench\n{\n    public void A() { }\n    public void B() { }\n}\n"
    (tmp_path / "Bench.cs").write_text(source)
    walked: list[str] = []
    real_walk = module.walk_repo

    def counting_walk(top, *args, **kwargs):
        walked.append(str(top))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(module, "walk_repo", counting_walk)
    entries = _convert(_report(_bench("A"), _bench("B"), _bench("A", full_name="Shop.Bench.A(x: 1)")), tmp_path)
    assert [e["location"]["function"] for e in entries] == ["Bench::A", "Bench::B", "Bench::A"]
    assert walked == [str(tmp_path)]


@pytest.mark.parametrize("pruned", ["node_modules/pkg", "bin/Debug", "obj", "vendor_repo"])
def test_sources_under_pruned_directories_are_not_used_for_linking(tmp_path: Path, pruned: str) -> None:
    source = "namespace Shop;\npublic class Bench\n{\n    public void Work() { }\n}\n"
    hidden = tmp_path / pruned / "Bench.cs"
    hidden.parent.mkdir(parents=True)
    hidden.write_text(source)
    if pruned == "vendor_repo":
        (tmp_path / pruned / ".git").mkdir()
    entries = _convert(_report(_bench("Work")), tmp_path)
    assert entries[0].get("location") is None
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "Bench.cs").write_text(source)
    entries = _convert(_report(_bench("Work")), tmp_path)
    assert entries[0]["location"]["path"] == "src/Bench.cs"


def test_the_other_json_formats_still_convert_after_registering_benchmarkdotnet() -> None:
    hyperfine = (FIXTURES / "evidence" / "hyperfine.json").read_bytes()
    pytest_benchmark = (FIXTURES / "evidence" / "pytest_benchmark.json").read_bytes()
    assert input_format(None, hyperfine) == "hyperfine"
    assert input_format(None, pytest_benchmark) == "pytest-benchmark"


@pytest.mark.parametrize(
    ("source", "bench", "symbol"),
    [
        (
            "namespace Shop;\npublic class Outer\n{\n    public class Inner\n    {\n"
            "        public void Work() { }\n    }\n}\n",
            {"type_": "Inner", "full_name": "Shop.Outer+Inner.Work"},
            "B.cs::Inner::Work",
        ),
        (
            "namespace Shop;\npublic class Generic<T>\n{\n    public void Work() { }\n}\n",
            {"type_": "Generic<Int32>", "full_name": "Shop.Generic<Int32>.Work"},
            "B.cs::Generic::Work",
        ),
        (
            "public class Bench\n{\n    public void Work() { }\n}\n",
            {"namespace": None},
            "B.cs::Bench::Work",
        ),
        (
            "namespace Shop\n{\n    public class Bench\n    {\n        public void Work() { }\n    }\n}\n",
            {},
            "B.cs::Bench::Work",
        ),
    ],
    ids=["nested", "generic", "global-namespace", "block-namespace"],
)
def test_a_linked_entry_resolves_to_the_parsers_symbol_for_other_declaration_shapes(
    tmp_path: Path, source: str, bench: dict, symbol: str
) -> None:
    location = _location(tmp_path, {"B.cs": source}, **bench)
    assert location is not None
    assert resolve_location(location, _cs_symbol_ids(tmp_path)) == (symbol, None)


def test_a_repeated_full_name_keeps_the_first_case_and_counts_the_repeat() -> None:
    raw = _convert_raw(_report(_bench("Work"), _bench("Work")), None)
    assert len(raw["benchmarks"]) == 1
    assert raw["skipped"] == {"duplicate": 1}
    doc = parse_evidence(json.dumps(raw))
    assert len(doc.entries) == 1
    assert doc.skipped == {"duplicate": 1}


def test_a_duplicate_without_statistics_counts_as_failed_and_the_other_as_duplicate() -> None:
    raw = _convert_raw(_report(_bench("Work"), _bench("Work", statistics=None)), None)
    assert len(raw["benchmarks"]) == 1
    assert raw["skipped"] == {"failed": 1}
    raw = _convert_raw(
        _report(_bench("Work"), _bench("Work", statistics=None), _bench("Work")), None
    )
    assert len(raw["benchmarks"]) == 1
    assert raw["skipped"] == {"failed": 1, "duplicate": 1}


def test_a_method_declared_only_in_a_sibling_type_is_not_linked(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "class Bench { void Other() { } }\n"
        "class Helper { public void Work() { } }\n"
    )
    assert _location(tmp_path, {"B.cs": source}) is None


def test_braces_in_strings_chars_and_comments_do_not_end_the_type_body(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "class Helper { public void Work() { } }\n"
        "public class Bench\n{\n"
        "    [Benchmark]\n"
        "    public void Work()\n"
        "    {\n"
        '        var s = "}";\n'
        "        var c = '{';\n"
        "        /* } */\n"
        "    }\n"
        "}\n"
    )
    assert _location(tmp_path, {"B.cs": source}) == {
        "path": "B.cs", "function": "Bench::Work", "line": None, "exact": True,
    }


def test_a_nested_type_links_to_its_own_method_not_a_siblings(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "public class Outer\n{\n"
        "    class Other { void Work() { } }\n"
        "    public class Inner { public void Work() { } }\n"
        "}\n"
    )
    location = _location(
        tmp_path, {"Outer.cs": source}, type_="Inner", full_name="Shop.Outer+Inner.Work"
    )
    assert location == {"path": "Outer.cs", "function": "Inner::Work", "line": None, "exact": True}


def test_a_method_only_in_a_type_nested_inside_the_inner_type_is_not_linked(
    tmp_path: Path,
) -> None:
    source = (
        "namespace Shop;\n"
        "public class Outer\n{\n"
        "    public class Inner { class Deep { void Work() { } } }\n"
        "}\n"
    )
    assert (
        _location(tmp_path, {"Outer.cs": source}, type_="Inner", full_name="Shop.Outer+Inner.Work")
        is None
    )


def test_a_method_only_in_the_outer_type_is_not_linked_to_the_inner_type(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        "public class Outer\n{\n"
        "    public class Inner { }\n"
        "    void Work() { }\n"
        "}\n"
    )
    assert (
        _location(tmp_path, {"Outer.cs": source}, type_="Inner", full_name="Shop.Outer+Inner.Work")
        is None
    )


def test_a_raw_string_literal_does_not_break_brace_matching(tmp_path: Path) -> None:
    source = (
        "namespace Shop;\n"
        'class Bench { string s = """ { """; void Work() { } }\n'
        "class Helper { public void Other() { } }\n"
    )
    assert _location(tmp_path, {"B.cs": source})["function"] == "Bench::Work"
