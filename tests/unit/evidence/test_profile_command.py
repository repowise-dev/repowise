"""``perf profile``'s plan: which profiler runs a typed command, and what it is stored as."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from repowise.core.evidence.profile_command import (
    EXIT_WRAPPER,
    ProfilePlan,
    ProfileRefusal,
    command_tokens,
    plan_profile,
    stored_command,
)

ROOT = Path("/work/app")
_SCRIPTS = {"app": ("app.cli", "main")}


def _plan(
    *tokens: str,
    on_path: tuple[str, ...] = ("py-spy",),
    importable: bool = True,
    **kw,
) -> ProfilePlan | ProfileRefusal:
    return plan_profile(
        tokens,
        repo_root=ROOT,
        which=lambda name: f"/usr/bin/{name}" if name in on_path else None,
        imports=lambda _launcher, _module: importable,
        console_scripts=kw.pop("console_scripts", _SCRIPTS),
        platform=kw.pop("platform", "linux"),
        **kw,
    )


def test_a_console_script_runs_in_process_under_pyinstrument() -> None:
    plan = _plan("app", "build", "--fast", "src/")

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.workload_class) == (
        "python",
        "pyinstrument",
        "entry_point",
    )
    # The program and its subcommand name the workload, as `evidence setup` names it (`app <args>`).
    assert plan.workload == "app build"
    assert plan.run[:2] == ("python", "-c")
    assert "from app.cli import main;sys.exit(main())" in plan.run[2]
    assert plan.run[3:] == ("build", "--fast", "src/")
    assert plan.timed == ("app", "build", "--fast", "src/")
    assert plan.profile == ".repowise/app-build.speedscope.json"
    # pyinstrument says its clock (wall) in the file.
    assert plan.value_kind is None and plan.exit_file is None


def test_a_script_and_a_module_keep_their_interpreter() -> None:
    script = _plan("python3", "tools/gen.py", "all")
    module = _plan(".venv/bin/python", "-m", "app.tool", "sync", "-v")

    assert script.run[0] == "python3" and script.run[3:] == ("all",)
    assert "runpy.run_path(\\'tools/gen.py\\'" in script.run[2]
    assert script.workload == "python tools/gen.py all"
    assert module.run[0] == ".venv/bin/python" and module.run[3:] == ("sync", "-v")
    assert module.workload == "python -m app.tool sync"


def test_any_other_python_command_runs_under_py_spy_with_its_exit_recorded() -> None:
    plan = _plan("pytest", "-q", "tests/unit")

    assert (plan.profiler, plan.workload_class, plan.value_kind) == ("py-spy", "unit_test", "cpu")
    # py-spy exits 0 whatever the program did, so a wrapper records the program's exit.
    wrapper = plan.run.index(EXIT_WRAPPER)
    assert plan.run[:2] == ("py-spy", "record") and "--subprocesses" in plan.run
    assert plan.run[wrapper - 3 : wrapper] == ("-I", "-S", "-c")
    assert plan.run[wrapper + 1] == plan.exit_file
    assert plan.run[wrapper + 2 :] == ("pytest", "-q", "tests/unit")


def test_the_profiler_follows_the_command_never_what_is_installed() -> None:
    # A console script stays on pyinstrument with py-spy on PATH, so one workload keeps one clock.
    assert _plan("app", "build", on_path=("py-spy",)).profiler == "pyinstrument"
    assert _plan("app", "build", profiler="py-spy").profiler == "py-spy"
    refused = _plan("pytest", profiler="pyinstrument")
    assert isinstance(refused, ProfileRefusal) and refused.status == "usage"


def test_a_missing_profiler_is_named_with_its_install_line() -> None:
    pyinstrument = _plan("app", "build", importable=False)
    pyspy = _plan("pytest", on_path=())
    under_uv = _plan("uv", "run", "app", "build", importable=False)

    assert pyinstrument.status == "profiler_missing"
    assert pyinstrument.install == ("python -m pip install pyinstrument",)
    assert "--profiler py-spy" in pyinstrument.message
    assert pyspy.install == ("python -m pip install py-spy",)
    assert under_uv.install == ("uv pip install pyinstrument",)
    mac = _plan("pytest", platform="darwin")
    assert mac.status == "profiler_missing" and "sudo" in mac.message
    assert isinstance(_plan("pytest", platform="darwin", is_root=True), ProfilePlan)


def test_a_launcher_stays_on_the_timed_command_and_off_the_name() -> None:
    plan = _plan("poetry", "run", "app", "build")

    assert plan.run[:4] == ("poetry", "run", "python", "-c")
    assert plan.timed == ("poetry", "run", "app", "build")
    assert plan.workload == "app build"


@pytest.mark.parametrize(
    ("tokens", "cls"),
    [
        (("python", "-m", "pytest", "tests"), "unit_test"),
        (("python", "-m", "unittest"), "unit_test"),
        (("python", "manage.py", "test"), "unit_test"),
        (("pytest", "--benchmark-only"), "benchmark"),
        (("node", "--test"), "unit_test"),
        (("go", "test", "-bench", ".", "./x"), "benchmark"),
        (("go", "test", "./x"), "unit_test"),
        (("python", "app.py", "build"), "entry_point"),
    ],
)
def test_the_class_follows_a_test_or_benchmark_command(tokens: tuple[str, ...], cls: str) -> None:
    assert _plan(*tokens).workload_class == cls
    assert _plan(*tokens, workload_class="load_test").workload_class == "load_test"


def test_go_test_gets_its_profile_flags_and_a_timed_line_that_runs_again() -> None:
    plan = _plan("go", "test", "-run", "TestWorkload", "./work")
    bench = _plan("go", "test", "-run=^$", "-bench", ".", "-count=3", "./work")

    assert plan.workload == "go test ./work"
    assert plan.run[2] == f"-cpuprofile={ROOT / '.repowise/go-test-work.pprof'}"
    assert plan.run[3] == f"-o={ROOT / '.repowise/go-test-work.test'}"
    assert plan.run[4:] == ("-run", "TestWorkload", "./work")
    # go's test cache would time a cached result.
    assert plan.timed == ("go", "test", "-count=1", "-run", "TestWorkload", "./work")
    assert plan.scratch == (".repowise/go-test-work.test",)
    # A benchmark runs a fixed count, as evidence setup's timed line; a typed -count stays.
    assert bench.workload == "go bench ./work"
    assert bench.timed == (
        "go",
        "test",
        "-benchtime=10x",
        "-run=^$",
        "-bench",
        ".",
        "-count=3",
        "./work",
    )


@pytest.mark.parametrize(
    ("tokens", "status", "words"),
    [
        (("go", "test", "./..."), "usage", "one package"),
        (("go", "test", "-cpuprofile", "x", "."), "usage", "leave out"),
        (("go", "run", "./cmd/app"), "unsupported", "no profiler flag"),
        (("npm", "run", "build"), "unsupported", "node command it runs"),
        (("java", "-jar", "app.jar"), "unsupported", "evidence setup"),
        (("cargo", "run"), "unsupported", "cannot tell"),
        (("node", "--cpu-prof", "x.js"), "usage", "leave out"),
    ],
)
def test_what_it_cannot_profile_is_refused_with_the_reason(
    tokens: tuple[str, ...], status: str, words: str
) -> None:
    refused = _plan(*tokens)

    assert isinstance(refused, ProfileRefusal)
    assert refused.status == status and words in refused.message


def test_node_writes_every_process_into_one_directory() -> None:
    plan = _plan("node", "--max-old-space-size=4096", "bin/cli.js", "total", "40000")

    assert plan.workload == "node bin/cli.js total"
    assert plan.profile == ".repowise/node-bin-cli-js-total"
    assert plan.run == (
        "node",
        "--cpu-prof",
        f"--cpu-prof-dir={ROOT / plan.profile}",
        "--max-old-space-size=4096",
        "bin/cli.js",
        "total",
        "40000",
    )
    assert plan.timed == ("node", "--max-old-space-size=4096", "bin/cli.js", "total", "40000")


def test_a_windows_venv_launcher_reads_as_python(tmp_path: Path) -> None:
    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    (scripts / "python.exe").write_bytes(b"")
    (scripts / "black.exe").write_bytes(b"MZ")
    (tmp_path / "tool").write_text("#!/usr/bin/env python3\n")

    def which(name: str) -> str | None:
        return {
            "black": str(scripts / "black.exe"),
            "tool": str(tmp_path / "tool"),
            "py-spy": "/usr/bin/py-spy",
        }.get(name)

    def plan(*tokens: str) -> ProfilePlan | ProfileRefusal:
        return plan_profile(tokens, repo_root=ROOT, which=which, imports=lambda *_: True)

    assert plan("black", "src").profiler == "py-spy"
    assert plan("tool", "x").language == "python"
    assert isinstance(plan("unknown"), ProfileRefusal)


def test_one_quoted_command_is_split_unless_it_holds_shell_syntax() -> None:
    assert command_tokens(["app build --out 'a b'"]) == ("app", "build", "--out", "a b")
    assert command_tokens(["app", "x|y"]) == ("app", "x|y")  # an argv: the shell already split it
    for line in ("app build | tee x", "a && b", "app > out", "echo $(id)"):
        refused = command_tokens([line])
        assert isinstance(refused, ProfileRefusal) and refused.status == "usage"


def test_the_stored_command_quotes_a_word_with_a_space() -> None:
    assert stored_command(("app", "build", "a b")) == "app build 'a b'"
    assert stored_command((sys.executable,)) == sys.executable


def test_a_launcher_flag_never_takes_the_program_as_its_value() -> None:
    plan = _plan("uv", "run", "--frozen", "--no-sync", "python", "app.py", "build")
    valued = _plan("uv", "run", "--with", "rich", "app", "build")

    assert (plan.profiler, plan.workload) == ("pyinstrument", "python app.py build")
    assert plan.run[:5] == ("uv", "run", "--frozen", "--no-sync", "python")
    assert valued.run[:5] == ("uv", "run", "--with", "rich", "python")


def test_interpreter_options_send_it_to_py_spy_and_keep_the_class() -> None:
    plan = _plan("python", "-I", "-m", "pytest", "tests")

    assert (plan.profiler, plan.workload_class) == ("py-spy", "unit_test")
    assert plan.timed == ("python", "-I", "-m", "pytest", "tests")


def test_go_reads_its_package_past_flag_values() -> None:
    plan = _plan("go", "test", "-run", "TestA", "-count", "2", "example.com/m/work")
    refused = _plan("go", "test", "./a", "./b")

    assert plan.workload == "go test example.com/m/work"
    assert isinstance(refused, ProfileRefusal) and "one package" in refused.message


def test_py_spy_starts_the_program_found_on_path() -> None:
    plan = _plan("pytest", "-q", on_path=("py-spy", "pytest"))

    # Windows looks beside the wrapper's own python before PATH; the path decides.
    assert plan.run[-2:] == ("/usr/bin/pytest", "-q")
    assert plan.timed == ("pytest", "-q")


def test_a_printed_word_holding_shell_characters_is_quoted() -> None:
    assert stored_command(("go", "test", "-run", "TestA|TestB", "./x")) == (
        "go test -run 'TestA|TestB' ./x"
    )
    assert stored_command(("node", "x.js", "*.json")) == "node x.js '*.json'"
    assert stored_command(("app", r"C:\work\in.csv", "--n=3")) == r"app C:\work\in.csv --n=3"


def test_one_quoted_command_keeps_windows_paths() -> None:
    line = r'.venv\Scripts\python.exe app.py "a b"'
    assert command_tokens([line], platform="win32") == (r".venv\Scripts\python.exe", "app.py", "a b")
