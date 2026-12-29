"""Rich 13 adapter for Windows rewrapping an already printed live display."""

from __future__ import annotations

import sys
import time
from typing import TYPE_CHECKING

from rich.cells import cell_len, get_character_cell_size
from rich.console import Console, ConsoleOptions, RenderResult
from rich.control import Control
from rich.live import Live
from rich.live_render import LiveRender
from rich.segment import Segment

if TYPE_CHECKING:
    from rich._win32_console import CONSOLE_SCREEN_BUFFER_INFO


def install_windows_render(live: Live) -> None:
    """Keep Rich's own renderer for unknown layouts and custom renderers."""
    original = getattr(live, "_live_render", None)
    if type(original) is not LiveRender or not hasattr(original, "_shape"):
        return
    try:
        renderer = WindowsLiveRender(live.console, original)
    except (AttributeError, TypeError):
        return
    live._live_render = renderer


def _visible_row_count(info: CONSOLE_SCREEN_BUFFER_INFO, width: int, limit: int) -> int:
    """Only match full rows between the top of the viewport and the cursor."""
    window = info.srWindow
    if (info.dwSize.X, window.Left, window.Right) != (width, 0, width - 1):
        return 0
    bottom = info.dwCursorPosition.Y
    if not window.Top <= bottom <= window.Bottom:
        return 0
    return min(limit, bottom - window.Top + 1)


def _cursor_rows(console: Console, width: int, limit: int) -> list[str]:
    """Only trust a complete read from a stable, visible screen buffer."""
    if sys.platform != "win32":
        return []

    import ctypes
    import msvcrt
    from ctypes import wintypes

    from rich._win32_console import GetConsoleScreenBufferInfo

    handle = wintypes.HANDLE(msvcrt.get_osfhandle(console.file.fileno()))
    info = GetConsoleScreenBufferInfo(handle)
    count = _visible_row_count(info, width, limit)
    if count <= 0:
        return []
    bottom = info.dwCursorPosition.Y

    # Read a rectangle of cells. A character count alone cannot distinguish
    # a partial read from a complete row containing double-width glyphs.
    class Cell(ctypes.Structure):
        _fields_ = [("char", wintypes.WCHAR), ("attributes", wintypes.WORD)]

    cells = (Cell * (width * count))()
    region = wintypes.SMALL_RECT(0, bottom - count + 1, width - 1, bottom)
    requested = bytes(region)
    if not ctypes.windll.kernel32.ReadConsoleOutputW(
        handle, cells, wintypes._COORD(width, count), wintypes._COORD(), ctypes.byref(region)
    ):
        return []
    if bytes(region) != requested or bytes(GetConsoleScreenBufferInfo(handle)) != bytes(info):
        return []
    # COMMON_LVB_TRAILING_BYTE marks the second cell of a wide glyph.
    return [
        "".join(cell.char for cell in cells[i : i + width] if not cell.attributes & 0x0200)
        for i in range(0, len(cells), width)
    ]


def _matched_height(lines: list[str], rows: list[str], width: int) -> int:
    """Match Console Host lines first, then Windows Terminal soft wraps."""
    if not rows or any(not line.strip(" ") for line in lines):
        return 0
    height = _match_rows(lines, rows, width)
    if height:
        return height
    # Terminal can reflow the next row with a completely filled row.
    # Preserve every space across that boundary, including indentation.
    old_width = max(map(cell_len, lines))
    groups: list[str] = []
    join = False
    for line in lines:
        if join:
            groups[-1] += line
        else:
            groups.append(line)
        join = not line.endswith(" ") and cell_len(line) == old_width
    return _match_rows(groups, rows, width) if len(groups) < len(lines) else 0


def _pad_wide_glyphs(line: str, width: int) -> str:
    """A two-cell glyph cannot start in the last column of a console row."""
    cells = 0
    padded = []
    for char in line:
        size = get_character_cell_size(char)
        if size == 2 and cells % width == width - 1:
            padded.append(" ")
            cells += 1
        padded.append(char)
        cells += size
    return "".join(padded)


def _line_height(line: str, rows: list[str], end: int, width: int) -> int:
    # Only trailing padding may be dropped. Never skip arbitrary blank rows.
    content = line.rstrip(" ")
    minimum = (cell_len(content) + width - 1) // width
    maximum = (cell_len(line) + width - 1) // width
    # CHAR_INFO stores a single UTF-16 unit. Console Host substitutes
    # U+FFFD for supplementary characters such as emoji.
    fallback = "".join(c if ord(c) <= 0xFFFF else "\ufffd" for c in content)
    for count in range(minimum, min(end, maximum) + 1):
        actual = "".join(rows[end - count : end]).rstrip(" ")
        if actual in (content, fallback):
            return count
    return 0


def _match_rows(lines: list[str], rows: list[str], width: int) -> int:
    end = len(rows)
    for line in reversed(lines):
        count = _line_height(line, rows, end, width)
        if not count:
            padded = _pad_wide_glyphs(line, width)
            count = _line_height(padded, rows, end, width)
        if not count:
            return 0
        end -= count
    return len(rows) - end


class WindowsLiveRender(LiveRender):
    """Correct Rich's previous height only when the console confirms a reflow."""

    def __init__(self, console: Console, original: LiveRender) -> None:
        super().__init__(original.renderable, original.style, original.vertical_overflow)
        self._console = console
        self._lines: list[str] = []

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        segments = list(super().__rich_console__(console, options))
        text = "".join(s.text for s in segments if isinstance(s, Segment) and not s.control)
        self._lines = text.split("\n")
        yield from segments

    def _settled_width(self, previous: int) -> int:
        """Coalesce successive resize events before Rich crops the next frame."""
        width = self._console.width
        if width < previous:
            # A resize can change the width between cursor positioning and
            # Console.print's final crop. Bound the wait even during a drag.
            for _ in range(2):
                time.sleep(0.05)
                current = self._console.width
                if current == width:
                    break
                width = current
        return width

    def _reflow_height(self, old_width: int, height: int) -> None:
        width = self._settled_width(old_width)
        if not 0 < width < old_width or len(self._lines) != height:
            return
        # Each row may lose one cell to a wide glyph at its boundary.
        usable = max(1, width - 1)
        limit = height * ((old_width + usable - 1) // usable)
        try:
            rows = _cursor_rows(self._console, width, limit)
        except (ImportError, OSError, ValueError, AttributeError, TypeError):
            return
        actual = _matched_height(self._lines, rows, width)
        if actual > height and self._console.width == width:
            self._shape = width, actual

    def position_cursor(self) -> Control:
        if self._shape and self._lines:
            self._reflow_height(*self._shape)
        return super().position_cursor()
