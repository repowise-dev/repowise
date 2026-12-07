"""``perf profile``: which profiler runs a typed command, and how.

:func:`plan_profile` reads the command a user or agent typed (an argv: one
program and its arguments) and returns a :class:`ProfilePlan`: the argv that
runs it under its language's profiler, where the profile lands, the clock it
samples, the workload class and name it is stored under, and the same command
without the profiler for ``perf measure`` to time. Or a :class:`ProfileRefusal`
that says why not and what to install or run instead. It runs nothing: what is
on ``PATH`` and what an interpreter imports come in as callables.

The recipes are ``evidence setup``'s (:mod:`.runtime_setup`):

- Python: pyinstrument in process (:func:`~.runtime_setup.pyinstrument_code`),
  the setup recipe, when the program is ``python script.py``, ``python -m mod``
  or a console script the repository's ``pyproject.toml`` declares; py-spy for
  any other Python command (``pytest``, an installed tool), or with
  ``profiler="py-spy"``. The choice follows the command's shape, never what
  happens to be installed, so one workload's runs keep one clock. pyinstrument
  samples the main thread alone, so a run it shows mostly waiting on an event
  loop or on work in flight (``asyncio.to_thread``, an executor) runs again
  under py-spy sampling every thread (:attr:`ProfilePlan.threads`), on the
  same wall clock.
- Go: ``go test`` with ``-cpuprofile``. ``go run`` and a built binary take no
  profiler flag.
- JavaScript: ``node --cpu-prof``.
- JVM: ``java`` under async-profiler (collapsed stacks with method signatures) when its
  ``asprof`` is on ``PATH``, else under JDK Flight Recorder, converted with
  ``jfr print`` (the text ``evidence add`` reads).
- Rust: ``cargo run``, ``cargo test``, ``cargo bench`` or a binary the
  checkout's ``target`` directory holds, under Linux ``perf record``; its
  ``perf script`` is folded into collapsed stacks whose frames name their
  file and line (:mod:`.perf_script_fold`).
- C and C++: a binary the checkout built (ELF, Linux), under gperftools'
  ``libprofiler`` (``LD_PRELOAD``, SIGPROF), symbolised by ``pprof -proto
  -symbolize=local`` into a pprof profile whose frames carry file, line and
  inlined functions. It needs no ``perf_event_open``, so it samples in a
  container or sandbox that blocks perf.
- .NET: ``dotnet <app>.dll`` (or ``dotnet exec``) launched by ``dotnet-trace
  collect``, which writes a speedscope export beside its trace.

Anything else is refused with the reason: a build tool's JVM (``mvn``,
``gradle``) has a recipe in ``evidence setup`` that the agent finishes,
``dotnet run`` and ``dotnet test`` start the program in a child process the
trace misses, and a launcher (``npm``, ``npx``) would profile itself too.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path, PurePath
from typing import Any

from .runtime_setup import (
    _LAUNCHERS,
    _MODULE,
    DOTNET_TRACE_INSTALL,
    FINE_INTERVAL_S,
    PROFILE_DIR,
    _slug,
    console_script_run,
    dotnet_trace_output,
    module_run,
    pyinstrument_code,
)

PYSPY = "py-spy"
PYINSTRUMENT = "pyinstrument"
#: What ``--profiler`` may name: the two Python profilers. Every other language has one.
PYTHON_PROFILERS = (PYSPY, PYINSTRUMENT)
#: py-spy exits 0 whatever the program did, so the program runs under this
#: one-line wrapper, which writes its exit code to the file named first. Blocked
#: in ``subprocess.call``, the wrapper is idle, and py-spy samples only busy
#: threads, so it adds its start-up samples alone (2 of 112 on a 1 s run); ``-I -S`` keeps
#: that start-up short (no site packages, no user paths).
EXIT_WRAPPER = (
    "import subprocess,sys;r=subprocess.call(sys.argv[2:]);"
    "open(sys.argv[1],'w').write(str(r));sys.exit(r)"
)
#: The wrapper of a py-spy run of every thread (``--idle``), where it is sampled at
#: every tick too: it writes its own process id after the exit code, so its samples
#: are dropped (:func:`fold_threads`).
THREADS_WRAPPER = (
    "import os,subprocess,sys;r=subprocess.call(sys.argv[2:]);"
    "open(sys.argv[1],'w').write(f'{r} {os.getpid()}');sys.exit(r)"
)
#: py-spy's name for a thread's profile in its speedscope output.
_SPY_THREAD = re.compile(r"Process (\d+) Thread (\d+)(?!\d)")
#: Shell words that make a single quoted command more than one program.
_SHELL_WORDS = re.compile(r"[|&;<>`]|\$\(")
_PYTHON = re.compile(r"python(\d+(\.\d+)*)?w?|py")
#: A word that reads as a subcommand (``build``, ``serve``), kept in the workload name.
_SUBCOMMAND = re.compile(r"[A-Za-z][\w:-]*")
#: Subcommand words kept in a default workload name: ``app build`` and
#: ``app serve`` keep separate histories; paths, flags and values do not split one.
_NAME_WORDS = 2
_TEST_RUNNERS = frozenset({"pytest", "py.test"})
#: Launcher options (``uv run``, ``poetry run``, ``pdm run``, ``hatch run``,
#: ``pipenv run``) whose value is the next word; every other option is a flag
#: (``--frozen``, ``--no-sync``). Ceiling: an option missing here reads as a
#: flag, so its value would read as the program and the command as py-spy's.
_LAUNCHER_VALUES = frozenset(
    {
        "--with",
        "--with-editable",
        "--with-requirements",
        "--project",
        "--directory",
        "--python",
        "-p",
        "--group",
        "--only-group",
        "--no-group",
        "--extra",
        "--no-extra",
        "--package",
        "--env-file",
        "--index",
        "--default-index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "-f",
        "--config-file",
        "--cache-dir",
        "--refresh-package",
        "--reinstall-package",
        "--upgrade-package",
        "-P",
        "--prerelease",
        "--resolution",
        "--exclude-newer",
        "--link-mode",
        "--python-platform",
        "--color",
        "--allow-insecure-host",
        "--isolated-group",
        "-e",
        "--env",
    }
)
#: Interpreter options whose value is the next word (``python -X importtime``).
_PYTHON_VALUES = frozenset({"-X", "-W", "--check-hash-based-pycs"})
_JS_LAUNCHERS = frozenset({"npm", "npx", "pnpm", "yarn", "deno", "tsx", "ts-node"})
#: Programs that start a JVM of their own before the program's: refused.
_JVM_LAUNCHERS = frozenset({"mvn", "mvnw", "gradle", "gradlew", "kotlin", "sbt"})
DOTNET_TRACE = "dotnet-trace"
ASPROF = "asprof"
JFR = "jfr"
PERF = "perf"
PPROF = "pprof"
#: gperftools' CPU profiler, preloaded into the program.
LIBPROFILER = "libprofiler.so"
#: Where distributions install ``libprofiler.so`` (Debian/Ubuntu multiarch, Fedora, source builds).
_LIB_DIRS = (
    "/usr/lib/x86_64-linux-gnu",
    "/usr/lib/aarch64-linux-gnu",
    "/usr/lib64",
    "/usr/lib",
    "/usr/local/lib",
)
#: SIGPROF rate: gperftools' default, and the ceiling a gVisor sandbox allows.
_GPERF_HZ = 100


@dataclass(frozen=True)
class ProfilePlan:
    """How to run one command under its profiler, and what to store it as."""

    language: str
    profiler: str
    #: The argv of the profiled run.
    run: tuple[str, ...]
    #: Repo-relative path the profile is written to (a directory for ``node``).
    profile: str
    input_format: str
    #: ``--value-kind`` for ``evidence add`` when the format does not say (py-spy).
    value_kind: str | None
    workload: str
    workload_class: str
    #: The command without the profiler: what the baseline times and the run stores.
    timed: tuple[str, ...]
    #: Where the py-spy wrapper writes the program's exit code; None otherwise.
    exit_file: str | None = None
    notes: tuple[str, ...] = ()
    #: Files the run writes besides the profile, removed before it (Go's test binary,
    #: a JFR recording, ``perf.data``).
    scratch: tuple[str, ...] = ()
    #: An argv run after the profiled run whose standard output is the profile:
    #: ``jfr print`` of the recording, ``perf script`` of ``perf.data``.
    convert: tuple[str, ...] = ()
    #: Whether *convert* writes ``perf script`` text, folded into collapsed stacks
    #: (:func:`~.perf_script_fold.fold_perf_script`) before it is stored.
    fold_perf_script: bool = False
    #: The argv of the profiled run sampling every 1 ms, writing the same profile:
    #: what ``perf profile`` repeats when a run is too short to rank at the
    #: default interval. pyinstrument only; empty otherwise.
    fine_run: tuple[str, ...] = ()
    #: The same command under py-spy sampling every thread, idle ones included
    #: (wall clock): what ``perf profile`` runs when the pyinstrument run, which
    #: samples the main thread alone, spent most of it waiting on an event loop
    #: or on work in flight elsewhere (:func:`~.profile_convert.handed_off_share`).
    #: A refusal when py-spy cannot run here; None when ``--profiler`` named one.
    threads: ProfilePlan | ProfileRefusal | None = None


@dataclass(frozen=True)
class ProfileRefusal:
    """Why a command cannot be profiled here, and what to do instead."""

    #: ``usage``, ``unsupported`` or ``profiler_missing``.
    status: str
    message: str
    #: Exact lines that install what is missing, when that is the reason.
    install: tuple[str, ...] = ()
    language: str | None = None


def command_tokens(
    tokens: Sequence[str], *, platform: str = sys.platform
) -> tuple[str, ...] | ProfileRefusal:
    """The argv to profile: *tokens* as typed after ``--``, or one quoted command split.

    One token holding shell syntax (``a | b``, ``a && b``, ``> out``) is
    refused: a profiler runs one program, and the shell would decide which.
    """
    if len(tokens) != 1:
        return tuple(tokens)
    if _SHELL_WORDS.search(tokens[0]):
        return ProfileRefusal(
            "usage",
            "the command holds shell syntax (a pipe, a chain or a redirect); a profiler runs one "
            "program: pass the program and its arguments after --",
        )
    try:
        split = tuple(_split_line(tokens[0], posix=platform != "win32"))
    except ValueError as exc:
        return ProfileRefusal("usage", f"could not split the command: {exc}")
    return split or ProfileRefusal("usage", "name the command to profile after --")


def _split_line(line: str, *, posix: bool) -> list[str]:
    """Words of *line*; on Windows a backslash is a path separator, never an escape."""
    if posix:
        return shlex.split(line, posix=True)
    words = shlex.split(line, posix=False)
    return [w[1:-1] if len(w) > 1 and w[0] == w[-1] and w[0] in "'\"" else w for w in words]


def _split_launcher(tokens: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(uv run --project x, rest)``: a Python environment launcher and its options, then the rest."""
    if tuple(tokens[:2]) not in _LAUNCHERS:
        return (), tokens
    prefix, rest = list(tokens[:2]), list(tokens[2:])
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        prefix.append(option)
        if option in _LAUNCHER_VALUES and rest:
            prefix.append(rest.pop(0))
    return tuple(prefix), tuple(rest)


