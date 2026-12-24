"""XHProf profiles: sniffing, edges as stacks, ordering without a share, PHP placement by name.

The fixture is the shape ``tideways_xhprof_disable()`` returns, written as
``json_encode(...)`` (and, in one test, as PHP ``serialize(...)``): a map of
``"parent==>child"`` edges to ``ct``/``wt``/``cpu`` counters, ``wt`` in
microseconds, plus the ``main()`` root entry.
"""

from __future__ import annotations

import json

import pytest

from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from repowise.core.evidence.profile_formats.xhprof import sniff
from repowise.core.frame_resolver import (
    ProfileFrame,
    parse_php_frame,
    place_php_frames,
    resolve_frames,
)
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "/work/repo"

PROFILE = {
    "main()": {"ct": 1, "wt": 1000, "cpu": 900, "mu": 100, "pmu": 200},
    "main()==>App\\Shop\\Cart::total": {"ct": 2, "wt": 700, "cpu": 600},
    "App\\Shop\\Cart::total==>App\\Shop\\Cart::helper": {"ct": 2, "wt": 300, "cpu": 250},
    "App\\Shop\\Cart::total==>strlen": {"ct": 4, "wt": 100, "cpu": 90},
    "main()==>render_cart": {"ct": 1, "wt": 200, "cpu": 180},
}
DATA = json.dumps(PROFILE).encode()

SERIALIZED = (
    b'a:3:{s:6:"main()";a:3:{s:2:"ct";i:1;s:2:"wt";i:500;s:3:"cpu";i:450;}'
    b's:29:"main()==>App\\Shop\\Cart::total";a:2:{s:2:"ct";i:2;s:2:"wt";i:400;}'
    b's:29:"App\\Shop\\Cart::total==>strlen";a:2:{s:2:"ct";i:4;s:2:"wt";i:100;}}'
)


def _sym(name: str, kind: str, span: tuple[int, int], path: str, parent: str = "") -> IndexedSymbol:
    qualified = f"{path.rsplit('.', 1)[0].replace('/', '.')}.{parent + '.' if parent else ''}{name}"
    return IndexedSymbol(
        symbol_id=f"{path}::{parent + '::' if parent else ''}{name}",
        name=name,
        qualified_name=qualified,
        kind=kind,
        signature="",
        file_path=path,
        start_line=span[0],
        end_line=span[1],
        visibility="public",
        language="php",
    )


CART_PHP = ["<?php\n", "namespace App\\Shop;\n", "class Cart {\n", "}\n"]
RENDER_PHP = ["<?php\n", "function render_cart(): void {}\n"]
SYMBOLS = {
    "src/Cart.php": [
        _sym("Cart", "class", (3, 9), "src/Cart.php"),
        _sym("total", "method", (4, 6), "src/Cart.php", "Cart"),
        _sym("helper", "method", (7, 8), "src/Cart.php", "Cart"),
    ],
    "src/render.php": [_sym("render_cart", "function", (2, 2), "src/render.php")],
}
SOURCES = {"src/Cart.php": CART_PHP, "src/render.php": RENDER_PHP}


def test_xhprof_json_and_serialized_are_detected() -> None:
    assert detect_profile_format(DATA) == "xhprof"
    assert detect_profile_format(DATA[:4096]) == "xhprof"
    assert detect_profile_format(SERIALIZED) == "xhprof"
    assert sniff(DATA) is True
    assert sniff(SERIALIZED) is True
    # Other JSON formats and plain text are not claimed.
    assert sniff(b'{"$schema": "https://speedscope.app/file-format-schema.json"}') is False
    assert sniff(b'{"machine_info": {}, "benchmarks": []}') is False
    assert sniff(b"main (/r/a.py:3);f (/r/a.py:9) 12\n") is False
    assert sniff(b"") is False


def test_edges_become_stacks_with_exact_calls_and_ordering_only() -> None:
    run = profile_formats.get("xhprof").read(DATA)
    assert (run.unit, run.value_kind, run.tool_name, run.ordering_only) == (
        "us",
        "wall",
        "XHProf",
        True,
    )
    frames = {f.function: f for f in run.frames}
    assert set(frames) == {
        "main()",
        "App\\Shop\\Cart::total",
        "App\\Shop\\Cart::helper",
        "strlen",
        "render_cart",
    }
    assert all(f.language == "php" and f.path == "" and f.line == 0 for f in run.frames)
    assert frames["App\\Shop\\Cart::total"].calls == 2
    assert frames["strlen"].calls == 4
    assert frames["main()"].calls == 1
    assert all(s.samples is None for s in run.stacks)
    # Self time per leaf: total 700-300-100, helper 300, strlen 100,
    # render_cart 200, main() 1000-700-200.
    leaf = {}
    for stack in run.stacks:
        name = run.frames[stack.frames[-1]].function
        leaf[name] = leaf.get(name, 0.0) + stack.weight
    assert leaf == {
        "main()": 100.0,
        "App\\Shop\\Cart::total": 300.0,
        "App\\Shop\\Cart::helper": 300.0,
        "strlen": 100.0,
        "render_cart": 200.0,
    }
    # The helper stack runs through its caller chain.
    helper = next(s for s in run.stacks if run.frames[s.frames[-1]].function.endswith("::helper"))
    assert [run.frames[i].function for i in helper.frames] == [
        "main()",
        "App\\Shop\\Cart::total",
        "App\\Shop\\Cart::helper",
    ]


