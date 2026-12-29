"""Profile formats: sniffing, reading, and the one conversion path to v1."""

from __future__ import annotations

import gzip
import json
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import convert_profile, merge_runs
from repowise.core.evidence.profile_formats import (
    ProfileFormat,
    ProfileRun,
    Stack,
    detect_profile_format,
    profile_formats,
    speedscope,
)
from repowise.core.evidence.profile_formats.pprof import refuse_trimmed_paths
from repowise.core.frame_resolver import ProfileFrame, anchor_module_frames, checkout_reader
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "C:\\work\\repo"
OTHER = "C:\\work\\other-checkout"


def _sym(path: str, qualified: str, start: int, end: int, kind: str = "method") -> IndexedSymbol:
    name = qualified.rsplit(".", 1)[-1]
    return IndexedSymbol(
        symbol_id=f"{path}::{qualified}", name=name, qualified_name=qualified, kind=kind,
        signature="", file_path=path, start_line=start, end_line=end, visibility="public",
    )


APP = _sym("pkg/app.py", "pkg.app.App", 1, 40, "class")
RUN = _sym("pkg/app.py", "pkg.app.App.run", 3, 20)
LOAD = _sym("pkg/app.py", "pkg.app.App.load", 22, 30)
TEST = _sym("tests/test_app.py", "tests.test_app.test_run", 1, 5, "function")
SYMBOLS = {"pkg/app.py": [APP, RUN, LOAD], "tests/test_app.py": [TEST]}


def _f(path: str) -> str:
    return f"{ROOT}\\{path}" if path else ""


# -- speedscope ----------------------------------------------------------------

# py-spy shape: sampled, root-first stacks, executing lines, qualified names.
PYSPY = {
    "$schema": "https://www.speedscope.app/file-format-schema.json",
    "exporter": "py-spy@0.4.3",
    "shared": {"frames": [
        {"name": "<module>", "file": "C:\\Python\\runpy.py", "line": 88},           # 0 outside
        {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},                # 1
        {"name": "App.load", "file": _f("pkg\\app.py"), "line": 25},               # 2
        {"name": "read", "file": "C:\\Python\\json.py", "line": 7},                # 3 outside
        {"name": "App.load", "file": f"{OTHER}\\pkg\\app.py", "line": 25},         # 4 other checkout
        {"name": "helper", "file": _f("pkg\\app.py"), "line": 12},                 # 5 mismatch
        {"name": "test_run", "file": _f("tests\\test_app.py"), "line": 3},         # 6 test code
    ]},
    "profiles": [{
        "type": "sampled", "unit": "seconds", "startValue": 0, "endValue": 1,
        "samples": [[0, 1, 2, 3], [0, 1, 2], [0, 4], [0, 1, 5], [], [6, 1]],
        "weights": [0.4, 0.1, 0.2, 0.1, 0.1, 0.1],
    }],
}

# pyinstrument shape: evented, function first lines, bare names.
PYINSTRUMENT = {
    "$schema": "https://www.speedscope.app/file-format-schema.json",
    "exporter": "pyinstrument",
    "shared": {"frames": [
        {"name": "run", "file": _f("pkg\\app.py"), "line": 3},
        {"name": "load", "file": _f("pkg\\app.py"), "line": 22},
        {"name": "[self]", "file": None, "line": None},
    ]},
    "profiles": [{
        "type": "evented", "unit": "seconds", "startValue": 0, "endValue": 3,
        "events": [
            {"type": "O", "at": 0, "frame": 0},
            {"type": "O", "at": 1, "frame": 1},
            {"type": "C", "at": 2, "frame": 1},
            {"type": "O", "at": 2, "frame": 2},
            {"type": "C", "at": 3, "frame": 2},
            {"type": "C", "at": 3, "frame": 0},
        ],
    }],
}


def _bytes(doc: dict) -> bytes:
    return json.dumps(doc).encode()


def _convert(run: ProfileRun, **kw):
    kw.setdefault("value_kind", "wall")
    return convert_profile(run, root=ROOT, symbols_by_file=SYMBOLS, **kw)


def _entries(conversion) -> dict[str, dict]:
    return {e["function"]: e for e in conversion.document["symbols"]}


# -- StackProf -----------------------------------------------------------------

_STACKPROF_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "evidence" / "stackprof"
_STACKPROF = {
    "version": 1.2, "mode": "cpu", "interval": 1000, "samples": 5,
    "gc_samples": 0, "missed_samples": 0,
    "frames": {
        "10": {"name": "Cart.empty", "file": "/app/lib/cart.rb", "line": 18},
        "20": {"name": "Cart#initialize", "file": "/app/lib/cart.rb", "line": 2},
    },
    "raw": [2, 10, 20, 3, 1, 10, 2],
}


def _stackprof(**changes) -> ProfileRun:
    return profile_formats.get("stackprof").read(_bytes({**_STACKPROF, **changes}))


def test_stackprof_sniffs_the_header_before_the_frame_table() -> None:
    large = {**_STACKPROF, "frames": {"10": {"name": "x" * 8000}}}
    head = b"\xef\xbb\xbf \n" + _bytes(large)[:4096]
    late = {"frames": large["frames"], **large}
    assert detect_profile_format(_bytes(late)) is None
    reordered = dict(reversed(_STACKPROF.items()))
    assert detect_profile_format(_bytes(reordered)) == "stackprof"
    assert detect_profile_format(json.dumps(_STACKPROF, indent=2).encode()) == "stackprof"
    assert b'"raw"' not in head
    assert detect_profile_format(head) == "stackprof"
    for other in (PYSPY, PYINSTRUMENT, {"nodes": [], "samples": []}, {"format": "repowise-evidence-v1"},
                  {"metadata": _STACKPROF}, {"message": json.dumps(_STACKPROF)},
                  {**_STACKPROF, "samples": []}, {**_STACKPROF, "mode": "benchmark"},
                  {"mode": "cpu", "frames": {}, "raw": []}):
        assert not profile_formats.get("stackprof").sniff(_bytes(other))


@pytest.mark.parametrize(("filename", "expected"), [
    ("pytest_benchmark.json", "pytest-benchmark"),
    ("vitest_bench.json", "vitest-bench"),
    ("errors/otlp/logs_java.json", "otlp-json"),
    ("benchmarkdotnet-report-full.json", "benchmarkdotnet"),
])
def test_stackprof_leaves_other_json_reports_to_their_readers(filename, expected) -> None:
    head = (_STACKPROF_DIR.parent / filename).read_bytes()[:4096]
    assert not profile_formats.get("stackprof").sniff(head)
    assert detect_profile_format(head) == expected


@pytest.mark.parametrize("mode", ["cpu", "wall"])
def test_stackprof_keeps_root_first_runs_and_counts(mode) -> None:
    # StackProf counts even empty stacks in the header, but only writes nonempty runs.
    run = _stackprof(mode=mode, samples=6)
    assert (run.tool_name, run.tool_version) == ("stackprof", None)
    assert (run.value_kind, run.unit) == (mode, "us")
    assert [(f.function, f.line, f.language) for f in run.frames] == [
        ("Cart.empty", 18, "ruby"), ("Cart#initialize", 2, "ruby"),
    ]
    assert run.stacks == (Stack((0, 1), 3000, 3), Stack((0,), 2000, 2))
    assert run.skipped == {}


def test_stackprof_merges_runs_without_collapsing_recursion() -> None:
    run = _stackprof(interval=250, raw=[2, 10, 10, 3, 1, 20, 1, 2, 10, 10, 1])
    assert run.stacks == (Stack((0, 0), 1000, 4), Stack((1,), 250, 1))


@pytest.mark.parametrize(("bad", "skipped"), [
    ([2, 10, 999, 100], 100), ([1, "10", 2], 2), ([1, True, 2], 2),
    ([1, 10, False], 1), ([1, 10, 0], 1), ([1, 10, -1], 1), ([1, 10, 1.5], 1),
])
def test_stackprof_skips_a_whole_bad_run_without_charging_its_caller(bad, skipped) -> None:
    run = _stackprof(raw=[*bad, 1, 10, 2])
    assert run.skipped == {"bad_sample": skipped}
    assert run.stacks == (Stack((0,), 2000, 2),)


@pytest.mark.parametrize("raw", [
    [], None, {}, [1, 10], [2, 10, 20], [1, 10, 1, 2], [0, 1], [-1], [True, 10, 1],
    [1.0, 10, 1], [10**100], [1, 10, 10**400], [1, 999, 1],
])
def test_stackprof_refuses_broken_or_unusable_stacks(raw) -> None:
    with pytest.raises(EvidenceFormatError):
        _stackprof(raw=raw)


@pytest.mark.parametrize("interval", [None, 0, -1, True, 1.25, "1000"])
def test_stackprof_refuses_invalid_intervals(interval) -> None:
    with pytest.raises(EvidenceFormatError, match="interval"):
        _stackprof(interval=interval)


@pytest.mark.parametrize("data", [b"[]", b"{", b"\xff", b"null"])
def test_stackprof_refuses_invalid_documents(data) -> None:
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("stackprof").read(data)


