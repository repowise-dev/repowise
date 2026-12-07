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
    merge_repeated_runs,
    plan_profile,
    profile_samples,
    sampled_finely,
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
    # The same run sampled every 1 ms, for a run too short to rank at 10 ms.
    assert "p=Profiler(interval=0.01)" in plan.run[2]
    assert plan.fine_run[2] == plan.run[2].replace("interval=0.01)", "interval=0.001)")
    assert plan.fine_run[:2] == plan.run[:2] and plan.fine_run[3:] == plan.run[3:]


def test_only_pyinstrument_runs_again_at_a_finer_interval() -> None:
    assert _plan("pytest", "-q", "tests/unit").fine_run == ()


def _speedscope(frames: list[str], samples: list[list[int]], weight: float) -> dict:
    return {
        "$schema": "https://www.speedscope.app/file-format-schema.json",
        "exporter": "pyinstrument@5.0.0",
        "shared": {"frames": [{"name": n, "file": "app.py", "line": 1} for n in frames]},
        "profiles": [
            {
                "type": "sampled",
                "unit": "seconds",
                "startValue": 0,
                "endValue": weight * len(samples),
                "samples": samples,
                "weights": [weight] * len(samples),
            }
        ],
    }


def test_repeated_runs_merge_as_their_average_run_with_every_sample() -> None:
    first = _speedscope(["main", "build"], [[0, 1], [0]], 0.002)
    second = _speedscope(["main", "load", "build"], [[0, 2], [0, 1], [0, 1]], 0.002)

    merged = merge_repeated_runs([first, second])

    assert [f["name"] for f in merged["shared"]["frames"]] == ["main", "build", "load"]
    assert [p["samples"] for p in merged["profiles"]] == [[[0, 1], [0]], [[0, 1], [0, 2], [0, 2]]]
    assert profile_samples(merged) == 5
    # Five samples of 2 ms over two runs: one average run of 5 ms.
    assert sum(sum(p["weights"]) for p in merged["profiles"]) == pytest.approx(0.005)
    assert [p["endValue"] for p in merged["profiles"]] == [pytest.approx(0.002), pytest.approx(0.003)]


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
        (("mvn", "exec:java"), "unsupported", "java command your program runs"),
        (("dotnet", "run"), "unsupported", "dotnet-trace"),
        (("java", "-XX:StartFlightRecording=filename=x.jfr", "-jar", "a.jar"), "usage", "leave out"),
        (("java", "-cp", "lib.jar"), "usage", "main class"),
        (("cargo", "build", "--release"), "usage", "runs none of your code"),
        (("./tool", "x"), "unsupported", "cannot tell"),
        (("node", "--cpu-prof", "x.js"), "usage", "leave out"),
        (("bun", "--cpu-prof", "x.ts"), "usage", "leave out"),
        # Bun's test runner writes no profile; a package script runs in another process.
        (("bun", "test"), "unsupported", "bun <script>.ts"),
        (("bun", "run", "build"), "unsupported", "bun <script>.ts"),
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


def test_bun_runs_a_typescript_script_under_its_own_profiler() -> None:
    plan = _plan("bun", "run", "--smol", "scripts/bench.ts", "40000")

    assert (plan.language, plan.profiler, plan.input_format) == ("bun", "bun --cpu-prof", "cpuprofile")
    assert plan.workload == "bun scripts/bench.ts"
    assert plan.run == (
        "bun", "--cpu-prof", f"--cpu-prof-dir={ROOT / plan.profile}",
        "run", "--smol", "scripts/bench.ts", "40000",
    )
    assert plan.timed == ("bun", "run", "--smol", "scripts/bench.ts", "40000")
    # An option's value is not the script.
    assert _plan("bun", "--preload", "setup.ts", "app.ts").workload == "bun app.ts"
    assert _plan("bun", "--jsx-import-source", "preact", "app.tsx").workload == "bun app.tsx"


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


def test_a_quoted_shell_character_keeps_the_command_stored() -> None:
    from repowise.core.evidence.add import check_options

    # ansible (F-HO-AN-4): an inventory pattern holds ``&``; quoted, it is one argument.
    line = stored_command(("ansible-playbook", "-i", "inv", "--limit", "region_0:&prod", "play.yml"))
    assert line == "ansible-playbook -i inv --limit 'region_0:&prod' play.yml"
    check_options("ansible-playbook local", "entry_point", "local", None, command=line)


