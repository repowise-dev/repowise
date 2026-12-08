"""``perf script`` text folded into the collapsed stacks ``evidence add`` reads."""

from __future__ import annotations

from repowise.core.evidence.perf_script_fold import fold_perf_script
from repowise.core.evidence.profile_formats import collapsed

ROOT = "/work/hexyl"

#: ``perf script -F comm,pid,ip,sym,srcline --full-source-path --inline`` as perf
#: prints it with call chains (tools/perf/builtin-script.c, util/evsel_fprintf.c):
#: ``comm pid`` (comm unpadded, pid ``%5d``), then per frame a tab, the ip at
#: ``%16x``, the symbol, and on the next line two spaces and ``file:line``,
#: `` (inlined)`` after it for a frame ``--inline`` adds.
_SCRIPT = (
    "hexyl  4242 \n"
    "\t    55d5c0b1c2d3 hexyl::Printer::print_byte\n"
    "  /work/hexyl/src/lib.rs:310\n"
    "\t    55d5c0b1c2d3 <hexyl::Printer<W> as core::fmt::Write>::write_str\n"
    "  /work/hexyl/src/lib.rs:120 (inlined)\n"
    "\t    55d5c0b1a000 core::fmt::write\n"
    "  /rustc/90b35a6239c3d8bdabc530a6a0816f7ff89a0aaf/library/core/src/fmt/mod.rs:1189\n"
    "\t    55d5c0b19000 hexyl::main\n"
    "  /work/hexyl/src/main.rs:40\n"
    "\t    7f3a00001000 [unknown]\n"
    "  ??:0\n"
    "\n"
    "hexyl  4242 \n"
    "\t    55d5c0b1c2d3 hexyl::Printer::print_byte\n"
    "  /work/hexyl/src/lib.rs:310\n"
    "\t    55d5c0b1c2d3 <hexyl::Printer<W> as core::fmt::Write>::write_str\n"
    "  /work/hexyl/src/lib.rs:120 (inlined)\n"
    "\t    55d5c0b1a000 core::fmt::write\n"
    "  /rustc/90b35a6239c3d8bdabc530a6a0816f7ff89a0aaf/library/core/src/fmt/mod.rs:1189\n"
    "\t    55d5c0b19000 hexyl::main\n"
    "  /work/hexyl/src/main.rs:40\n"
    "\t    7f3a00001000 [unknown]\n"
    "  ??:0\n"
    "\n"
    "cargo  4240 \n"
    "\t    5600aa000000 cargo::ops::cargo_run::run\n"
    "  ??:0\n"
    "\n"
    "rustc  4241 \n"
    "\t    5600bb000000 <[u8; 32] as core::fmt::Debug>::fmt\n"
    "  /rustc/x/library/core/src/array/mod.rs:8\n"
    "\n"
)


def test_samples_fold_root_first_with_each_frames_file_and_line() -> None:
    fold = fold_perf_script(_SCRIPT, ROOT)

    assert fold.collapsed == (
        "[unknown];hexyl::main (/work/hexyl/src/main.rs:40);"
        "core::fmt::write (/rustc/90b35a6239c3d8bdabc530a6a0816f7ff89a0aaf/library/core/src/fmt/mod.rs:1189);"
        "<hexyl::Printer<W> as core::fmt::Write>::write_str (/work/hexyl/src/lib.rs:120);"
        "hexyl::Printer::print_byte (/work/hexyl/src/lib.rs:310) 2\n"
    )
    # cargo and the compiler ran no checkout code: left out, and named.
    assert fold.kept == ("hexyl",) and fold.dropped == ("cargo", "rustc")


def test_the_folded_frames_read_as_rust_with_their_lines() -> None:
    run = collapsed.read(fold_perf_script(_SCRIPT, ROOT).collapsed.encode())

    by_name = {f.function: f for f in run.frames}
    leaf = by_name["hexyl::Printer::print_byte"]
    assert (leaf.path, leaf.line, leaf.language) == ("/work/hexyl/src/lib.rs", 310, "rust")
    assert by_name["[unknown]"].path == ""
    assert sum(s.samples for s in run.stacks) == 2


def test_an_array_type_never_splits_a_frame() -> None:
    script = (
        "app  7 \n"
        "\t    1000 <[u8; 32] as app::Hash>::digest\n"
        "  /work/hexyl/src/hash.rs:9\n"
        "\n"
    )

    fold = fold_perf_script(script, ROOT)

    assert fold.collapsed == "<[u8, 32] as app::Hash>::digest (/work/hexyl/src/hash.rs:9) 1\n"


def test_a_run_with_no_line_tables_folds_to_nothing() -> None:
    script = "app  7 \n\t    1000 app::run\n  ??:0\n\n"

    fold = fold_perf_script(script, ROOT)

    assert fold.collapsed == "" and fold.dropped == ("app",)


def test_a_relative_source_path_is_the_checkouts_only_when_the_file_is_there(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.rs").write_text("fn main() {}\n")
    root = tmp_path.as_posix()
    script = (
        "app  7 \n"
        "\t    1000 app::run\n"
        "  src/main.rs:1\n"
        "\t    2000 dep::call\n"
        "  src/other.rs:4\n"
        "\n"
    )

    fold = fold_perf_script(script, root)

    # src/main.rs exists in the checkout; src/other.rs does not, so it stays as printed.
    main = (tmp_path / "src" / "main.rs").resolve().as_posix()
    assert fold.collapsed == f"dep::call (src/other.rs:4);app::run ({main}:1) 1\n"
    assert fold.kept == ("app",)


def test_cargo_before_its_exec_and_a_build_script_stay_out() -> None:
    script = (
        "cargo  9 \n\t    1000 cargo::ops::run\n  ??:0\n\n"
        "build-script-bu  8 \n\t    1000 build_script_build::main\n  /work/hexyl/build.rs:3\n\n"
        # cargo run execs the program in cargo's own pid.
        "hexyl  9 \n\t    2000 hexyl::main\n  /work/hexyl/src/main.rs:40\n\n"
    )

    fold = fold_perf_script(script, ROOT)

    assert fold.collapsed == "hexyl::main (/work/hexyl/src/main.rs:40) 1\n"
    assert fold.kept == ("hexyl",) and fold.dropped == ("build-script-bu", "cargo")
