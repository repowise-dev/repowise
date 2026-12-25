"""What each test file mocks, kept between index runs.

Reading a test's mocks parses the whole file, and an update parsed every test
in the repository again when one file changed. The answer depends only on the
text and the suffix, so it is kept under ``(suffix, sha1 of the text)``. Which
repository file each mocked name means still depends on the run.

Kept by :mod:`repowise.core.file_facts`; the fingerprint covers the readers,
the mock lexicon and the grammar releases.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from repowise.core.file_facts import FileFacts, fact_fingerprint

_CACHE_FILENAME = "test_mock_cache.pkl"
# Every module whose code decides what a test's text mocks.
_READER_SOURCES = (
    "analysis/health/mocks",
    "analysis/test_reach/mock_facts.py",
    "analysis/test_reach/mocks.py",
    "analysis/test_reach/mocks_java.py",
    "analysis/test_reach/mocks_js.py",
    "ingestion/languages",
    "ingestion/parser/grammars.py",
    "pyparse.py",
    "file_facts.py",
)


@lru_cache(maxsize=1)
def _fingerprint() -> str | None:
    """Digest of what decides a reading besides the text; ``None`` disables the cache."""
    from repowise.core.ingestion.parser.grammars import parser_dependency_versions

    sources = fact_fingerprint(*_READER_SOURCES)
    return None if sources is None else f"{parser_dependency_versions()}|{sources}"


class UnreadTestError(Exception):
    """A test could not be parsed now, for its text, no grammar or no memory.

    Never kept: the next run may read it.
    """


class MockFacts(FileFacts[Any]):
    """``(suffix, sha1 of text) -> mocks``, persisted in *cache_dir* when it exists."""

    def __init__(self, cache_dir: Path | None = None) -> None:
        # os.path: Path.is_dir raises for a folder it may not look into.
        keep = cache_dir is not None and os.path.isdir(cache_dir)
        super().__init__(
            cache_dir if keep else None, _CACHE_FILENAME, _fingerprint() if keep else None
        )

    def read(self, path: str, text: str | bytes, reader: Callable[[str, str | bytes], Any]) -> Any:
        """``reader(path, text)``, from the cache when a file with this text was read before.

        ``None`` for a test the reader could not parse, which is never kept.
        """
        try:
            if self._path is None:
                return reader(path, text)
            data = text.encode("utf-8", "surrogatepass") if isinstance(text, str) else text
            digest = hashlib.sha1(data, usedforsecurity=False).digest()
            suffix = path[path.rfind(".") :]  # as the callers tell a language: ".py" has one
            return self.fact((suffix, digest), lambda: reader(path, text))
        except UnreadTestError:
            return None
