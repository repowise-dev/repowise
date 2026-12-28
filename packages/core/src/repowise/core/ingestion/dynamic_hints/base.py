from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field  # noqa: F401  — re-exported
from pathlib import Path
from typing import Any

from ..models import DynamicKind
from ._walk import iter_files, iter_glob


@dataclass
class DynamicEdge:
    source: str  # repo-relative path
    target: str  # repo-relative path
    # The hint kind, not the graph edge type: `EdgesMixin.add_dynamic_edges`
    # prefixes anything not already starting with "dynamic", so `url_route`
    # lands in the graph as `dynamic_url_route`.
    edge_type: DynamicKind
    hint_source: str  # extractor name
    weight: float = 1.0
    # The target's symbols the runtime reaches. Empty means the whole module:
    # a ``dynamic_uses`` edge without names counts every public symbol as used.
    imported_names: tuple[str, ...] = ()


class DynamicHintExtractor(ABC):
    name: str

    # Shared walk snapshot, attached by HintRegistry.extract_all so the ~40
    # _rglob queries the extractor fleet issues replay ONE filesystem walk
    # instead of each walking the tree again. None -> live walk (direct
    # extractor use in tests keeps working unchanged).
    _walk_snapshot = None

    # Prebuilt DotNetProjectIndex, attached by HintRegistry.extract_all when
    # the caller already built one (the graph resolvers do, on every C# repo).
    # None -> extractors that need it build their own, as before.
    _dotnet_index = None

    # Ingestion's ``{repo-relative path: raw bytes}`` for the parsed files,
    # attached by HintRegistry.extract_all when the caller holds one, so an
    # extractor reading every file of a language reuses the parse pass's
    # bytes. None (or a missing path) -> read from disk.
    _source_map = None

    # :class:`.scan_cache.ScanCache`, attached by HintRegistry.extract_all when
    # the caller keeps one. None -> every file is scanned.
    _scan_cache = None

    @abstractmethod
    def extract(self, repo_root: Path) -> list[DynamicEdge]: ...

    def _scan(self, rel: str, text: str, scan: Callable[[str, str], Any]) -> Any:
        """``scan(text, rel)``, reused from the last run for a file whose text is unchanged.

        *scan* must be a pure function of its arguments that returns JSON lists.
        """
        if self._scan_cache is None:
            return scan(text, rel)
        return self._scan_cache.scan(self.name, rel, text, scan)

    def _rglob(self, root: Path, pattern: str) -> Iterator[Path]:
        """Pruned replacement for :py:meth:`pathlib.Path.rglob`.

        Skips ``node_modules``, ``.venv``, ``.next``, etc. so large
        polyrepos don't tank the dynamic-hints phase. See
        :mod:`dynamic_hints._walk` for the full prune list. Served from
        the registry's shared :class:`~repowise.core.fs_walk.WalkSnapshot`
        when one is attached.
        """
        if self._walk_snapshot is not None:
            return self._walk_snapshot.iter_glob(root, pattern)
        return iter_glob(root, pattern)

    def _rfiles(self, root: Path) -> Iterator[Path]:
        if self._walk_snapshot is not None:
            return self._walk_snapshot.iter_files(root)
        return iter_files(root)
