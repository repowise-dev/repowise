"""Windows reflow and safe fallback for Rich live progress."""

from __future__ import annotations

import io

import pytest
from rich.console import Console
from rich.progress import TextColumn

from repowise.cli.ui.progress import RichProgressCallback
from repowise.cli.ui.progress_display import ChecklistProgress, make_progress


def _console(*, terminal: bool) -> tuple[Console, io.StringIO]:
    buf = io.StringIO()
    console = Console(file=buf, width=120, force_terminal=terminal, color_system=None)
    return console, buf


@pytest.mark.parametrize("width", [75, 87])
@pytest.mark.parametrize("reflow", [True, False])
def test_windows_live_clears_only_the_rewrapped_frame(
    monkeypatch: pytest.MonkeyPatch, width: int, reflow: bool
) -> None:
    from types import SimpleNamespace

    from rich.text import Text

    from repowise.cli.ui import _windows_progress, progress_display

    monkeypatch.setattr(progress_display, "sys", SimpleNamespace(platform="win32"))
    console = Console(file=io.StringIO(), width=120, height=25, force_interactive=True)
    live = make_progress(console).live._live_render
    lines = ["Generating pages".ljust(105) + "3,284/3,288", "Writing".ljust(105) + "67/103"]
    live.set_renderable(Text("\n".join(lines)))
    list(console.render(live))
    console.width = width
    rows = ["Previous warning"]
    for line in lines:
        rows.extend([line[:width], line[width:]] if reflow else [line[:width]])
    monkeypatch.setattr(
        _windows_progress, "_cursor_rows", lambda console, width, limit: rows[-limit:]
    )

    control = live.position_cursor().segment.text
    # Rich erases from the cursor upwards, never reaching the warning.
    assert control.count("\x1b[2K") == (4 if reflow else 2)


def test_windows_live_keeps_rich_cleanup_when_console_unreadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from repowise.cli.ui import _windows_progress

    console, _ = _console(terminal=True)
    console.size = (120, 25)
    live = _windows_progress.WindowsLiveRender(console, make_progress(console).live._live_render)
    live.set_renderable("Generating pages " * 6)
    list(console.render(live))

    def unreadable(console: Console, width: int, limit: int) -> list[str]:
        assert console.width == 75
        raise OSError("no screen buffer")

    monkeypatch.setattr(_windows_progress, "_cursor_rows", unreadable)
    assert live.position_cursor().segment.text.count("\x1b[2K") == 1
    console.width = 75
    assert live.position_cursor().segment.text.count("\x1b[2K") == 1


@pytest.mark.parametrize(
    "rows",
    [
        ["Loading ", "", "more"],
        ["Lo ading", "more"],
        ["Loading ", "more!"],
        ["Loading", "more"],
        ["more"],
        [],
    ],
)
def test_windows_rejects_ambiguous_or_partial_frame(rows: list[str]) -> None:
    from repowise.cli.ui._windows_progress import _matched_height

    assert _matched_height(["Loading more"], rows, 8) == 0


def test_windows_preserves_renderer_settings_and_skips_unknown_layouts() -> None:
    from repowise.cli.ui._windows_progress import WindowsLiveRender, install_windows_render

    console, _ = _console(terminal=False)
    live = make_progress(console).live
    original = live._live_render
    original.vertical_overflow = "crop"
    original.style = "bold"
    install_windows_render(live)
    assert isinstance(live._live_render, WindowsLiveRender)
    assert live._live_render.renderable is original.renderable
    assert live._live_render.vertical_overflow == "crop"
    assert live._live_render.style == "bold"
    live._live_render = original
    del original._shape
    install_windows_render(live)
    assert live._live_render is original


def test_windows_pipe_keeps_rich_renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from rich.live_render import LiveRender

    from repowise.cli.ui import progress_display

    monkeypatch.setattr(progress_display, "sys", SimpleNamespace(platform="win32"))
    console, _ = _console(terminal=False)
    assert type(make_progress(console).live._live_render) is LiveRender


