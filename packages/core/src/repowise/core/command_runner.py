"""Run a command a user typed: the one owner for rendering and running it.

``repowise distill`` and ``repowise perf measure`` both run a command the
caller typed after their own options. Rendering click's pre-split tokens back
into one shell command line, and running that line with a timeout, a working
directory and environment overrides, live here so the two never disagree about
what a command means on Windows.

Only a command the caller typed is ever run. Nothing here builds one.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

# cmd.exe consumes these before the child ever sees them. ``^`` escapes each
# one for exactly one round of parsing, which is all ``cmd /c`` does.
_CMD_METACHARS = frozenset('"&|<>^()')

# A ``%NAME%`` pair cmd.exe would expand. Percent expansion happens in a pass
# before caret handling, so there is nothing to escape it with.
_CMD_VAR_RE = re.compile(r"%(\w+)%")

#: Bytes of combined output kept for a failure message. A failing run's last
#: lines name the error; the rest is noise the caller does not need.
_TAIL_BYTES = 8192


class UnrenderableCommandError(Exception):
    """A token cmd.exe cannot be handed over without changing the command."""


def render_command(tokens: tuple[str, ...]) -> str:
    """Rejoin click's pre-split tokens into one shell command string.

    A single token is passed through untouched: the user quoted the whole
    command themselves, so shell syntax in it is what they asked for.

    Multiple tokens are an argv the shell must not reinterpret.
    ``list2cmdline`` alone is not enough on Windows: it quotes for the C
    runtime's argv parser, which only cares about spaces and quotes, so a
    token like ``--grep=a&whoami`` comes back unquoted and cmd.exe reads the
    ``&`` as a command separator.

    So the arguments are caret-escaped: cmd strips one layer and hands the
    literal text to the child, and because every ``"`` is escaped too, cmd
    never enters a quoted state where the carets would stop working. The
    executable is the exception: it keeps real grouping quotes, because cmd
    resolves the program name before caret processing and a caret-escaped
    quote is not a grouping quote, which would split ``C:\\Program
    Files\\...`` at its first space.

    Two shapes cannot be rendered at all and raise rather than run something
    the user did not type. Both are rejected, not escaped, because cmd offers
    no escape for either:

    - ``%NAME%`` naming a variable that exists. cmd substitutes it and then
      re-parses the result, so a value carrying a metacharacter is command
      execution, not just substitution. Undefined names pass through
      untouched, which is what keeps ``git log --format=%h%n%s`` working.
    - A newline or carriage return. cmd truncates the command line at a
      newline and silently drops a bare CR, so the child would receive a
      quietly different argv.
    """
    if len(tokens) == 1:
        return tokens[0]
    if sys.platform != "win32":
        import shlex

        return shlex.join(tokens)

    for token in tokens:
        if "\n" in token or "\r" in token:
            raise UnrenderableCommandError(
                "cmd.exe cannot carry a newline inside an argument; "
                "quote the whole command as one argument to run it verbatim"
            )
        for name in _CMD_VAR_RE.findall(token):
            if name in os.environ:
                raise UnrenderableCommandError(
                    f"cmd.exe would expand %{name}% and change this command; "
                    "quote the whole command as one argument to run it verbatim"
                )

    exe = tokens[0]
    # Windows paths cannot contain `"`, so plain quoting is unambiguous. A `/`
    # is quoted too: unquoted, cmd reads `./.venv/Scripts/python.exe` (the
    # spelling a Git Bash command arrives in) as the program `.` and a switch.
    if '"' not in exe and (
        any(ch.isspace() for ch in exe) or any(ch in _CMD_METACHARS or ch == "/" for ch in exe)
    ):
        head = f'"{exe}"'
    else:
        head = _caret_escape(subprocess.list2cmdline([exe]))
    rest = _caret_escape(subprocess.list2cmdline(tokens[1:]))
    return f"{head} {rest}" if rest else head


def _caret_escape(rendered: str) -> str:
    return "".join("^" + ch if ch in _CMD_METACHARS else ch for ch in rendered)


@dataclass(frozen=True, slots=True)
class CommandRun:
    """One run of a command: how it ended and how long it took."""

    #: The process exit code; ``None`` when the run was killed on timeout.
    exit_code: int | None
    #: Wall time from spawn to exit, in seconds.
    seconds: float
    timed_out: bool
    #: The last lines of combined stdout and stderr, for a failure message.
    output_tail: str
    #: CPU seconds (user + system) the command and the processes it started
    #: used; ``None`` unless asked for, or when the platform cannot say.
    cpu_seconds: float | None = None

    @property
    def ok(self) -> bool:
        return self.exit_code == 0


def run_command(
    command: str,
    *,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    tail_lines: int = 20,
    clock: Callable[[], float] = time.perf_counter,
    measure_cpu: bool = False,
) -> CommandRun:
    """Run *command* through the shell once and time it.

    ``shell=True`` on purpose, as in ``distill``: the command may be a shell
    builtin or a ``.cmd`` shim (npm on Windows), and it runs exactly as typed.
    *env* entries override the inherited environment rather than replace it.
    On *timeout* the whole process tree is killed, not just the shell, so a
    child holding the output open cannot keep the run alive.

    Output goes to a temporary file rather than a pipe: nothing has to drain
    it while the command runs, and a grandchild that outlives a killed shell
    cannot block the read.

    Only the last :data:`_TAIL_BYTES` are read back, decoded as UTF-8. The
    file itself is not capped: a command that prints gigabytes writes them to
    the temp directory. Cap it here if that ever bites.

    *measure_cpu* adds the CPU time of the whole process tree; see
    :class:`_TreeCpu` for how each platform counts it.
    """
    full_env = None if env is None else {**os.environ, **env}
    meter = _TreeCpu.start() if measure_cpu else None
    with tempfile.TemporaryFile() as out:
        start = clock()
        try:
            proc = _spawn(command, cwd, full_env, out, meter)
        except BaseException:
            if meter is not None:
                meter.close()
            raise
        try:
            exit_code, timed_out, end = _wait(proc, timeout, clock)
        except BaseException:
            # Ctrl-C or any other interruption must not leave the run behind.
            _kill_tree(proc)
            proc.wait()
            if meter is not None:
                meter.close()
            raise
        seconds = end - start
        cpu = meter.finish() if meter is not None else None
        out.seek(0, os.SEEK_END)
        out.seek(max(0, out.tell() - _TAIL_BYTES))
        text = out.read().decode("utf-8", errors="replace")
    tail = "\n".join(text.splitlines()[-tail_lines:]) if tail_lines > 0 else ""
    return CommandRun(exit_code, seconds, timed_out, tail, cpu)


def _spawn(
    command: str,
    cwd: str | Path | None,
    env: dict[str, str] | None,
    out: IO[bytes],
    meter: _TreeCpu | None,
) -> subprocess.Popen[bytes]:
    # shell=True by design: the caller typed this exact command line and
    # it runs as typed (builtins, .cmd shims). Nothing here builds one.
    proc = subprocess.Popen(  # repowise-security-ignore: subprocess_shell_true
        command,
        shell=True,
        cwd=str(cwd) if cwd is not None else None,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=out,
        stderr=subprocess.STDOUT,
        # Its own process group on POSIX, so a timeout kills the shell's
        # children too.
        start_new_session=os.name != "nt",
        creationflags=meter.creationflags if meter is not None else 0,
    )
    if meter is not None:
        try:
            meter.adopt(proc)
        except BaseException:
            # The process may still be suspended: never leave it behind.
            proc.kill()
            proc.wait()
            raise
    return proc


def _wait(
    proc: subprocess.Popen[bytes], timeout: float | None, clock: Callable[[], float]
) -> tuple[int | None, bool, float]:
    """Block until *proc* exits, killing its tree at *timeout*: (exit code, timed out,
    *clock* when it was reaped).

    On POSIX ``Popen.wait(timeout=...)`` is a sleep-poll loop whose sleeps
    double up to 50 ms, so a run's end is seen up to 50 ms late and wall times
    snap to that step. A blocking ``wait()`` returns the moment the process is
    reaped; a watchdog thread enforces the timeout instead. Ctrl-C still
    interrupts the blocking wait. Windows waits on the process handle with the
    timeout, which already returns at exit.

    A run that exits on its own in the instant the watchdog fires keeps its
    exit code: only a run the kill ended (a negative return code) timed out.
    """
    if os.name == "nt" or timeout is None:
        try:
            exit_code = proc.wait(timeout=timeout)
            return exit_code, False, clock()
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            proc.wait()
            return None, True, clock()
    done = threading.Event()
    fired = threading.Event()

    def watchdog() -> None:
        # Event.wait overflows past TIMEOUT_MAX; a timeout that long never fires anyway.
        if not done.wait(min(timeout, threading.TIMEOUT_MAX)):
            fired.set()
            _kill_tree(proc)

    guard = threading.Thread(target=watchdog, name="repowise-run-timeout", daemon=True)
    guard.start()
    try:
        exit_code = proc.wait()
        end = clock()
    finally:
        done.set()
        guard.join()
    if fired.is_set() and exit_code < 0:
        return None, True, end
    return exit_code, False, end


def _kill_tree(proc: subprocess.Popen[bytes]) -> None:
    if os.name == "nt":
        # taskkill /T takes the children cmd.exe started; Popen.kill would
        # only end cmd.exe and leave them running.
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if proc.poll() is None:
            proc.kill()
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()


class _TreeCpu:
    """CPU seconds (user + system) used by one command and everything it started.

    POSIX: the growth of ``getrusage(RUSAGE_CHILDREN)`` across the run, which
    counts every descendant once it has been waited for. A daemon that detaches
    and outlives the command is not counted. Windows: the process starts
    suspended, joins a Job Object, then resumes, so every process it starts is
    in the job and the job's accounting covers the whole tree. A step that
    fails leaves the CPU time unknown (``None``) and the run itself untouched.
    """

    def __init__(self) -> None:
        self.creationflags = 0
        self._before: float | None = None
        self._job: _WinJob | None = None

    @classmethod
    def start(cls) -> _TreeCpu:
        meter = cls()
        if os.name == "nt":
            meter._job = _WinJob.create()
            if meter._job is not None:
                meter.creationflags = _CREATE_SUSPENDED
        else:
            meter._before = _children_cpu()
        return meter

    def adopt(self, proc: subprocess.Popen[bytes]) -> None:
        """Put the suspended *proc* in the job, then let it run, whatever happens."""
        if self._job is None:
            return
        assigned, resumed = self._job.adopt(proc.pid)
        if not assigned:
            self.close()
        if not resumed:
            # A process left suspended would hang the run until its timeout;
            # the caller kills it.
            self.close()
            raise OSError("could not resume the command after starting it")

    def finish(self) -> float | None:
        if self._before is not None:
            return max(0.0, _children_cpu() - self._before)
        if self._job is None:
            return None
        try:
            return self._job.cpu_seconds()
        finally:
            self.close()

    def close(self) -> None:
        if self._job is not None:
            self._job.close()
            self._job = None


#: ``CREATE_SUSPENDED``: the child does not run until it is in the job.
_CREATE_SUSPENDED = 0x00000004
#: ``PROCESS_TERMINATE | PROCESS_SET_QUOTA | PROCESS_SUSPEND_RESUME``: what
#: joining a job and resuming need.
_PROCESS_ACCESS = 0x0001 | 0x0100 | 0x0800


def _children_cpu() -> float:
    import resource

    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


class _WinJob:
    """A Windows Job Object through ctypes: the stdlib has no wrapper."""

    #: ``JobObjectBasicAccountingInformation``.
    _ACCOUNTING = 1

    def __init__(self, k32: Any, handle: int) -> None:
        self._k32 = k32
        self._handle = handle

    @classmethod
    def create(cls) -> _WinJob | None:
        import ctypes

        if sys.platform != "win32":
            return None
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        except OSError:
            return None
        ptr = ctypes.c_void_p
        k32.CreateJobObjectW.restype = ptr
        k32.CreateJobObjectW.argtypes = [ptr, ptr]
        k32.AssignProcessToJobObject.argtypes = [ptr, ptr]
        k32.OpenProcess.restype = ptr
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.QueryInformationJobObject.argtypes = [ptr, ctypes.c_int, ptr, ctypes.c_uint32, ptr]
        k32.CloseHandle.argtypes = [ptr]
        handle = k32.CreateJobObjectW(None, None)
        return cls(k32, handle) if handle else None

    def adopt(self, pid: int) -> tuple[bool, bool]:
        """Put suspended process *pid* in the job and resume it: (assigned, resumed)."""
        import ctypes

        if sys.platform != "win32":
            return False, False
        process = self._k32.OpenProcess(_PROCESS_ACCESS, False, pid)
        if not process:
            return False, False
        try:
            assigned = bool(self._k32.AssignProcessToJobObject(self._handle, process))
            ntdll = ctypes.WinDLL("ntdll")
            ntdll.NtResumeProcess.argtypes = [ctypes.c_void_p]
            return assigned, ntdll.NtResumeProcess(process) == 0
        finally:
            self._k32.CloseHandle(process)

    def cpu_seconds(self) -> float | None:
        import ctypes

        # The leading fields of JOBOBJECT_BASIC_ACCOUNTING_INFORMATION; the
        # trailing counters are read into the padding and ignored.
        class _Accounting(ctypes.Structure):
            _fields_ = [
                ("total_user", ctypes.c_int64),
                ("total_kernel", ctypes.c_int64),
                ("rest", ctypes.c_byte * 32),
            ]

        info = _Accounting()
        size = ctypes.sizeof(info)
        if not self._k32.QueryInformationJobObject(
            self._handle, self._ACCOUNTING, ctypes.byref(info), size, None
        ):
            return None
        # Both totals are in 100-nanosecond units.
        return (info.total_user + info.total_kernel) / 1e7

    def close(self) -> None:
        self._k32.CloseHandle(self._handle)


__all__ = [
    "CommandRun",
    "UnrenderableCommandError",
    "render_command",
    "run_command",
]
