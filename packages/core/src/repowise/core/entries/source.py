"""Reading the indexed files an entry is declared in."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from repowise.core.analysis.external_systems.links import IMPORT_TARGET_LANGUAGES

#: ``path -> lines`` of a repository file, empty when it cannot be read.
LineReader = Callable[[str], list[str]]


def line_reader(repo_root: Path | str | None, source_map: Mapping[str, bytes] | None) -> LineReader:
    """A memoised ``path -> lines`` over the bytes already read, else the disk."""
    cache: dict[str, list[str]] = {}
    root = Path(repo_root) if repo_root else None
    held = source_map or {}

    def read(path: str) -> list[str]:
        if path not in cache:
            raw = held.get(path)
            if raw is None and root is not None:
                try:
                    raw = (root / path).read_bytes()
                except OSError:
                    raw = b""
            cache[path] = (raw or b"").decode("utf-8", errors="replace").splitlines()
        return cache[path]

    return read


def file_paths(graph: Any) -> list[str]:
    """Files the index parsed. A graph read back from SQL types import targets as files too."""
    return [
        n
        for n, a in graph.nodes(data=True)
        if a.get("node_type") == "file" and a.get("language") not in IMPORT_TARGET_LANGUAGES
    ]
