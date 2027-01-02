"""Run a command a user typed: the one owner for rendering and running it.

``repowise distill`` and ``repowise perf measure`` both run a command the
caller typed after their own options. Rendering click's pre-split tokens back
into one shell command line, and running that line with a timeout, a working
directory and environment overrides, live here so the two never disagree about
what a command means on Windows.

Only a command the caller typed is ever run. Nothing here builds one.
"""

from __future__ import annotations

import contextlib
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from repowise.core.programs import user_environ

# cmd.exe consumes these before the child ever sees them. ``^`` escapes each
# one for exactly one round of parsing, which is all ``cmd /c`` does.
_CMD_METACHARS = frozenset('"&|<>^()')

# What cmd.exe may expand from each ``%``: ``%NAME%``, ``%NAME:~0,1%`` or
# ``%NAME:a=b%``. Every ``%`` is tried, as the end of one pair can open the next.
_CMD_VAR_RE = re.compile(r"%(?=([^%]+)%)")

# Names cmd.exe or Windows gives a value to that are in no environment block.
_CMD_OWN_NAMES = frozenset(
    {
        *("CD", "DATE", "TIME", "RANDOM", "ERRORLEVEL", "CMDEXTVERSION", "CMDCMDLINE"),
        *("HIGHESTNUMANODENUMBER", "PATH", "PATHEXT", "PROMPT", "COMSPEC"),
        *("FIRMWARE_TYPE", "__CD__", "__APPDIR__"),
    }
)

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

    A ``%`` in an argument gets a caret behind it. cmd expands variables before
    it reads carets, so ``%^CD%`` names no variable and the child sees ``%CD%``,
    which is what keeps ``git log --format=%cd%n%s`` working. A batch file that
    ``call``s another with ``%*`` still expands it there, as it does when typed.

    Two shapes cannot be rendered at all and raise rather than run something
    the user did not type:

    - A ``%NAME%`` that cmd would still expand, as in the quoted program path,
      where a caret is text. cmd re-parses the value, so the command would
      change.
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

    exe = tokens[0]
    # Windows paths cannot contain `"`, so plain quoting is unambiguous. A `/`
    # is quoted too: unquoted, cmd reads `./.venv/Scripts/python.exe` (the
    # spelling a Git Bash command arrives in) as the program `.` and a switch.
    if '"' not in exe and (
        any(ch.isspace() for ch in exe) or any(ch in _CMD_METACHARS or ch in "/%" for ch in exe)
    ):
        head = f'"{exe}"'
    else:
        head = _caret_escape(subprocess.list2cmdline([exe]))
    rest = _caret_escape(subprocess.list2cmdline(tokens[1:]))
    line = f"{head} {rest}" if rest else head
    if name := _expanded_name(line):
        raise UnrenderableCommandError(
            f"cmd.exe would expand %{name}% and change this command; "
            "quote the whole command as one argument to run it verbatim"
        )
    return line


def _caret_escape(rendered: str) -> str:
    escaped = "".join("^" + ch if ch in _CMD_METACHARS else ch for ch in rendered)
    # Not before a caret that is there already, which it would escape.
    return re.sub(r"%(?=[^^])", "%^", escaped)


def _expanded_name(line: str) -> str | None:
    """The first variable of *line* cmd.exe would replace, or ``None``."""
    known = {name.upper() for name in (*os.environ, *user_environ())} | _CMD_OWN_NAMES
    for text in _CMD_VAR_RE.findall(line):
        # ``=C:`` holds a drive's folder: a name with a colon, in no environment listing.
        name = text if text.startswith("=") else text.partition(":")[0]
        if name.startswith("=") or {name.upper(), text.upper()} & known:
            return name
    return None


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
    #: The run was stopped (Ctrl-C, SIGTERM or *stop_after*), and its process
    #: group sent SIGINT, as Ctrl-C in its own terminal would.
    stopped: bool = False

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
    stoppable: bool = False,
    stop_after: float | None = None,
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

    *stoppable* lets a run that does not end by itself (a server) be stopped
    and still finish: the first Ctrl-C (or SIGTERM) sends SIGINT to the
    command's process group, which runs in a session of its own and so never
    sees the terminal's Ctrl-C, then waits for it to exit (``stopped``). A
    profiler writes its profile on SIGINT. A second Ctrl-C kills the tree and
    raises as before. *stop_after* sends the same SIGINT after that many
    seconds. On Windows the console already delivers Ctrl-C to the command
    too, so the run is only waited for; Windows cannot send SIGINT to one
    process group, so *stop_after* is POSIX only.
    """
    if stop_after is not None and os.name == "nt":
        raise ValueError("stop_after needs SIGINT, which Windows cannot send to one process group")
    full_env = {**user_environ(), **(env or {})}
    meter = _TreeCpu.start() if measure_cpu else None
    with tempfile.TemporaryFile() as out:
        stoppable = stoppable or stop_after is not None
        start = clock()
        # Installed before the spawn, so a SIGTERM never ends this process and leaves
        # the command running in its own session.
        with _term_as_interrupt(stoppable):
            try:
                proc = _spawn(command, cwd, full_env, out, meter, stoppable=stoppable)
            except BaseException:
                if meter is not None:
                    meter.close()
                raise
            try:
                exit_code, timed_out, end, stopped = _wait_stoppable(
                    proc, timeout, clock, stop_after, stoppable=stoppable
                )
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
    return CommandRun(exit_code, seconds, timed_out, tail, cpu, stopped)


def _spawn(
    command: str,
    cwd: str | Path | None,
    env: dict[str, str] | None,
    out: IO[bytes],
    meter: _TreeCpu | None,
    *,
    stoppable: bool = False,
) -> subprocess.Popen[bytes]:
    if stoppable and os.name != "nt":
        # dash dies of the SIGINT once its program exits, reporting -2 for a
        # program that exited 0; a trap (reset to default in the program) keeps
        # the program's own exit code.
        command = f"trap : INT\n{command}"
    with _sigint_default_in_child(stoppable):
        return _start(command, cwd, env, out, meter)


def _start(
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


def _wait_stoppable(
    proc: subprocess.Popen[bytes],
    timeout: float | None,
    clock: Callable[[], float],
    stop_after: float | None,
    *,
    stoppable: bool,
) -> tuple[int | None, bool, float, bool]:
    """:func:`_wait`, stoppable when asked (:class:`_Stop`): (exit code, timed out,
    end, stopped)."""
    stop = _Stop(proc) if stoppable else None
    try:
        with _stopping(stop, stop_after):
            exit_code, timed_out, end = _wait(proc, timeout, clock, stop)
    finally:
        if stop is not None:
            stop.close()
    stopped = stop is not None and stop.sent
    if stopped and os.name != "nt":
        # A child that outlived the stopped command (a server's worker)
        # must not hold its port for the next run.
        _kill_tree(proc)
    return exit_code, timed_out, end, stopped


def _wait(
    proc: subprocess.Popen[bytes],
    timeout: float | None,
    clock: Callable[[], float],
    stop: _Stop | None = None,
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

    With *stop*, the first Ctrl-C stops the run (:class:`_Stop`) and the wait
    goes on, *timeout* still counted from the start.
    """
    if os.name == "nt" or timeout is None:
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            exit_code = _until_exit(lambda: _wait_until(proc, deadline, stop is not None), stop)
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
        exit_code = _until_exit(proc.wait, stop)
        end = clock()
    finally:
        done.set()
        guard.join()
    if fired.is_set() and exit_code < 0:
        return None, True, end
    return exit_code, False, end


