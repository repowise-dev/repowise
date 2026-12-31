"""Per-file results kept between runs, for work whose answer depends only on the file.

A *fact* is what one pass read out of one file. Its owner names the cache file,
the key (a content hash, with the path when the path matters) and the modules
whose code decides the answer. This module does the rest: a change to that code
drops every entry, the file is sealed because it lives inside the indexed
repository, and only entries used this run are written back. Best effort: any
load or save error means a cold run.
"""

from __future__ import annotations

import hashlib
import sys
from collections.abc import Callable, Hashable
from pathlib import Path
from typing import Generic, TypeVar

import structlog

from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle
from repowise.core.code_digest import code_digest

log = structlog.get_logger(__name__)

T = TypeVar("T")


def fact_fingerprint(*sources: str) -> str | None:
    """Digest of what decides a fact besides its key; ``None`` disables the cache.

    *sources* are spelled as :func:`~repowise.core.code_digest.code_digest` takes
    them. The Python version counts, as ``ast`` and ``tokenize`` change with it.
    """
    try:
        return f"{sys.version}|{code_digest(*sources)}"
    except OSError:
        return None


def text_digest(text: str | bytes) -> bytes:
    """A file's text as part of a key. The stored keys hold these bytes."""
    raw = text.encode("utf-8", "surrogatepass") if isinstance(text, str) else text
    return hashlib.sha1(raw, usedforsecurity=False).digest()


class FileFacts(Generic[T]):
    """``key -> fact``, kept in *cache_dir* under *filename* when both can be used."""

    def __init__(
        self, cache_dir: Path | str | None, filename: str, fingerprint: str | None
    ) -> None:
        self._filename = filename
        self._fingerprint = fingerprint
        self._path = (
            Path(cache_dir) / filename
            if cache_dir is not None and fingerprint is not None
            else None
        )
        self._stored: dict[Hashable, T] = {}
        self._fresh: dict[Hashable, T] = {}
        if self._path is not None:
            self._load(self._path)

    def _load(self, path: Path) -> None:
        try:
            # HMAC-verified before unpickling: the file lives inside the indexed repo.
            payload = load_sealed_pickle(path, domain=self._filename)
            if payload.get("fingerprint") == self._fingerprint:
                self._stored = payload.get("entries", {})
        except FileNotFoundError:
            return
        except Exception as exc:
            log.debug("file_facts_load_failed", file=self._filename, error=str(exc))

    def fact(self, key: Hashable, compute: Callable[[], T]) -> T:
        """The fact under *key*, computed once. A hit is shared: do not mutate it."""
        if key in self._fresh:
            return self._fresh[key]
        value = self._stored[key] if key in self._stored else compute()
        self._fresh[key] = value
        return value

    def kept(self, key: Hashable) -> T | None:
        """The fact stored or computed under *key*, or None. A hit is shared: do not mutate it."""
        if key not in self._fresh and key in self._stored:
            self._fresh[key] = self._stored[key]
        return self._fresh.get(key)

    def save(self, *, spare: int = 0) -> None:
        """Write the facts used this run, unless they are the ones already stored.

        With *spare*, for a cache whose callers each use a part of it: only when
        this run found new facts, and beside them the stored ones it did not
        use, unless those are more than *spare*.
        """
        entries = self._fresh
        if spare:
            if entries.keys() <= self._stored.keys():
                return
            if len(self._stored.keys() - entries.keys()) <= spare:
                entries = {**self._stored, **entries}
        if self._path is None or entries == self._stored:
            return
        try:
            payload = {"fingerprint": self._fingerprint, "entries": entries}
            dump_sealed_pickle(self._path, payload, domain=self._filename)
        except Exception as exc:
            log.debug("file_facts_save_failed", file=self._filename, error=str(exc))
