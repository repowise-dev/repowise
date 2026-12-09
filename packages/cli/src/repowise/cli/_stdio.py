"""Standard I/O hardening for the repowise CLI.

Imported at the top of :mod:`repowise.cli` so it runs before any Rich
``Console`` is built. Centralised here (rather than inlined in
``__init__.py``) so the behavior is unit-testable.
"""

from __future__ import annotations

import contextlib
import sys
from typing import IO

#: What stdout could carry before it was reconfigured: the terminal's real
#: encoding, which decides whether glyphs print as Unicode or ASCII.
_original_stdout_encoding: str | None = None


def original_stdout_encoding() -> str | None:
    """Stdout's encoding as the process found it, before the UTF-8 reconfigure."""
    return _original_stdout_encoding


def _ensure_utf8_stdio() -> None:
    """Reconfigure ``sys.stdout``/``sys.stderr`` to UTF-8 with replacement.

    Windows shells (``cmd.exe``, default PowerShell) ship with a cp1252
    code page. Rich falls back to its legacy Windows renderer, which
    encodes every printed line through the active code page — any
    non-ASCII glyph in repowise's progress UI (``↳``, ``✓``) then raises
    ``UnicodeEncodeError`` and aborts the run mid-pipeline (issue #271).

    Reconfiguring with ``errors="replace"`` means even if the underlying
    console can't render a glyph, the write succeeds (substituting a
    placeholder) and the pipeline keeps running. ``errors="replace"`` is
    chosen over ``"backslashreplace"`` because the output is
    user-visible — a single ``?`` is friendlier than ``\\u21b3``.

    No-op on streams that lack ``reconfigure`` (e.g. when the CLI is
    embedded and stdout has been swapped for an arbitrary writer) and
    silently tolerant of any reconfigure failure — the original behavior
    is preserved in that case rather than masked by an exception.
    """
    global _original_stdout_encoding
    _original_stdout_encoding = getattr(sys.stdout, "encoding", None)
    for stream in (sys.stdout, sys.stderr):
        _reconfigure(stream)


def _reconfigure(stream: IO[str] | None) -> None:
    if stream is None:
        return
    reconfigure = getattr(stream, "reconfigure", None)
    if reconfigure is None:
        return
    # OSError: stream is detached or closed.
    # ValueError: unsupported argument on a non-text wrapper.
    with contextlib.suppress(OSError, ValueError):
        reconfigure(encoding="utf-8", errors="replace")


def stdin_is_console(stream: IO[str] | None = None, *, windows: bool | None = None) -> bool:
    """Whether *stream* (default stdin) is a terminal a person types into.

    On Windows ``isatty()`` is true for every character device, ``NUL``
    included, so a run with ``< NUL`` (how agents start a command with no
    input) would open a hidden prompt nobody answers. There the console API
    decides: ``GetConsoleMode`` succeeds only on a console input handle.
    *windows* exists for tests.
    """
    stream = sys.stdin if stream is None else stream
    if stream is None:
        return False
    try:
        if not stream.isatty():
            return False
    except (AttributeError, OSError, ValueError):  # closed, detached or no tty test
        return False
    if not (sys.platform == "win32" if windows is None else windows):
        return True
    return _windows_console(stream)


def _windows_console(stream: IO[str]) -> bool:
    """Whether *stream*'s handle is a Windows console input; False when it cannot be asked."""
    try:
        import ctypes
        import msvcrt
        from ctypes import wintypes

        handle = msvcrt.get_osfhandle(stream.fileno())
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_mode = kernel32.GetConsoleMode
        get_mode.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        get_mode.restype = wintypes.BOOL
        return bool(get_mode(handle, ctypes.byref(wintypes.DWORD())))
    except (AttributeError, ImportError, OSError, ValueError):
        return False