def program_name(program: str) -> str:
    """``python`` for ``C:\\venv\\Scripts\\python.exe``: the program's base name, lower case, no Windows suffix."""
    name = PurePath(program.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    return name


def _name_words(args: Sequence[str]) -> list[str]:
    """The leading subcommand words of *args*, up to :data:`_NAME_WORDS`."""
    words: list[str] = []
    for arg in args:
        if len(words) == _NAME_WORDS or not _SUBCOMMAND.fullmatch(arg):
            break
        words.append(arg)
    return words


def _posix(path: str) -> str:
    return path.replace("\\", "/")


def plan_profile(
    tokens: Sequence[str],
    *,
    repo_root: Path,
    which: Callable[[str], str | None],
    imports: Callable[[Sequence[str], str], bool],
    console_scripts: Mapping[str, tuple[str, str | None]] = {},
    profiler: str | None = None,
    workload: str | None = None,
    workload_class: str | None = None,
    platform: str = sys.platform,
    is_root: bool = False,
) -> ProfilePlan | ProfileRefusal:
    """How to profile *tokens* (an argv), or why it cannot be done here.

    *which* resolves a program on ``PATH``; *imports(launcher, module)* says
    whether ``<launcher> -c "import module"`` works; *console_scripts* are the
    repository root's own (``name -> (module, function)``). *profiler* forces
    one of :data:`PYTHON_PROFILERS` for a Python command. *workload* and
    *workload_class* replace the defaults read off the command.
    """
    tokens = tuple(tokens)
    prefix, rest = _split_launcher(tokens)
    if not rest:
        return ProfileRefusal("usage", "name the program to profile after --")
    name = program_name(rest[0])
    if profiler is not None and profiler not in PYTHON_PROFILERS:
        return ProfileRefusal("usage", f"--profiler takes {' or '.join(PYTHON_PROFILERS)}")
    language = _language(prefix, rest, name, console_scripts, which, repo_root)
    if language == "go":
        plan = _go_plan(rest, repo_root)
    elif language == "node":
        plan = _node_plan(rest, repo_root)
    elif language == "bun":
        plan = _bun_plan(rest, repo_root)
    elif language == "jvm":
        plan = _jvm_plan(rest, repo_root, which, platform)
    elif language == "rust":
        plan = _rust_plan(rest, name, repo_root, which, platform)
    elif language == "native":
        plan = _libtool_plan(rest, name, repo_root, which, platform) or _native_plan(
            rest, name, repo_root, which, platform
        )
    elif language == "dotnet":
        plan = _dotnet_plan(rest, repo_root, which)
    elif language == "python":
        plan = _python_plan(
            prefix,
            rest,
            name,
            repo_root,
            which=which,
            imports=imports,
            console_scripts=console_scripts,
            profiler=profiler,
            platform=platform,
            is_root=is_root,
        )
    else:
        libtool = None if prefix else _libtool_plan(rest, name, repo_root, which, platform)
        plan = libtool if libtool is not None else _unsupported(rest, name)
    if isinstance(plan, ProfileRefusal):
        return plan
    if profiler is not None and plan.language != "python":
        return ProfileRefusal("usage", "--profiler applies to a Python command only")
    return _named(plan, workload, workload_class)


def _language(
    prefix: tuple[str, ...],
    rest: tuple[str, ...],
    name: str,
    console_scripts: Mapping[str, tuple[str, str | None]],
    which: Callable[[str], str | None],
    repo_root: Path,
) -> str | None:
    """``python``, ``go``, ``node``, ``bun``, ``jvm``, ``rust``, ``native`` (C or C++) or
    ``dotnet`` for the program *rest* starts, or None when unknown."""
    if prefix or _PYTHON.fullmatch(name) or name in _TEST_RUNNERS or name in console_scripts:
        return "python"
    if name in ("go", "node", "bun"):
        return name
    if name == "java":
        return "jvm"
    if name == "cargo":
        return "rust"
    if name == "dotnet":
        return "dotnet"
    if name.endswith(".py"):
        return "python"
    return _resolved_language(rest[0], which, repo_root)


_LIBTOOL_HEADER = re.compile(rb"^[ \t]*#[ \t]*Generated by libtool\b", re.MULTILINE)
_LIBTOOL_LIBS_PATH = re.compile(r"(?:^|[\s/'\"`])\.libs/([\w.+-]+(?:/[\w.+-]+)*)")
_LIBTOOL_PROGRAM = re.compile(r"""^[ \t]*program=['"]?([\w.+-]+)['"]?(?:\s|#|$)""", re.MULTILINE)
_LIBTOOL_HEAD_BYTES = 8192


def _find_program(program: str, which: Callable[[str], str | None], repo_root: Path) -> Path | None:
    """Resolve *program* on ``PATH`` or, when it names a path, relative to *repo_root*."""
    found = which(program)
    if found:
        return Path(found)
    if "/" in program or "\\" in program:
        candidate = repo_root / program
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            return None
    return None


def _libtool_target(wrapper: Path) -> Path | None:
    """The binary under ``.libs/`` named by a GNU libtool wrapper script, or None."""
    try:
        with wrapper.open("rb") as f:
            head = f.read(_LIBTOOL_HEAD_BYTES)
    except OSError:
        return None
    lines = head.splitlines()
    if not lines or not lines[0].startswith(b"#!"):
        return None
    header = b"\n".join(lines[:20])
    if not _LIBTOOL_HEADER.search(header):
        return None
    text = head.decode("utf-8", "replace")
    match = _LIBTOOL_LIBS_PATH.search(text)
    if match is None:
        match = _LIBTOOL_PROGRAM.search(text)
    rel = match.group(1) if match else wrapper.name
    if ".." in PurePath(rel).parts:
        return None
    return wrapper.parent / ".libs" / rel


def _display_path(target: Path, repo_root: Path) -> str:
    """Repo-relative POSIX path for *target* when inside *repo_root*, else POSIX path."""
    try:
        return target.resolve().relative_to(repo_root.resolve()).as_posix()
    except (OSError, ValueError):
        return target.as_posix()


def _libtool_command_arg(program: str, wrapper: Path, target: Path, repo_root: Path) -> str:
    """Invocation path for *target* preserving *program*'s directory prefix when it has one."""
    if "/" in program or "\\" in program:
        rel = target.relative_to(wrapper.parent / ".libs").as_posix()
        head, _sep, _tail = program.replace("\\", "/").rpartition("/")
        return f".libs/{rel}" if head == "." else f"{head}/.libs/{rel}"
    return _display_path(target, repo_root)


def _libtool_plan(
    rest: tuple[str, ...],
    name: str,
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
) -> ProfilePlan | ProfileRefusal | None:
    """Resolve a libtool wrapper script to its ``.libs/`` ELF binary, or refuse naming it."""
    path = _find_program(rest[0], which, repo_root)
    if path is None:
        return None
    target = _libtool_target(path)
    if target is None:
        return None
    display = _display_path(target, repo_root)
    if not target.is_file():
        return ProfileRefusal(
            "unsupported",
            f"`{rest[0]}` is a libtool wrapper for `{display}`, which was not found; "
            f"build it first, then run `repowise perf profile -- {display}`",
            language="native",
        )
    first = _first_line(target)
    if not (first and first.startswith(b"\x7fELF") and _native_built(target, repo_root)):
        return ProfileRefusal(
            "unsupported",
            f"`{rest[0]}` is a libtool wrapper for `{display}`, which is not a C or C++ "
            f"binary built in this checkout; build `{display}` and run "
            f"`repowise perf profile -- {display}`",
            language="native",
        )
    cmd_arg = _libtool_command_arg(rest[0], path, target, repo_root)
    return _native_plan(
        (cmd_arg, *rest[1:]),
        name,
        repo_root,
        which,
        platform,
        resolved_binary=target,
    )


def _resolved_language(
    program: str, which: Callable[[str], str | None], repo_root: Path
) -> str | None:
    """``python`` for an installed Python tool: a venv launcher on Windows, a ``python``
    shebang elsewhere; ``rust`` for a binary cargo built in the checkout's ``target``;
    ``native`` for another ELF binary the checkout holds that no Go or Rust
    toolchain built (:func:`_native_built`), or a libtool wrapper whose ``.libs/``
    target is one."""
    path = _find_program(program, which, repo_root)
    if path is None:
        return None
    # A Windows venv's console scripts are .exe launchers beside python.exe.
    if path.suffix.lower() == ".exe" and (path.parent / "python.exe").is_file():
        return "python"
    first = _first_line(path)
    if first is None:
        return None
    if first.startswith(b"#!"):
        if b"python" in first:
            return "python"
        target = _libtool_target(path)
        if target is not None:
            target_first = _first_line(target)
            if target_first and target_first.startswith(b"\x7fELF") and _native_built(target, repo_root):
                return "native"
        return None
    # A compiled binary (no shebang) under the checkout's cargo ``target`` directory.
    if _cargo_built(path, repo_root):
        return "rust"
    return "native" if first.startswith(b"\x7fELF") and _native_built(path, repo_root) else None


def _first_line(path: Path) -> bytes | None:
    try:
        with path.open("rb") as f:
            return f.readline(256)
    except OSError:
        return None


def _python_shebang(program: str, which: Callable[[str], str | None]) -> tuple[str, str] | None:
    """``(script, interpreter)`` for a program on ``PATH`` that a ``python`` shebang runs.

    An installed tool's entry script (aws-cli's ``bin/aws``) or a launcher pip
    wrote: running it with that interpreter in process is ``python script``.
    ``#!/usr/bin/env python3`` names ``python3``, resolved on ``PATH`` as the
    shell would.
    """
    found = which(program)
    first = _first_line(Path(found)) if found and _safe_literal(found) else None
    interpreter = _shebang_python(first) if found and first else None
    return (_posix(found), interpreter) if found and interpreter else None


def _shebang_python(first: bytes) -> str | None:
    """The Python interpreter a ``#!`` line names, else None.

    Only a bare interpreter, or one ``env`` finds: a line with interpreter
    options (``-E``, ``-O``) runs a program the in-process recipe would not, so
    it is left to py-spy, which runs the script as its shebang says.
    """
    if not first.startswith(b"#!"):
        return None
    words = first[2:].decode("utf-8", "replace").split()
    if len(words) == 2 and PurePath(words[0]).name == "env":
        words = words[1:]
    return words[0] if len(words) == 1 and _PYTHON.fullmatch(PurePath(words[0]).name) else None


def _unsupported(rest: tuple[str, ...], name: str) -> ProfileRefusal:
    if name in _JS_LAUNCHERS:
        return ProfileRefusal(
            "unsupported",
            f"{name} starts its own process before yours, so its profile would hold the launcher "
            "too: profile the node command it runs (repowise perf profile -- node <script> ...); "
            "node 22.18 or later and bun run a TypeScript script as it is",
            language="node",
        )
    if name in _JVM_LAUNCHERS:
        return ProfileRefusal(
            "unsupported",
            f"{name} starts a JVM of its own before your program's, so its profile would hold the "
            "build tool too: profile the java command your program runs (repowise perf profile -- "
            "java -cp <classpath> <MainClass> ...), or run `repowise evidence setup` for the "
            "JDK Flight Recorder recipe a build's own JVM takes",
            language="jvm",
        )
    return ProfileRefusal(
        "unsupported",
        f"repowise cannot tell what language runs `{rest[0]}`. It profiles Python, Go (go test), "
        "node, java, Rust (cargo run, cargo test, cargo bench or a binary in the checkout's "
        "target directory) and C or C++ (a Linux binary built in the checkout) commands; for another program, record a profile with its own "
        "profiler and store it with `repowise evidence add` (formats: docs/architecture/runtime-evidence.md)",
    )


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------


def _python_shape(
    rest: tuple[str, ...],
    name: str,
    console_scripts: Mapping[str, tuple[str, str | None]],
) -> tuple[str | None, list[str], str | None]:
    """``(run_code, head words, class)``: the in-process code that runs *rest*
    (None when only py-spy can), the workload name's head, and a class the
    command implies (tests), else None."""
    args = list(rest[1:])
    if _PYTHON.fullmatch(name):
        return _interpreter_shape(args)
    if name in _TEST_RUNNERS:
        return None, [name], _python_test_class("pytest", args)
    if name in console_scripts:
        module, function = console_scripts[name]
        return console_script_run(name, module, function), [name, *_name_words(args)], None
    return None, [name, *_name_words(args)], None


def _interpreter_shape(args: list[str]) -> tuple[str | None, list[str], str | None]:
    """:func:`_python_shape` for ``python ARGS``: ``-m module`` or a script run in
    process, anything else (``-c``, interpreter options) by py-spy alone. The
    class is read past interpreter options, so ``python -I -m pytest`` is a test run."""
    options = _interpreter_options(args)
    if options:
        _run, head, cls = _interpreter_shape(args[options:])
        return None, head, cls
    if args[:1] == ["-m"] and len(args) > 1 and _MODULE.fullmatch(args[1]):
        module, after = args[1], args[2:]
        return (
            module_run(module),
            ["python", "-m", module, *_name_words(after)],
            _python_test_class(module, after),
        )
    if not (args and args[0].endswith(".py") and _safe_literal(args[0])):
        return None, ["python", *_name_words(args)], None
    script, after = _posix(args[0]), args[1:]
    tests = PurePath(script).name == "manage.py" and after[:1] == ["test"]
    return (
        _script_run(script),
        ["python", script, *_name_words(after)],
        "unit_test" if tests else None,
    )


def _script_run(script: str) -> str:
    """What runs ``python script`` in process, its arguments read from ``sys.argv[1:]``."""
    return (
        f"sys.argv=['{script}']+sys.argv[1:];"
        f"sys.path[0]=os.path.dirname(os.path.abspath('{script}'));"
        f"import runpy;runpy.run_path('{script}',run_name='__main__')"
    )


def _interpreter_options(args: Sequence[str]) -> int:
    """How many leading words of *args* are interpreter options (``-I``, ``-X importtime``)."""
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] not in ("-m", "-c", "-"):
        i += 2 if args[i] in _PYTHON_VALUES else 1
    return min(i, len(args))


