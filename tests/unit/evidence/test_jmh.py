"""JMH JSON (``-rf json``): sniffed from content, one series per benchmark and mode."""

from __future__ import annotations

import json

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats

FIXTURE = [
    {
        "jmhVersion": "1.37",
        "benchmark": "com.acme.CartBench.total",
        "mode": "thrpt",
        "threads": 1,
        "forks": 2,
        "measurementIterations": 5,
        "primaryMetric": {
            "score": 12.5,
            "scoreError": 0.5,
            "scorePercentiles": {"0.0": 11.8, "50.0": 12.4, "100.0": 13.1},
            "scoreUnit": "ops/ms",
        },
    },
    {
        "jmhVersion": "1.37",
        "benchmark": "com.acme.CartBench.checkout",
        "mode": "avgt",
        "threads": 1,
        "forks": 1,
        "measurementIterations": 3,
        "primaryMetric": {
            "score": 4.2,
            "scoreError": 0.3,
            "scorePercentiles": {"0.0": 3.9, "50.0": 4.1, "100.0": 4.6},
            "scoreUnit": "us/op",
        },
    },
]


def _convert(data: bytes) -> dict:
    return profile_formats.get("jmh").to_v1(data)


def test_jmh_is_sniffed_from_first_array_item() -> None:
    raw = json.dumps(FIXTURE).encode()
    assert detect_profile_format(raw[:4096]) == "jmh"
    assert detect_profile_format(b"\xef\xbb\xbf" + raw[:4096]) == "jmh"
    # Truncated head inside the first item still sniffs.
    assert detect_profile_format(raw[:80]) == "jmh"
    assert detect_profile_format(b'[{"foo": 1}]') is None
    # Keys appearing only in a later item must not match.
    assert detect_profile_format(b'[{"foo": 1}, {"jmhVersion": "1.37", "benchmark": "a.B.c"}]') is None
    assert detect_profile_format(b'{"jmhVersion": "1.37", "benchmark": "a.B.c"}') is None


def test_thrpt_and_avgt_ingest_with_direction_units_and_function() -> None:
    raw_doc = _convert(json.dumps(FIXTURE).encode())
    assert raw_doc["benchmarks"][0]["function"] == "com.acme.CartBench.total"
    assert raw_doc["benchmarks"][1]["function"] == "com.acme.CartBench.checkout"

    doc = parse_evidence(json.dumps(raw_doc))
    assert (doc.kind, doc.tool_name, doc.tool_version) == ("benchmark", "jmh", "1.37")
    by_name = {e["name"]: e for e in doc.entries}

    thrpt = by_name["com.acme.CartBench.total (thrpt)"]
    assert (thrpt["unit"], thrpt["lower_is_better"]) == ("ops/s", False)
    assert thrpt["mean"] == pytest.approx(12_500.0)
    assert thrpt["stddev"] == pytest.approx(500.0)
    assert thrpt["median"] == pytest.approx(12_400.0)
    assert thrpt["min"] == pytest.approx(11_800.0)
    assert thrpt["max"] == pytest.approx(13_100.0)
    assert thrpt["rounds"] == 10

    avgt = by_name["com.acme.CartBench.checkout (avgt)"]
    assert (avgt["unit"], avgt["lower_is_better"]) == ("ns", True)
    assert avgt["mean"] == pytest.approx(4_200.0)
    assert avgt["stddev"] == pytest.approx(300.0)
    assert avgt["median"] == pytest.approx(4_100.0)
    assert avgt["min"] == pytest.approx(3_900.0)
    assert avgt["max"] == pytest.approx(4_600.0)
    assert avgt["rounds"] == 3


def test_sample_ss_unicode_units_and_nan_error() -> None:
    payload = [
        {
            "jmhVersion": "1.37",
            "benchmark": "com.acme.Bench.sampled",
            "mode": "sample",
            "primaryMetric": {"score": 2.0, "scoreError": "NaN", "scoreUnit": "\u00b5s/op"},
        },
        {
            "jmhVersion": "1.37",
            "benchmark": "com.acme.Bench.singleShot",
            "mode": "ss",
            "primaryMetric": {"score": 1.5, "scoreError": 0.1, "scoreUnit": "ms/op"},
        },
    ]
    doc = parse_evidence(json.dumps(_convert(json.dumps(payload).encode())))
    by_name = {e["name"]: e for e in doc.entries}

    sample = by_name["com.acme.Bench.sampled (sample)"]
    assert (sample["unit"], sample["lower_is_better"]) == ("ns", True)
    assert sample["mean"] == pytest.approx(2_000.0)
    assert sample["stddev"] is None

    ss = by_name["com.acme.Bench.singleShot (ss)"]
    assert (ss["unit"], ss["lower_is_better"]) == ("ns", True)
    assert ss["mean"] == pytest.approx(1_500_000.0)
    assert ss["stddev"] == pytest.approx(100_000.0)


def test_invalid_input_is_refused() -> None:
    with pytest.raises(EvidenceFormatError, match="JMH"):
        _convert(b"{}")
    with pytest.raises(EvidenceFormatError):
        _convert(b"not json")


def test_existing_json_formats_keep_their_detection() -> None:
    assert detect_profile_format(b'{"machine_info": {}, "benchmarks": []}') == "pytest-benchmark"
    assert detect_profile_format(b'{"results": [{"command": "ls"}]}') == "hyperfine"
    assert detect_profile_format(b'{"context": {}, "benchmarks": []}') == "google-benchmark"
