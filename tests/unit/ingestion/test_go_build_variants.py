"""Go build variants: a call reaches every copy its own file can be built with.

``newMonitor`` written once per platform in ``mon_linux.go``, ``mon_bsd.go``
(``//go:build darwin || freebsd``) and a ``!linux && !darwin && !freebsd``
fallback is one name to Go. An unconstrained caller reaches all three; a
caller that only builds on linux reaches the linux copy alone.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.languages.go_build_constraints import (
    ConstraintError,
    compatible,
    file_expr,
    file_name_expr,
    lines_expr,
    render,
    satisfiable,
)
from tests.unit.ingestion.test_chained_receiver_calls import _edges

# --- the evaluator -------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("a/mon.go", True),
        ("a/linux.go", True),  # no underscore: the whole name is no suffix
        ("a/mon_linux.go", "linux"),
        ("a/mon_arm64.go", "arm64"),
        ("a/mon_linux_arm64.go", ("&&", "linux", "arm64")),
        ("a/mon_windows_test.go", "windows"),
        ("a/mon_test.go", True),
        ("a/mon_unix.go", True),  # unix is a tag, never a file-name suffix
        ("a/mon_other.go", True),
    ],
)
def test_file_name_suffix(path: str, expected: object) -> None:
    assert file_name_expr(path) == expected


def test_go_build_line_wins_over_plus_build() -> None:
    expr = lines_expr(("// +build windows", "//go:build linux && !android"))
    assert render(expr) == "linux && !android"


def test_plus_build_lines_and_together() -> None:
    # Space is OR, comma is AND, and separate lines AND.
    expr = lines_expr(("// +build linux,cgo darwin", "// +build !arm"))
    assert compatible(expr, "darwin") is True
    assert compatible(expr, ("&&", "linux", ("!", "cgo"))) is False
    assert compatible(expr, "arm") is False


def test_malformed_line_raises() -> None:
    with pytest.raises(ConstraintError):
        lines_expr(("//go:build linux &&",))
    with pytest.raises(ConstraintError):
        lines_expr(("//go:build (linux",))


@pytest.mark.parametrize(
    ("left", "right", "fits"),
    [
        ("linux", "darwin", False),
        ("linux", ("!", "linux"), False),
        ("android", "linux", True),  # GOOS=android satisfies the linux tag
        ("android", ("&&", "linux", ("!", "android")), False),
        ("ios", "darwin", True),
        ("illumos", "solaris", True),
        ("unix", "windows", False),
        ("unix", "freebsd", True),
        ("amd64", "arm64", False),
        ("fast", ("!", "fast"), False),
        ("fast", "cgo", True),
        ("go1.21", ("!", "go1.18"), False),  # release tags are cumulative
        ("go1.18", ("!", "go1.21"), True),
        (True, "ignore", False),  # no build sets ignore
    ],
)
def test_compatible(left: object, right: object, fits: bool) -> None:
    assert compatible(left, right) is fits


def test_too_many_free_tags_is_undecided() -> None:
    expr: object = "t0"
    for i in range(1, 12):
        expr = ("&&", expr, f"t{i}")
    assert satisfiable(expr) is None


def test_file_expr_joins_name_and_lines() -> None:
    assert render(file_expr("a/x_linux.go", ("//go:build !android",))) == "linux && !android"


# --- the call graph -------------------------------------------------------------

_LINUX = ("go", "package mon\n\nfunc newMonitor() {}\n\nfunc (m *Mon) poll() {}\n")
_BSD = (
    "go",
    "//go:build darwin || freebsd\n\npackage mon\n\nfunc newMonitor() {}\n\n"
    "func (m *Mon) poll() {}\n",
)
_OTHER = (
    "go",
    "//go:build !linux && !darwin && !freebsd\n\npackage mon\n\nfunc newMonitor() {}\n\n"
    "func (m *Mon) poll() {}\n",
)
_ALL = {
    "mon/mon_linux.go": "mon/mon_linux.go::newMonitor",
    "mon/mon_bsd.go": "mon/mon_bsd.go::newMonitor",
    "mon/mon_other.go": "mon/mon_other.go::newMonitor",
}


def _variants(**callers: tuple[str, str]) -> dict[str, tuple[str, str]]:
    files = {
        "mon/mon_linux.go": _LINUX,
        "mon/mon_bsd.go": _BSD,
        "mon/mon_other.go": _OTHER,
    }
    files.update({f"mon/{name}.go": src for name, src in callers.items()})
    return files


def _callees(tmp_path: Path, files: dict[str, tuple[str, str]], caller: str) -> set[str]:
    return {callee for src, callee, _c, _o in _edges(tmp_path, files) if src == caller}


def test_unconstrained_caller_reaches_every_copy(tmp_path: Path) -> None:
    files = _variants(
        mon=("go", "package mon\n\ntype Mon struct{}\n\nfunc New() { newMonitor() }\n")
    )
    assert _callees(tmp_path, files, "mon/mon.go::New") == set(_ALL.values())


def test_constrained_caller_reaches_only_its_copy(tmp_path: Path) -> None:
    files = _variants(
        mon=("go", "package mon\n\ntype Mon struct{}\n"),
        use_linux=("go", "package mon\n\nfunc start() { newMonitor() }\n"),
        use_darwin=("go", "//go:build darwin\n\npackage mon\n\nfunc stop() { newMonitor() }\n"),
        use_plan9=("go", "package mon\n\nfunc plan() { newMonitor() }\n"),
    )
    assert _callees(tmp_path, files, "mon/use_linux.go::start") == {_ALL["mon/mon_linux.go"]}
    assert _callees(tmp_path, files, "mon/use_darwin.go::stop") == {_ALL["mon/mon_bsd.go"]}
    # The _plan9 name suffix alone constrains use_plan9.go.
    assert _callees(tmp_path, files, "mon/use_plan9.go::plan") == {_ALL["mon/mon_other.go"]}


def test_custom_tag_variants_split_by_the_callers_tag(tmp_path: Path) -> None:
    files = {
        "f/impl_fast.go": ("go", "//go:build fast\n\npackage f\n\nfunc run() {}\n"),
        "f/impl_slow.go": ("go", "//go:build !fast\n\npackage f\n\nfunc run() {}\n"),
        "f/use_linux.go": ("go", "//go:build !fast\n\npackage f\n\nfunc use() { run() }\n"),
    }
    assert _callees(tmp_path, files, "f/use_linux.go::use") == {"f/impl_slow.go::run"}


def test_methods_on_variant_files_bind(tmp_path: Path) -> None:
    files = _variants(
        mon=("go", "package mon\n\ntype Mon struct{}\n\nfunc (m *Mon) Run() { m.poll() }\n"),
    )
    assert _callees(tmp_path, files, "mon/mon.go::Mon::Run") == {
        "mon/mon_linux.go::Mon::poll",
        "mon/mon_bsd.go::Mon::poll",
        "mon/mon_other.go::Mon::poll",
    }


def test_caller_in_another_package_is_filtered_too(tmp_path: Path) -> None:
    """``mon.Start()`` from a windows-only file reaches only the fallback copy."""
    tmp_path.joinpath("go.mod").write_text("module m\n")
    start = "\n\nfunc Start() {}\n"
    importer = 'package main\n\nimport "m/mon"\n\nfunc {}() {{ mon.Start() }}\n'
    files = {
        "mon/mon_linux.go": ("go", "package mon" + start),
        "mon/mon_other.go": ("go", "//go:build !linux\n\npackage mon" + start),
        "cmd/run_windows.go": ("go", importer.format("main")),
        "cmd/run.go": ("go", importer.format("run")),
    }
    links = {
        "cmd/run_windows.go": {"m/mon": "mon/mon_linux.go"},
        "cmd/run.go": {"m/mon": "mon/mon_linux.go"},
    }
    edges = _edges(tmp_path, files, links)
    assert {e[1] for e in edges if e[0] == "cmd/run_windows.go::main"} == {
        "mon/mon_other.go::Start"
    }
    assert {e[1] for e in edges if e[0] == "cmd/run.go::run"} == {
        "mon/mon_linux.go::Start",
        "mon/mon_other.go::Start",
    }


def test_dot_import_caller_keeps_one_edge(tmp_path: Path) -> None:
    """A dot import may supply the name itself, so the caller proves no copy."""
    files = _variants(
        mon=(
            "go",
            'package mon\n\nimport . "strings"\n\ntype Mon struct{}\n\n'
            'func New() { newMonitor(); _ = ToUpper("x") }\n',
        )
    )
    assert len(_callees(tmp_path, files, "mon/mon.go::New")) == 1


def test_cgo_caller_keeps_one_edge(tmp_path: Path) -> None:
    files = _variants(
        mon=(
            "go",
            'package mon\n\nimport (\n\t"C"\n\t"fmt"\n)\n\ntype Mon struct{}\n\n'
            "func New() { newMonitor(); fmt.Println() }\n",
        )
    )
    assert len(_callees(tmp_path, files, "mon/mon.go::New")) == 1


def test_test_only_copy_is_not_reached_from_production(tmp_path: Path) -> None:
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc helper() {}\n"),
        "p/b_windows_test.go": ("go", "package p\n\nfunc helper() {}\n"),
        "p/use.go": ("go", "package p\n\nfunc use() { helper() }\n"),
    }
    assert _callees(tmp_path, files, "p/use.go::use") == {"p/a_linux.go::helper"}


def test_variant_recursion_stays_a_self_edge(tmp_path: Path) -> None:
    files = {
        "r/r_linux.go": ("go", "package r\n\nfunc walk() { walk() }\n"),
        "r/r_windows.go": ("go", "package r\n\nfunc walk() { walk() }\n"),
    }
    assert _callees(tmp_path, files, "r/r_linux.go::walk") == {"r/r_linux.go::walk"}


def test_a_bare_name_matched_to_a_method_is_not_fanned_out(tmp_path: Path) -> None:
    """The same-package tier may guess a method for a bare name; the guess proves no copy."""
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc (T) F() {}\n"),
        "p/b_windows.go": ("go", "package p\n\nfunc (T) F() {}\n"),
        "p/u.go": ("go", "package p\n\ntype T struct{}\n\nfunc U() { F() }\n"),
    }
    assert len(_callees(tmp_path, files, "p/u.go::U")) <= 1


def test_external_test_package_keeps_its_own_names(tmp_path: Path) -> None:
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/b_windows.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/y_test.go": ("go", "package p_test\n\nfunc F() {}\n"),
        "p/z_test.go": ("go", "package p_test\n\nfunc U() { F() }\n"),
    }
    assert _callees(tmp_path, files, "p/z_test.go::U") == {"p/y_test.go::F"}


def test_another_packages_test_copy_is_not_reached(tmp_path: Path) -> None:
    tmp_path.joinpath("go.mod").write_text("module m\n")
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/b_windows_test.go": ("go", "package p\n\nfunc F() {}\n"),
        "q/q_test.go": ("go", 'package q\n\nimport "m/p"\n\nfunc U() { p.F() }\n'),
    }
    edges = _edges(tmp_path, files, {"q/q_test.go": {"m/p": "p/a_linux.go"}})
    assert {e[1] for e in edges if e[0] == "q/q_test.go::U"} == {"p/a_linux.go::F"}


def test_files_go_build_ignores_are_no_copies(tmp_path: Path) -> None:
    files = {
        "p/a.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/_stub.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/u.go": ("go", "package p\n\nfunc U() { F() }\n"),
    }
    assert "p/_stub.go::F" not in _callees(tmp_path, files, "p/u.go::U")


def test_block_comment_text_is_no_directive(tmp_path: Path) -> None:
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/b_windows.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/u.go": ("go", "/*\n//go:build linux\n*/\n\npackage p\n\nfunc U() { F() }\n"),
    }
    assert _callees(tmp_path, files, "p/u.go::U") == {"p/a_linux.go::F", "p/b_windows.go::F"}


def test_wasm_only_systems_pair_with_wasm() -> None:
    assert compatible("js", "amd64") is False
    assert compatible("js", "wasm") is True
    assert compatible(("!", "js"), "wasm") is True  # wasip1


def test_deep_nesting_is_unreadable_not_a_crash() -> None:
    with pytest.raises(ConstraintError):
        lines_expr(("//go:build " + "(" * 400 + "linux" + ")" * 400,))


def test_shadowed_name_gets_no_fan_out(tmp_path: Path) -> None:
    """A parameter named like the function may be what runs: no copy is proven."""
    files = {
        "p/a_linux.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/b_windows.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/u.go": ("go", "package p\n\nfunc U(F func()) { F() }\n"),
    }
    assert len(_callees(tmp_path, files, "p/u.go::U")) <= 1


def test_ports_limit_the_architectures() -> None:
    assert compatible("aix", "amd64") is False
    assert compatible("aix", "ppc64") is True
    assert compatible("linux", "mips") is True


def test_architecture_levels_are_undecided() -> None:
    assert compatible("amd64.v2", ("!", "amd64.v1")) is None


def test_many_plus_build_lines_are_unreadable_not_a_crash() -> None:
    with pytest.raises(ConstraintError):
        lines_expr(tuple(f"// +build t{i}" for i in range(1200)))


def _two_copies() -> dict[str, tuple[str, str]]:
    return {
        "p/a_linux.go": ("go", "package p\n\nfunc F() {}\n"),
        "p/b_windows.go": ("go", "package p\n\nfunc F() {}\n"),
    }


def test_spaced_plus_build_is_read(tmp_path: Path) -> None:
    """go/build trims the space after ``//``, so ``//  +build`` constrains the file."""
    header = "//  +build linux\n\n"
    source = header + "package p\n\nfunc U() { F() }\n"
    files = {**_two_copies(), "p/u.go": ("go", source)}
    assert _callees(tmp_path, files, "p/u.go::U") == {"p/a_linux.go::F"}