def test_one_quoted_command_keeps_windows_paths() -> None:
    line = r'.venv\Scripts\python.exe app.py "a b"'
    assert command_tokens([line], platform="win32") == (r".venv\Scripts\python.exe", "app.py", "a b")


# -- JVM -----------------------------------------------------------------------


def _asprof_home(tmp_path: Path) -> str:
    """An async-profiler install: ``bin/asprof`` beside ``lib/libasyncProfiler.so``."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "lib").mkdir()
    (tmp_path / "bin" / "asprof").write_text("")
    (tmp_path / "lib" / "libasyncProfiler.so").write_text("")
    return str(tmp_path / "bin" / "asprof")


def test_java_runs_under_async_profiler_when_asprof_is_on_path(tmp_path: Path) -> None:
    asprof = _asprof_home(tmp_path)
    plan = plan_profile(
        ("java", "-Xmx2g", "-jar", "build/libs/app.jar", "build", "--fast"),
        repo_root=ROOT,
        which=lambda name: asprof if name == "asprof" else f"/usr/bin/{name}",
        imports=lambda *_: True,
        platform="linux",
    )

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.input_format, plan.value_kind) == (
        "jvm",
        "async-profiler",
        "collapsed",
        "cpu",
    )
    # The jar's name and the program's subcommand name the workload; JVM options do not.
    assert plan.workload == "java app.jar build" and plan.workload_class == "entry_point"
    assert plan.profile == ".repowise/java-app-jar-build.collapsed"
    lib = (tmp_path / "lib" / "libasyncProfiler.so").resolve()
    assert plan.run[1] == (
        f"-agentpath:{lib}=start,event=cpu,collapsed,sig,"
        f"file={(ROOT / plan.profile).as_posix()}"
    )
    assert plan.run[0] == "java" and plan.run[2:] == plan.timed[1:]
    assert plan.timed == ("java", "-Xmx2g", "-jar", "build/libs/app.jar", "build", "--fast")
    assert plan.convert == () and plan.scratch == ()


def test_java_falls_back_to_flight_recorder_printed_as_jfr_text() -> None:
    plan = _plan("java", "-cp", "target/classes:lib/*", "com.acme.Main", "serve", on_path=("java", "jfr"))

    assert isinstance(plan, ProfilePlan)
    assert (plan.profiler, plan.input_format, plan.value_kind) == ("jdk flight recorder", "jfr", None)
    assert plan.workload == "java com.acme.Main serve"
    recording = ".repowise/java-com-acme-Main-serve.jfr"
    assert plan.scratch == (recording,) and plan.profile == recording + ".txt"
    assert plan.run == (
        "java",
        f"-XX:StartFlightRecording=filename={(ROOT / recording).as_posix()},"
        "settings=profile,dumponexit=true",
        "-cp",
        "target/classes:lib/*",
        "com.acme.Main",
        "serve",
    )
    # The same conversion `evidence setup`'s JVM recipe prints.
    assert plan.convert == (
        "/usr/bin/jfr",
        "print",
        "--events",
        "jdk.ExecutionSample",
        "--stack-depth",
        "64",
        str(ROOT / recording),
    )


def test_jfr_is_found_beside_the_java_that_runs_the_command(tmp_path: Path) -> None:
    jdk = tmp_path / "jdk" / "bin"
    jdk.mkdir(parents=True)
    (jdk / "java").write_text("")
    (jdk / "jfr").write_text("")
    plan = plan_profile(
        ("java", "Main"),
        repo_root=ROOT,
        which=lambda name: str(jdk / "java") if name == "java" else None,
        imports=lambda *_: True,
        platform="linux",
    )

    assert isinstance(plan, ProfilePlan) and plan.convert[0] == str((jdk / "jfr").resolve())


def test_java_with_no_recorder_names_the_install_line(tmp_path: Path) -> None:
    # A JRE: java in a bin directory that holds no jfr, and no asprof on PATH.
    java = tmp_path / "jre" / "bin" / "java"
    java.parent.mkdir(parents=True)
    java.write_text("")
    refused = plan_profile(
        ("java", "-jar", "app.jar"),
        repo_root=ROOT,
        which=lambda name: str(java) if name == "java" else None,
        imports=lambda *_: True,
        platform="linux",
    )

    assert isinstance(refused, ProfileRefusal)
    assert refused.status == "profiler_missing" and refused.language == "jvm"
    assert any("jdk" in line for line in refused.install)


# -- Rust ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tokens", "workload", "cls"),
    [
        (("cargo", "run", "--release", "--bin", "xsv", "--", "stats", "data.csv"), "cargo run xsv stats", "entry_point"),
        (("cargo", "run", "-p", "core", "--", "--fast"), "cargo run", "entry_point"),
        (("cargo", "test", "--release", "parse", "--", "--nocapture"), "cargo test parse", "unit_test"),
        (("cargo", "bench", "--bench", "render"), "cargo bench", "benchmark"),
    ],
)
def test_cargo_runs_under_perf_record_and_is_folded_from_perf_script(
    tokens: tuple[str, ...], workload: str, cls: str
) -> None:
    plan = _plan(*tokens, on_path=("perf",))

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.input_format, plan.value_kind) == (
        "rust",
        "perf record",
        "collapsed",
        "cpu",
    )
    assert (plan.workload, plan.workload_class) == (workload, cls)
    data = str(ROOT / plan.scratch[0])
    assert plan.scratch[0].endswith(".perf.data") and plan.profile.endswith(".collapsed")
    assert plan.run[:2] == ("perf", "record") and plan.run[plan.run.index("--") + 1 :] == tokens
    assert "dwarf" in plan.run and plan.run[plan.run.index("-o") + 1] == data
    assert plan.convert[:4] == ("perf", "script", "-i", data) and "--full-source-path" in plan.convert
    assert plan.fold_perf_script and plan.timed == tokens


def test_a_binary_cargo_built_in_the_checkout_reads_as_rust(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text("[package]\nname='xsv'\n")
    binary = tmp_path / "target" / "release" / "xsv"
    binary.parent.mkdir(parents=True)
    binary.write_text("")
    plan = plan_profile(
        ("./target/release/xsv", "stats", "in.csv"),
        repo_root=tmp_path,
        which=lambda name: str(binary) if name.endswith("xsv") else f"/usr/bin/{name}",
        imports=lambda *_: True,
        platform="linux",
    )

    assert isinstance(plan, ProfilePlan) and plan.language == "rust"
    assert plan.workload == "xsv stats" and plan.workload_class == "entry_point"
    # A Python script under target/ stays Python: a shebang decides before the directory.
    script = tmp_path / "target" / "tools" / "report"
    script.parent.mkdir()
    script.write_text("#!/usr/bin/env python3\n")
    helper = plan_profile(
        ("target/tools/report",),
        repo_root=tmp_path,
        which=lambda name: str(script) if name.endswith("report") else "/usr/bin/py-spy",
        imports=lambda *_: True,
        platform="linux",
    )
    assert isinstance(helper, ProfilePlan) and helper.language == "python"


def test_rust_without_perf_names_the_install_line_and_off_linux_says_why() -> None:
    missing = _plan("cargo", "run", on_path=())
    elsewhere = _plan("cargo", "run", on_path=("perf",), platform="darwin")

    assert isinstance(missing, ProfileRefusal) and missing.status == "profiler_missing"
    assert any("linux-perf" in line for line in missing.install)
    assert isinstance(elsewhere, ProfileRefusal) and elsewhere.status == "unsupported"
    assert "Linux perf" in elsewhere.message


def test_jvm_reading_past_argfiles_and_program_arguments() -> None:
    plan = _plan("java", "@jvm.args", "-m", "app/com.acme.Main", "-agentpath:asyncProfiler", on_path=("jfr",))
    toolchain = _plan("cargo", "+nightly", "run", "--", "build", on_path=("perf",))

    # A program argument that reads like an agent is the program's, not a recorder of ours.
    assert isinstance(plan, ProfilePlan) and plan.workload == "java app/com.acme.Main"
    assert isinstance(toolchain, ProfilePlan) and toolchain.workload == "cargo run build"
    assert toolchain.timed == ("cargo", "+nightly", "run", "--", "build")


@pytest.mark.parametrize(
    ("shebang", "interpreter"),
    [
        ("#!/opt/aws/venv/bin/python", "/opt/aws/venv/bin/python"),
        ("#!/usr/bin/env python3", "python3"),
    ],
)
def test_a_python_entry_script_on_path_runs_in_process_with_its_interpreter(
    tmp_path: Path, shebang: str, interpreter: str
) -> None:
    # aws-cli v2 ships `bin/aws` with a python shebang and no console script.
    script = tmp_path / "aws"
    script.write_text(f"{shebang}\nimport awscli.clidriver\n")
    plan = plan_profile(
        ("aws", "ec2", "run-instances", "--generate-cli-skeleton"),
        repo_root=ROOT,
        which=lambda name: str(script) if name == "aws" else None,
        imports=lambda launcher, _module: launcher == (interpreter,),
        platform="linux",
    )

    assert isinstance(plan, ProfilePlan) and plan.profiler == "pyinstrument"
    assert plan.run[:2] == (interpreter, "-c")
    assert f"runpy.run_path(\\'{script.as_posix()}\\'" in plan.run[2]
    assert plan.run[3:] == ("ec2", "run-instances", "--generate-cli-skeleton")
    assert plan.timed == ("aws", "ec2", "run-instances", "--generate-cli-skeleton")
    assert plan.workload == "aws ec2 run-instances"


def test_a_non_python_shebang_is_still_refused(tmp_path: Path) -> None:
    script = tmp_path / "tool"
    script.write_text("#!/bin/sh\nexec true\n")
    plan = plan_profile(
        ("tool",), repo_root=ROOT, which=lambda name: str(script), imports=lambda *_: True
    )
    assert isinstance(plan, ProfileRefusal) and plan.status == "unsupported"


def test_a_shebang_with_interpreter_options_is_left_to_py_spy(tmp_path: Path) -> None:
    # `python -E script` is not the program `runpy` would run under plain python.
    script = tmp_path / "tool"
    script.write_text("#!/usr/bin/python3 -E\n")
    plan = plan_profile(
        ("tool",),
        repo_root=ROOT,
        which=lambda name: str(script) if name == "tool" else f"/usr/bin/{name}",
        imports=lambda *_: True,
        platform="linux",
    )
    assert isinstance(plan, ProfilePlan) and plan.profiler == "py-spy"


# pytest-xdist: a profile of pytest's own process holds none of the workers' work.

_AUTO = '[tool.pytest.ini_options]\naddopts = "-n auto"\n'


def _pyplan(root: Path, *args: str) -> ProfilePlan | ProfileRefusal:
    """``python -m pytest ARGS``: the in-process recipe, which sees pytest's process alone."""
    return plan_profile(
        ("python", "-m", "pytest", *args),
        repo_root=root,
        which=lambda name: None,
        imports=lambda _launcher, _module: True,
    )


