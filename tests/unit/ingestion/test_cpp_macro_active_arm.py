"""A macro written once per ``#if`` arm lands on the arm its build compiles.

The parser keeps the first live arm. With a compilation database whose flags
decide the arms, the macro's symbol moves to the arm the compiler reads, and
calls bind there; without one, or when the flags cannot decide, nothing moves.
"""

from __future__ import annotations

import json
from pathlib import Path

from repowise.core.ingestion import ASTParser, FileTraverser, GraphBuilder
from repowise.core.ingestion.cpp_active_arms import BuildFlags, define_conditions
from repowise.core.ingestion.resolvers.compile_commands import macro_settings_from_tokens

_CHECK_H = """\
#pragma once
#include "config.h"
#ifdef CHK_ENABLE
#define CHK_VERIFY(x) report_failure(x)
#else
#define CHK_VERIFY(x) ((void)0)
#endif
"""
# The switch is only ever defined here, under a debug flag the build may not set.
_CONFIG_H = """\
#pragma once
#if defined(CHK_DEBUG) && !defined(CHK_ENABLE)
#define CHK_ENABLE
#endif
"""
_USE_CPP = '#include "check.h"\nint run(int v) { CHK_VERIFY(v); return v; }\n'


def _build(repo: Path):
    parser = ASTParser()
    builder = GraphBuilder(repo_path=repo)
    for fi in FileTraverser(repo).traverse():
        builder.add_file(parser.parse_file(fi, Path(fi.abs_path).read_bytes()))
    return builder.build()


def _repo(tmp_path: Path, files: dict[str, str], flags: list[list[str]] | None) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (tmp_path / name).write_text(text)
    if flags is not None:
        sources = [n for n in files if n.endswith(".cpp")]
        entries = [
            {
                "directory": str(tmp_path),
                "arguments": ["clang++", *entry_flags, "-c", str(tmp_path / source)],
                "file": str(tmp_path / source),
            }
            for source, entry_flags in zip(sources, flags, strict=True)
        ]
        (tmp_path / "compile_commands.json").write_text(json.dumps(entries))
    return tmp_path


def _line(graph, symbol_id: str) -> int:
    return graph.nodes[symbol_id]["start_line"]


def _calls(graph, caller: str, callee: str) -> bool:
    return graph.has_edge(caller, callee) and graph[caller][callee].get("edge_type") == "calls"


_FILES = {"check.h": _CHECK_H, "config.h": _CONFIG_H, "use.cpp": _USE_CPP}