def test_byte_order_mark_and_tab_clause_are_read() -> None:
    from repowise.core.ingestion.resolvers.go_workspace import _scan_go_file

    name, _main, lines, _init, _func = _scan_go_file("\ufeff//go:build linux\n\npackage\tp\n")
    assert (name, lines) == ("p", ("//go:build linux",))


def test_raw_string_cgo_import_requires_cgo(tmp_path: Path) -> None:
    files = {
        "p/a.go": ("go", "//go:build !cgo\n\npackage p\n\nfunc F() {}\n"),
        "p/b.go": ("go", "//go:build cgo\n\npackage p\n\nimport `C`\n\nfunc F() {}\n"),
        "p/u.go": ("go", "//go:build !cgo\n\npackage p\n\nfunc U() { F() }\n"),
    }
    assert _callees(tmp_path, files, "p/u.go::U") <= {"p/a.go::F"}


@pytest.mark.parametrize(
    "body",
    [
        "func U() {\n\tvar (\n\t\tF = func() {}\n\t)\n\tF()\n}\n",
        "func U(p S) { p.F() }\n",
    ],
    ids=["grouped-var", "qualifier-parameter"],
)
def test_a_local_binding_proves_no_copy(tmp_path: Path, body: str) -> None:
    files = {**_two_copies(), "p/u.go": ("go", "package p\n\ntype S struct{ F func() }\n\n" + body)}
    assert len(_callees(tmp_path, files, "p/u.go::U")) <= 1


@pytest.mark.parametrize(
    ("left", "right", "fits"),
    [
        ("linux", "armbe", False),  # no such port
        ("unix", "amd64", True),
        ("plan9", "cgo", False),  # no cgo port
        ("linux", "cgo", True),
    ],
)
def test_ports_and_cgo(left: object, right: object, fits: bool) -> None:
    assert compatible(left, right) is fits


def test_directive_keyword_and_commented_clause() -> None:
    from repowise.core.ingestion.resolvers.go_workspace import _scan_go_file

    scanned = _scan_go_file("//go:builder\n//go:build windows\n\npackage /*x*/ p_test\n")
    assert scanned[0] == "p_test"
    assert scanned[2] == ("//go:build windows",)


def test_a_parameter_group_proves_no_copy(tmp_path: Path) -> None:
    body = "type Fn func()\n\nfunc U(F, G Fn) { F() }\n"
    files = {**_two_copies(), "p/u.go": ("go", "package p\n\n" + body)}
    assert len(_callees(tmp_path, files, "p/u.go::U")) <= 1