def _python_test_class(module: str, args: Sequence[str]) -> str | None:
    if module == "pytest":
        return "benchmark" if "--benchmark-only" in args else "unit_test"
    return "unit_test" if module == "unittest" else None


def _safe_literal(text: str) -> bool:
    """Whether *text* can sit inside the recipe's single-quoted literals as written."""
    return not re.search(r"['\"\\\n]", _posix(text))


def _python_plan(
    prefix: tuple[str, ...],
    rest: tuple[str, ...],
    name: str,
    repo_root: Path,
    *,
    which: Callable[[str], str | None],
    imports: Callable[[Sequence[str], str], bool],
    console_scripts: Mapping[str, tuple[str, str | None]],
    profiler: str | None,
    platform: str,
    is_root: bool,
) -> ProfilePlan | ProfileRefusal:
    run_code, head, cls = _python_shape(rest, name, console_scripts)
    interpreter = None
    if (
        run_code is None
        and not prefix
        and not _PYTHON.fullmatch(name)
        and name not in _TEST_RUNNERS
    ):
        shebang = _python_shebang(rest[0], which)
        if shebang is not None:
            run_code, interpreter = _script_run(shebang[0]), shebang[1]
    chosen = profiler or (PYINSTRUMENT if run_code else PYSPY)
    # Only the in-process recipe sees pytest's own process alone: py-spy follows
    # the workers (--subprocesses).
    workers = _xdist_workers(rest, name, repo_root) if chosen == PYINSTRUMENT else None
    notes: tuple[str, ...] = ()
    if workers is not None:
        if workers.typed:
            return _xdist_refusal(prefix, rest, workers)
        # -n from the config's addopts: one process for this run, so its profile holds the tests.
        rest = _with_serial(rest)
        notes = (
            f"pytest-xdist runs the tests in worker processes ({workers.option} in "
            f"{workers.config}'s addopts), whose work a profile of pytest's own process never "
            "holds: profiling and timing with -n0, one process",
        )
    base = ProfilePlan(
        language="python",
        profiler=chosen,
        run=(),
        profile="",
        input_format="speedscope",
        value_kind=None,
        workload=" ".join(head),
        workload_class=cls or "entry_point",
        timed=(*prefix, *rest),
        notes=notes,
    )
    if chosen == PYINSTRUMENT:
        plan = _pyinstrument_plan(
            base, prefix, rest, name, run_code, repo_root, imports, which, interpreter
        )
        return _with_threads(plan, base, profiler, repo_root, which, platform, is_root)
    return _pyspy_plan(base, repo_root, which, platform, is_root)


