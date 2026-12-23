"""C and C++ calls answered through includes, and the macro shapes the grammar cannot read."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.open_calls import recorded


def _graph(repo: Path, files: dict[str, str]):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, newline="\n")
    parser, builder = ASTParser(), GraphBuilder(repo_path=repo)
    for info in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    return builder.build()


def _callees(graph, caller: str) -> set[str]:
    return {
        callee
        for _, callee, data in graph.out_edges(caller, data=True)
        if data.get("edge_type") == "calls"
    }


def _open(graph, path: str) -> dict[str, tuple[str, ...]]:
    return {row.name: row.candidates for row in recorded(path, graph.nodes[path]) or ()}


_CHAIN = {
    "base.h": "void die(const char *m);\n",
    "app.h": '#include "base.h"\nint app(void);\n',
    "run.c": '#include "app.h"\nint run(void) { die("x"); return 0; }\n',
}


def test_a_prototype_two_includes_away_leads_to_its_body(tmp_path: Path) -> None:
    files = _CHAIN | {
        "base.c": '#include "base.h"\nvoid die(const char *m) { (void)m; }\n',
        # Another program's own, which run.c cannot see.
        "tool/tool.c": "static void die(const char *m) { (void)m; }\nint main(void) { die(0); return 0; }\n",
    }
    graph = _graph(tmp_path, files)
    assert _callees(graph, "run.c::run") == {"base.c::die"}
    assert _callees(graph, "tool/tool.c::main") == {"tool/tool.c::die"}


def test_two_bodies_of_one_prototype_stay_undecided(tmp_path: Path) -> None:
    body = '#include "base.h"\nvoid die(const char *m) { (void)m; }\n'
    graph = _graph(tmp_path, _CHAIN | {"one.c": body, "two.c": body})
    assert _callees(graph, "run.c::run") == set()
    assert _open(graph, "run.c")["die"] == ("one.c::die", "two.c::die")


def test_two_functions_the_includes_reach_stay_undecided(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "a.h": "static inline int size(int n) { return n; }\n",
            "b.h": "static inline int size(long n) { return 1; }\n",
            "all.h": '#include "a.h"\n#include "b.h"\nint all(void);\n',
            "run.c": '#include "all.h"\nint run(void) { return size(2); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == set()
    assert _open(graph, "run.c")["size"] == ("a.h::size", "b.h::size")


def test_an_object_macro_in_reach_is_a_rival_of_the_function(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "sds.h": "static inline void sdsfree(void *s) { (void)s; }\n",
            "compat.h": "#define sdsfree hi_sdsfree\nvoid hi_sdsfree(void *s);\n",
            "all.h": '#include "sds.h"\n#include "compat.h"\nint all(void);\n',
            "run.c": '#include "all.h"\nvoid run(void *p) { sdsfree(p); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == set()


def test_a_struct_beside_a_prototype_of_its_name_does_not_hide_the_body(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "cfg.h": "struct cfg { int a; };\nstruct cfg *cfg(void);\n",
            "cfg.c": '#include "cfg.h"\nstruct cfg *cfg(void) { return 0; }\n',
            "run.c": '#include "cfg.h"\nvoid run(void) { cfg(); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == {"cfg.c::cfg"}


def test_a_macro_that_calls_its_own_name_leads_to_the_function(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "util.h": "int error(const char *m, ...);\n#define error(...) (error(__VA_ARGS__), -1)\n",
            "util.c": '#include "util.h"\n#undef error\nint error(const char *m, ...) { return 0; }\n',
            "run.c": '#include "util.h"\nint run(void) { return error("x"); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == {"util.c::error"}


_ASSERT = "#ifndef MY_H\n#define MY_H\n{}#endif\n"


@pytest.mark.parametrize(
    ("header", "bound", "candidates"),
    [
        ("#define assert(e) ((void)(e))\n", True, None),
        ("#ifndef assert\n#define assert(e) ((void)(e))\n#endif\n", True, None),
        # Only some builds have it: the library's is as likely.
        ("#ifdef CHECK\n#define assert(e) ((void)(e))\n#endif\n", False, ("my.h::assert",)),
        ("int other(void);\n", False, None),
    ],
)
def test_a_library_name_binds_only_what_the_includes_define(
    tmp_path: Path, header: str, bound: bool, candidates: tuple[str, ...] | None
) -> None:
    graph = _graph(
        tmp_path,
        {
            "my.h": _ASSERT.format(header),
            # Never included: no evidence for a call to the library's.
            "far/other.c": "void free(void *p) { (void)p; }\n",
            "run.c": '#include "my.h"\nvoid run(void *p) { assert(p); free(p); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == ({"my.h::assert"} if bound else set())
    rows = _open(graph, "run.c")
    assert rows.get("assert") == candidates
    assert "free" not in rows


def test_a_system_header_is_not_the_repositorys_file_of_that_name(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "lib/internal/assert.h": "#define assert(e) ((void)(e))\n",
            "run.c": "#include <assert.h>\nvoid run(void *p) { assert(p); }\n",
        },
    )
    assert not graph.has_edge("run.c", "lib/internal/assert.h")
    assert _callees(graph, "run.c::run") == set()


def test_attribute_macros_with_arguments_and_line_breaks_keep_the_function(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "text.h": (
                "static inline LIKE(1) const char *tr(const char *m)\n{\n\treturn m;\n}\n"
                "static inline LIKE(1) LIKE(2)\nconst char *trn(const char *m, int n)\n{\n\treturn m;\n}\n"
            ),
            "run.c": '#include "text.h"\nvoid run(void) { tr("a"); trn("b", 2); }\n',
        },
    )
    assert _callees(graph, "run.c::run") == {"text.h::tr", "text.h::trn"}


def _calls(name: str, language: str, text: str) -> list[tuple[str | None, str]]:
    from tests.unit.ingestion.parser._helpers import _make_file_info

    parsed = ASTParser().parse_file(_make_file_info(name, language), text.encode())
    return [(call.scope_name, call.target_name) for call in parsed.calls]


def test_template_calls_are_sites_and_comparisons_are_not() -> None:
    text = (
        "void f(O o) { g<int>(1); ns::h<T>(2); o.m<int>(3);\n"
        "  bool b = a < c > (d); if (a < c && e > (d)) k(); }\n"
    )
    assert _calls("a.cpp", "cpp", text) == [
        (None, "g"), ("ns", "h"), (None, "m"), (None, "k"),
    ]  # fmt: skip


@pytest.mark.parametrize(("name", "language"), [("a.c", "c"), ("a.cpp", "cpp")])
def test_a_loop_macro_with_a_block_is_a_call(name: str, language: str) -> None:
    text = "void f(L *l) {\n  for_each(l, p) {\n    g(p);\n  }\n}\n"
    assert _calls(name, language, text) == [(None, "for_each"), (None, "g")]


def test_a_c_construct_split_by_an_if_keeps_the_functions_after_it(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "num.c": (
                "int h(int a);\n"
                "int num(int a) {\n  int v = h(\n#ifdef BIG\n    a +\n#endif\n    1);\n  return v;\n}\n"
                "int h(int a) { return a; }\n"
            )
        },
    )
    assert _callees(graph, "num.c::num") == {"num.c::h"}


def test_a_template_construction_names_the_class(tmp_path: Path) -> None:
    """A specialization may declare other constructors than the ones the template shows."""
    graph = _graph(
        tmp_path,
        {
            "buf.h": "template <class T> class Buf {\n public:\n  Buf(T a);\n  Buf(T a, int n);\n};\n",
            "run.cpp": '#include "buf.h"\nvoid run() { auto b = Buf<char>(1, 2); }\n',
        },
    )
    assert _callees(graph, "run.cpp::run") == {"buf.h::Buf"}


def test_an_angle_include_is_not_the_including_file_itself(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "adapters/ae.h": "#include <ae.h>\nstatic void attach(int f) { aeCreate(f); }\n",
            "src/ae.h": "void aeCreate(int f);\n",
            "src/ae.c": '#include "ae.h"\nvoid aeCreate(int f) { (void)f; }\n',
        },
    )
    assert _callees(graph, "adapters/ae.h::attach") == {"src/ae.c::aeCreate"}


def test_a_function_that_cannot_take_the_arguments_is_not_the_answer(tmp_path: Path) -> None:
    """``compare(a, b)`` finds the friend by its arguments' class."""
    graph = _graph(
        tmp_path,
        {
            "base.h": "inline int compare(const char *a, const char *b, int n) { return n; }\n",
            "big.h": (
                '#include "base.h"\nclass Big {\n'
                "  friend int compare(const Big &a, const Big &b) { return 0; }\n};\n"
            ),
            "run.cpp": '#include "big.h"\nint run(Big &a, Big &b) { return compare(a, b); }\n',
        },
    )
    assert "base.h::compare" not in _callees(graph, "run.cpp::run")