def _config(root: Path, name: str, text: str) -> None:
    (root / name).write_text(text, encoding="utf-8")


def test_xdist_from_the_configs_addopts_profiles_and_times_one_process(tmp_path: Path) -> None:
    _config(
        tmp_path,
        "pyproject.toml",
        '[tool.pytest.ini_options]\naddopts = "--tb=short -n auto --dist=loadfile"\n',
    )
    plan = _pyplan(tmp_path, "-q", "tests/test_a.py")
    assert isinstance(plan, ProfilePlan)
    assert plan.run[-3:] == ("-q", "tests/test_a.py", "-n0")
    assert plan.timed == ("python", "-m", "pytest", "-q", "tests/test_a.py", "-n0")
    assert any("-n auto" in note and "pyproject.toml" in note for note in plan.notes)
    # After `--` every word is a path, so -n0 goes before it.
    plan = _pyplan(tmp_path, "--", "tests")
    assert isinstance(plan, ProfilePlan)
    assert plan.timed[-3:] == ("-n0", "--", "tests")


def test_xdist_in_pytest_toml_comes_first(tmp_path: Path) -> None:
    _config(tmp_path, "pytest.toml", '[pytest]\naddopts = ["-n", "auto"]\n')
    _config(tmp_path, "pytest.ini", "[pytest]\naddopts = -q\n")
    plan = _pyplan(tmp_path, "tests")
    assert isinstance(plan, ProfilePlan) and plan.timed[-1] == "-n0"


