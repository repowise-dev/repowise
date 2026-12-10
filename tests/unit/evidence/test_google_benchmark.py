"""Google Benchmark JSON: sniffed from content, one series per benchmark, aggregates folded.

The payloads are real ``--benchmark_format=json`` shapes (Google Benchmark
1.9): a plain run, and the same benchmark under
``--benchmark_repetitions=3``, whose ``median`` and ``stddev`` aggregate
rows fill the entry's fields without duplicating the series.
"""

from __future__ import annotations

import json

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import (
    ProfileFormat,
    detect_profile_format,
    profile_formats,
)

PLAIN = {
    "context": {"date": "2026-11-19T00:00:00Z", "num_cpus": 8},
    "benchmarks": [
        {
            "name": "BM_Sort/1024",
            "run_type": "iteration",
            "iterations": 5000,
            "real_time": 210.5,
            "cpu_time": 209.8,
            "time_unit": "ns",
        },
        {
            "name": "BM_Copy",
            "run_type": "iteration",
            "iterations": 120,
            "real_time": 5.75,
            "cpu_time": 5.7,
            "time_unit": "us",
        },
    ],
}

REPETITIONS = {
    "context": {"date": "2026-11-19T00:00:00Z"},
    "benchmarks": [
        {
            "name": "BM_Sort/1024",
            "run_type": "iteration",
            "repetitions": 0,
            "threads": 1,
            "iterations": 4980,
            "real_time": 209.1,
            "cpu_time": 208.4,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024",
            "run_type": "iteration",
            "repetitions": 1,
            "threads": 1,
            "iterations": 5010,
            "real_time": 211.9,
            "cpu_time": 210.8,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024",
            "run_type": "iteration",
            "repetitions": 2,
            "threads": 1,
            "iterations": 5005,
            "real_time": 210.4,
            "cpu_time": 210.1,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024_mean",
            "family_index": 0,
            "per_family_instance_index": 0,
            "run_type": "aggregate",
            "aggregate_name": "mean",
            "iterations": 3,
            "real_time": 210.46666666666665,
            "cpu_time": 209.76666666666665,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024_median",
            "family_index": 0,
            "per_family_instance_index": 0,
            "run_type": "aggregate",
            "aggregate_name": "median",
            "iterations": 3,
            "real_time": 210.4,
            "cpu_time": 210.1,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024_stddev",
            "family_index": 0,
            "per_family_instance_index": 0,
            "run_type": "aggregate",
            "aggregate_name": "stddev",
            "iterations": 3,
            "real_time": 1.4,
            "cpu_time": 1.2,
            "time_unit": "ns",
        },
        {
            "name": "BM_Sort/1024_cv",
            "family_index": 0,
            "per_family_instance_index": 0,
            "run_type": "aggregate",
            "aggregate_name": "cv",
            "iterations": 3,
            "real_time": 0.6654557212267083,
            "cpu_time": 0.5720859752601617,
            "time_unit": "ns",
        },
    ],
}


def _convert(payload: dict) -> dict:
    return profile_formats.get("google-benchmark").to_v1(json.dumps(payload).encode())


def _parse(payload: dict):
    return parse_evidence(json.dumps(_convert(payload)))


def test_the_runner_output_is_sniffed_from_its_content() -> None:
    data = json.dumps(PLAIN).encode()
    assert detect_profile_format(data[:4096]) == "google-benchmark"
    assert detect_profile_format(b"\xef\xbb\xbf" + data[:4096]) == "google-benchmark"
    assert detect_profile_format(b'{"benchmarks": []}') is None
    fmt = profile_formats.get("google-benchmark")
    assert isinstance(fmt, ProfileFormat) and fmt.read is None


def test_each_benchmark_is_one_series_value_with_its_own_unit() -> None:
    doc = _parse(PLAIN)
    assert doc.kind == "benchmark"
    assert (doc.tool_name, doc.skipped) == ("google-benchmark", {})
    by_name = {e["name"]: e for e in doc.entries}
    assert list(by_name) == ["BM_Sort/1024", "BM_Copy"]
    sort = by_name["BM_Sort/1024"]
    assert (sort["unit"], sort["lower_is_better"], sort["mean"], sort["iterations"]) == (
        "ns",
        True,
        210.5,
        5000,
    )
    copy = by_name["BM_Copy"]
    assert (copy["unit"], copy["mean"], copy["iterations"]) == ("us", 5.75, 120)
    # The file carries no source path, so no entry claims a function.
    assert all(e["location"] is None for e in doc.entries)


