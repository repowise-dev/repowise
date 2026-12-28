"""What reading a file would have cost the agent making this call.

The one place an MCP counterfactual sizes a Read. A tool that stands in for
reading a file credits what one rangeless Read of it returns (the first
2,000 lines), on the same ``floor(chars / 4)`` scale as everything else, with
Claude Code's line-number gutter when Claude Code is the caller. Other hosts
read without one, so they get bare content.
"""

from __future__ import annotations

import hashlib
from itertools import islice
from pathlib import Path
from typing import Any

from repowise.core.distill.budget import READ_DEFAULT_LINES, estimate_read_tokens, rangeless_read
from repowise.core.private_paths import servable_path

from . import interaction

#: The only caller whose Read adds a gutter, as its agent registry slug.
_NUMBERED_READ_AGENT = "claude_code"


def _numbered() -> bool:
    live = interaction.current()
    return live is not None and live.agent == _NUMBERED_READ_AGENT


def read_tokens(text: str) -> int:
    """Tokens one rangeless Read of a file holding *text* costs the calling agent."""
    return estimate_read_tokens(rangeless_read(text), numbered=_numbered())


def read_credit(root: Any, path: str, text: str) -> int:
    """Tokens a call serving part of a file may claim for not reading it.

    One Read of a file gives the agent every symbol in it, so a connection
    earns the credit once per file content. A later slice of the same content
    earns 0; after an edit the agent would have to read the file again.
    """
    location = str((Path(str(root)) / path).resolve())
    read = hashlib.sha256(f"{location}\0{text}".encode(errors="replace")).digest()
    return read_tokens(text) if interaction.first_credit(read) else 0


def file_read_tokens(root: Any, path: str) -> int | None:
    """:func:`read_tokens` for a repo file, or None when it cannot be read as text.

    Reads only the lines a rangeless Read returns. Refuses a private file or a
    path outside *root*: an index row or a citation is not a trust boundary.
    """
    abs_path = servable_path(str(root), path)
    if abs_path is None:
        return None
    try:
        with abs_path.open(encoding="utf-8", errors="replace") as handle:
            text = "".join(islice(handle, READ_DEFAULT_LINES))
    except (OSError, ValueError):
        return None
    if "\x00" in text:
        return None
    tokens = read_tokens(text)
    note_served(path, tokens)
    return tokens


def note_served(path: str, tokens: int) -> None:
    """Note on the live call that it served *path* in place of a Read. Never raises.

    Every caller is a counterfactual that already sized the Read, so this adds
    no file access. The event write turns the notes into "files not opened".
    """
    try:
        live = interaction.current()
        if live is not None and isinstance(path, str) and path:
            live.note_avoided_file(path.replace("\\", "/"), tokens)
    except Exception:
        return