def test_stackprof_requires_time_and_raw_stacks() -> None:
    with pytest.raises(EvidenceFormatError, match="allocations"):
        _stackprof(mode="object")
    with pytest.raises(EvidenceFormatError, match="cpu or wall"):
        _stackprof(mode="custom")
    summary = _STACKPROF.copy()
    del summary["raw"]
    with pytest.raises(EvidenceFormatError) as exc:
        profile_formats.get("stackprof").read(_bytes(summary))
    assert "raw: true" in exc.value.hint
    for frames in ([], {}, None, {"10": None}):
        with pytest.raises(EvidenceFormatError):
            _stackprof(frames=frames)


def test_stackprof_preserves_missing_locations_and_large_ids() -> None:
    key = 2**53 + 1
    run = _stackprof(frames={str(key): {"name": "Shop::Cart#add", "samples": 99}},
                     raw=[1, key, 2])
    assert (run.frames[0].path, run.frames[0].line, run.frames[0].function) == ("", 0, "Shop::Cart#add")
    assert run.stacks == (Stack((0,), 2000, 2),)


def test_stackprof_refuses_ambiguous_frame_ids() -> None:
    data = _bytes(_STACKPROF).replace(b'"20":', b'"10":')
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("stackprof").read(data)


def test_stackprof_never_dispatches_a_frame_to_a_non_ruby_resolver() -> None:
    run = _stackprof(frames={"10": {"name": "build", "file": "/app/src/app.py", "line": 1}},
                     raw=[1, 10, 1])
    assert run.frames[0].language == "unknown"


def test_stackprof_requires_exact_definitions_and_counts_recursion_once() -> None:
    if not (_STACKPROF_DIR.parent / "rbspy" / "cart.rb").exists():
        pytest.skip("Requires the Ruby frame join from #6384")
    rel = "lib/cart.rb"
    add = replace(_sym(rel, "lib.cart.Cart.add", 2, 4), symbol_id=f"{rel}::Cart::add")
    empty = replace(_sym(rel, "lib.cart.Cart.empty", 5, 7), symbol_id=f"{rel}::Cart::empty")
    lines = ["class Cart", "  def add(x)", "    x", "  end", "  def self.empty", "    new",
             "  end", "end"]
    frames = {
        str(i): {"name": name, "line": line, "file": f"/app/{rel}"}
        for i, (name, line) in enumerate([
            ("Cart#add", 2), ("Cart.add", 2), ("Cart#empty", 5), ("Cart#add", 3),
            ("Other#add", 2), ("add", 2),
        ])
    }
    # The unresolved leaf must keep its caller's inclusive time but no self time.
    run = _stackprof(frames=frames, raw=[2, 0, 0, 3, 2, 0, 1, 2, 1, 2, 1, 1, 3, 1,
                                        1, 4, 1, 1, 5, 1])
    symbols = {rel: [add, empty]}
    conv = convert_profile(run, root="/app", symbols_by_file=symbols, read_lines=lambda _: lines)
    assert conv.document["skipped"] == {"second_signal_mismatch": 5}
    (entry,) = conv.document["symbols"]
    assert entry["function"] == add.qualified_name
    assert (entry["self_samples"], entry["total_samples"]) == (3, 5)
    assert (entry["self"], entry["total"]) == (3000, 5000)
    assert not convert_profile(run, root="/app", symbols_by_file=symbols).document["symbols"]


@pytest.mark.parametrize(("declaration", "function", "matches"), [
    ("def add(x)", "Cart#add", True),
    ("def self.add(x)", "Cart.add", True),
    ("def add(x)", "Cart.add", False),
    ("def self.add(x)", "Cart#add", False),
    ("def other.add(x)", "Cart.add", False),
    ("def remove(x)", "Cart#add", False),
    ("def add(x)", "Other#add", False),
    ("def add(", "Cart#add", False),
    ("class << self; def add(x); end", "Cart#add", False),
])
def test_stackprof_checks_declared_receiver(declaration, function, matches) -> None:
    from repowise.core.frame_resolver import _check_ruby_definition

    rel = "lib/cart.rb"
    symbol = replace(_sym(rel, "lib.cart.Cart.add", 2, 4), symbol_id=f"{rel}::Cart::add")
    frame = ProfileFrame(rel, 2, "ruby", function=function, ruby_definition=True)
    lines = ["class Cart", f"  {declaration}", "    x", "  end", "end"]
    hit = (symbol, False)
    assert _check_ruby_definition(frame, hit, lambda: lines) == (
        hit if matches else "second_signal_mismatch"
    )


def test_stackprof_requires_an_unfolded_method_at_the_recorded_line() -> None:
    from repowise.core.frame_resolver import _check_ruby_definition

    rel = "lib/cart.rb"
    symbol = replace(_sym(rel, "lib.cart.Cart.add", 3, 5), symbol_id=f"{rel}::Cart::add")
    frame = ProfileFrame(rel, 3, "ruby", function="Cart#add", ruby_definition=True)
    lines = ["class Cart", "  class << self", "    def add(x)", "      x", "    end",
             "  end", "end"]
    hit = (symbol, False)
    mismatch = "second_signal_mismatch"
    assert _check_ruby_definition(frame, hit, lambda: lines) == mismatch
    assert _check_ruby_definition(frame, hit, lambda: None) == mismatch
    assert _check_ruby_definition(frame, hit, lambda: lines[:2]) == mismatch
    assert _check_ruby_definition(replace(frame, line=4), hit, lambda: lines) == mismatch
    unowned = replace(symbol, symbol_id=f"{rel}::add")
    assert _check_ruby_definition(frame, (unowned, False), lambda: lines) == mismatch

    def unexpected_read():
        pytest.fail("No source needed for this outcome")

    assert _check_ruby_definition(frame, (None, False), unexpected_read) == mismatch
    assert _check_ruby_definition(frame, (symbol, True), unexpected_read) == mismatch
    assert _check_ruby_definition(frame, "no_span", unexpected_read) == "no_span"
    ordinary = replace(frame, ruby_definition=False)
    assert _check_ruby_definition(ordinary, hit, unexpected_read) == hit


# Capture command and original root in tests/fixtures/evidence/stackprof/README.md.
@pytest.mark.parametrize(("mode", "samples", "add", "total"), [("cpu", 42, 22, 9), ("wall", 82, 12, 44)])
def test_stackprof_real_cart_stacks(mode, samples, add, total) -> None:
    data = (_STACKPROF_DIR / f"cart.{mode}.stackprof.json").read_bytes()
    assert detect_profile_format(data) == "stackprof"
    run = profile_formats.get("stackprof").read(data)
    assert run.value_kind == mode
    assert run.skipped == {}
    assert sum(s.samples for s in run.stacks) == samples
    assert sum(s.weight for s in run.stacks) == samples * 1000
    counts = Counter()
    for stack in run.stacks:
        for i in set(stack.frames):
            counts[run.frames[i].function] += stack.samples
    assert counts["Cart#add"] == add
    assert counts["Cart#total"] == total
    leaves = sum(s.samples for s in run.stacks if run.frames[s.frames[-1]].function == "Cart#total")
    assert leaves == (1 if mode == "cpu" else 18)


def test_speedscope_and_collapsed_are_sniffed_by_content() -> None:
    assert detect_profile_format(_bytes(PYSPY)) == "speedscope"
    assert detect_profile_format(b"main (/r/a.py:3);f (/r/a.py:9) 12\n") == "collapsed"
    assert detect_profile_format(b'{"format": "repowise-evidence-v1"}') is None
    assert detect_profile_format(b"<coverage line-rate='1'/>") is None


def test_sampled_speedscope_keeps_inclusive_and_self_and_explains_by_production() -> None:
    run = profile_formats.get("speedscope").read(_bytes(PYSPY))
    assert (run.unit, run.tool_name, run.tool_version, run.value_kind) == (
        "s", "py-spy", "0.4.3", None,
    )
    conv = _convert(run)
    got = _entries(conv)
    # json.read below App.load is outside the checkout: its time is load's own.
    assert got["pkg.app.App.load"]["self"] == pytest.approx(0.5)
    assert got["pkg.app.App.load"]["total"] == pytest.approx(0.5)
    assert got["pkg.app.App.run"]["total"] == pytest.approx(0.7)
    assert got["pkg.app.App.run"]["self"] == pytest.approx(0.1)  # under test_run
    assert got["pkg.app.App.run"]["total_samples"] == 4
    assert got["tests.test_app.test_run"]["total"] == pytest.approx(0.1)
    # The stack ending in an unresolved repo frame charges no self time.
    assert sum(e["self"] for e in got.values()) == pytest.approx(0.6)
    assert conv.total == pytest.approx(1.0)  # the empty stack counts
    # Explained: stacks with a production frame, so not the other checkout's stack nor
    # the empty one. The test-only frame does not count alone; its stack also runs App.run.
    assert conv.explained == pytest.approx(0.7)
    assert conv.summary()["explained_share"] == pytest.approx(0.7)
    assert conv.document["skipped"] == {"outside_repo": 3, "second_signal_mismatch": 1}