def test_release_flags_move_the_macro_to_its_empty_arm(tmp_path: Path) -> None:
    graph = _build(_repo(tmp_path, _FILES, [["-DNDEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 6
    assert _calls(graph, "use.cpp::run", "check.h::CHK_VERIFY")


def test_a_flag_that_turns_the_switch_on_keeps_the_first_arm(tmp_path: Path) -> None:
    graph = _build(_repo(tmp_path, _FILES, [["-DCHK_ENABLE"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_a_debug_flag_reaches_the_switch_through_its_define(tmp_path: Path) -> None:
    graph = _build(_repo(tmp_path, _FILES, [["-DCHK_DEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_no_compilation_database_keeps_the_first_arm(tmp_path: Path) -> None:
    graph = _build(_repo(tmp_path, _FILES, None))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_units_that_disagree_keep_the_first_arm(tmp_path: Path) -> None:
    files = {**_FILES, "other.cpp": _USE_CPP.replace("run", "walk")}
    graph = _build(_repo(tmp_path, files, [["-DCHK_ENABLE"], ["-DNDEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_a_compiler_macro_in_the_condition_keeps_the_first_arm(tmp_path: Path) -> None:
    files = {
        "check.h": _CHECK_H.replace("#ifdef CHK_ENABLE", "#ifdef _MSC_VER"),
        "config.h": _CONFIG_H,
        "use.cpp": _USE_CPP,
    }
    graph = _build(_repo(tmp_path, files, [["-DNDEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_a_default_definition_reads_its_own_name_as_unset(tmp_path: Path) -> None:
    assert_h = (
        "#pragma once\n"
        "#ifdef VERIFY\n"
        "// the user's own\n"
        "#elif defined(NDEBUG)\n"
        "#define VERIFY(c) ignore(c)\n"
        "#else\n"
        "#define VERIFY(c) verify_failed(c)\n"
        "#endif\n"
    )
    files = {
        "verify.h": assert_h,
        "use.cpp": '#include "verify.h"\nint f(int c) { VERIFY(c); return c; }\n',
    }
    assert _line(_build(_repo(tmp_path / "a", files, [["-O2"]])), "verify.h::VERIFY") == 7
    assert _line(_build(_repo(tmp_path / "b", files, [["-DNDEBUG"]])), "verify.h::VERIFY") == 5


def test_a_value_flag_decides_a_comparison(tmp_path: Path) -> None:
    trace_h = (
        "#pragma once\n"
        "#if TRACE_LEVEL >= 2\n"
        "#define TRACE(m) log_line(m)\n"
        "#else\n"
        "#define TRACE(m)\n"
        "#endif\n"
    )
    files = {"trace.h": trace_h, "use.cpp": '#include "trace.h"\nvoid f() { TRACE("x"); }\n'}
    assert _line(_build(_repo(tmp_path / "a", files, [["-DTRACE_LEVEL=1"]])), "trace.h::TRACE") == 5
    assert _line(_build(_repo(tmp_path / "b", files, [["-DTRACE_LEVEL=3"]])), "trace.h::TRACE") == 3


def test_macro_settings_read_both_spellings() -> None:
    assert macro_settings_from_tokens(["cc", "-DA", "-D", "B=2", "-UC", "-c", "x.c"]) == {
        "A": "1",
        "B": "2",
        "C": None,
    }
    assert macro_settings_from_tokens(["cl.exe", "/DWIN=1", "/UOLD", "/c", "x.c"]) == {
        "WIN": "1",
        "OLD": None,
    }


def test_flags_keep_only_what_every_entry_agrees_on() -> None:
    flags = BuildFlags([{"A": "1", "B": "1"}, {"A": "1", "B": "2", "C": None}])
    assert flags.values == {"A": "1"}
    assert flags.mixed == {"B", "C"}


def test_an_include_guard_is_no_condition() -> None:
    text = "#ifndef X_H\n#define X_H\n#ifdef ON\n#define F(a) a\n#endif\n#endif\n"
    found = dict(define_conditions("x.h", text))
    assert found["F"].condition == (("defined(ON)", False),)


def test_a_name_from_outside_the_macro_family_stays_undecided(tmp_path: Path) -> None:
    # TARGET_PHONE may come from a system header the repo does not hold.
    files = {
        "check.h": _CHECK_H.replace("#ifdef CHK_ENABLE", "#ifdef TARGET_PHONE"),
        "config.h": _CONFIG_H,
        "use.cpp": _USE_CPP,
    }
    graph = _build(_repo(tmp_path, files, [["-DNDEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def _conditions(text: str) -> dict[str, tuple]:
    return {name: define.condition for name, define in define_conditions("x.h", text)}


def test_elif_and_else_arms_negate_the_arms_before_them() -> None:
    text = "#if A\n#define F 1\n#elif B\n#define G 1\n#else\n#define H 1\n#endif\n"
    found = _conditions(text)
    assert found["F"] == (("A", False),)
    assert found["G"] == (("A", True), ("B", False))
    assert found["H"] == (("A", True), ("B", True))


def test_a_spliced_condition_is_read_whole() -> None:
    found = _conditions("#if defined(A) \\\n    || defined(B)\n#define F(x) x\n#endif\n")
    assert found["F"] == (("defined(A) || defined(B)", False),)


def test_directives_inside_a_block_comment_are_not_read() -> None:
    text = "#ifdef A\n/*\n#endif\n#define G 1\n*/\n#define F(x) x\n#endif\n"
    found = dict(define_conditions("x.h", text))
    assert "G" not in found
    assert found["F"].condition == (("defined(A)", False),)
    assert found["F"].line == 6


def test_a_function_like_default_is_not_an_include_guard() -> None:
    found = _conditions("#ifndef F\n#define F(x) x\n#endif\n")
    assert found["F"] == (("defined(F)", True),)


def test_literals_true_and_suffixed_numbers_read(tmp_path: Path) -> None:
    trace_h = (
        "#pragma once\n"
        "#if true && TRACE_LEVEL >= 2UL\n"
        "#define TRACE(m) log_line(m)\n"
        "#else\n"
        "#define TRACE(m)\n"
        "#endif\n"
    )
    files = {"trace.h": trace_h, "use.cpp": '#include "trace.h"\nvoid f() { TRACE("x"); }\n'}
    assert _line(_build(_repo(tmp_path, files, [["-DTRACE_LEVEL=1"]])), "trace.h::TRACE") == 5


def test_a_path_is_no_msvc_macro_setting() -> None:
    assert macro_settings_from_tokens(["clang-cl", "/DA#2", "/c", "/Users/me/x.c"]) == {"A": "2"}


def test_a_flag_the_repo_undefines_stays_undecided(tmp_path: Path) -> None:
    files = {**_FILES, "config.h": _CONFIG_H + "#undef CHK_ENABLE\n"}
    graph = _build(_repo(tmp_path, files, [["-DCHK_ENABLE"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_a_deeply_nested_condition_is_unread_not_a_failed_parse(tmp_path: Path) -> None:
    deep = "(" * 400 + "1" + ")" * 400
    files = {**_FILES, "check.h": _CHECK_H.replace("#ifdef CHK_ENABLE", f"#if {deep}")}
    graph = _build(_repo(tmp_path, files, [["-DNDEBUG"]]))
    assert _line(graph, "check.h::CHK_VERIFY") == 4


def test_a_spliced_line_comment_swallows_its_next_line() -> None:
    backslash = chr(92)
    text = f"#if A\n// note {backslash}\n#define G 1\n#define F(x) x\n#endif\n"
    found = dict(define_conditions("x.h", text))
    assert "G" not in found
    assert found["F"].line == 4
