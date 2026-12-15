"""How ``repowise serve`` stops, and how it fails to start.

A stop (Ctrl-C, SIGTERM, Ctrl-Break) is a normal end for a long-running server:
it must clean up the web UI child and the lockfile and end without an error.
A startup failure must end on one line that says what to do, with a reason.
"""

from __future__ import annotations

import contextlib
import errno
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace

import click
import pytest

from repowise.cli.commands.serve_cmd import _frontend, _lock, _ports, command


class _FakeProc:
    def __init__(self, *, wait_raises: BaseException | None = None) -> None:
        self.calls: list[str] = []
        self._wait_raises = wait_raises
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.calls.append("terminate")

    def kill(self) -> None:
        self.calls.append("kill")
        self.returncode = -9

    def wait(self, timeout: float | None = None) -> int:
        self.calls.append("wait")
        if self._wait_raises is not None and self.returncode is None:
            raise self._wait_raises
        self.returncode = 0
        return 0


class TestStopFrontend:
    def test_graceful_exit_is_not_killed(self) -> None:
        proc = _FakeProc()
        _frontend._stop_frontend(proc)
        assert proc.calls == ["terminate", "wait"]

    def test_lingering_ui_is_killed_not_raised(self) -> None:
        # Next.js waits for open browser connections before exiting on SIGTERM.
        proc = _FakeProc(wait_raises=subprocess.TimeoutExpired("node", 5))
        _frontend._stop_frontend(proc)
        assert proc.calls == ["terminate", "wait", "kill", "wait"]

    def test_second_ctrl_c_while_waiting_kills(self) -> None:
        proc = _FakeProc(wait_raises=KeyboardInterrupt())
        _frontend._stop_frontend(proc)
        assert "kill" in proc.calls

    def test_already_exited_is_left_alone(self) -> None:
        proc = _FakeProc()
        proc.returncode = 0
        _frontend._stop_frontend(proc)
        assert proc.calls == []

    @pytest.mark.skipif(sys.platform == "win32", reason="terminate() already kills on Windows")
    def test_real_child_ignoring_sigterm_is_killed(self) -> None:
        code = (
            "import signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        assert proc.stdout is not None and proc.stdout.readline().strip() == "ready"
        start = time.monotonic()
        _frontend._stop_frontend(proc, grace=0.5)
        assert proc.poll() is not None
        assert time.monotonic() - start < 10


def _run_api_with(run, monkeypatch, tmp_path, proc=None):
    lock = tmp_path / "serve.lock.json"
    monkeypatch.setattr(_lock, "_serve_lock_path", lambda: lock)
    command._run_api(
        SimpleNamespace(run=run),
        host="127.0.0.1",
        port=17999,
        workers=1,
        ui_port=None,
        frontend_proc=proc,
    )
    return lock


class TestRunApi:
    def test_clean_stop_cleans_up_and_returns(self, monkeypatch, tmp_path) -> None:
        proc = _FakeProc()
        lock = _run_api_with(lambda *a, **k: None, monkeypatch, tmp_path, proc)
        assert not lock.exists()
        assert "terminate" in proc.calls

    def test_bind_race_names_the_port(self, monkeypatch, tmp_path) -> None:
        def run(*_a, **_k):
            try:
                raise OSError(errno.EADDRINUSE, "address already in use")
            except OSError:
                sys.exit(1)

        proc = _FakeProc()
        with pytest.raises(click.ClickException) as info:
            _run_api_with(run, monkeypatch, tmp_path, proc)
        assert info.value.reason == "port_in_use"
        assert "17999" in info.value.message and "--port" in info.value.message
        assert "terminate" in proc.calls

    def test_other_bind_error(self, monkeypatch, tmp_path) -> None:
        def run(*_a, **_k):
            try:
                raise OSError(errno.EINVAL, "invalid argument")
            except OSError:
                sys.exit(1)

        with pytest.raises(click.ClickException) as info:
            _run_api_with(run, monkeypatch, tmp_path)
        assert info.value.reason == "bind_failed"

    def test_app_startup_failure(self, monkeypatch, tmp_path) -> None:
        def run(*_a, **_k):
            sys.exit(3)  # uvicorn's STARTUP_FAILURE

        with pytest.raises(click.ClickException) as info:
            _run_api_with(run, monkeypatch, tmp_path)
        assert info.value.reason == "startup_failed"

    def test_sigterm_reraised_by_uvicorn_is_a_clean_stop(self, monkeypatch, tmp_path) -> None:
        # uvicorn re-raises the signal it caught after its graceful shutdown;
        # at the default handler that killed the process before any cleanup.
        before = signal.getsignal(signal.SIGTERM)
        seen: list[object] = []

        def run(*_a, **_k):
            seen.append(signal.getsignal(signal.SIGTERM))
            if seen[0] is not signal.default_int_handler:
                return  # raising at the default handler would kill the test run
            with contextlib.suppress(KeyboardInterrupt):  # what uvicorn.run does with it
                signal.raise_signal(signal.SIGTERM)

        if before is not signal.SIG_DFL:
            pytest.skip("SIGTERM already has a handler in this process")
        proc = _FakeProc()
        lock = _run_api_with(run, monkeypatch, tmp_path, proc)
        assert seen == [signal.default_int_handler]
        assert not lock.exists()
        assert "terminate" in proc.calls
        assert signal.getsignal(signal.SIGTERM) is before


def test_missing_uvicorn_is_one_line(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "uvicorn", None)
    with pytest.raises(click.ClickException) as info:
        command._import_uvicorn()
    assert info.value.reason == "uvicorn_missing"


class TestBadHost:
    def test_address_not_on_this_machine(self) -> None:
        # TEST-NET-1 is never assigned to a local interface.
        with pytest.raises(click.ClickException) as info:
            _ports._find_free_port("192.0.2.1", 17998, "API server")
        assert info.value.reason == "bad_host"
        assert "--host 192.0.2.1" in info.value.message

    def test_unresolvable_name(self) -> None:
        class _Sock:
            def bind(self, _addr):
                raise socket.gaierror(11001, "getaddrinfo failed")

        with pytest.raises(click.ClickException) as info:
            _ports._bind(_Sock(), "nosuchhost.invalid", 0)
        assert info.value.reason == "bad_host"

    def test_port_in_use_is_still_just_busy(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        try:
            assert _ports._is_port_free("127.0.0.1", sock.getsockname()[1]) is False
        finally:
            sock.close()

    @pytest.mark.skipif(not socket.has_ipv6, reason="no IPv6")
    def test_ipv6_literal_host_is_probed_on_ipv6(self) -> None:
        try:
            with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
                s.bind(("::1", 0))
        except OSError:
            pytest.skip("IPv6 loopback unavailable")
        port = _ports._find_free_port("::1", 17997, "API server")
        assert isinstance(port, int) and port > 0


def test_ipv6_off_does_not_fail_an_ipv4_host(monkeypatch) -> None:
    """With IPv6 disabled the extra ``::`` probe cannot bind; that is no reason to fail."""
    real_bind = _ports._bind

    def bind(sock, host, port):
        if host == "::":
            raise _ports._bad_host(host, OSError(errno.EADDRNOTAVAIL, "not available"))
        real_bind(sock, host, port)

    monkeypatch.setattr(_ports, "_bind", bind)
    port = _ports._find_free_port("127.0.0.1", 17996, "API server")
    assert isinstance(port, int) and port > 0
