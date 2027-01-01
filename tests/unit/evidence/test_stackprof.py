"""Tests for stackprof JSON profile format reader."""

from __future__ import annotations

import json
from typing import Any

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats


def _bytes(doc: dict[str, Any]) -> bytes:
    return json.dumps(doc).encode()


CPU_PROFILE: dict[str, Any] = {
    "version": 1.2,
    "mode": "cpu",
    "interval": 1000,
    "samples": 5,
    "gc_samples": 1,
    "missed_samples": 0,
    "metadata": {},
    "frames": {
        "101": {
            "name": "<main>",
            "file": "/app/cart.rb",
            "line": 1,
            "total_samples": 5,
            "samples": 0,
            "edges": {"102": 5},
            "lines": {},
        },
        "102": {
            "name": "Cart#total",
            "file": "/app/cart.rb",
            "line": 10,
            "total_samples": 5,
            "samples": 2,
            "edges": {"103": 3},
            "lines": {"12": [2, 2], "14": [3, 0]},
        },
        "103": {
            "name": "Cart#price",
            "file": "/app/cart.rb",
            "line": 20,
            "total_samples": 3,
            "samples": 3,
            "edges": {},
            "lines": {"22": [3, 3]},
        },
    },
    # Two runs:
    # 1) depth 3: <main> -> Cart#total -> Cart#price, count 3
    # 2) depth 2: <main> -> Cart#total, count 2
    "raw": [3, 101, 102, 103, 3, 2, 101, 102, 2],
}


def test_stackprof_is_registered() -> None:
    fmt = profile_formats.get("stackprof")
    assert fmt.read is not None
    assert fmt.to_v1 is None
    assert fmt.read_errors is None


def test_sniff_detects_stackprof_json() -> None:
    assert detect_profile_format(_bytes(CPU_PROFILE)) == "stackprof"
    # UTF-8 BOM
    assert detect_profile_format(b"\xef\xbb\xbf" + _bytes(CPU_PROFILE)) == "stackprof"
    # Object mode still sniffs as stackprof so read() can refuse it with a clear error
    assert detect_profile_format(_bytes({**CPU_PROFILE, "mode": "object"})) == "stackprof"
    # Wall mode
    assert detect_profile_format(_bytes({**CPU_PROFILE, "mode": "wall"})) == "stackprof"


def test_sniff_ignores_unrelated_json() -> None:
    speedscope_doc = {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "shared": {"frames": []},
        "profiles": [],
    }
    assert detect_profile_format(_bytes(speedscope_doc)) == "speedscope"
    assert detect_profile_format(b'{"mode": "cpu"}') is None
    assert detect_profile_format(b'{"hello": "world"}') is None
    assert detect_profile_format(b"not json") is None


def test_read_cpu_profile_builds_frames_and_weighted_stacks() -> None:
    run = profile_formats.get("stackprof").read(_bytes(CPU_PROFILE))

    assert run.tool_name == "stackprof"
    assert run.tool_version == "1.2"
    assert run.value_kind == "cpu"
    assert run.unit == "us"
    assert run.skipped == {}

    assert len(run.frames) == 3
    by_name = {f.function: f for f in run.frames}
    assert by_name["<main>"].path == "/app/cart.rb"
    assert by_name["<main>"].line == 1
    assert by_name["<main>"].language == "ruby"
    assert by_name["Cart#total"].line == 10
    assert by_name["Cart#price"].line == 20

    assert len(run.stacks) == 2
    stacks_by_names = {
        tuple(run.frames[i].function for i in s.frames): (s.weight, s.samples)
        for s in run.stacks
    }
    assert stacks_by_names == {
        ("<main>", "Cart#total", "Cart#price"): (3000.0, 3),
        ("<main>", "Cart#total"): (2000.0, 2),
    }


