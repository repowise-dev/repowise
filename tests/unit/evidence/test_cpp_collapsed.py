"""C and C++ frames that name no file (collapsed stacks) placed on their definition by name."""

from __future__ import annotations

import pytest

from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.evidence.profile_formats.model import frame_language
from repowise.core.frame_resolver import place_cpp_frames, resolve_frames
from repowise.core.ingestion.parser import ASTParser
from repowise.core.workspace.repo_index import IndexedSymbol
from tests.unit.ingestion.parser._helpers import _make_file_info

ROOT = "C:/work/engine"
SOURCES = {
    "src/tree.h": b"""namespace eng {
class Tree {
public:
    void FindPairs(int n) const;
    int Size() const { return mSize; }
    void Insert(int v);
    void Insert(float v);
private:
    int mSize = 0;
};
class Grid {
public:
    void FindPairs(int n) const;
};
template <class T> void SortItems(T *a, int n) { for (int i = 0; i < n; ++i) a[i] = a[i]; }
}
""",
    "src/tree.cpp": b"""#include "tree.h"
namespace eng {
void Tree::FindPairs(int n) const
{
    auto visit = [&](int i) { return i + n; };
    for (int i = 0; i < n; ++i)
        visit(i);
}
void Tree::Insert(int v) { mSize += v; }
void Tree::Insert(float v) { mSize += int(v); }
void Grid::FindPairs(int n) const { (void)n; }
static int sHelper(int x) { return x * 2; }
}
""",
    "src/other.cpp": b"""namespace eng {
static int sTwice(int x) { return x; }
}
namespace eng2 {
static int sTwice(int x) { return x + 1; }
}
""",
}


def _symbols() -> dict[str, list[IndexedSymbol]]:
    out: dict[str, list[IndexedSymbol]] = {}
    for rel, src in SOURCES.items():
        parsed = ASTParser().parse_file(_make_file_info(rel, "cpp"), src)
        out[rel] = [
            IndexedSymbol(
                symbol_id=s.id,
                name=s.name,
                qualified_name=s.qualified_name,
                kind=s.kind,
                signature="",
                file_path=rel,
                start_line=s.start_line,
                end_line=s.end_line,
                visibility="public",
            )
            for s in parsed.symbols
        ]
    return out


def _lines(rel: str) -> list[str] | None:
    return SOURCES[rel].decode().splitlines() if rel in SOURCES else None


def _join(*names: str) -> dict[str, tuple[str, str, bool] | str]:
    """Per frame name: (file, symbol name, folded), or why it did not join."""
    symbols = _symbols()
    frames = [
        f
        for f in profile_formats.get("collapsed")
        .read(("".join(f"{n} 1\n" for n in names)).encode())
        .frames
    ]
    placed = place_cpp_frames(frames, root=ROOT, symbols_by_file=symbols, read_lines=_lines)
    res = resolve_frames(placed, root=ROOT, symbols_by_file=symbols, read_lines=_lines)
    hits = {r.index: r for r in res.resolved}
    out: dict[str, tuple[str, str, bool] | str] = {}
    for i, frame in enumerate(frames):
        hit = hits.get(i)
        out[frame.function] = (
            (hit.path, hit.symbol.name, hit.folded) if hit and hit.symbol else res.reasons[i] or ""
        )
    return out


def test_a_scoped_name_without_a_file_reads_as_cpp() -> None:
    assert frame_language("", "eng::Tree::FindPairs") == "cpp"
    assert frame_language("", "Engine.exe!eng::Tree::FindPairs(int)") == "cpp"
    assert frame_language("", "writev") == "unknown"


@pytest.mark.parametrize(
    "name",
    [
        "eng::Tree::FindPairs",  # perf script | stackcollapse-perf
        "eng::Tree::FindPairs(int) const",
        "Engine.exe!eng::Tree::FindPairs",  # VTune or Visual Studio CSV through FlameGraph
    ],
)
def test_a_method_goes_to_its_definition_not_its_declaration(name: str) -> None:
    assert _join(name)[name] == ("src/tree.cpp", "FindPairs", False)


def test_one_method_name_in_two_classes_is_told_apart_by_the_class() -> None:
    out = _join("eng::Grid::FindPairs", "eng::Tree::FindPairs")
    assert out["eng::Grid::FindPairs"] == ("src/tree.cpp", "FindPairs", False)
    assert out["eng::Tree::FindPairs"] == ("src/tree.cpp", "FindPairs", False)


def test_an_inline_method_and_a_template_join_their_header_definition() -> None:
    out = _join("eng::Tree::Size", "eng::SortItems<int>", "void eng::SortItems<float>(float*, int)")
    assert out["eng::Tree::Size"] == ("src/tree.h", "Size", False)
    assert out["eng::SortItems<int>"] == ("src/tree.h", "SortItems", False)
    assert out["void eng::SortItems<float>(float*, int)"] == ("src/tree.h", "SortItems", False)


def test_a_free_function_joins_by_name_when_it_has_one_definition() -> None:
    assert _join("eng::sHelper")["eng::sHelper"] == ("src/tree.cpp", "sHelper", False)


def test_a_lambda_folds_into_the_function_it_is_written_in() -> None:
    name = "eng::Tree::FindPairs(int) const::{lambda(int)#1}::operator()(int) const"
    assert _join(name)[name] == ("src/tree.cpp", "FindPairs", True)


@pytest.mark.parametrize(
    "name",
    [
        "eng::Tree::Insert",  # two overloads, and the frame does not say which
        "eng::sTwice",  # one name defined in two namespaces: the index cannot tell them apart
        "eng::Tree::sHelper",  # a class's method the index has no definition for, not the free one
        "eng::Tree::Missing",
        "std::sort<int*>",
    ],
)
def test_a_name_with_no_single_definition_stays_outside(name: str) -> None:
    assert _join(name)[name] == "outside_root"


def test_a_frame_that_carries_its_file_is_left_to_the_line_join() -> None:
    symbols = _symbols()
    run = profile_formats.get("collapsed").read(b"eng::Tree::FindPairs 1\n")
    framed = [
        run.frames[0].__class__(f"{ROOT}/src/tree.cpp", 6, "cpp", function="eng::Tree::FindPairs")
    ]
    assert place_cpp_frames(framed, root=ROOT, symbols_by_file=symbols, read_lines=_lines) == tuple(
        framed
    )
