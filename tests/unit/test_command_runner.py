"""``run_command``: one timed run of a user command with cwd, env and timeout control."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from repowise.core.command_runner import UnrenderableCommandError, render_command, run_command
from repowise.core.procutils import pid_alive


def _python(code: str) -> str:
    return render_command((sys.executable, "-c", code))


def test_a_run_reports_exit_code_wall_time_and_output_tail() -> None:
    ticks = iter([10.0, 12.5])
    run = run_command(_python("print('hello')"), clock=lambda: next(ticks))
    assert run.ok and run.exit_code == 0 and not run.timed_out
    assert run.seconds == 2.5
    assert run.output_tail.strip() == "hello"


def test_a_failing_command_keeps_its_exit_code_and_last_lines() -> None:
    code = (
        "import sys; [print('line', i) for i in range(50)]; sys.stdout.flush(); "
        "print('boom', file=sys.stderr); sys.exit(3)"
    )
    run = run_command(_python(code), tail_lines=3)
    assert run.exit_code == 3 and not run.ok
    lines = run.output_tail.splitlines()
    assert len(lines) == 3
    assert lines[-1] == "boom"
    assert "line 0" not in run.output_tail


def test_the_command_runs_in_the_given_directory(tmp_path: Path) -> None:
    run = run_command(_python("import os; print(os.getcwd())"), cwd=tmp_path)
    assert Path(run.output_tail.strip()).resolve() == tmp_path.resolve()


def test_env_entries_override_the_inherited_environment(monkeypatch) -> None:
    monkeypatch.setenv("RW_RUNNER_KEEP", "kept")
    run = run_command(
        _python("import os; print(os.environ['RW_RUNNER_PROBE'], os.environ['RW_RUNNER_KEEP'])"),
        env={"RW_RUNNER_PROBE": "set"},
    )
    assert run.output_tail.strip() == "set kept"


def test_a_run_past_its_timeout_is_killed_and_reported() -> None:
    start = time.monotonic()
    run = run_command(_python("import time; time.sleep(60)"), timeout=0.5)
    assert run.timed_out and run.exit_code is None and not run.ok
    assert time.monotonic() - start < 30


def test_a_timeout_kills_the_children_the_command_started(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    code = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); time.sleep(60)"
    )
    run = run_command(_python(code), timeout=3)
    assert run.timed_out
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 10
    while pid_alive(child) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert pid_alive(child) is not True


@pytest.mark.skipif(sys.platform == "win32", reason="Windows waits on the process handle")
def test_a_timed_run_blocks_until_exit_instead_of_polling(monkeypatch) -> None:
    # Popen.wait(timeout=...) sleep-polls in steps up to 50 ms on POSIX, which
    # snapped perf measure walls to that step. The timeout is a watchdog's job.
    command = _python("pass")
    timeouts: list[float | None] = []
    real_wait = subprocess.Popen.wait

    def spy(self, timeout=None):
        if self.args == command:  # other processes of this test session wait here too
            timeouts.append(timeout)
        return real_wait(self, timeout)

    monkeypatch.setattr(subprocess.Popen, "wait", spy)
    run = run_command(command, timeout=30)
    assert run.ok and not run.timed_out
    assert timeouts == [None]


def test_a_missing_working_directory_raises_os_error(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        run_command(_python("pass"), cwd=tmp_path / "missing")


def test_cpu_time_counts_the_processes_the_command_starts() -> None:
    # The child burns CPU only inside a grandchild, so a count of the shell or
    # the child alone would read near zero.
    burn = "import time; end = time.process_time() + 0.4\nwhile time.process_time() < end: pass"
    code = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {burn!r}])"
    run = run_command(_python(code), measure_cpu=True)
    assert run.ok and run.cpu_seconds is not None
    assert run.cpu_seconds >= 0.3
    assert run_command(_python("pass")).cpu_seconds is None


# -- stopping a run that does not end by itself (a server under a profiler) ----

#: A stand-in server: says it is up, then on SIGINT writes what a profiler would
#: and exits 0. With ``deaf`` it ignores SIGINT, as a hung program would.
_SERVER = (
    "import signal, sys, time; out, deaf = sys.argv[1], sys.argv[2] == '1'\n"
    "def stop(*a):\n"
    "    if not deaf:\n"
    "        open(out + '.profile', 'w').write('profile'); sys.exit(0)\n"
    "signal.signal(signal.SIGINT, stop)\n"
    "open(out + '.ready', 'w').write(str(__import__('os').getpid()))\n"
    "time.sleep(60)\n"
)
#: Runs the stand-in server stoppable, the way ``perf profile`` does, and prints the run.
_DRIVER = (
    "import json, sys\n"
    "from repowise.core.command_runner import render_command, run_command\n"
    "out, deaf = sys.argv[1], sys.argv[2]\n"
    "run = run_command(render_command((sys.executable, '-c', sys.argv[3], out, deaf)),"
    " timeout=30, stoppable=True)\n"
    "print(json.dumps([run.stopped, run.exit_code, run.timed_out]))\n"
)

posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="SIGINT to a process group is POSIX"
)


def _driven(tmp_path: Path, *, deaf: bool = False) -> tuple[subprocess.Popen[str], Path]:
    out = tmp_path / "server"
    driver = subprocess.Popen(
        [sys.executable, "-c", _DRIVER, str(out), "1" if deaf else "0", _SERVER],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    ready = Path(f"{out}.ready")
    deadline = time.monotonic() + 30
    while not ready.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert ready.exists()
    return driver, out


@posix_only
@pytest.mark.parametrize("sig", ["SIGINT", "SIGTERM"])
def test_ctrl_c_stops_the_run_and_the_program_finishes_cleanly(tmp_path: Path, sig: str) -> None:
    import json
    import signal

    driver, out = _driven(tmp_path)
    # The command runs in its own session, so only the runner sees a terminal's Ctrl-C.
    driver.send_signal(getattr(signal, sig))
    stdout, _ = driver.communicate(timeout=30)

    assert driver.returncode == 0
    assert json.loads(stdout) == [True, 0, False]
    assert Path(f"{out}.profile").read_text() == "profile"


@posix_only
def test_a_second_ctrl_c_aborts_and_kills_the_program(tmp_path: Path) -> None:
    import signal

    driver, out = _driven(tmp_path, deaf=True)
    driver.send_signal(signal.SIGINT)
    time.sleep(0.5)
    assert driver.poll() is None  # the first one only stopped the run
    driver.send_signal(signal.SIGINT)
    _, stderr = driver.communicate(timeout=30)

    assert driver.returncode != 0 and "KeyboardInterrupt" in stderr
    assert not Path(f"{out}.profile").exists()
    # The abort killed the program too.
    server = int(Path(f"{out}.ready").read_text())
    deadline = time.monotonic() + 10
    while pid_alive(server) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert pid_alive(server) is not True


@posix_only
def test_stop_after_stops_the_run_as_ctrl_c_would(tmp_path: Path) -> None:
    out = tmp_path / "server"
    start = time.monotonic()
    run = run_command(_python(_SERVER) + f" {out} 0", timeout=30, stop_after=1)

    assert run.stopped and run.ok and not run.timed_out
    assert Path(f"{out}.profile").read_text() == "profile"
    assert time.monotonic() - start < 20


@posix_only
def test_a_stopped_program_that_does_not_exit_still_times_out(tmp_path: Path) -> None:
    out = tmp_path / "server"
    run = run_command(_python(_SERVER) + f" {out} 1", timeout=2, stop_after=0.5)

    assert run.stopped and run.timed_out and run.exit_code is None


def test_a_run_that_ends_by_itself_is_not_stopped() -> None:
    run = run_command(_python("pass"), timeout=30, stoppable=True)
    assert run.ok and not run.stopped


@pytest.mark.skipif(sys.platform != "win32", reason="POSIX sends SIGINT")
def test_stop_after_is_refused_on_windows() -> None:
    with pytest.raises(ValueError):
        run_command(_python("pass"), stop_after=1)


@posix_only
def test_a_stop_reaches_a_program_even_when_the_runner_ignores_sigint() -> None:
    # Started in the background by a non-interactive shell, repowise inherits
    # SIGINT ignored; the program it starts must not, or --duration stops nothing.
    code = (
        "import signal, sys\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "from repowise.core.command_runner import run_command\n"
        "run = run_command('sleep 30', timeout=20, stop_after=0.5)\n"
        "assert signal.getsignal(signal.SIGINT) == signal.SIG_IGN\n"
        "print(run.stopped, run.timed_out, run.seconds < 10)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)

    assert done.stdout.split() == ["True", "False", "True"], done.stderr


_VALUE = "RW_RUNNER_VALUE"
_PERCENT_ARGUMENTS = [
    f"%{_VALUE}%",
    f"--grep=%{_VALUE}:~0,1%",
    f"%{_VALUE}:a=b%",
    f'"%{_VALUE}%"',
    f"^%{_VALUE}%",
    f"%%{_VALUE}%%",
    "%CD%",
    "%CMDCMDLINE:~0,1%",
    "%TIME%",
    "%=C:%",
    "--format=%cd%n%s",
    "--format=%h%n%s",
    "100%",
    "%&%",
]


@pytest.mark.parametrize("argument", _PERCENT_ARGUMENTS)
def test_an_argument_rendered_for_cmd_names_no_variable(monkeypatch, argument: str) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv(_VALUE, "x&y")
    line = render_command(("tool", argument))
    # ``%^NAME%`` is a name no environment has.
    assert not re.search(r"%[^^%][^%]*%", line)


@pytest.mark.skipif(sys.platform != "win32", reason="runs cmd.exe")
@pytest.mark.parametrize("argument", _PERCENT_ARGUMENTS)
def test_an_argument_with_percent_signs_arrives_as_typed(monkeypatch, argument: str) -> None:
    monkeypatch.setenv(_VALUE, "x&y")
    code = "import json, sys; print(json.dumps(sys.argv[1:]))"
    run = run_command(render_command((sys.executable, "-c", code, argument, "&", argument)))
    assert json.loads(run.output_tail) == [argument, "&", argument]


@pytest.mark.parametrize("name", [_VALUE, f"{_VALUE}:~0,1", "CD", "cmdcmdline:~0,1", "=C:"])
def test_a_program_path_cmd_would_expand_is_refused(monkeypatch, name: str) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv(_VALUE, "x&y")
    with pytest.raises(UnrenderableCommandError, match="would expand"):
        render_command((rf"C:\a %{name}%\tool.exe", "arg"))


def test_a_program_path_with_an_unknown_percent_pair_is_kept(monkeypatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    assert render_command((r"C:\50%rw_none% off\tool.exe", "arg")) == r'"C:\50%rw_none% off\tool.exe" arg'
