"""Running git for the one-pass read: everything raises :class:`GiveUpError`, nothing hangs."""

from __future__ import annotations

import contextlib
import os
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

from .._constants import _PACK_WINDOW_OPTIONS

_PACK_OPTIONS = tuple(arg for option in _PACK_WINDOW_OPTIONS for arg in ("-c", option))


class GiveUpError(Exception):
    """The pass cannot answer for this repository; the files are blamed one by one."""


def _program() -> str | None:
    """The git to start, ``None`` when the real one is not found.

    On Windows the ``git`` on the PATH is usually a launcher that starts the
    real one. Killing it at a deadline leaves the real one running with our
    pipes, and the read goes on waiting. So the real one is started directly.
    """
    if os.name != "nt":
        return "git"
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        asked = subprocess.run(
            ["git", "--exec-path"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
        folder = Path(os.fsdecode(asked.stdout.strip()))
        if asked.returncode == 0:
            # MinGit has it only in ``mingw64/bin``, beside ``mingw64/libexec/git-core``.
            for program in (folder / "git.exe", folder.parent.parent / "bin" / "git.exe"):
                if program.is_file():
                    return str(program)
    return None


class StopSignal:
    """Ends a pass from another thread, together with the git it is waiting for."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: set[subprocess.Popen[bytes]] = set()
        self.stopped = False

    def stop(self) -> None:
        with self._lock:
            self.stopped = True
            for proc in self._running:
                proc.kill()

    @contextlib.contextmanager
    def ends(self, proc: subprocess.Popen[bytes]) -> Iterator[None]:
        """Have :meth:`stop` kill *proc* while the block runs."""
        with self._lock:
            self._running.add(proc)
            if self.stopped:
                proc.kill()
        try:
            yield
        finally:
            with self._lock:
                self._running.discard(proc)


class Git:
    """git at *cwd* with one deadline and one stop signal for every call together.

    *program* is the git another one of the same pass already found; without it
    the first call looks, which starts a process on Windows.
    """

    def __init__(
        self,
        cwd: str | Path,
        deadline: float,
        env: Mapping[str, str] | None = None,
        stop: StopSignal | None = None,
        program: str | None = None,
    ) -> None:
        self.cwd = str(cwd)
        self.deadline = deadline
        self.env = env
        self.stop = stop or StopSignal()
        self.program = program

    def left(self) -> float:
        """Seconds to the deadline; raises :class:`GiveUpError` once the pass must end."""
        left = self.deadline - time.monotonic()
        if left <= 0 or self.stop.stopped:
            raise GiveUpError("stopped" if self.stop.stopped else "out of time")
        return left

    def run(self, *args: str, given: bytes = b"", ok: Sequence[int] = (0,)) -> bytes:
        """The command's output; *ok* are the exit codes that mean an answer."""
        with self._started(args, subprocess.PIPE, subprocess.PIPE) as proc:
            out, err = proc.communicate(given)
        self.left()  # a killed git may exit with a code that is in *ok*
        if proc.returncode not in ok:
            reason = err.decode("utf-8", "replace").strip()[:200]
            raise GiveUpError(f"git {args[0]} exited {proc.returncode}: {reason}")
        return out

    @contextlib.contextmanager
    def open(self, *args: str, talks: bool = False) -> Iterator[subprocess.Popen[bytes]]:
        """A running command, killed at the deadline or when the block fails.

        A read from a killed command ends early, so its exit code is checked
        before the block's work counts.
        """
        stdin = subprocess.PIPE if talks else subprocess.DEVNULL
        with self._started(args, stdin, subprocess.DEVNULL) as proc:
            yield proc
            if proc.stdin is not None:
                proc.stdin.close()
            if proc.wait() != 0:
                raise GiveUpError(f"git {args[0]} exited {proc.returncode}")

    @contextlib.contextmanager
    def _started(
        self, args: Sequence[str], stdin: int, stderr: int
    ) -> Iterator[subprocess.Popen[bytes]]:
        self.left()
        self.program = self.program or _program()
        if self.program is None:
            raise GiveUpError("only a launcher of git")
        left = self.left()  # the lookup may have taken some of it
        try:
            proc = subprocess.Popen(
                [self.program, *_PACK_OPTIONS, *args],
                cwd=self.cwd,
                env=self.env,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=stderr,
            )
        except OSError as exc:
            raise GiveUpError(f"git {args[0]}: {type(exc).__name__}") from exc
        timer = threading.Timer(left, proc.kill)
        timer.daemon = True
        try:
            timer.start()
            with self.stop.ends(proc):
                yield proc
        except OSError as exc:
            raise GiveUpError(f"git {args[0]}: {type(exc).__name__}") from exc
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    with contextlib.suppress(OSError):
                        pipe.close()


def chunks(
    proc: subprocess.Popen[bytes], separator: bytes, *, keep: int | None = None
) -> Iterator[bytes]:
    """The command's output in pieces that end at a *separator*; the last one may not.

    With *keep*, the middle of a longer entry may be left out: an entry's first
    *keep* bytes are always there, and one long entry is never held whole.
    """
    tail = b""
    while block := proc.stdout.read(1 << 20):  # type: ignore[union-attr]
        head, found, rest = (tail + block).rpartition(separator)
        tail = rest if keep is None else rest[:keep]
        if found:
            yield head + separator
    if tail:
        yield tail