@pytest.mark.parametrize("final_width", [75, 120])
def test_windows_width_change_during_read_falls_back_to_rich(
    monkeypatch: pytest.MonkeyPatch, final_width: int
) -> None:
    from repowise.cli.ui import _windows_progress

    console, _ = _console(terminal=True)
    console.size = (120, 25)
    live = _windows_progress.WindowsLiveRender(console, make_progress(console).live._live_render)
    line = "Generating pages".ljust(105) + "3,284/3,288"
    live.set_renderable(line)
    list(console.render(live))
    console.width = 87

    def change_width(console: Console, width: int, limit: int) -> list[str]:
        console.width = final_width
        return [line[:width], line[width:]]

    monkeypatch.setattr(_windows_progress, "_cursor_rows", change_width)
    assert live.position_cursor().segment.text.count("\x1b[2K") == 1
    assert console.width == final_width


def test_windows_terminal_reflows_full_rows_with_indented_continuation() -> None:
    from repowise.cli.ui._windows_progress import _matched_height

    lines = ["Progress1234", "      pages ", "Writing12345", "       left "]
    rows = ["Warning ", "Progress", "1234    ", "  pages ", "Writing1", "2345    ", "   left "]
    assert _matched_height(lines, rows, 8) == 6
    rows[3] = " pages  "
    assert _matched_height(lines, rows, 8) == 0


@pytest.mark.parametrize("emoji", ["🦉", "\ufffd"])
def test_console_host_wide_cells_preserve_the_preceding_notice(emoji: str) -> None:
    from repowise.cli.ui._windows_progress import _matched_height

    rows = ["Warning ", "scc-文件", f"-{emoji} done"]
    assert _matched_height(["scc-文件-🦉 done"], rows, 8) == 2
    assert _matched_height(["scc-文書-🦉 done"], rows, 8) == 0