def _with_threads(
    plan: ProfilePlan | ProfileRefusal,
    base: ProfilePlan,
    profiler: str | None,
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
    is_root: bool,
) -> ProfilePlan | ProfileRefusal:
    """*plan* (pyinstrument's) with py-spy's plan of every thread (:attr:`ProfilePlan.threads`),
    unless ``--profiler`` named one."""
    if profiler is not None or isinstance(plan, ProfileRefusal):
        return plan
    spy = replace(base, profiler=PYSPY)
    threads = _pyspy_plan(spy, repo_root, which, platform, is_root, idle=True)
    return replace(plan, threads=threads)


@dataclass(frozen=True)
class _Workers:
    """pytest-xdist worker processes a pytest run would start."""

    #: The option as written (``-n auto``).
    option: str
    #: Typed on the command line, not read from a config's ``addopts``.
    typed: bool
    #: The config file whose ``addopts`` holds it, when not typed.
    config: str = ""


#: pytest-xdist's worker-count option, spelled ``-n 4``, ``-n4``, ``--numprocesses=4``.
_XDIST_N = re.compile(r"-n(?P<v>\S+)|--numprocesses=(?P<eq>\S+)")


def _xdist_workers(rest: tuple[str, ...], name: str, repo_root: Path) -> _Workers | None:
    """The xdist workers a pytest command (``pytest ...``, ``python -m pytest ...``)
    would start: the last ``-n`` of the repository root's pytest ``addopts``
    (:data:`~repowise.core.pytest_roots.PYTEST_CONFIG_SECTIONS`, pytest's
    precedence) then of the command, unless it is ``0`` or the command turns
    xdist off (``-p no:xdist``) or only collects. Words after ``--`` are paths.
    A command naming its own config (``-c``) is left as typed. Ceiling:
    ``PYTEST_ADDOPTS`` and a config pytest finds below the root (its rootdir
    follows the test paths) are not read."""
    args = _pytest_args(rest, name)
    if args is None:
        return None
    args = args[: args.index("--")] if "--" in args else args
    if _xdist_off(args) or {"-c", "--config-file", "--collect-only", "--co"} & {
        a.split("=", 1)[0] for a in args
    }:
        return None
    config, configured = _pytest_addopts(repo_root)
    typed = _last_workers(args)
    option = typed or _last_workers(configured)
    if option is None or _is_zero(option[1]):
        return None
    return _Workers(" ".join(option[0]), typed is not None, config if typed is None else "")


def _pytest_args(rest: tuple[str, ...], name: str) -> list[str] | None:
    """The arguments pytest gets, for ``pytest ARGS`` or ``python [options] -m pytest ARGS``."""
    if name in _TEST_RUNNERS:
        return list(rest[1:])
    if not _PYTHON.fullmatch(name):
        return None
    args = list(rest[1:])
    at = _interpreter_options(args)
    return args[at + 2 :] if args[at : at + 2] == ["-m", "pytest"] else None


def _xdist_off(args: Sequence[str]) -> bool:
    """``-p no:xdist`` (or ``-pno:xdist``) among *args*."""
    return any(
        (a == "no:xdist" and i > 0 and args[i - 1] == "-p") or a == "-pno:xdist"
        for i, a in enumerate(args)
    )


def _is_zero(value: str) -> bool:
    """A worker count xdist reads as none (``0``, ``00``, ``=0``)."""
    return value.lstrip("=").isdigit() and int(value.lstrip("=")) == 0


def _with_serial(rest: tuple[str, ...]) -> tuple[str, ...]:
    """*rest* with ``-n0`` added before a ``--`` (after it a word is a path)."""
    if "--" in rest:
        at = rest.index("--")
        return (*rest[:at], "-n0", *rest[at:])
    return (*rest, "-n0")


def _last_workers(args: Sequence[str]) -> tuple[tuple[str, ...], str] | None:
    """The last worker-count option in *args*, as written, with its value."""
    found = None
    for i, arg in enumerate(args):
        if arg in ("-n", "--numprocesses") and i + 1 < len(args):
            found = ((arg, args[i + 1]), args[i + 1])
        elif match := _XDIST_N.fullmatch(arg):
            found = ((arg,), match.group("v") or match.group("eq"))
    return found


def _pytest_addopts(repo_root: Path) -> tuple[str, list[str]]:
    """The repository root's pytest config pytest would use and its ``addopts`` words."""
    import tomllib

    from repowise.core.pytest_roots import PYTEST_CONFIG_SECTIONS, pytest_options

    found = _pytest_toml_addopts(repo_root)
    if found is not None:
        return found
    for config, _section in PYTEST_CONFIG_SECTIONS:
        try:
            text = (repo_root / config).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        options = pytest_options(config, text)
        if config == "pyproject.toml" and options is None:
            # pytest 9's native table: [tool.pytest] addopts = [...]
            try:
                native = tomllib.loads(text).get("tool", {}).get("pytest", {})
            except tomllib.TOMLDecodeError:
                native = {}
            options = native if isinstance(native, dict) and "addopts" in native else None
        if options is None:
            continue
        return config, _words(options.get("addopts"))
    return "", []


def _pytest_toml_addopts(repo_root: Path) -> tuple[str, list[str]] | None:
    """pytest 9's ``pytest.toml`` or ``.pytest.toml`` (read before every other
    config; the table is ``[pytest]``) and its ``addopts`` words, if one is there."""
    import tomllib

    for config in ("pytest.toml", ".pytest.toml"):
        try:
            table = tomllib.loads((repo_root / config).read_text(encoding="utf-8")).get("pytest")
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
            continue
        if isinstance(table, dict):
            return config, _words(table.get("addopts"))
    return None


def _words(addopts: object) -> list[str]:
    """An ``addopts`` value's words: a TOML list as it is, a string split like a shell."""
    if isinstance(addopts, list):
        return [str(word) for word in addopts]
    try:
        return shlex.split(str(addopts or ""))
    except ValueError:
        return []


def _xdist_refusal(
    prefix: tuple[str, ...], rest: tuple[str, ...], workers: _Workers
) -> ProfileRefusal:
    """Refuse a pytest command whose own ``-n`` starts xdist workers, with the line to run."""
    args, out, skip = list(rest), [], 0
    for i, arg in enumerate(args):
        if arg == "--":
            out.append("-n0")
            out.extend(args[i:])
            break
        if skip:
            skip -= 1
            continue
        if arg in ("-n", "--numprocesses") and i + 1 < len(args):
            skip = 1
            continue
        if _XDIST_N.fullmatch(arg):
            continue
        out.append(arg)
    else:
        out.append("-n0")
    line = stored_command((*prefix, *out))
    return ProfileRefusal(
        "usage",
        f"pytest-xdist runs these tests in worker processes ({workers.option}), whose work a "
        "profile of pytest's own process never holds; profile them in one process: "
        f"repowise perf profile -- {line}",
        language="python",
    )