def test_read_wall_mode_sets_value_kind_wall() -> None:
    doc = {**CPU_PROFILE, "mode": "wall", "interval": 500}
    run = profile_formats.get("stackprof").read(_bytes(doc))

    assert run.value_kind == "wall"
    assert run.unit == "us"
    assert sum(s.weight for s in run.stacks) == 2500.0
    assert sum(s.samples or 0 for s in run.stacks) == 5


def test_read_merges_duplicate_raw_stacks() -> None:
    doc = {
        **CPU_PROFILE,
        "raw": [2, 101, 102, 1, 2, 101, 102, 4],
    }
    run = profile_formats.get("stackprof").read(_bytes(doc))

    assert len(run.stacks) == 1
    assert run.stacks[0].samples == 5
    assert run.stacks[0].weight == 5000.0


def test_read_refuses_object_mode() -> None:
    doc = {**CPU_PROFILE, "mode": "object"}
    with pytest.raises(EvidenceFormatError, match="object"):
        profile_formats.get("stackprof").read(_bytes(doc))


def test_read_refuses_custom_or_missing_mode() -> None:
    with pytest.raises(EvidenceFormatError, match="mode"):
        profile_formats.get("stackprof").read(_bytes({**CPU_PROFILE, "mode": "custom"}))
    no_mode = {k: v for k, v in CPU_PROFILE.items() if k != "mode"}
    with pytest.raises(EvidenceFormatError, match="mode"):
        profile_formats.get("stackprof").read(_bytes(no_mode))


def test_read_refuses_profile_without_raw() -> None:
    no_raw = {k: v for k, v in CPU_PROFILE.items() if k != "raw"}
    with pytest.raises(EvidenceFormatError, match="raw"):
        profile_formats.get("stackprof").read(_bytes(no_raw))

    null_raw = {**CPU_PROFILE, "raw": None}
    with pytest.raises(EvidenceFormatError, match="raw"):
        profile_formats.get("stackprof").read(_bytes(null_raw))


def test_read_falls_back_to_samples_unit_when_interval_missing() -> None:
    no_interval = {k: v for k, v in CPU_PROFILE.items() if k != "interval"}
    run = profile_formats.get("stackprof").read(_bytes(no_interval))

    assert run.unit == "samples"
    assert sum(s.weight for s in run.stacks) == 5.0
    assert sum(s.samples or 0 for s in run.stacks) == 5


def test_read_skips_bad_raw_samples_with_unknown_frame_id() -> None:
    doc = {
        **CPU_PROFILE,
        # First run references unknown frame id 999; second run is valid
        "raw": [2, 101, 999, 1, 2, 101, 102, 2],
    }
    run = profile_formats.get("stackprof").read(_bytes(doc))

    assert run.skipped == {"bad_sample": 1}
    assert len(run.stacks) == 1
    assert run.stacks[0].samples == 2


def test_read_handles_gc_and_empty_stacks() -> None:
    doc = {
        **CPU_PROFILE,
        "frames": {
            "0": {"name": "(garbage collection)", "file": "", "line": 0},
            "101": {"name": "<main>", "file": "/app/cart.rb", "line": 1},
        },
        "raw": [1, 0, 2, 0, 1],
    }
    run = profile_formats.get("stackprof").read(_bytes(doc))

    assert run.skipped == {}
    assert len(run.stacks) == 2
    by_len = {len(s.frames): s for s in run.stacks}
    assert by_len[1].samples == 2
    assert run.frames[by_len[1].frames[0]].language == "unknown"
    assert by_len[0].samples == 1


def test_read_rejects_malformed_json_and_truncated_raw() -> None:
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("stackprof").read(b"{not valid json")

    with pytest.raises(EvidenceFormatError):
        profile_formats.get("stackprof").read(_bytes({**CPU_PROFILE, "frames": []}))

    # Truncated raw run should be skipped and counted, never crash
    truncated = {**CPU_PROFILE, "raw": [2, 101, 102, 2, 3, 101]}
    run = profile_formats.get("stackprof").read(_bytes(truncated))
    assert run.skipped == {"bad_sample": 1}
    assert len(run.stacks) == 1
    assert run.stacks[0].samples == 2
