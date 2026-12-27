"""PHP XHProf JSON profiles: sniffing, edge aggregation, PHP placement, ordering without share."""

from __future__ import annotations

import json

import pytest

from repowise.core.evidence import parse_evidence
from repowise.core.evidence.format_v1 import EvidenceFormatError
from repowise.core.evidence.profile_convert import convert_profile
from repowise.core.evidence.profile_formats import detect_profile_format, profile_formats
from repowise.core.evidence.profile_formats.xhprof import MAX_BYTES, sniff
from repowise.core.frame_resolver import place_php_frames
from repowise.core.workspace.repo_index import IndexedSymbol

ROOT = "/work/repo"


def _sym(
    path: str,
    qualified: str,
    span: tuple[int, int],
    kind: str = "method",
    name: str | None = None,
) -> IndexedSymbol:
    leaf = name or qualified.rsplit(".", 1)[-1]
    return IndexedSymbol(
        symbol_id=f"{path}::{qualified}",
        name=leaf,
        qualified_name=qualified,
        kind=kind,
        signature="",
        file_path=path,
        start_line=span[0],
        end_line=span[1],
        visibility="public",
    )


SYMBOLS = {
    "src/App/Cart.php": [
        _sym("src/App/Cart.php", "src.App.Cart.Cart", (1, 40), kind="class", name="Cart"),
        _sym("src/App/Cart.php", "src.App.Cart.Cart.checkout", (5, 18)),
        _sym("src/App/Cart.php", "src.App.Cart.Cart.total", (20, 30)),
    ],
    "src/helpers.php": [
        _sym("src/helpers.php", "src.helpers.format_price", (3, 9), kind="function"),
    ],
    "src/DupA/Widget.php": [
        _sym("src/DupA/Widget.php", "App.Widget.Widget", (1, 20), kind="class", name="Widget"),
        _sym("src/DupA/Widget.php", "App.Widget.Widget.render", (4, 10)),
    ],
    "src/DupB/Widget.php": [
        _sym("src/DupB/Widget.php", "App.Widget.Widget", (1, 20), kind="class", name="Widget"),
        _sym("src/DupB/Widget.php", "App.Widget.Widget.render", (4, 10)),
    ],
}

SAMPLE_XHPROF = {
    "main()": {"ct": 1, "wt": 2000, "cpu": 1600, "mu": 1024, "pmu": 2048},
    "main()==>App\\Cart::checkout": {"ct": 1, "wt": 1500, "cpu": 1200},
    "App\\Cart::checkout==>App\\Cart::total": {"ct": 5, "wt": 400, "cpu": 350},
    "App\\Cart::total==>format_price": {"ct": 5, "wt": 120, "cpu": 100},
    "App\\Cart::total==>array_sum": {"ct": 5, "wt": 50, "cpu": 40},
}


def test_xhprof_is_sniffed_without_breaking_other_json_formats() -> None:
    data = json.dumps(SAMPLE_XHPROF).encode()
    assert sniff(data) is True
    assert detect_profile_format(data) == "xhprof"

    # BOM and whitespace allowed
    assert detect_profile_format(b"\xef\xbb\xbf  " + data) == "xhprof"

    # Truncated > 4KB XHProf JSON still sniffs
    big = {"main()": {"ct": 1, "wt": 5000, "cpu": 4000}}
    for i in range(120):
        big[f"main()==>App\\Svc::step{i}"] = {"ct": i + 1, "wt": 10, "cpu": 8}
    big_bytes = json.dumps(big).encode()
    assert len(big_bytes) > 4096
    assert detect_profile_format(big_bytes[:4096]) == "xhprof"

    # Other JSON formats must not be claimed by xhprof
    others = [
        (b'{"$schema": "https://speedscope.app/file-format-schema.json", "profiles": []}', "speedscope"),
        (b'{"machine_info": {}, "benchmarks": []}', "pytest-benchmark"),
        (b'{"format": "repowise-evidence-v1", "kind": "profile"}', None),
        (b"{}", None),
        (b"main (/r/a.py:3);f (/r/a.py:9) 12\n", "collapsed"),
    ]
    for payload, expected in others:
        assert sniff(payload) is False
        assert detect_profile_format(payload) == expected