def test_xdist_typed_on_the_command_is_refused_with_the_line_to_run(tmp_path: Path) -> None:
    refused = _pyplan(tmp_path, "-n", "4", "tests")
    assert isinstance(refused, ProfileRefusal) and refused.status == "usage"
    assert "repowise perf profile -- python -m pytest tests -n0" in refused.message
    refused = _pyplan(tmp_path, "-n2", "--", "tests")
    assert isinstance(refused, ProfileRefusal)
    assert "python -m pytest -n0 -- tests" in refused.message
    # A value that only reads like the plugin switch turns nothing off.
    assert isinstance(_pyplan(tmp_path, "-n2", "--junit-prefix", "no:xdist", "t"), ProfileRefusal)


@pytest.mark.parametrize(
    ("config", "args"),
    [
        (_AUTO, ("-n0",)),  # turned off on the command
        (_AUTO, ("-n=0",)),
        (_AUTO, ("-p", "no:xdist")),
        (_AUTO, ("--collect-only",)),
        (_AUTO, ("-c", "serial.ini")),  # its own config: not read, left as typed
        ('[tool.pytest.ini_options]\naddopts = "-q"\n', ()),  # no workers
        ('[tool.pytest]\naddopts = ["-n", "0"]\n', ()),
    ],
)
def test_no_xdist_workers_leaves_the_command_as_typed(tmp_path: Path, config, args) -> None:
    _config(tmp_path, "pyproject.toml", config)
    plan = _pyplan(tmp_path, *args, "tests")
    assert isinstance(plan, ProfilePlan)
    assert plan.timed == ("python", "-m", "pytest", *args, "tests") and not plan.notes