def _pyinstrument_plan(
    base: ProfilePlan,
    prefix: tuple[str, ...],
    rest: tuple[str, ...],
    name: str,
    run_code: str | None,
    repo_root: Path,
    imports: Callable[[Sequence[str], str], bool],
    which: Callable[[str], str | None],
    interpreter: str | None = None,
) -> ProfilePlan | ProfileRefusal:
    if run_code is None:
        return ProfileRefusal(
            "usage",
            "pyinstrument runs `python script.py`, `python -m module` or one of this "
            "repository's console scripts in process; profile this command with py-spy",
            language="python",
        )
    # The interpreter that runs the program: the one typed, else its shebang's,
    # else the launcher's (or PATH's) python, the one `evidence setup` installs
    # pyinstrument into.
    launcher = (*prefix, rest[0] if _PYTHON.fullmatch(name) else interpreter or "python")
    if not imports(launcher, PYINSTRUMENT):
        python = " ".join(launcher)
        install = [f"{python} -m pip install {PYINSTRUMENT}"]
        if prefix[:2] == ("uv", "run"):
            install = [f"uv pip install {PYINSTRUMENT}"]
        other = (
            " (or profile with py-spy, which is on PATH: --profiler py-spy)" if which(PYSPY) else ""
        )
        return ProfileRefusal(
            "profiler_missing",
            f"pyinstrument is not installed where `{python}` runs; install it there, then run "
            f"this again{other}",
            install=tuple(install),
            language="python",
        )
    profile = f"{PROFILE_DIR}/{_slug(base.workload)}.speedscope.json"
    out = _posix(str(repo_root / profile))
    if not _safe_literal(out):
        return ProfileRefusal(
            "usage",
            "the checkout's path holds a quote or backslash the pyinstrument recipe cannot "
            "carry; profile with --profiler py-spy",
            language="python",
        )
    args = rest[1 + _code_skip(name, rest) :]
    run = (*launcher, "-c", pyinstrument_code(out, run_code), *args)
    fine = (*launcher, "-c", pyinstrument_code(out, run_code, interval=FINE_INTERVAL_S), *args)
    return replace(base, run=run, profile=profile, fine_run=fine)


def _code_skip(name: str, rest: tuple[str, ...]) -> int:
    """How many words after the program the in-process code replaces: ``-m mod`` or the script."""
    if not _PYTHON.fullmatch(name):
        return 0
    return 2 if rest[1:2] == ("-m",) else 1


def _pyspy_plan(
    base: ProfilePlan,
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
    is_root: bool,
    *,
    idle: bool = False,
) -> ProfilePlan | ProfileRefusal:
    """py-spy's plan; *idle* samples every thread, waiting ones included (``--idle``),
    so the profile times the wall clock."""
    if not which(PYSPY):
        return ProfileRefusal(
            "profiler_missing",
            "py-spy is not on PATH; install it, then run this again",
            install=("python -m pip install py-spy",),
            language="python",
        )
    if platform == "darwin" and not is_root:
        return ProfileRefusal(
            "profiler_missing",
            "py-spy needs root on macOS to read another process: run this with sudo, or profile "
            "in process with --profiler pyinstrument",
            language="python",
        )
    profile = f"{PROFILE_DIR}/{_slug(base.workload)}.speedscope.json"
    exit_file = str(repo_root / PROFILE_DIR / f"{_slug(base.workload)}.{os.getpid()}.exit")
    run = (
        PYSPY,
        "record",
        "--format",
        "speedscope",
        "--full-filenames",
        "--subprocesses",
        *(("--idle",) if idle else ()),
        "--rate",
        "100",
        "-o",
        str(repo_root / profile),
        "--",
        sys.executable,
        "-I",
        "-S",
        "-c",
        THREADS_WRAPPER if idle else EXIT_WRAPPER,
        exit_file,
        which(base.timed[0]) or base.timed[0],
        *base.timed[1:],
    )
    # py-spy samples threads it judges busy: on-CPU time (architecture/runtime-evidence.md, Python
    # example); with --idle every thread at every tick: wall-clock time.
    value_kind = "wall" if idle else "cpu"
    return replace(base, run=run, profile=profile, value_kind=value_kind, exit_file=exit_file)


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------


def _go_plan(rest: tuple[str, ...], repo_root: Path) -> ProfilePlan | ProfileRefusal:
    sub = rest[1] if len(rest) > 1 else ""
    if sub != "test":
        return ProfileRefusal(
            "unsupported",
            f"`go {sub}` takes no profiler flag. Profile the program through a test or benchmark "
            "that runs its real work (repowise perf profile --class entry_point -- go test -run "
            "TestX ./pkg), or have the program call runtime/pprof.StartCPUProfile. A server: "
            "repowise evidence setup gives the line that records it under load through net/http/pprof",
            language="go",
        )
    args = rest[2:]
    if any("..." in a for a in args):
        return ProfileRefusal(
            "usage",
            "go test writes a CPU profile for one package only: name one package, not ./...",
            language="go",
        )
    if any(re.match(r"-{1,2}(test\.)?(cpuprofile|o)(=|$)", a) for a in args):
        return ProfileRefusal(
            "usage", "leave out -cpuprofile and -o: perf profile adds them", language="go"
        )
    bench = any(re.match(r"-{1,2}bench(=|$)", a) for a in args)
    packages = _go_packages(args)
    if len(packages) > 1:
        return ProfileRefusal(
            "usage",
            "go test writes a CPU profile for one package only: name one package",
            language="go",
        )
    head = f"go {'bench' if bench else 'test'} {packages[0] if packages else '.'}"
    profile = f"{PROFILE_DIR}/{_slug(head)}.pprof"
    binary = f"{PROFILE_DIR}/{_slug(head)}.test"
    run = (*rest[:2], f"-cpuprofile={repo_root / profile}", f"-o={repo_root / binary}", *args)
    return ProfilePlan(
        language="go",
        profiler="go test -cpuprofile",
        run=run,
        profile=profile,
        input_format="pprof",
        value_kind=None,
        workload=head,
        workload_class="benchmark" if bench else "unit_test",
        timed=(*rest[:2], *_go_timed_flags(args, bench), *args),
        scratch=(binary,),
    )


#: ``go test`` and test-binary flags whose value is the next word (``-run TestX``).
_GO_VALUES = frozenset(
    {
        "run",
        "bench",
        "benchtime",
        "count",
        "cpu",
        "timeout",
        "tags",
        "parallel",
        "skip",
        "coverprofile",
        "covermode",
        "coverpkg",
        "memprofile",
        "blockprofile",
        "mutexprofile",
        "trace",
        "outputdir",
        "exec",
        "ldflags",
        "gcflags",
        "asmflags",
        "mod",
        "modfile",
        "p",
        "fuzz",
        "fuzztime",
        "list",
        "shuffle",
        "vet",
        "C",
        "pkgdir",
        "toolexec",
        "overlay",
    }
)


def _go_packages(args: Sequence[str]) -> list[str]:
    """The package arguments of ``go test ARGS``: words that are no flag or flag value, up to ``-args``."""
    packages: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg == "-args":
            break
        elif arg.startswith("-"):
            name = arg.lstrip("-")
            skip = "=" not in name and name.removeprefix("test.") in _GO_VALUES
        else:
            packages.append(arg)
    return packages


def _go_timed_flags(args: Sequence[str], bench: bool) -> list[str]:
    """Flags the timed ``go test`` adds: ``-count=1``, since go's test cache
    would time a cached result, and ``-benchtime=10x`` for benchmarks, which
    otherwise run about a second each whatever one call costs (as ``evidence
    setup``'s timed line)."""
    flags = []
    if not any(re.match(r"-{1,2}count(=|$)", a) for a in args):
        flags.append("-count=1")
    if bench and not any(re.match(r"-{1,2}benchtime(=|$)", a) for a in args):
        flags.append("-benchtime=10x")
    return flags


# ---------------------------------------------------------------------------
# JavaScript
# ---------------------------------------------------------------------------


def _node_plan(rest: tuple[str, ...], repo_root: Path) -> ProfilePlan | ProfileRefusal:
    args = rest[1:]
    if any(a.startswith("--cpu-prof") for a in args):
        return ProfileRefusal(
            "usage", "leave out --cpu-prof: perf profile adds it", language="node"
        )
    script = next((a for a in args if not a.startswith("-")), None)
    words = [_posix(script), *_name_words(args[args.index(script) + 1 :])] if script else []
    head = " ".join(["node", *words])
    # A directory: every process and worker thread writes its own file there,
    # and ``evidence add`` merges them into one run.
    profile = f"{PROFILE_DIR}/{_slug(head)}"
    run = (rest[0], "--cpu-prof", f"--cpu-prof-dir={repo_root / profile}", *args)
    return ProfilePlan(
        language="node",
        profiler="node --cpu-prof",
        run=run,
        profile=profile,
        input_format="cpuprofile",
        value_kind=None,
        workload=head,
        workload_class="unit_test" if "--test" in args else "entry_point",
        timed=rest,
    )


