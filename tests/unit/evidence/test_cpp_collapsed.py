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
struct Opts { int n; };
void Configure(Opts o = {});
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
void sort(int *a, int n) { (void)a; (void)n; }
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


# Two indexed classes' methods in one run: what shows ``eng`` is the repo's namespace.
CONTEXT = ("eng::Tree::FindPairs", "eng::Grid::FindPairs")


def _join(
    *names: str, context: tuple[str, ...] = CONTEXT
) -> dict[str, tuple[str, str, bool] | str]:
    """Per frame name: (file, symbol name, folded), or why it did not join."""
    names = (*context, *names)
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
        "std::sort<int*>",  # a library's function, though the repo defines a ``sort`` too
        "eng::Configure",  # declared with a default ``{}`` argument, never defined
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


def test_a_function_in_the_repos_namespace_joins_and_a_librarys_namesake_does_not() -> None:
    out = _join("eng::sort", "std::sort", "boost::algo::sort")
    assert out["eng::sort"] == ("src/other.cpp", "sort", False)
    assert out["std::sort"] == "outside_root"
    assert out["boost::algo::sort"] == "outside_root"


def test_one_class_in_a_namespace_does_not_make_it_the_repos() -> None:
    out = _join("eng::Tree::FindPairs", "eng::sHelper", context=())
    assert out["eng::Tree::FindPairs"] == "outside_root"
    assert out["eng::sHelper"] == "outside_root"


def test_a_local_class_method_outside_the_named_function_is_not_taken() -> None:
    # ``Visit`` exists only as a global class's method: the frame's ``FindPairs()``
    # scope says it ran inside FindPairs, so the frame folds there instead.
    name = "eng::Tree::FindPairs(int) const::Visitor::Visit(int)"
    symbols = _symbols()
    symbols["src/visit.cpp"] = [
        IndexedSymbol(
            "src/visit.cpp::Visitor",
            "Visitor",
            "src.visit.Visitor",
            "class",
            "",
            "src/visit.cpp",
            1,
            3,
            "",
        ),
        IndexedSymbol(
            "src/visit.cpp::Visitor::Visit",
            "Visit",
            "src.visit.Visitor.Visit",
            "method",
            "",
            "src/visit.cpp",
            2,
            2,
            "",
        ),
    ]
    lines = {
        **{k: v.decode().splitlines() for k, v in SOURCES.items()},
        "src/visit.cpp": ["struct Visitor {", "  void Visit(int) {}", "};"],
    }
    frames = (
        profile_formats.get("collapsed")
        .read("".join(f"{n} 1\n" for n in (*CONTEXT, name)).encode())
        .frames
    )
    placed = place_cpp_frames(frames, root=ROOT, symbols_by_file=symbols, read_lines=lines.get)
    res = resolve_frames(placed, root=ROOT, symbols_by_file=symbols, read_lines=lines.get)
    hit = next(r for r in res.resolved if frames[r.index].function == name)
    assert (hit.path, hit.symbol.name, hit.folded) == ("src/tree.cpp", "FindPairs", True)


def test_a_vendored_copy_makes_a_name_ambiguous_but_is_never_chosen() -> None:
    symbols = _symbols()
    copy = next(s for s in symbols["src/tree.cpp"] if s.name == "sHelper")
    vendored = "third_party/lib/helper.cpp"
    symbols[vendored] = [
        copy.__class__(
            **{**copy.__dict__, "file_path": vendored, "symbol_id": f"{vendored}::sHelper"}
        )
    ]
    lines = {
        **{k: v.decode().splitlines() for k, v in SOURCES.items()},
        vendored: SOURCES["src/tree.cpp"].decode().splitlines(),
    }
    frames = (
        profile_formats.get("collapsed")
        .read("".join(f"{n} 1\n" for n in (*CONTEXT, "eng::sHelper")).encode())
        .frames
    )
    placed = place_cpp_frames(frames, root=ROOT, symbols_by_file=symbols, read_lines=lines.get)
    assert next(f for f in placed if f.function == "eng::sHelper").path == ""


def test_a_frame_with_a_bare_file_name_keeps_it() -> None:
    frames = (
        profile_formats.get("collapsed")
        .read("".join(f"{n} 1\n" for n in (*CONTEXT, "eng::sHelper (tree.cpp:12)")).encode())
        .frames
    )
    placed = place_cpp_frames(frames, root=ROOT, symbols_by_file=_symbols(), read_lines=_lines)
    assert next(f for f in placed if f.function == "eng::sHelper").path == "tree.cpp"


def test_a_dotnet_frame_with_a_global_qualifier_stays_csharp() -> None:
    assert frame_language("", "App.dll!Acme.Worker.Run(global::Acme.Arg)") == "csharp"


def _place(names, extra: dict[str, str]):
    symbols = _symbols()
    lines = {k: v.decode().splitlines() for k, v in SOURCES.items()}
    for rel, src in extra.items():
        parsed = ASTParser().parse_file(_make_file_info(rel, "cpp"), src.encode())
        symbols[rel] = [
            IndexedSymbol(
                s.id, s.name, s.qualified_name, s.kind, "", rel, s.start_line, s.end_line, ""
            )
            for s in parsed.symbols
        ]
        lines[rel] = src.splitlines()
    frames = (
        profile_formats.get("collapsed").read("".join(f"{n} 1\n" for n in names).encode()).frames
    )
    placed = place_cpp_frames(frames, root=ROOT, symbols_by_file=symbols, read_lines=lines.get)
    return {f.function: f.path.removeprefix(ROOT + "/") for f in placed}


def test_global_classes_vouch_for_no_named_namespace() -> None:
    globals_ = "struct Scene { void Load() {} };\nstruct Layers { void Init() {} };\n"
    out = _place(["Scene::Load", "Layers::Init", "std::sort"], {"src/scene.cpp": globals_})
    assert out["Scene::Load"] == "src/scene.cpp"
    assert out["std::sort"] == ""


def test_a_vendored_class_method_is_not_taken_for_a_free_function() -> None:
    foreign = (
        "namespace eng { class Foreign { public: static int sHelper(int x) { return x; } }; }\n"
    )
    out = _place([*CONTEXT, "eng::Foreign::sHelper"], {"third_party/foreign/foreign.h": foreign})
    assert out["eng::Foreign::sHelper"] == ""


def test_a_one_line_class_declaration_is_no_definition() -> None:
    out = _place(
        [*CONTEXT, "eng::Hot::Tick"],
        {"src/hot.h": "namespace eng { struct Hot { void Tick(); }; }\n"},
    )
    assert out["eng::Hot::Tick"] == ""
