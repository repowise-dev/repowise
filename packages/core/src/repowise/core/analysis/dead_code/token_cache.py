"""Each file's scanned tokens, kept between dead-code runs.

The settle passes scan every indexed file's text for identifiers, path-shaped
tokens, module-path strings and guarded JSX renders, several times a run, and an update repeated
all of it when one file changed. A scan is a pure function of the bytes and the
pattern, so its token set is cached under ``(kind, sha1 of the bytes)``; which
tokens a pass then asks about still depends on the run.

Kept by :mod:`repowise.core.file_facts`; the fingerprint covers this module and
the modules that define the patterns.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path

from repowise.core.file_facts import FileFacts, fact_fingerprint, text_digest

_CACHE_FILENAME = "dead_code_token_cache.pkl"
# Every module whose code decides a scan's result: the patterns and blanking
# rules live in these.
_SCAN_SOURCES = (
    "analysis/dead_code/token_cache.py",
    "analysis/dead_code/mentions.py",
    "analysis/dead_code/c_name_uses.py",
    "analysis/dead_code/module_strings.py",
    "analysis/dead_code/jsx_prop_guards.py",
    "file_facts.py",
)

Tokens = frozenset


@lru_cache(maxsize=1)
def _fingerprint() -> str | None:
    """Digest of what decides a scan besides the bytes; ``None`` disables the cache."""
    from repowise.core.ingestion.parser.grammars import parser_dependency_versions

    sources = fact_fingerprint(*_SCAN_SOURCES)
    # A grammar release changes what a file's JSX parses to.
    return None if sources is None else f"{parser_dependency_versions()}|{sources}"


class TokenCache(FileFacts[tuple[Tokens, ...]]):
    """``(kind, sha1 of bytes) -> token sets``, persisted in *cache_dir* when it exists."""

    def __init__(self, cache_dir: Path | None) -> None:
        keep = cache_dir is not None and cache_dir.is_dir()
        super().__init__(
            cache_dir if keep else None, _CACHE_FILENAME, _fingerprint() if keep else None
        )
        # This run's answers keyed by the bytes themselves: a ``bytes`` caches
        # its hash, so a repeat scan of one blob costs a lookup, not a digest.
        self._memo: dict[tuple[str, bytes], tuple[Tokens, ...]] = {}
        # One object per distinct token, so the pickle stores each spelling once.
        self._interned: dict[bytes, bytes] = {}

    def sets(
        self, kind: str, blob: bytes, scan: Callable[[], Iterable[Iterable]]
    ) -> tuple[Tokens, ...]:
        """*scan*'s token sets of *blob*, scanned once per distinct bytes and kind."""
        memo_key = (kind, blob)
        value = self._memo.get(memo_key)
        if value is None:
            interned = self._interned
            value = self._memo[memo_key] = self.fact(
                (kind, text_digest(blob)),
                lambda: tuple(
                    frozenset(interned.setdefault(t, t) for t in tokens) for tokens in scan()
                ),
            )
        return value


_ACTIVE: ContextVar[TokenCache | None] = ContextVar("dead_code_token_cache", default=None)


@contextmanager
def token_cache(cache_dir: Path | None) -> Iterator[TokenCache]:
    """Share one :class:`TokenCache` across the scans of one analysis, then save it."""
    cache = TokenCache(cache_dir)
    reset = _ACTIVE.set(cache)
    try:
        yield cache
    finally:
        _ACTIVE.reset(reset)
    cache.save()


def scanned_sets(
    kind: str, blob: bytes, scan: Callable[[], Iterable[Iterable]]
) -> tuple[Tokens, ...]:
    """*scan*'s token sets of *blob*, through the active cache when one is set."""
    cache = _ACTIVE.get()
    if cache is None:
        return tuple(frozenset(tokens) for tokens in scan())
    return cache.sets(kind, blob, scan)


def scanned(kind: str, blob: bytes, scan: Callable[[], Iterable]) -> Tokens:
    """:func:`scanned_sets` for a scan of one set."""
    return scanned_sets(kind, blob, lambda: (scan(),))[0]