def test_repetition_aggregates_fill_fields_without_duplicate_series() -> None:
    doc = _parse(REPETITIONS)
    entries = doc.entries
    assert [e["name"] for e in entries] == ["BM_Sort/1024"]
    sort = entries[0]
    assert (sort["unit"], sort["lower_is_better"]) == ("ns", True)
    # The run's own aggregates: ``mean`` and its repetition count come from
    # the mean aggregate row, median and stddev from theirs, and cv adds
    # no field.
    assert sort["mean"] == 210.46666666666665
    assert sort["iterations"] == 3
    assert sort["median"] == 210.4
    assert sort["stddev"] == 1.4
    assert "cv" not in sort


def test_a_plain_run_carries_its_one_timing_as_the_median() -> None:
    # The readers take time per operation from ``median`` (the benchmark list,
    # evidence compare), so a plain run's one timing fills it as go test -bench
    # does; without it a plain run showed no numbers and never compared.
    by_name = {e["name"]: e for e in _parse(PLAIN).entries}
    assert (by_name["BM_Sort/1024"]["mean"], by_name["BM_Sort/1024"]["median"]) == (210.5, 210.5)
    assert (by_name["BM_Copy"]["mean"], by_name["BM_Copy"]["median"]) == (5.75, 5.75)


def test_a_benchmark_that_did_not_run_is_counted_not_stored_as_zero() -> None:
    # ``SkipWithError`` and ``SkipWithMessage`` write a row with a zero time
    # (Google Benchmark 1.9.5 output); repeated rows of one benchmark count once.
    errored = {
        "name": "BM_Broken",
        "run_type": "iteration",
        "repetitions": 2,
        "threads": 1,
        "error_occurred": True,
        "error_message": "fixture missing",
        "iterations": 1,
        "real_time": 0.0,
        "cpu_time": 0.0,
        "time_unit": "ns",
    }
    skipped = {
        "name": "BM_Gpu",
        "run_type": "iteration",
        "skipped": True,
        "skip_message": "no device",
        "iterations": 0,
        "real_time": 0.0,
        "cpu_time": 0.0,
        "time_unit": "ns",
    }
    payload = {**PLAIN, "benchmarks": [*PLAIN["benchmarks"], errored, errored, skipped]}
    doc = _parse(payload)
    assert [e["name"] for e in doc.entries] == ["BM_Sort/1024", "BM_Copy"]
    assert doc.skipped == {"failed": 1, "skipped": 1}


def test_a_benchmark_with_some_timed_repetitions_is_stored_not_skipped() -> None:
    # One repetition hit ``SkipWithError`` and the next ran: the benchmark has a
    # timing, so it is stored and not also counted as one that did not run.
    timed = {
        "name": "BM_Flaky",
        "run_type": "iteration",
        "repetitions": 2,
        "threads": 1,
        "iterations": 1000,
        "real_time": 42.0,
        "cpu_time": 41.0,
        "time_unit": "ns",
    }
    errored = {**timed, "error_occurred": True, "error_message": "timeout", "real_time": 0.0}
    payload = {**PLAIN, "benchmarks": [*PLAIN["benchmarks"], errored, timed]}
    doc = _parse(payload)
    by_name = {e["name"]: e for e in doc.entries}
    assert by_name["BM_Flaky"]["median"] == 42.0
    assert not doc.skipped


def test_a_not_run_row_without_a_name_is_refused() -> None:
    # A row that ran no timing still has to name its benchmark, as a timed row
    # does: a list or a missing name is a format error, not a TypeError.
    for name in ([], {}, None, ""):
        row = {"run_type": "iteration", "error_occurred": True, "real_time": 0.0}
        if name is not None:
            row["name"] = name
        with pytest.raises(EvidenceFormatError):
            _convert({"context": {}, "benchmarks": [row]})


def test_a_file_without_a_benchmarks_list_is_refused() -> None:
    with pytest.raises(EvidenceFormatError):
        _convert({"context": {"num_cpus": 8}})
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("google-benchmark").to_v1(b"not json at all")
    with pytest.raises(EvidenceFormatError):
        _convert({"context": {}, "benchmarks": [{"run_type": "iteration"}]})
