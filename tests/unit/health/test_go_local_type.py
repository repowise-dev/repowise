"""Go: a function-local ``type`` declaration cannot be split from its uses (#7776).

A ``type_declaration`` (``type cell struct { ... }`` or ``type cell = ...``)
defines a type name in the enclosing block, and later references are
``type_identifier`` nodes. Neither was recorded, so Extract Method could lift
the declaration into a helper while later code still referred to the type, or
lift a later span that referenced a type declared above it.
"""

from __future__ import annotations

import textwrap

import pytest

from repowise.core.analysis.health.complexity.languages import get_language_map
from repowise.core.analysis.health.dataflow import analyze_file, find_extractions


def _f(src: str, name: str = "f"):
    try:
        from repowise.core.ingestion.parser import _get_language
    except ImportError:
        pytest.skip("tree-sitter language pack missing for go")
    if _get_language("go") is None:
        pytest.skip("tree-sitter language pack missing for go")
    functions = analyze_file(
        "m.go",
        "go",
        ("package m\n" + textwrap.dedent(src).lstrip("\n")).encode(),
        flagged_only=False,
    ).functions
    return next(fn for fn in functions if fn.name == name)


def _extractions(fn):
    return find_extractions(fn, get_language_map("go"))


_ESCAPING_TYPE = """
func f(limit int, maxCol int) int {
    total := 0
    for i := 0; i < limit; i++ {
        if i > maxCol {
            total += i
        }
    }
    type cell struct {
        index int
        color bool
    }
    var cols []cell
    for i := 0; i < limit; i++ {
        if i > maxCol {
            cols = append(cols, cell{i, true})
        } else {
            cols = append(cols, cell{i, false})
        }
    }
    curr := cell{0, false}
    if curr.color {
        total++
    }
    return total + len(cols)
}
"""

_SELF_CONTAINED_TYPE = """
func f(limit int, maxCol int) int {
    total := 0
    type cell struct {
        index int
        color bool
    }
    var cols []cell
    for i := 0; i < limit; i++ {
        if i > maxCol {
            cols = append(cols, cell{i, true})
        } else {
            cols = append(cols, cell{i, false})
        }
    }
    for _, c := range cols {
        if c.color {
            total += c.index
        }
    }
    println(total)
    println(limit)
    println(maxCol)
    return total
}
"""

_TYPE_ALIAS_AND_GROUPED = """
func f(limit int, maxCol int) int {
    total := 0
    type (
        num = int
        cell struct {
            index num
            color bool
        }
    )
    var cols []cell
    for i := 0; i < limit; i++ {
        if i > maxCol {
            cols = append(cols, cell{i, true})
        } else {
            cols = append(cols, cell{i, false})
        }
    }
    curr := cell{0, false}
    if curr.color {
        total++
    }
    return total + len(cols)
}
"""


def test_local_type_declaration_used_after_span_is_rejected():
    fn = _f(_ESCAPING_TYPE)
    type_line = next(d.line for d in fn.def_use.definitions if d.var == "cell")
    last_use = max(
        u.line
        for b in fn.def_use.blocks.values()
        for u in b.uses
        if not u.echo and u.name == "cell"
    )
    for x in _extractions(fn):
        assert not (x.start_line <= type_line <= x.end_line < last_use), x
        assert not (type_line < x.start_line <= last_use and x.start_line <= last_use), x


def test_local_type_alias_and_grouped_declaration_used_after_span_is_rejected():
    fn = _f(_TYPE_ALIAS_AND_GROUPED)
    declared = {d.var for d in fn.def_use.definitions if d.imports}
    assert {"num", "cell"} <= declared
    type_line = next(d.line for d in fn.def_use.definitions if d.var == "cell")
    last_use = max(
        u.line
        for b in fn.def_use.blocks.values()
        for u in b.uses
        if not u.echo and u.name == "cell"
    )
    for x in _extractions(fn):
        assert not (x.start_line <= type_line <= x.end_line < last_use), x
        assert "cell" not in x.params and "cell" not in x.returns, x
        assert "num" not in x.params and "num" not in x.returns, x


def test_self_contained_span_with_local_type_is_kept():
    fn = _f(_SELF_CONTAINED_TYPE)
    type_line = next(d.line for d in fn.def_use.definitions if d.var == "cell")
    last_use = max(
        u.line
        for b in fn.def_use.blocks.values()
        for u in b.uses
        if not u.echo and u.name == "cell"
    )
    holding = [x for x in _extractions(fn) if x.start_line <= type_line and last_use <= x.end_line]
    assert holding, _extractions(fn)
    assert all("cell" not in x.params and "cell" not in x.returns for x in holding)


@pytest.mark.parametrize(
    "decl",
    ["type row struct { data [width + 1]byte }", "var row [2][width + 1]byte"],
)
def test_array_length_keeps_local_constant_with_its_use(decl):
    src = _SELF_CONTAINED_TYPE.replace(
        "    type cell struct {", f"    const width = 3\n    {decl}\n    type cell struct {{"
    )
    if decl.startswith("var"):
        src = src.replace("    var cols", "    _ = row\n    var cols")
    fn = _f(src)
    uses = {u.line for b in fn.def_use.blocks.values() for u in b.uses if u.name == "width"}
    assert uses == {5}
    spans = _extractions(fn)
    assert any(x.start_line <= 4 and x.end_line >= 5 for x in spans)
    for x in spans:
        assert (x.start_line <= 4 <= x.end_line) == (x.start_line <= 5 <= x.end_line)
        assert "width" not in x.params and "width" not in x.returns


def test_qualified_type_and_func_type_param_names_are_not_reads():
    fn = _f(
        """
        func f() int {
            Client := 1
            n := 2
            var c http.Client
            var cb func(n int) int
            type wrap struct {
                fn func(n int) http.Client
            }
            _ = c
            _ = cb
            _ = wrap{}
            return Client + n
        }
        """
    )
    uses = {(u.name, u.line) for b in fn.def_use.blocks.values() for u in b.uses if not u.echo}
    assert ("Client", 5) not in uses
    assert ("n", 6) not in uses
    assert ("n", 8) not in uses
    assert ("Client", 8) not in uses