def test_a_frame_in_another_checkout_is_never_joined_by_suffix() -> None:
    run = profile_formats.get("speedscope").read(_bytes(PYSPY))
    conv = _convert(run)
    # App.load at the other checkout's path carried 0.2 s: outside, with runpy and json.
    assert conv.frame_time["outside_root"] == pytest.approx(1.4)
    assert _entries(conv)["pkg.app.App.load"]["total"] == pytest.approx(0.5)


def test_skip_rate_is_the_share_of_repo_frame_time_not_resolved() -> None:
    conv = _convert(profile_formats.get("speedscope").read(_bytes(PYSPY)))
    # Repo frame time: run 0.7 + load 0.5 + helper 0.1 + test_run 0.1.
    assert conv.skip_rate == pytest.approx(0.1 / 1.4)
    assert conv.summary()["skipped_share_by_reason"] == {"second_signal_mismatch": 0.0714}


def test_evented_speedscope_charges_each_interval_to_the_open_stack() -> None:
    run = profile_formats.get("speedscope").read(_bytes(PYINSTRUMENT))
    assert run.value_kind == "wall"  # pyinstrument times the wall clock
    assert all(s.samples is None for s in run.stacks)
    conv = _convert(run, value_kind=None)
    got = _entries(conv)
    assert (got["pkg.app.App.run"]["total"], got["pkg.app.App.run"]["self"]) == (3.0, 2.0)
    assert (got["pkg.app.App.load"]["total"], got["pkg.app.App.load"]["self"]) == (1.0, 1.0)
    assert "self_samples" not in got["pkg.app.App.run"]


def test_a_dotnet_trace_export_reads_its_events_one_at_a_time(monkeypatch) -> None:
    monkeypatch.setattr(speedscope, "STREAM_FROM_BYTES", 0)
    # dotnet-trace's own spacing, an escaped key, and an events array in a profile
    # of an unknown type left alone.
    text = (
        '{ "exporter": "Microsoft.Diagnostics.Tracing.TraceEvent@3.1.23.0",'
        ' "$schema": "https://www.speedscope.app/file-format-schema.json",'
        ' "shared": { "frames": [ { "name": "Calc!A.B.Run()" }, { "name": "Calc!A.B.Load()" } ] },'
        ' "profiles": [ { "type": "evented", "unit": "milliseconds", "events": [] },'
        ' { "type": "evented", "unit": "milliseconds", "events": [ { "type": "O", "frame": 0, "at": 1.5 },'
        ' { "type": "O", "frame": 1, "at": 2 }, { "type": "C", "frame": 1, "at": 4 },'
        ' { "type": "C", "frame": 0, "at": 6.5 } ] },'
        ' { "type": "other", "unit": "milliseconds", "events": [ { "type": "O", "frame": 0, "at": 0 } ] } ],'
        ' "n\\u0061me": "run" }\n'
    )
    run = profile_formats.get("speedscope").read(text.encode())
    assert {s.frames: s.weight for s in run.stacks} == {(0,): 3.0, (0, 1): 2.0}
    assert run.skipped == {"unknown_profile_type": 1}
    assert (run.tool_name, run.value_kind) == ("Microsoft.Diagnostics.Tracing.TraceEvent", "wall")


@pytest.mark.parametrize(
    "tail",
    [
        '{ "type": "O", "frame": 0, "at": 1 } ] } ] } extra',  # data after the document
        '{ "type": "O", "frame": 0, "at": 1 }, ] } ] }',  # a trailing comma
        '{ "type": "O", "frame": 0, "at": 1 }',  # cut off mid-array
    ],
)
def test_a_broken_events_array_is_not_a_speedscope_file(tail: str, monkeypatch) -> None:
    monkeypatch.setattr(speedscope, "STREAM_FROM_BYTES", 0)
    text = (
        '{"$schema": "https://www.speedscope.app/file-format-schema.json",'
        ' "shared": {"frames": [{"name": "f"}]},'
        ' "profiles": [{"type": "evented", "unit": "seconds", "events": [' + tail
    )
    with pytest.raises(EvidenceFormatError, match="not a speedscope file"):
        profile_formats.get("speedscope").read(text.encode())


def test_the_document_goes_through_the_v1_parser() -> None:
    conv = _convert(profile_formats.get("speedscope").read(_bytes(PYSPY)))
    doc = parse_evidence(json.dumps(conv.document))
    assert (doc.kind, doc.value_kind, doc.unit, doc.tool_name) == ("profile", "wall", "s", "py-spy")
    assert {(e["path"], e["function"], e["line"]) for e in doc.entries} == {
        ("pkg/app.py", "pkg.app.App.run", 3),
        ("pkg/app.py", "pkg.app.App.load", 22),
        ("tests/test_app.py", "tests.test_app.test_run", 1),
    }


def test_dirty_files_are_skipped_through_the_resolver() -> None:
    conv = _convert(
        profile_formats.get("speedscope").read(_bytes(PYSPY)), dirty_paths=["pkg/app.py"]
    )
    assert set(_entries(conv)) == {"tests.test_app.test_run"}
    assert conv.document["skipped"]["dirty"] == 3


def test_a_memory_profile_or_a_broken_file_is_refused() -> None:
    bytes_profile = {**PYSPY, "profiles": [{**PYSPY["profiles"][0], "unit": "bytes"}]}
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("speedscope").read(_bytes(bytes_profile))
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("speedscope").read(b'{"speedscope": 1}')


def test_a_profile_without_its_clock_is_refused() -> None:
    run = profile_formats.get("speedscope").read(_bytes(PYSPY))
    with pytest.raises(EvidenceFormatError, match="CPU or wall"):
        _convert(run, value_kind=None)


def test_typescript_frames_of_the_checkout_are_refused() -> None:
    doc = {**PYSPY, "shared": {"frames": [{"name": "send", "file": _f("src\\app.ts"), "line": 4,
                                           "col": 3}]},
           "profiles": [{"type": "sampled", "unit": "none", "samples": [[0]]}]}
    run = profile_formats.get("speedscope").read(_bytes(doc))
    with pytest.raises(EvidenceFormatError, match="TypeScript"):
        _convert(run)


# -- collapsed -----------------------------------------------------------------

COLLAPSED = "\n".join([
    f"<module> ({ROOT}\\run.py:1);App.run ({ROOT}\\pkg\\app.py:10);App.load ({ROOT}\\pkg\\app.py:25) 30",
    f"<module> ({ROOT}\\run.py:1);App.run ({ROOT}\\pkg\\app.py:10);dumps (C:\\Python\\json.py:5) 10",
    f"py::run:{ROOT}\\pkg\\app.py;[unknown] 5",  # perf: a path, no line
    f"App.load ({OTHER}\\pkg\\app.py:25) 4",
    " 3",  # an idle sample with no frames
    "not a stack line",
])


def test_collapsed_sniff_skips_comment_header() -> None:
    data = b"# generated by profiler\nmain;worker 12\n"
    assert detect_profile_format(data) == "collapsed"


def test_collapsed_sniff_skips_more_than_five_comment_lines() -> None:
    header = b"".join(f"# comment {i}\n".encode() for i in range(7))
    data = header + b"main;worker 12\n"
    assert detect_profile_format(data) == "collapsed"


def test_collapsed_sniff_skips_comment_header_larger_than_default_sample() -> None:
    header = b"".join(b"# " + b"x" * 100 + b"\n" for _ in range(50))
    data = header + b"main;worker 12\n"

    assert len(header) > 4096
    assert detect_profile_format(data) == "collapsed"


def test_collapsed_sniff_skips_comments_before_long_stack() -> None:
    header = b"# generated by profiler\n"
    stack = ";".join(f"frame{i}" for i in range(600)) + " 12\n"
    data = header + stack.encode()
    assert len(data) > 4096
    assert detect_profile_format(data) == "collapsed"


def test_collapsed_sniff_rejects_comment_only_file() -> None:
    assert detect_profile_format(b"# generated by profiler\n# another comment\n") is None


def test_collapsed_lines_carry_name_path_and_line() -> None:
    run = profile_formats.get("collapsed").read(COLLAPSED.encode())
    assert run.unit == "samples" and run.value_kind is None
    assert run.skipped == {"malformed_line": 1}
    frame = run.frames[1]
    assert (frame.function, frame.path, frame.line, frame.language) == (
        "App.run", f"{ROOT}\\pkg\\app.py", 10, "python",
    )
    assert sum(s.weight for s in run.stacks) == 52


def test_collapsed_conversion_skips_lineless_frames_and_other_checkouts() -> None:
    conv = _convert(profile_formats.get("collapsed").read(COLLAPSED.encode()))
    got = _entries(conv)
    assert (got["pkg.app.App.run"]["total"], got["pkg.app.App.run"]["self"]) == (40, 10)
    assert got["pkg.app.App.load"]["total_samples"] == 30
    # run.py is not indexed; the perf frame has no line to check its name on.
    assert conv.document["skipped"] == {
        "bad_line": 1, "malformed_line": 1, "not_indexed": 1, "outside_repo": 3,
    }
    assert conv.total == 52
    assert conv.explained == 40
    # Every stack counted its samples, so the run's count is known.
    assert conv.document["total_samples"] == 52