#: How often a stoppable run on Windows looks for Ctrl-C: a wait on a process
#: handle is not interrupted by it, so the wait is cut into steps.
_CTRL_C_POLL_S = 0.25


def _wait_until(proc: subprocess.Popen[bytes], deadline: float | None, polled: bool) -> int:
    """*proc*'s exit code, raising ``TimeoutExpired`` at *deadline* (``time.monotonic``).
    *polled* waits in short steps, so a Ctrl-C on Windows is raised while it waits."""
    while True:
        left = None if deadline is None else max(0.0, deadline - time.monotonic())
        if not polled or os.name != "nt":
            return proc.wait(timeout=left)
        step = _CTRL_C_POLL_S if left is None else min(left, _CTRL_C_POLL_S)
        try:
            return proc.wait(timeout=step)
        except subprocess.TimeoutExpired:
            if left is not None and left <= step:
                raise


def _until_exit(wait: Callable[[], int], stop: _Stop | None) -> int:
    """*wait*'s exit code; the first Ctrl-C stops the run and waits on, any other raises."""
    while True:
        try:
            return wait()
        except KeyboardInterrupt:
            if stop is None or not stop():
                raise


class _Stop:
    """Stops a run once, as Ctrl-C in its own terminal would: SIGINT to its process group."""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc
        self._lock = threading.Lock()
        self.sent = False
        self._closed = False

    def __call__(self) -> bool:
        """True when this call stopped the run; False when it was stopped already,
        or has ended (:meth:`close`)."""
        with self._lock:
            if self.sent or self._closed:
                return False
            self.sent = True
            if os.name != "nt":
                # Windows: the console delivered the Ctrl-C to the command already.
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(self._proc.pid, signal.SIGINT)
        return True

    def close(self) -> None:
        """The run was reaped: a timer firing late sends nothing to its group."""
        with self._lock:
            self._closed = True


def _interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


@contextlib.contextmanager
def _sigint_default_in_child(stoppable: bool) -> Iterator[None]:
    """Spawn a stoppable command with SIGINT at its default, even when this process
    ignores it (started in the background by a non-interactive shell, or under
    nohup): an ignored signal stays ignored across exec, so the stop would reach
    nothing. A Python handler, unlike SIG_IGN, is reset to the default in the child."""
    swap = (
        stoppable
        and os.name != "nt"
        and threading.current_thread() is threading.main_thread()
        and signal.getsignal(signal.SIGINT) == signal.SIG_IGN
    )
    if swap:
        signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        if swap:
            signal.signal(signal.SIGINT, signal.SIG_IGN)


@contextlib.contextmanager
def _term_as_interrupt(stoppable: bool) -> Iterator[None]:
    """For a stoppable run, SIGTERM counts as Ctrl-C (POSIX, main thread only,
    where Python delivers signals)."""
    handles_term = (
        stoppable and os.name != "nt" and threading.current_thread() is threading.main_thread()
    )
    previous = signal.signal(signal.SIGTERM, _interrupt) if handles_term else None
    try:
        yield
    finally:
        if handles_term:
            signal.signal(signal.SIGTERM, previous if previous is not None else signal.SIG_DFL)


@contextlib.contextmanager
def _stopping(stop: _Stop | None, stop_after: float | None) -> Iterator[None]:
    """While a stoppable run waits, *stop_after* stops it."""
    if stop is None or stop_after is None:
        yield
        return
    timer = threading.Timer(stop_after, stop)
    timer.daemon = True
    try:
        timer.start()
        yield
    finally:
        timer.cancel()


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
