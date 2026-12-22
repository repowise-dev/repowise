"""Each document's extracted references, cached across runs.

Extraction is a pure function of a document's path and text, and an update
re-ran it for every document in the repository when one file changed. Its
result is cached under ``(path, text hash)``. Resolution, which depends on the
rest of the tree, always runs.

Kept by :mod:`repowise.core.file_facts`; the fingerprint covers the extractor
modules' source, the language registry and the test-path rules. Ceiling: a
behavior change in a helper outside those modules needs one of them touched.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from repowise.core.file_facts import FileFacts, fact_fingerprint

_CACHE_FILENAME = "doc_drift_extract_cache.pkl"
# Every module whose code decides an extraction result: the extractor, and the
# language registry and test-path rules it consults.
_EXTRACTOR_SOURCES = (
    "analysis/doc_drift/extractor.py",
    "analysis/doc_drift/models.py",
    "analysis/doc_drift/constants.py",
    "analysis/doc_drift/extract_cache.py",
    "ingestion/languages/registry.py",
    "test_paths.py",
    "file_facts.py",
)

Extracted = tuple[list[Any], list[Any]]


@lru_cache(maxsize=1)
def extract_fingerprint() -> str | None:
    """Digest of what decides an extraction besides the text; ``None`` disables the cache."""
    return fact_fingerprint(*_EXTRACTOR_SOURCES)


class ExtractCache(FileFacts[Extracted]):
    """``(path, text hash) -> (references, suppressed)``, persisted when given a directory."""

    def __init__(self, cache_dir: Path | str | None = None) -> None:
        super().__init__(
            cache_dir, _CACHE_FILENAME, extract_fingerprint() if cache_dir is not None else None
        )

    def lookup(self, path: str, text: str, compute: Callable[[], Extracted]) -> Extracted:
        """*compute*'s result for *path* with *text*, from the cache when the text is unchanged.

        Callers must not mutate the result: a hit is shared, not copied.
        """
        if self._path is None:
            return compute()
        digest = hashlib.sha1(text.encode("utf-8", "surrogatepass"), usedforsecurity=False)
        return self.fact((path, digest.hexdigest()), compute)
