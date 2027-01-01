"""samply (Firefox Profiler format) profiles: presymbolicated Rust frames joined,
threads merged, unsymbolicated address frames skipped and counted, never guessed.

The fixture is hand-written to the format samply writes today
(``fxprof-processed-profile``: shared columnar tables, ``prefixOffset`` stacks);
no samply binary was available where it was made. The live command is
``samply record --save-only --unstable-presymbolicate -o profile.json.gz ./target/release/cart``
on the ``pprof_rust`` fixture crate.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from repowise.core.frame_resolver import resolve_frames
from tests.unit.evidence.test_rust_profile import _symbols

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "evidence" / "samply_rust"
ROOT = "/repo"


def _data() -> bytes:
    return (FIXTURE / "profile.json").read_bytes()


def test_samply_profile_detected_plain_and_gzipped() -> None:
    assert detect_profile_format(_data()) == "samply"
    assert detect_profile_format(gzip.compress(_data())) == "samply"
    # Another JSON format that only mentions threads is not claimed.
    assert detect_profile_format(b'{"threads": [], "name": "x"}') is None


def test_samply_threads_merge_into_one_run() -> None:
    run = profile_formats.get("samply").read(gzip.compress(_data()))
    assert run.unit == "samples"
    assert run.value_kind == "cpu"
    assert run.tool_name == "samply"
    # helper -> total -> add, weighed across both threads; the empty stack and
    # the unsymbolicated leaf keep their weight in the run's total.
    by_stack = {s.frames: s for s in run.stacks}
    assert by_stack[(0, 1, 2)].weight == 10
    assert by_stack[(0, 1, 2)].samples == 10
    assert by_stack[(0, 1)].weight == 4
    assert by_stack[(0, 3)].weight == 1
    assert by_stack[()].weight == 2
    assert sum(s.weight for s in run.stacks) == 17


def test_samply_frames_carry_file_line_and_start_line() -> None:
    run = profile_formats.get("samply").read(_data())
    helper, total, add, address = run.frames
    assert (helper.function, helper.path, helper.line, helper.language) == (
        "cart::helper",
        "/repo/src/cart.rs",
        27,
        "rust",
    )
    assert total.start_line == 14
    assert add.line == 11
    # No source and no name but the address: nothing to join on.
    assert address.path == "" and address.line == 0 and address.language == "unknown"


def test_samply_rust_frames_resolve_and_address_frame_is_skipped() -> None:
    run = profile_formats.get("samply").read(_data())
    res = resolve_frames(run.frames, root=ROOT, symbols_by_file=_symbols())
    names = {r.index: r.symbol.name for r in res.resolved if r.symbol is not None}
    assert names == {0: "helper", 1: "total", 2: "add"}
    assert res.skipped == {"outside_root": 1}


def test_samply_converts_to_evidence_run() -> None:
    run = profile_formats.get("samply").read(_data())
    conv = convert_profile(run, symbols_by_file=_symbols(), root=ROOT)
    rows = {e["function"]: e for e in conv.document["symbols"]}
    assert any("total" in k for k in rows)
    assert any("add" in k for k in rows)


def _legacy_thread() -> dict:
    """One thread in the older per-thread schema/data table shape."""
    return {
        "name": "main",
        "samples": {"schema": {"stack": 0, "time": 1, "weight": 2}, "data": [[1, 0, 6], [0, 6, 2]]},
        "stackTable": {
            "schema": {"prefix": 0, "frame": 1},
            "data": [[None, 0], [0, 1]],
        },
        "frameTable": {
            "schema": {"location": 0, "line": 1, "column": 2, "func": 3},
            "data": [[0, None, None, 0], [1, 42, 3, 1]],
        },
        "funcTable": {
            "schema": {"name": 0, "isJS": 1, "resource": 2, "fileName": 3, "lineNumber": 4},
            "data": [[0, False, -1, None, None], [1, False, -1, 2, 40]],
        },
        "resourceTable": {"schema": {"name": 0}, "data": []},
        "stringArray": [
            "eng::Tree::FindPairs(int) const",
            "eng::Tree::Insert(int)",
            "/repo/src/tree.cpp",
        ],
    }


def test_samply_legacy_per_thread_tables() -> None:
    doc = {
        "meta": {"product": "engine", "preprocessedProfileVersion": 47},
        "threads": [_legacy_thread()],
    }
    run = profile_formats.get("samply").read(json.dumps(doc).encode())
    root, leaf = run.frames
    # A C++ frame with no file is placed by name at conversion; it is not guessed here.
    assert (root.function, root.path, root.language) == (
        "eng::Tree::FindPairs(int) const",
        "",
        "cpp",
    )
    assert (leaf.path, leaf.line, leaf.start_line, leaf.language) == (
        "/repo/src/tree.cpp",
        42,
        40,
        "cpp",
    )
    by_stack = {s.frames: s.weight for s in run.stacks}
    assert by_stack == {(0, 1): 6, (0,): 2}


def test_samply_float_start_time_still_measures() -> None:
    doc = json.loads(_data())
    doc["meta"]["startTime"] = 1765000000000.5
    run = profile_formats.get("samply").read(json.dumps(doc).encode())
    assert run.measured_at is not None
    assert run.measured_at.isoformat().startswith("2025-12-06T05:46:40.000")


def test_samply_string_pids_still_count_processes() -> None:
    doc = json.loads(_data())
    doc["threads"][0]["pid"] = "4242"
    doc["threads"][1]["pid"] = "4243"
    run = profile_formats.get("samply").read(json.dumps(doc).encode())
    assert run.processes == 2


def test_samply_refuses_bytes_weights_and_broken_files() -> None:
    doc = json.loads(_data())
    doc["threads"][0]["samples"]["weightType"] = "bytes"
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("samply").read(json.dumps(doc).encode())
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("samply").read(b'{"meta": {"preprocessedProfileVersion": 75}}')
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("samply").read(gzip.compress(_data())[:20])
