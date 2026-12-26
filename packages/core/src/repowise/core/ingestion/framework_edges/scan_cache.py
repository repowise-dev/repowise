"""Per-file framework scan results, cached across runs.

Some framework handlers read every test or code file's text (an ``ast`` walk
for path strings, a tokenize pass for fixture requests, a word search for
Alembic), and an update re-ran them for the whole repository when one file
changed. Each of those scans is a pure function of one file's path and bytes,
so its result is cached under ``(scan, path, content hash)``, the parse
cache's key. Anything that depends on the rest of the repository (the path
set, the graph) is applied after the lookup and never cached.

Kept by :mod:`repowise.core.file_facts`; the fingerprint covers the scanner
modules' source, the parser schema version and the parser's grammars. Ceiling: a
behavior change in a helper outside those modules needs a ``PARSER_SCHEMA_VERSION``
bump.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar

from repowise.core.file_facts import FileFacts, fact_fingerprint

from ..parser.grammars import parser_dependency_versions

_CACHE_FILENAME = "framework_scan_cache.pkl"
# Every module whose code decides a cached scan result.
_SCANNER_SOURCES = (
    "ingestion/framework_edges/test_path_strings.py",
    "ingestion/framework_edges/pytest_edges.py",
    "ingestion/framework_edges/alembic_runner.py",
    "ingestion/framework_edges/scan_cache.py",
    "ingestion/framework_edges/unity.py",
    "ingestion/spring_beans.py",
    "ingestion/extractors/helpers.py",
    "ingestion/extractors/synthetic_symbols/lombok.py",
    "ingestion/languages/python_strings.py",
    "ingestion/source_text.py",
    "pyparse.py",
    "file_facts.py",
)

T = TypeVar("T")


@lru_cache(maxsize=1)
def scan_fingerprint() -> str | None:
    """Digest of what decides a scan besides the file bytes; ``None`` disables the cache."""
    try:
        from repowise.core.upgrade.version import PARSER_SCHEMA_VERSION
    except Exception:
        return None
    sources = fact_fingerprint(*_SCANNER_SOURCES)
    grammars = parser_dependency_versions()
    return sources and f"parser-schema:{PARSER_SCHEMA_VERSION}|grammars:{grammars}|{sources}"


class ScanCache(FileFacts[Any]):
    """``(scan, path, content hash) -> result`` store, persisted when given a directory."""

    def __init__(self, cache_dir: Path | str | None = None) -> None:
        super().__init__(
            cache_dir, _CACHE_FILENAME, scan_fingerprint() if cache_dir is not None else None
        )

    def lookup(self, scan: str, parsed: Any, compute: Callable[[], T]) -> T:
        """*compute*'s result for *parsed*'s bytes, from the cache when they are unchanged.

        Callers must not mutate the result: a hit is shared, not copied.
        """
        content_hash = getattr(parsed, "content_hash", "")
        if not content_hash:
            return compute()
        return self.fact((scan, parsed.file_info.path, content_hash), compute)


def scans_of(ctx: Any) -> ScanCache:
    """The run's scan cache on *ctx*, or a throwaway one for a caller that set none."""
    scans = getattr(ctx, "framework_scans", None)
    return scans if scans is not None else ScanCache()