@pytest.mark.parametrize("exit_mode", ["stop", "failed", "interrupt"])
def test_windows_resize_at_live_shutdown(monkeypatch: pytest.MonkeyPatch, exit_mode: str) -> None:
    from types import SimpleNamespace

    from repowise.cli.ui import _windows_progress, progress_display

    monkeypatch.setattr(progress_display, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("TERM", "xterm")
    buf = io.StringIO()
    console = Console(
        file=buf, width=120, height=25, force_terminal=True, color_system=None, legacy_windows=False
    )
    label = "Generating pages".ljust(105) + "3,284/3,288"
    rows = ["Previous warning", label[:75], label[75:]]
    monkeypatch.setattr(_windows_progress, "_cursor_rows", lambda *args: rows)
    bar = ChecklistProgress(TextColumn("{task.description}"), console=console, auto_refresh=False)
    cb = RichProgressCallback(bar, console)
    try:
        with bar:
            cb.on_phase_start("generation", 3288)
            bar.update(bar.tasks[0].id, description=label)
            bar.refresh()
            offset = buf.tell()
            console.width = 75
            if exit_mode == "failed":
                cb.on_phase_failed("generation")
            elif exit_mode == "interrupt":
                raise KeyboardInterrupt
    except KeyboardInterrupt:
        assert exit_mode == "interrupt"
    cleanup = buf.getvalue()[offset:]
    assert cleanup.count("\x1b[2K") == 2
    assert "✓" not in cleanup
    assert "3,284" not in cleanup


def test_windows_keeps_original_renderer_if_rich_layout_changes() -> None:
    from repowise.cli.ui._windows_progress import install_windows_render

    console, _ = _console(terminal=False)
    live = make_progress(console).live
    original = live._live_render
    del original.vertical_overflow
    install_windows_render(live)
    assert live._live_render is original


def test_non_windows_skips_buffer_access(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from repowise.cli.ui import _windows_progress as win

    monkeypatch.setattr(win, "sys", SimpleNamespace(platform="linux"))
    assert win._cursor_rows(Console(), 75, 8) == []


@pytest.fixture
def screen(monkeypatch: pytest.MonkeyPatch):
    """Simulate a four-column Win32 buffer with scrollback above row 2."""
    import ctypes
    import sys
    from ctypes import wintypes
    from types import SimpleNamespace

    from repowise.cli.ui import _windows_progress as win

    class Info(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes._COORD),
            ("dwCursorPosition", wintypes._COORD),
            ("srWindow", wintypes.SMALL_RECT),
        ]

    info = Info(wintypes._COORD(4, 25), wintypes._COORD(0, 3), wintypes.SMALL_RECT(0, 2, 3, 8))
    kernel = SimpleNamespace()
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    monkeypatch.setattr(win, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(get_osfhandle=lambda fd: 1))
    monkeypatch.setitem(
        sys.modules,
        "rich._win32_console",
        SimpleNamespace(GetConsoleScreenBufferInfo=lambda h: Info.from_buffer_copy(info)),
    )
    return Console(file=sys.__stdout__), info, kernel


@pytest.mark.parametrize("left,right,cursor", [(0, 2, 3), (1, 3, 3), (0, 3, 1), (0, 3, 9)])
def test_windows_skips_partial_viewports_and_offscreen_cursors(screen, left, right, cursor):
    from repowise.cli.ui._windows_progress import _cursor_rows

    console, info, kernel = screen
    info.srWindow.Left, info.srWindow.Right = left, right
    info.dwCursorPosition.Y = cursor
    kernel.ReadConsoleOutputW = lambda *args: pytest.fail("should not read outside the viewport")
    assert _cursor_rows(console, 4, 8) == []


@pytest.mark.parametrize("result", ["complete", "failed", "clipped", "moved"])
def test_windows_reads_only_stable_visible_cells(screen, result):
    import ctypes
    from ctypes import wintypes

    from repowise.cli.ui._windows_progress import _cursor_rows

    console, info, kernel = screen
    reads = []

    def read(handle, cells, size, origin, rect):
        region = ctypes.cast(rect, ctypes.POINTER(wintypes.SMALL_RECT)).contents
        reads.append((region.Left, region.Top, region.Right, region.Bottom))
        for cell, char in zip(cells, "a文文bnext", strict=True):
            cell.char = char
        cells[2].attributes = 0x0200  # Trailing half of the two-cell glyph.
        if result == "clipped":
            region.Top += 1
        if result == "moved":
            info.dwCursorPosition.Y += 1
        return result != "failed"

    kernel.ReadConsoleOutputW = read
    expected = ["a文b", "next"] if result == "complete" else []
    assert _cursor_rows(console, 4, 8) == expected
    assert reads == [(0, 2, 3, 3)]


@pytest.mark.parametrize(
    "line, rows, expected",
    [
        ("1234567文件", ["1234567 ", "文件    "], 2),
        ("1234567文件12345", ["1234567 ", "文件1234", "5       "], 3),
        ("1234567文件", ["1234567!", "文件    "], 0),
        ("1234567文件", ["1234567 ", "文書    "], 0),
        ("1234567ab", ["1234567 ", "ab      "], 0),
        ("1234567文 件", ["1234567 ", "文件    "], 0),
    ],
)
def test_wide_glyph_at_wrap_boundary(line: str, rows: list[str], expected: int) -> None:
    from repowise.cli.ui._windows_progress import _matched_height

    assert _matched_height([line], ["Warning ", *rows], 8) == expected


@pytest.mark.parametrize("changes", [(75, 75), (120, 120), (82, 75)])
def test_resize_burst_uses_final_width_before_redraw(monkeypatch, changes):
    from types import SimpleNamespace

    from repowise.cli.ui import _windows_progress as win

    console, _ = _console(terminal=True)
    console.size = (120, 25)
    live = win.WindowsLiveRender(console, make_progress(console).live._live_render)
    line = "Generating pages".ljust(105) + "3,284/3,288"
    live.set_renderable(line)
    list(console.render(live))
    widths = []
    pending = iter(changes)
    final_width = changes[-1]

    def resize(delay):
        console.width = next(pending)

    def read(console, width, limit):
        widths.append(width)
        return [line[:width], line[width:]]

    monkeypatch.setattr(win, "time", SimpleNamespace(sleep=resize))
    monkeypatch.setattr(win, "_cursor_rows", read)
    console.width = 87
    cleanup = live.position_cursor().segment.text
    assert widths == ([75] if final_width == 75 else [])
    assert cleanup.count("\x1b[2K") == (2 if final_width == 75 else 1)
