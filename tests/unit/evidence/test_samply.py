"""samply (Firefox Profiler JSON / .json.gz): sniffing, reading, and frame resolution."""

from __future__ import annotations

import gzip
import json

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from repowise.core.frame_resolver import ProfileFrame, place_cpp_frames, resolve_frames
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "/work/repo"


def _sym(
    path: str, qualified: str, start: int, end: int, kind: str = "function"
) -> IndexedSymbol:
    name = qualified.rsplit("::", 1)[-1]
    return IndexedSymbol(
        symbol_id=f"{path}::{qualified}",
        name=name,
        qualified_name=qualified,
        kind=kind,
        signature="",
        file_path=path,
        start_line=start,
        end_line=end,
        visibility="public",
    )


def _samply_doc(
    *,
    threads: list[dict] | None = None,
    meta: dict | None = None,
) -> dict:
    return {
        "meta": meta
        if meta is not None
        else {
            "version": 29,
            "preprocessedProfileVersion": 48,
            "interval": 1,
            "startTime": 1730000000000.0,
            "product": "myapp",
            "importedFrom": "samply",
        },
        "libs": [],
        "threads": threads if threads is not None else [],
    }


def _thread(
    name: str = "Main",
    pid: str = "100",
    *,
    strings_key: str = "stringArray",
    weight_type: str = "samples",
    weights: list[int | float] | None = None,
    stack_indices: list[int | None] | None = None,
) -> dict:
    strings = [
        "mycrate::entry",          # 0
        f"{ROOT}/src/main.rs",     # 1
        "mycrate::parse",          # 2
        f"{ROOT}/src/parse.rs",    # 3
        "std::rt::lang_start",     # 4
        "/rustc/lib/rt.rs",        # 5
        "eng::Tree::FindPairs",    # 6
        "",                        # 7
    ]
    return {
        "name": name,
        "pid": pid,
        "tid": "1",
        strings_key: strings,
        "funcTable": {
            "length": 4,
            "name": [0, 2, 4, 6],
            "fileName": [1, 3, 5, None],
            "lineNumber": [1, 10, 1, None],
            "columnNumber": [None, None, None, None],
        },
        "frameTable": {
            "length": 4,
            "func": [0, 1, 2, 3],
            "line": [5, 14, 20, None],
            "column": [None, None, None, None],
        },
        "stackTable": {
            "length": 4,
            "prefix": [None, 0, 1, 0],
            "frame": [2, 0, 1, 3],  # 0: rt, 1: rt->entry, 2: rt->entry->parse, 3: rt->cpp
        },
        "samples": {
            "length": len(stack_indices) if stack_indices is not None else 2,
            "stack": stack_indices if stack_indices is not None else [2, 3],
            "weight": weights if weights is not None else [3, 2],
            "weightType": weight_type,
        },
    }


def _bytes(doc: dict, *, gz: bool = False) -> bytes:
    raw = json.dumps(doc).encode("utf-8")
    return gzip.compress(raw) if gz else raw


def test_sniff_plain_and_gzip_and_no_false_positives() -> None:
    doc = _samply_doc(threads=[_thread()])
    assert detect_profile_format(_bytes(doc)) == "samply"
    assert detect_profile_format(_bytes(doc, gz=True)) == "samply"

    assert detect_profile_format(b'{"format": "repowise-evidence-v1"}') is None
    assert detect_profile_format(b'{"meta": {"version": 1}, "threads": []}') is None
    assert detect_profile_format(gzip.compress(b'{"hello": "world"}')) is None
    assert (
        detect_profile_format(
            b'{"$schema": "https://www.speedscope.app/file-format-schema.json", "shared": {}, "profiles": []}'
        )
        == "speedscope"
    )


def test_merges_multiple_threads_with_string_array_and_string_table() -> None:
    doc = _samply_doc(
        threads=[
            _thread("Main", pid="100", strings_key="stringArray", stack_indices=[2], weights=[3]),
            _thread(
                "Worker",
                pid="101",
                strings_key="stringTable",
                stack_indices=[2, 3, None],
                weights=[2, 4, 1],
            ),
        ]
    )
    run = profile_formats.get("samply").read(_bytes(doc, gz=True))
    assert run.unit == "samples"
    assert run.tool_name == "samply"
    assert run.processes == 2
    assert run.measured_at is not None

    by_names = {
        tuple(run.frames[i].function for i in s.frames): (s.weight, s.samples)
        for s in run.stacks
    }
    assert by_names[("std::rt::lang_start", "mycrate::entry", "mycrate::parse")] == (5.0, 5)
    assert by_names[("std::rt::lang_start", "eng::Tree::FindPairs")] == (4.0, 4)
    assert by_names[()] == (1.0, 1)