def test_py_spy_follows_xdist_workers_so_pytest_runs_as_typed(tmp_path: Path) -> None:
    _config(tmp_path, "pyproject.toml", _AUTO)
    plan = plan_profile(
        ("pytest", "-n", "4", "tests"),
        repo_root=tmp_path,
        which=lambda name: f"/usr/bin/{name}",
        imports=lambda _launcher, _module: True,
    )
    assert isinstance(plan, ProfilePlan) and plan.profiler == "py-spy"
    assert plan.timed == ("pytest", "-n", "4", "tests") and not plan.notes


def test_a_pytest_ini_comes_before_pyproject_as_pytest_reads_them(tmp_path: Path) -> None:
    _config(tmp_path, "pytest.ini", "[pytest]\naddopts = -q\n")
    _config(tmp_path, "pyproject.toml", _AUTO)
    plan = _pyplan(tmp_path, "tests")
    assert isinstance(plan, ProfilePlan) and plan.timed == ("python", "-m", "pytest", "tests")


def _elf(p_type: int = 3, tail: bytes = b"") -> bytes:
    """A little-endian ELF64 with one program header of *p_type* (3: PT_INTERP, dynamically linked)."""
    head = bytearray(64)
    head[:6] = b"\x7fELF\x02\x01"
    head[0x20:0x28] = (64).to_bytes(8, "little")
    head[0x36:0x38] = (56).to_bytes(2, "little")
    head[0x38:0x3A] = (1).to_bytes(2, "little")
    return bytes(head) + p_type.to_bytes(4, "little") + bytes(52) + tail


def _native(tmp_path: Path, content: bytes, on_path: tuple[str, ...], monkeypatch, lib: bool = True):
    import repowise.core.evidence.profile_command as pc

    binary = tmp_path / "build" / "magick"
    binary.parent.mkdir(parents=True, exist_ok=True)
    binary.write_bytes(content)
    monkeypatch.setattr(pc, "_libprofiler", lambda _p: Path("/usr/lib/libprofiler.so.0") if lib else None)
    return plan_profile(
        ("./build/magick", "convert", "in.png", "-blur", "0x3", "out.png"),
        repo_root=tmp_path,
        which=lambda name: str(binary) if name.endswith("magick") else (f"/usr/bin/{name}" if name in on_path else None),
        imports=lambda *_: True,
        platform="linux",
    )


def test_a_c_or_cpp_binary_built_in_the_checkout_runs_under_gperftools(tmp_path: Path, monkeypatch) -> None:
    plan = _native(tmp_path, _elf(), ("pprof",), monkeypatch)

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.input_format, plan.value_kind) == (
        "native", "gperftools", "pprof", "cpu",
    )
    assert plan.workload == "magick convert" and plan.workload_class == "entry_point"
    data = str(tmp_path / plan.scratch[0])
    # Preloaded into the program only, through env.
    assert plan.run[:4] == ("env", "LD_PRELOAD=/usr/lib/libprofiler.so.0", f"CPUPROFILE={data}", "CPUPROFILE_FREQUENCY=100")
    assert plan.run[4:] == plan.timed
    assert plan.convert == ("/usr/bin/pprof", "-proto", "-symbolize=local", str(tmp_path / "build" / "magick"), data)
    assert plan.profile.endswith(".pb.gz") and not plan.fold_perf_script


