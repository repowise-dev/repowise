"""Which program a C++ call belongs to: what its includes hold, what only tests hold, and
the function it is written in."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder

API = "#pragma once\nvoid start();\n"
MAIN = '#include "api.h"\nint main() { start(); }\n'
BODY = '#include "api.h"\nvoid start() {}\n'


def _links(root: Path, files: dict[str, str]) -> set[str]:
    """``caller -> callee`` of each call and named function, from a whole build."""
    for path, text in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    builder, parser = GraphBuilder(root), ASTParser()
    for info in FileTraverser(root).traverse():
        builder.add_file(parser.parse_file(info, Path(info.abs_path).read_bytes()))
    edges = builder.build().edges(data=True)
    return {f"{u} -> {v}" for u, v, d in edges if d.get("edge_type") in ("calls", "references")}


# -- What no include leads to --------------------------------------------------


def test_a_header_that_nothing_includes_beside_the_caller_gives_no_name(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "app.h": "inline void run() { hook(); SET(1); }\n",
        "tests.h": "inline void hook() {}\n#define SET(x) x\n",
        "main.cpp": '#include "app.h"\nint main() { run(); }\n',
    })  # fmt: skip
    assert links == {"main.cpp::main -> app.h::run"}


def test_a_header_counts_on_one_that_a_file_includes_with_it(tmp_path: Path) -> None:
    files = {
        "app.h": "inline void run() { hook(); }\n",
        "hooks.h": "inline void hook() {}\n",
        "main.cpp": '#include "hooks.h"\n#include "app.h"\n',
        # This one does not: what every includer has is not the only thing that counts.
        "other.cpp": '#include "app.h"\n',
    }
    assert "app.h::run -> hooks.h::hook" in _links(tmp_path, files)


def test_a_test_that_includes_both_says_nothing_of_shipped_code(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "app.h": "inline void run() { hook(); }\n",
        "hooks.h": "inline void hook() {}\n",
        "main.cpp": '#include "app.h"\n',
        "tests/test_app.cpp": '#include "../hooks.h"\n#include "../app.h"\n',
    })  # fmt: skip
    assert links == set()


# -- What only tests and mocks define ------------------------------------------


@pytest.mark.parametrize(
    "mock", ["tests/mock.cpp", "mocks/api.cpp", "src/fake_api.cpp", "src/ApiStub.cpp"]
)
def test_a_mock_is_no_body_of_a_shipped_call(tmp_path: Path, mock: str) -> None:
    api = "../api.h" if "/" in mock else "api.h"
    files = {
        "api.h": API + "class Job { public: void go(); };\n",
        "main.cpp": '#include "api.h"\nint main() { start(); Job j; j.go(); }\n',
        mock: f'#include "{api}"\nvoid start() {{}}\nvoid Job::go() {{}}\n',
    }
    assert _links(tmp_path, files) == {
        "main.cpp::main -> api.h::start", "main.cpp::main -> api.h::Job::go"
    }  # fmt: skip


@pytest.mark.parametrize("path", ["src/StubGenerator.cpp", "src/mock.cpp", "src/unstubbed_api.cpp"])
def test_a_file_that_is_named_as_no_mock_of_another_ships(tmp_path: Path, path: str) -> None:
    body = '#include "../api.h"\nvoid start() {}\n'
    assert _links(tmp_path, {"api.h": API, "main.cpp": MAIN, path: body}) == {f"main.cpp::main -> {path}::start"}


@pytest.mark.parametrize("name", ["stubs.cpp", "Mocks.cpp"])
def test_a_file_of_stubs_is_no_body_of_a_shipped_call(tmp_path: Path, name: str) -> None:
    files = {"api.h": API, "api.cpp": BODY, "main.cpp": MAIN, f"dump/{name}": BODY.replace("api.h", "../api.h")}
    assert _links(tmp_path, files) == {"main.cpp::main -> api.cpp::start"}


def test_the_shipped_body_is_taken_beside_a_mock(tmp_path: Path) -> None:
    files = {
        "api.h": API, "main.cpp": MAIN, "api.cpp": BODY,
        "mocks/api.cpp": '#include "../api.h"\nvoid start() {}\n',
        "tests/mock.cpp": '#include "../api.h"\nvoid start() {}\n',
    }  # fmt: skip
    assert _links(tmp_path, files) == {"main.cpp::main -> api.cpp::start"}


@pytest.mark.parametrize("path", ["examples/one.cpp", "tools/one.c", "benchmarks/one.cpp"])
def test_a_mock_is_no_body_for_an_example_or_a_tool(tmp_path: Path, path: str) -> None:
    links = _links(tmp_path, {
        "include/api.h": API,
        "lib/api.cpp": BODY,
        "tests/mock.cpp": BODY,
        path: "#include <api.h>\nvoid one() { start(); }\n",
    })  # fmt: skip
    assert links == {f"{path}::one -> lib/api.cpp::start"}


def test_a_test_runs_its_own_mock(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "api.h": API, "api.cpp": BODY,
        "tests/test_a.cpp": '#include "../api.h"\nvoid start() {}\nvoid checks() { start(); }\n',
        "only.h": "void ping();\n",
        "tests/mock.cpp": '#include "../only.h"\nvoid ping() {}\n',
        "tests/test_b.cpp": '#include "../only.h"\nvoid pings() { ping(); }\n',
    })  # fmt: skip
    assert links == {
        "tests/test_a.cpp::checks -> tests/test_a.cpp::start",
        "tests/test_b.cpp::pings -> tests/mock.cpp::ping",
    }


def test_code_that_includes_a_fake_runs_it(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "fake_clock.h": "void tick();\ninline void tock() {}\n",
        "fake_clock.cpp": '#include "fake_clock.h"\nvoid tick() {}\n',
        "main.cpp": '#include "fake_clock.h"\nint main() { tick(); tock(); }\n',
    })  # fmt: skip
    assert links == {
        "main.cpp::main -> fake_clock.cpp::tick", "main.cpp::main -> fake_clock.h::tock"
    }  # fmt: skip


def test_two_programs_with_a_body_each_leave_the_declaration(tmp_path: Path) -> None:
    body = '#include "../api.h"\nvoid start() {}\n'
    files = {"api.h": API, "main.cpp": MAIN, "one/start.cpp": body, "two/start.cpp": body}
    assert _links(tmp_path, files) == {"main.cpp::main -> api.h::start"}


def test_how_a_program_gets_to_a_header_says_nothing_of_who_calls(tmp_path: Path) -> None:
    api = "#pragma once\nvoid start();\nclass Job { public: void go(); };\n"
    body = "void start() {}\nvoid Job::go() {}\n"
    files = {
        "api.h": api,
        "main.cpp": '#include "api.h"\nint main() { start(); Job j; j.go(); }\n',
        "one/start.cpp": f'#include "../api.h"\n{body}',
        "two/all.h": '#include "../api.h"\n',
        "two/start.cpp": f'#include "all.h"\n{body}',
    }
    assert _links(tmp_path, files) == {
        "main.cpp::main -> api.h::start", "main.cpp::main -> api.h::Job::go"
    }  # fmt: skip


def test_a_type_of_a_header_is_no_include_of_it(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "app.h": "#pragma once\nstruct App {};\ninline void run() { hook(); }\n",
        "tests.h": "inline void hook() {}\ninline void use(App* app) {}\n",
        "main.cpp": '#include "app.h"\nint main() { run(); }\n',
    })  # fmt: skip
    assert links == {"main.cpp::main -> app.h::run"}


def test_a_file_that_uses_a_type_of_a_header_is_not_compiled_with_it(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "lua/lua.h": "#pragma once\n#define lua_pop(L, n) (L)\n",
        "bridge/Iterator.h": "#pragma once\nclass Iterator { int go(int L) { return lua_pop(L, 1); } };\n",
        "path.h": "#pragma once\nclass Path { public: Iterator begin() const; };\n",
        "path.cpp": '#include "path.h"\nint nothing;\n',
        "main.cpp": '#include "lua/lua.h"\n#include "bridge/Iterator.h"\nint some;\n',
    })  # fmt: skip
    assert "bridge/Iterator.h::Iterator::go -> lua/lua.h::lua_pop" in links


def test_a_type_that_only_a_test_defines_is_not_the_one_shipped_code_names(tmp_path: Path) -> None:
    links = _links(tmp_path, {
        "main.cpp": "class Session;\nvoid go(Session* s) { s->open(); }\n",
        "tests/session.h": "class Session { public: void open() {} };\n",
    })  # fmt: skip
    assert links == set()


# -- The function around a call --------------------------------------------------


def test_the_caller_is_the_body_around_the_call_and_not_the_line(tmp_path: Path) -> None:
    links = _links(tmp_path, {"main.cpp": """void target() {}
