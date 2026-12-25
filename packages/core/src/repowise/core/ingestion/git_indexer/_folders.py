"""Deleting a scratch folder that git wrote into."""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import sys
from pathlib import Path
from typing import Any


def remove_tree(folder: str | Path) -> None:
    """Delete *folder* and all it holds; best effort.

    Git leaves its object files read-only, and Windows will not unlink those.
    """
    if sys.version_info >= (3, 12):
        shutil.rmtree(folder, onexc=_unlink_read_only)
    else:
        shutil.rmtree(folder, onerror=_unlink_read_only)


def _unlink_read_only(_failed: Any, path: str, _error: Any) -> None:
    with contextlib.suppress(OSError):
        if not os.path.isdir(path):
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            os.unlink(path)