@pytest.mark.parametrize("marker", [b"\xff Go buildinf:", b"/rustc/1.80/library/std"])
def test_a_go_or_rust_binary_is_not_read_as_c(tmp_path: Path, monkeypatch, marker: bytes) -> None:
    plan = _native(tmp_path, _elf(tail=marker), ("pprof",), monkeypatch)
    assert isinstance(plan, ProfileRefusal) and plan.status == "unsupported"


def test_a_statically_linked_c_binary_is_refused_with_the_link_line(tmp_path: Path, monkeypatch) -> None:
    plan = _native(tmp_path, _elf(p_type=1), ("pprof",), monkeypatch)
    assert isinstance(plan, ProfileRefusal) and plan.status == "unsupported"
    assert "statically linked" in plan.message and "-lprofiler" in plan.message


def test_a_c_binary_without_gperftools_or_pprof_names_the_install_lines(tmp_path: Path, monkeypatch) -> None:
    no_pprof = _native(tmp_path, _elf(), (), monkeypatch)
    no_lib = _native(tmp_path, _elf(), ("pprof",), monkeypatch, lib=False)

    assert isinstance(no_pprof, ProfileRefusal) and no_pprof.status == "profiler_missing"
    assert no_pprof.message.startswith("pprof not found")
    # Only what is missing gets an install line.
    assert [line.split("#")[0].strip() for line in no_pprof.install] == [
        "go install github.com/google/pprof@latest"
    ]
    assert isinstance(no_lib, ProfileRefusal) and no_lib.message.startswith("libprofiler.so not found")
    assert any("libgoogle-perftools-dev" in line for line in no_lib.install)
    assert not any("google/pprof" in line for line in no_lib.install)


def test_pyinstrument_carries_a_py_spy_plan_of_every_thread_for_handed_off_work() -> None:
    plan = _plan("python", "-m", "app.tool", "sync")

    threads = plan.threads
    assert isinstance(threads, ProfilePlan)
    # Every thread, idle ones included, on the wall clock pyinstrument samples too.
    assert threads.profiler == "py-spy" and threads.value_kind == "wall"
    assert threads.run[:2] == ("py-spy", "record") and "--idle" in threads.run
    assert (threads.timed, threads.workload, threads.workload_class, threads.profile) == (
        plan.timed,
        plan.workload,
        plan.workload_class,
        plan.profile,
    )
    # A plain py-spy plan samples busy threads only: on-CPU time.
    assert "--idle" not in _plan("pytest", "-q").run


def test_a_short_runs_thread_plan_samples_every_millisecond() -> None:
    threads = _plan("python", "-m", "app.tool", "sync").threads
    assert isinstance(threads, ProfilePlan)
    fine = sampled_finely(threads)

    rate = threads.run.index("--rate")
    assert (threads.run[rate + 1], fine.run[rate + 1]) == ("100", "1000")
    # Unpaused: paused every 1 ms the program runs several times slower.
    assert "--nonblocking" not in threads.run and fine.run[rate + 2] == "--nonblocking"
    assert fine.run[:rate] == threads.run[:rate] and fine.run[rate + 3 :] == threads.run[rate + 2 :]
    # A plan with no rate to set is left as it is.
    bare = ProfilePlan("python", "py-spy", ("x",), "p", "speedscope", None, "w", "entry_point", ())
    assert sampled_finely(bare) is bare


def test_no_thread_plan_when_the_profiler_was_named_and_a_refusal_without_py_spy() -> None:
    assert _plan("app", "build", profiler="pyinstrument").threads is None
    missing = _plan("app", "build", on_path=()).threads
    assert isinstance(missing, ProfileRefusal) and missing.install
    darwin = _plan("app", "build", platform="darwin").threads
    assert isinstance(darwin, ProfileRefusal) and "root" in darwin.message


