"""No tracked OSS file names a private plugin package.

Hosted appends its own entries to the first-party plugin catalog; the open
source code, docs and plugins never name those packages. Fails with
``path:line`` for each hit. The names are built from parts so this file never
matches itself.
"""

from __future__ import annotations

import pathlib
import subprocess

_ROOT = pathlib.Path(__file__).resolve().parents[2]

_PRIVATE = ("ji" + "ra", "gra" + "fana", "integ" + "rations")
_PATTERN = "repowise[-_](" + "|".join(_PRIVATE) + ")"
#: Where the OSS surface lives: code, docs, plugins, the top-level Markdown files
#: and the packaging files that would name a dependency.
_PATHS = ("packages", "docs", "plugins", ":(glob)*.md", ":(glob)*.toml", "uv.lock")


def test_no_tracked_file_names_a_private_plugin_package() -> None:
    proc = subprocess.run(
        ["git", "grep", "-I", "-n", "-i", "-E", _PATTERN, "--", *_PATHS],
        cwd=_ROOT,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode in (0, 1), proc.stderr  # 1: no match
    assert proc.stdout == "", f"private plugin package named in:\n{proc.stdout}"