def test_rust_file_line_and_by_name_and_unmatched_skipped() -> None:
    symbols = {
        "src/main.rs": [_sym("src/main.rs", "entry", 1, 10)],
        "src/parse.rs": [_sym("src/parse.rs", "parse", 10, 25)],
    }
    sources = {
        "src/main.rs": ["fn entry() {", "    parse();", "}"],
        "src/parse.rs": ["fn parse() {", "    // work", "}"],
    }

    def reader(rel: str) -> list[str] | None:
        return sources.get(rel)

    thread = _thread(stack_indices=[2], weights=[1])
    # Clear line on frame 1 (parse) to exercise Rust by-name placement (line 0).
    thread["frameTable"]["line"][1] = None
    thread["funcTable"]["lineNumber"][1] = None
    doc = _samply_doc(threads=[thread])

    run = profile_formats.get("samply").read(_bytes(doc))
    res = resolve_frames(run.frames, root=ROOT, symbols_by_file=symbols, read_lines=reader)
    resolved_names = {r.symbol.name for r in res.resolved if r.symbol is not None}
    assert resolved_names == {"entry", "parse"}
    assert res.skipped.get("outside_root", 0) >= 1


def test_cpp_frame_without_file_places_by_name() -> None:
    symbols = {
        "src/tree.cpp": [
            IndexedSymbol(
                symbol_id="src/tree.cpp::Tree", name="Tree", qualified_name="src.tree.Tree",
                kind="class", signature="", file_path="src/tree.cpp", start_line=1, end_line=6, visibility="public",
            ),
            IndexedSymbol(
                symbol_id="src/tree.cpp::Tree::FindPairs", name="FindPairs", qualified_name="src.tree.Tree.FindPairs",
                kind="method", signature="", file_path="src/tree.cpp", start_line=3, end_line=5, visibility="public",
            ),
            IndexedSymbol(
                symbol_id="src/tree.cpp::Grid", name="Grid", qualified_name="src.tree.Grid",
                kind="class", signature="", file_path="src/tree.cpp", start_line=8, end_line=13, visibility="public",
            ),
            IndexedSymbol(
                symbol_id="src/tree.cpp::Grid::FindPairs", name="FindPairs", qualified_name="src.tree.Grid.FindPairs",
                kind="method", signature="", file_path="src/tree.cpp", start_line=10, end_line=12, visibility="public",
            ),
        ],
    }
    sources = {
        "src/tree.cpp": [
            "class Tree {",
            "public:",
            "    void FindPairs() {",
            "        int x = 1;",
            "    }",
            "};",
            "",
            "class Grid {",
            "public:",
            "    void FindPairs() {",
            "        int y = 2;",
            "    }",
            "};",
        ]
    }
    strings = ["eng::Tree::FindPairs", "eng::Grid::FindPairs", "unknown::missing"]
    doc = _samply_doc(
        threads=[
            {
                "name": "Main",
                "stringArray": strings,
                "funcTable": {"length": 3, "name": [0, 1, 2], "fileName": [None, None, None], "lineNumber": [None, None, None]},
                "frameTable": {"length": 3, "func": [0, 1, 2], "line": [None, None, None]},
                "stackTable": {"length": 3, "prefix": [None, 0, 1], "frame": [0, 1, 2]},
                "samples": {"length": 1, "stack": [2], "weight": [1], "weightType": "samples"},
            }
        ]
    )
    run = profile_formats.get("samply").read(_bytes(doc))
    assert all(f.language == "cpp" and not f.path for f in run.frames)

    placed = place_cpp_frames(
        run.frames, root=ROOT, symbols_by_file=symbols, read_lines=sources.get
    )
    res = resolve_frames(placed, root=ROOT, symbols_by_file=symbols, read_lines=sources.get)
    resolved_names = {r.symbol.qualified_name for r in res.resolved if r.symbol is not None}
    assert resolved_names == {"src.tree.Tree.FindPairs", "src.tree.Grid.FindPairs"}
    assert res.skipped.get("outside_root") == 1


def test_tracing_ms_and_rejects_bytes_and_corrupt_gzip() -> None:
    doc = _samply_doc(threads=[_thread(weight_type="tracing-ms", weights=[1.5, 2.5])])
    run = profile_formats.get("samply").read(_bytes(doc))
    assert run.unit == "ms"
    assert all(s.samples is None for s in run.stacks)

    bytes_doc = _samply_doc(threads=[_thread(weight_type="bytes")])
    with pytest.raises(EvidenceFormatError):
        profile_formats.get("samply").read(_bytes(bytes_doc))

    with pytest.raises(EvidenceFormatError):
        profile_formats.get("samply").read(b"\x1f\x8bnot-gzip")


def test_cycle_in_stack_table_is_skipped_without_crashing() -> None:
    thread = _thread(stack_indices=[0, 1], weights=[1, 2])
    thread["stackTable"]["prefix"] = [0, None]  # 0 points to itself
    doc = _samply_doc(threads=[thread])
    run = profile_formats.get("samply").read(_bytes(doc))
    assert run.skipped.get("bad_sample") == 1
    assert sum(s.weight for s in run.stacks) == 2.0
