"""C and C++ calls answered through includes, and the macro shapes the grammar cannot read."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder, call_resolver
from repowise.core.ingestion.lang_helpers.source_prep import prepare_c_source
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


def test_a_tests_stand_in_leaves_the_shipped_body(tmp_path: Path) -> None:
    body = '#include "base.h"\nvoid die(const char *m) { (void)m; }\n'
    test = body + "void test_die(void) { die(0); }\n"
    graph = _graph(tmp_path, _CHAIN | {"base.c": body, "tests/test_die.c": test})
    assert _callees(graph, "run.c::run") == {"base.c::die"}
    assert _callees(graph, "tests/test_die.c::test_die") == {"tests/test_die.c::die"}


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


@pytest.mark.parametrize(
    "replacement",
    ["std::reset(x)", "keep(x) /* see reset (x) */", 'keep("reset (" #x ")")'],
)
def test_a_macro_that_only_mentions_its_name_is_the_callee(tmp_path: Path, replacement: str) -> None:
    graph = _graph(
        tmp_path,
        {
            "util.h": f"#define reset(x) {replacement}\n",
            "other.cpp": "void reset(int &a) { a = 0; }\n",
            "run.cpp": '#include "util.h"\nvoid run(int a) { reset(a); }\n',
        },
    )
    assert _callees(graph, "run.cpp::run") == {"util.h::reset"}


@pytest.mark.parametrize("between", ["", "int core(void);\n"])
def test_a_stub_for_a_library_another_arm_includes_stays_open(tmp_path: Path, between: str) -> None:
    """The arm a normal build reads includes ``<pthread.h>`` and defines no such macro."""
    threads = (
        "#ifndef NO_THREADS\n#include <pthread.h>\n#define THREADS(x) x\n"
        "#else\n#define THREADS(x) 0\n#define pthread_lock(m)\n#endif\n"
    )
    include = '#include "core.h"\n' if between else '#include "mythreads.h"\n'
    graph = _graph(
        tmp_path,
        {
            "mythreads.h": threads,
            "core.h": '#include "mythreads.h"\n' + between,
            "run.c": include + "void run(void *m) { pthread_lock(m); }\n",
        },
    )
    assert _callees(graph, "run.c::run") == set()
    assert _open(graph, "run.c")["pthread_lock"] == ("mythreads.h::pthread_lock",)


@pytest.mark.parametrize(
    ("source", "callees"),
    [
        ("struct P {\n  void free(void *p) {}\n  void go(void *p) { free(p); }\n};\n", {"run.cpp::P::free"}),
        ("struct B {\n  void free(void *p);\n};\nstruct P : B {\n  void go(void *p) { free(p); }\n};\n", {"run.cpp::B::free"}),
        ("struct P {\n  void go(void *p) { free(p); }\n};\n", {"mem.h::free"}),
    ],
)
def test_a_member_hides_the_repositorys_own_library_name(
    tmp_path: Path, source: str, callees: set[str]
) -> None:
    mem = "inline void free(void *p) { (void)p; }\n"
    graph = _graph(tmp_path, {"mem.h": mem, "run.cpp": '#include "mem.h"\n' + source})
    assert _callees(graph, "run.cpp::P::go") == callees


def test_a_globally_qualified_call_passes_the_member_by(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "disk.h": "int make(int p);\nclass Disk {\n public:\n  bool make(int p);\n};\n",
            "disk.cpp": (
                '#include "disk.h"\nint make(int p) { return p; }\n'
                "bool Disk::make(int p) {\n  return ::make(p) < 0;\n}\n"
            ),
        },
    )
    assert _callees(graph, "disk.cpp::Disk::make") == {"disk.cpp::make"}


@pytest.mark.parametrize(
    ("head", "bound"),
    [
        ("namespace app {", False),
        ("namespace pool {", True),
        ("using namespace pool;\nnamespace app {", True),
        ("using pool::free;\nnamespace app {", True),
    ],
)
def test_a_library_name_answers_only_from_an_open_namespace(
    tmp_path: Path, head: str, bound: bool
) -> None:
    graph = _graph(
        tmp_path,
        {
            "pool.h": "namespace pool { inline void free(void *p) { (void)p; } }\n",
            "run.cpp": f'#include "pool.h"\n{head}\nvoid run(void *p) {{ free(p); }}\n}}\n',
        },
    )
    assert _callees(graph, "run.cpp::run") == ({"pool.h::free"} if bound else set())


def test_a_name_with_many_definitions_is_looked_up_once_per_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []
    real = call_resolver.is_test_code
    monkeypatch.setattr(
        call_resolver, "is_test_code", lambda path, parsed: asked.append(path) or real(path, parsed)
    )
    walked: list[object] = []
    collapse = call_resolver.CallResolver._linked_bodies
    monkeypatch.setattr(
        call_resolver.CallResolver,
        "_linked_bodies",
        lambda self, callee: walked.append(callee) or collapse(self, callee),
    )
    files = {f"d{i}.c": "void init(void) {}\n" for i in range(30)}
    calls = "init();\n" * 50
    files |= {"p.h": "void init(void);\n", "run.c": f'#include "p.h"\nvoid run(void) {{\n{calls}}}\n'}
    graph = _graph(tmp_path, files)
    assert len(_open(graph, "run.c")["init"]) == 30
    assert len(asked) <= len(files)
    assert walked.count("p.h::init") == 1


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


def test_two_bodies_of_a_library_name_stay_undecided(tmp_path: Path) -> None:
    body = '#include "mem.h"\nvoid free(void *p) { (void)p; }\n'
    files = {
        "mem.h": "void free(void *p);\n",
        "a.c": body,
        "run.c": '#include "mem.h"\nvoid run(void *p) { free(p); }\n',
    }
    assert _callees(_graph(tmp_path / "one", files), "run.c::run") == {"a.c::free"}
    graph = _graph(tmp_path / "two", files | {"b.c": body})
    assert _callees(graph, "run.c::run") == set()
    assert _open(graph, "run.c")["free"] == ("a.c::free", "b.c::free")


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


def test_an_include_dir_of_the_build_comes_before_the_system_list(tmp_path: Path) -> None:
    """A C library keeps its own ``string.h``."""
    command = {"directory": str(tmp_path), "file": "src/run.c", "command": "cc -nostdinc -Iinclude -c src/run.c"}
    graph = _graph(
        tmp_path,
        {
            "include/string.h": "int str_len(const char *s);\n",
            "src/string.c": "#include <string.h>\nint str_len(const char *s) { return s != 0; }\n",
            "src/run.c": "#include <string.h>\nint run(void) { return str_len(0); }\n",
            "compile_commands.json": json.dumps([command]),
        },
    )
    assert graph.has_edge("src/run.c", "include/string.h")
    assert _callees(graph, "src/run.c::run") == {"src/string.c::str_len"}


def test_a_bare_include_takes_the_nearest_header_of_that_name(tmp_path: Path) -> None:
    graph = _graph(
        tmp_path,
        {
            "Core/Store.h": "int core(void);\n",
            "apple/kit/sdk/Store.h": "int apple(void);\n",
            "linux/demo/run.c": '#include "Store.h"\nint run(void) { return core(); }\n',
            "apple/kit/run.c": '#include "Store.h"\nint run(void) { return apple(); }\n',
            # A deeper header of the sources comes before an example's.
            "lib/third/gfx/gfx.h": "int gfx(void);\n",
            "examples/gfx/gfx.h": "int gfx(void);\n",
            "linux/draw.c": "#include <gfx.h>\nint draw(void) { return gfx(); }\n",
            "examples/one/one.c": "#include <gfx.h>\nint one(void) { return gfx(); }\n",
        },
    )
    assert graph.has_edge("linux/demo/run.c", "Core/Store.h")
    assert graph.has_edge("apple/kit/run.c", "apple/kit/sdk/Store.h")
    assert graph.has_edge("linux/draw.c", "lib/third/gfx/gfx.h")
    assert graph.has_edge("examples/one/one.c", "examples/gfx/gfx.h")


@pytest.mark.parametrize("name", ["text.h", "text.c"])
def test_attribute_macros_with_arguments_and_line_breaks_keep_the_function(tmp_path: Path, name: str) -> None:
    graph = _graph(
        tmp_path,
        {
            name: (
                "static inline LIKE(1) const char *tr(const char *m)\n{\n\treturn m;\n}\n"
                "static inline LIKE(1) LIKE(2)\nconst char *trn(const char *m, int n)\n{\n\treturn m;\n}\n"
            ),
            "run.c": f'#include "{name}"\nvoid run(void) {{ tr("a"); trn("b", 2); }}\n',
        },
    )
    assert _callees(graph, "run.c::run") == {f"{name}::tr", f"{name}::trn"}


def test_a_function_a_macro_writes_is_not_a_head_macro() -> None:
    text = b'static PATH_FN(one, "a")\nstatic PATH_FN(two, "b")\n\nstatic void f(void)\n{\n}\n'
    assert prepare_c_source(text) == text


def test_head_macros_are_read_in_one_pass_over_padding() -> None:
    """Every way to share the blanks between the macros would be tried, and this never ends."""
    text = b"static " + (b"AB" + b" " * 400) * 4 + b";\n"
    assert prepare_c_source(text) == text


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


def test_a_built_in_type_marks_a_template_call_written_with_a_space() -> None:
    text = (
        "void f(int a, int b, int size_t) { g <int>(a); g <unsigned long>(a); g <wchar_t>(a);\n"
        "  a < b > (c); a < size_t > (c); a < int(b) > (c); a < int{0} > (c); }\n"
    )
    assert _calls("a.cpp", "cpp", text) == [(None, "g")] * 3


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