#: ``bun`` options whose value is the next word (``--preload setup.ts``).
_BUN_VALUES = frozenset({
    "-r", "--preload", "--require", "--import", "--cwd", "-c", "--config", "--env-file",
    "--tsconfig-override", "-d", "--define", "-l", "--loader", "--conditions", "--main-fields",
    "--extension-order", "--port", "--console-depth", "--title", "--dns-result-order",
    "--jsx-factory", "--jsx-fragment", "--jsx-import-source", "--jsx-runtime",
})


def _bun_words(args: Sequence[str]) -> list[str]:
    """The words of ``bun ARGS`` that are not options or an option's value."""
    words: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg.startswith("-"):
            skip = arg in _BUN_VALUES
        else:
            words.append(arg)
    return words


#: Files ``bun`` runs itself, TypeScript included.
_BUN_SCRIPTS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")


def _bun_plan(rest: tuple[str, ...], repo_root: Path) -> ProfilePlan | ProfileRefusal:
    """``bun [run] <script>`` under ``bun --cpu-prof``.

    Bun runs TypeScript itself and writes each function where it starts in the
    ``.ts`` file, which ``evidence add`` checks against the index before it
    joins (``profile_convert.accept_source_positions``). ``bun test`` and a
    package script are refused: the first writes no profile, the second runs
    its command in another process.
    """
    args = rest[1:]
    if any(a.startswith("--cpu-prof") for a in args):
        return ProfileRefusal("usage", "leave out --cpu-prof: perf profile adds it", language="bun")
    words = _bun_words(args)
    script = words[1] if words[:1] == ["run"] and len(words) > 1 else next(iter(words), None)
    if script is None or not script.lower().endswith(_BUN_SCRIPTS):
        return ProfileRefusal(
            "unsupported",
            "bun writes a CPU profile only of a script it runs itself (`bun test` writes none, "
            "and a package script runs in another process): profile a script that runs the code: "
            "repowise perf profile -- bun <script>.ts",
            language="bun",
        )
    head = " ".join(["bun", _posix(script), *_name_words(args[args.index(script) + 1 :])])
    profile = f"{PROFILE_DIR}/{_slug(head)}"
    run = (rest[0], "--cpu-prof", f"--cpu-prof-dir={repo_root / profile}", *args)
    return ProfilePlan(
        language="bun",
        profiler="bun --cpu-prof",
        run=run,
        profile=profile,
        input_format="cpuprofile",
        value_kind=None,
        workload=head,
        workload_class="entry_point",
        timed=rest,
    )


# ---------------------------------------------------------------------------
# JVM
# ---------------------------------------------------------------------------

#: ``java`` options whose value is the next word (``-cp lib.jar``).
_JAVA_VALUES = frozenset(
    {
        "-cp",
        "-classpath",
        "--class-path",
        "-p",
        "--module-path",
        "--upgrade-module-path",
        "--add-modules",
        "--limit-modules",
        "--add-reads",
        "--add-exports",
        "--add-opens",
        "--patch-module",
        "--source",
    }
)
#: Options that start a recorder or agent of their own, which would clash with ours.
_JAVA_PROFILING = re.compile(r"-XX:\+?StartFlightRecording|-agent(path|lib):.*async ?profiler", re.I)


def _java_main(args: Sequence[str]) -> tuple[str | None, list[str]]:
    """``(program, its arguments)`` of ``java ARGS``: the main class, the jar's
    name (``-jar``), the module (``-m``) or the source file, past JVM options and
    ``@argfiles`` (ceiling: a main class named only inside an argfile is not found)."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in ("-jar", "-m", "--module"):
            if i + 1 == len(args):
                return None, []
            program = args[i + 1]
            return (PurePath(_posix(program)).name if arg == "-jar" else program), list(args[i + 2 :])
        if arg.startswith("--module="):
            return arg.split("=", 1)[1], list(args[i + 1 :])
        if not arg.startswith(("-", "@")):
            return _posix(arg), list(args[i + 1 :])
        i += 2 if arg in _JAVA_VALUES else 1
    return None, []


def _async_profiler_lib(which: Callable[[str], str | None], platform: str) -> Path | None:
    """async-profiler's agent library beside the ``asprof`` on ``PATH``
    (``<home>/bin/asprof`` and ``<home>/lib/libasyncProfiler.so``), or None."""
    found = which(ASPROF)
    if not found:
        return None
    lib = Path(found).resolve().parent.parent / "lib"
    name = "libasyncProfiler.dylib" if platform == "darwin" else "libasyncProfiler.so"
    return lib / name if (lib / name).is_file() else None


def _jfr_tool(java: str, which: Callable[[str], str | None]) -> str | None:
    """The ``jfr`` tool: on ``PATH``, else in the bin directory of the JDK whose ``java``
    runs the command. Ceiling: a ``JAVA_HOME`` that is neither is not read."""
    found = which(JFR)
    if found:
        return found
    resolved = which(java)
    if not resolved:
        return None
    bin_dir = Path(resolved).resolve().parent
    for candidate in (bin_dir / JFR, bin_dir / f"{JFR}.exe"):
        if candidate.is_file():
            return str(candidate)
    return None


def _jvm_plan(
    rest: tuple[str, ...],
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
) -> ProfilePlan | ProfileRefusal:
    args = rest[1:]
    program, after = _java_main(args)
    if any(_JAVA_PROFILING.match(a) for a in args[: len(args) - len(after)]):
        return ProfileRefusal(
            "usage",
            "leave out -XX:StartFlightRecording and the async-profiler agent: perf profile adds "
            "the recorder",
            language="jvm",
        )
    if program is None:
        return ProfileRefusal(
            "usage",
            "name the program java runs: a main class, -jar app.jar or -m module/MainClass",
            language="jvm",
        )
    head = " ".join(["java", program, *_name_words(after)])
    if "," in str(repo_root):
        # Both recorders take their options as one comma-separated list.
        return ProfileRefusal(
            "usage",
            "the checkout's path holds a comma, which the JVM recorder's options cannot carry; "
            "profile from a checkout whose path has none",
            language="jvm",
        )
    base = ProfilePlan(
        language="jvm",
        profiler="",
        run=(),
        profile="",
        input_format="",
        value_kind=None,
        workload=head,
        workload_class="entry_point",
        timed=rest,
    )
    lib = _async_profiler_lib(which, platform)
    if lib is not None:
        profile = f"{PROFILE_DIR}/{_slug(head)}.collapsed"
        # CPU samples as collapsed stacks with each method's descriptor
        # (``Cache.get(Ljava/lang/String;)V``), whose parameter types pick one
        # overload; written when the JVM exits. async-profiler writes no line
        # numbers in collapsed output, so a lambda's frame stays unjoined.
        agent = f"-agentpath:{lib}=start,event=cpu,collapsed,sig,file={(repo_root / profile).as_posix()}"
        return replace(
            base,
            profiler="async-profiler",
            run=(rest[0], agent, *args),
            profile=profile,
            input_format="collapsed",
            value_kind="cpu",
        )
    return _jfr_plan(base, rest, repo_root, which)


def _jfr_plan(
    base: ProfilePlan,
    rest: tuple[str, ...],
    repo_root: Path,
    which: Callable[[str], str | None],
) -> ProfilePlan | ProfileRefusal:
    """*base* under JDK Flight Recorder, converted with ``jfr print``."""
    head = base.workload
    jfr = _jfr_tool(rest[0], which)
    if jfr is None:
        return ProfileRefusal(
            "profiler_missing",
            "neither async-profiler (asprof on PATH) nor the JDK's jfr tool was found: JDK Flight "
            "Recorder needs a JDK 11 or later, whose bin directory holds jfr. Install one (or "
            "async-profiler), then run this again",
            install=(
                "sudo apt-get install openjdk-21-jdk-headless  # Debian, Ubuntu",
                "brew install openjdk@21  # macOS",
            ),
            language="jvm",
        )
    recording = f"{PROFILE_DIR}/{_slug(head)}.jfr"
    options = (
        f"-XX:StartFlightRecording=filename={(repo_root / recording).as_posix()},"
        "settings=profile,dumponexit=true"
    )
    return replace(
        base,
        profiler="jdk flight recorder",
        run=(rest[0], options, *rest[1:]),
        # The text ``evidence setup``'s JVM recipe writes (``jfr print``).
        profile=f"{recording}.txt",
        input_format="jfr",
        scratch=(recording,),
        convert=(
            jfr,
            "print",
            "--events",
            "jdk.ExecutionSample",
            "--stack-depth",
            "64",
            str(repo_root / recording),
        ),
    )


# ---------------------------------------------------------------------------
# Rust
# ---------------------------------------------------------------------------

#: ``cargo`` options whose value is the next word (``--bin app``, ``-p core``).
_CARGO_VALUES = frozenset(
    {
        "--bin",
        "--example",
        "--test",
        "--bench",
        "-p",
        "--package",
        "-F",
        "--features",
        "--target",
        "--target-dir",
        "--profile",
        "-j",
        "--jobs",
        "--manifest-path",
        "--color",
        "--config",
        "-Z",
        "--message-format",
        "--exclude",
    }
)
_CARGO_CLASSES = {"run": "entry_point", "test": "unit_test", "bench": "benchmark"}
_PERF_INSTALL = (
    "sudo apt-get install linux-perf  # Debian",
    "sudo apt-get install linux-tools-common linux-tools-$(uname -r)  # Ubuntu",
    "sudo dnf install perf  # Fedora",
)


def _cargo_built(path: Path, repo_root: Path) -> bool:
    """Whether *path* is a binary under the checkout's ``target`` directory, beside a ``Cargo.toml``."""
    try:
        rel = path.resolve().relative_to(repo_root.resolve())
    except (OSError, ValueError):
        return False
    return "target" in rel.parts[:-1] and (
        repo_root / Path(*rel.parts[: rel.parts.index("target")]) / "Cargo.toml"
    ).is_file()