def test_the_thread_plan_times_the_same_one_process_pytest_run(tmp_path: Path) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -n auto\n", encoding="utf-8")
    plan = plan_profile(
        ("python", "-m", "pytest", "tests"),
        repo_root=tmp_path,
        which=lambda name: f"/usr/bin/{name}",
        imports=lambda _launcher, _module: True,
        platform="linux",
    )

    assert plan.threads.timed == plan.timed and "-n0" in " ".join(plan.timed)


def test_a_thread_profile_that_names_no_process_cannot_be_folded() -> None:
    from repowise.core.evidence.profile_command import THREADS_WRAPPER, fold_threads

    assert "--idle" in _plan("app", "build").threads.run
    assert THREADS_WRAPPER in _plan("app", "build").threads.run
    doc = _speedscope(["main"], [[0]], 0.01)
    assert fold_threads(doc, 9) is None
    doc["profiles"][0]["name"] = "Process 12 Thread 12"
    assert fold_threads(doc, 9) == (doc, 1, False)


def test_the_thread_plan_takes_the_typed_workload_and_class() -> None:
    plan = _plan("app", "build", workload="nightly build", workload_class="load_test")

    assert (plan.threads.workload, plan.threads.workload_class) == ("nightly build", "load_test")


def test_a_dotnet_dll_is_launched_under_dotnet_trace() -> None:
    plan = _plan(
        "dotnet", "bin/Release/net10.0/Calc.dll", "report", "--fast", on_path=("dotnet-trace",)
    )

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.input_format) == (
        "dotnet",
        "dotnet-trace",
        "speedscope",
    )
    assert plan.workload == "dotnet bin/Release/net10.0/Calc.dll report"
    # dotnet-trace writes the speedscope export beside the trace it names.
    assert plan.profile == ".repowise/dotnet-bin-Release-net10-0-Calc-dll-report.speedscope.json"
    assert plan.scratch == (".repowise/dotnet-bin-Release-net10-0-Calc-dll-report.nettrace",)
    assert plan.run == (
        "/usr/bin/dotnet-trace", "collect", "--format", "Speedscope", "--show-child-io",
        "-o", str(ROOT / plan.scratch[0]), "--",
        "dotnet", "bin/Release/net10.0/Calc.dll", "report", "--fast",
    )  # fmt: skip
    # The export says its clock (wall); the baseline times the program alone.
    assert plan.value_kind is None
    assert plan.timed == ("dotnet", "bin/Release/net10.0/Calc.dll", "report", "--fast")
    assert isinstance(_plan("dotnet", "exec", "app.dll", on_path=("dotnet-trace",)), ProfilePlan)


@pytest.mark.parametrize("tokens", [("dotnet", "run"), ("dotnet", "test"), ("dotnet",)])
def test_a_dotnet_command_that_starts_a_child_names_the_dll_to_profile(
    tokens: tuple[str, ...],
) -> None:
    refused = _plan(*tokens, on_path=("dotnet-trace",))

    assert isinstance(refused, ProfileRefusal) and refused.status == "unsupported"
    assert "repowise perf profile -- dotnet bin/Release/<tfm>/<app>.dll" in refused.message


def test_a_missing_dotnet_trace_prints_its_install_line() -> None:
    refused = _plan("dotnet", "app.dll", on_path=())

    assert isinstance(refused, ProfileRefusal) and refused.status == "profiler_missing"
    assert refused.install == ("dotnet tool install --global dotnet-trace",)


