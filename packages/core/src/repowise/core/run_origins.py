"""The ``code_origin`` of every file of the run in hand, before its health pass stores it."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from .code_origin import code_origin
from .copied_code import read_head


class RunOrigins(Mapping[str, str]):
    """``code_origin`` of the files a run parsed, as its health pass stores it.

    A run over a graph read back from the store holds no texts: they are read
    from the disk its files were parsed from. Without a *repo_path* the held
    texts and the paths decide alone.
    """

    def __init__(
        self,
        repo_path: Path | None,
        parsed_files: Iterable[Any],
        source_map: Mapping[str, bytes],
        generated: Iterable[str] = (),
    ) -> None:
        from repowise.core.git_refs import project_name

        self._root = repo_path
        self._project = project_name(repo_path) if repo_path else None
        self._files = {pf.file_info.path: pf.file_info for pf in parsed_files}
        self._sources = source_map
        self._read: dict[str, str] = dict.fromkeys(generated, "generated")

    def __getitem__(self, path: str) -> str:
        if path not in self._read:
            text = self._sources.get(path)
            if text is None and self._root:
                text = read_head(str(self._root / path))
            self._read[path] = code_origin(
                path,
                text,
                is_test=bool(self._files[path].is_test),
                project=self._project,
                repo_root=self._root,
            )
        return self._read[path]

    def __iter__(self) -> Iterator[str]:
        return iter({**self._files, **self._read})

    def __len__(self) -> int:
        return len({**self._files, **self._read})


def origins_of_run(run: Any) -> RunOrigins:
    """The origins of a generation run's files, one answer per file for all its pages."""
    cached = getattr(run, "_origins_cache", None)
    if cached is None:
        root = Path(run.repo_path) if run.repo_path else None
        cached = run._origins_cache = RunOrigins(root, run.parsed_files, run.source_map)
    return cached


def origins_of_build(graph_builder: Any, parsed_files: Iterable[Any]) -> Mapping[str, str]:
    """The origins the run judged its routes by, else those of *parsed_files*."""
    held = getattr(graph_builder, "held_routes", None)
    if held is not None and held.origins is not None:
        return held.origins
    root = getattr(graph_builder, "_repo_path", None)
    if root is None:
        return {}
    return RunOrigins(Path(root), parsed_files, getattr(graph_builder, "_source_map", None) or {})