def _cargo_words(sub: str, args: Sequence[str]) -> list[str]:
    """The workload name's words after ``cargo SUB``: the target a ``--bin`` or
    ``--example`` names, then the program's subcommand (after ``--``) for ``run``,
    or the test filter for ``test`` and ``bench``."""
    words: list[str] = []
    positional: list[str] = []
    i = 0
    while i < len(args) and args[i] != "--":
        arg = args[i]
        if arg in ("--bin", "--example") and i + 1 < len(args):
            words.append(args[i + 1])
        if arg.startswith("-"):
            i += 2 if arg in _CARGO_VALUES else 1
            continue
        positional.append(arg)
        i += 1
    after = args[i + 1 :] if sub == "run" else positional
    return words + _name_words(after)


def _rust_plan(
    rest: tuple[str, ...],
    name: str,
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
) -> ProfilePlan | ProfileRefusal:
    if name == "cargo":
        # ``cargo +nightly run``: the toolchain word stays on the command, off the name.
        toolchain = 1 if rest[1:2] and rest[1].startswith("+") else 0
        sub = rest[1 + toolchain] if len(rest) > 1 + toolchain else ""
        if sub not in _CARGO_CLASSES:
            return ProfileRefusal(
                "usage",
                f"`cargo {sub}` runs none of your code: profile cargo run, cargo test, cargo bench "
                "or the binary cargo built",
                language="rust",
            )
        head = ["cargo", sub, *_cargo_words(sub, rest[2 + toolchain :])]
        cls = _CARGO_CLASSES[sub]
    else:
        head, cls = [name, *_name_words(rest[1:])], "entry_point"
    if not platform.startswith("linux"):
        return ProfileRefusal(
            "unsupported",
            "a Rust program is profiled with Linux perf, which this platform does not have: "
            "profile it on Linux, or record a pprof profile in process with the pprof crate and "
            "store it with `repowise evidence add`",
            language="rust",
        )
    if not which(PERF):
        return ProfileRefusal(
            "profiler_missing",
            "perf is not on PATH; install it, then run this again",
            install=_PERF_INSTALL,
            language="rust",
        )
    workload = " ".join(head)
    recording = f"{PROFILE_DIR}/{_slug(workload)}.perf.data"
    data = str(repo_root / recording)
    return ProfilePlan(
        language="rust",
        profiler="perf record",
        # cpu-clock is a software event, so it samples in a VM or container with
        # no hardware counters; DWARF unwinding needs no frame pointers, which
        # release builds leave out.
        run=(PERF, "record", "-e", "cpu-clock", "-F", "250", "--call-graph", "dwarf", "-o", data, "--", *rest),
        profile=f"{PROFILE_DIR}/{_slug(workload)}.collapsed",
        input_format="collapsed",
        value_kind="cpu",
        workload=workload,
        workload_class=cls,
        timed=rest,
        scratch=(recording,),
        convert=(
            PERF,
            "script",
            "-i",
            data,
            "-F",
            "comm,pid,ip,sym,srcline",
            "--full-source-path",
            "--inline",
        ),
        fold_perf_script=True,
    )


_LIBPROFILER_INSTALL = (
    "sudo apt-get install libgoogle-perftools-dev  # Debian, Ubuntu: libprofiler.so",
    "sudo dnf install gperftools-devel  # Fedora",
)
_PPROF_INSTALL = (
    "go install github.com/google/pprof@latest  # pprof, which symbolises the profile (Go 1.22+)",
)
#: ``PT_INTERP``: the program header a dynamically linked ELF names its loader in.
_PT_INTERP = 3
# Markers a Go or Rust toolchain leaves in every binary it links: the Go build
# info header and the Rust standard library's source path.
_OTHER_TOOLCHAINS = (b"\xff Go buildinf:", b"/rustc/")


def _native_built(path: Path, repo_root: Path) -> bool:
    """Whether the ELF binary at *path* lies in the checkout and no Go or Rust
    toolchain built it: a C or C++ build's output (``build/app``, ``src/app``).

    Ceiling: read whole once per plan; a multi-GB binary is read too."""
    try:
        path.resolve().relative_to(repo_root.resolve())
        data = path.read_bytes()
    except (OSError, ValueError):
        return False
    return not any(mark in data for mark in _OTHER_TOOLCHAINS)


def _elf_dynamic(path: Path) -> bool:
    """Whether the ELF at *path* is dynamically linked (has a ``PT_INTERP`` program
    header), so the loader honours ``LD_PRELOAD``. A static binary never loads
    gperftools that way."""
    try:
        with path.open("rb") as f:
            head = f.read(64)
            wide, order = head[4] == 2, "little" if head[5] == 1 else "big"
            at, size, count = (0x20, 0x36, 0x38) if wide else (0x1C, 0x2A, 0x2C)
            offset = int.from_bytes(head[at : at + (8 if wide else 4)], order)
            entry = int.from_bytes(head[size : size + 2], order)
            entries = int.from_bytes(head[count : count + 2], order)
            f.seek(offset)
            table = f.read(entry * entries)
    except (OSError, IndexError):
        return False
    return any(
        int.from_bytes(table[i : i + 4], order) == _PT_INTERP
        for i in range(0, len(table) - 3, max(entry, 1))
    )


def _libprofiler(platform: str) -> Path | None:
    """gperftools' ``libprofiler.so`` where the distribution installs it, or None."""
    if not platform.startswith("linux"):
        return None
    for directory in _LIB_DIRS:
        for candidate in sorted(Path(directory).glob(f"{LIBPROFILER}*")):
            if candidate.is_file():
                return candidate
    return None


def _native_plan(
    rest: tuple[str, ...],
    name: str,
    repo_root: Path,
    which: Callable[[str], str | None],
    platform: str,
    *,
    resolved_binary: Path | None = None,
) -> ProfilePlan | ProfileRefusal:
    """A C or C++ binary under gperftools, symbolised to pprof (file, line, inlined frames).

    The library is preloaded into the program only (``env`` sets it), never
    into a launcher before it. The binary must keep its debug line tables
    (``-g``) and is best built with frame pointers (``-fno-omit-frame-pointer``),
    which gperftools walks.
    """
    if not platform.startswith("linux"):
        return ProfileRefusal(
            "unsupported",
            "a C or C++ binary is profiled with gperftools, which preloads into a Linux "
            "process: profile it on Linux, or record a profile with this platform's profiler "
            "and store it with `repowise evidence add`",
            language="native",
        )
    lib = _libprofiler(platform)
    pprof = which(PPROF)
    if lib is None or not pprof:
        missing = " and ".join(
            what
            for what, gone in ((LIBPROFILER, lib is None), (PPROF, not pprof))
            if gone
        )
        return ProfileRefusal(
            "profiler_missing",
            f"{missing} not found: a C or C++ binary is profiled with gperftools' "
            f"{LIBPROFILER} and symbolised with pprof; install them, then run this again",
            install=(_LIBPROFILER_INSTALL if lib is None else ()) + (() if pprof else _PPROF_INSTALL),
            language="native",
        )
    # Absolute, so pprof finds the binary whatever directory it converts from.
    target = resolved_binary or _find_program(rest[0], which, repo_root) or Path(rest[0])
    binary = os.path.abspath(target)
    if not _elf_dynamic(Path(binary)):
        return ProfileRefusal(
            "unsupported",
            f"`{rest[0]}` is statically linked, so gperftools cannot be preloaded into it: "
            "link it dynamically, or link it with -lprofiler and run it with "
            "CPUPROFILE=<file>, then store the pprof profile with `repowise evidence add`",
            language="native",
        )
    workload = " ".join([name, *_name_words(rest[1:])])
    recording = f"{PROFILE_DIR}/{_slug(workload)}.gperf.prof"
    data = str(repo_root / recording)
    return ProfilePlan(
        language="native",
        profiler="gperftools",
        run=(
            "env",
            f"LD_PRELOAD={lib.as_posix()}",
            f"CPUPROFILE={data}",
            f"CPUPROFILE_FREQUENCY={_GPERF_HZ}",
            *rest,
        ),
        profile=f"{PROFILE_DIR}/{_slug(workload)}.pb.gz",
        input_format="pprof",
        value_kind="cpu",
        workload=workload,
        workload_class="entry_point",
        timed=rest,
        scratch=(recording,),
        convert=(pprof, "-proto", "-symbolize=local", binary, data),
    )