def test_a_libtool_wrapper_resolves_to_its_libs_elf_and_profiles_it(
    tmp_path: Path, monkeypatch
) -> None:
    import repowise.core.evidence.profile_command as pc

    wrapper = tmp_path / "jq"
    wrapper.write_text(
        "#! /bin/bash\n"
        "# jq - temporary wrapper script for .libs/jq\n"
        "# Generated by libtool (GNU libtool) 2.4.7\n"
        "exec \"$(dirname \"$0\")/.libs/jq\" \"$@\"\n",
        encoding="utf-8",
    )
    elf = tmp_path / ".libs" / "jq"
    elf.parent.mkdir(parents=True)
    elf.write_bytes(_elf())
    monkeypatch.setattr(pc, "_libprofiler", lambda _p: Path("/usr/lib/libprofiler.so.0"))

    plan = plan_profile(
        ("./jq", "-n", "1+1"),
        repo_root=tmp_path,
        which=lambda name: f"/usr/bin/{name}" if name == "pprof" else None,
        imports=lambda *_: True,
        platform="linux",
    )

    assert isinstance(plan, ProfilePlan)
    assert (plan.language, plan.profiler, plan.workload) == ("native", "gperftools", "jq")
    assert plan.timed == (".libs/jq", "-n", "1+1")
    assert plan.run[4:] == plan.timed
    assert plan.convert == (
        "/usr/bin/pprof",
        "-proto",
        "-symbolize=local",
        str(elf),
        str(tmp_path / plan.scratch[0]),
    )

    # Wrappers that name their target through progdir/program resolve the same way.
    calc = tmp_path / "sub" / "calc"
    calc.parent.mkdir()
    calc.write_text(
        "#!/bin/sh\n"
        "# Generated by libtool (GNU libtool) 2.4.6\n"
        "progdir='.libs'\n"
        "program='calc'\n",
        encoding="utf-8",
    )
    calc_elf = calc.parent / ".libs" / "calc"
    calc_elf.parent.mkdir()
    calc_elf.write_bytes(_elf())
    via_which = plan_profile(
        ("calc", "--fast"),
        repo_root=tmp_path,
        which=lambda name: str(calc) if name == "calc" else f"/usr/bin/{name}",
        imports=lambda *_: True,
        platform="linux",
    )
    assert isinstance(via_which, ProfilePlan) and via_which.timed == ("sub/.libs/calc", "--fast")

    # Running `./calc` from a nested unit directory preserves `./` relative `.libs/calc` for cwd.
    nested_relative = plan_profile(
        ("./calc", "--fast"),
        repo_root=tmp_path,
        which=lambda name: str(calc) if name == "./calc" else f"/usr/bin/{name}",
        imports=lambda *_: True,
        platform="linux",
    )
    assert isinstance(nested_relative, ProfilePlan) and nested_relative.timed == (".libs/calc", "--fast")
    assert nested_relative.convert[3] == str(calc_elf)


def test_a_libtool_wrapper_refuses_missing_or_non_native_libs_target_naming_it(
    tmp_path: Path,
) -> None:
    wrapper = tmp_path / "calc"
    wrapper.write_text(
        "#! /bin/bash\n"
        "# calc - temporary wrapper script for .libs/calc\n"
        "# Generated by libtool (GNU libtool) 2.4.7\n",
        encoding="utf-8",
    )
    missing = plan_profile(
        ("./calc",), repo_root=tmp_path, which=lambda _n: None, imports=lambda *_: True, platform="linux"
    )
    assert isinstance(missing, ProfileRefusal) and (missing.status, missing.language) == ("unsupported", "native")
    assert ".libs/calc" in missing.message

    # A non-ELF or foreign-toolchain binary under .libs/ is still refused naming that path.
    target = tmp_path / ".libs" / "calc"
    target.parent.mkdir()
    target.write_bytes(b"#!/bin/sh\necho hi\n")
    script_target = plan_profile(
        ("./calc",), repo_root=tmp_path, which=lambda _n: None, imports=lambda *_: True, platform="linux"
    )
    assert isinstance(script_target, ProfileRefusal) and (script_target.status, script_target.language) == (
        "unsupported",
        "native",
    )
    assert ".libs/calc" in script_target.message

    target.write_bytes(_elf(tail=b"\xff Go buildinf:"))
    foreign = plan_profile(
        ("./calc",), repo_root=tmp_path, which=lambda _n: None, imports=lambda *_: True, platform="linux"
    )
    assert isinstance(foreign, ProfileRefusal) and (foreign.status, foreign.language) == ("unsupported", "native")
    assert ".libs/calc" in foreign.message

    # A plain shell script without libtool's header keeps the generic unsupported refusal.
    plain = tmp_path / "helper"
    plain.write_text("#!/bin/bash\nexec .libs/calc\n", encoding="utf-8")
    refused = plan_profile(
        ("./helper",), repo_root=tmp_path, which=lambda _n: None, imports=lambda *_: True, platform="linux"
    )
    assert isinstance(refused, ProfileRefusal) and refused.status == "unsupported" and refused.language is None
    assert "cannot tell what language runs `./helper`" in refused.message
    assert ".libs/calc" not in refused.message
