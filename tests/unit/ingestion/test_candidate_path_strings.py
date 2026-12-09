"""``is_candidate_source_path`` reads a path's last part and suffix from the string;
these pin both to what pathlib answers."""

from __future__ import annotations

from pathlib import Path

import pytest

from repowise.core.ingestion.languages.specs.salesforce_flow import is_legacy_flow_path
from repowise.core.ingestion.traverser import _last_part, _name_suffix

_PATHS = [
    "a/b.py",
    "b.py",
    "a/b/",
    "./a.py",
    "a/.",
    ".",
    "",
    "/",
    "a//b.txt",
    "a/..",
    "pkg/x..py",
    "dir/.bashrc",
    "foo.",
    "a/foo.",
    "a.tar.gz",
    "noext",
    "..",
    "./",
    ".x.py",
    "force-app/main/default/flows/My_Flow-1.flow",
    "src/types.js.flow",
    "a b/c d.ts ",
    "C:Makefile",
    "src/..py",
    ".eslintrc.js",
    "..",
    "C:x",
    "a:b",
    "//h/s",
    "//h/s/x.py",
    "a/C:x.py",
]


@pytest.mark.parametrize("path", _PATHS)
def test_last_part_is_pathlibs(path: str) -> None:
    parts = Path(path).parts
    assert _last_part(path) == (parts[-1] if parts else "")


@pytest.mark.parametrize("path", _PATHS)
def test_name_suffix_is_pathlibs(path: str) -> None:
    name = _last_part(path)
    if name:
        assert _name_suffix(name) == Path(name).suffix


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("force-app/main/default/flows/My_Flow-1.flow", True),
        (r"flows\My_Flow-2.FLOW", True),
        ("flows/types.js.flow", False),
        ("src/flows/readme.md", False),
        ("src/app.py", False),
    ],
)
def test_legacy_flow_path(path: str, expected: bool) -> None:
    assert is_legacy_flow_path(path) is expected