void other() {}
void a() {} void b() { target(); }
void c() { other(); } void d() {
  target();
} void e() { other(); }
struct One { void f() { target(); } int g; };
struct Two { Two() : n(make()) {} static int make() { return 1; } int n; };
"""})
    assert links == {
        "main.cpp::b -> main.cpp::target",
        "main.cpp::c -> main.cpp::other",
        "main.cpp::d -> main.cpp::target",
        "main.cpp::e -> main.cpp::other",
        "main.cpp::One::f -> main.cpp::target",
        "main.cpp::Two::Two -> main.cpp::Two::make",
    }


def test_a_field_of_a_local_class_starts_in_the_class(tmp_path: Path) -> None:
    links = _links(tmp_path, {"main.cpp": """int one() { return 1; }
void run() {
  class Held {
  public:
    int first = one();
    int next() { return one(); }
  };
  Held held;
}
"""})
    assert "main.cpp::run -> main.cpp::one" not in links
    assert "main.cpp::run::Held -> main.cpp::one" in links


# -- The body of a declaration --------------------------------------------------


@pytest.mark.parametrize("own", ["static void", "namespace {\nvoid"])
def test_a_body_that_stays_in_its_file_is_none_of_a_declaration(tmp_path: Path, own: str) -> None:
    links = _links(tmp_path, {
        "api.h": API,
        "main.cpp": MAIN,
        "misc.hpp": f"{own} start() {{}}\n" + ("}\n" if "{" in own else ""),
        "tool.cpp": '#include "misc.hpp"\nint tool() { start(); }\n',
    })  # fmt: skip
    assert links == {"main.cpp::main -> api.h::start", "tool.cpp::tool -> misc.hpp::start"}


@pytest.mark.parametrize(
    ("declared", "body", "linked"),
    [
        ("int", "double", False),
        ("int", "int*", False),
        ("int", "int a, int", False),
        ("long int", "long", True),
        ("int", "Number", True),
        ("int", "ARGUMENTS", True),
        ("int, char", "int IF_DEBUG(, char)", True),
    ],
)  # fmt: skip
def test_a_body_takes_what_its_declaration_says(
    tmp_path: Path, declared: str, body: str, linked: bool
) -> None:
    found = {
        link
        for link in _links(tmp_path, {
            "api.h": f"void put({declared});\n",
            "main.cpp": '#include "api.h"\nint main() { put(1); }\n',
            "other.cpp": f"void put({body}) {{}}\n",
            "tests/mock.cpp": f'#include "../api.h"\nvoid put({declared}) {{}}\n',
        })
    }  # fmt: skip
    assert found == {"main.cpp::main -> " + ("other.cpp::put" if linked else "api.h::put")}


@pytest.mark.parametrize("ending", ["c", "cpp"])
@pytest.mark.parametrize("body", ["char to[16]", "char to[]", "char to[SIZE]", "char to[sizeof(sizes[0])]"])
def test_an_array_parameter_is_a_pointer(tmp_path: Path, ending: str, body: str) -> None:
    links = _links(tmp_path, {
        "api.h": "void fill(char *to);\n",
        f"run.{ending}": '#include "api.h"\nvoid run(void) { char b[16]; fill(b); }\n',
        f"fill.{ending}": f'#include "api.h"\nvoid fill({body}) {{}}\n',
    })  # fmt: skip
    assert links == {f"run.{ending}::run -> fill.{ending}::fill"}


@pytest.mark.parametrize(
    ("test", "defines", "body"),
    [
        ("ifdef NO_DISK", "", "a::probe"),
        ("ifndef NO_DISK", "", "probe"),
        ("ifdef NO_DISK", "#define NO_DISK\n", None),
        ("ifdef __arm__", "", None),
        ("ifdef WIN32", "", None),
    ],
)
def test_the_arm_that_is_read_without_a_flag_has_the_body(
    tmp_path: Path, test: str, defines: str, body: str | None
) -> None:
    links = _links(tmp_path, {
        "disk.h": f"{defines}namespace a {{ int probe(int at); }}\n",
        "main.cpp": '#include "disk.h"\nint main() { return a::probe(1); }\n',
        "disk.cpp": f'#include "disk.h"\n#{test}\nnamespace a {{ int probe(int at) {{ return 0; }} }}\n'
        "#else\nint a::probe(int at) { return 1; }\n#endif\n",
    })  # fmt: skip
    assert links == ({f"main.cpp::main -> disk.cpp::{body}"} if body else set())


# -- What only some builds define ----------------------------------------------


@pytest.mark.parametrize(
    ("around", "linked"),
    [("#ifdef _WIN32\n{}#endif\n", False), ("{}", True), ("#ifndef snprintf\n{}#endif\n", True)],
)
def test_a_library_function_that_one_platform_renames(tmp_path: Path, around: str, linked: bool) -> None:
    links = _links(tmp_path, {
        "compat.h": "#pragma once\n" + around.format("#define snprintf print_safely\n"),
        "main.cpp": '#include "compat.h"\nvoid show(char* to) { snprintf(to, 1, "x"); }\n',
    })  # fmt: skip
    assert links == ({"main.cpp::show -> compat.h::snprintf"} if linked else set())