def test_a_file_with_no_stack_line_is_refused() -> None:
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("collapsed").read(b"hello\n")


# -- pprof ---------------------------------------------------------------------

# A real `go test -run TestPrimes -count=1 -cpuprofile cpu.pprof ./calc` of the
# fixture module, run from D:\src\pprofgo. isPrime and Primes were inlined into
# TestPrimes, so one location carries three lines.
PPROF_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "pprof_go"
GO_ROOT = "D:\\src\\pprofgo"


def _go_symbols() -> dict[str, list[IndexedSymbol]]:
    """The fixture's functions, with spans checked against its source."""
    spans = {
        "calc/calc.go": [
            ("Primes", 5, 13), ("isPrime", 16, 23), ("SumSquares", 26, 32), ("square", 34, 34),
        ],
        "calc/calc_test.go": [("TestPrimes", 5, 17), ("BenchmarkPrimes", 19, 23)],
    }
    out: dict[str, list[IndexedSymbol]] = {}
    for path, funcs in spans.items():
        lines = (PPROF_DIR / path).read_text(encoding="utf-8").splitlines()
        for name, start, end in funcs:
            assert lines[start - 1].startswith(f"func {name}("), (path, name)
            out.setdefault(path, []).append(_sym(path, f"calc.{name}", start, end, "function"))
    return out


def _go_convert(run: ProfileRun, symbols: dict | None = None):
    return convert_profile(run, root=GO_ROOT, symbols_by_file=symbols or _go_symbols())


def _pb_varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    out = bytearray()
    while True:
        out.append((value & 0x7F) | (0x80 if value > 0x7F else 0))
        value >>= 7
        if not value:
            return bytes(out)


def _pb(field: int, value: int | bytes) -> bytes:
    if isinstance(value, int):
        return _pb_varint(field << 3) + _pb_varint(value)
    return _pb_varint(field << 3 | 2) + _pb_varint(len(value)) + value


def _pprof(
    samples: list[tuple[list[int], list[int]]],
    locations: dict[int, list[tuple[int, int]]],
    functions: dict[int, tuple[str, str, int]],
    sample_types: tuple[tuple[str, str], ...] = (("samples", "count"), ("cpu", "nanoseconds")),
    packed: bool = True,
    mappings: dict[int, str] | None = None,
    location_mappings: dict[int, int] | None = None,
) -> bytes:
    """A Profile message; each sample is (location ids leaf first, values)."""
    strings = [""]

    def s(text: str) -> int:
        if text not in strings:
            strings.append(text)
        return strings.index(text)

    out = _pb(9, 1_700_000_000)  # time_nanos first, as Go writes it
    out += b"".join(_pb(1, _pb(1, s(t)) + _pb(2, s(u))) for t, u in sample_types)
    for ids, values in samples:
        if packed:
            body = _pb(1, b"".join(map(_pb_varint, ids))) + _pb(
                2, b"".join(map(_pb_varint, values))
            )
        else:
            body = b"".join(_pb(1, i) for i in ids) + b"".join(_pb(2, v) for v in values)
        out += _pb(2, body)
    for map_id, filename in (mappings or {}).items():
        out += _pb(3, _pb(1, map_id) + _pb(5, s(filename)))
    for loc_id, lines in locations.items():
        line_msgs = b"".join(_pb(4, _pb(1, f) + _pb(2, ln)) for f, ln in lines)
        mapped = (location_mappings or {}).get(loc_id)
        out += _pb(4, _pb(1, loc_id) + (_pb(2, mapped) if mapped else b"") + line_msgs)
    for fn_id, (name, path, start) in functions.items():
        out += _pb(5, _pb(1, fn_id) + _pb(2, s(name)) + _pb(4, s(path)) + _pb(5, start))
    return out + b"".join(_pb(6, text.encode()) for text in strings)


def test_a_go_cpu_profile_is_sniffed_gzipped_or_raw() -> None:
    gz = (PPROF_DIR / "cpu.pprof").read_bytes()
    assert detect_profile_format(gz) == "pprof"
    assert detect_profile_format(gzip.decompress(gz)) == "pprof"
    assert detect_profile_format(gzip.compress(b"hello world\n")) is None
    assert detect_profile_format(b"\x0a\x04hello") is None


def test_comments_packed_or_not_still_sniff_and_read() -> None:
    body = _pprof(
        samples=[([1], [2, 20])],
        locations={1: [(1, 8)]},
        functions={1: ("example.com/pprofgo/calc.Primes", "D:/src/pprofgo/calc/calc.go", 5)},
    )
    for comment in (_pb(13, _pb_varint(1) + _pb_varint(2)), _pb(13, 1) + _pb(13, 2)):
        # The comment leads, so the sniff walks over it before any sample type.
        data = comment + body
        assert detect_profile_format(data) == "pprof"
        run = profile_formats.get("pprof").read(gzip.compress(data))
        assert sum(s.samples or 0 for s in run.stacks) == 2


def test_an_unsymbolized_address_in_a_shared_library_is_that_library_file() -> None:
    # gperftools + ``pprof -symbolize=local`` on a C binary: libz has no symbols,
    # so its addresses carry no name or file; the executable's own unsymbolized
    # address (the first mapping) and a vdso one keep no file.
    data = _pprof(
        samples=[([1, 4], [1, 10]), ([2, 4], [1, 10]), ([3, 4], [1, 10])],
        locations={1: [], 2: [], 3: [], 4: [(1, 7)]},
        functions={1: ("main", "/work/app/main.c", 3)},
        mappings={1: "/work/app/app", 2: "/usr/lib/libz.so.1", 3: "[vdso]"},
        location_mappings={1: 2, 2: 1, 3: 3, 4: 1},
    )
    run = profile_formats.get("pprof").read(data)
    leaves = {run.frames[s.frames[-1]]: s.weight for s in run.stacks}
    assert sorted(f.path for f in leaves) == ["", "/usr/lib/libz.so.1"]
    # The split then counts libz's time as a library's, not as main's own.
    from repowise.core.evidence.profile_convert import is_library_frame

    assert [is_library_frame(f, "outside_root") for f in sorted(leaves, key=lambda f: f.path)] == [
        False,
        True,
    ]


def test_an_executable_listed_after_a_library_never_reads_as_a_library() -> None:
    # A converter that lists the vdso first: the executable's own address keeps no file.
    data = _pprof(
        samples=[([1, 2], [1, 10])],
        locations={1: [], 2: [(1, 7)]},
        functions={1: ("main", "/work/app/main.c", 3)},
        mappings={1: "[vdso]", 2: "/work/app/app"},
        location_mappings={1: 2, 2: 2},
    )
    run = profile_formats.get("pprof").read(data)
    assert [run.frames[s.frames[-1]].path for s in run.stacks] == [""]


def test_a_real_go_profile_reads_cpu_time_with_inlined_frames_innermost_last() -> None:
    run = profile_formats.get("pprof").read((PPROF_DIR / "cpu.pprof").read_bytes())
    assert (run.unit, run.value_kind) == ("ns", "cpu")
    assert sum(s.samples or 0 for s in run.stacks) == 106
    assert sum(s.weight for s in run.stacks) == 1_060_000_000  # 10 ms per sample
    names: Counter[tuple[str, ...]] = Counter()
    for stack in run.stacks:
        names[tuple(run.frames[i].function.rsplit(".", 1)[-1] for i in stack.frames)] += (
            stack.samples or 0
        )
    # One location: isPrime inlined into Primes inlined into TestPrimes.
    assert names[("tRunner", "TestPrimes", "Primes", "isPrime")] == 59
    is_prime = next(f for f in run.frames if f.function.endswith(".isPrime"))
    assert (is_prime.path, is_prime.start_line, is_prime.language) == (
        "D:/src/pprofgo/calc/calc.go", 16, "go",
    )


def test_a_real_go_profile_joins_inlined_frames_to_their_own_functions() -> None:
    run = profile_formats.get("pprof").read((PPROF_DIR / "cpu.pprof").read_bytes())
    conv = _go_convert(run)
    got = _entries(conv)
    assert got["calc.isPrime"]["total_samples"] == 59
    assert got["calc.isPrime"]["self_samples"] == 59
    assert got["calc.Primes"]["total_samples"] == 60
    assert got["calc.SumSquares"]["self_samples"] == 28
    assert got["calc.TestPrimes"]["total_samples"] == 106
    assert conv.skip_rate == 0
    # testing.tRunner, in GOROOT, is the one frame outside the checkout.
    assert conv.document["skipped"] == {"outside_repo": 1}
    # Only the stack in TestPrimes alone has no production frame.
    assert conv.explained_share == pytest.approx(88 / 106)


def test_raw_and_gzipped_profiles_read_the_same() -> None:
    gz = (PPROF_DIR / "cpu.pprof").read_bytes()
    read = profile_formats.get("pprof").read
    assert read(gzip.decompress(gz)) == read(gz)