def test_xhprof_aggregates_edges_and_keeps_ordering_only() -> None:
    run = profile_formats.get("xhprof").read(json.dumps(SAMPLE_XHPROF).encode())
    assert (run.unit, run.value_kind, run.tool_name, run.ordering_only) == (
        "us",
        "wall",
        "xhprof",
        True,
    )
    by_fn = {f.function: f for f in run.frames}
    assert by_fn["main()"].calls == 1
    assert by_fn["App\\Cart::checkout"].calls == 1
    assert by_fn["App\\Cart::total"].calls == 5
    assert by_fn["format_price"].calls == 5
    assert by_fn["array_sum"].calls == 5
    assert all(s.samples is None for s in run.stacks)

    # CPU-only profile uses value_kind="cpu"
    cpu_only = {
        "main()": {"ct": 1, "cpu": 300},
        "main()==>format_price": {"ct": 2, "cpu": 100},
    }
    cpu_run = profile_formats.get("xhprof").read(json.dumps(cpu_only).encode())
    assert cpu_run.value_kind == "cpu"


def test_xhprof_places_unique_php_symbols_and_skips_ambiguous_or_missing() -> None:
    data = {
        **SAMPLE_XHPROF,
        "main()==>App\\Widget::render": {"ct": 2, "wt": 80, "cpu": 60},
        "main()==>Unknown\\Cls::run": {"ct": 1, "wt": 10, "cpu": 5},
    }
    run = profile_formats.get("xhprof").read(json.dumps(data).encode())
    placed = place_php_frames(run.frames, root=ROOT, symbols_by_file=SYMBOLS)
    placed_run = type(run)(
        frames=placed,
        stacks=run.stacks,
        unit=run.unit,
        value_kind=run.value_kind,
        tool_name=run.tool_name,
        ordering_only=run.ordering_only,
    )
    conv = convert_profile(placed_run, root=ROOT, symbols_by_file=SYMBOLS)
    entries = {e["function"]: e for e in conv.document["symbols"]}

    # Unambiguous matches land with exact call counts and no share fields
    assert conv.total is None
    assert conv.explained is None
    assert "total" not in conv.document
    assert "explained" not in conv.document
    assert entries["src.App.Cart.Cart.checkout"]["calls"] == 1
    assert entries["src.App.Cart.Cart.total"]["calls"] == 5
    assert entries["src.helpers.format_price"]["calls"] == 5

    # Inclusive/self ordering matches XHProf edge math
    assert entries["src.App.Cart.Cart.checkout"]["total"] == pytest.approx(1500.0)
    assert entries["src.App.Cart.Cart.total"]["total"] == pytest.approx(400.0)
    assert entries["src.helpers.format_price"]["total"] == pytest.approx(120.0)
    assert entries["src.App.Cart.Cart.checkout"]["total"] > entries["src.App.Cart.Cart.total"]["total"]

    # Ambiguous (App\Widget::render), missing (Unknown\Cls::run), main(), array_sum are skipped
    assert "App.Widget.Widget.render" not in entries
    assert conv.document["skipped"]["outside_repo"] == 4

    # Output passes v1 parser
    doc = parse_evidence(json.dumps(conv.document))
    assert doc.total is None
    assert doc.explained is None


def test_xhprof_handles_recursion_and_rejects_invalid_input() -> None:
    rec = {
        "main()": {"ct": 1, "wt": 100, "cpu": 80},
        "main()==>format_price": {"ct": 1, "wt": 80, "cpu": 60},
        "format_price==>format_price@1": {"ct": 2, "wt": 40, "cpu": 30},
    }
    run = profile_formats.get("xhprof").read(json.dumps(rec).encode())
    assert len(run.stacks) >= 1

    read = profile_formats.get("xhprof").read
    for bad in (b"not json", b"[]", b'{"foo": {"ct": 1, "wt": 2}}', b'{"main()": {"ct": "x"}}'):
        with pytest.raises(EvidenceFormatError) as exc_info:
            read(bad)
        assert exc_info.value.hint

    with pytest.raises(EvidenceFormatError, match="over the cap"):
        read(b"0" * (MAX_BYTES + 1))