def test_serialized_profile_reads_the_same_edges() -> None:
    run = profile_formats.get("xhprof").read(SERIALIZED)
    frames = {f.function: f for f in run.frames}
    assert frames["App\\Shop\\Cart::total"].calls == 2
    assert frames["strlen"].calls == 4


def test_frames_place_on_the_one_indexed_class_and_join_by_name() -> None:
    run = profile_formats.get("xhprof").read(DATA)
    placed = place_php_frames(
        run.frames, root=ROOT, symbols_by_file=SYMBOLS, read_lines=SOURCES.get
    )
    by_name = {f.function: f for f in placed}
    assert by_name["App\\Shop\\Cart::total"].path == f"{ROOT}/src/Cart.php"
    assert by_name["render_cart"].path == f"{ROOT}/src/render.php"
    # No indexed class or function spells these: they stay unplaced.
    assert by_name["strlen"].path == ""
    assert by_name["main()"].path == ""

    from dataclasses import replace

    conv = convert_profile(replace(run, frames=placed), root=ROOT, symbols_by_file=SYMBOLS)
    entries = {e["function"]: e for e in conv.document["symbols"]}
    assert entries["src.Cart.Cart.total"]["calls"] == 2
    assert entries["src.Cart.Cart.helper"]["calls"] == 2
    assert "src.render.render_cart" in entries
    # Ordering only: no share of the run is claimed.
    assert conv.total is None
    assert conv.explained is None
    assert "total" not in conv.document


def test_a_class_two_files_declare_is_not_placed() -> None:
    symbols = {
        **SYMBOLS,
        "lib/Cart.php": [
            _sym("Cart", "class", (3, 9), "lib/Cart.php"),
            _sym("total", "method", (4, 6), "lib/Cart.php", "Cart"),
        ],
    }
    sources = {**SOURCES, "lib/Cart.php": CART_PHP}
    frame = ProfileFrame(
        path="", line=0, language="php", function="App\\Shop\\Cart::total", calls=1
    )
    (placed,) = place_php_frames(
        (frame,), root=ROOT, symbols_by_file=symbols, read_lines=sources.get
    )
    assert placed.path == ""


def test_global_class_and_namespaced_function_frames_place() -> None:
    symbols = {
        "src/Cart.php": [
            _sym("Cart", "class", (2, 4), "src/Cart.php"),
            _sym("total", "method", (3, 3), "src/Cart.php", "Cart"),
        ],
        "src/render.php": [_sym("render_cart", "function", (3, 3), "src/render.php")],
    }
    sources = {
        "src/Cart.php": ["<?php\n", "class Cart {\n", "}\n"],
        "src/render.php": ["<?php\n", "namespace App;\n", "function render_cart(): void {}\n"],
    }
    frames = tuple(
        ProfileFrame(path="", line=0, language="php", function=name, calls=1)
        for name in ("Cart::total", "App\\render_cart")
    )
    placed = place_php_frames(
        frames, root=ROOT, symbols_by_file=symbols, read_lines=sources.get
    )
    assert [f.path for f in placed] == [f"{ROOT}/src/Cart.php", f"{ROOT}/src/render.php"]


def test_parse_php_frame_shapes() -> None:
    name = parse_php_frame("App\\Shop\\Cart::total")
    assert name is not None
    assert (name.namespace, name.class_name, name.method) == ("App\\Shop", "Cart", "total")
    name = parse_php_frame("\\App\\render_cart")
    assert name is not None
    assert (name.namespace, name.class_name, name.method) == ("App", None, "render_cart")
    assert parse_php_frame("main()") is None
    assert parse_php_frame("{closure:/work/repo/src/Cart.php:4-6}") is None
    assert parse_php_frame("App\\Shop\\Cart::{closure}") is None


def test_php_join_needs_the_one_method_of_the_class() -> None:
    def resolve(function: str, line: int = 0) -> object:
        frame = ProfileFrame(
            path=f"{ROOT}/src/Cart.php", line=line, language="php", function=function
        )
        out = resolve_frames((frame,), root=ROOT, symbols_by_file=SYMBOLS)
        return out.reasons[0] or out.resolved[0].symbol.name

    assert resolve("App\\Shop\\Cart::total") == "total"
    # PHP names are case-insensitive; the index spells the declared case.
    assert resolve("app\\shop\\cart::TOTAL") == "total"
    # A method the class does not declare (inherited, or a trait's) never joins.
    assert resolve("App\\Shop\\Cart::missing") == "no_span"
    # With a line (an Excimer speedscope frame), the line must lie in the method.
    assert resolve("App\\Shop\\Cart::total", line=5) == "total"
    assert resolve("App\\Shop\\Cart::total", line=7) == "second_signal_mismatch"


def test_corrupt_and_non_xhprof_files_are_refused_with_remedy() -> None:
    read = profile_formats.get("xhprof").read
    for data in (b"not a profile", b'{"main()": {"ct": "x"}}', b'a:1:{s:6:"main()";}'):
        with pytest.raises(EvidenceFormatError) as exc_info:
            read(data)
        assert exc_info.value.hint