def test_a_line_labelled_with_the_wrong_inlined_function_is_skipped() -> None:
    # The compiler labelled calc.go:18, inside isPrime, as Primes (start line 5).
    data = _pprof(
        samples=[([1], [7, 70])],
        locations={1: [(1, 18)]},
        functions={1: ("example.com/pprofgo/calc.Primes", "D:/src/pprofgo/calc/calc.go", 5)},
    )
    conv = _go_convert(profile_formats.get("pprof").read(data))
    assert conv.document["symbols"] == []
    assert conv.document["skipped"] == {"second_signal_mismatch": 1}
    assert conv.skip_rate == 1


def test_an_index_whose_start_line_moved_skips_the_frame() -> None:
    symbols = _go_symbols()
    symbols["calc/calc.go"] = [
        _sym("calc/calc.go", "calc.isPrime", 15, 23, "function") if s.name == "isPrime" else s
        for s in symbols["calc/calc.go"]
    ]
    run = profile_formats.get("pprof").read((PPROF_DIR / "cpu.pprof").read_bytes())
    conv = _go_convert(run, symbols)
    assert "calc.isPrime" not in _entries(conv)
    assert conv.document["skipped"]["second_signal_mismatch"] == 2  # lines 17 and 18


def test_frames_outside_the_root_and_unsymbolized_addresses_are_outside() -> None:
    data = _pprof(
        samples=[([1, 2, 3], [3, 30])],
        locations={1: [(1, 18)], 2: [(2, 8)], 3: []},
        functions={
            1: ("example.com/pprofgo/calc.isPrime", "D:/src/other/calc/calc.go", 16),
            2: ("example.com/pprofgo/calc.Primes", "D:/src/pprofgo/calc/calc.go", 5),
        },
        packed=False,
    )
    run = profile_formats.get("pprof").read(gzip.compress(data))
    conv = _go_convert(run)
    # isPrime from another checkout never joins; Primes, its caller, takes the time.
    assert _entries(conv)["calc.Primes"]["self"] == 30
    assert conv.document["skipped"] == {"outside_repo": 2}


def test_a_trimpath_build_reads_and_joins_only_through_the_repos_own_module() -> None:
    # The same test run as cpu.pprof, built with -trimpath: files named by import path.
    run = profile_formats.get("pprof").read((PPROF_DIR / "trimpath.pprof").read_bytes())
    assert {f.path for f in run.frames if f.language == "go"} >= {"example.com/pprofgo/calc/calc.go"}
    # No go.mod here declares the module: refused at conversion, with the reason.
    with pytest.raises(EvidenceFormatError, match="-trimpath"):
        refuse_trimmed_paths(run.frames)
    with pytest.raises(EvidenceFormatError, match="-trimpath"):
        refuse_trimmed_paths(
            anchor_module_frames(run.frames, root=GO_ROOT, modules={"example.com/other": ""})
        )
    # The fixture's go.mod declares example.com/pprofgo at the checkout's top.
    for root in (GO_ROOT, "/app"):
        anchored = anchor_module_frames(run.frames, root=root, modules={"example.com/pprofgo": ""})
        refuse_trimmed_paths(anchored)
        conv = convert_profile(
            replace(run, frames=tuple(anchored)), root=root, symbols_by_file=_go_symbols()
        )
        got = _entries(conv)
        assert got["calc.isPrime"]["self_samples"] == got["calc.isPrime"]["total_samples"] > 0
        assert set(got) >= {"calc.isPrime", "calc.Primes", "calc.TestPrimes"}
        # testing/testing.go is the standard library's, never the repo's.
        assert conv.document["skipped"] == {"outside_repo": 1}


def test_a_go_profile_built_elsewhere_joins_under_its_runtime_root_only() -> None:
    run = profile_formats.get("pprof").read((PPROF_DIR / "cpu.pprof").read_bytes())
    moved = replace(run, frames=tuple(
        replace(f, path=f.path.replace("D:/src/pprofgo", "/app")) for f in run.frames
    ))
    at_app = _entries(convert_profile(moved, root="/app", symbols_by_file=_go_symbols()))
    assert at_app == _entries(_go_convert(run))
    # Read under the checkout's own path, the container's frames are another checkout's.
    elsewhere = convert_profile(moved, root=GO_ROOT, symbols_by_file=_go_symbols())
    assert _entries(elsewhere) == {}


def test_a_memory_profile_or_a_broken_one_is_refused() -> None:
    read = profile_formats.get("pprof").read
    heap = _pprof(
        samples=[([1], [1, 512])],
        locations={1: [(1, 8)]},
        functions={1: ("calc.Primes", "D:/src/pprofgo/calc/calc.go", 5)},
        sample_types=(("alloc_objects", "count"), ("alloc_space", "bytes")),
    )
    with pytest.raises(EvidenceFormatError, match="alloc_space/bytes"):
        read(heap)
    with pytest.raises(EvidenceFormatError):
        read((PPROF_DIR / "cpu.pprof").read_bytes()[:200])
    missing_location = _pprof(
        samples=[([9], [1, 10])], locations={1: [(1, 8)]},
        functions={1: ("calc.Primes", "D:/src/pprofgo/calc/calc.go", 5)},
    )
    with pytest.raises(EvidenceFormatError, match="location 9"):
        read(missing_location)


# -- registry ------------------------------------------------------------------


def test_a_plugin_format_is_one_registry_entry(monkeypatch: pytest.MonkeyPatch) -> None:
    def read(data: bytes) -> ProfileRun:
        frame = ProfileFrame(f"{ROOT}\\pkg\\app.py", 10, "python", function="App.run")
        return ProfileRun(frames=(frame,), stacks=(Stack((0,), 7.0, 7),), unit="samples")

    monkeypatch.setitem(profile_formats._impls, "toy", ProfileFormat(lambda h: h == b"TOY", read))
    assert detect_profile_format(b"TOY") == "toy"
    conv = _convert(profile_formats.get("toy").read(b"TOY"))
    assert _entries(conv)["pkg.app.App.run"]["total"] == 7


def test_a_timed_sampled_profile_needs_a_weight_per_sample() -> None:
    profile = {**PYSPY["profiles"][0], "weights": [0.4]}
    with pytest.raises(EvidenceFormatError, match="weight"):
        profile_formats.get("speedscope").read(_bytes({**PYSPY, "profiles": [profile]}))


def test_one_stack_longer_than_the_sniff_window_is_still_collapsed() -> None:
    deep = ";".join(f"f{i} (/r/a.py:{i + 1})" for i in range(400)) + " 3\n"
    assert len(deep) > 4096
    assert detect_profile_format(deep.encode()) == "collapsed"


def test_module_body_self_time_is_its_import_row_not_dropped() -> None:
    doc = {**PYSPY, "shared": {"frames": [
        {"name": "<module>", "file": _f("pkg\\app.py"), "line": 35},
        {"name": "loads", "file": "C:\\Python\\json.py", "line": 3},
    ]}, "profiles": [{"type": "sampled", "unit": "none", "samples": [[0, 1], [0]],
                      "weights": [2, 1]}]}
    conv = _convert(profile_formats.get("speedscope").read(_bytes(doc)))
    [row] = conv.document["symbols"]
    assert (row["path"], row["function"], row["self"]) == ("pkg/app.py", "<module>", 3.0)
    assert conv.explained == 3.0
    assert conv.self_unattributed == {}


def test_unit_none_weights_are_sample_counts() -> None:
    doc = {**PYSPY, "profiles": [{"type": "sampled", "unit": "none",
                                  "samples": [[0, 1, 2], [0, 1]], "weights": [5, 2]}]}
    got = _entries(_convert(profile_formats.get("speedscope").read(_bytes(doc))))
    assert got["pkg.app.App.run"]["total"] == got["pkg.app.App.run"]["total_samples"] == 7
    assert got["pkg.app.App.load"]["self_samples"] == 5


def test_an_evented_profile_keeps_sample_counts_of_sampled_ones_in_the_file() -> None:
    sampled = {"type": "sampled", "unit": "seconds", "samples": [[2]], "weights": [0.5]}
    evented = {"type": "evented", "unit": "seconds", "events": [
        {"type": "O", "at": 0, "frame": 1}, {"type": "C", "at": 1, "frame": 1},
    ]}
    run = profile_formats.get("speedscope").read(
        _bytes({**PYSPY, "profiles": [sampled, evented]})
    )
    samples = {s.frames: s.samples for s in run.stacks}
    assert samples == {(2,): 1, (1,): None}
    # Part of the run counted no samples, so the run's count is unknown.
    assert "total_samples" not in _convert(run).document


def test_speedscope_is_sniffed_by_its_schema_key_not_the_word() -> None:
    assert detect_profile_format(b'{"name": "speedscope run", "profiles": []}') is None
    assert detect_profile_format(
        b'{"exporter": "x", "$schema": "https://www.speedscope.app/file-format-schema.json"}'
    ) == "speedscope"


