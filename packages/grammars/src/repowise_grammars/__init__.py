"""Prebuilt tree-sitter grammars repowise otherwise downloads on first use.

A platform wheel ships the libraries in ``libs/``. A build from the sdist ships
none, and ``libs_dir()`` returns ``None``, so repowise falls back to the
download.
"""

from __future__ import annotations

from pathlib import Path

LIBS_DIR = Path(__file__).parent / "libs"


def libs_dir() -> Path | None:
    """The folder holding the grammar libraries, or ``None`` when there are none."""
    if LIBS_DIR.is_dir() and any(LIBS_DIR.iterdir()):
        return LIBS_DIR
    return None