# ---------------------------------------------------------------------------
# .NET
# ---------------------------------------------------------------------------


def _dotnet_plan(
    rest: tuple[str, ...], repo_root: Path, which: Callable[[str], str | None]
) -> ProfilePlan | ProfileRefusal:
    """``dotnet <app>.dll`` launched under ``dotnet-trace collect``.

    The trace's thread-time samples are exported as speedscope beside the
    trace (:func:`~.runtime_setup.dotnet_trace_output`); ``--show-child-io``
    keeps the program's own output on the console.
    """
    args = rest[1:]
    words = args[1:] if args[:1] == ("exec",) else args
    if not words or not words[0].lower().endswith(".dll"):
        sub = args[0] if args else ""
        return ProfileRefusal(
            "unsupported",
            f"`dotnet {sub}` is not a program dotnet-trace can launch here: dotnet run, dotnet "
            "test and dotnet build start your code in a child process (or not at all), which the "
            "trace would miss. Build it, then profile the dll it built: repowise perf profile -- "
            "dotnet bin/Release/<tfm>/<app>.dll <args>. For a server, `repowise evidence setup` "
            "prints the dotnet-trace line that attaches to it while it serves",
            language="dotnet",
        )
    trace = which(DOTNET_TRACE)
    if not trace:
        return ProfileRefusal(
            "profiler_missing",
            "dotnet-trace is not on PATH; install it (a .NET global tool: put ~/.dotnet/tools "
            "on PATH), then run this again",
            install=(DOTNET_TRACE_INSTALL,),
            language="dotnet",
        )
    head = " ".join(["dotnet", _posix(words[0]), *_name_words(words[1:])])
    profile = f"{PROFILE_DIR}/{_slug(head)}.speedscope.json"
    output = dotnet_trace_output(profile)
    return ProfilePlan(
        language="dotnet",
        profiler="dotnet-trace",
        run=(
            trace,
            "collect",
            "--format",
            "Speedscope",
            "--show-child-io",
            "-o",
            str(repo_root / output),
            "--",
            *rest,
        ),
        profile=profile,
        input_format="speedscope",
        value_kind=None,
        workload=head,
        workload_class="entry_point",
        timed=rest,
        scratch=(output,),
    )


# ---------------------------------------------------------------------------


def _named(plan: ProfilePlan, workload: str | None, workload_class: str | None) -> ProfilePlan:
    """*plan* (and its plan of every thread) under the typed workload and class, when given."""
    threads = plan.threads
    if isinstance(threads, ProfilePlan):
        threads = _named(threads, workload, workload_class)
    return replace(
        plan,
        workload=(workload or plan.workload).strip(),
        workload_class=workload_class or plan.workload_class,
        threads=threads,
    )


#: Words every shell passes through unquoted.
_PLAIN_WORD = re.compile(r"[\w@%+=:,./\\-]+")


def shell_word(word: str) -> str:
    """*word* as one argument in sh and PowerShell: as it is when plain, else single-quoted."""
    return word if _PLAIN_WORD.fullmatch(word) else shlex.quote(word)


def stored_command(timed: Sequence[str]) -> str:
    """The timed command as one line, each word that is not plain single-quoted,
    so a line printed for an agent runs the same argv."""
    return " ".join(shell_word(t) for t in timed)


def is_root_user() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def profile_samples(doc: Mapping[str, Any]) -> int:
    """How many samples a speedscope document's sampled profiles hold."""
    return sum(
        len(p.get("samples") or ())
        for p in doc.get("profiles") or ()
        if isinstance(p, Mapping) and p.get("type") == "sampled"
    )


def _idle_leaves(frames: Sequence[Mapping[str, Any]]) -> list[bool]:
    """Per speedscope frame, whether as a stack's leaf it parks a Python thread
    waiting for work (:func:`~.profile_convert.is_idle_leaf`)."""
    from repowise.core.frame_resolver import ProfileFrame

    from .profile_convert import is_idle_leaf

    return [
        is_idle_leaf(
            ProfileFrame(
                path=str(f.get("file") or ""),
                line=0,
                language="python",
                function=str(f.get("name") or ""),
            )
        )
        for f in frames
    ]


def fold_threads(doc: Mapping[str, Any], wrapper: int) -> tuple[dict[str, Any], int, bool] | None:
    """A py-spy ``--idle`` speedscope document without the wrapper process *wrapper*:
    ``(document, threads, worked)``, *worked* whether any thread but a process's main
    one, or a second process, ends a sample anywhere but parked waiting for work
    (:func:`~.profile_convert.is_idle_leaf`). None when a profile's name does not say
    its process and thread, so the wrapper cannot be told apart.
    """
    idle = _idle_leaves(doc["shared"]["frames"])
    kept: list[Mapping[str, Any]] = []
    pids: set[str] = set()
    worked = False
    for profile in doc["profiles"]:
        named = _SPY_THREAD.match(str(profile.get("name") or ""))
        if named is None:
            return None
        pid, tid = named.groups()
        if int(pid) == wrapper:
            continue
        kept.append(profile)
        pids.add(pid)
        busy = any(stack and not idle[stack[-1]] for stack in profile.get("samples") or ())
        worked = worked or (busy and tid != pid)
    return {**doc, "profiles": kept}, len(kept), worked or len(pids) > 1


def sampled_finely(plan: ProfilePlan) -> ProfilePlan:
    """*plan* (py-spy's) sampling every 1 ms (:data:`~.runtime_setup.FINE_INTERVAL_S`)
    instead of every 10 ms: a run too short to rank at the default rate holds ten
    times the samples, as the pyinstrument recipe's 1 ms re-sample does.

    Without pausing the program for each sample (``--nonblocking``): paused 1,000
    times a second, a langgraph benchmark ran 4.7 times slower and its imports
    took 17 times their share; unpaused it ran at its own speed, its rows as at
    10 ms. Ceiling: a sample read while the program runs can tear a stack."""
    run = list(plan.run)
    if "--rate" not in run:
        return plan
    at = run.index("--rate") + 1
    run[at : at + 1] = [str(round(1 / FINE_INTERVAL_S)), "--nonblocking"]
    return replace(plan, run=tuple(run))


def merge_repeated_runs(docs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Speedscope documents of one command run several times, as one document of
    its average run.

    The frames the runs share become one frame, and every run's samples are
    kept (one profile per run, which the speedscope reader adds up), each
    weighted by the wall time it covered over the number of runs. So a share
    has the samples of every run behind it, while a time (a run's length, a
    function's self seconds) reads as one run's, as a single profile of the
    command would. The documents are the pyinstrument recipe's
    (:func:`~.runtime_setup.pyinstrument_code`): one sampled profile each.
    """
    index: dict[tuple[Any, Any, Any], int] = {}
    frames: list[Mapping[str, Any]] = []
    profiles: list[dict[str, Any]] = []
    runs = len(docs)
    for doc in docs:
        local = []
        for raw in doc["shared"]["frames"]:
            key = (raw.get("name"), raw.get("file"), raw.get("line"))
            if key not in index:
                index[key] = len(frames)
                frames.append(raw)
            local.append(index[key])
        for profile in doc["profiles"]:
            profiles.append(
                {
                    **profile,
                    "samples": [[local[i] for i in stack] for stack in profile["samples"]],
                    "weights": [w / runs for w in profile["weights"]],
                    "endValue": (profile.get("endValue") or 0) / runs,
                }
            )
    return {**docs[0], "shared": {"frames": frames}, "profiles": profiles}


__all__ = [
    "ASPROF",
    "EXIT_WRAPPER",
    "JFR",
    "PERF",
    "PPROF",
    "PYINSTRUMENT",
    "PYSPY",
    "PYTHON_PROFILERS",
    "THREADS_WRAPPER",
    "ProfilePlan",
    "ProfileRefusal",
    "command_tokens",
    "fold_threads",
    "is_root_user",
    "merge_repeated_runs",
    "plan_profile",
    "profile_samples",
    "program_name",
    "sampled_finely",
    "stored_command",
]