# Waits, libraries and the repo code's own cost.
SPLIT = {**PYSPY, "shared": {"frames": [
    {"name": "<module>", "file": "C:\\Python\\runpy.py", "line": 88},                      # 0
    {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},                           # 1
    {"name": "App.load", "file": _f("pkg\\app.py"), "line": 25},                          # 2
    {"name": "EpollSelector.select", "file": "C:\\Python\\Lib\\selectors.py", "line": 9},  # 3
    {"name": "epoll.poll", "file": "<built-in>", "line": 0},                              # 4
    {"name": "read", "file": "C:\\Python\\json.py", "line": 7},                           # 5
    {"name": "execute", "file": "C:\\venv\\Lib\\site-packages\\sa\\engine.py", "line": 3},  # 6
    {"name": "get", "file": _f(".venv\\Lib\\site-packages\\lib\\x.py"), "line": 4},       # 7
    {"name": "Condition.wait", "file": "C:\\Python\\Lib\\threading.py", "line": 5},       # 8
]}, "profiles": [{
    "type": "sampled", "unit": "seconds",
    "samples": [[0, 1, 3, 4], [0, 1, 2, 5], [0, 1, 2, 6], [0, 1, 7], [0, 1, 7, 8], [0, 8]],
    "weights": [4, 2, 1, 1, 1, 1],
}]}


def test_waits_charge_no_self_time_and_libraries_stay_with_their_caller() -> None:
    conv = _convert(profile_formats.get("speedscope").read(_bytes(SPLIT)))
    got = _entries(conv)
    # The event loop's select under run is a wait; a library inside the checkout
    # (a venv) is charged to run like one outside it.
    assert (got["pkg.app.App.run"]["self"], got["pkg.app.App.run"]["total"]) == (1, 9)
    # json (stdlib) and sqlalchemy (a dependency) below load are load's cost.
    assert (got["pkg.app.App.load"]["self"], got["pkg.app.App.load"]["total"]) == (3, 3)
    # Costliest first by self, not by inclusive.
    assert [e["function"] for e in conv.document["symbols"]] == [
        "pkg.app.App.load", "pkg.app.App.run",
    ]
    # The split counts the standard library (json) as a library, like sqlalchemy.
    # A thread parked with no repo frame on it (the last stack) is idle, not a wait.
    assert (conv.repo_self, conv.waits, conv.libraries, conv.idle) == (0, 5, 4, 1)
    summary = conv.summary()
    assert (
        summary["repo_self_share"],
        summary["wait_share"],
        summary["library_share"],
        summary["idle_share"],
    ) == (0.0, 0.5556, 0.4444, 0.1)
    assert (conv.document["repo_self"], conv.document["waits"]) == (0, 5)
    assert parse_evidence(json.dumps(conv.document)).waits == 5


# A server sampled with py-spy: an idle gunicorn master, an idle pool worker
# (its queue get is C, so ``_worker`` is the leaf), a pool worker running a
# library call with no repo frame, a request in App.run, and a launcher
# waiting on its child.
IDLE = {
    **PYSPY,
    "shared": {
        "frames": [
            {
                "name": "Arbiter.run",
                "file": "/venv/site-packages/gunicorn/arbiter.py",
                "line": 1,
            },  # 0
            {
                "name": "Arbiter.sleep",
                "file": "/venv/site-packages/gunicorn/arbiter.py",
                "line": 2,
            },  # 1
            {
                "name": "Thread._bootstrap",
                "file": "/usr/lib/python3.12/threading.py",
                "line": 3,
            },  # 2
            {
                "name": "_worker",
                "file": "/usr/lib/python3.12/concurrent/futures/thread.py",
                "line": 4,
            },  # 3
            {"name": "execute", "file": "/venv/site-packages/sa/engine.py", "line": 5},  # 4
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},  # 5
            {"name": "Popen.wait", "file": "/usr/lib/python3.12/subprocess.py", "line": 6},  # 6
            {"name": "Condition.wait", "file": "/usr/lib/python3.12/threading.py", "line": 7},  # 7
            {"name": "Server.serve", "file": "/venv/site-packages/uvicorn/server.py", "line": 8},  # 8
            {"name": "EpollSelector.select", "file": "/usr/lib/python3.12/selectors.py", "line": 9},
            {"name": "Future.result", "file": "/usr/lib/python3.12/concurrent/futures/_base.py",
             "line": 10},  # 10
            {"name": "DSession.loop_once", "file": "/venv/site-packages/xdist/dsession.py",
             "line": 11},  # 11
        ]
    },
    "profiles": [
        {
            "type": "sampled",
            "unit": "seconds",
            "samples": [[0, 1], [2, 3], [2, 3, 4], [5, 4], [6], [2, 7], [8, 9], [2, 10, 7], [11, 7]],
            "weights": [4, 2, 1, 1, 1, 1, 2, 1, 1],
        }
    ],
}


def test_a_thread_parked_waiting_for_work_with_no_repo_frame_is_idle() -> None:
    conv = _convert(profile_formats.get("speedscope").read(_bytes(IDLE)))
    # The master's sleep, the worker parked in its queue and the thread in
    # Condition.wait are idle; the worker running a library call is library
    # time, a launcher waiting on its child still waits, and so does the event
    # loop's select, where a request may be awaiting its query, and
    # pytest-xdist's controller waiting on its test workers (one process
    # sampled). A thread waiting on a future's result is not idle (work in
    # flight, not a thread parked for work), and py-spy sampled the thread
    # running that work, so it is no wait either.
    assert (conv.idle, conv.waits, conv.libraries) == (7, 4, 2)
    summary = conv.summary()
    assert (summary["idle_share"], summary["wait_share"]) == (0.5, 0.5714)
    # Idle time is out of the run's total, so it dilutes no row's share; the
    # idle share is of all the time recorded.
    assert conv.total == 7
    # A run with no idle stack carries no idle_share: its summary is unchanged.
    assert "idle_share" not in _convert(
        profile_formats.get("speedscope").read(_bytes(PYSPY))
    ).summary()


# A thread's own poll loop (``App.run`` started by ``Thread._bootstrap_inner``):
# parked in its queue's get, asleep on a ``time.sleep`` line (a C call py-spy
# does not show), running work under it, burning CPU on its own line, and
# waiting on a result; and the same sleep line outside a thread start.
LOOP = {
    **PYSPY,
    "shared": {
        "frames": [
            {"name": "Thread._bootstrap_inner", "file": "/usr/lib/python3.12/threading.py",
             "line": 1},  # 0
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},  # 1 sleep line
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 8},  # 2 queue get
            {"name": "Queue.get", "file": "/usr/lib/python3.12/queue.py", "line": 2},  # 3
            {"name": "Condition.wait", "file": "/usr/lib/python3.12/threading.py", "line": 3},
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 12},  # 5 calls load
            {"name": "App.load", "file": _f("pkg\\app.py"), "line": 25},  # 6
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 14},  # 7 own work
            {"name": "Future.result", "file": "/usr/lib/python3.12/concurrent/futures/_base.py",
             "line": 4},  # 8
            {"name": "<module>", "file": "C:\\Python\\runpy.py", "line": 88},  # 9
            {"name": "Thread.run", "file": "/usr/lib/python3.12/threading.py", "line": 5},  # 10
            {"name": "Queue.put", "file": "/usr/lib/python3.12/queue.py", "line": 6},  # 11
            {"name": "Retry.sleep", "file": "/venv/site-packages/urllib3/util/retry.py",
             "line": 7},  # 12
        ]
    },
    "profiles": [
        {
            "type": "sampled",
            "unit": "seconds",
            "samples": [
                [0, 1], [0, 2, 3, 4], [0, 5, 6], [0, 7], [0, 2, 8, 4], [9, 1],
                [10, 1], [0, 2, 11, 4], [0, 2, 12, 4], [0, 5, 6, 3, 4],
            ],
            "weights": [2, 3, 1, 1, 1, 1, 1, 1, 1, 1],
        }
    ],
}
LOOP_LINES = {8: "item = self.queue.get(timeout=1)", 10: "time.sleep(1)", 14: "total += 1"}


def _loop_lines(rel: str) -> list[str] | None:
    if rel != "pkg/app.py":
        return None
    return [LOOP_LINES.get(n, "") for n in range(1, 41)]


def test_a_threads_own_loop_parked_waiting_for_work_is_idle() -> None:
    run = profile_formats.get("speedscope").read(_bytes(LOOP))
    conv = _convert(run, read_lines=_loop_lines)
    got = _entries(conv)
    # The queue get and the sleep line under a thread start (``_bootstrap_inner``
    # or ``Thread.run`` with a target) are idle and on no row; work under the
    # loop and its own CPU line count as before. The same sleep line outside a
    # thread start, a put on a full queue, a wait reached through a library, and
    # a wait under work the loop runs are waits. A wait on a future's result is
    # not idle, and in a py-spy run the thread computing it is sampled, so it is
    # no wait either.
    assert (conv.idle, conv.waits) == (6, 4)
    assert got["pkg.app.App.run"]["self"] == pytest.approx(1)
    assert got["pkg.app.App.run"]["total"] == pytest.approx(7)
    assert got["pkg.app.App.load"]["self"] == pytest.approx(1)
    # The parked loop is idle like any idle thread: out of the run's total.
    assert conv.total == 7
    # With no source to read, the sleep lines' time stays the loop's own.
    unread = _entries(_convert(run))
    assert unread["pkg.app.App.run"]["self"] == pytest.approx(5)


def test_a_wait_is_a_runtime_or_standard_library_frame_only() -> None:
    from repowise.core.evidence.profile_convert import is_wait_frame

    def frame(path: str, name: str) -> ProfileFrame:
        return ProfileFrame(path=path, line=1, language="python", function=name)

    assert is_wait_frame(frame("/usr/lib/python3.12/threading.py", "Event.wait"))
    assert is_wait_frame(frame("/usr/lib/python3.12/concurrent/futures/_base.py", "result"))
    assert is_wait_frame(frame("<built-in>", "time.sleep"))
    assert not is_wait_frame(frame("/usr/lib/python3.12/threading.py", "Thread.start"))
    assert not is_wait_frame(frame("/venv/site-packages/pkg/queue.py", "get"))
    assert not is_wait_frame(frame("/usr/lib/python3.12/json/decoder.py", "decode"))


def test_a_short_standard_library_path_is_a_wait_and_a_child_process_frame_too() -> None:
    # py-spy without --full-filenames: paths relative to sys.path, backslashes on Windows.
    from repowise.core.evidence.profile_convert import is_child_process_frame, is_wait_frame

    def frame(path: str, name: str) -> ProfileFrame:
        return ProfileFrame(path=path, line=1, language="python", function=name)

    pool = frame(r"multiprocessing\pool.py", "ApplyResult.get")
    assert is_wait_frame(pool) and is_child_process_frame(pool)
    assert is_wait_frame(frame("threading.py", "Event.wait"))
    assert is_child_process_frame(frame("subprocess.py", "Popen.__init__"))
    assert not is_wait_frame(frame("mythreading.py", "Event.wait"))
    assert not is_child_process_frame(frame("mysubprocess.py", "run"))
    assert not is_child_process_frame(frame(r"multiprocessing\dummy\__init__.py", "Pool"))


@pytest.mark.parametrize(("given", "read"), [(3, 3), (0, 0), (-1, None), ("3", None), (True, None)])
def test_a_speedscope_file_carries_the_failed_test_count_of_its_run(given, read) -> None:
    run = profile_formats.get("speedscope").read(_bytes({**PYINSTRUMENT, "testsFailed": given}))
    assert run.tests_failed == read
    assert profile_formats.get("speedscope").read(_bytes(PYINSTRUMENT)).tests_failed is None


# -- perf (perf_to_profile) ----------------------------------------------

# Written in /work/shop of an Ubuntu 24.04 container with FPC 3.2.2:
#   fpc -gw3 shop.lpr
#   perf record -e cpu-clock:u -F 999 -g -o /work/perf.data ./shop
#   perf_to_profile -i /work/perf.data -o /work/raw.pb.gz -f
#   pprof -proto -symbolize=local -output=/work/cpu.pb.gz shop /work/raw.pb.gz
# perf_to_profile writes addresses only; pprof adds the files and lines.
FPC_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "pprof_fpc"
FPC_ROOT = "/work"


def _fpc_symbols() -> dict[str, list[IndexedSymbol]]:
    """The fixture's routines, with spans checked against its source."""
    spans = {
        "shop/cart.pas": [
            ("cart.Mix", 30, 33, "function Mix("),
            ("cart.TCart.Total", 35, 51, "function TCart.Total("),
            ("cart.TCart.Total", 53, 61, "function TCart.Total("),
            ("cart.tcart.DISCOUNT", 64, 71, "function tcart.DISCOUNT("),
            ("cart.TTally.Sum", 73, 80, "function TTally.Sum("),
            ("cart.Checksum", 82, 89, "function Checksum("),
        ],
        "shop/shop.lpr": [("shop.Run", 14, 21, "procedure Run;")],
    }
    out: dict[str, list[IndexedSymbol]] = {}
    for path, routines in spans.items():
        lines = (FPC_DIR / path).read_text(encoding="utf-8").splitlines()
        for qualified, start, end, header in routines:
            assert lines[start - 1].startswith(header), (path, qualified)
            symbol = _sym(path, qualified, start, end, "function")
            out.setdefault(path, []).append(replace(symbol, symbol_id=f"{path}:{start}"))
    return out


def test_a_perf_profile_of_a_free_pascal_program_joins_to_its_routines() -> None:
    data = (FPC_DIR / "cpu.pb.gz").read_bytes()
    assert detect_profile_format(data) == "pprof"
    run = profile_formats.get("pprof").read(data)
    assert (run.unit, run.value_kind) == ("ns", "cpu")
    assert sum(s.samples for s in run.stacks) == 793

    conv = convert_profile(
        run,
        root=FPC_ROOT,
        symbols_by_file=_fpc_symbols(),
        read_lines=checkout_reader(FPC_DIR),
    )
    assert conv.skip_rate <= 0.05
    self_time = {(e["function"], e.get("line")): e["self"] for e in conv.document["symbols"]}
    by_name = Counter()
    for (function, _), value in self_time.items():
        by_name[function] += value
    for routine in ("cart.TCart.Total", "cart.Mix", "cart.TTally.Sum", "cart.Checksum"):
        assert by_name[routine] > 0, routine
    # The nested Accumulate has no symbol: its time is the first Total's.
    assert by_name["cart.TCart.Total"] > 200_000_000
    assert by_name["cart.tcart.DISCOUNT"] > 0


@pytest.mark.parametrize("event", ["cpu-clock", "task-clock:u", "cpu-clock:pppH"])
def test_perf_clock_events_are_cpu_time_in_nanoseconds(event: str) -> None:
    data = _pprof(
        samples=[([1], [2, 2_000_000])],
        locations={1: [(1, 8)]},
        functions={1: ("Total", "/work/shop/cart.pas", 0)},
        sample_types=((f"{event}_sample", "count"), (f"{event}_event", "count")),
    )
    assert detect_profile_format(gzip.compress(data)) == "pprof"
    run = profile_formats.get("pprof").read(data)
    assert (run.unit, run.value_kind) == ("ns", "cpu")
    assert [(s.weight, s.samples) for s in run.stacks] == [(2_000_000, 2)]


def test_perf_events_that_do_not_count_time_are_refused() -> None:
    data = _pprof(
        samples=[([1], [2, 900])],
        locations={1: [(1, 8)]},
        functions={1: ("Total", "/work/shop/cart.pas", 0)},
        sample_types=(("cycles:u_sample", "count"), ("cycles:u_event", "count")),
    )
    with pytest.raises(EvidenceFormatError, match="not CPU or wall time"):
        profile_formats.get("pprof").read(data)


_AT = "2026-12-05T10-00-00"


@pytest.mark.parametrize(
    ("exporter", "name", "command"),
    [
        # ``pyinstrument -r speedscope -o p.json app.py --fast``: the script by path.
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: app.py --fast' at {_AT}", "python app.py --fast"),
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: tools\\run.py' at {_AT}", r"python tools\run.py"),
        # ``-m pkg build`` and ``--from-path black src`` read alike: which ran is unknown.
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: black src' at {_AT}", None),
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: -c print(1)' at {_AT}", None),
        # Two arguments or more: ``--label "hello world"`` reads as ``--label hello world``.
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: app.py --label hello world' at {_AT}", None),
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: app.py a b' at {_AT}", None),
        # An argument a shell would read differently, after its quoting was lost.
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: app.py a;b' at {_AT}", None),
        ("pyinstrument@5.1.4", f"CPU profile for 'Program: app.py $HOME' at {_AT}", None),
        # A custom --target-description, the recipe's own file, another tool.
        ("pyinstrument@5.1.4", f"CPU profile for 'nightly build' at {_AT}", None),
        ("pyinstrument@5.1.4", "python", None),
        ("py-spy@0.4.4", "py-spy profile", None),
        ("py-spy@0.4.4", f"CPU profile for 'Program: app.py' at {_AT}", None),
    ],
)
def test_a_pyinstrument_file_names_the_script_it_ran(exporter, name, command) -> None:
    run = profile_formats.get("speedscope").read(
        _bytes({**PYINSTRUMENT, "exporter": exporter, "name": name})
    )
    assert run.command == command
    assert profile_formats.get("speedscope").read(_bytes(PYINSTRUMENT)).command is None


def test_a_wait_through_library_frames_is_the_repo_callers_wait_with_a_wait_leaf() -> None:
    # crewAI's token count: a repo function -> the client library's retry loop ->
    # time.sleep. The library frames between pass the wait to the repo caller, as
    # the wait-owner rule (evidence.hotness) reads it.
    doc = {
        **PYSPY,
        "shared": {
            "frames": [
                {"name": "App.load", "file": _f("pkg/app.py"), "line": 25},  # 0
                {
                    "name": "SyncAPIClient.request",
                    "file": "/venv/site-packages/openai/_base_client.py",
                    "line": 1,
                },  # 1
                {
                    "name": "SyncAPIClient._sleep_for_retry",
                    "file": "/venv/site-packages/openai/_base_client.py",
                    "line": 2,
                },  # 2
                {"name": "time.sleep", "file": "<built-in>", "line": 0},  # 3
            ]
        },
        "profiles": [
            {
                "type": "sampled",
                "unit": "seconds",
                "samples": [[0, 1, 2, 3], [0, 1]],
                "weights": [9, 1],
            }
        ],
    }
    conv = _convert(profile_formats.get("speedscope").read(_bytes(doc)))
    (item,) = _entries(conv)["pkg.app.App.load"]["inside"]
    assert (item["kind"], item["share"]) == ("wait", 1.0)
    assert (item["leaf"]["name"], item["leaf"]["kind"], item["leaf"]["share"]) == (
        "time.sleep",
        "wait",
        0.9,
    )
    assert (conv.waits, conv.libraries) == (9, 1)


def test_an_event_loop_or_a_result_in_flight_is_a_handed_off_share() -> None:
    from repowise.core.evidence.profile_convert import handed_off_share

    # The loop's select (2 of 14), and the future's result, xdist's wait on its
    # workers and a launcher's wait on its child (1 each); idle threads are not
    # handed off.
    run = profile_formats.get("speedscope").read(_bytes(IDLE))
    assert handed_off_share(run) == pytest.approx(5 / 14)
    # pyinstrument shows the loop's select as the built-in it calls.
    loop = ProfileRun(
        frames=(
            ProfileFrame(path=_f("pkg\\app.py"), line=3, language="python", function="App.run"),
            ProfileFrame(path="<built-in>", line=0, language="python", function="epoll.poll"),
        ),
        stacks=(Stack((0, 1), 3.0, 3), Stack((0,), 1.0, 1)),
        unit="s",
        value_kind="wall",
    )
    assert handed_off_share(loop) == pytest.approx(0.75)
    assert handed_off_share(replace(loop, stacks=())) == 0.0
    # Thread.start waits for the new thread, which runs its task meanwhile (a
    # pool started per call); the C call that starts it is handed off too.
    threading_py = "/usr/lib/python3.12/threading.py"
    start = ProfileRun(
        frames=(
            ProfileFrame(path=_f("pkg\\app.py"), line=3, language="python", function="App.run"),
            ProfileFrame(path=threading_py, line=1, language="python", function="start"),
            ProfileFrame(path=threading_py, line=2, language="python", function="wait"),
            ProfileFrame(path="<built-in>", line=0, language="python", function="lock.acquire"),
        ),
        stacks=(Stack((0, 1, 2, 3), 2.0, 2), Stack((0,), 8.0, 8)),
        unit="s",
        value_kind="wall",
    )
    assert handed_off_share(start) == pytest.approx(0.2)


# A pool per call: the main thread in ``App.run`` waits in ``Thread.start``
# and on a future's result while a worker runs ``App.load`` (json below it),
# then blocks on a lock and on a queue of its own; a worker parks in its pool.
HANDED = {
    **PYSPY,
    "shared": {
        "frames": [
            {"name": "App.run", "file": _f("pkg\\app.py"), "line": 10},  # 0
            {"name": "Thread.start", "file": "/usr/lib/python3.12/threading.py", "line": 1},
            {"name": "Event.wait", "file": "/usr/lib/python3.12/threading.py", "line": 2},
            {"name": "Future.result", "file": "/usr/lib/python3.12/concurrent/futures/_base.py",
             "line": 3},  # 3
            {"name": "Thread._bootstrap", "file": "/usr/lib/python3.12/threading.py", "line": 4},
            {"name": "_worker", "file": "/usr/lib/python3.12/concurrent/futures/thread.py",
             "line": 5},  # 5
            {"name": "App.load", "file": _f("pkg\\app.py"), "line": 25},  # 6
            {"name": "read", "file": "/usr/lib/python3.12/json/decoder.py", "line": 6},  # 7
            {"name": "Lock.acquire", "file": "/usr/lib/python3.12/threading.py", "line": 7},
            {"name": "Queue.get", "file": "/usr/lib/python3.12/queue.py", "line": 8},  # 9
        ]
    },
    "profiles": [
        {
            "type": "sampled",
            "unit": "seconds",
            "samples": [[0, 1, 2], [0, 3, 2], [4, 5, 6], [4, 5, 6, 7], [0, 8], [0, 9, 2], [4, 5]],
            "weights": [3, 2, 3, 2, 1, 1, 4],
        }
    ],
}


def test_a_wait_on_work_a_sampled_thread_ran_is_no_wait() -> None:
    run = profile_formats.get("speedscope").read(_bytes(HANDED))
    conv = _convert(run)
    # The worker's work is App.load's and json's; the parked worker is idle. The
    # main thread's waits for the new thread and for its result are that work
    # seen twice, so they count in no bucket; the lock and the queue stay waits.
    assert (conv.repo_self, conv.libraries, conv.waits, conv.idle) == (3, 2, 2, 4)
    assert conv.total == 12  # idle is out of the total
    got = _entries(conv)
    assert (got["pkg.app.App.load"]["self"], got["pkg.app.App.run"]["self"]) == (5, 0)
    # A profile of the main thread alone (pyinstrument) did not sample that work:
    # there the same waits stay waits.
    alone = replace(run, tool_name="pyinstrument", tool_version=None)
    assert _convert(alone).waits == 7


def test_py_spy_names_the_processes_a_profile_sampled() -> None:
    read = profile_formats.get("speedscope").read
    named = {
        **HANDED,
        "profiles": [
            {**HANDED["profiles"][0], "name": f'Process {pid} Thread {tid} "MainThread"'}
            for pid, tid in ((10, 10), (10, 11), (12, 12))
        ],
    }
    assert read(_bytes(named)).processes == 2
    # A file whose profiles do not name their process says nothing.
    assert read(_bytes(HANDED)).processes is None
    # Several files of one run hold a process each, or as many as each names.
    merged = merge_runs([read(_bytes(named)), read(_bytes(HANDED))])
    assert merged.processes == 3


def test_a_wait_on_a_child_process_is_no_wait_when_the_run_sampled_it() -> None:
    pool = "/usr/lib/python3.12/multiprocessing/pool.py"
    run = ProfileRun(
        frames=(
            ProfileFrame(path=_f("pkg\\app.py"), line=10, language="python", function="App.run"),
            ProfileFrame(path=pool, line=1, language="python", function="ApplyResult.get"),
            ProfileFrame(path="<built-in>", line=0, language="python", function="lock.acquire"),
            ProfileFrame(path=_f("pkg\\app.py"), line=25, language="python", function="App.load"),
        ),
        stacks=(Stack((0, 1, 2), 6.0, 6), Stack((3,), 4.0, 4)),
        unit="s",
        value_kind="wall",
        tool_name="py-spy",
    )
    # One process sampled: the pool's work is not in it, so the parent waits.
    assert _convert(run).waits == 6
    # Its workers sampled too (py-spy --subprocesses): their work is App.load's.
    both = _convert(replace(run, processes=2))
    assert (both.waits, both.repo_self, both.child_processes) == (0, 4, 6)
    # A subprocess may be any program (git, a compiler), which py-spy never samples.
    popen = ProfileFrame(path="/usr/lib/python3.12/subprocess.py", line=1, language="python",
                         function="Popen.wait")
    shell = replace(run, frames=(*run.frames[:1], popen, *run.frames[2:]), processes=2)
    assert _convert(shell).waits == 6


def _sleeping(tool: str | None, line_text: str):
    """A py-spy-shaped run whose one stack ends in App.run at line 10, reading *line_text* there."""
    lines = [""] * 40
    lines[9] = line_text
    run = ProfileRun(
        frames=(
            ProfileFrame(path=_f("pkg\\app.py"), line=10, language="python", function="App.run"),
        ),
        stacks=(Stack((0,), 2.0, 2),),
        unit="s",
        value_kind=None,
        tool_name=tool,
    )
    return _convert(run, read_lines=lambda rel: lines if rel == "pkg/app.py" else None)


def test_a_py_spy_leaf_on_a_line_that_calls_time_sleep_waits_in_c() -> None:
    conv = _sleeping("py-spy", "            time.sleep(1)  # poll")
    # py-spy without native frames shows App.run as the leaf: it sleeps, it does not run.
    assert (conv.repo_self, conv.waits) == (0, 2)
    row = _entries(conv)["pkg.app.App.run"]
    assert row["self"] == 0
    # Named as the sleep it is, as a sleep pyinstrument samples is (its own frame).
    assert row["inside"] == [{"name": "time.sleep", "kind": "wait", "share": 1.0}]
    assert _sleeping("py-spy", "        sleep(0.5)").waits == 2


@pytest.mark.parametrize(
    ("tool", "text"),
    [
        ("py-spy", "            self.step()"),
        ("py-spy", "            await asyncio.sleep(1)"),
        ("py-spy", "            x = 1  # time.sleep(1)"),
        ("py-spy", "            self.sleep(1)"),
        ("py-spy", "            await sleep(1)"),
        ("py-spy", "    def sleep(self, seconds):"),
        # pyinstrument's lines are the function's first; its sleep is a frame of its own.
        ("pyinstrument", "            time.sleep(1)"),
        (None, "            time.sleep(1)"),
    ],
)
def test_only_a_py_spy_leaf_on_a_sleep_call_reads_as_sleeping(tool, text) -> None:
    conv = _sleeping(tool, text)
    assert (conv.repo_self, conv.waits) == (2, 0)
